# Google Drive / Web・Desktop 共通プロジェクト基盤

## 目的

Google アカウントで VO-SE に接続すると、Web 版と Desktop 版が同じ Google Drive 上のプロジェクトを開き、編集し、保存できるようにする。

- 保存場所はユーザーが通常の Drive 画面から見られる `My Drive/VO-SE Projects/`。
- 新しい標準プロジェクト形式は `.vos`。
- 現行の `.vose` JSON プロジェクトは読み込み互換を維持する。
- Web と Desktop は同じプロジェクト・メタデータ・素材参照を扱い、最後に使用した環境を問わず同じファイルを再開できる。
- Drive のファイルIDをプロジェクト識別子として保持し、名前だけで同期対象を判定しない。



## ローカルモード（ログイン不要・標準）

Google アカウント連携を使わない状態でも Web / Desktop の両方を完全な制作環境として利用できることを、Drive 連携より優先する基本要件とする。

- 初回起動時に Google ログイン画面を必須表示しない。ログインなしで「新規作成」「開く」「保存」「自動保存」「復旧」「レンダリング」を行える。
- Google ログインをスキップしても、音源読み込み、ノート編集、調声、再生、WAV レンダリング、ローカル `.vos` 保存・読み込みに機能制限を付けない。
- Web 版は IndexedDB / Origin Private File System (OPFS) をローカル作業キャッシュ・自動復旧に利用する。対応ブラウザでは File System Access API で選択した場所へ直接保存し、非対応ブラウザでは `.vos` ダウンロードとファイル選択による読み込みへフォールバックする。
- Desktop 版は OS の通常ファイルシステムへ `.vos` を直接保存し、既存のクラッシュ復旧・自動保存と統合する。
- Drive未接続時も、ネットワーク通信やユーザーアカウント作成を要求せず基本機能が動作する。音声合成・WAV書き出しは利用可能なローカルエンジンで実行する。
- ローカルプロジェクトはユーザー自身の管理下にあり、ファイルのコピー、バックアップ、移動、削除ができる。
- ブラウザのストレージは容量・消去リスクがあるため、IndexedDB/OPFSだけを唯一の永続保存先とみなさない。定期的な `.vos` ファイル保存を促し、容量不足・保存失敗・権限失効を明示する。
- ブラウザ版とDesktop版を同じ端末で行き来する場合、Driveを使わなくても `.vos` ファイルで受け渡しできる。異なる端末間の**自動**同期のみ、Drive等のクラウド接続を必要とする。
- ローカルモードから後でGoogle Driveを接続しても、ローカルファイルを失ったり、プロジェクトを作り直したりすることなく既存 `.vos` をDriveへアップロードして同期を開始できる。

### アカウント不要の受け入れテスト

1. Web版をログアウト状態・ネットワーク切断状態で起動し、新規プロジェクトを編集できる。
2. Web版で `.vos` を保存し、ブラウザを再起動して読み込み直せる（ブラウザが対応する保存経路を使う）。
3. Desktop版をGoogle認証なしで起動し、ローカル `.vos` を新規作成・保存・再読込・WAVレンダリングできる。
4. Web版で作成した `.vos` をDesktop版で開き、再保存したものをWeb版へ戻して内容が保持される。
5. Google認証をキャンセル・拒否・期限切れにしても、ローカル編集や保存は継続できる。
6. Google Driveを接続していない状態で、OAuth通信、ログイン必須画面、Drive関連エラーが基本制作フローを妨げない。

## プロジェクト形式

### `.vos` パッケージ

`.vos` は ZIP コンテナとし、少なくとも次の構成を持つ。

```text
Project.vos
├── manifest.json
├── project.json
└── assets/
    └── audio/
        └── <sha256>.<ext>
```

`manifest.json` には format/version、project UUID、asset ID、相対パス、サイズ、SHA-256 を格納する。`project.json` には現在の共通プロジェクト状態（テンポ、全トラック、ノート、調声カーブ、エフェクト、音源参照）を格納する。

- Web/desktop で共通のスキーマ・バージョンを使用する。
- ファイルパスには絶対パスを保存せず、プロジェクト内の asset ID または相対参照を保存する。
- ユーザーが取り込んだ WAV/録音などの素材は、保存時に選択してパッケージへ含められるようにする。
- UTAU ボイスバンクはライセンスと容量の問題があるため、既定ではパッケージや Drive に複製しない。voicebank ID・音源名・必要な alias 情報を保持し、別端末に音源がなければ不足を明示して再リンクできるようにする。
- ZIP 展開時はパストラバーサル、重複エントリ、展開後サイズ、エントリ数、チェックサムを検証する。
- 既存 `.vose` は読み込み時に新しい内部モデルへ変換し、最初の保存で `.vos` に移行できるようにする。旧ファイルを破壊的に上書きしない。

### 形式の相互運用

Web 版の編集可能プロジェクト・ファイル書き出しは `.vos` を標準にする。Web 版からは UST/VSQX/SVP/MIDI へのプロジェクト変換書き出しを行わず、Desktop 版の形式変換機能は維持する。

ただし、Web 版でもユーザーが作った音声そのもの（WAV等）のレンダリング・ダウンロードは妨げない。`.vos` はユーザーが所有・保管・移動できる通常ファイルとし、構造を文書化して別の保管先へバックアップできるようにする。囲い込みのために素材の取り出しやプロジェクトのバックアップを妨げない。

## Google アカウント / Drive 認証

### 最小権限

Drive API の OAuth scope は原則として次のみに絞る。

- `https://www.googleapis.com/auth/drive.file`
- `openid` と `email`（接続中アカウントの表示が必要な場合）

`drive` や `drive.readonly` のような、ユーザーの Drive 全体を読める scope は要求しない。`drive.file` はアプリが作成したファイル、または Picker/アプリ内ファイル選択でユーザーがアプリに渡したファイルだけにアクセスする。

### Web 版

- Google Identity Services の Authorization Code モデルを使い、古い implicit/token flow を新規実装しない。
- OAuth code はサーバー側の交換エンドポイントで検証して access token に交換する。
- Web OAuth client secret はサーバーの環境変数でのみ保持し、ブラウザ bundle、Git、ログへ出さない。
- state/CSRF と GIS の Popup リクエスト検証を実装する。
- MVP では refresh token を VO-SE サーバーに永続保存しない。access token はブラウザのメモリ上に限定し、期限切れ時はユーザー操作で再認証する。
- ブラウザの localStorage、IndexedDB、プロジェクトファイルへ OAuth token を保存しない。

### Desktop 版

- Google の Desktop OAuth client と loopback callback（127.0.0.1 の一時ポート）を使い、PKCE を適用する。
- トークンを永続化する必要がある場合は OS の credential store を使い、平文ファイルやプロジェクトファイルへ保存しない。
- Desktop と Web は同じ Drive ファイルを使う。ログイン状態そのものをコピーするのではなく、それぞれの環境で Google アカウントを認証して同じクラウドファイルへ接続する。

### Google Drive の配置

- 初回保存時に通常の `My Drive/VO-SE Projects` フォルダを作る。
- プロジェクトは `.vos` ファイルとして作成/更新し、Drive file ID をローカルの接続メタデータへ記録する。
- 既存ファイルを選ぶ場合は Google Picker から対象ファイルを明示的に共有してもらう。
- `appDataFolder` は隠しアプリデータ用であり、ユーザーが直接プロジェクトを確認・バックアップする用途には使わない。

## Web / Desktop の同期

1. 変更直後にローカルの安全な一時保存を行う。
2. 編集停止後の短い debounce を挟み、`.vos` を生成して Drive へ同期する。
3. Drive の file ID、`version`、`headRevisionId`、`modifiedTime`、チェックサムを同期ベースラインとして保持する。
4. アップロード直前にリモートの version を確認する。
5. ベースラインから変わっていた場合は黙って上書きしない。両方の編集状態を残し、競合コピーを作るかユーザーに選択させる。
6. Drive が利用できない場合はローカル保存を続け、接続復旧後に同期する。UI に「ローカル保存済み / Drive 同期済み / 同期競合」を表示する。
7. 同じアカウントで Web または Desktop を開けば、同じ Drive プロジェクト一覧から開ける。

### 素材の扱い

- プロジェクト内に含めるべきユーザー所有の音声素材は `.vos` に同梱し、別端末でも再生できるようにする。
- UTAU 音源は既定でアップロードしない。存在しない端末では音源の不足を表示し、同じ音源のローカルフォルダを再指定できるようにする。
- 絶対パスに依存している既存 `.vose` は移行時にローカル素材の再リンク/パッケージ化を促す。

## 利用モードとアクセス要件

### ローカルモード（標準・ログイン不要）

Google アカウント接続より先に使える、完全な基本制作モードを提供する。

- Web / Desktop の初回起動は常にローカルモードから開始できる。認証画面を強制せず、「後で接続」「今は使わない」を明確に表示する。
- アカウント登録なしで、プロジェクト作成、音源利用、編集、再生、ローカル保存、読み込み、クラッシュ復旧、WAVレンダリングを利用できる。
- Web は IndexedDB / OPFS をローカルキャッシュ・復旧に使い、File System Access API が使える場合は選択した場所へ `.vos` を直接保存する。未対応環境ではファイルダウンロード／アップロードへフォールバックする。
- Desktop は OS ファイルシステムに直接保存し、既存の自動保存・復旧機構を利用する。
- ブラウザローカルストレージは消去・容量制限があるため唯一の保存先にしない。保存状態を表示し、定期的な `.vos` ファイル保存を提供する。
- オフラインでもローカルエンジンで制作できること。Drive接続がないことを理由にレンダリング品質・出力時間・編集機能に制限を設けない。
- Web/Desktop間はローカル `.vos` ファイルで受け渡し可能。異なる端末間の自動同期を希望する場合だけクラウド接続を使う。
- 既存のローカルプロジェクトは、後からGoogleアカウントを接続してDriveへアップロードできる。認証をキャンセルしても編集中のプロジェクト状態を維持する。

### Drive同期モード（任意）

- Googleログイン後だけDrive同期機能を有効にする。
- Drive同期解除後も、すでにダウンロード済みのローカル `.vos` と Desktop上のファイルは引き続き開ける。
- OAuth tokenの失効、Drive停止、ネットワーク障害がローカル編集・保存・レンダリングを止めない。
- ローカル状態とクラウド状態を明示し、同期失敗を「保存済み」と誤表示しない。

## 実装フェーズと完了条件

### Phase 1: 共通 `.vos` 形式
- Web/desktop の共通モデル、manifest、ZIP パッケージャー、検証付き reader。
- `.vose` の後方互換読み込み。
- 小さなテストプロジェクトと音声素材を用いた Desktop → Web → Desktop の往復試験。

### Phase 2: Google Drive Web 連携
- Google アカウント接続/解除、アカウント表示。
- VO-SE Projects フォルダの作成、プロジェクト一覧、作成、読込、更新。
- access token は memory only。API scope は `drive.file` に限定。

### Phase 3: Desktop OAuth / Drive 連携
- Windows/macOS/Linux の PKCE loopback 認証。
- OS credential store と同じ Drive file ID に対する open/save。
- Web と同じアカウント・同じ Drive プロジェクトを選んで再開。

### Phase 4: 自動同期と競合保護
- debounce autosave、オフラインキュー、Drive version 比較。
- 複数端末同時編集の競合コピー・復元。
- 大容量ファイル、中断、トークン期限切れ、権限取り消しのテスト。

## 公開・運用上の前提

- Google Cloud Project で Drive API を有効にする。
- Web OAuth client（承認済み origin/redirect URI）と Desktop OAuth client を発行する。
- Client ID/Secret は環境変数または OS の安全な設定経路から渡し、リポジトリへ秘密値をコミットしない。
- OAuth consent screen、プライバシーポリシー、利用規約、Google API Services User Data Policy の Limited Use 要件を整える。
- Google Drive の内容を広告、学習、無関係な分析へ流用しない。サポートで人がファイルを閲覧する場合は対象ファイルごとに利用者の明示同意を必要とする。
- Google OAuth verification の要求を確認し、一般公開前に必要な検証を済ませる。

## 参考資料

- Google Identity Services: https://developers.google.com/identity/oauth2/web/guides/use-code-model
- Desktop OAuth: https://developers.google.com/identity/protocols/oauth2/native-app
- Drive scopes: https://developers.google.com/workspace/drive/api/guides/api-specific-auth
- Drive files resource: https://developers.google.com/workspace/drive/api/reference/rest/v3/files
- Google API Services User Data Policy: https://developers.google.com/terms/api-services-user-data-policy
