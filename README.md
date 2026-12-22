# KumiBase

**1〜9名のチーム向けに、kintone の CSV から業務アプリを作れる無料 OSS です。**
Python 3.10 以上の標準ライブラリだけで動作し、外部依存はゼロ。ブラウザ UI、SQLite、帳票を同梱しています。アプリ作成と下書き抽出は、既定ではオフラインで動く決定論的なルールを使います。ローカル版では必要に応じて OpenAI 互換 LLM も使えます。

[Live Demo](https://kumibase.algomixai.com/)（共有・合成データ専用） · [PyPI](https://pypi.org/project/kumibase/) · [GitHub](https://github.com/algomix-ai/kumibase)

![ワークスペースでアプリと承認待ちの件数を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/workspace.png)

## はじめる

```sh
pip install kumibase && kumibase serve --demo
```

http://127.0.0.1:8765/ を開きます。空のワークスペースに合成データを用意します。「稟議・経費承認」で申請後に操作ロールを approver に切り替えると、確認・差し戻し・承認を試せます。「AI 下書き」で根拠を確認し、必要な項目を修正してから本登録します。デモのリセットで変更や発行済みフォームは失われます。

実データはデモと別のファイルに保存してください。次の例では申請者のロールに固定します。

```sh
kumibase serve --db team.db --role member
```

既定のファイルは実行ディレクトリの `kumibase.db` です。ロールは操作体験用です。**v0.1 は単一チーム向けのローカルサーバーで、ログイン認証やアクセス制御はありません。** 信頼できるチームの端末で使い、外部公開しないでください。

## kintone からの移行

kintone の業務台帳を CSV で書き出し、「アプリを作成」から UTF-8（BOM 対応）または Shift-JIS（CP932）のコピーを選択します。除外列・型・サンプルを確認して移行し、件数、金額、状態を照合してください。権限、添付ファイル、コメント履歴やプラグインは移行しません。独自状態の遷移順と権限は利用前に確認してください。フォーム受付と A4 印刷を同梱しています。帳票の法令適合と税額は利用者が確認してください。

## 画面例

![AI 下書きで抽出内容と根拠を確認](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/ai-inbox.png)

![A4 請求書の印刷プレビュー](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/invoice-a4.png)

![スマートフォンでの表示](https://raw.githubusercontent.com/algomix-ai/kumibase/main/docs/screenshots/mobile.png)

## English quickstart

Install with `pip install kumibase`, run `kumibase serve --demo` in a fresh directory and open http://127.0.0.1:8765/. Try the synthetic data, then use a separate database for work.

```sh
kumibase serve --db work.db --host 127.0.0.1 --port 8765 --role approver
kumibase --db work.db compile "inventory with fields: warehouse, delivery date" --save
kumibase --db work.db export-csv inventory --encoding utf-8-sig -o inventory.csv
```

Stop the server with Ctrl+C before running further commands in the same terminal. The UI supports changing the workflow persona among member, approver and admin unless the operator pins one with `--role`. This is an unauthenticated, single-team local server. Keep loopback binding. Treat an explicit network bind as exposing the entire workspace. See SECURITY.md for isolation and logging guidance.

Compared with kintone, KumiBase provides local CSV migration, approval workflows, public forms and print previews. It does not reproduce hosted identity management or import attachments, permissions or plugins.

## Data safety / 安全床

- The hosted demo is shared, resettable and synthetic only. Never enter real PII or confidential material. File upload and external inference are disabled there. 公開デモは合成データ専用です。
- Local inference uses offline presets by default. Only configure `KUMIBASE_LLM_API_KEY`, `KUMIBASE_LLM_BASE_URL` and `KUMIBASE_LLM_MODEL` for approved destinations and data. Prompts and intake text may leave the machine when enabled. Drafts require human approval. 下書きは承認まで本表に登録されません。
- Public forms return scoped input fields and an opaque receipt. Save the link privately for revocation. 公開フォームは入力専用です。
- MIT license. Python 3.10+, no runtime dependencies. From a source checkout run `python scripts/package_kumibase.py --output-dir dist` for an offline build.
