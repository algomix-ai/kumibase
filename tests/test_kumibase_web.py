"""Exercise the installed UI boundary, both HTTP adapters and the release kit."""

import base64
import json
import sqlite3
import tarfile
import tempfile
import threading
import unittest
from email.parser import BytesHeaderParser
from http.client import HTTPConnection
from pathlib import Path
from time import time
from unittest.mock import patch
from zipfile import ZipFile

from kumibase.intake import LLM_CONFIDENCE
from kumibase.server import create_server
from kumibase.store import LOCKED_STATUSES
from scripts.package_kumibase import DIST, INFO, build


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
        self.assertIn("確認済・承認済のため編集できません（差し戻し後に編集できます）", script)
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

    def test_release_contains_shared_browser_assets_and_project_urls(self):
        wheel, source = build(self.directory)
        with ZipFile(wheel) as binary, tarfile.open(source) as archive:
            for name in ("index.html", "app.js", "styles.css", "public_form.html"):
                path = "kumibase/ui/" + name
                self.assertEqual(binary.read(path), archive.extractfile(f"{DIST}/{path}").read())
            for metadata in (binary.read(f"{INFO}/METADATA"), archive.extractfile(f"{DIST}/PKG-INFO").read()):
                headers = BytesHeaderParser().parsebytes(metadata)
                self.assertEqual(headers["Version"], "0.1.1")
                self.assertCountEqual(headers.get_all("Project-URL", []), [
                    "Homepage, https://kumibase.algomixai.com/",
                    "Repository, https://github.com/algomix-ai/kumibase",
                    "Issues, https://github.com/algomix-ai/kumibase/issues",
                ])
