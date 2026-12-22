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


# Every unbounded leading run may only start where the run itself starts. A match
# starting mid-run implies one at the run start, so results are unchanged, but
# search() no longer rescans the run from each offset (quadratic on long input).
_DATE = re.compile(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?")
_AMOUNT = re.compile(r"(?:[¥￥]|(?<!\s))\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(万)?円?")
_EMAIL = re.compile(r"(?<![^\s@,、:：])[^\s@,、:：]+@[^\s@,、:：]+\.[^\s@,、。]+")
_URL = re.compile(r"https?://[^\s、。]+")
MAX_CSV_COLUMNS = 500


def _whole(pattern, value):
    # Equivalent to fullmatch for these greedy patterns, but fullmatch retries
    # every "." of a long domain against the end anchor.
    match = pattern.match(value)
    return match is not None and match.end() == len(value)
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


def _key(label, used, counters=None):
    """Return a key not in the set/dict `used`.

    Callers that always add the result to `used` pass a shared `counters` dict:
    suffixes below a base's counter are already taken, so each base resumes
    there instead of rescanning from 2 (quadratic on colliding labels).
    """
    base = _LABELS.get(label, re.sub("[^a-z0-9]+", "_", label.lower()).strip("_"))
    if not base or not base[0].isalpha():
        base = f"field_{len(used) + 1}"
    key = base
    i = counters.get(base, 2) if counters is not None else 2
    if key in used:
        key = f"{base}_{i}"
        while key in used:
            i += 1
            key = f"{base}_{i}"
        i += 1
    if counters is not None:
        counters[base] = i
    return key


def _hint(name):
    """Type suggested by the header alone, or None."""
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
    return None


def _by_values(name, values):
    if values:
        if all(_DATE.fullmatch(v) for v in values):
            return "date"
        if all(_whole(_EMAIL, v) for v in values):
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


def _infer(label, values):
    name = label.lower()
    return _hint(name) or _by_values(name, values)


_TYPED = {"currency", "number", "date", "email", "url", "checkbox"}
_TYPE_NAMES = {
    "currency": "金額",
    "number": "数値",
    "date": "日付",
    "email": "メール",
    "url": "URL",
    "checkbox": "チェック",
}


def _nonconforming(kind, values):
    """Return the first value that does not import as `kind`, or None."""
    spec = FieldSpec("value", "value", kind)
    for value in values:
        try:
            spec.validate(_normalize(kind, value))
        except ValueError:
            return value
    return None


def _field_items(text):
    """Same as re.split(r"[,、，;\\n]|\\s+and\\s+", text), in linear time.

    The regex rescans the remaining whitespace from every offset after a
    newline (quadratic on " \\n" * n). A whitespace run ends at the same place
    from any offset, so compute it once per run.
    """
    items, start, i, run_end, n = [], 0, 0, 0, len(text)
    while i < n:
        if text[i] in ",、，;\n":
            items.append(text[start:i])
            i = start = i + 1
            continue
        if text[i].isspace():
            if run_end <= i:
                run_end = i
                while run_end < n and text[run_end].isspace():
                    run_end += 1
            if text.startswith("and", run_end) and run_end + 3 < n and text[run_end + 3].isspace():
                items.append(text[start:i])
                i = run_end + 3
                while i < n and text[i].isspace():
                    i += 1
                start = i
                continue
        i += 1
    items.append(text[start:])
    return items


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
        labels = {f.label for f in fields.values()}
        counters = {}
        for item in _field_items(extra[1]):
            label = re.sub(r"(?:を追加|を管理|が必要|を含む).*$", "", item.strip().strip("。."))
            if not label:
                continue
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
            if not label or label in labels or kind == "status":
                continue
            key = _key(label, set())
            if key in fields and not key.startswith("field_"):
                continue
            key = _key(label, fields, counters)
            fields[key] = FieldSpec(key, label, kind)
            labels.add(label)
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
_SUBTABLE = "レコードの開始行"


class CSVImportError(ValueError):
    """A CSV problem whose Japanese message is safe to show to the importer."""


def _clip(value, limit=30):
    return value if len(value) <= limit else value[: limit - 1] + "…"


def compile_and_parse_csv(
    raw_bytes: bytes, *, app_name: str = "", app_slug: str = ""
) -> tuple[AppSpec, list[dict], dict]:
    encoding = "utf-8-sig" if raw_bytes.startswith(codecs.BOM_UTF8) else "utf-8"
    try:
        source = raw_bytes.decode(encoding)
    except UnicodeDecodeError:
        encoding = "cp932"
        try:
            source = raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            raise CSVImportError("文字コードを判別できません。UTF-8 または Shift-JIS の CSV を指定してください。") from None
    reader = csv.reader(io.StringIO(source, newline=""), strict=True)
    # Row numbers count CSV records as spreadsheets do: the header is row 1.
    rows, numbers = [], []
    try:
        headers = [h.strip() for h in next(reader, [])]
        if len(headers) > MAX_CSV_COLUMNS:
            raise CSVImportError(f"列が多すぎます（{len(headers)}列、上限{MAX_CSV_COLUMNS}列）。")
        if not any(headers):
            raise CSVImportError("1行目にヘッダー行が必要です。")
        if _SUBTABLE in headers:
            raise CSVImportError(
                "サブテーブルを含む kintone CSV（レコードの開始行列）は未対応です。"
                "サブテーブル列を除いて書き出してください。"
            )
        seen = set()
        for index, header in enumerate(headers, 1):
            if not header:
                raise CSVImportError(f"1行目の{index}列目のヘッダーが空です。")
            if header in seen:
                raise CSVImportError(f"ヘッダー「{_clip(header)}」が重複しています。")
            seen.add(header)
        for number, row in enumerate(reader, 2):
            if not any(row):
                continue
            if len(row) != len(headers):
                raise CSVImportError(
                    f"{number}行目の列数（{len(row)}列）がヘッダー（{len(headers)}列）と一致しません。"
                )
            rows.append(row)
            numbers.append(number)
    except csv.Error:
        raise CSVImportError(
            f"CSV の書式が正しくありません（{reader.line_num}行目付近）。引用符の閉じ忘れなどを確認してください。"
        ) from None
    fields, normalized, workflow, warnings = [], [{} for _ in rows], None, []
    mapping, used, counters = {}, set(), {}
    for index, label in enumerate(headers):
        if label in _SYSTEM:
            continue
        values = [row[index].strip() for row in rows if row[index].strip()]
        key = _key(label, used, counters)
        used.add(key)
        mapping[label] = key
        kind = _infer(label, values)
        if kind in _TYPED and values:
            # A header hint is only a guess. Keep every cell instead of rejecting the file.
            bad = _nonconforming(kind, values)
            if bad is not None:
                fallback = _by_values(label.lower(), values)
                if fallback in _TYPED and _nonconforming(fallback, values) is not None:
                    fallback = "text"
                number = next(n for row, n in zip(rows, numbers) if row[index].strip() == bad)
                warnings.append(
                    f"列「{_clip(label)}」は{number}行目の値「{_clip(bad)}」が{_TYPE_NAMES[kind]}として"
                    f"読めないため、{_TYPE_NAMES.get(fallback, '選択肢' if fallback == 'select' else 'テキスト')}"
                    "として取り込みます。"
                )
                kind = fallback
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
    if not fields:
        raise CSVImportError("取り込める列がありません（システム列のみです）。")
    app = AppSpec(app_slug or "imported", app_name or "CSV取込", fields, workflow)
    report = {
        "encoding": encoding,
        "row_count": len(rows),
        "column_map": mapping,
        "skipped_columns": [h for h in headers if h in _SYSTEM],
        "warnings": warnings,
    }
    return app, normalized, report
