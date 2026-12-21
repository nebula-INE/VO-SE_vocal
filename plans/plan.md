# 🎙️ VO-SE Vocal 開発計画（2026年度）

## 1. プロジェクトビジョン
**「重音テトをはじめとする日本の歌声キャラクターを、最高の国産エンジンで歌わせる」**

- Synthesizer V のような「完璧に滑らかな歌声」ではなく、**キャラクターごとの「個性（クセ）」を最大限に活かす**エンジンを目指す。
- UTAU 音源と完全互換（ドラッグ&ドロップで追加可能）を維持しつつ、**公式キャラクターをブランド化**し、有料/無料のボイスバンクを展開する。
- **「生（ナマ）」モード**（UTAUライクな生々しさ）と **「艶（ツヤ）」モード**（滑らかで聞きやすい）をユーザーが選択可能にし、どちらの層も取り込む。

---


## 2. 新しい競争優位性：Google Drive を中心にした Web / Desktop エコシステム

**Webで始め、Desktopで続け、どちらで保存しても同じプロジェクトへ戻れること**を VO-SE の主要な差別化にする。

- Google アカウントは**任意**とし、ログインしなくても Web / Desktop のどちらも全ての基本制作機能を利用できる。
- ローカルモードを標準起動にし、Web は IndexedDB / OPFS とファイル入出力、Desktop は通常のファイルシステムで `.vos` を保存・読み込み・自動復旧できる。
- Google アカウント連携と Google Drive への直接保存・端末間同期は、利用者が明示的に有効化した場合だけ提供する。
- 共通の標準プロジェクト形式を `.vos` に統一し、Web / Desktop の両方で開けるようにする。
- 現行の JSON ベース `.vose` は後方互換の読み込み対象として残す。
- `.vos` はノート・調声・トラック・ミキサー状態だけでなく、ユーザー所有の音声素材も保持できる自己完結型パッケージにする。
- Web版の編集可能プロジェクト書き出しは `.vos` に統一する。Webでもレンダリングした WAV の取得は可能にし、Desktop の UST / VSQX / SVP / MIDI 変換出力は維持する。
- Drive上のファイルIDとバージョンを基準に、Web→Desktop→Webの引き継ぎと競合編集保護を実装する。
- UTAUボイスバンクはライセンス・容量を尊重し、ユーザーの明示的な選択なくDriveへ複製しない。
- 囲い込みを目的にバックアップ・移行・ユーザーデータの取り出しを妨げない。長期的な定着は、同期の利便性とVO-SE内での制作価値で実現する。

実装仕様と段階的な完了条件は [docs/GOOGLE_DRIVE_ECOSYSTEM.md](../docs/GOOGLE_DRIVE_ECOSYSTEM.md) を参照。

### 2.1 実装ロードマップ（この順番で進める）

| 順序 | 実装単位 | 主な変更対象 | 完了条件 |
|---|---|---|---|
| Phase 0 | 共通プロジェクト仕様 | JSON Schema、format version、asset ID、共通テスト fixture | Web / Desktop が同じ fixture を解釈できる |
| Phase 1 | .vos パッケージエンジン | Web reader/writer、Python reader/writer、SHA-256、ZIP 検証 | Web → Desktop → Web の往復でデータと素材が保持される |
| Phase 2 | ローカル保存と復旧 | Web IndexedDB / OPFS、.vos ファイル入出力、Desktop 保存、autosave | Google 未接続で作成・編集・再起動後の復旧・WAV 出力ができる |
| Phase 3 | Web Drive 手動連携 | Google OAuth Code Flow、Drive file list / open / save | 認証をキャンセルしてもローカル作業が継続する |
| Phase 4 | Desktop Drive 手動連携 | Native OAuth + PKCE、OS credential store、Drive open / save | Web と Desktop が同じ Drive file ID の .vos を扱える |
| Phase 5 | 自動同期と競合保護 | 同期キュー、revision 比較、競合コピー、オフライン復帰 | 競合・通信断で片方の変更も黙って失われない |

**実装順の原則**
- OAuth や Drive API から着手せず、共通モデルと .vos の互換性を先に完成させる。
- 最初に Web / Desktop のローカル保存を完成させる。Google アカウントは全工程で必須にしない。
- Drive はまず手動 Open / Save を完成させ、その後に自動同期を追加する。
- 各 Phase は個別 PR とテストで段階的に統合し、既存の合成・再生・WAV レンダリングを回帰させない。
- Web のオフライン起動は PWA / Service Worker によるアプリシェルの初回キャッシュ完了後を対象とする。初回ロード前から完全オフラインで使えるとは扱わない。

**リリース受け入れ条件**
- Google ログインなしで Web / Desktop の基本制作・ローカル保存・読み込み・復旧・WAV 出力ができる。
- 同じ .vos を Web と Desktop で往復しても、ノート、歌詞、調声値、トラック、エフェクト、同梱素材が失われない。
- Drive 接続後も .vos は利用者が通常ファイルとして取得・バックアップできる。
- Drive 未同期・同期失敗・競合を UI で区別し、保存状態を誤表示しない。
- UTAU ボイスバンクは、利用者が明示的に選択しない限りアップロードしない。

## 3. 優先度別タスク

### 🔴 優先度 1（即時対応：ビルド・起動の致命的バグ）

| 問題 | 原因 | 解決策 |
|------|------|--------|
| 公式音源がロードされない | `pack_all_voices.py` が空のヘッダを生成している | `assets/official_voices/` 以下の WAV を正しく `voice_data.h` に埋め込むようスクリプトを修正 |
| Windows で Core Engine が読み込めない | DLL パス解決が `sys._MEIPASS` に依存し、PyInstaller バンドルで失敗する | `get_engine_library_path()` を強化し、`os.add_dll_directory()` を Windows で呼び出す |
| 起動直後にクラッシュ（`rtmidi` 関連） | `vose_pro.spec` に `rtmidi` が明示されていない | `.spec` の `hiddenimports` に `rtmidi` と `mido.backends.rtmidi` を追加 |

---

### 🟠 優先度 2（ユーザー体験・競合優位性）

#### 2.1 Windows UI 崩れの修正
- **問題**：Mac 前提のスタイルシート、固定ピクセル幅、高DPI非対応。
- **対策**：
  - `main_window.py` の `apply_apple_refined_style()` を OS 分岐させ、Windows では `"Segoe UI"` / `Meiryo` を使用し、フォントサイズを 9pt に調整。
  - `keyboard_sidebar_widget.py` の `setFixedWidth(72)` を `setMinimumWidth(72)` + サイズポリシーに変更。
  - スクロールバーのハンドル高さを Windows では 30px に拡大。

#### 2.2 「生モード」と「艶モード」の実装
- **概要**：ユーザーが GUI 上で切り替えられる音質プリセットを提供。
- **技術的実装**：
  - `main_window.py` にコンボボックスを追加（`QComboBox`）。
  - 選択値を `vo_se_engine.py` に渡し、C++ エンジンの `execute_render()` の第4引数（`mode_flag`）を 0（生）または 1（艶）に設定。
  - **生モード**：WORLD の `q1` パラメータを 0.0 にし、`aperiodicity` をそのまま維持。AI ピッチ補正を弱める。
  - **艶モード**：`q1` を -0.15（従来）に戻し、ノイズ成分を抑え、AI 補正を強める。

#### 2.3 公式キャラのブランド化
- **ギャラリー表示**：公式音源を金色枠で囲み、最上部に固定表示する。
- **プレミアム感**：公式カードクリック時に「VO-SE 公式チューニング済み」バッジを表示。
- **音源管理**：公式音源は `assets/official_voices/` に ZIP 圧縮し、初回起動時に解凍する仕組みを導入（`voice_manager.py` に `extract_official_voices()` を追加）。

---

### 🟡 優先度 3（機能拡張・シンケンザーV との差別化）

| 機能 | 目的 | 実装方法 |
|------|------|----------|
| **Undo/Redo のピッチグラフ対応** | `GraphEditorWidget` の編集も履歴に残す | `GraphEditorWidget` にスナップショット機能を追加し、`HistoryManager` と連携 |
| **エフェクトチェーン GUI** | コンプ・リバーブ・EQ をノードエディタ風に操作 | `modules/gui/effects_panel.py` を新設し、DSP パラメータをスライダーで制御 |
| **VST/AU プラグイン対応** | DAW 内で VO-SE を使えるようにする | `Juce` や `iPlug2` を利用したラッパーを開発（中長期） |
| **AI モデルの多様化** | 「テトモード」「リアルモード」などプリセット追加 | ONNX モデルを複数用意し、ユーザーが選択できるようにする |

---

## 4. リリース・マーケティング戦略

- **バージョン 1.0**（2026年 Q3）：上記優先度1・2を全て修正し、公式音源「重音テト（仮）」を同梱。Windows/Mac/Linux で安定動作を確認。
- **バージョン 1.5**（2026年 Q4）：「艶モード」を標準搭載し、有料公式ボイスバンク（例：テト・エモーショナル）を販売開始。
- **コミュニティ**：Discord サーバーを開設し、ユーザーが作成した音源設定（OTO パラメータ）を共有できる「プリセットストア」を Web 上に構築。

---

## 5. 技術的負債（継続的改善）

- **コードのモジュール化**：`main_window.py`（約 6000 行）をさらに分割し、`ui/` `controllers/` `models/` に整理。
- **テスト自動化**：`pytest` と `GitHub Actions` を強化し、Windows/macOS/Linux でビルド＆スモークテストを毎回実行。
- **ドキュメント**：API リファレンスとユーザーマニュアルを `docs/` に整備。

---

## 6. 成功指標（KPI）

- GitHub Stars ⭐ 1,000 超え
- 月間アクティブユーザー（MAU）500 人
- UTAU 音源の互換性レポートで「問題なし」が 90% 以上
- 公式音源のダウンロード数（有料含む）1,000 件/月

---

**この計画は、開発コミュニティのフィードバックを元に随時アップデートします。**
