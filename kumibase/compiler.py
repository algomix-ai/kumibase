"""Offline presets, CSV migration and optional OpenAI-compatible JSON proposals."""

import codecs
import csv
import io
import json
import os
import re
from datetime import date
from decimal import Decimal
from http.client import HTTPException
from urllib import request
from urllib.parse import urlsplit

from .models import AppSpec, DocumentTemplateSpec, FieldSpec, WorkflowSpec, WorkflowTransition


def approval_workflow():
    reviewers = ["approver", "admin"]
    return WorkflowSpec(
        ["下書き", "申請中", "確認済", "承認済", "差し戻し"],
        "下書き",
        [
            WorkflowTransition("下書き", "申請中"),
            WorkflowTransition("差し戻し", "申請中"),
            WorkflowTransition("申請中", "確認済", reviewers),
            WorkflowTransition("確認済", "承認済", reviewers),
            WorkflowTransition("申請中", "差し戻し", reviewers, True),
            WorkflowTransition("確認済", "差し戻し", reviewers, True),
        ],
    )


def _preset(prompt):
    title = FieldSpec("title", "件名", required=True)
    amount = FieldSpec("amount", "金額", "currency", True)
    customer = FieldSpec("customer_name", "顧客名")
    email = FieldSpec("email", "メール", "email")
    notes = FieldSpec("notes", "備考", "textarea")
    if re.search("稟議|経費|承認|expense|approval|reimbursement", prompt):
        return AppSpec(
            "approvals",
            "稟議・経費承認",
            [
                title,
                FieldSpec("applicant", "申請者"),
                amount,
                FieldSpec("category", "費目", "select", options=["交通費", "備品", "外注費", "その他"]),
                FieldSpec("reason", "理由", "textarea"),
            ],
            approval_workflow(),
            DocumentTemplateSpec("approval"),
        )
    if re.search("在庫|発注|inventory|stock|purchase order", prompt):
        return AppSpec(
            "inventory",
            "在庫・発注管理",
            [
                FieldSpec("product", "商品名", required=True),
                FieldSpec("quantity", "在庫数", "number"),
                FieldSpec("price", "単価", "currency"),
                FieldSpec("supplier", "仕入先"),
                notes,
            ],
        )
    if re.search("問い?合わ?せ|対応履歴|inquir|ticket|support|contact form", prompt):
        return AppSpec(
            "inquiries",
            "問い合わせ・対応履歴",
            [
                title,
                customer,
                email,
                FieldSpec("message", "内容", "textarea"),
                FieldSpec("priority", "優先度", "select", options=["高", "中", "低"]),
            ],
        )
    if re.search("案件|見積|deal|quote|quotation|estimate|sales|invoice", prompt):
        return AppSpec(
            "deals",
            "案件・見積管理",
            [
                title,
                customer,
                amount,
                FieldSpec("due_date", "納期", "date"),
                FieldSpec("tax", "消費税", "formula", formula="amount * 10 // 100"),
                FieldSpec("total", "税込合計", "formula", formula="amount + tax"),
                notes,
            ],
            document_template=DocumentTemplateSpec("quote"),
        )
    if re.search("顧客|契約|customer|client|contract|crm", prompt):
        return AppSpec(
            "customers",
            "顧客・契約台帳",
            [
                FieldSpec("name", "顧客名", required=True),
                email,
                FieldSpec("phone", "電話番号"),
                FieldSpec("contract_date", "契約日", "date"),
                notes,
            ],
        )
    return AppSpec("custom", "業務台帳", [title, notes])


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _proposal(instruction, payload, config):
    """Only operator configuration selects the endpoint. Never log requests or responses."""
    if config is False:
        return None
    config = config or {}
    key = config.get("api_key", os.getenv("KUMIBASE_LLM_API_KEY"))
    if not key:
        return None
    base = config.get("base_url", os.getenv("KUMIBASE_LLM_BASE_URL", "https://api.openai.com/v1"))
    model = config.get("model", os.getenv("KUMIBASE_LLM_MODEL", "gpt-4o-mini"))
    try:
        url = urlsplit(base)
        if url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
        ):
            return None
        body = {
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
        }
        req = request.Request(
            base.rstrip("/") + "/chat/completions",
            json.dumps(body).encode(),
            {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )
        with request.build_opener(_NoRedirect()).open(req, timeout=15) as response:
            result = json.loads(response.read(1_000_000))
        return json.loads(result["choices"][0]["message"]["content"])
    except (OSError, HTTPException, KeyError, IndexError, TypeError, ValueError, RecursionError):
        return None


_DATE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?")
_AMOUNT = re.compile(r"[¥￥]?\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(万)?円?")
_EMAIL = re.compile(r"[^\s@,、:：]+@[^\s@,、:：]+\.[^\s@,、。]+")
_URL = re.compile(r"https?://[^\s、。]+")
_CHECK = {
    "true": True,
    "yes": True,
    "はい": True,
    "済": True,
    "1": True,
    "○": True,
    "false": False,
    "no": False,
    "いいえ": False,
    "未": False,
    "0": False,
    "×": False,
}


def _normalize(kind, value):
    if kind in ("currency", "number"):
        match = _AMOUNT.fullmatch(value)
        if not match:
            raise ValueError("Invalid amount")
        n = Decimal(match[1].replace(",", ""))
        if n.adjusted() > 307:
            raise ValueError("Amount too large")
        if match[2]:
            n *= 10000
        return int(n) if n == int(n) else float(n)
    if kind == "date":
        match = _DATE.fullmatch(value)
        if not match:
            raise ValueError("Invalid date")
        return date(*map(int, match.groups())).isoformat()
    if kind == "checkbox":
        if value.lower() not in _CHECK:
            raise ValueError("Invalid checkbox")
        return _CHECK[value.lower()]
    return value


_LABELS = {
    "顧客名": "customer_name",
    "会社名": "company",
    "件名": "title",
    "案件名": "title",
    "金額": "amount",
    "メール": "email",
    "メールアドレス": "email",
    "納期": "due_date",
    "担当者": "owner",
    "ステータス": "status",
    "状態": "status",
    "数量": "quantity",
    "備考": "notes",
    "電話番号": "phone",
}


def _key(label, used):
    base = _LABELS.get(label, re.sub("[^a-z0-9]+", "_", label.lower()).strip("_"))
    if not base or not base[0].isalpha():
        base = f"field_{len(used) + 1}"
    key = base
    i = 2
    while key in used:
        key = f"{base}_{i}"
        i += 1
    return key


def _infer(label, values):
    name = label.lower()
    if name in ("ステータス", "状態", "status", "進捗"):
        return "status"
    if re.search("電話|郵便|コード|phone|zip|code|番号|^id$", name):
        return "text"
    if re.search("メール|e-?mail", name):
        return "email"
    if re.search("url|ウェブ|website", name):
        return "url"
    if re.search("金額|価格|費用|単価|予算|売上|合計|通貨|amount|price|budget|cost|currency", name):
        return "currency"
    if re.search("日付|日$|納期|期限|date|deadline", name):
        return "date"
    if re.search("チェック|フラグ|checkbox|完了|有効|active", name):
        return "checkbox"
    if re.search("数値|数量|個数|在庫数|人数|件数|quantity|count|number", name):
        return "number"
    if values:
        if all(_DATE.fullmatch(v) for v in values):
            return "date"
        if all(_EMAIL.fullmatch(v) for v in values):
            return "email"
        if all(_URL.fullmatch(v) for v in values):
            return "url"
        if all(_AMOUNT.fullmatch(v) for v in values):
            if any(re.search("[¥￥万円]", v) for v in values):
                return "currency"
            return "text" if any(re.match("0[0-9]", v) for v in values) else "number"
        if all(v.lower() in _CHECK for v in values):
            return "checkbox"
        if re.search("分類|区分|種別|カテゴリ|優先度|category|type|priority", name) or (
            1 < len(set(values)) <= 12 and len(set(values)) < len(values) and max(map(len, values)) <= 24
        ):
            return "select"
    return "text"


def compile_app_from_prompt(prompt: str, *, llm_config=None) -> AppSpec:
    if not prompt.strip():
        raise ValueError("Empty prompt")
    # Workflow directives and field labels are not preset names.
    description, approval = re.subn(
        r"承認フロー\s*(?:あり|有り|[付つ]きの?)|\b(?:with|and)\s+(?:an\s+)?approval\s+workflow\b",
        " ",
        prompt,
        flags=re.I,
    )
    description = description.strip()
    extra = re.search(
        r"(?:項目|フィールド|\b(?:(?:with|and)\s+)?(?:fields?|columns?)\b)\s*(?:は|に|として|[:：])?\s*(.+)",
        description,
        re.I | re.S,
    )
    if not extra:
        extra = re.search(r"(?:\bwith\b|追加[:：]|[。\n、,])\s*(.+)", description, re.I | re.S)
    name = description[: extra.start()] if extra else description
    name = name.strip(" \t\r\n　、，,。.;")
    app = _preset(name.lower())
    if app.slug == "custom" and name:
        app.name = name
    if approval:
        app.workflow = approval_workflow()
    if extra:
        fields = {} if app.slug == "custom" else app.field_map
        for item in re.split(r"[,、，;\n]|\s+and\s+", extra[1]):
            label = re.sub(r"(?:を追加|を管理|が必要|を含む).*$", "", item.strip().strip("。."))
            match = re.fullmatch(r"(.+?)[(（:：]\s*(\w+)[)）]?", label)
            kind = _infer(label, [])
            if match:
                label = match[1].strip()
                kind = _infer(match[2], [])
                if match[2].lower() in (
                    "text",
                    "textarea",
                    "number",
                    "currency",
                    "email",
                    "date",
                    "url",
                    "checkbox",
                ):
                    kind = match[2].lower()
            if not label or any(f.label == label for f in fields.values()) or kind == "status":
                continue
            key = _key(label, set())
            if key in fields and not key.startswith("field_"):
                continue
            key = _key(label, fields)
            fields[key] = FieldSpec(key, label, kind)
        if fields:
            app.fields = list(fields.values())
    candidate = _proposal(
        "Return only a version 1 AppSpec JSON object following the example. "
        "No code. Use text, textarea, number, currency, date, email, url or checkbox for new fields.",
        {"prompt": prompt, "example": app.to_dict()},
        llm_config,
    )
    if isinstance(candidate, dict) and "schema_version" in candidate:
        try:
            return AppSpec.from_dict(candidate)
        except (ValueError, TypeError, RecursionError):
            pass
    return app


_SYSTEM = {"レコード番号", "作成日時", "更新日時", "作成者", "更新者"}


def compile_and_parse_csv(
    raw_bytes: bytes, *, app_name: str = "", app_slug: str = ""
) -> tuple[AppSpec, list[dict], dict]:
    encoding = "utf-8-sig" if raw_bytes.startswith(codecs.BOM_UTF8) else "utf-8"
    try:
        source = raw_bytes.decode(encoding)
    except UnicodeDecodeError:
        encoding = "cp932"
        source = raw_bytes.decode(encoding)
    reader = csv.reader(io.StringIO(source, newline=""), strict=True)
    headers = [h.strip() for h in next(reader, [])]
    if not headers or not all(headers) or len(set(headers)) != len(headers):
        raise ValueError("Missing or duplicate CSV headers")
    rows = [row for row in reader if any(row)]
    if any(len(row) != len(headers) for row in rows):
        raise ValueError("CSV row width mismatch")
    fields, normalized, workflow = [], [{} for _ in rows], None
    mapping = {}
    for index, label in enumerate(headers):
        if label in _SYSTEM:
            continue
        values = [row[index].strip() for row in rows if row[index].strip()]
        key = _key(label, mapping.values())
        mapping[label] = key
        kind = _infer(label, values)
        options = list(dict.fromkeys(values)) if kind in ("select", "status") else []
        if kind == "status":
            standard = approval_workflow()
            if set(options) <= set(standard.statuses):
                workflow = standard
                options = standard.statuses
            else:
                # CSV has no permissions graph. Restrict inferred edges to admins.
                initial = next((s for s in ("下書き", "未処理", "新規", "Draft") if s in options), "下書き")
                options = [initial] + [s for s in options if s != initial]
                workflow = WorkflowSpec(
                    options,
                    initial,
                    [
                        WorkflowTransition(a, b, ["admin"], b == "差し戻し")
                        for a, b in zip(options, options[1:])
                    ],
                )
        spec = FieldSpec(key, label, kind, options=options)
        fields.append(spec)
        for row, data in zip(rows, normalized):
            raw = row[index]
            if raw.strip():
                value = _normalize(kind, raw if kind == "text" else raw.strip())
                spec.validate(value)
                data[key] = value
    app = AppSpec(app_slug or "imported", app_name or "CSV取込", fields, workflow)
    report = {
        "encoding": encoding,
        "row_count": len(rows),
        "column_map": mapping,
        "skipped_columns": [h for h in headers if h in _SYSTEM],
    }
    return app, normalized, report
