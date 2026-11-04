[English](README.md) | [한국어](README.ko.md) | **日本語**

# Storage Advisor（仮称）

> **ステータス: プレリリース（v0.1 開発中）。** Windows ではスキャン、ルール判定、実行計画、
> ごみ箱のみの整理、履歴、`doctor` が動作します。PyPI パッケージや署名済み実行ファイルはまだ
> ありません。以下のとおりソースからインストールし、`--execute` を付ける前に必ず `clean` の
> プレビューを確認してください。

Storage Advisor は Windows を優先したオープンソースの CLI ツールです。ローカルディスクをスキャンし、
「何が大きいか」だけでなく「**これは消してよいのか、なぜか**」を説明します。

## 予定している機能

- **判定は決定論的なルールが行います。** 構造的保護、保護リスト（システムファイル、認証情報、証明書、
  仮想ディスク、メールストア）、宣言的な YAML ルールで各項目を `safe`、`likely safe`、`review`、
  `protected` に分類します。常に最も厳しい判定が優先されます。
- **AI は助言のみ。** ローカルの小型モデル（llama.cpp）が、ルールで分類できない大きなフォルダーを要約し、
  その正体を説明します。並べ替えと説明はできますが、項目を選択可能にしたりリスクを変えたりはできません。
- **開発者・ML 向けの不要物に対応。** `node_modules`、`.venv`、ビルド成果物、パッケージキャッシュ、
  Hugging Face / Ollama のモデル（モデル単位）、Docker/WSL ディスク、韓国のアプリ（KakaoTalk、Whale、NPKI 保護）。
- **正確な容量計算。** ハードリンク、クラウドのプレースホルダー、ごみ箱の上限を考慮して、実際に空く容量を見積もります。
- **実行計画。** ごみ箱に送れないもの（`docker system prune`、`ollama rm` など）は、ユーザーが自分で
  実行するコマンドとしてテキストで案内します。

## 安全性の約束

- **ごみ箱のみ。** ユーザーのファイルに対する唯一の破壊的操作は、*ユーザーが明示的に選択した*項目を
  ごみ箱へ移動することです。ごみ箱への移動が保証されない場所（ネットワークドライブ、FAT/exFAT、
  `NukeOnDelete`、容量超過、長いパス、管理者権限での実行）では拒否します。ごみ箱を空にしたり、
  完全に削除したりすることはありません。
- **既定では何も PC の外に出ません。** テレメトリー、自動更新、リモートルールはありません。既定の AI は
  ローカルで動作します。クラウド AI（BYOK）はオプトインで、送信前にパスをマスクします。
- **自分で権限昇格しません。** 管理者権限を要求せず、管理者として実行された場合は整理を拒否します。
- **確認できなければ拒否（fail closed）。** 各項目は移動の直前に再確認します（同じファイル ID、
  内部にリンクがない、保護対象でない、スキャン後に変更されていない、ごみ箱の容量が足りる）。
  確認できないことが 1 つでもあれば拒否し、そのまま残します。
- **同期フォルダーは既定でスキップ。** OneDrive などのクラウド同期ルートは `--include-sync-roots`
  なしではスキャンせず、その中の項目には `--allow-sync-root` も必要です。そこでの削除はすべての
  デバイスに反映されるためです。
- **ストレージセンサーの注意。** ストレージセンサーが N 日後にごみ箱を空にする設定の場合、ごみ箱に
  移動した項目は約 N 日間しか復元できません。`report --plan`、`clean`、`history`、`doctor` が
  そのことを表示します。

## 設計

- [設計ドキュメント（韓国語）](docs/DESIGN.md)
- [アーキテクチャ決定記録（ADR、韓国語）](docs/adr/README.md)

## 使い方（プレリリース、ソースから）

必要なもの: Windows 10 22H2 以降（整理は Windows のみ。スキャンとレポートは Linux・macOS でも
動作）、Python 3.12 以上、[uv](https://docs.astral.sh/uv/)。PyPI リリースはまだありません。
このリポジトリのコピーで:

```console
py -3.13 -m uv sync                 # .venv に stadv をインストール（その他の OS: uv sync）
uv run stadv scan                   # 既定はユーザープロファイル、または: uv run stadv scan D:\work
uv run stadv report                 # 容量を使っているもの、ルール別の判定とハンドル <scan>:<id>
uv run stadv report --plan          # 1 つの順位表: ごみ箱グループ + 自分で実行するコマンド
uv run stadv clean                  # プレビューのみ: グループ g1, g2, ...、ごみ箱の上限、除外項目
uv run stadv clean --select 7f3a9c:42,7f3a9c:43 --execute   # これらをごみ箱へ移動
uv run stadv history                # 移動したものと、ごみ箱内の場所
uv run stadv doctor                 # 読み取り専用の診断。バグ報告には --export diag.zip
```

- `--execute` なしの `clean` は何も移動しません。`--execute` は選択（`1-5,8`、`g2`、`-g2.3`、
  `safe`、`none`、`?`）と確認を求めます。`--yes` を付けると確認を省略できますが、`--select`
  のハンドルが必要です。REVIEW 項目はハンドルでしか選べません。
- `ollama rm` や `docker system prune` などのコマンドはテキストで表示するだけで、stadv が
  実行することはありません。
- すべてのコマンドに `--plain` があります。`report`、`clean`、`history`、`doctor` は
  `--lang en|ko`（または `STADV_LANG`、画面表示は英語と韓国語のみ）、`scan`、`report`、`doctor`
  は `--json` に対応しています。`STADV_HOME` で stadv 自身のデータ（スキャン DB、監査ログ）を
  別のローカルフォルダーに置けます。

## 開発クイックスタート

必要なもの: Python 3.12 以上、[uv](https://docs.astral.sh/uv/)。

```console
py -3.13 -m uv sync          # Windows。その他の OS: uv sync
uv run pytest
uv run stadv --version
uv run stadv doctor
```

lint、型チェック、ルールのレビュー方針は [CONTRIBUTING.md](CONTRIBUTING.md)（英語）を参照してください。

## ライセンス

[MIT](LICENSE) © 2026 ggreing
