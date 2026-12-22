"""Local KumiBase CLI."""

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

from .compiler import compile_and_parse_csv, compile_app_from_prompt
from .documents import render_document_html
from .models import ROLES, TITLES
from .store import KumiBaseStore

DEFAULT_DB = Path("kumibase.db")
# Synthetic demo data must never land in (or reset) the real default workspace.
DEMO_DB = Path("kumibase_demo.db")


def _parser():
    parser = argparse.ArgumentParser(prog="kumibase")
    parser.add_argument("--db", type=Path, default=None, help=f"SQLite path (default: {DEFAULT_DB})")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("serve", help="Run a trusted single-team workspace without authentication")
    server.add_argument("--db", type=Path, default=argparse.SUPPRESS, help=f"With --demo: {DEMO_DB}")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8765)
    server.add_argument("--demo", action="store_true", help="Seed an empty workspace with synthetic data")
    server.add_argument("--role", choices=ROLES, help="Lock the workflow persona (default: switchable)")
    seed = commands.add_parser("seed-demo", help="Seed an empty workspace with synthetic data")
    seed.add_argument("--db", type=Path, default=argparse.SUPPRESS, help=f"SQLite path (default: {DEMO_DB})")
    compile_cmd = commands.add_parser("compile")
    compile_cmd.add_argument("prompt")
    compile_cmd.add_argument("--save", action="store_true", help="Create the app in the workspace")
    migrate = commands.add_parser("import-csv")
    migrate.add_argument("path", type=Path)
    migrate.add_argument("--name", default="")
    migrate.add_argument("--slug", default="")
    intake = commands.add_parser("intake")
    intake.add_argument("app")
    intake.add_argument("text", nargs="?", help="Omit to read stdin")
    export = commands.add_parser("export-csv")
    export.add_argument("app")
    export.add_argument("--encoding", choices=("utf-8-sig", "cp932"), default="utf-8-sig")
    render = commands.add_parser("render-doc")
    render.add_argument("app")
    render.add_argument("record_id", type=int)
    render.add_argument("--kind", choices=TITLES)
    for command in (export, render):
        command.add_argument("-o", "--output", type=Path)
    return parser


def _run(args):
    if args.command == "serve":
        from .server import serve

        return serve(args.db, host=args.host, port=args.port, demo=args.demo, role=args.role)
    if args.command == "compile":
        app = compile_app_from_prompt(args.prompt)
        if not args.save:
            return app.to_dict()
    if args.command == "seed-demo":
        from .api_service import seed_demo_file

        return seed_demo_file(args.db)
    with KumiBaseStore(args.db) as store:
        if args.command == "compile":
            return store.create_app(app).to_dict()
        if args.command == "import-csv":
            spec, rows, report = compile_and_parse_csv(
                args.path.read_bytes(), app_name=args.name, app_slug=args.slug
            )
            store.import_app(spec, rows)
            return {"slug": spec.slug, **report}
        if args.command == "intake":
            return store.create_intake_draft(args.app, args.text or sys.stdin.read()).to_dict()
        if args.command == "export-csv":
            content = store.export_records_csv(args.app, args.encoding)
        else:
            content = render_document_html(
                store.get_app(args.app),
                store.get_record(args.app, args.record_id).to_dict(),
                audit_events=store.list_audit_logs(args.app, args.record_id),
                template_kind=args.kind,
            ).encode()
        if args.output:
            args.output.write_bytes(content)
        else:
            sys.stdout.buffer.write(content)


def parse_args(argv=None):
    args = _parser().parse_args(argv)
    if args.db is None:
        demo = args.command == "seed-demo" or (args.command == "serve" and args.demo)
        args.db = DEMO_DB if demo else DEFAULT_DB
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        result = _run(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, csv.Error, sqlite3.Error) as exc:
        print(f"kumibase: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
