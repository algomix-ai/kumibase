# Changelog

## 0.1.1

- Security: ReDoS-safe intake label patterns, a CSV import column cap against DoS, and hardened hosted demo quotas.
- kintone CSV: columns whose values do not match the header hint fall back to `text`/`select` with row-level warnings; subtable exports (`レコードの開始行`) are rejected with an explicit error.
- Records in `確認済`/`承認済` status are locked against edits, and record changes are audited with before/after diffs.
- A4 invoice/quote previews omit a blank `適格請求書登録番号` and internal approval history, and show a reference-document notice when no registration number is configured.
- UI labels intake as rule-based `下書き抽出` / `下書き承認トレイ` (offline by default; LLM only when configured).
- `kumibase serve --demo` defaults to `kumibase_demo.db`, separate from `kumibase.db`.
- README documents the current v0.1 limitations.

## 0.1.0

- Initial local CLI and browser workspace with SQLite, offline app presets and CSV migration.
- Human-reviewed intake, approvals, comments, audit history, scoped forms and A4 documents.
