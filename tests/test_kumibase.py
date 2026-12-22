"""Safety boundaries and cross-module regressions for KumiBase."""

import ast
import csv
import io
import json
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from itertools import product
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from kumibase import (
    AppSpec,
    FieldSpec,
    KumiBaseStore,
    compile_and_parse_csv,
    compile_app_from_prompt,
    extract_intake_draft,
    render_document_html,
)
from kumibase.cli import DEFAULT_DB, DEMO_DB, parse_args
from kumibase.formula import FormulaError, evaluate_formula, validate_formula
from kumibase.intake import LLM_CONFIDENCE


def preset(prompt):
    return compile_app_from_prompt(prompt, llm_config=False)


class StandalonePackageTests(unittest.TestCase):
    def test_python_310_syntax_and_stdlib_boundary(self):
        # The host project's formatter targets 3.14 and can rewrite exception syntax.
        package = Path(__file__).resolve().parents[1] / "kumibase"
        for path in package.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 10))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], sys.stdlib_module_names, path)
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    self.assertIn(node.module.split(".")[0], sys.stdlib_module_names, path)
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"eval", "exec"}, path)


class KumiBaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        self.store = KumiBaseStore(self.path)
        self.addCleanup(self.store.close)

    def test_formula_sandbox_and_nested_spec_rejection(self):
        expression = "if_else(0 < qty <= 10, round(max(abs(-price), 2) * qty / 2), 1 / 0)"
        self.assertEqual(evaluate_formula(expression, {"qty": 3, "price": 10}), 15)
        with self.assertRaises(FormulaError):
            evaluate_formula(expression, {"qty": 0, "price": 10})
        with self.assertRaises(FormulaError):
            evaluate_formula("round(1, -precision)", {"precision": 100000})
        for bad in (
            "__import__('os')",
            "x.real",
            "x[0]",
            "sum(x)",
            "[n for n in x]",
            "lambda: 2",
            "__class__",
            "2 ** 500",
            "1" * 513,
            "if_else(1, 0, open(x))",
        ):
            with self.subTest(bad=bad), self.assertRaises(FormulaError):
                validate_formula(bad)
        raw = preset("quote").to_dict()
        raw["fields"][0]["on_change"] = "alert()"
        with self.assertRaises(ValueError):
            AppSpec.from_dict(raw)
        raw = preset("quote").to_dict()
        raw["fields"][-2]["formula"] = "missing + 1"
        with self.assertRaises(FormulaError):
            AppSpec.from_dict(raw)
        with self.assertRaises(ValueError):
            AppSpec.from_dict(dict(preset("quote").to_dict(), schema_version=True))

    def test_prompt_and_kintone_migration_preserve_data_and_neutralize_csv(self):
        self.assertEqual(preset("在庫・発注管理。仕入価格、検品日").fields[-1].type, "date")
        inventory = preset("inventory tracker with fields: warehouse, restock date")
        self.assertIn("warehouse", inventory.field_map)
        self.assertEqual(inventory.field_map["restock_date"].type, "date")
        self.assertEqual(preset("customer contracts").slug, "customers")
        loans = preset("備品貸出管理アプリ　項目：備品名、利用者、返却予定日、数量、備考　承認フローあり")
        self.assertEqual(loans.name, "備品貸出管理アプリ")
        self.assertEqual([f.label for f in loans.fields], ["備品名", "利用者", "返却予定日", "数量", "備考"])
        self.assertEqual(loans.workflow, preset("稟議").workflow)
        source = (
            "レコード番号,作成日時,更新日時,件名,金額,納期,数量,メール,URL,有効,分類,ステータス\r\n"
            '4,旧,新,=1+2,"120,000",2026/12/5,-2,a@example.invalid,https://example.invalid,はい,甲,承認済\r\n'
        )
        for encoding in ("cp932", "utf-8-sig", "utf-8"):
            app, rows, report = compile_and_parse_csv(source.encode(encoding), app_slug="sales")
            self.assertEqual(report["encoding"], encoding)
            self.assertEqual(report["skipped_columns"], ["レコード番号", "作成日時", "更新日時"])
            self.assertEqual(
                [f.type for f in app.fields],
                ["text", "currency", "date", "number", "email", "url", "checkbox", "select", "status"],
            )
        self.store.import_app(app, rows)
        (record,) = self.store.list_records("sales", status="承認済")
        self.assertEqual((record.data["amount"], record.data["due_date"]), (120000, "2026-12-05"))
        with self.assertRaises(PermissionError):
            self.store.update_record("sales", record.id, {"title": "改ざん"})
        for encoding in ("cp932", "utf-8-sig"):
            output = self.store.export_records_csv("sales", encoding)
            if encoding == "utf-8-sig":
                self.assertTrue(output.startswith(b"\xef\xbb\xbf"))
            _, migrated = csv.reader(io.StringIO(output.decode(encoding)))
            self.assertEqual((migrated[0], migrated[3]), ("'=1+2", "-2"))

    def test_kintone_header_hints_fall_back_instead_of_aborting_import(self):
        # Real kintone columns whose header hint does not match the cell values.
        source = (
            "件名,売上区分,費用負担部門,参加人数,納期,回答期限日時,メール送信可否,金額,期日,メール,空の日付\n"
            "A,新規,営業部,3名,未定,2026-12-20 10:00,可,85000,2026/12/20,a@example.com,\n"
            "B,継続,開発部,5名,2026/12/24,2026-12-21 09:30,不可,1000,2026/12/24,b@example.com,\n"
            "C,新規,営業部,3名,2026/12/25,2026-12-22 09:30,可,2000,2026/12/25,c@example.com,\n"
        )
        app, rows, report = compile_and_parse_csv(source.encode(), app_slug="kintone")
        self.assertEqual(
            {f.label: f.type for f in app.fields},
            {"件名": "text", "売上区分": "select", "費用負担部門": "select", "参加人数": "select",
             "納期": "text", "回答期限日時": "text", "メール送信可否": "select",
             "金額": "currency", "期日": "date", "メール": "email", "空の日付": "date"},
        )
        self.assertEqual(app.fields[1].options, ["新規", "継続"])
        self.assertEqual(len(report["warnings"]), 6)
        self.assertIn("「納期」は2行目の値「未定」", report["warnings"][3])
        labels = {f.key: f.label for f in app.fields}
        first = {labels[k]: v for k, v in rows[0].items()}
        self.assertEqual(
            first,
            {"件名": "A", "売上区分": "新規", "費用負担部門": "営業部", "参加人数": "3名", "納期": "未定",
             "回答期限日時": "2026-12-20 10:00", "メール送信可否": "可", "金額": 85000,
             "期日": "2026-12-20", "メール": "a@example.com"},
        )
        self.store.import_app(app, rows)
        self.assertEqual(len(self.store.list_records("kintone")), 3)
        # Single-row columns cannot qualify as select and fall back to text.
        app, _, _ = compile_and_parse_csv("売上区分,費用負担部門\n新規,営業部\n".encode())
        self.assertEqual([f.type for f in app.fields], ["select", "text"])
        # Subtable exports would silently duplicate records; genuine errors name the row/column.
        for raw, message in (
            ("レコードの開始行,件名,明細\n*,A,1\n,,2\n*,B,3\n", "サブテーブル"),
            ("件名,件名\nA,B\n", "ヘッダー「件名」が重複"),
            ("件名,\nA,B\n", "2列目のヘッダーが空"),
            ("件名,金額\nA,1\n\nB\n", "4行目の列数（1列）"),
            ('件名\n"A\n', "CSV の書式"),
            ("レコード番号\n1\n", "取り込める列がありません"),
        ):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                compile_and_parse_csv(raw.encode())

    def test_byok_accepts_only_valid_specs_and_evidenced_writable_fields(self):
        app = preset("quote")
        unsafe = app.to_dict()
        unsafe["fields"][-2]["formula"] = "amount.__class__"
        proposals = iter(
            [
                dict(app.to_dict(), name="提案"),
                unsafe,
                {
                    "title": {"value": "特注", "snippet": "特注"},
                    "notes": {"value": "確認", "snippet": "absent"},
                    "amount": {"value": "invalid", "snippet": "特注"},
                    "tax": {"value": 0, "snippet": "特注"},
                    "extra": {"value": 1, "snippet": "特注"},
                },
            ]
        )

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                content = json.dumps(next(proposals))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.01,))
            thread.start()
            try:
                cfg = {"api_key": "synthetic", "base_url": f"http://127.0.0.1:{server.server_port}/v1"}
                self.assertEqual(compile_app_from_prompt("quote", llm_config=cfg).name, "提案")
                self.assertEqual(compile_app_from_prompt("quote", llm_config=cfg), app)
                result = extract_intake_draft(app, "特注", llm_config=cfg)
                self.assertEqual(result["extracted_data"], {"title": "特注"})
                self.assertEqual(result["field_confidence"], {"title": LLM_CONFIDENCE})
            finally:
                server.shutdown()
                thread.join()

    def test_crud_lookup_and_atomic_schema_revision(self):
        s = self.store
        s.create_app(preset("customer"))
        customer = s.create_record("customers", {"name": "初期名"})
        spec = preset("quote")
        spec.fields.append(FieldSpec("client", "参照", "lookup", lookup_app="customers", lookup_field="name"))
        s.create_app(spec)
        deal = s.create_record("deals", {"title": "冬の企画", "amount": 100, "client": customer.id})
        s.update_record("customers", customer.id, {"name": "変更後"})
        updated = s.update_record("deals", deal.id, {"amount": 200})
        self.assertEqual(updated.lookup_display, {"client": "変更後"})
        self.assertEqual(s.list_audit_logs("deals", deal.id)[-1].comment, "金額: 100 -> 200")
        self.assertEqual(s.summary("deals")["totals"]["total"], 220)
        self.assertEqual(s.list_records("deals", search="変更後", limit=1), [updated])
        with self.assertRaises(ValueError):
            s.update_record("deals", deal.id, {"total": 1})
        with self.assertRaises(ValueError):
            s.delete_record("customers", customer.id)
        s.update_app(replace(spec, name="新見積"))
        with self.assertRaises(ValueError):
            s.update_app(replace(spec, fields=spec.fields + [FieldSpec("extra", "必須", required=True)]))
        self.assertEqual([v.version for v in s.list_app_versions("deals")], [1, 2])
        s.delete_record("deals", deal.id)
        s.delete_app("deals")
        self.assertEqual([a.slug for a in s.list_apps()], ["customers"])

    def test_approval_role_comment_and_audit_are_atomic(self):
        s = self.store
        s.create_app(preset("expense approval"))
        entry = s.create_record("approvals", {"title": "研修費", "amount": 30000})
        ref = ("approvals", entry.id)
        s.transition_record(*ref, "申請中")
        with self.assertRaises(PermissionError):
            s.transition_record(*ref, "確認済", role="member")
        with self.assertRaises(ValueError):
            s.transition_record(*ref, "差し戻し", role="admin", comment="　")
        with self.assertRaises(ValueError):
            s.transition_record(*ref, "承認済", role="admin")
        s.transition_record(*ref, "差し戻し", role="approver", actor="経理", comment="明細不足")
        history = s.list_audit_logs(*ref)
        self.assertEqual([e.to_status for e in history], ["下書き", "申請中", "差し戻し"])
        self.assertEqual(history[-1].comment, "明細不足")
        self.assertEqual(s.summary("approvals")["by_status"], {"差し戻し": 1})
        first, last = s.list_comments(*ref)
        self.assertTrue(first.system and last.system)
        reply = s.add_comment(*ref, "追記します", parent_id=last.id)
        self.assertEqual(reply.parent_id, last.id)
        with self.assertRaises(sqlite3.IntegrityError), s.db:
            s.db.execute("DELETE FROM audit_logs")
        # Confirmed and approved records are frozen until sent back.
        locked = s.create_record("approvals", {"title": "モニター", "amount": 48000})
        lref = ("approvals", locked.id)
        s.transition_record(*lref, "申請中")
        s.transition_record(*lref, "確認済", role="approver")
        for status in ("確認済", "承認済"):
            with self.subTest(status):
                with self.assertRaisesRegex(PermissionError, "差し戻し後に編集"):
                    s.update_record(*lref, {"amount": 9800000})
                with self.assertRaises(PermissionError):
                    s.delete_record(*lref)
                self.assertEqual(s.get_record(*lref).data["amount"], 48000)
            if status == "確認済":
                s.transition_record(*lref, "承認済", role="approver")
        s.update_record(*ref, {"amount": 31000, "reason": "明細を追加" + "x" * 600}, actor="申請者")
        diff = s.list_audit_logs(*ref)[-1]
        self.assertEqual((diff.action, diff.actor), ("record_updated", "申請者"))
        self.assertTrue(diff.comment.startswith("金額: 30000 -> 31000; 理由: （空） -> 明細を追加"))
        self.assertLessEqual(len(diff.comment), 500)
        history = s.list_audit_logs(*ref)
        # Fail the final write and check both prior writes rolled back.
        s.db.execute("""CREATE TEMP TRIGGER broken BEFORE INSERT ON comments
                         BEGIN SELECT RAISE(ABORT, 'failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            s.transition_record(*ref, "申請中")
        self.assertEqual(s.get_record(*ref).status, "差し戻し")
        self.assertEqual(s.list_audit_logs(*ref), history)

    def test_intake_requires_explicit_single_use_review(self):
        s = self.store
        app = s.create_app(preset("案件・見積管理 項目: メール、URL"))
        text = (
            "件名: 冬の企画\n顧客名: 見本商事\n金額: 12万円\n納期: 2026年12月25日\n"
            "メール: test@example.invalid\nURL: https://example.invalid"
        )
        draft = s.create_intake_draft(app.slug, text, llm_config=False)
        self.assertEqual(draft.status, "pending_review")
        self.assertEqual(
            draft.extracted_data,
            {
                "title": "冬の企画",
                "customer_name": "見本商事",
                "amount": 120000,
                "due_date": "2026-12-25",
                "email": "test@example.invalid",
                "url": "https://example.invalid",
            },
        )
        self.assertIn("12万円", draft.evidence_snippets["amount"])
        self.assertGreater(draft.field_confidence["amount"], 0)
        # The UI labels LLM_CONFIDENCE as "LLM候補"; offline rules must never use it.
        self.assertNotIn(LLM_CONFIDENCE, draft.field_confidence.values())
        other = s.create_intake_draft(app.slug, "Subject: x\nAmount: ¥120,000", llm_config=False)
        self.assertEqual(other.extracted_data["amount"], 120000)
        s.reject_intake_draft(other.id)
        with self.assertRaises(ValueError):
            s.approve_intake_draft(other.id)
        with self.assertRaises(ValueError):
            s.approve_intake_draft(draft.id, {"amount": "bad"})
        self.assertEqual(s.list_records(app.slug), [])
        record = s.approve_intake_draft(draft.id, {"amount": 100000})
        self.assertEqual(record.data["total"], 110000)
        self.assertEqual(s.get_intake_draft(draft.id).record_id, record.id)
        with self.assertRaises(ValueError):
            s.approve_intake_draft(draft.id)
        proposal = extract_intake_draft(preset("稟議"), "費目: 交通費", llm_config=False)
        self.assertEqual(proposal["extracted_data"]["category"], "交通費")

    def test_capability_is_write_only_scoped_and_revocable(self):
        s = self.store
        s.create_app(preset("稟議"))
        s.create_record("approvals", {"title": "社外秘", "amount": 15})
        token = s.create_public_form_token("approvals")
        self.assertNotIn(token, "\n".join(s.db.iterdump()))
        self.assertNotIn("社外秘", json.dumps(s.get_public_form_schema(token), ensure_ascii=False))
        data = {"title": "申請", "amount": 5}
        with self.assertRaises(ValueError):
            s.submit_public_form(token, data, honeypot="spam")
        with self.assertRaises(ValueError):
            s.submit_public_form(token, dict(data, status="承認済"))
        with self.assertRaises(ValueError):
            s.get_public_form_schema("wrong")
        self.assertEqual(s.submit_public_form(token, data), {"accepted": True})
        s.revoke_public_form_token(token)
        with self.assertRaises(ValueError):
            s.submit_public_form(token, data)
        self.assertEqual(s.summary("approvals")["by_status"], {"下書き": 2})

    def test_print_escapes_record_issuer_and_stamps(self):
        attack = "<script>alert(1)</script>"
        record = {"data": {"title": attack, "amount_10": 1000, "amount_8": 2000}}
        stamps = [{"actor": attack, "to_status": "承認済"}]
        profile = {"name": attack, "address": "東京都", "registration_number": "T1234567890123"}
        for (kind, title), with_profile in product(
            (("quote", "見積書"), ("invoice", "請求書"), ("approval", "稟議書"), ("generic", "汎用帳票")),
            (True, False),
        ):
            html = render_document_html(
                preset("quote"), record, company_profile=profile if with_profile else None,
                audit_events=stamps, template_kind=kind,
            )
            customer = kind in ("quote", "invoice")
            with self.subTest(kind=kind, profile=with_profile):
                self.assertIn(title, html)
                self.assertIn("@page { size: A4; margin: 16mm; }", html)
                self.assertNotIn("<script>", html)
                # Record title, issuer name and stamp actor (internal documents only).
                self.assertEqual(html.count("&lt;script&gt;"), 1 + with_profile + (not customer))
                self.assertEqual("適格請求書登録番号　T1234567890123" in html, customer and with_profile)
                self.assertEqual("インボイス）未対応" in html, customer and not with_profile)
                self.assertEqual("承認履歴" in html, not customer)
                if customer:
                    self.assertNotIn("未承認", html)
                else:
                    self.assertNotIn("適格請求書", html)
                    self.assertIn("<b>承認済</b>", html)
                self.assertNotIn("<div><br>", html)
                if kind == "invoice":
                    self.assertIn("¥3,260", html)
                    self.assertIn("¥160", html)
        self.assertIn("未承認", render_document_html(preset("稟議"), {"title": "x"}))
        quote = render_document_html(preset("quote"), {"amount": 180000, "tax": 18000, "total": 198000})
        self.assertIn("<th>消費税</th><td>¥18,000</td>", quote)
        self.assertIn("<th>税込合計</th><td>¥198,000</td>", quote)

    def test_demo_server_defaults_to_a_separate_database(self):
        self.assertEqual(parse_args(["serve", "--demo"]).db, DEMO_DB)
        self.assertNotEqual(DEMO_DB, DEFAULT_DB)
        for argv in (["serve"], ["seed-demo"], ["import-csv", "a.csv"]):
            self.assertEqual(parse_args(argv).db, DEFAULT_DB)
        for argv in (["--db", "x.db", "serve", "--demo"], ["serve", "--db", "x.db", "--demo"]):
            self.assertEqual(parse_args(argv).db, Path("x.db"))

    def test_seed_is_persistent_idempotent_and_exports_only_specs(self):
        token = self.store.seed_demo()["public_form_token"]
        with KumiBaseStore(self.path) as reopened:
            before = list(reopened.db.iterdump())
            reopened.seed_demo()
            self.assertEqual(list(reopened.db.iterdump()), before)
            self.assertEqual(len(reopened.list_intake_drafts(status="pending_review")), 2)
            self.assertTrue(reopened.list_records("deals")[0].lookup_display)
            self.assertTrue(reopened.get_public_form_schema(token))
            workspace = reopened.export_workspace_spec()
            self.assertEqual(
                {AppSpec.from_dict(a).slug for a in workspace["apps"]}, {"customers", "deals", "approvals"}
            )
            self.assertNotIn(token, json.dumps(workspace))

    def test_email_validation_matches_the_original_pattern_in_linear_time(self):
        field = FieldSpec("email", "メール", "email")
        # Every short string over the characters the original pattern distinguishes.
        for size in range(1, 7):
            for value in map("".join, product("a@. \u3000", repeat=size)):
                if not value.strip():
                    continue  # Blank values are handled before type validation.
                try:
                    field.validate(value)
                    valid = True
                except ValueError:
                    valid = False
                self.assertEqual(valid, bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value)), repr(value))
        for kind, value in (("email", "a@" + "." * 64000 + "@"), ("url", "https://a/" + "." * 64000 + " ")):
            started = time.perf_counter()
            with self.subTest(kind), self.assertRaises(ValueError):
                FieldSpec("value", "値", kind).validate(value)
            self.assertLess(time.perf_counter() - started, 0.1)  # The old pattern took 10 s.

    def test_pathological_inputs_stay_linear(self):
        # Each case took seconds with backtracking regexes or O(n^3) key dedup.
        colliding = ["a" + "".join(p) for p in product("!#$%&*+-./", repeat=4)][:2000]
        deals, inquiries = preset("案件"), preset("問い合わせ")
        cases = {
            "currency digit run": lambda: extract_intake_draft(deals, "9" * 16384, llm_config=False),
            "labeled amount spaces": lambda: extract_intake_draft(
                deals, "金額: x" + " " * 16384 + "x", llm_config=False
            ),
            "email token run": lambda: extract_intake_draft(inquiries, "a" * 16384, llm_config=False),
            "email dotted cell": lambda: compile_and_parse_csv(b"x\na@" + b"b." * 8192 + b"@"),
            "prompt whitespace": lambda: preset("項目: " + "、".join(colliding) + " \n" * 16384),
            "csv colliding headers": lambda: compile_and_parse_csv(
                ",".join(colliding[:500]).encode() + b"\n" + b"x," * 499 + b"x"
            )[2]["column_map"],
        }
        for name, case in cases.items():
            started = time.perf_counter()
            result = case()
            with self.subTest(name):
                self.assertLess(time.perf_counter() - started, 0.25)
        self.assertEqual(list(result.values()), ["a"] + [f"a_{i}" for i in range(2, 501)])
        started = time.perf_counter()
        with self.assertRaises(ValueError):
            compile_and_parse_csv(",".join(colliding).encode())
        self.assertLess(time.perf_counter() - started, 0.25)
        draft = extract_intake_draft(deals, "件名: 見本\n金額: ¥1,200,000\n納期: 2026/1/5", llm_config=False)
        self.assertEqual(draft["extracted_data"], {"title": "見本", "amount": 1200000, "due_date": "2026-01-05"})
        self.assertEqual(extract_intake_draft(deals, "見積 350万円", llm_config=False)["extracted_data"]["amount"], 3500000)

