# VO-SE vocal

日本語の歌声を作るための音声合成エディタです。Python (PySide6) のGUIと C++20 の合成エンジンで構成され、ブラウザで動くWeb版（React + WebAssembly）も開発しています。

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
