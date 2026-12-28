# VO-SE vocal © 2026 SEKOIA. All rights reserved. 無断での複製・改変・再配布を禁止します。

日本語の歌声を作るための音声合成エディタです。Python (PySide6) のGUIと C++20 の合成エンジンで構成され、ブラウザで動くWeb版（React + WebAssembly）も開発しています。

© 2026 SEKOIA. All rights reserved.

ソースコードは学習・参考目的で閲覧できます。
コードの複製、改変、再配布、商用利用は、許可なく行えません。
公式に配布するアプリは、無料で利用できます。
作った歌声や楽曲は、商用を含めて自由に使えます（使用する音源の規約に従ってください）。
同梱する第三者のライブラリや音源には、それぞれのライセンスが適用されます。

## 主な機能

- ピアノロールでのノート・歌詞編集、ピッチカーブ編集
- 歌詞の一括入力（小書き仮名・長音のモーラ分割に対応）
- UTAU形式の音源（oto.ini）を使った合成
- 複数のボーカルトラックとWAVトラック、ミキサー、エフェクト
- トラックごとの音源切り替え
- UST / VSQX / SVP / MIDI などの外部形式に対応

Web版とデスクトップ版の対応状況は [PLATFORM_PARITY.md](docs/PLATFORM_PARITY.md) を参照してください。

## インストール

[Releases](https://github.com/nebula-INE/VO-SE_vocal/releases) から、OSに合ったファイルをダウンロードします。

| OS | ファイル |
|---|---|
| Windows | `VO-SE_vocal_Win.exe` |
| macOS (Apple Silicon) | `VO-SE_vocal_Mac_AppleSilicon.dmg` |
| macOS (Intel) | `VO-SE_vocal_Mac_Intel.dmg` |
| Ubuntu / Linux Mint (amd64) | `vo-se-vocal_amd64.deb` |

### Windows

ダウンロードした `.exe` を実行します。

### macOS

`.dmg` を開き、アプリを「アプリケーション」フォルダにコピーします。

現在は Apple の公証を受けていないアドホック署名で配布しているため、初回起動時に警告が出ます。一度起動を試したあと、「システム設定」→「プライバシーとセキュリティ」→「このまま開く」を選んでください（古いmacOSでは、アプリを右クリック →「開く」）。

### Linux

`.deb` をダブルクリックし、ソフトウェアマネージャーでインストールします。依存ライブラリは自動で導入されます。インストール後はアプリケーションメニューの **VO-SE vocal** から起動できます。

## 使い方

### 基本の流れ

1. 右上の「音源を追加」から、UTAU音源（`oto.ini` の入ったフォルダ、またはZIP）を取り込みます。
2. ピアノロールの空いている場所をダブルクリックして、ノートを置きます。
3. ノートをダブルクリックして歌詞を入力します。複数文字を入れるとノートが分割されます。まとめて入れる場合は「歌詞一括入力」を使います。
4. `Space` キーで再生して確認します。
5. 「ファイル」メニューの「WAV書き出し」で音声を保存します。

音源は同梱の利用規約を確認してから使ってください。

### 操作一覧

macOSでは `Ctrl` を `⌘` に読み替えてください。

| 操作 | 方法 |
|---|---|
| ノートを移動 | ドラッグ |
| ノートの長さを変更 | 右端をドラッグ |
| 範囲選択 | 空いている場所をドラッグ |
| ノートを複製 | `Ctrl` + ドラッグ |
| ノートを削除 | `Delete` / `Backspace` |
| コピー / 貼り付け | `Ctrl+C` / `Ctrl+V` |
| 元に戻す | `Ctrl+Z` |
| 前後のノートを選択 | `Alt` + `←` / `→` |
| 横方向の拡大・縮小 | `Ctrl` + マウスホイール |
| パラメータ切り替え（Pitch / Gender / Tension / Breath） | `1`〜`4` |

### 読み込みと書き出し

- 読み込み: `.vos` / `.vose` / `.ust` / `.vsqx` / `.svp` / `.mid`
- 書き出し: WAV / MIDI / UST / VSQX / SVP

## 仕様

| 項目 | 内容 |
|---|---|
| 合成エンジンの内部サンプルレート | 44.1kHz（異なるレートのWAVは変換して読み込みます） |
| 音源形式 | UTAU音源（`oto.ini`）、単独音（CV） / 連続音（VCV） |
| ノートのIntensity | 0〜200（標準100） |
| トラック音量 / パン | 0〜100% / -100〜+100 |
| マスターエフェクト | コンプレッサー、リバーブ、EQ |
| ピッチ拡張 | UST Mode 2（PBS / PBW / PBY / PBM）を保持して合成 |

### UTAU Flags

デスクトップ版では、ノートの詳細編集でFlagsを編集・保持できます。JUCEプラグイン（開発中）が解釈するのは次の3つです。

| Flag | 内容 | 値の扱い |
|---|---|---|
| `g` | ジェンダー（フォルマント） | -100〜100 |
| `B` | 息成分 | 0〜100 |
| `t` | 音程シフト | 1 = 10セント |

### プロジェクトファイル

`.vos` は無圧縮（STORE）のZIPで、`manifest.json`、`project.json`、任意の音声ファイルを含みます。UTAU音源は含まれません。詳しくは [VOS_FORMAT.md](docs/VOS_FORMAT.md) を参照してください。

## ソースから実行する

### デスクトップ版

Python 3.10、CMake、C++20対応コンパイラが必要です。

```bash
git clone https://github.com/nebula-INE/VO-SE_vocal.git
cd VO-SE_vocal
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-desktop.txt

# 合成エンジンのビルド
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release --target vose_core

python main.py
```

AIによる音声適応・学習ツール（`modules/ai`）を使う場合は、`requirements-training.txt` も追加でインストールしてください。

### Web版

Node.js が必要です。

```bash
npm install
npm run dev   # http://127.0.0.1:3000
```

## テスト

```bash
pytest        # Python
npm test      # Web
```

## 構成

| パス | 内容 |
|---|---|
| `main.py` | デスクトップ版の起動ファイル |
| `modules/` | GUI、音声処理、データ形式などのPythonコード |
| `assets/src/` | C++エンジンとWeb版のソース |
| `include/` | C++ヘッダ |
| `server.js` | Web版のサーバー |
| `juce_plugin/` | JUCEプラグイン（開発中） |
| `docs/` | 仕様書 |
| `tests/` | テスト |

## ドキュメント

- [.vos プロジェクト形式](docs/VOS_FORMAT.md)
- [ローカルプロジェクト保存](docs/LOCAL_PROJECT_STORAGE.md)
- [Google Drive連携](docs/GOOGLE_DRIVE.md)
- [Lint方針](docs/LINT_POLICY.md)
