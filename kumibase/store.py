"""Single-workspace SQLite store. Use one connection per worker thread."""

import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from functools import wraps
from itertools import islice
from pathlib import Path

from .compiler import compile_app_from_prompt
from .formula import evaluate_formula
from .intake import extract_intake_draft
from .models import AppSpec, AuditEvent, Comment, FieldSpec, IntakeDraft, PublicFormToken, Record

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS apps (
    slug TEXT PRIMARY KEY, spec TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_spec_versions (
    slug TEXT NOT NULL, version INTEGER NOT NULL, spec TEXT NOT NULL,
    PRIMARY KEY(slug, version)
);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_slug TEXT NOT NULL REFERENCES apps(slug) ON DELETE CASCADE,
    data TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_app ON records(app_slug, status);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    actor TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, system INTEGER NOT NULL,
    parent_id INTEGER REFERENCES comments(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY, app_slug TEXT NOT NULL, record_id INTEGER,
    action TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
    from_status TEXT NOT NULL, to_status TEXT NOT NULL, comment TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'immutable audit'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'immutable audit'); END;
CREATE TABLE IF NOT EXISTS public_form_tokens (
    token_hash TEXT PRIMARY KEY, app_slug TEXT NOT NULL REFERENCES apps(slug) ON DELETE CASCADE,
    created_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS intake_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_slug TEXT NOT NULL REFERENCES apps(slug) ON DELETE CASCADE,
    raw_text TEXT NOT NULL, proposal TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_review',
    created_at TEXT NOT NULL, record_id INTEGER
);
PRAGMA user_version=1;
COMMIT;
"""


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _write(method):
    """Lock before read/modify/write. Nested operations share the outer transaction."""

    @wraps(method)
    def atomic(self, *args, **kwargs):
        if self.db.in_transaction:
            return method(self, *args, **kwargs)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return method(self, *args, **kwargs)

    return atomic


LOCKED_STATUSES = ("確認済", "承認済")
_LOCKED = "確認済・承認済のレコードは編集できません。修正が必要な場合は差し戻し後に編集してください。"
_DIFF_LIMIT = 500


def _diff_value(value):
    if value is None or value == "" or value == []:
        return "（空）"
    if isinstance(value, bool):
        return "はい" if value else "いいえ"
    if isinstance(value, list):
        value = "、".join(str(v) for v in value)
    text = " ".join(str(value).split())
    return text if len(text) <= 40 else text[:39] + "…"


def _diff_summary(app, before, after, keys):
    labels = {f.key: f.label for f in app.fields}
    changes = [
        f"{labels.get(k, k)}: {_diff_value(before.get(k))} -> {_diff_value(after.get(k))}"
        for k in keys
        if before.get(k) != after.get(k)
    ]
    summary = "; ".join(changes) or "変更なし"
    return summary if len(summary) <= _DIFF_LIMIT else summary[: _DIFF_LIMIT - 1] + "…"


def _csv_cell(value):
    if isinstance(value, list):
        value = ", ".join(value)
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", value):
            return "'" + value
    return value


class KumiBaseStore:
    def __init__(self, db_path: str | Path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            self.close()
            raise ValueError("Unsupported database version")
        self.db.execute("PRAGMA journal_mode=WAL")
        if not version:
            self.db.executescript(_SCHEMA)

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        if row is None:
            raise ValueError("Not found")
        return row

    def _audit(self, slug, action, actor, record_id=None, before="", after="", comment=""):
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("Actor required")
        self.db.execute(
            """INSERT INTO audit_logs
            (app_slug,record_id,action,actor,created_at,from_status,to_status,comment)
            VALUES (?,?,?,?,?,?,?,?)""",
            (slug, record_id, action, actor, _now(), before, after, comment),
        )

    def list_audit_logs(self, app_slug, record_id=None):
        rows = self.db.execute(
            """SELECT * FROM audit_logs WHERE app_slug=?
            AND (? IS NULL OR record_id=?) ORDER BY id""",
            (app_slug, record_id, record_id),
        )
        return [AuditEvent.from_dict(dict(row)) for row in rows]

    def get_app(self, app_slug):
        row = self._one("SELECT spec FROM apps WHERE slug=?", app_slug)
        return AppSpec.from_dict(json.loads(row["spec"]))

    def list_apps(self):
        return [
            AppSpec.from_dict(json.loads(row[0]))
            for row in self.db.execute("SELECT spec FROM apps ORDER BY slug")
        ]

    def list_app_versions(self, app_slug):
        rows = self.db.execute("SELECT spec FROM app_spec_versions WHERE slug=? ORDER BY version", (app_slug,))
        return [AppSpec.from_dict(json.loads(row[0])) for row in rows]

    def _save_spec(self, spec):
        for f in spec.fields:
            if f.type == "lookup":
                target = self.get_app(f.lookup_app)
                if f.lookup_field not in target.field_map:
                    raise ValueError("Unknown lookup display field")
        version = self.db.execute(
            "SELECT COALESCE(MAX(version),0)+1 FROM app_spec_versions WHERE slug=?", (spec.slug,)
        ).fetchone()[0]
        app = replace(spec, version=version)
        encoded = _json(app.to_dict())
        self.db.execute("INSERT INTO app_spec_versions VALUES (?,?,?)", (app.slug, version, encoded))
        self.db.execute(
            "INSERT INTO apps VALUES (?,?) ON CONFLICT(slug) DO UPDATE SET spec=excluded.spec",
            (app.slug, encoded),
        )
        return app

    @_write
    def create_app(self, spec: AppSpec, *, actor="admin"):
        if self.db.execute("SELECT 1 FROM apps WHERE slug=?", (spec.slug,)).fetchone():
            raise ValueError("App already exists")
        app = self._save_spec(spec)
        self._audit(app.slug, "app_created", actor)
        return app

    def _references(self, slug):
        for app in self.list_apps():
            for f in app.fields:
                if f.lookup_app == slug:
                    yield app.slug, f

    @_write
    def update_app(self, spec: AppSpec, *, actor="admin"):
        previous = self.get_app(spec.slug)
        for _, f in self._references(spec.slug):
            if f.lookup_field not in spec.field_map:
                raise ValueError("Referenced field")
        app = self._save_spec(spec)
        for row in self.db.execute("SELECT * FROM records WHERE app_slug=?", (app.slug,)):
            data = self._inputs(previous, json.loads(row["data"]))
            status = row["status"]
            if app.workflow and not previous.workflow:
                status = app.workflow.initial_status
            updated = self._prepare(app, data, status)
            self.db.execute(
                "UPDATE records SET data=?,status=?,updated_at=? WHERE id=?",
                (_json(updated), status, _now(), row["id"]),
            )
        self.db.execute("UPDATE public_form_tokens SET revoked=1 WHERE app_slug=?", (app.slug,))
        self._audit(app.slug, "app_updated", actor)
        return app

    @_write
    def delete_app(self, app_slug, *, actor="admin"):
        self.get_app(app_slug)
        if any(self._references(app_slug)):
            raise ValueError("Referenced app")
        self.db.execute("DELETE FROM apps WHERE slug=?", (app_slug,))
        self._audit(app_slug, "app_deleted", actor)

    @staticmethod
    def _check_unlocked(app, record):
        if app.workflow and record.status in LOCKED_STATUSES:
            raise PermissionError(_LOCKED)

    @staticmethod
    def _inputs(app, data):
        return {f.key: data[f.key] for f in app.fields if f.type not in ("formula", "status") and f.key in data}

    def _lookups(self, app, data):
        display = {}
        for f in app.fields:
            if f.type == "lookup" and data.get(f.key):
                target = self._one(
                    "SELECT data FROM records WHERE app_slug=? AND id=?", f.lookup_app, data[f.key]
                )
                display[f.key] = json.loads(target["data"]).get(f.lookup_field, "")
        return display

    def _prepare(self, app, data, status):
        if not isinstance(data, dict) or data.keys() != self._inputs(app, data).keys():
            raise ValueError("Unknown or read-only field")
        if status not in (app.workflow.statuses if app.workflow else ["下書き"]):
            raise ValueError("Invalid status")
        result = data.copy()
        numbers = {}
        for f in app.fields:
            if f.type == "status":
                result[f.key] = status
            elif f.type != "formula":
                f.validate(data.get(f.key))
                if f.type in ("number", "currency"):
                    numbers[f.key] = data.get(f.key) or 0
        self._lookups(app, result)
        for f in app.fields:
            if f.type == "formula":
                value = evaluate_formula(f.formula, numbers)
                result[f.key] = value
                numbers[f.key] = int(value) if isinstance(value, bool) else value
        return result

    def _record(self, app, row):
        data = json.loads(row["data"])
        return Record(
            row["id"],
            app.slug,
            data,
            row["status"],
            row["created_at"],
            row["updated_at"],
            self._lookups(app, data),
        )

    def _insert(self, app, data, actor, status=None):
        initial = app.workflow.initial_status if app.workflow else "下書き"
        status = status or initial
        prepared = self._prepare(app, data, status)
        now = _now()
        cursor = self.db.execute(
            """INSERT INTO records(app_slug,data,status,created_at,updated_at)
                                    VALUES (?,?,?,?,?)""",
            (app.slug, _json(prepared), status, now, now),
        )
        self._audit(app.slug, "record_created", actor, cursor.lastrowid, after=status)
        return Record(cursor.lastrowid, app.slug, prepared, status, now, now, self._lookups(app, prepared))

    @_write
    def import_app(self, spec: AppSpec, rows: list[dict], *, actor="admin"):
        """Migrate historical statuses only into a newly created app, atomically."""
        app = self.create_app(spec, actor=actor)
        status_key = next((f.key for f in app.fields if f.type == "status"), None)
        for row in rows:
            data = row.copy()
            status = data.pop(status_key, None) if status_key else None
            self._insert(app, data, actor, status)
        return app

    @_write
    def create_record(self, app_slug, data, *, actor="member"):
        return self._insert(self.get_app(app_slug), data, actor)

    def get_record(self, app_slug, record_id):
        app = self.get_app(app_slug)
        return self._record(
            app, self._one("SELECT * FROM records WHERE app_slug=? AND id=?", app_slug, record_id)
        )

    def list_records(self, app_slug, *, status=None, search="", limit=None, offset=0):
        app = self.get_app(app_slug)
        if offset < 0 or (limit is not None and limit < 0):
            raise ValueError("Invalid page")
        sql = "SELECT * FROM records WHERE app_slug=? AND (? IS NULL OR status=?) ORDER BY id DESC"
        args = (app_slug, status, status)
        if not search:
            rows = self.db.execute(sql + " LIMIT ? OFFSET ?", (*args, -1 if limit is None else limit, offset))
            return [self._record(app, row) for row in rows]
        # Search displayed values, including current lookup labels, before pagination.
        needle = search.casefold()
        records = (self._record(app, row) for row in self.db.execute(sql, args))
        matches = (
            r
            for r in records
            if any(needle in str(v).casefold() for v in {**r.data, **r.lookup_display}.values())
        )
        return list(islice(matches, offset, None if limit is None else offset + limit))

    def summary(self, app_slug):
        app = self.get_app(app_slug)
        records = self.list_records(app_slug)
        totals = {
            f.key: sum(r.data.get(f.key) or 0 for r in records)
            for f in app.fields
            if f.type in ("number", "currency", "formula")
        }
        return {"count": len(records), "by_status": dict(Counter(r.status for r in records)), "totals": totals}

    @_write
    def update_record(self, app_slug, record_id, data, *, actor="member"):
        if not isinstance(data, dict):
            raise ValueError("Expected field values")
        app = self.get_app(app_slug)
        record = self.get_record(app_slug, record_id)
        self._check_unlocked(app, record)
        merged = self._inputs(app, record.data)
        merged.update(data)
        prepared = self._prepare(app, merged, record.status)
        self.db.execute(
            "UPDATE records SET data=?,updated_at=? WHERE id=?", (_json(prepared), _now(), record_id)
        )
        comment = _diff_summary(app, record.data, prepared, data)
        self._audit(app_slug, "record_updated", actor, record_id, comment=comment)
        return self.get_record(app_slug, record_id)

    @_write
    def delete_record(self, app_slug, record_id, *, actor="member"):
        record = self.get_record(app_slug, record_id)
        self._check_unlocked(self.get_app(app_slug), record)
        for slug, f in self._references(app_slug):
            rows = self.db.execute("SELECT data FROM records WHERE app_slug=?", (slug,))
            if any(json.loads(row[0]).get(f.key) == record.id for row in rows):
                raise ValueError("Referenced record")
        self.db.execute("DELETE FROM records WHERE id=?", (record_id,))
        self._audit(app_slug, "record_deleted", actor, record.id)

    @_write
    def transition_record(self, app_slug, record_id, to_status, *, actor="member", role="member", comment=""):
        app = self.get_app(app_slug)
        record = self.get_record(app_slug, record_id)
        edge = (
            next(
                (
                    t
                    for t in app.workflow.transitions
                    if t.from_status == record.status and t.to_status == to_status
                ),
                None,
            )
            if app.workflow
            else None
        )
        if edge is None:
            raise ValueError("Transition not allowed")
        if role not in edge.roles:
            raise PermissionError("現在のロールではこの操作はできません")
        if not isinstance(comment, str) or (
            (edge.require_comment or to_status == "差し戻し") and not comment.strip()
        ):
            raise ValueError("Comment required")
        for f in app.fields:
            if f.type == "status":
                record.data[f.key] = to_status
        self.db.execute(
            "UPDATE records SET data=?,status=?,updated_at=? WHERE id=?",
            (_json(record.data), to_status, _now(), record.id),
        )
        self._audit(app_slug, "transition", actor, record.id, record.status, to_status, comment)
        body = f"{record.status} → {to_status} {comment}".strip()
        self._comment(record.id, actor, body, system=True)
        return self.get_record(app_slug, record.id)

    def _comment(self, record_id, actor, body, system=False, parent_id=None):
        if parent_id is not None:
            self._one("SELECT id FROM comments WHERE record_id=? AND id=?", record_id, parent_id)
        now = _now()
        cursor = self.db.execute(
            """INSERT INTO comments(record_id,actor,body,created_at,system,parent_id)
                                    VALUES (?,?,?,?,?,?)""",
            (record_id, actor, body, now, system, parent_id),
        )
        return Comment(cursor.lastrowid, record_id, actor, body, now, system, parent_id)

    @_write
    def add_comment(self, app_slug, record_id, body, *, actor="member", parent_id=None):
        record = self.get_record(app_slug, record_id)
        return self._comment(record.id, actor, body, parent_id=parent_id)

    def list_comments(self, app_slug, record_id):
        self.get_record(app_slug, record_id)
        rows = self.db.execute("SELECT * FROM comments WHERE record_id=? ORDER BY id", (record_id,))
        return [Comment.from_dict(dict(row, system=bool(row["system"]))) for row in rows]

    @staticmethod
    def _digest(token):
        if not isinstance(token, str) or not token:
            raise ValueError("Invalid token")
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def _public_fields(app):
        return {f.key: f for f in app.fields if f.type not in ("status", "lookup", "formula")}

    @_write
    def create_public_form_token(self, app_slug):
        app = self.get_app(app_slug)
        if any(f.required and f.type == "lookup" for f in app.fields):
            raise ValueError("Public forms cannot supply lookups")
        token = secrets.token_urlsafe(32)
        form = PublicFormToken(app_slug, self._digest(token), _now())
        self.db.execute(
            "INSERT INTO public_form_tokens(token_hash,app_slug,created_at) VALUES (?,?,?)",
            (form.token_hash, form.app_slug, form.created_at),
        )
        return token

    @_write
    def revoke_public_form_token(self, token):
        self.db.execute("UPDATE public_form_tokens SET revoked=1 WHERE token_hash=?", (self._digest(token),))

    def _form_app(self, token):
        row = self._one(
            "SELECT app_slug FROM public_form_tokens WHERE token_hash=? AND revoked=0", self._digest(token)
        )
        return self.get_app(row[0])

    def get_public_form_schema(self, token):
        app = self._form_app(token)
        return {
            "name": app.name,
            "fields": [
                {"key": f.key, "label": f.label, "type": f.type, "required": f.required, "options": f.options}
                for f in self._public_fields(app).values()
            ],
        }

    @_write
    def submit_public_form(self, token, data, *, honeypot=""):
        app = self._form_app(token)
        if honeypot or not isinstance(data, dict) or not data.keys() <= self._public_fields(app).keys():
            raise ValueError("Invalid submission")
        self._insert(app, data, "public_form")
        return {"accepted": True}

    def create_intake_draft(self, app_slug, raw_text, *, source_label="paste", llm_config=None):
        app = self.get_app(app_slug)
        proposal = extract_intake_draft(app, raw_text, source_label=source_label, llm_config=llm_config)
        return self._stage(app, raw_text, proposal)

    @_write
    def _stage(self, app, raw_text, proposal):
        if self.get_app(app.slug).version != app.version:
            raise ValueError("App changed during extraction")
        cursor = self.db.execute(
            """INSERT INTO intake_drafts(app_slug,raw_text,proposal,created_at)
                                    VALUES (?,?,?,?)""",
            (app.slug, raw_text, _json(proposal), _now()),
        )
        return self.get_intake_draft(cursor.lastrowid)

    @staticmethod
    def _draft(row):
        values = dict(row)
        return IntakeDraft.from_dict({**json.loads(values.pop("proposal")), **values})

    def get_intake_draft(self, draft_id):
        return self._draft(self._one("SELECT * FROM intake_drafts WHERE id=?", draft_id))

    def list_intake_drafts(self, app_slug=None, *, status=None):
        rows = self.db.execute(
            """SELECT * FROM intake_drafts WHERE (? IS NULL OR app_slug=?)
                                  AND (? IS NULL OR status=?) ORDER BY id""",
            (app_slug, app_slug, status, status),
        )
        return [self._draft(row) for row in rows]

    def _pending(self, draft_id):
        draft = self.get_intake_draft(draft_id)
        if draft.status != "pending_review":
            raise ValueError("Draft already reviewed")
        return draft

    @_write
    def approve_intake_draft(self, draft_id, edited_data=None, *, actor="reviewer"):
        draft = self._pending(draft_id)
        data = {**draft.extracted_data, **(edited_data or {})}
        record = self.create_record(draft.app_slug, data, actor=actor)
        self.db.execute(
            "UPDATE intake_drafts SET status='approved',record_id=? WHERE id=?", (record.id, draft.id)
        )
        self._audit(draft.app_slug, "intake_approved", actor, record.id, comment=f"draft #{draft.id}")
        return record

    @_write
    def reject_intake_draft(self, draft_id, *, actor="reviewer", reason=""):
        draft = self._pending(draft_id)
        self.db.execute("UPDATE intake_drafts SET status='rejected' WHERE id=?", (draft.id,))
        self._audit(draft.app_slug, "intake_rejected", actor, comment=f"draft #{draft.id} {reason}".strip())
        return self.get_intake_draft(draft.id)

    def export_records_csv(self, app_slug, encoding="utf-8-sig"):
        if encoding not in ("cp932", "utf-8-sig", "utf-8"):
            raise ValueError("Unsupported CSV encoding")
        app = self.get_app(app_slug)
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        status = app.workflow and not any(f.type == "status" for f in app.fields)
        writer.writerow([_csv_cell(f.label) for f in app.fields] + (["ステータス"] if status else []))
        for record in self.list_records(app_slug):
            values = {**record.data, **record.lookup_display}
            writer.writerow(
                [_csv_cell(values.get(f.key)) for f in app.fields]
                + ([_csv_cell(record.status)] if status else [])
            )
        return stream.getvalue().encode(encoding)

    def export_workspace_spec(self):
        return {"schema_version": 1, "apps": [app.to_dict() for app in self.list_apps()]}

    @_write
    def seed_demo(self):
        """Synthetic fixtures only. Return the plaintext form capability once."""
        existing = {app.slug for app in self.list_apps()}
        demo = {"customers", "deals", "approvals"}
        if demo <= existing:
            return {"public_form_token": None}
        if demo & existing:
            raise ValueError("Demo slug in use")

        def preset(prompt):
            return compile_app_from_prompt(prompt, llm_config=False)

        self.create_app(replace(preset("顧客"), name="顧客マスタ"))
        deals = preset("見積")
        deals.fields.insert(
            2, FieldSpec("customer_id", "顧客参照", "lookup", lookup_app="customers", lookup_field="name")
        )
        self.create_app(deals)
        approvals = preset("稟議")
        approvals.fields.append(
            FieldSpec("deal_id", "関連案件", "lookup", lookup_app="deals", lookup_field="title")
        )
        self.create_app(approvals)

        def seed_deal(i, name, title, amount):
            customer = self.create_record("customers", {"name": name, "email": f"demo{i}@example.invalid"})
            deal = self.create_record(
                "deals",
                {"title": title, "customer_id": customer.id, "amount": amount, "due_date": f"2026-12-2{i}"},
            )
            self.add_comment("deals", deal.id, "見積の内容を確認してください。", actor="営業")
            return deal

        seed_deal(1, "見本商事株式会社", "展示会ブース設計", 320000)
        photo = seed_deal(2, "合同会社架空工房", "商品撮影", 85000)
        entry = self.create_record(
            "approvals", {"title": "会議用モニター購入", "amount": 48000, "category": "備品"}
        )
        self.transition_record("approvals", entry.id, "申請中", actor="総務")
        self.transition_record("approvals", entry.id, "確認済", actor="経理", role="approver", comment="予算内")
        self.create_record(
            "approvals",
            {"title": "撮影現地調査交通費", "amount": 6400, "category": "交通費", "deal_id": photo.id},
        )
        self.create_intake_draft(
            "deals",
            "件名: パンフレット制作\n顧客名: 見本商事株式会社\n金額: 12万円\n納期: 2026年12月25日",
            source_label="デモメール",
            llm_config=False,
        )
        self.create_intake_draft(
            "approvals", "件名: 研修用備品\n金額: ¥18,000", source_label="デモメモ", llm_config=False
        )
        return {"public_form_token": self.create_public_form_token("deals")}
