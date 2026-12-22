"""Extract review evidence only. This module has no access to live storage."""

import re

from .compiler import _AMOUNT, _DATE, _EMAIL, _URL, _normalize, _proposal
from .models import AppSpec

_ALIASES = {
    "title": ["件名", "案件名", "題名", "subject", "title"],
    "customer_name": ["顧客名", "会社名", "顧客", "customer", "client", "customer name"],
    "name": ["顧客名", "会社名", "氏名", "customer", "name"],
    "amount": ["金額", "見積金額", "費用", "amount", "price", "budget"],
    "due_date": ["納期", "期限", "due date", "deadline"],
    "email": ["メール", "メールアドレス", "e-mail", "email"],
    "url": ["URL", "ウェブサイト", "website"],
    "notes": ["備考", "notes"],
}
_PATTERNS = {
    "currency": re.compile(r"[¥￥]\s*[\d,]+(?:\.\d+)?\s*万?円?|[\d,]+(?:\.\d+)?\s*(?:万円?|円)"),
    "email": _EMAIL,
    "date": _DATE,
    "url": _URL,
}


def extract_intake_draft(
    app_spec: AppSpec, raw_text: str, *, source_label: str = "paste", llm_config=None
) -> dict:
    if not raw_text.strip():
        raise ValueError("Empty intake")
    fields = {f.key: f for f in app_spec.fields if f.type not in ("formula", "status", "lookup")}
    aliases = {}
    for f in fields.values():
        for alias in _ALIASES.get(f.key, []):
            aliases[alias.casefold()] = f.key
        aliases[f.key.casefold()] = aliases[f.label.casefold()] = f.key
    labels = "|".join(re.escape(s) for s in sorted(aliases, key=len, reverse=True))
    labeled = {}
    if labels:
        for match in re.finditer(
            rf"({labels})[ \t]*[:：][ \t]*(.*?)(?=({labels})[ \t]*[:：]|[\r\n]|$)", raw_text, re.I
        ):
            key = aliases.get(match[1].casefold())
            if key:
                labeled[key] = (match[2].strip(" 、"), match[0].strip())
    data, confidence, evidence, warnings = {}, {}, {}, []

    def add(f, value, snippet, score):
        f.validate(value)
        if (
            value is None
            or value == ""
            or not isinstance(snippet, str)
            or not snippet.strip()
            or snippet not in raw_text
        ):
            raise ValueError("Missing evidence")
        data[f.key] = value
        confidence[f.key] = score
        evidence[f.key] = snippet

    for key, f in fields.items():
        text, snippet = labeled.get(key, (raw_text, ""))
        pattern = _PATTERNS.get(f.type)
        if key in labeled and f.type in ("number", "currency"):
            pattern = _AMOUNT
        if f.options:
            options = [o for o in f.options if o in text]
            if not options:
                continue
            value = options if f.type == "multiselect" else max(options, key=len)
            snippet = snippet or text
        elif pattern:
            found = pattern.search(text)
            if not found:
                continue
            value = found[0].strip()
            snippet = snippet or found[0]
        elif snippet:
            value = text
        else:
            continue
        try:
            add(f, _normalize(f.type, value), snippet, 0.95 if key in labeled else 0.75)
        except ValueError:
            warnings.append(f"確認が必要です: {f.label}")

    proposal = _proposal(
        'Return JSON keyed by field key, each value {"value": typed value, '
        '"snippet": exact source substring}. Omit uncertain fields.',
        {"fields": [f.to_dict() for f in fields.values()], "text": raw_text},
        llm_config,
    )
    if isinstance(proposal, dict):
        for key, item in proposal.items():
            if (
                key not in fields
                or key in data
                or not isinstance(item, dict)
                or item.keys() != {"value", "snippet"}
            ):
                continue
            try:
                add(fields[key], item["value"], item["snippet"], 0.6)
            except (TypeError, ValueError):
                warnings.append(f"AI候補を除外: {key}")
    warnings.extend(
        f"未入力: {f.label}"
        for f in app_spec.fields
        if f.required and f.key not in data and f.type not in ("formula", "status")
    )
    return {
        "source_label": source_label,
        "extracted_data": data,
        "field_confidence": confidence,
        "evidence_snippets": evidence,
        "warnings": warnings,
    }
