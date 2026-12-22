"""Extract review evidence only. This module has no access to live storage."""

import re

from .compiler import _AMOUNT, _DATE, _EMAIL, _URL, _normalize, _proposal
from .models import AppSpec

# `field_confidence` keeps these fixed scores for API compatibility. They are
# source markers, not calibrated probabilities: the UI shows "ルール抽出" for
# offline regex scores and "LLM候補" only for LLM_CONFIDENCE.
RULE_LABELED_CONFIDENCE = 0.95
RULE_UNLABELED_CONFIDENCE = 0.75
LLM_CONFIDENCE = 0.6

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
    # The bare-number branch starts only at the start of a digit run (see compiler._AMOUNT).
    "currency": re.compile(r"[¥￥]\s*[\d,]+(?:\.\d+)?\s*万?円?|(?<![\d,])[\d,]+(?:\.\d+)?\s*(?:万円?|円)"),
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
        # A value runs to the next "label:" or line break. Locate the heads in
        # one pass instead of re-testing every label at each value character.
        heads = list(re.finditer(rf"({labels})[ \t]*[:：][ \t]*", raw_text, re.I))
        line_break = re.compile(r"[\r\n]")
        for head, following in zip(heads, heads[1:] + [None]):
            stop = following.start() if following else len(raw_text)
            newline = line_break.search(raw_text, head.end(), stop)
            end = newline.start() if newline else stop
            key = aliases.get(head[1].casefold())
            if key:
                labeled[key] = (raw_text[head.end():end].strip(" 、"), raw_text[head.start():end].strip())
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
            add(f, _normalize(f.type, value), snippet, RULE_LABELED_CONFIDENCE if key in labeled else RULE_UNLABELED_CONFIDENCE)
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
                add(fields[key], item["value"], item["snippet"], LLM_CONFIDENCE)
            except (TypeError, ValueError):
                warnings.append(f"LLM候補を除外: {key}")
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
