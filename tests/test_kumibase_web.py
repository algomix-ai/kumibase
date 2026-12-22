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
from unittest.mock import patch
from zipfile import ZipFile

from kumibase.server import create_server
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

        def call(path, data=None, status=200):
            conn = HTTPConnection(*server.server_address, timeout=5)
            try:
                url = path if path.startswith("/") else "/api/kumibase/" + path
                conn.request("GET" if data is None else "POST", url, None if data is None else json.dumps(data),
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

        self.assertIn("/kumibase/assets/app.js", call("/"))
        self.assertNotIn("innerHTML", call("/kumibase/assets/app.js"))
        spec = call("compile", {"prompt": "稟議"})
        call("apps", {"spec": spec})
        call("demo/reset", {}, 403)
        sample = "レコード番号,件名,金額\n3,移行例,3万円".encode("cp932")
        migration = {"csv_base64": base64.b64encode(sample).decode()}
        self.assertEqual(call("csv/preview", migration)["report"]["encoding"], "cp932")
        call("csv/import", migration)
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
                self.assertIn('id="warning">', body.decode())
        for product in ("CartGuard", "BillingGuard"):
            _, page = request(app, "GET", "/", host=(product.lower() + ".algomixai.com").encode())
            self.assertIn(product.encode(), page)

        def post(route, data, expected=200):
            status, body = request(app, "POST", "/api/kumibase/" + route, data, host=host)
            self.assertEqual(status, expected)
            return json.loads(body)

        with patch.object(settings, "kumibase_demo_db_path", self.directory / "demo.db"), \
             patch("kumibase.compiler._proposal", return_value=None) as compiler, \
             patch("kumibase.intake._proposal", return_value=None) as intake:
            post("compile", {"prompt": "案件", "llm_config": True})
            post("apps/deals/intake", {"raw_text": "件名: 見本", "llm_config": True})
            for proposal in (compiler, intake):
                self.assertTrue(proposal.called)
                self.assertTrue(all(c.args[-1] is False for c in proposal.call_args_list))
            post("csv/import", {"csv": "a" * 262144}, 413)
            post("csv/import", {"csv_base64": "YQ=="}, 403)
            token = post("apps/deals/public-forms", {})["token"]
            self.assertEqual(request(app, "GET", "/f/" + token, host=host)[0], 200)
            self.assertEqual(post("demo/reset", {})["summary"]["pending_drafts"], 2)
            self.assertEqual(request(app, "GET", "/kumibase/f/" + token)[0], 404)

        other = self.directory / "other.db"
        with sqlite3.connect(other) as db:
            db.execute("CREATE TABLE unrelated (id INTEGER)")
        db.close()
        before = other.read_bytes()
        with patch.object(settings, "kumibase_demo_db_path", other):
            post("demo/reset", {}, 403)
        self.assertEqual(other.read_bytes(), before)

    def test_release_contains_shared_browser_assets_and_project_urls(self):
        wheel, source = build(self.directory)
        with ZipFile(wheel) as binary, tarfile.open(source) as archive:
            for name in ("index.html", "app.js", "styles.css", "public_form.html"):
                path = "kumibase/ui/" + name
                self.assertEqual(binary.read(path), archive.extractfile(f"{DIST}/{path}").read())
            for metadata in (binary.read(f"{INFO}/METADATA"), archive.extractfile(f"{DIST}/PKG-INFO").read()):
                headers = BytesHeaderParser().parsebytes(metadata)
                self.assertCountEqual(headers.get_all("Project-URL", []), [
                    "Homepage, https://kumibase.algomixai.com/",
                    "Repository, https://github.com/algomix-ai/kumibase",
                    "Issues, https://github.com/algomix-ai/kumibase/issues",
                ])
