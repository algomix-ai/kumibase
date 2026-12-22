# KumiBase

**1〜9名のチーム向けに、kintone の CSV から業務アプリを作れる無料 OSS です。**
Python 3.10 以上の標準ライブラリだけで動作し、外部依存はゼロ。ブラウザ UI、SQLite、帳票を同梱しています。アプリ作成と下書き抽出は、既定ではオフラインで動く決定論的なルールを使います。ローカル版では必要に応じて OpenAI 互換 LLM も使えます。

[Live Demo](https://kumibase.algomixai.com/)（共有・合成データ専用） · [PyPI](https://pypi.org/project/kumibase/) · [GitHub](https://github.com/algomix-ai/kumibase)

## 現在の制限事項（v0.1）

1. ブラウザ UI と HTTP API では、レコードの削除、アプリの項目編集、アプリの削除はまだできません。
2. 1台の端末で動くローカルサーバーで、既定の待受は `127.0.0.1`（ループバック）のみです。ログイン認証やユーザーごとのアクセス制御はありません。複数人で共有するには、信頼できる共有ホストか、運用者が管理するリバースプロキシとアクセス制御が必要です。リバースプロキシを通さない場合、ローカルで発行した公開フォームの URL は `http://127.0.0.1:...` になり、他の端末からは開けません。
3. サブテーブルを含む kintone の CSV（`レコードの開始行` 列あり）は v0.1 では取り込めません。サブテーブル列を含めずに書き出してください。
4. 既定の A4 請求書・見積書プレビューは参考帳票です。`company_profile` で登録番号を設定しない限り `適格請求書登録番号` は印字されず、「※適格請求書（インボイス）未対応の参考帳票です」と表示されます。

![ワークスペースでアプリと承認待ちの件数を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/workspace.png)

## はじめる

```sh
pip install kumibase && kumibase serve --demo
```

http://127.0.0.1:8765/ を開きます。`--demo` は既定で実行ディレクトリの `kumibase_demo.db`（`kumibase.db` とは別ファイル）に合成データを用意します。「稟議・経費承認」で申請後に操作ロールを approver に切り替えると、確認・差し戻し・承認を試せます。「下書き抽出」で取り込んだ内容を「下書き承認トレイ」で根拠と照らして確認し、必要な項目を修正してから本登録します。抽出は既定ではオフラインのルールで行い、LLM は設定した場合のみ使います。デモのリセットで変更や発行済みフォームは失われます。

実データはデモと別のファイルに保存してください。次の例では申請者のロールに固定します。

```sh
kumibase serve --db team.db --role member
```

`--demo` なしの既定ファイルは実行ディレクトリの `kumibase.db` です。ロールは操作体験用です。**v0.1 は単一チーム向けのローカルサーバーで、ログイン認証やアクセス制御はありません。** 信頼できるチームの端末で使い、外部公開しないでください。

## kintone からの移行

kintone の業務台帳を CSV で書き出し、「アプリを作成」から UTF-8（BOM 対応）または Shift-JIS（CP932）のコピーを選択します。除外列・型・サンプルを確認して移行し、件数、金額、状態を照合してください。権限、添付ファイル、コメント履歴やプラグインは移行しません。独自状態の遷移順と権限は利用前に確認してください。フォーム受付と A4 印刷を同梱しています。サブテーブルを含む CSV は未対応です。型の推定と合わない値がある列はテキストまたは選択肢として取り込まれ、行ごとに警告が表示されます。確認済・承認済のレコードは編集できず、変更は前後の差分つきで監査履歴に残ります。帳票の法令適合と税額は利用者が確認してください。

## 画面例

![下書き承認トレイで抽出内容と根拠を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/ai-inbox.png)

![A4 請求書の印刷プレビュー](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/invoice-a4.png)

![スマートフォンでの表示](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/mobile.png)

## English quickstart

Install with `pip install kumibase`, run `kumibase serve --demo` in a fresh directory and open http://127.0.0.1:8765/. The demo writes synthetic data to `kumibase_demo.db` by default, separate from the regular `kumibase.db`. Try the synthetic data, then use a separate database for work. Intake drafts (下書き抽出) are extracted with offline rules by default (an OpenAI-compatible LLM is used only when configured) and stay in the review tray (下書き承認トレイ) until a person approves them.

### Current limitations (v0.1)

1. The browser UI and HTTP API do not yet support deleting records, editing an app's fields or deleting apps.
2. It is a single-machine server bound to loopback (`127.0.0.1`) with no login authentication or per-user access control. Sharing with several people requires a trusted shared host or an operator-managed reverse proxy with access control. Without a reverse proxy, locally issued public form URLs resolve to `http://127.0.0.1:...` and cannot be opened from other devices.
3. kintone CSV exports with subtables (a `レコードの開始行` column) are rejected in v0.1. Export without subtable columns. Columns whose values do not match the header hint fall back to text or select with row-level warnings.
4. Default A4 invoice and quote previews are reference documents, not Qualified Invoices. `適格請求書登録番号` is omitted unless supplied via `company_profile`, and internal approval history is not printed on them.

Records in `確認済` or `承認済` status are locked against edits, and changes are audited with before/after diffs.

```sh
kumibase serve --db work.db --host 127.0.0.1 --port 8765 --role approver
kumibase --db work.db compile "inventory with fields: warehouse, delivery date" --save
kumibase --db work.db export-csv inventory --encoding utf-8-sig -o inventory.csv
```

Stop the server with Ctrl+C before running further commands in the same terminal. The UI supports changing the workflow persona among member, approver and admin unless the operator pins one with `--role`. This is an unauthenticated, single-team local server. Keep loopback binding. Treat an explicit network bind as exposing the entire workspace. See SECURITY.md for isolation and logging guidance.

Compared with kintone, KumiBase provides local CSV migration, approval workflows, public forms and print previews. It does not reproduce hosted identity management or import attachments, permissions or plugins.

## Data safety / 安全床

- The hosted demo is shared, resettable and synthetic only. Never enter real PII or confidential material. File upload and external inference are disabled there. 公開デモは合成データ専用です。
- Local inference uses offline presets by default. Only configure `KUMIBASE_LLM_API_KEY`, `KUMIBASE_LLM_BASE_URL` and `KUMIBASE_LLM_MODEL` for approved destinations and data. Prompts and intake text may leave the machine when enabled. Drafts require human approval. 下書きは下書き承認トレイで承認されるまで本表に登録されません。
- Public forms return scoped input fields and an opaque receipt. Save the link privately for revocation. 公開フォームは入力専用です。
- MIT license. Python 3.10+, no runtime dependencies. From a source checkout run `python scripts/package_kumibase.py --output-dir dist` for an offline build.
