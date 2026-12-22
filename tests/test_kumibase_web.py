"""Exercise the installed UI boundary, both HTTP adapters and the release kit."""

import base64
import json
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from email.parser import BytesHeaderParser
from http.client import HTTPConnection
from io import StringIO
from pathlib import Path
from time import time
from unittest.mock import patch
from zipfile import ZipFile

from kumibase.api_service import Workspace
from kumibase.cli import main
from kumibase.compiler import approval_workflow
from kumibase.intake import LLM_CONFIDENCE
from kumibase.models import AppSpec, FieldSpec, WorkflowTransition
from kumibase.server import create_server
from kumibase.store import LOCKED_FINAL, LOCKED_RETURNABLE, LOCKED_STATUS, LOCKED_STATUSES, KumiBaseStore
from scripts.package_kumibase import DIST, INFO, build


# Runs the shipped app.js against a live server. The DOM below implements only what the
# script uses, plus the HTML value sanitisation that makes real controls lossy.
_DRAWER = r"""
'use strict';
const vm = require('node:vm'), fs = require('node:fs');
const [script, base, slug, id, edits] = process.argv.slice(2);
const lf = v => v.replace(/\r\n?/g, '\n'), flat = v => v.replace(/[\r\n]/g, '');
const sanitise = {
  text: flat, search: flat, email: v => flat(v).trim(), url: v => flat(v).trim(), checkbox: v => v,
  number: () => { throw Error('type=number rounds long values when stepped'); },
  date: v => /^\d{4}-\d\d-\d\d$/.test(v) ? v : '', textarea: lf,
};
// Chromium's checks before a form's submit event.
const isUrl = v => { try { return !!new URL(v); } catch { return false; } };
const accepts = {
  email: v => /^[\w.!#$%&'*+/=?^`{|}~-]+@[a-z\d-]+(\.[a-z\d-]+)*$/i.test(v), url: isUrl,
};
const isValid = c => !c.validity && (c.raw === '' ? !c.required || c.tag === 'select' || c.type === 'checkbox'
  : (accepts[c.type]?.(c.raw) ?? true) && (!c.pattern || new RegExp(`^(?:${c.pattern})$`, 'v').test(c.raw)));
class Node {
  constructor(tag) {
    Object.assign(this, {tag, children: [], dataset: {}, style: {}, type: tag === 'textarea' ? tag : 'text', raw: '', text: ''});
    this.classList = {remove() {}, add() {}, toggle() {}};
  }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute() {}
  setCustomValidity(message) { this.validity = message; }
  reportValidity() { return isValid(this); }
  add(option) { this.children.push(option); }
  showModal() {} close() {} scrollIntoView() {}
  get childElementCount() { return this.children.length; }
  get lastChild() { return this.children.at(-1); }
  get options() { return this.children; }
  get selectedOptions() { return this.children.filter(o => o.selected); }
  get elements() { return this.all(n => ['input', 'textarea', 'select', 'button'].includes(n.tag)); }
  get textContent() { return this.text + this.children.map(c => c.textContent ?? c).join(''); }
  set textContent(value) { this.text = value; }
  get value() { return this.tag === 'select' ? this.selectedOptions[0]?.value ?? this.children[0]?.value ?? '' : this.raw; }
  set value(value) {
    if (this.tag === 'select') for (const o of this.children) o.selected = o.value === String(value);
    else this.raw = sanitise[this.type](String(value));
  }
  all(test) { return this.children.flatMap(c => c instanceof Node ? [...(test(c) ? [c] : []), ...c.all(test)] : []); }
}
class Option extends Node {
  constructor(text, value) { super('option'); this.text = text; this.optionValue = String(value); }
  get value() { return this.optionValue; }
}
const nodes = new Map(), errors = [];
const document = {
  body: new Node('body'), createElement: tag => new Node(tag), createElementNS: (_, tag) => new Node(tag),
  querySelector: key => key === '#public' ? null : nodes.get(key) ?? nodes.set(key, new Node(key)).get(key),
};
const context = vm.createContext({
  document, Option, location: {hash: '', pathname: '/', origin: base}, clearTimeout, confirm: () => true, JSON,
  CSS: {supports: () => false}, setTimeout: () => 0, matchMedia: () => ({matches: false}), fetch: (path, options) => fetch(base + path, options),
});
context.window = context;
(async () => {
  vm.runInContext(fs.readFileSync(script, 'utf8'), context);
  await context.refresh();
  const spec = context.findSpec(slug), dialog = document.querySelector('dialog');
  for (const edit of JSON.parse(edits)) {
    await context.detail(spec, Number(id));
    for (const [label, value] of Object.entries(edit)) {
      const box = dialog.all(n => n.tag === 'label' && n.children[0] === label)[0];
      box.children[1].value = value;
      box.children[1].oninput?.();
    }
    const form = dialog.all(n => n.tag === 'form' && n.textContent.includes('変更を保存'))[0];
    const invalid = form.elements.find(c => !isValid(c));
    if (invalid) throw Error('blocked: ' + (invalid.validity || invalid.raw));
    await form.onsubmit({preventDefault() {}});
    const blocked = form.elements.find(c => c.validity);
    if (blocked) throw Error('refused: ' + blocked.validity);
  }
  await context.detail(spec, Number(id));
  const note = document.querySelector('#notice').textContent;
  if (note) throw Error(note);
  await context.records(spec);
  const texts = (node, test) => node.all(test).map(n => n.textContent);
  process.stdout.write(JSON.stringify({hints: texts(dialog, n => n.tag === 'p' && /hint/.test(n.className)),
    cells: texts(document.querySelector('#view'), n => n.tag === 'td')}));
})().catch(error => { console.error(error); process.exit(1); });
"""


class WebTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def test_loopback_workflows_and_public_boundary(self):
        server = create_server(self.directory / "local.db", port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.server_address[0], "127.0.0.1")

        def call(path, data=None, status=200, method=None):
            conn = HTTPConnection(*server.server_address, timeout=5)
            try:
                url = path if path.startswith("/") else "/api/kumibase/" + path
                method = method or ("GET" if data is None else "POST")
                conn.request(method, url, None if data is None else json.dumps(data),
                             {"Content-Type": "application/json"})
                resp = conn.getresponse()
                raw = resp.read()
                self.assertEqual(resp.status, status)
                if path == "/":
                    self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
                    self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer")
                    self.assertIn("script-src 'self'", resp.getheader("Content-Security-Policy"))
                return json.loads(raw) if resp.getheader("Content-Type") == "application/json" else raw.decode()
            finally:
                conn.close()

        index = call("/")
        self.assertIn("/kumibase/assets/app.js", index)
        self.assertIn('id="warning" hidden', index)
        script = call("/kumibase/assets/app.js")
        self.assertNotIn("innerHTML", script)
        # Offline rule extraction is not labelled as AI or given fake percentages.
        self.assertNotIn("AI", script)
        self.assertNotIn("* 100) + '%", script)
        self.assertIn("'LLM候補' : 'ルール抽出'", script)
        self.assertIn(f"LLM_CONFIDENCE = {LLM_CONFIDENCE};", script)
        self.assertIn(f"LOCKED_STATUSES = {list(LOCKED_STATUSES)!r};", script)
        self.assertIn(f"LOCKED_RETURNABLE = '{LOCKED_RETURNABLE}';", script)
        self.assertIn(f"LOCKED_FINAL = '{LOCKED_FINAL}';", script)
        self.assertIn(f"LOCKED_STATUS = '{LOCKED_STATUS}';", script)
        spec = call("compile", {"prompt": "稟議"})
        call("apps", {"spec": spec})
        call("demo/reset", {}, 403)
        sample = "レコード番号,件名,金額\n3,移行例,3万円".encode("cp932")
        migration = {"csv_base64": base64.b64encode(sample).decode()}
        self.assertEqual(call("csv/preview", migration)["report"]["encoding"], "cp932")
        call("csv/import", migration)
        subtable = call("csv/preview", {"csv": "レコードの開始行,件名\n*,A\n,\n"}, 422)
        self.assertIn("サブテーブルを含む kintone CSV", subtable["error"])
        self.assertIn("3行目", call("csv/preview", {"csv": "件名,金額\nA,1\nB"}, 422)["error"])
        self.assertEqual(call("apps/imported/records")[0]["data"]["amount"], 30000)
        draft = call("apps/approvals/intake", {"raw_text": "件名: <script>\n金額: 4万円"})
        self.assertEqual(call("apps/approvals/records"), [])
        record = call(f"drafts/{draft['id']}/approve", {})
        path = f"apps/approvals/records/{record['id']}"
        call(path + "/transition", {"to_status": "申請中"})
        back = {"to_status": "差し戻し", "role": "approver"}
        call(path + "/transition", back, 422)
        call(path + "/transition", dict(back, comment="明細不足"))
        self.assertEqual(call(path)["audit"][-1]["to_status"], "差し戻し")
        call(path + "/transition", {"to_status": "申請中"})
        call(path + "/transition", {"to_status": "確認済"}, 403)
        call(path + "/transition", {"to_status": "確認済", "role": "approver"})
        locked = call(path, {"data": {"amount": 9800000}}, 403, "PATCH")
        self.assertIn("差し戻し後に編集してください", locked["error"])
        self.assertEqual(call(path)["record"]["data"]["amount"], 40000)
        doc = call(path + "/document?kind=approval")
        self.assertIn("@page { size: A4", doc)
        self.assertIn("&lt;script&gt;", doc)
        self.assertNotIn("<script>", doc)
        forms = "apps/approvals/public-forms"
        token = call(forms, {})["token"]
        public = "public-forms/" + token
        self.assertNotIn("<aside", call("/f/" + token))
        self.assertEqual(set(call(public)), {"name", "fields"})
        submission = {"data": {"title": "見本", "amount": 500}}
        call(public, dict(submission, honeypot="bot"), 422)
        self.assertEqual(set(call(public, submission)), {"accepted", "receipt_id"})
        call(forms + "/revoke", {"token": token})
        call("/f/" + token, status=404)
        call("public-forms/invalid", status=404)

    @unittest.skipUnless(shutil.which("node"), "Node.js runs the browser script")
    def test_drawer_saves_only_changed_fields_and_agrees_on_locks(self):
        path = self.directory / "ui.db"
        server = create_server(path, port=0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        ui = Path(__file__).parents[1] / "kumibase" / "ui" / "app.js"

        def drawer(slug, record_id, *edits, refused=""):
            base = f"http://127.0.0.1:{server.server_port}"
            done = subprocess.run(["node", "-", ui, base, slug, str(record_id), json.dumps(edits)],
                                  input=_DRAWER, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 1 if refused else 0, done.stderr)
            self.assertIn(refused, done.stderr)
            return None if refused else json.loads(done.stdout)

        types = ("text", "text", "text", "textarea", "number", "checkbox", "multiselect")
        fields = [FieldSpec(f"f{i}", f"項目{i}", kind, options=["甲", "乙"] if kind == "multiselect" else [])
                  for i, kind in enumerate(types)]
        # Each value but the first is changed by its control; the checkbox has no value at all.
        data = {"f0": "旧", "f1": "A\nB", "f2": "A\r\nB", "f3": "x\r\ny\nz", "f4": 2**60 + 1, "f6": ["乙", "甲"]}
        with KumiBaseStore(path) as store:
            store.create_app(AppSpec("memo", "メモ", fields))
            record = store.create_record("memo", data)
            drawer("memo", record.id, {"項目0": "新"})
            self.assertEqual(store.get_record("memo", record.id).data, {**data, "f0": "新"})
            self.assertEqual(store.list_audit_logs("memo", record.id)[-1].comment, "項目0: 旧 -> 新")
            drawer("memo", record.id, {"項目1": "A\nB2\nC", "項目2": "A\nB2"})
            self.assertEqual(store.get_record("memo", record.id).data,
                             {**data, "f0": "新", "f1": "A\nB2\nC", "f2": "A\r\nB2"})

            # Numbers are saved exactly or refused, and unusual addresses do not block saving.
            kinds = ("text", "number", "currency", "email", "url", "date")
            store.create_app(AppSpec("exact", "正確", [FieldSpec(k, k, k, k == "currency") for k in kinds]))
            data = {"text": "旧", "number": 2**53, "currency": 2**60 + 1, "email": "経理@example.jp",
                    "url": "http://example.jp:99999/", "date": "0001-01-01"}
            ref = ("exact", store.create_record("exact", data).id)
            edits = (("text", "新"), ("number", "9007199254740993"), ("number", "9007199254740992"), ("number", "-1.50"),
                     ("number", "2.5e3"), ("number", "0"), ("number", " −１２．５ "),
                     ("currency *", "1152921504606846978"), ("email", " 総務@例え.jp "))
            drawer(*ref, *({key: typed} for key, typed in edits))
            self.assertEqual([e.comment for e in store.list_audit_logs(*ref)[1:]], [
                "text: 旧 -> 新", "number: 9007199254740992 -> 9007199254740993",
                "number: 9007199254740993 -> 9007199254740992", "number: 9007199254740992 -> -1.5",
                "number: -1.5 -> 2500", "number: 2500 -> 0", "number: 0 -> -12.5", "currency: 1152921504606846977 -> 1152921504606846978",
                "email: 経理@example.jp -> 総務@例え.jp"])
            audits = len(store.list_audit_logs(*ref))
            for key, typed, reason in (("number", "0.12345678901234567891", "refused: この数値は"),
                                       ("number", "1e-400", "refused: この数値は"),
                                       ("number", "1,5", "refused: 数値を"), ("currency *", " ", "refused: 数値を"),
                                       ("email", "経理", "blocked: 経理"), ("url", "example.jp", "blocked: example.jp")):
                with self.subTest(key=key, typed=typed):
                    drawer(*ref, {key: typed}, refused=reason)
            self.assertEqual(len(store.list_audit_logs(*ref)), audits)  # Nothing was sent.
            store.create_app(AppSpec("yen", "円", [FieldSpec("price", "単価", "currency")]))
            ids = [store.create_record("yen", {"price": n}).id for n in (1.23456, -0.5, -1234567.125, 2**60 + 1, 1e21)]
            self.assertCountEqual(drawer("yen", ids[0])["cells"], [
                "¥1.23456", "¥-0.5", "¥-1,234,567.125", "¥1,152,921,504,606,846,977",
                "¥1,000,000,000,000,000,000,000"])

            for slug, target in (("closed", None), ("onward", "申請中"), ("back", "差し戻し")):
                flow = approval_workflow()
                if target:
                    flow.transitions.append(WorkflowTransition("承認済", target))
                status = FieldSpec("status", "状態", "status", options=flow.statuses)
                store.import_app(AppSpec(slug, slug, [FieldSpec("title", "件名"), status], flow),
                                 [{"title": "A", "status": "承認済"}])
                locked = store.list_records(slug)[0]
                with self.subTest(slug), self.assertRaises(PermissionError) as refused:
                    store.update_record(slug, locked.id, {"title": "B"})
                self.assertEqual(drawer(slug, locked.id)["hints"], [str(refused.exception)])

    def test_only_a_database_created_by_seed_demo_becomes_resettable(self):
        def reset(name):
            return Workspace(self.directory / name, demo=True).handle(
                "POST", "/api/kumibase/demo/reset", {}, b"{}", "application/json").status

        def seed(name):
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["seed-demo", "--db", str(self.directory / name)]), 0)

        with KumiBaseStore(self.directory / "real.db") as store:
            store.create_app(AppSpec("ledger", "台帳", [FieldSpec("title", "件名")]))
            store.create_record("ledger", {"title": "実データ"})
        KumiBaseStore(self.directory / "tables.db").close()
        for name, expected in (("new.db", 200), ("real.db", 403), ("tables.db", 403)):
            with self.subTest(name):
                seed(name)
                seed(name)  # Seeding again changes nothing.
                self.assertEqual(reset(name), expected)
        with KumiBaseStore(self.directory / "real.db") as store:
            self.assertEqual(store.list_records("ledger")[0].data, {"title": "実データ"})

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_record_history_is_cut_to_the_newest_entries(self):
        from api.kumibase import _HostedWorkspace, _install_caps
        from core.config import settings

        with patch.object(settings, "kumibase_demo_db_path", self.directory / "demo.db"):
            hosted = _HostedWorkspace(settings.kumibase_demo_db_path)
            with hosted.connect() as (store, _):
                _install_caps(store.db)
                # SQLite's length() ends at NUL, so names and text are not counted with it.
                with self.assertRaisesRegex(sqlite3.IntegrityError, "name limit"):
                    flow = approval_workflow()
                    flow.statuses.append("a\0" + "b" * 100)
                    store.create_app(AppSpec("nul", "名", [FieldSpec("a", "a")], flow))
                record = store.create_record("approvals", {"title": "😀" * 2000, "amount": 1, "reason": "旧"})
                ref = ("approvals", record.id)
                room = settings.kumibase_demo_max_comments - store.db.execute("SELECT count(*) FROM comments").fetchone()[0]
                for i in range(room):
                    comment = f"#{i:03}" + "\1" * 1996  # Six bytes per character in JSON.
                    store.transition_record(*ref, "差し戻し" if i % 2 else "申請中", role="admin", comment=comment)
                room = settings.kumibase_demo_max_audit_logs - store.db.execute("SELECT count(*) FROM audit_logs").fetchone()[0]
                for i in range(room):
                    store.update_record(*ref, {"reason": "新旧"[i % 2] + "😀" * 1500})
                stored = store.get_record(*ref).to_dict()
                history = {"comments": [c.to_dict() for c in store.list_comments(*ref)],
                           "audit": [e.to_dict() for e in store.list_audit_logs(*ref)]}

            route = f"/api/kumibase/apps/approvals/records/{record.id}"
            body = hosted.handle("GET", route, {}).body
            detail = json.loads(body)
            self.assertLess(len(body), 2_000_000)
            self.assertGreater(len(body), 1_980_000)  # No more history is left out than needed.
            self.assertEqual(detail["record"], stored)
            for name, entries in history.items():
                omitted = detail["history_omitted"][name]
                self.assertEqual(detail[name], entries[omitted:], name)
                self.assertTrue(detail[name], name)
            self.assertTrue(any(detail["history_omitted"].values()))
            # Local workspaces return everything.
            local = json.loads(Workspace(settings.kumibase_demo_db_path).handle("GET", route, {}).body)
            self.assertEqual({k: local[k] for k in history}, history)
            self.assertEqual(local["history_omitted"], {"comments": 0, "audit": 0})
            # The document is cut the same way, only when it does not fit, and says so.
            full = hosted.handle("GET", route + "/document", {}).body
            hosted.response_limit = len(full) + 1
            self.assertEqual(hosted.handle("GET", route + "/document", {}).body, full)
            hosted.response_limit = len(full)
            cut = hosted.handle("GET", route + "/document", {}).body
            self.assertLess(len(cut), len(full))
            self.assertIn("件を省略しています", cut.decode())
            self.assertNotIn("#000", cut.decode())
            self.assertIn(history["comments"][-1]["body"].split("#")[1], cut.decode())

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_demo_contract_and_isolation(self):
        from core.config import settings
        from core.main import create_app
        from test_project import BillingGuardTests

        app = create_app()
        request = BillingGuardTests._http_request
        host = b"kumibase.algomixai.com:443"
        for url in ("/kumibase", "/", "/privacy", "/terms", "/support"):
            status, body = request(app, "GET", url, host=host)
            self.assertEqual(status, 200)
            self.assertIn(b"KumiBase", body)
            self.assertNotRegex(body.decode(), "CartGuard|BillingGuard")
            if url == "/":
                section = body.decode().split('id="warning">', 1)[1].split("</div>", 1)[0]
                self.assertIn("pip install kumibase &amp;&amp; kumibase serve --demo", section)
            elif url == "/support":
                section = body.decode()
                self.assertIn('href="https://github.com/algomix-ai/kumibase/issues"', section)
                self.assertIn('href="mailto:support@algomix.jp?subject=KumiBase%20Inquiry"', section)
            else:
                continue
            for link in ("https://github.com/algomix-ai/kumibase", "https://pypi.org/project/kumibase/"):
                self.assertIn(f'href="{link}" target="_blank" rel="noopener noreferrer"', section)
        for product in ("CartGuard", "BillingGuard"):
            _, page = request(app, "GET", "/", host=(product.lower() + ".algomixai.com").encode())
            self.assertIn(product.encode(), page)

        def post(route, data, expected=200):
            status, body = request(app, "POST", "/api/kumibase/" + route, data, host=host)
            self.assertEqual(status, expected)
            return json.loads(body)

        def pending():
            return json.loads(request(app, "GET", "/api/kumibase/workspace")[1])["summary"]["pending_drafts"]

        with patch.object(settings, "kumibase_demo_db_path", self.directory / "demo.db"), \
             patch("kumibase.compiler._proposal", return_value=None) as compiler, \
             patch("kumibase.intake._proposal", return_value=None) as intake:
            post("compile", {"prompt": "案件", "llm_config": True})
            post("apps/deals/intake", {"raw_text": "件名: 見本", "llm_config": True})
            for proposal in (compiler, intake):
                self.assertTrue(proposal.called)
                self.assertTrue(all(c.args[-1] is False for c in proposal.call_args_list))
            post("csv/import", {"csv": "a" * 65536}, 413)  # Hosted body limit is 64 KB.
            post("csv/import", {"csv_base64": "YQ=="}, 403)
            token = post("apps/deals/public-forms", {})["token"]
            self.assertEqual(request(app, "GET", "/f/" + token, host=host)[0], 200)
            self.assertEqual(post("demo/reset", {})["summary"]["pending_drafts"], 2)
            self.assertEqual(request(app, "GET", "/kumibase/f/" + token)[0], 404)
            for expire in (lambda: pending(), lambda: post("compile", {"prompt": "案件"})):
                post("apps/deals/intake", {"raw_text": "件名: 一時データ"})
                self.assertEqual(pending(), 3)
                with patch("api.kumibase.time", return_value=time() + 1801):
                    expire()  # View-only GETs reset an expired demo as well as writes.
                self.assertEqual(pending(), 2)
            post("compile", {"prompt": "案" * 4001}, 413)
            post("apps/deals/intake", {"raw_text": "件名: " + "9" * 16384}, 413)

        other = self.directory / "other.db"
        with sqlite3.connect(other) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
        db.close()
        before = other.read_bytes()
        with patch.object(settings, "kumibase_demo_db_path", other):
            post("demo/reset", {}, 403)
            with patch("api.kumibase.time", return_value=time() + 1801):
                post("compile", {"prompt": "案件"}, 403)
                self.assertEqual(request(app, "GET", "/api/kumibase/workspace")[0], 403)
        self.assertEqual(other.read_bytes(), before)

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_write_window_is_shared_across_routes_per_visitor(self):
        from core.config import settings
        from core.main import create_app
        from test_project import BillingGuardTests

        app = create_app()
        request = BillingGuardTests._http_request
        headers = {}

        def write(method, path, forwarded=b"192.0.2.1", client="127.0.0.1"):
            return request(
                app, method, path, {}, ((b"x-forwarded-for", forwarded),), b"kumibase.algomixai.com",
                client=client, response_headers=headers,
            )

        with patch.multiple(settings, kumibase_demo_db_path=self.directory / "demo.db",
                            kumibase_demo_write_limit=2, kumibase_demo_write_window_seconds=10,
                            kumibase_demo_max_rate_keys=3), \
             patch("api.kumibase.monotonic", return_value=100) as clock:
            reset = "/api/kumibase/demo/reset"
            self.assertEqual(write("POST", reset)[0], 200)
            clock.return_value = 104.5
            self.assertEqual(write("POST", reset)[0], 200)
            status, body = write("PATCH", "/api/kumibase/apps/deals/records/2")
            self.assertEqual(status, 429)
            self.assertTrue(json.loads(body)["error"])
            self.assertEqual(headers[b"retry-after"], b"6")
            self.assertEqual(write("POST", "/f/token", b"192.0.2.2", client="192.0.2.1")[0], 429)
            self.assertEqual(request(app, "GET", "/api/kumibase/workspace", client="192.0.2.1")[0], 200)
            self.assertEqual(write("POST", reset, b"192.0.2.2")[0], 200)
            clock.return_value = 110
            self.assertEqual(write("POST", reset)[0], 200)
            self.assertEqual(write("POST", reset)[0], 429)  # Only the first write has expired.
            # IPv6 visitors share one bucket per /64; IPv4-mapped addresses use the IPv4 bucket.
            for address, expected in ((b"2001:db8::1", 200), (b"2001:db8::ab:cd", 200),
                                      (b"2001:db8::ffff", 429), (b"::ffff:192.0.2.1", 429),
                                      (b"2001:db8:0:1::1", 200)):
                self.assertEqual(write("POST", reset, address)[0], expected, address)
            # The fourth bucket evicted the least recently active visitor.
            self.assertEqual(list(app.state.kumibase_writes),
                             ["192.0.2.1", "2001:db8::/64", "2001:db8:0:1::/64"])

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_capacity_rolls_back_bulk_import_and_allows_reset(self):
        from core.config import settings
        from core.main import create_app
        from test_project import BillingGuardTests

        app = create_app()

        def post(route, data, expected=200):
            status, body = BillingGuardTests._http_request(app, "POST", "/api/kumibase/" + route, data)
            self.assertEqual(status, expected, body)
            return json.loads(body)

        with patch.multiple(settings, kumibase_demo_db_path=self.directory / "demo.db",
                            kumibase_demo_max_apps=4, kumibase_demo_max_records=7,
                            kumibase_demo_max_pending_drafts=2, kumibase_demo_max_drafts=3,
                            kumibase_demo_max_comments=5, kumibase_demo_max_public_forms=2,
                            kumibase_demo_max_text_chars=10):
            result = post("csv/import", {"csv": "件名\n見本1\n見本2"}, 429)
            self.assertIn("デモをリセット", result["error"])
            self.assertIn("pip install kumibase", result["error"])
            post("csv/import", {"csv": "件名\n見本1"})
            post("csv/import", {"csv": "件名\n", "slug": "extra"}, 429)
            post("apps/deals/intake", {"raw_text": "件名: 見本"}, 429)
            post("drafts/2/reject", {})
            post("apps/deals/intake", {"raw_text": "件名: 見本"})
            post("drafts/1/reject", {})
            post("apps/deals/intake", {"raw_text": "件名: 見本"}, 429)  # Reviewed drafts count too.
            post("apps/deals/public-forms", {})
            post("apps/deals/public-forms", {}, 429)
            post("apps/deals/records/2/comments", {"body": "x" * 2001}, 413)
            post("apps/deals/records/2/comments", {"body": "確認"})
            post("apps/deals/records/2/comments", {"body": "確認"}, 429)
            status, _ = BillingGuardTests._http_request(
                app, "PATCH", "/api/kumibase/apps/deals/records/2", {"data": {"title": "x" * 11}})
            self.assertEqual(status, 413)
            self.assertEqual(post("demo/reset", {})["summary"]["apps"], 3)
            with patch.object(settings, "kumibase_demo_max_audit_logs", 11):  # The seed writes 11.
                post("apps/deals/records", {"data": {"title": "見本", "amount": 1}}, 429)
            self.assertEqual(post("demo/reset", {})["summary"]["apps"], 3)

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_limits_bound_response_amplification(self):
        from core.config import settings
        from core.main import create_app
        from kumibase.models import FieldSpec
        from test_project import BillingGuardTests

        app = create_app()

        def call(route, data=None, expected=200, method="POST"):
            status, body = BillingGuardTests._http_request(app, method, "/api/kumibase/" + route, data)
            self.assertEqual(status, expected, body[:200])
            return json.loads(body)

        def spec(slug, count, **field):
            fields = [{"key": f"f{i}", "label": f"項目{i}", **field} for i in range(count)]
            return {"spec": {"slug": slug, "name": slug, "fields": fields}}

        lookup = dict(type="lookup", lookup_app="customers", lookup_field="name")
        with patch.multiple(settings, kumibase_demo_db_path=self.directory / "demo.db",
                            kumibase_demo_write_limit=100):
            # Oversized values are refused before the field validators see them.
            token = call("apps/deals/public-forms", {})["token"]
            with patch.object(FieldSpec, "validate", side_effect=AssertionError("validated")):
                for route in ("apps/customers/records", "public-forms/" + token, "drafts/1/approve"):
                    call(route, {"data": {"email": "a@" + "." * 4001}}, 413)
                call("apps/customers/records", {"data": {"tags": ["x", "x" * 4001]}}, 413)

            self.assertIn("25件", call("apps", spec("wide", 26), 422)["error"])
            self.assertIn("5件", call("apps", spec("linked", 6, **lookup), 422)["error"])
            call("apps", spec("linked", 5, **lookup))
            wide_csv = {"csv": ",".join(f"c{i}" for i in range(26)) + "\n"}
            for route in ("csv/preview", "csv/import"):
                self.assertIn("25件", call(route, wide_csv, 422)["error"])
            # The triggers hold without the pre-dispatch check, and roll back.
            with patch("api.kumibase._oversized_spec", return_value=None):
                call("apps", spec("wide", 26), 422)
                call("apps", spec("linked2", 6, **lookup), 422)
            slugs = {a["spec"]["slug"] for a in call("workspace", method="GET")["apps"]}
            self.assertEqual(slugs, {"customers", "deals", "approvals", "linked"})

            # Each value fits, but the whole record exceeds 16 KB (as UTF-8 bytes).
            call("apps", spec("notes", 25))
            record = call("apps/notes/records", {"data": {"f0": "案" * 4000}})
            for route, method in (("apps/notes/records", "POST"), (f"apps/notes/records/{record['id']}", "PATCH")):
                body = call(route, {"data": {"f0": "案" * 4000, "f1": "案" * 2000}}, 413, method)
                self.assertIn("16,384バイト", body["error"])
            call("apps", spec("mails", 25, type="email"))
            body = call("apps/mails/intake", {"raw_text": "a" * 2000 + "@example.invalid"}, 413)
            self.assertIn("32,768バイト", body["error"])
            call("apps/mails/intake", {"raw_text": "a@example.invalid"})

    @unittest.skipUnless((Path(__file__).parents[1] / "core").is_dir(), "host application only")
    def test_hosted_listings_stay_under_two_megabytes(self):
        from core.config import settings
        from core.main import create_app
        from test_project import BillingGuardTests

        app = create_app()

        def call(route, data=None, expected=200, method=None):
            # Compact UTF-8, so emoji cost 4 bytes of the body limit instead of 12.
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode()
            status, raw = BillingGuardTests._http_request(
                app, method or ("GET" if data is None else "POST"), "/api/kumibase/" + route, body)
            self.assertEqual(status, expected, raw[:200])
            return raw

        def spec(slug, fields, **extra):
            return {"spec": {"slug": slug, "name": slug, "fields": fields, **extra}}

        long = "😀" * 4000
        with patch.multiple(settings, kumibase_demo_db_path=self.directory / "demo.db",
                            kumibase_demo_write_limit=1000):
            # The seeded demo is far below the limit and is listed as stored.
            self.assertNotIn("…", call("apps/deals/records").decode())
            target = json.loads(call("apps/customers/records", {"data": {"name": long}}))["id"]
            lookups = [{"key": f"r{i}", "label": "参照", "type": "lookup", "lookup_app": "customers",
                        "lookup_field": "name"} for i in range(5)]
            notes = [{"key": f"t{i}", "label": "メモ"} for i in range(2)]
            call("apps", spec("big", notes + lookups))
            # 113 records fill the 120-record demo; each is near the 16 KB record cap.
            data = {"t0": "😀" * 3900, "t1": "短い", **{f["key"]: target for f in lookups}}
            records = [json.loads(call("apps/big/records", {"data": data}))["id"] for _ in range(113)]
            call("apps/big/records", {"data": data}, 429)
            for route in ("apps/big/records", "apps/big/export.csv"):
                self.assertLess(len(call(route)), 2_000_000, route)
            listing = json.loads(call("apps/big/records"))
            self.assertEqual([r["id"] for r in listing], records[::-1])
            for value in (listing[0]["data"]["t0"], *listing[0]["lookup_display"].values()):
                self.assertRegex(value, "^😀+…$")
            self.assertEqual(listing[0]["data"]["t1"], "短い")
            # Detail, which feeds the edit form, is complete, and saving keeps it so.
            path = f"apps/big/records/{records[0]}"
            shown = json.loads(call(path))["record"]
            self.assertEqual(shown["data"], data)
            self.assertEqual(shown["lookup_display"]["r4"], long)
            call(path, {"data": {**shown["data"], "t1": "変更"}}, method="PATCH")
            self.assertEqual(json.loads(call(path))["record"]["data"], {**data, "t1": "変更"})
            # Local workspaces are never shortened.
            with KumiBaseStore(settings.kumibase_demo_db_path) as store:
                self.assertEqual(store.list_records("big")[0].lookup_display["r0"], long)

            # Names repeat in every record, so they are capped wherever a spec enters.
            call("demo/reset", {})
            flow = {"statuses": ["状" * 101], "initial_status": "状" * 101, "transitions": []}
            for bad in (spec("s" * 101, notes), spec("bad", [{"key": "k" * 101, "label": "長"}]),
                        spec("bad", notes, workflow=flow)):
                self.assertIn("100文字", json.loads(call("apps", bad, 422))["error"])
            imported = {"csv": "件名,ステータス\nA," + "状" * 101}
            for route in ("csv/preview", "csv/import"):
                self.assertIn("100文字", json.loads(call(route, imported, 422))["error"])

            # Drafts feed an edit form directly, so they are capped rather than shortened.
            call("apps/deals/intake", {"raw_text": "件名: " + "😀" * 3500 + "\n" + "😀" * 12000}, 413)
            text = {"raw_text": "件名: " + "😀" * 900 + "\n" + "😀" * 14900}
            for _ in range(23):
                call("apps/deals/intake", text)
            call("apps/deals/intake", text, 429)
            self.assertLess(len(call("drafts")), 2_000_000)

    def test_release_contains_shared_browser_assets_and_project_urls(self):
        wheel, source = build(self.directory)
        with ZipFile(wheel) as binary, tarfile.open(source) as archive:
            for name in ("index.html", "app.js", "styles.css", "public_form.html"):
                path = "kumibase/ui/" + name
                self.assertEqual(binary.read(path), archive.extractfile(f"{DIST}/{path}").read())
            for metadata in (binary.read(f"{INFO}/METADATA"), archive.extractfile(f"{DIST}/PKG-INFO").read()):
                headers = BytesHeaderParser().parsebytes(metadata)
                self.assertEqual(headers["Version"], "0.1.2")
                self.assertCountEqual(headers.get_all("Project-URL", []), [
                    "Homepage, https://kumibase.algomixai.com/",
                    "Repository, https://github.com/algomix-ai/kumibase",
                    "Issues, https://github.com/algomix-ai/kumibase/issues",
                ])
