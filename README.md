# KumiBase

**1〜9名のチーム向けに、kintone の CSV から業務アプリを作れる無料 OSS です。**
Python 3.10 以上の標準ライブラリだけで動作し、外部依存はゼロ。ブラウザ UI、SQLite、帳票を同梱しています。アプリ作成と下書き抽出は、既定ではオフラインで動く決定論的なルールを使います。ローカル版では必要に応じて OpenAI 互換 LLM も使えます。

[Live Demo](https://kumibase.algomixai.com/)（共有・合成データ専用） · [PyPI](https://pypi.org/project/kumibase/) · [GitHub](https://github.com/algomix-ai/kumibase)

## 現在の制限事項（v0.1）

1. ブラウザ UI と HTTP API では、レコードの削除、アプリの項目編集、アプリの削除はまだできません。
2. 1台の端末で動くローカルサーバーで、既定の待受は `127.0.0.1`（ループバック）のみです。ログイン認証やユーザーごとのアクセス制御はありません。複数人で共有するには、信頼できる共有ホストか、運用者が管理するリバースプロキシとアクセス制御が必要です。リバースプロキシを通さない場合、ローカルで発行した公開フォームの URL は `http://127.0.0.1:...` になり、他の端末からは開けません。
3. サブテーブルを含む kintone の CSV（`レコードの開始行` 列あり）は v0.1 では取り込めません。サブテーブル列を含めずに書き出してください。
4. 既定の A4 請求書・見積書プレビューは参考帳票です。`company_profile` で登録番号を設定しない限り `適格請求書登録番号` は印字されず、「※適格請求書（インボイス）未対応の参考帳票です」と表示されます。
5. 編集ロックの対象は、状態名が `確認済` または `承認済` と完全に一致するレコードだけです。kintone から取り込んだ `完了` や `承認済み` などの状態はロックされず、承認後も編集できます。

![ワークスペースでアプリと承認待ちの件数を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/workspace.png)

## はじめる

```sh
pip install kumibase && kumibase serve --demo
```

http://127.0.0.1:8765/ を開きます。`--demo` は既定で実行ディレクトリの `kumibase_demo.db`（`kumibase.db` とは別ファイル）に合成データを用意します。「稟議・経費承認」で申請後に操作ロールを approver に切り替えると、確認・差し戻し・承認を試せます。「下書き抽出」で取り込んだ内容を「下書き承認トレイ」で根拠と照らして確認し、必要な項目を修正してから本登録します。抽出は既定ではオフラインのルールで行い、LLM は設定した場合のみ使います。デモのリセットで変更や発行済みフォームは失われます。サーバーを起動せずに合成データだけを用意する `kumibase seed-demo` も、既定では `kumibase_demo.db` に書き込みます（`--db` で変更できます）。`serve --demo` や `seed-demo` でリセットの対象になるのは、新しく作るファイルと、テーブルを含まない既存ファイル（一度も作られていないか、すべて削除済みで、別の `application_id` が設定されていないもの）だけです。テーブルが1つでもある既存のデータベースは対象になりません。

実データはデモと別のファイルに保存してください。次の例では申請者のロールに固定します。

```sh
kumibase serve --db team.db --role member
```

`--demo` なしの既定ファイルは実行ディレクトリの `kumibase.db` です。ロールは操作体験用です。**v0.1 は単一チーム向けのローカルサーバーで、ログイン認証やアクセス制御はありません。** 信頼できるチームの端末で使い、外部公開しないでください。

## kintone からの移行

kintone の業務台帳を CSV で書き出し、「アプリを作成」から UTF-8（BOM 対応）または Shift-JIS（CP932）のコピーを選択します。除外列・型・サンプルを確認して移行し、件数、金額、状態を照合してください。権限、添付ファイル、コメント履歴やプラグインは移行しません。独自状態の遷移順と権限は利用前に確認してください。フォーム受付と A4 印刷を同梱しています。サブテーブルを含む CSV は未対応です。型の推定と合わない値がある列はテキストまたは選択肢として取り込まれ、行ごとに警告が表示されます。確認済・承認済のレコードは編集できません。標準の承認フローでは、確認済は差し戻し後に編集できますが、承認済は確定のため、修正する場合は新しいレコードを作成します。取り込んだフローで承認済の先に別の状態がある場合は、確定済みとは表示せず、この状態では編集できないことだけを示します。変更は前後の差分つきで監査履歴に残ります。差分では空白や見えない文字を `␣` や `[U+00A0]` の形で示し、元の文字列に同じ表記がある場合は `[U+2423]` や `[U+005B]U+00A0]` のように区別します。異体字セレクタ、空白に見える文字（U+3164 など）、合成済み文字と結合文字列の違いも、そのままでは同じに見える場合に示します。ラテン文字 `a` とキリル文字 `а` のような、形の似た別の文字は区別して示しません。数値と金額は入力したとおりに保存し、数値でない入力や正確に保存できない桁数は保存前に項目上で知らせます。全角数字も使えますが、桁区切りのカンマは使えません。帳票の法令適合と税額は利用者が確認してください。

## 画面例

![下書き承認トレイで抽出内容と根拠を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/ai-inbox.png)

![A4 請求書の印刷プレビュー](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/invoice-a4.png)

![スマートフォンでの表示](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/mobile.png)

## English quickstart

Install with `pip install kumibase`, run `kumibase serve --demo` in a fresh directory and open http://127.0.0.1:8765/. The demo writes synthetic data to `kumibase_demo.db` by default, separate from the regular `kumibase.db`; so does `kumibase seed-demo`, which seeds without starting the server. Either command makes a database resettable only if the file is new, or exists but contains no table (it never had one, or all were dropped) and is not marked with another `application_id`. An existing database with any table never becomes resettable. Try the synthetic data, then use a separate database for work. Intake drafts (下書き抽出) are extracted with offline rules by default (an OpenAI-compatible LLM is used only when configured) and stay in the review tray (下書き承認トレイ) until a person approves them.

### Current limitations (v0.1)

1. The browser UI and HTTP API do not yet support deleting records, editing an app's fields or deleting apps.
2. It is a single-machine server bound to loopback (`127.0.0.1`) with no login authentication or per-user access control. Sharing with several people requires a trusted shared host or an operator-managed reverse proxy with access control. Without a reverse proxy, locally issued public form URLs resolve to `http://127.0.0.1:...` and cannot be opened from other devices.
3. kintone CSV exports with subtables (a `レコードの開始行` column) are rejected in v0.1. Export without subtable columns. Columns whose values do not match the header hint fall back to text or select with row-level warnings.
4. Default A4 invoice and quote previews are reference documents, not Qualified Invoices. `適格請求書登録番号` is omitted unless supplied via `company_profile`, and internal approval history is not printed on them.
5. The edit lock covers only the exact status names `確認済` and `承認済`. Other statuses imported from kintone, such as `完了` or `承認済み`, are not locked and their records stay editable after approval.

Records in `確認済` or `承認済` status are locked against edits. In the standard workflow a `確認済` record can be edited after it is sent back (`差し戻し`), while `承認済` is final and a correction needs a new record. A record is called final only when its status has no outgoing transition; if an imported workflow continues from `承認済`, the message says only that it cannot be edited in this status. Changes are audited with before/after diffs. These show notable whitespace and invisible characters as `␣` or `[U+00A0]`, and mark literal text that looks like this notation (`[U+2423]`, `[U+005B]U+00A0]`), so the texts shown for two different values always differ. Variation selectors, other default-ignorable characters, blank-looking characters such as U+3164, and canonically equivalent sequences are marked when the two sides would otherwise look the same. Lookalike letters, such as Latin `a` and Cyrillic `а`, are not marked.

```sh
kumibase serve --db work.db --host 127.0.0.1 --port 8765 --role approver
kumibase --db work.db compile "inventory with fields: warehouse, delivery date" --save
kumibase --db work.db export-csv inventory --encoding utf-8-sig -o inventory.csv
```

Stop the server with Ctrl+C before running further commands in the same terminal. The UI supports changing the workflow persona among member, approver and admin unless the operator pins one with `--role`. This is an unauthenticated, single-team local server. Keep loopback binding. Treat an explicit network bind as exposing the entire workspace. See SECURITY.md for isolation and logging guidance.

Number and currency fields save exactly what is typed, or refuse it with a message on the field. They accept a minus sign, decimals, exponents and full-width digits, but not digit-group commas, and have no spinner or arrow-key stepping.

Compared with kintone, KumiBase provides local CSV migration, approval workflows, public forms and print previews. It does not reproduce hosted identity management or import attachments, permissions or plugins.

## Data safety / 安全床

- The hosted demo is shared, resettable and synthetic only. Never enter real PII or confidential material. File upload and external inference are disabled there. When the response for a records list or CSV export there grows past 1 MiB (1,048,576 bytes), long values are shortened with `…`; the record detail still shows them in full. Responses stay under 2 MB: a record with a very long history shows its newest comments, audit entries and approval stamps, and states how many older ones are omitted. Local workspaces return everything. 公開デモは合成データ専用です。
- Local inference uses offline presets by default. Only configure `KUMIBASE_LLM_API_KEY`, `KUMIBASE_LLM_BASE_URL` and `KUMIBASE_LLM_MODEL` for approved destinations and data. Prompts and intake text may leave the machine when enabled. Drafts require human approval. 下書きは下書き承認トレイで承認されるまで本表に登録されません。
- Public forms return scoped input fields and an opaque receipt. Save the link privately for revocation. 公開フォームは入力専用です。
- MIT license. Python 3.10+, no runtime dependencies. From a source checkout run `python scripts/package_kumibase.py --output-dir dist` for an offline build.
