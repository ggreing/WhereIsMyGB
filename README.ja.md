[English](README.md) | [한국어](README.ko.md) | **日本語**

# WhereIsMyGB

> **ステータス: v0.0.1 プレビュー（署名なし）。** Windows ではスキャン、ルール判定、実行計画、
> ごみ箱のみの整理、履歴、`doctor` がデスクトップのウィンドウとコマンドラインの両方で動作します。
> プレビューは**署名されていない** Windows インストーラー、コマンドライン zip、Python パッケージで
> 配布します（[インストール](#インストール)と [FAQ](#faq) を参照）。
> 署名済みビルドは v0.1.0 を目標にしています。`--execute` を付ける前に必ず `clean` の
> プレビューを確認してください。

WhereIsMyGB は Windows を優先したオープンソースのデスクトップアプリ兼 CLI ツールです。ローカルディスクをスキャンし、
「何が大きいか」だけでなく「**これは消してよいのか、なぜか**」を説明します。

名前はこのアプリが答える問いそのものです: *私の GB はどこ?*コマンドは `whereismygb` です。
名前の理由と変わった点は [ADR-0013](docs/adr/0013-rename-to-whereismygb.md) にあります。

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
- **既定では何も PC の外に出ません。** テレメトリー、自動更新、リモートルールはなく、AI もオフです。
  AI をオンにすると、内蔵 AI は同意を得たうえでモデルを huggingface.co から一度だけダウンロードし、
  その後は PC の中で動作します。選んだクラウド AI（BYOK）にはマスクしたフォルダー情報を送信し、
  最初の送信の前に送信内容をそのままお見せします。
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

## インストール

必要なもの: Windows 10 22H2 以降、x64（整理は Windows のみ。スキャンとレポートは Linux・macOS
でも動作）。

### Windows アプリ（推奨）

1. [リリースページ](https://github.com/ggreing/WhereIsMyGB/releases)から
   `WhereIsMyGB-0.0.1-setup-x64.exe` をダウンロードします（*リリース後*）。
2. 実行します。**管理者権限は不要です。** 現在のユーザーだけに
   `%LOCALAPPDATA%\Programs\WhereIsMyGB` へインストールし、スタートメニューに
   WhereIsMyGB を追加します。デスクトップアイコンと `whereismygb` コマンドの PATH 追加は
   任意です（既定はオフ）。
3. セットアップが終わると WhereIsMyGB が開きます。フォルダーを選んでスキャンし、一覧を
   確認して、チェックした項目をごみ箱へ移動します。

プレビューには**コード署名がありません**。SmartScreen に「Windows によって PC が保護されました」と
表示されたら、下記の方法でダウンロードを検証してから **詳細情報** → **実行** をクリックします。
スマート アプリ コントロールの強制モードでは署名されていないプログラムはブロックされます。
[FAQ](#faq) を参照してください。

**アンインストール:** 設定 > アプリ > インストールされているアプリ > WhereIsMyGB >
アンインストール。削除されるのはプログラムだけです。スキャンデータと整理の履歴
（`%LOCALAPPDATA%\WhereIsMyGB`）は残るので、不要ならそのフォルダーをご自身で削除してください。
すでにごみ箱にある項目もそのまま残ります。**アップグレード:** 新しいバージョンのセットアップを
実行します。実行中の WhereIsMyGB は先に閉じられます。

### コマンドラインと Python パッケージ（上級者向け）

インストーラーにはコマンドラインツール `whereismygb.exe` も含まれます（「whereismygb コマンドを PATH に
追加」をオンにするか、インストール先フォルダーから実行）。インストーラーを使わない場合:

**Python パッケージ**（Python 3.12 以上、*リリース後*）:

```console
uv tool install whereismygb        # コマンドラインのみ。または: pipx install whereismygb
whereismygb --version
pip install "whereismygb[gui]"     # ウィンドウ（Qt/PySide6）付き。whereismygb-gui で起動
```

v0.0.x のプレビューは PyPI ではなく、まず TestPyPI に公開します。PyPI に公開されるまでは、
その [GitHub リリース](https://github.com/ggreing/WhereIsMyGB/releases)に添付された wheel を
インストールしてください（依存パッケージは PyPI から取得されます）:

```console
uv tool install https://github.com/ggreing/WhereIsMyGB/releases/download/v0.0.1/whereismygb-0.0.1-py3-none-any.whl
```

**コマンドライン zip**（Python 不要、*リリース後*）: `whereismygb-0.0.1-win-x64.zip` をダウンロードし、
下記の方法で検証してから任意のフォルダーに展開し、そのフォルダーのターミナルで `.\whereismygb.exe` を
実行します。`whereismygb.exe` は `_internal` フォルダーと同じ場所に置いてください。この zip には
ウィンドウも Qt も含まれません。

### ダウンロードの検証

すべてのリリースに `SHA256SUMS` と GitHub のビルド来歴（このリポジトリのリリースワークフローが
ビルドしたことを示す attestation）があります:

```console
# PowerShell: SHA256SUMS の該当行と比較
Get-FileHash .\WhereIsMyGB-0.0.1-setup-x64.exe -Algorithm SHA256
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS --ignore-missing
# GitHub CLI: 署名と、このリポジトリでビルドされたことを確認
gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/whereismygb
gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/whereismygb
```

## 使い方

このリポジトリのコピーで `uv run whereismygb` を使う例です（Python 3.12 以上と
[uv](https://docs.astral.sh/uv/) が必要）。パッケージや exe をインストールした場合は `uv run` を
省いてください。

```console
py -3.13 -m uv sync                 # .venv に whereismygb をインストール（その他の OS: uv sync）
uv run whereismygb scan                   # 既定はユーザープロファイル、または: uv run whereismygb scan D:\work
uv run whereismygb report                 # 容量を使っているもの、ルール別の判定とハンドル <scan>:<id>
uv run whereismygb report --plan          # 1 つの順位表: ごみ箱グループ + 自分で実行するコマンド
uv run whereismygb clean                  # プレビューのみ: グループ g1, g2, ...、ごみ箱の上限、除外項目
uv run whereismygb clean --select 7f3a9c:42,7f3a9c:43 --execute   # これらをごみ箱へ移動
uv run whereismygb history                # 移動したものと、ごみ箱内の場所
uv run whereismygb doctor                 # 読み取り専用の診断。バグ報告には --export diag.zip
```

- `--execute` なしの `clean` は何も移動しません。`--execute` は選択（`1-5,8`、`g2`、`-g2.3`、
  `safe`、`none`、`?`）と確認を求めます。`--yes` を付けると確認を省略できますが、`--select`
  のハンドルが必要です。REVIEW 項目はハンドルでしか選べません。
- `ollama rm` や `docker system prune` などのコマンドはテキストで表示するだけで、whereismygb が
  実行することはありません。
- すべてのコマンドに `--plain` があります。`report`、`clean`、`history`、`doctor` は
  `--lang en|ko`（または `WHEREISMYGB_LANG`、画面表示は英語と韓国語のみ）、`scan`、`report`、`doctor`
  は `--json` に対応しています。`WHEREISMYGB_HOME` で whereismygb 自身のデータ（スキャン DB、監査ログ）を
  別のローカルフォルダーに置けます。

## FAQ

**SmartScreen に「Windows によって PC が保護されました」と表示される。** v0.0.x のインストーラーと
exe にはまだコード署名がないため、SmartScreen が認識できません。上記の方法でダウンロードを検証したら、
**詳細情報** をクリックしてから **実行** をクリックしてください。署名済みビルドは v0.1.0 を
目標にしています。

**スマート アプリ コントロール（Smart App Control）にインストーラーや exe がブロックされる。** 強制モードでは
署名されていないプログラムがブロックされ、例外として許可する方法はありません。代わりに Python
パッケージを使ってください（`uv tool install whereismygb` または
`pipx install whereismygb`。プレビューが TestPyPI にしかない間はリリースの wheel）。
お使いの Python で動作し、機能は同じです。

**exe が 1 つのファイルではなくフォルダーなのはなぜ?** 単一ファイルの exe は起動のたびに
`%TEMP%` に展開されるため遅く、ウイルス対策ソフトの誤検知も多くなります。onedir 構成は
すぐに起動し、同梱しているすべてのコンポーネントのライセンス全文を含みます
（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照）。アプリでは Qt ライブラリ
（LGPL-3.0）も差し替え可能な個別のファイルとして残ります。

**データはどこに保存される?** `%LOCALAPPDATA%\WhereIsMyGB`（スキャンデータベース、すべての移動の監査
記録）に保存され、プログラムフォルダー `%LOCALAPPDATA%\Programs\WhereIsMyGB` とは別です。
アンインストールで削除されるのはプログラムフォルダーだけです。`WHEREISMYGB_HOME` でデータを別の
ローカルフォルダーへ移せます。

## 開発クイックスタート

必要なもの: Python 3.12 以上、[uv](https://docs.astral.sh/uv/)。

```console
py -3.13 -m uv sync          # Windows。その他の OS: uv sync
uv run pytest
uv run whereismygb --version
uv run whereismygb doctor
```

lint、型チェック、ルールのレビュー方針は [CONTRIBUTING.md](CONTRIBUTING.md)（英語）を参照してください。

## ライセンス

[MIT](LICENSE) © 2026 ggreing
