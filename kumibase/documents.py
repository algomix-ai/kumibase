"""Self-contained print previews. All user-supplied content is rendered as text."""

from decimal import ROUND_FLOOR, Decimal
from html import escape

from .models import TITLES, AppSpec, AuditEvent, Record

_STYLE = """
@page { size: A4; margin: 16mm; }
* { box-sizing: border-box; }
body { margin: auto; max-width: 178mm; color: #17334b; font: 11pt/1.7 "Yu Gothic", sans-serif; }
header, section { display: flex; justify-content: space-between; gap: 6mm; flex-wrap: wrap; }
header { border-top: 1.5mm solid; padding: 5mm 0; }
h1 { letter-spacing: .2em; font-size: 24pt; margin: 0; }
h2 { font-size: 12pt; margin-top: 8mm; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td { border-bottom: .25mm solid #b2c0cc; padding: 2mm; text-align: left; white-space: pre-wrap; }
th { background: #eef4f6; width: 30%; }
body { overflow-wrap: anywhere; }
tr, article, footer { break-inside: avoid; }
article { border: .4mm solid #a44031; padding: 2mm 4mm; color: #933926; text-align: center; }
footer { margin-top: 6mm; }
@media screen { body { padding: 8mm; } }
"""


def _text(value):
    if isinstance(value, list):
        value = "、".join(str(v) for v in value)
    return escape("" if value is None else str(value), quote=True)


def _yen(value):
    return f"¥{value:,}"


def _tax_table(data):
    # Explicit rate buckets are pre-tax bases. Otherwise use a single amount.
    if "amount_8" in data or "amount_10" in data:
        bases = {rate: data.get(f"amount_{rate}") or 0 for rate in (10, 8)}
    else:
        rate = data.get("tax_rate", 10)
        if rate not in (8, 10):
            raise ValueError("Unsupported tax rate")
        bases = {10: 0, 8: 0, rate: data.get("amount") or 0}
    rows = []
    total = 0
    for rate, amount in bases.items():
        if type(amount) not in (int, float):
            raise ValueError("Invalid tax base")
        base = Decimal(str(amount))
        tax = int((base * rate / 100).to_integral_value(rounding=ROUND_FLOOR))
        total += base + tax
        rows.append(f"<tr><th>{rate}%</th><td>{_yen(base)}</td><td>{_yen(tax)}</td></tr>")
    return f"""<footer><h2>消費税内訳</h2><table>
    <tr><th>税率</th><th>税抜金額</th><th>消費税額</th></tr>{"".join(rows)}
    <tr><th>税込合計</th><td colspan="2">{_yen(total)}</td></tr></table></footer>"""


def render_document_html(
    app_spec: AppSpec, record: dict, *, audit_events=None, company_profile=None, template_kind=None
) -> str:
    if isinstance(record, Record):
        record = record.to_dict()
    template = app_spec.document_template
    kind = template_kind or (template.kind if template else "generic")
    if kind not in TITLES:
        raise ValueError("Unknown template")
    title = template.title if template and template.kind == kind and template.title else TITLES[kind]
    profile = company_profile or {}
    company = profile.get("name", profile.get("company_name", ""))
    registration = profile.get("registration_number", profile.get("invoice_registration_number", ""))
    wrapped = isinstance(record.get("data"), dict)
    data = record["data"] if wrapped else record
    display = record.get("lookup_display", {}) if wrapped else {}
    rows = []
    for field in app_spec.fields:
        value = display.get(field.key, data.get(field.key))
        currency = field.type == "currency" or (field.type == "formula" and field.key in ("tax", "total"))
        if currency and type(value) in (int, float):
            value = _yen(value)
        rows.append(f"<tr><th>{_text(field.label)}</th><td>{_text(value)}</td></tr>")
    stamps = []
    for event in audit_events or ():
        if isinstance(event, AuditEvent):
            event = event.to_dict()
        if event.get("action", "transition") != "transition":
            continue
        stamps.append(f"""<article><b>{_text(event.get("to_status"))}</b><br>
            {_text(event.get("actor"))}<br>{_text(event.get("created_at"))}<br>
            {_text(event.get("comment"))}</article>""")
    customer_facing = kind in ("invoice", "quote")
    taxes = _tax_table(data) if customer_facing else ""
    issuer = [_text(v) for v in (company, profile.get("address")) if v]
    if customer_facing:
        # Never let a preview pass for a Qualified Invoice without a registration number.
        issuer.append(
            f"適格請求書登録番号　{_text(registration)}" if registration
            else "※適格請求書（インボイス）未対応の参考帳票です"
        )
        # Internal approval state is not printed on documents sent to customers.
        approvals = ""
    else:
        # Imported records can be approved without any history, so its absence says nothing about approval.
        approvals = f"""
<h2>承認履歴</h2><section>{"".join(stamps) or "KumiBase に承認履歴の記録はありません"}</section>"""
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>{_text(title)}</title><style>{_STYLE}</style></head>
<body><header><div><h1>{_text(title)}</h1>{_text(app_spec.name)} № {_text(record.get("id"))}</div>
<div>{"<br>".join(issuer)}</div></header>
<table>{"".join(rows)}</table>{taxes}{approvals}</body></html>"""
