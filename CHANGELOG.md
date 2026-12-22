# Changelog

## 0.1.2

- The locked-record message matches the app's workflow: it offers `差し戻し` only when the current status has that transition, says the record is final only when the status has no outgoing transition, and otherwise says that it cannot be edited in this status. Approval stays final.
- Audit diffs show the part of a value that changed, wherever it is, and mark whitespace-only changes. Variation selectors, other default-ignorable characters, blank-looking characters such as U+3164 and U+2800, and canonically equivalent sequences are marked when the two sides would otherwise look the same. Literal text that looks like the notation is marked too, so the texts shown for two different values always differ. Lookalike letters, such as Latin `a` and Cyrillic `а`, are not marked. When too many fields change to fit, the summary states how many were omitted, in linear time.
- `kumibase seed-demo` writes to `kumibase_demo.db` unless `--db` is given, before or after the command. It makes a database resettable by `serve --demo` only if the file is new, or exists but contains no table (it never had one, or all were dropped) and is not marked with another `application_id`. A database with any table never becomes resettable.
- Saving a record sends only the fields that were changed, so values the browser would normalize (line breaks, large numbers, selection order, unset checkboxes) stay as stored. Text containing line breaks is edited in a multi-line input.
- Numbers entered in the browser are saved exactly or refused with a message on the field before anything is sent, in new records, edits, drafts and public forms. Integers beyond 2^53 are shown and saved exactly where the browser supports it (`JSON.rawJSON`).
- Number and currency fields are text inputs without stepping: the arrow keys, the wheel and spinner buttons of the browser's number input rounded long values before they could be checked. Minus signs, decimals, exponents, surrounding spaces and full-width digits are accepted. Anything else, including digit-group commas, is refused with a message on the field.
- Currency amounts are shown with all stored decimals (`¥1.23456`, not `¥1.235`), with digit grouping.
- Email and URL inputs no longer refuse values the server accepts, such as `経理@example.jp`, so an untouched field does not block saving the others.
- Approval and generic documents of records without transition history, such as imported ones, say that KumiBase has no approval history on record instead of `未承認`.
- Hosted demo: record lists and CSV exports over 1 MiB (1,048,576 bytes), measured in the format and encoding sent, show shortened values, and app IDs, field keys, status names and intake drafts have size caps. Record details and documents omit the oldest history when needed and say so (`history_omitted` in the API). Every GET response stays under 2 MB. The text and name caps also count text after a NUL character. Local workspaces are unaffected.
- README states that the edit lock covers only the exact statuses `確認済` and `承認済`.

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
