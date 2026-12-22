"""Version 1 JSON contract and validation shared by all input paths."""

import json
import math
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import date, datetime
from types import UnionType
from typing import get_args, get_origin
from urllib.parse import urlsplit

from .formula import validate_formula

FIELD_TYPES = {
    "text",
    "textarea",
    "number",
    "currency",
    "date",
    "select",
    "multiselect",
    "checkbox",
    "email",
    "url",
    "status",
    "formula",
    "lookup",
}
ROLES = ["member", "approver", "admin"]
TITLES = {"quote": "見積書", "invoice": "請求書", "approval": "稟議書", "generic": "汎用帳票"}
_SLUG = re.compile(r"[a-z][a-z0-9_-]*")
_KEY = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _has_space(value):
    return any(map(str.isspace, value))


def _is_email(value):
    # Same as fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+"), which backtracks quadratically
    # on "a@" + "." * n + "@". The domain needs a dot with a character on each side.
    local, _, domain = value.partition("@")
    return bool(local) and "@" not in domain and "." in domain[1:-1] and not _has_space(value)


def _decode(kind, value):
    origin = get_origin(kind)
    if origin is UnionType:  # optional nested models
        return None if value is None else _decode(get_args(kind)[0], value)
    if origin is list:
        _require(type(value) is list, "Expected array")
        return [_decode(get_args(kind)[0], item) for item in value]
    if issubclass(kind, _Model):
        return kind.from_dict(value)
    _require(type(value) is kind, f"Expected {kind.__name__}")
    if kind is dict:
        _require(all(isinstance(k, str) for k in value), "Expected string keys")
        return json.loads(json.dumps(value, allow_nan=False))
    return value


class _Model:
    @classmethod
    def from_dict(cls, data):
        schema = {f.name: f.type for f in fields(cls)}
        _require(type(data) is dict and data.keys() <= schema.keys(), f"Invalid {cls.__name__} keys")
        try:
            return cls(**{k: _decode(schema[k], v) for k, v in data.items()})
        except TypeError as exc:
            raise ValueError(f"Invalid {cls.__name__}") from exc

    def to_dict(self):
        data = asdict(self)
        type(self).from_dict(data)  # re-check mutable lists and maps
        return data

    def __post_init__(self):
        for f in fields(self):
            if f.name in ("id", "record_id", "version") and getattr(self, f.name) is not None:
                _require(getattr(self, f.name) > 0, "Invalid id or version")
            if f.name.endswith("_at"):
                datetime.fromisoformat(getattr(self, f.name))
        if hasattr(self, "app_slug"):
            _require(_SLUG.fullmatch(self.app_slug), "Invalid app slug")


@dataclass
class FieldSpec(_Model):
    key: str
    label: str
    type: str = "text"
    required: bool = False
    options: list[str] = field(default_factory=list)
    formula: str = ""
    lookup_app: str = ""
    lookup_field: str = ""

    def __post_init__(self):
        _require(_KEY.fullmatch(self.key) and "__" not in self.key and self.label.strip(), "Invalid field")
        _require(self.type in FIELD_TYPES, "Unknown field type")
        _require(bool(self.options) == (self.type in ("select", "multiselect", "status")), "Invalid options")
        _require(
            len(set(self.options)) == len(self.options) and all(o.strip() for o in self.options),
            "Empty or duplicate option",
        )
        _require(bool(self.formula) == (self.type == "formula"), "Invalid formula field")
        if self.formula:
            validate_formula(self.formula)
        if self.type == "lookup":
            _require(_SLUG.fullmatch(self.lookup_app) and _KEY.fullmatch(self.lookup_field), "Invalid lookup")
        else:
            _require(not self.lookup_app and not self.lookup_field, "Unexpected lookup settings")

    def validate(self, value):
        if value is None or (isinstance(value, str) and not value.strip()) or value == []:
            _require(not self.required, f"Required: {self.key}")
            _require(
                value is None
                or value == ""
                or (value == [] and self.type == "multiselect")
                or (isinstance(value, str) and self.type in ("text", "textarea")),
                "Invalid blank",
            )
            return
        if self.type in ("currency", "number"):
            valid = (
                type(value) is int
                and value.bit_length() <= 1024
                or type(value) is float
                and math.isfinite(value)
            )
        elif self.type == "lookup":
            valid = type(value) is int and value > 0
        elif self.type == "checkbox":
            valid = type(value) is bool
        elif self.type == "multiselect":
            valid = (
                isinstance(value, list)
                and all(v in self.options for v in value)
                and len(set(value)) == len(value)
            )
        elif not isinstance(value, str):
            valid = False
        elif self.type in ("select", "status"):
            valid = value in self.options
        elif self.type == "date":
            valid = date.fromisoformat(value).isoformat() == value
        elif self.type == "email":
            valid = _is_email(value)
        elif self.type == "url":
            url = urlsplit(value)
            valid = url.scheme in ("http", "https") and url.hostname and not _has_space(value)
        else:
            valid = self.type in ("text", "textarea")
        _require(valid, f"Invalid value: {self.key}")


@dataclass
class WorkflowTransition(_Model):
    from_status: str
    to_status: str
    roles: list[str] = field(default_factory=lambda: ROLES.copy())
    require_comment: bool = False

    def __post_init__(self):
        _require(
            self.from_status.strip() and self.to_status.strip() and self.from_status != self.to_status,
            "Invalid transition",
        )
        _require(self.roles and set(self.roles) <= set(ROLES), "Invalid roles")


@dataclass
class WorkflowSpec(_Model):
    statuses: list[str]
    initial_status: str
    transitions: list[WorkflowTransition]

    def __post_init__(self):
        _require(
            self.initial_status in self.statuses
            and len(set(self.statuses)) == len(self.statuses)
            and all(s.strip() for s in self.statuses),
            "Invalid statuses",
        )
        edges = {(t.from_status, t.to_status) for t in self.transitions}
        _require(
            len(edges) == len(self.transitions)
            and all(a in self.statuses and b in self.statuses for a, b in edges),
            "Invalid workflow graph",
        )


@dataclass
class DocumentTemplateSpec(_Model):
    kind: str = "generic"
    title: str = ""

    def __post_init__(self):
        _require(self.kind in TITLES, "Unknown document kind")


@dataclass
class AppSpec(_Model):
    slug: str
    name: str
    fields: list[FieldSpec]
    workflow: WorkflowSpec | None = None
    document_template: DocumentTemplateSpec | None = None
    schema_version: int = 1
    version: int = 1
    description: str = ""

    def __post_init__(self):
        super().__post_init__()
        _require(self.schema_version == 1 and _SLUG.fullmatch(self.slug) and self.name.strip(), "Invalid app")
        _require(self.fields and len(self.field_map) == len(self.fields), "Empty or duplicate fields")
        numeric = {f.key for f in self.fields if f.type in ("number", "currency")}
        statuses = [f for f in self.fields if f.type == "status"]
        _require(
            not statuses
            or (len(statuses) == 1 and self.workflow and statuses[0].options == self.workflow.statuses),
            "Inconsistent status field",
        )
        for f in self.fields:
            if f.type == "formula":
                validate_formula(f.formula, numeric)
                numeric.add(f.key)

    @property
    def field_map(self):
        return {f.key: f for f in self.fields}


@dataclass
class Record(_Model):
    id: int
    app_slug: str
    data: dict
    status: str
    created_at: str
    updated_at: str
    lookup_display: dict = field(default_factory=dict)


@dataclass
class Comment(_Model):
    id: int
    record_id: int
    actor: str
    body: str
    created_at: str
    system: bool = False
    parent_id: int | None = None

    def __post_init__(self):
        super().__post_init__()
        _require(
            self.actor.strip() and self.body.strip() and (self.parent_id is None or self.parent_id > 0),
            "Invalid comment",
        )


@dataclass
class IntakeDraft(_Model):
    id: int
    app_slug: str
    source_label: str
    raw_text: str
    extracted_data: dict
    field_confidence: dict
    evidence_snippets: dict
    warnings: list[str]
    status: str
    created_at: str
    record_id: int | None = None

    def __post_init__(self):
        super().__post_init__()
        _require(
            self.status in ("pending_review", "approved", "rejected")
            and (self.status == "approved") == (self.record_id is not None),
            "Invalid draft state",
        )
        _require(
            self.extracted_data.keys() == self.field_confidence.keys() == self.evidence_snippets.keys()
            and all(type(v) in (int, float) and 0 <= v <= 1 for v in self.field_confidence.values())
            and all(isinstance(s, str) and s and s in self.raw_text for s in self.evidence_snippets.values()),
            "Invalid draft evidence",
        )


@dataclass
class PublicFormToken(_Model):
    app_slug: str
    token_hash: str
    created_at: str
    revoked: bool = False

    def __post_init__(self):
        super().__post_init__()
        _require(re.fullmatch("[0-9a-f]{64}", self.token_hash), "Invalid token digest")


@dataclass
class AuditEvent(_Model):
    id: int
    app_slug: str
    record_id: int | None
    action: str
    actor: str
    created_at: str
    from_status: str = ""
    to_status: str = ""
    comment: str = ""

    def __post_init__(self):
        super().__post_init__()
        _require(self.action.strip() and self.actor.strip(), "Invalid audit event")
