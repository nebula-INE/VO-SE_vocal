# VO-SE Web / Desktop 共通プロジェクト・クラウド基盤 設計仕様

## 1. プロダクト方針

VO-SE は「Web で始め、Desktop で続け、どの環境でも自分のプロジェクトを開ける」制作環境を目指す。Google Drive はこの体験を便利にする任意のクラウド保管先であり、アプリ利用の前提条件にはしない。

### 必ず守る原則

1. **ローカルファースト・ログイン不要**：Google アカウントなしで Web / Desktop の新規作成、編集、再生、保存、読み込み、復旧、WAV レンダリングを利用できる。
2. **同じプロジェクト形式**：Web / Desktop で共通の自己完結型プロジェクト形式を .vos に統一する。
3. **Drive はオプション**：Drive 接続は利用者が自分で有効化した場合のみ行う。認証のキャンセル、失効、通信障害、連携解除でローカル作業を止めない。
4. **保存の正確性を最優先**：保存完了と表示するのは実際に保存できた場合だけ。Drive 未同期の状態を「同期済み」と表示しない。
5. **ユーザーデータを人質にしない**：.vos は通常ファイルとしてコピー・バックアップ・移動できる。プロジェクトや素材の取り出しを妨げず、ログイン壁、透かし、保存数制限、レンダリング品質制限を設けない。
6. **音源の権利を尊重**：UTAU ボイスバンクは既定で .vos / Drive に複製しない。ユーザー自身が取り込んだ音声素材と音源ライブラリを区別する。

### 利用モード

- **ローカルモード（標準）**：ログイン不要。Web はブラウザ内ストレージとファイル入出力、Desktop は OS のファイルシステムを利用する。
- **Drive 接続モード（任意）**：Google アカウントを接続し、通常の Google Drive フォルダに .vos を保存・読み込みする。
- **自動同期（後続機能）**：Drive 接続後に明示的に有効化する。初期リリースでは手動の「Drive から開く / Drive に保存」を先に安定させる。

## 2. 目標と対象範囲

### Web / Desktop 共通の必須機能

- プロジェクトの新規作成、編集、再生、ローカル保存、読み込み、名前変更、複製、復旧。
- テンポ、トラック、ノート、歌詞、ピッチ等の調声情報、音源識別情報、トラック/マスターエフェクト、ミキサー状態などの保持。
- Web で作成した .vos を Desktop で開き、Desktop で保存したものを Web で再び開ける往復互換。
- プロジェクトに含めることを選んだユーザー所有の音声素材の同梱。
- 利用可能なローカル合成エンジンによる WAV レンダリング。Google ログインや Drive 通信はレンダリング条件にしない。

### エクスポート方針

- Web の編集可能なプロジェクト保存・書き出し形式は .vos を標準とする。
- Web での WAV レンダリング・ダウンロードは維持する。.vos のみに制限するのは編集可能なプロジェクトファイルの書き出しであり、完成音声の取得を制限する意味ではない。
- Desktop の UST / VSQX / SVP / MIDI 等の既存変換書き出しは維持する。
- 既存 .vose JSON は読み込み互換を維持する。移行後も元ファイルを上書きせず、新しい .vos として保存する。
- 外部形式からの読み込み機能は、現在の対応状況を維持する。Web の .vos 標準化を理由に既存の読み込み互換を壊さない。

## 3. 全体アーキテクチャ

データモデル・保存形式・保存先を分離する。UI から ZIP や Drive API を直接呼び出さない。

| 層 | 責務 | 実装方針 |
|---|---|---|
| 共通プロジェクトモデル | Web/Desktop が共有する意味上のプロジェクト状態 | バージョン付き JSON Schema と共通 fixture を基準にする |
| 形式アダプター | 既存 Web / Desktop データを共通モデルへ変換 | 現行 .vose JSON の読み込み・旧データ変換をここに集約 |
| .vos アーカイブ | project JSON と添付素材の梱包・検証 | Web は ZIP 実装、Desktop は Python zipfile。共通仕様と fixture で互換を保証 |
| ローカルストア | 自動保存・復旧・ファイル入出力 | Web: IndexedDB / OPFS とファイル API、Desktop: OS ファイルシステム |
| クラウドアダプター | Drive の一覧・読み込み・更新 | UI から分離した Web / Desktop 各クライアント |
| 同期コーディネーター | 競合検出、同期状態、オフライン再試行 | ローカル保存を先に確定し、クラウド失敗は別状態として扱う |

### 共通モデルの基本ルール

- Web 固有の Blob URL、ブラウザ File オブジェクト、Desktop 固有の絶対パスを共通 JSON の永続参照として保存しない。
- 音声素材は asset ID で参照する。ファイルシステムの絶対パスや blob: URL を asset ID の代わりにしない。
- ノートの時間表現、音源 ID、トラック種別、音量・パン、エフェクト、各種調声値を明示的に定義する。
- 未知の任意メタデータは、破壊せず保持できる拡張領域を設ける。必須フィールドの欠落・型違い・NaN/Infinity は読み込み時に検出する。
- Web と Desktop のどちらか一方だけにしか意味がない UI 状態は、必要性を判断して共通データとローカル UI 状態を分離する。

## 4. .vos ファイル仕様

.vos は ZIP コンテナとする。中身の仕様は公開し、将来のバージョンアップでも既存ファイルを安全に読み込めるようにする。

### 必須エントリ

- manifest.json：形式識別子、形式バージョン、プロジェクト UUID、作成/更新情報、素材一覧。
- project.json：共通プロジェクトモデル本体。
- assets/：プロジェクトに同梱するユーザー所有の音声素材。

### manifest の素材情報

各 asset は少なくとも次の情報を持つ。

- 一意な asset ID
- アーカイブ内の相対パス
- MIME type と拡張子
- 非圧縮サイズ
- SHA-256
- 元ファイル名（表示用。パス解決には使わない）
- 用途（wave track / recording / other 等）

保存時に同じ SHA-256 の素材が複数あれば重複格納を避けてよい。ただし project.json 上の各参照先は維持する。

### 形式バージョンと移行

- format ID と major/minor version を持つ。
- 同じ major 内の後方互換な追加と、major 更新を分ける。
- 読み込みは現在のバージョンを検証してから内部モデルへ変換する。
- 旧 .vose は専用アダプターで読み込み、共通モデルへ変換する。変換結果の検証に失敗した場合は元の内容を保持し、破損した状態で上書き保存しない。
- 将来のバージョンで未対応の必須機能を含む場合、黙って一部を捨てず「このバージョンでは安全に開けない」と明示する。

### 音声素材とボイスバンクの扱い

- プロジェクトの wave track やユーザー録音など、ユーザーが所有し同梱を選択した素材は .vos に含め、別端末でも利用できるようにする。
- Web で Blob URL しか残っていない素材は URL 文字列を保存するだけでは不十分。Blob 本体をローカル資産ストアから取得し、アーカイブへ格納する。
- 素材を取得できない場合は、保存成功と誤表示せず、対象素材名と再リンク/除外の選択肢を示す。
- Desktop の外部ファイル参照は、.vos 保存時に「同梱する」か「外部参照として残す」かを明示する。別端末では外部参照が解決できない可能性を表示する。
- UTAU ボイスバンクは既定で同梱しない。音源名、voicebank ID、必要な識別情報を保持し、別端末に存在しない場合は同じ音源フォルダを再指定できるようにする。ユーザーが権利を確認して明示選択した場合の扱いは別途設計する。

### 安全な ZIP 読み込み

- ZIP 内の絶対パス、親ディレクトリ参照、パストラバーサル、シンボリックリンク、重複/正規化後に衝突するエントリを拒否する。
- エントリ数、個別ファイルサイズ、合計展開サイズ、圧縮率に上限を設ける。
- manifest にないファイル、manifest と実体が一致しないファイル、SHA-256 不一致を検出する。
- メモリ枯渇を避けるため、大きな素材はストリーミングで処理する。
- 展開先へ直接パスを書き出さず、検証済みの内部 asset ID で扱う。
- 不正ファイルを開いても現在編集中のプロジェクトを破壊しない。新しい一時状態で検証を完了してから切り替える。

## 5. ローカル保存とオフライン動作

### Web 版

- IndexedDB をプロジェクトメタデータ・小規模状態の保存先とし、大きな音声 Blob は OPFS または IndexedDB Blob ストアに格納する。
- File System Access API 対応ブラウザでは、利用者が選択したファイル/フォルダへ直接 .vos を保存できるようにする。
- 非対応ブラウザでは .vos のダウンロードとファイル選択による読み込みにフォールバックする。
- ローカルの復旧データは編集状態から定期生成し、書き込み失敗・容量不足・権限拒否をユーザーに知らせる。
- ブラウザストレージは利用者が消去でき、容量保証もない。IndexedDB / OPFS だけを唯一の永続保存先とせず、通常の .vos ファイルへの保存を案内する。
- ネットワークなしで起動できる Web オフライン体験は PWA / Service Worker によるアプリシェルの事前キャッシュ後を対象とする。初回訪問時、またはキャッシュ未完了の端末で、ネットワークなしに Web アプリ本体を取得できるとは約束しない。
- WASM、UI、必要なローカル素材をキャッシュし、オフライン時に使えないクラウド機能は無効表示にする。レンダリングに必要なエンジンが未キャッシュの場合は理由を表示する。

### Desktop 版

- OS の通常ファイルシステムに .vos を保存する。
- 保存は同じディレクトリ内の一時ファイルへ書き、flush / fsync 相当を行ってから atomic replace する。保存中断で既存ファイルを壊さない。
- 既存 ProjectAutosaveStore のクラッシュ復旧を共通プロジェクトモデルに接続する。旧 .vose 復旧データも読み込み対象にする。
- 自動保存とユーザー指定ファイル保存は区別し、どちらが最新かを起動時に判定できるようにする。

### 共通の保存 UI

- 状態を「未保存の変更あり」「ローカル保存済み」「Drive 同期待ち」「Drive 同期済み」「競合あり」「保存失敗」に分ける。
- ローカル保存が完了した時点でローカル保存済みと表示し、Drive 同期完了と混同しない。
- 保存先、最終保存時刻、同期対象、素材不足を確認できるようにする。
- Google ログインの案内は任意の設定項目として表示し、初回起動や保存ボタンを妨げない。

## 6. Google Drive 連携

### 権限と認証

- Drive scope は原則 drive.file のみを要求する。Drive 全体を読む広い scope は使わない。
- Web は Google Identity Services の Authorization Code モデルを利用する。OAuth code の交換と client secret の保持はサーバー側に置く。secret をブラウザ bundle、Git、ログに含めない。
- Web の access token は MVP ではメモリ上に保持し、localStorage / IndexedDB / .vos に保存しない。期限切れなら利用者の操作で再認証する。
- Desktop は Native App OAuth + loopback callback + PKCE を利用する。必要な token は OS の Keychain / Credential Manager / Secret Service 等へ保存し、平文ファイルや .vos に格納しない。
- 認証キャンセル、権限拒否、トークン失効、アカウント切り替え、連携解除を正常な状態として処理する。どの場合もローカル機能は継続する。

### Drive 上の保存先とファイル ID

- Drive の通常フォルダ My Drive / VO-SE Projects を利用する。隠し appDataFolder をユーザーのプロジェクト置き場にしない。
- 初回利用時に利用者の許可を得てフォルダを作成する。
- Drive ファイル ID を同期対象の識別子とし、ファイル名だけで同一プロジェクトと判断しない。
- ローカル側には Drive file ID、アカウント識別子、最終同期 version、最終同期 hash などの接続メタデータを別管理する。認証 token をプロジェクト内に入れない。
- Web と Desktop は各環境でそれぞれ認証し、同じ Drive ファイル ID を開く。ログイン状態や token を環境間でコピーしない。
- 大きな .vos は Drive の resumable upload を使い、中断から回復できるようにする。

### 同期と競合

- 最初は明示的な Open / Save を実装し、安定後に自動同期を追加する。
- Drive へ送る前に必ずローカル保存を確定する。Drive API の失敗でローカルの変更を破棄しない。
- 更新時は file ID と version / revision 情報を確認し、前回同期以降にリモートが更新されていれば上書きを中止する。
- 競合時は「ローカル版を保持」「Drive 版を別名で取得」「競合コピーを作成」など復旧可能な選択肢を示す。自動で片方を消さない。
- オフライン中はローカル編集を続け、同期待ちとして記録する。再接続時はリモート version を再確認してから同期する。
- 連携解除時は token を破棄するが、ローカル .vos と既存のユーザーデータを削除しない。

## 7. リポジトリ内の実装対象

| 領域 | 現状 | 実装内容 |
|---|---|---|
| Web 共通データ変換 | assets/src/utils/voseProject.ts に JSON parse / serialize がある | 共通モデルへの変換、旧 .vose adapter、asset ID 参照を分離 |
| Web UI | App.tsx と ProjectSheet.tsx が import / export を接続 | .vos open/save を追加し、編集可能プロジェクト書き出しを .vos に統一。WAV export は維持 |
| Desktop 保存 | modules/gui/mixins/project_io_mixin.py に JSON .vose 保存/読込がある | .vos 拡張子の dispatch、Python archive reader/writer、旧 .vose 読み込み |
| Desktop 復旧 | modules/utils/project_autosave.py が JSON snapshot を atomic save | 共通モデルの復旧、旧 snapshot 互換、破損ファイルの隔離 |
| 共通仕様 | 現状は docs 中心 | schemas/vos-project.schema.json と tests/fixtures/vos を追加 |
| Web ローカル資産 | Blob URL は既存 serializer で永続化対象外 | IndexedDB / OPFS の asset registry を用意し、Blob 本体を .vos へ梱包 |
| Drive Web | OAuth / API は未実装 | assets/src/services/googleDrive.ts 等に UI 非依存の API client を作成 |
| Drive Desktop | OAuth / API は未実装 | modules/integrations/google_drive/ に認証・ファイル操作を分離 |
| Web オフライン | PWA キャッシュを要確認 | Service Worker / manifest / WASM キャッシュと初回キャッシュ完了表示 |

上記のファイル名は既存構成を基準にした配置案。実装開始時に実ファイルの責務を確認し、既存の安定した処理を不用意に置き換えない。

## 8. 段階的な実装計画

### Phase 0 — 共通仕様とテスト土台

- 共通プロジェクト JSON Schema、format ID、versioning、asset ID の規約を確定。
- .vos の manifest / project / assets fixture を作成する。
- テスト用 fixture に vocal track、wave track、歌詞、ノート、ピッチ/調声値、複数トラック、エフェクト、ユーザー音声素材、音源未検出状態を含める。
- Web / Desktop 両方で fixture の読み込みと再出力を行い、意味上の値が一致する比較テストを作る。

**完了条件**：Web / Desktop で同じ fixture を解釈でき、仕様と互換テストが CI で実行される。

### Phase 1 — .vos アーカイブエンジン

- Web の .vos writer / reader を実装。
- Desktop の Python zipfile writer / reader を実装。
- SHA-256 とサイズ、ZIP 安全性、未知バージョン、破損ファイルを検証。
- 旧 .vose の読み込みを共通モデルへの変換として実装。
- asset ID と Blob / ファイル素材を接続する。

**完了条件**：同一 fixture が Web → Desktop → Web で往復でき、ノート・調声・エフェクト・素材参照が失われない。破損 ZIP / path traversal / checksum 不一致のテストが通る。

### Phase 2 — ローカルファースト UI

- Web の .vos ファイル選択 / ダウンロード保存を実装。File System Access API は progressive enhancement とする。
- Desktop の .vos 保存 / 読み込みと旧 .vose import を実装。
- Web IndexedDB / OPFS のローカルプロジェクトと復旧を実装。
- Desktop autosave / recovery を共通モデルへ接続。
- Web の編集可能プロジェクト書き出しを .vos に一本化し、WAV レンダリングは維持。
- 保存状態、未同梱素材、再リンク必要音源を UI 表示する。

**完了条件**：Google 未接続の Web / Desktop で新規作成、保存、再起動後の読み込み、復旧、WAV 出力ができる。Web と Desktop の往復試験が通る。

### Phase 3 — Web Google Drive 手動連携

- Google Cloud Project / Drive API / OAuth client を準備。
- Web Authorization Code フローとサーバー側 code exchange を実装。
- 接続 / 解除、Drive ファイル選択、VO-SE Projects フォルダ、一覧、Open、Save を実装。
- Drive file ID と version の記録、ローカル保存優先の失敗処理を実装。

**完了条件**：同一 Google アカウントで Web から Drive の .vos を保存・読み込みでき、OAuth をキャンセルしてもローカル作業を継続できる。

### Phase 4 — Desktop Google Drive 手動連携

- Windows / macOS / Linux の OAuth loopback + PKCE を実装。
- 各 OS の credential store を利用。
- Web と同じ Drive file ID の一覧 / Open / Save を実装。
- 大きなファイルの中断・再開と認証期限切れをテスト。

**完了条件**：Web で保存したプロジェクトを Desktop で開き、Desktop で変更保存した内容を Web で再取得できる。

### Phase 5 — 自動同期・競合保護・運用

- debounce autosave、同期キュー、再試行、キャンセル。
- Drive revision / version による競合検出と競合コピー作成。
- 同時編集、オフライン復帰、権限失効、容量不足、API rate limit の処理。
- PWA のオフライン起動と WASM / 必要アセットのキャッシュ状態を整える。
- ログに token やプロジェクト内容を出さないこと、個人データの取り扱いを検証する。

**完了条件**：通信断・アカウント切替・複数端末同時編集があっても、ローカル変更と Drive 側データのどちらも黙って失われない。

## 9. 必須テスト一覧

- .vos の Web → Desktop → Web 往復、Desktop → Web → Desktop 往復。
- 複数トラック、wave track、ユーザー音声素材、ノート/ピッチ/歌詞/エフェクト保持。
- 既存 .vose 読み込み、旧 autosave 復旧、未知バージョンの安全な拒否。
- ZIP traversal、絶対パス、重複エントリ、巨大展開、checksum 不一致、壊れた JSON。
- Blob URL しかない素材、素材ストアから Blob を取得できないケース、外部パス未解決ケース。
- Google 未接続、認証キャンセル、権限拒否、token 期限切れ、連携解除。
- Drive 保存中の通信断、二重更新、競合、アップロード中断。
- Web のストレージ quota / 消去 / File System Access 非対応、PWA キャッシュ未完了。
- 各 OS の Desktop 保存中断・権限拒否・ディスク容量不足。
- ローカル保存に失敗した場合に「保存済み」と誤表示しないこと。

## 10. セキュリティ・運用・公開準備

- Google OAuth secret は環境変数または安全な secret store で管理し、Git や配布物へ含めない。
- Google Drive は利用者が明示選択したファイルだけにアクセスし、Drive 全体の読み取り権限を求めない。
- OAuth token、個人ファイル名、音声素材の内容を通常ログへ出さない。
- プライバシーポリシー、利用規約、Google API Services User Data Policy の Limited Use 条件、OAuth verification の要否を公開前に確認する。
- Drive を接続しないユーザーにも、データ保存・バックアップ・WAV 書き出しを含む基本機能を提供する。
- Google Cloud 側の OAuth client / consent screen / authorized origin / redirect URI の設定は実装コードとは別の導入作業として管理する。

## 11. 実装開始時の優先順位

1. Phase 0 の共通仕様とテスト fixture。
2. Phase 1 の .vos reader / writer と .vose 移行。
3. Phase 2 の Web / Desktop ローカル保存・復旧・WAV 維持。
4. Phase 3 / 4 の Drive 手動 Open / Save。
5. Phase 5 の自動同期・競合保護。

**Drive OAuth から先に作り始めない。** 共通 .vos とログイン不要のローカル保存が完成してからクラウドを載せる。これにより、Google 側の審査・設定・障害が VO-SE の基本利用をブロックしない。

## 参考資料

- Google Identity Services: https://developers.google.com/identity/oauth2/web/guides/use-code-model
- Desktop OAuth: https://developers.google.com/identity/protocols/oauth2/native-app
- Drive scopes: https://developers.google.com/workspace/drive/api/guides/api-specific-auth
- Drive files resource: https://developers.google.com/workspace/drive/api/reference/rest/v3/files
- Google API Services User Data Policy: https://developers.google.com/terms/api-services-user-data-policy
