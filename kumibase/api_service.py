"""Transport-independent HTTP contract for a single KumiBase workspace."""

import base64
import csv
import hashlib
import json
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .compiler import CSVImportError, compile_and_parse_csv, compile_app_from_prompt
from .documents import _STYLE, render_document_html
from .models import ROLES, AppSpec
from .store import KumiBaseStore

UI = Path(__file__).with_name("ui")
ASSETS = {"app.js": "text/javascript", "styles.css": "text/css"}
DEMO_LIMIT = 256 * 1024
# Only a DB created for this demo can ever be reset.
DEMO_ID = 0x4B42444D
_PRINT_HASH = base64.b64encode(hashlib.sha256(_STYLE.encode()).digest()).decode()
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self'; "
        f"style-src 'self' 'sha256-{_PRINT_HASH}'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "Cache-Control": "no-store",
}


@dataclass
class Response:
    body: bytes
    content_type: str = "text/html; charset=utf-8"
    status: int = 200
    headers: dict = field(default_factory=dict)


def _encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False).encode()


def json_response(data, status=200):
    return Response(_encode(data), "application/json", status)


def error(status, message):
    return json_response({"error": message}, status)


def _text(payload, key, default=None):
    value = payload.get(key, default)
    if not isinstance(value, str):
        raise ValueError("Invalid input")
    return value


def _reset(store):
    # SQLite backup replaces all tables atomically, even with WAL readers.
    with KumiBaseStore(":memory:") as fresh:
        fresh.seed_demo()
        fresh.db.execute(f"PRAGMA application_id={DEMO_ID}")
        fresh.db.backup(store.db)


def _is_blank(db):
    """Neither marked for another purpose nor ever given a table."""
    return not (
        db.execute("PRAGMA application_id").fetchone()[0]
        or db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    )


def seed_demo_file(db_path):
    """Seed a workspace, making it resettable only if this call created its first tables."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db:
        blank = _is_blank(db)
    with KumiBaseStore(db_path) as store, store.db:
        store.db.execute("BEGIN IMMEDIATE")
        # Every app and record leaves an audit entry, so this catches a process that got in first.
        used = store.db.execute("SELECT 1 FROM audit_logs LIMIT 1").fetchone()
        result = store.seed_demo()
        if blank and not used:
            store.db.execute(f"PRAGMA application_id={DEMO_ID}")
        return result


def _newest(entries, room):
    """Return how many of the last entries fit in room bytes of a JSON array, and their size."""
    count = used = 0
    for entry in reversed(entries):
        size = len(_encode(entry)) + 2
        if used + size > room:
            break
        count += 1
        used += size
    return count, used


def _detail(store, ref, limit):
    """A record with its history. Only the oldest history is left out to stay below limit bytes."""
    comments = [c.to_dict() for c in store.list_comments(*ref)]
    audit = [e.to_dict() for e in store.list_audit_logs(*ref)]

    def build(kept_comments, kept_audit):
        omitted = {"comments": len(comments) - kept_comments, "audit": len(audit) - kept_audit}
        return {
            "record": record,
            "comments": comments[omitted["comments"]:],
            "audit": audit[omitted["audit"]:],
            "history_omitted": omitted,
        }

    record = store.get_record(*ref).to_dict()
    result = build(len(comments), len(audit))
    if limit is None or len(_encode(result)) < limit:
        return result
    # Each list may use half of the room, plus whatever the other one leaves.
    room = limit - 1 - len(_encode(build(0, 0)))
    _, used = _newest(audit, room // 2)
    kept_comments, used = _newest(comments, room - used)
    kept_audit, _ = _newest(audit, room - used)
    return build(kept_comments, kept_audit)


def _document(store, ref, kind, limit):
    app, record = store.get_app(ref[0]), store.get_record(*ref)
    events = store.list_audit_logs(*ref)

    def render(events):
        return render_document_html(app, record, audit_events=events, template_kind=kind).encode()

    doc = render(events)
    if limit is None or len(doc) < limit:
        return doc
    stamps = [e for e in events if e.action == "transition"]

    def newest(count):
        note = f"容量の都合により、古い履歴{len(stamps) - count:,}件を省略しています。"
        return render([{"to_status": "以前の履歴", "comment": note}, *stamps[len(stamps) - count:]])

    # Find the largest number of stamps that fits; everything else in the document is kept.
    low, high = 0, len(stamps)
    while high - low > 1:
        middle = (low + high) // 2
        if len(newest(middle)) < limit:
            low = middle
        else:
            high = middle
    return newest(low)


def _workspace(store, demo, hosted, roles):
    apps = []
    pending = 0
    for app in store.list_apps():
        counts = dict(store.db.execute(
            "SELECT status, count(*) FROM records WHERE app_slug=? GROUP BY status", (app.slug,)
        ))
        waiting = sum(counts.get(s, 0) for s in ("申請中", "確認済"))
        pending += waiting
        apps.append({"spec": app.to_dict(), "count": sum(counts.values()), "pending": waiting})
    drafts = store.db.execute("SELECT count(*) FROM intake_drafts WHERE status='pending_review'").fetchone()[0]
    return {
        "apps": apps, "demo": demo, "hosted": hosted, "roles": roles,
        "summary": {"apps": len(apps), "records": sum(a["count"] for a in apps),
                    "pending_approvals": pending, "pending_drafts": drafts},
    }


def _record(store, slug, record_id, action, method, payload, role, query, limit):
    ref = (slug, record_id)
    if method == "GET" and not action:
        return _detail(store, ref, limit)
    if method == "GET" and action == "document":
        return Response(_document(store, ref, query.get("kind"), limit))
    if method == "PATCH" and not action:
        return store.update_record(*ref, payload.get("data"), actor=role).to_dict()
    if method == "POST" and action == "comments":
        return store.add_comment(*ref, _text(payload, "body"), actor=role).to_dict()
    if method == "POST" and action == "transition":
        return store.transition_record(
            *ref, _text(payload, "to_status"), actor=role, role=role, comment=_text(payload, "comment", "")
        ).to_dict()
    return error(404, "Not found")


class Workspace:
    # A record's detail and documents leave out old history to stay below this many bytes.
    response_limit = None

    def __init__(self, db_path, *, demo=False, hosted=False, role=None):
        if role is not None and role not in ROLES:
            raise ValueError("Unknown operator role")
        self.db_path = Path(db_path)
        self.demo = demo or hosted
        self.hosted = hosted
        self.roles = [role] if role else ROLES
        self.body_limit = DEMO_LIMIT if hosted else 16 * 1024 * 1024

    @contextmanager
    def connect(self):
        # Check before KumiBaseStore creates tables or sets the schema version.
        # Never claim an existing database for the public demo or enable its reset.
        resettable = False
        if self.demo:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.db_path)) as db:
                app_id = db.execute("PRAGMA application_id").fetchone()[0]
                if _is_blank(db):
                    db.execute(f"PRAGMA application_id={DEMO_ID}")
                    app_id = DEMO_ID
                resettable = app_id == DEMO_ID
                if self.hosted and not resettable:
                    raise PermissionError("デモ専用のデータベースが必要です")
        with KumiBaseStore(self.db_path) as store:
            if self.demo and not store.db.execute("SELECT 1 FROM apps LIMIT 1").fetchone():
                store.seed_demo()
            yield store, resettable

    def handle(self, method, path, query, body=b"", content_type=""):
        if len(body) > self.body_limit:
            return error(413, "Payload too large")
        try:
            if method == "GET":
                if path in ("/", "/kumibase", "/kumibase/"):
                    return self._page("index.html")
                if path.startswith("/kumibase/assets/"):
                    name = path.removeprefix("/kumibase/assets/")
                    if name in ASSETS:
                        return Response((UI / name).read_bytes(), ASSETS[name] + "; charset=utf-8")
                    return error(404, "Not found")
            if body and content_type.split(";")[0].strip().lower() != "application/json":
                return error(415, "Expected application/json")
            payload = json.loads(body.decode()) if body else {}
            if not isinstance(payload, dict):
                raise ValueError("Object required")
            with self.connect() as (store, demo):
                result = self._dispatch(store, demo, method, path, query, payload)
                return result if isinstance(result, Response) else json_response(result)
        except PermissionError as exc:
            # KumiBase raises PermissionError with user-facing Japanese text only.
            # OS errors carry an errno and may name local paths, so never echo them.
            message = str(exc) if exc.errno is None else ""
            return error(403, message or "操作が許可されていません")
        except (ValueError, csv.Error) as exc:
            if isinstance(exc, CSVImportError):
                return error(422, str(exc))
            if str(exc) == "Not found":
                return error(404, "Not found")
            if str(exc) in ("App already exists", "Draft already reviewed"):
                return error(409, str(exc))
            if str(exc) == "Comment required":
                return error(422, "差し戻しにはコメントが必要です")
            if isinstance(exc, UnicodeEncodeError) and exc.encoding == "cp932":
                return error(422, "Shift-JIS に変換できません。UTF-8 を選択してください")
            return error(422, "入力内容または形式を確認してください")
        except (TypeError, RecursionError, OverflowError):
            return error(422, "Invalid input")
        except (OSError, sqlite3.Error):
            return error(503, "Workspace unavailable")

    def _page(self, name):
        html = (UI / name).read_text(encoding="utf-8")
        if self.hosted:
            html = html.replace('id="warning" hidden', 'id="warning"')
        return Response(html.encode())

    def _dispatch(self, store, demo, method, path, query, payload):
        form = re.fullmatch(r"/(?:kumibase/)?f/([^/]+)", path)
        if form and method == "GET":
            store.get_public_form_schema(form[1])
            return self._page("public_form.html")
        if not path.startswith("/api/kumibase/"):
            return error(404, "Not found")
        route = path.removeprefix("/api/kumibase/")
        public = re.fullmatch(r"public-forms/([^/]+)", route)
        if public:
            if method == "GET":
                return store.get_public_form_schema(public[1])
            if method == "POST":
                receipt = store.submit_public_form(
                    public[1], payload.get("data"), honeypot=_text(payload, "honeypot", "")
                )
                return {**receipt, "receipt_id": secrets.token_hex(8)}
            return error(405, "Method not allowed")

        # These are operator-enabled simulation personas, never authenticated identities.
        requested = payload.get("role", self.roles[0])
        role = next((allowed for allowed in self.roles if requested == allowed), None)
        if role is None:
            raise PermissionError
        llm_config = False if self.demo else None
        if method == "GET" and route == "workspace":
            return _workspace(store, demo, self.hosted, self.roles)
        if method == "POST" and route == "demo/reset":
            if not demo:
                raise PermissionError
            _reset(store)
            return _workspace(store, demo, self.hosted, self.roles)
        if method == "POST" and route == "compile":
            return compile_app_from_prompt(_text(payload, "prompt"), llm_config=llm_config).to_dict()
        if method == "POST" and route == "apps":
            return store.create_app(AppSpec.from_dict(payload.get("spec")), actor=role).to_dict()
        if method == "POST" and route in ("csv/preview", "csv/import"):
            if "csv_base64" in payload:
                if self.hosted:
                    raise PermissionError
                raw = base64.b64decode(_text(payload, "csv_base64"), validate=True)
            else:
                raw = _text(payload, "csv").encode()
            spec, rows, report = compile_and_parse_csv(
                raw, app_name=_text(payload, "name", ""), app_slug=_text(payload, "slug", "")
            )
            if route == "csv/import":
                return store.import_app(spec, rows, actor=role).to_dict()
            return {"spec": spec.to_dict(), "report": report, "sample": rows[:3]}
        if method == "GET" and route == "drafts":
            return [d.to_dict() for d in store.list_intake_drafts(status="pending_review")]
        draft = re.fullmatch(r"drafts/([0-9]+)/(approve|reject)", route)
        if method == "POST" and draft:
            if draft[2] == "approve":
                return store.approve_intake_draft(int(draft[1]), payload.get("data"), actor=role).to_dict()
            return store.reject_intake_draft(int(draft[1]), actor=role).to_dict()
        app = re.fullmatch(r"apps/([a-z][a-z0-9_-]*)/(.+)", route)
        if app:
            slug, action = app.groups()
            if method == "GET" and action == "records":
                return [r.to_dict() for r in store.list_records(
                    slug, status=query.get("status"), search=query.get("search", "")
                )]
            if method == "GET" and action == "export.csv":
                encoding = query.get("encoding", "utf-8-sig")
                return Response(store.export_records_csv(slug, encoding), "text/csv", headers={
                    "Content-Disposition": f'attachment; filename="{slug}.csv"'
                })
            if method == "POST":
                if action == "records":
                    return store.create_record(slug, payload.get("data"), actor=role).to_dict()
                if action == "intake":
                    return store.create_intake_draft(
                        slug, _text(payload, "raw_text"), llm_config=llm_config
                    ).to_dict()
                if action == "public-forms":
                    return {"token": store.create_public_form_token(slug)}
                if action == "public-forms/revoke":
                    token = _text(payload, "token")
                    if store._form_app(token).slug != slug:
                        raise PermissionError
                    store.revoke_public_form_token(token)
                    return {"revoked": True}
            record = re.fullmatch(r"records/([0-9]+)(?:/([a-z]+))?", action)
            if record:
                return _record(store, slug, int(record[1]), record[2], method, payload, role, query,
                               self.response_limit)
        return error(404, "Not found")
