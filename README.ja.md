[English](README.md) | [한국어](README.ko.md) | **日本語**

# WhereIsMyGB

**Windows のドライブを何が埋めているのか、消してよいのか、その理由は何かを教えるアプリです。**
無料・オープンソースのデスクトップアプリ兼コマンドラインツールです。自分で選んだ項目をごみ箱へ
移動するだけで、完全な削除は行いません。

<img src="docs/images/demo-en.gif" width="820" alt="ドライブを 2 つ選んでスキャンし、判定別の結果を見て、項目を 1 つ確認し、9 項目をごみ箱へ移動する流れ">

*実際のアプリの画面です。ドライブとファイルは架空の例です。画面の表示は英語と韓国語のみです。*

> **ステータス: v0.0.1 プレビュー、正式公開前です。** 以下の機能はすべて Windows で動作します。
> リリースページにはまだインストーラーがないため、[今すぐ試す](#今すぐ試す)をご覧ください。

## 使い方

### 1. ドライブを選ぶ

スキャンするドライブにチェックを入れて **Scan** を押します。フォルダーを 1 つだけ調べるときは
**Scan a folder only** を使います。読み取るのは名前とサイズだけで、ファイルの中身は開きません。
USB・ネットワークドライブと、exFAT のようにごみ箱が確実でないドライブはスキャンしません。

<img src="docs/images/drives-en.png" width="820" alt="C: と D: にチェックを入れたドライブ画面">

### 2. 判定別に結果を見る

上のバーは使用量を 3 つの判定に分けて表示します。判定をクリックすると、その項目だけを表示します。

| 判定 | 意味 | 選べるか |
|---|---|---|
| 🟩 **Safe**（安全） | 必要になれば再作成・再ダウンロードされるもの: キャッシュ、一時ファイル、ビルド成果物 | はい。確実なものは最初からチェック済み |
| 🟨 **Needs a look**（要確認） | まだ使うかもしれないもの: ゲーム、AI モデル、古いインストーラー、正体不明の大きなフォルダー | 1 つずつのみ。ロック付きの項目はこのアプリでは移動できず、詳細に別の方法が表示されます |
| 🟥 **Don't touch**（危険） | Windows やアプリが使うファイル、証明書や鍵 | いいえ。常にロックされています |

<img src="docs/images/results-en.png" width="820" alt="判定別に分かれたバーと、大きい順の項目一覧がある結果画面">

### 3. 項目をクリックして詳しく見る

右側に、それが何か、なぜその判定なのか、どう整理するのかが表示されます。Steam、Docker、Ollama、
Hugging Face のように別のプログラムで削除すべき項目では、手順やコピー用のコマンドを表示します。
WhereIsMyGB がそのコマンドを実行することはありません。**What's inside** でフォルダー内の大きな
項目を確認できます。

<img src="docs/images/detail-en.png" width="820" alt="ダウンロード済みの AI モデルを選ぶと、右側に説明と整理方法が表示された画面">

### 4. 確認してごみ箱へ移動する

**Move to Recycle Bin** を押し、一覧をもう一度確認します。移動の直前に項目ごとに再確認し、
はっきりしないものや変更があったものはそのまま残します。

<img src="docs/images/confirm-en.png" width="820" alt="移動する項目の一覧と、空く見込みの容量が表示された確認画面">

### 5. 元に戻す、またはごみ箱を空にする

気が変わったら、Windows のごみ箱から復元できます。移動した項目は **Cleanup history** に残ります。
**容量が空くのは、ごみ箱を空にしたときです。** WhereIsMyGB がごみ箱を空にすることはありません。

<img src="docs/images/moved-en.png" width="820" alt="9 項目をすべて移動した結果画面">

## 任意機能: 不明な項目を AI が推定

既定ではオフです。**Settings** でオンにすると、ルールで説明できない 100 MB 以上の項目に
「AI guess」の説明が付きます。AI は説明するだけで、判定の変更、項目の選択、移動はできません。

| 動作する場所 | PC の外に出るもの |
|---|---|
| **この PC**（内蔵 AI、既定） | ファイルの情報は出ません。同意後にモデルを huggingface.co から一度だけダウンロードします |
| **Claude**（自分の API キー） | マスクしたフォルダー情報。最初の送信前に、送る内容をそのまま表示します |
| **OpenAI 互換サーバー** | 同じ内容が、入力したサーバーへ送られます。自分の PC で動くサーバーなら外には出ません |

<img src="docs/images/settings-en.png" width="640" alt="AI がオフで、内蔵 AI が選ばれた設定画面">

## 認識できるもの

- **ゲーム:** Steam、Epic Games、Battle.net、Riot、EA、Ubisoft、GOG、Xbox のゲームと、正しい削除方法
- **開発ファイル:** `node_modules`、`.venv`、ビルド成果物、パッケージキャッシュ
- **AI モデル:** Hugging Face、Ollama のモデル（モデル単位）
- **コンテナーと仮想マシン:** Docker、WSL のディスク
- **Windows とアプリ:** 一時ファイル、ブラウザーやアプリのキャッシュ、`Windows.old`、古いインストーラー
- **韓国の公開鍵証明書（NPKI、GPKI、EPKI）:** 常に保護

判定は決められた[ルール](src/whereismygb/rules/catalog)が行い、複数当てはまる場合は最も厳しいものに
従います。サイズはハードリンク、クラウドのみのファイル、ごみ箱の上限を考慮して計算します。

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

## インストール

必要なもの: Windows 10 22H2 以降、x64（整理は Windows のみ。スキャンとレポートは Linux・macOS
でも動作）。

### 今すぐ試す

最初のリリースまでは、このリポジトリのコピーから実行します（Python 3.12 以上と
[uv](https://docs.astral.sh/uv/) が必要）。

```console
git clone https://github.com/ggreing/WhereIsMyGB.git
cd WhereIsMyGB
uv sync                        # または: py -3.13 -m uv sync
uv run whereismygb-gui         # ウィンドウ
uv run whereismygb --help      # コマンドライン
```

内蔵 AI エンジンはインストーラーにのみ含まれます。`main` への push のたびに、署名なしのテスト用
インストーラーもビルドされます。
[Actions](https://github.com/ggreing/WhereIsMyGB/actions/workflows/ci.yml) で最新の実行を開き、
`installer-ci` をダウンロードしてください（GitHub へのサインインが必要、7 日間保存）。

### Windows アプリ（推奨）

1. [リリースページ](https://github.com/ggreing/WhereIsMyGB/releases)から
   `WhereIsMyGB-0.0.1-setup-x64.exe` をダウンロードします（*リリース後*）。
2. 実行します。**管理者権限は不要です。** 現在のユーザーだけに
   `%LOCALAPPDATA%\Programs\WhereIsMyGB` へインストールし、スタートメニューに
   WhereIsMyGB を追加します。デスクトップアイコンと `whereismygb` コマンドの PATH 追加は
   任意です（既定はオフ）。
3. セットアップが終わると WhereIsMyGB が開きます。ドライブを選び、[使い方](#使い方)に沿って進めます。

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
gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/WhereIsMyGB
gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/WhereIsMyGB
```

## コマンドラインの使い方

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

## 設計ドキュメント

- [設計ドキュメント（韓国語）](docs/DESIGN.md)
- [アーキテクチャ決定記録（ADR、韓国語）](docs/adr/README.md)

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
