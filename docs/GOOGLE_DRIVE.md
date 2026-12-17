# Google Drive ログイン（Web / Desktop 共通）

VO-SE は、利用者が Google Cloud の画面を開いたり OAuth クライアント ID を入力したりせずに、**「Googleでログイン」ボタンから Google Drive に接続できる**設計です。ログインは任意で、接続しなくてもローカル編集・自動保存・.vos の手動保存は引き続き利用できます。

## 利用者の操作

- Web：プロジェクト画面の「Googleでログイン」を押します。初回はGoogleアカウントを選んで許可し、次回以降は既存のGoogleログイン状態と許可を優先してアカウント選択を省略します。接続後に別アカウントへ変える場合は「アカウント変更」を押します。
- Desktop：ファイル → Google Drive → Googleでログイン を押します。初回は既定ブラウザでGoogleアカウントを選んで許可します。接続後に別アカウントへ変える場合は、同じメニューの「Googleアカウントを切り替える...」を押します。
- ログイン後、Web / Desktop 共通の「VO-SE Projects」フォルダに .vos プロジェクトを保存・読み込みできます。
- Desktop は OS の資格情報ストア（Windows Credential Manager / macOS Keychain / Linux Secret Service）が利用できれば、次回起動時に自動再接続します。利用できない場合はセッション内だけ有効です。
- Web はアクセストークンをメモリ内だけに保持します。ページを再読み込みした後は「Googleでログイン」をもう一度押してください。Googleのログイン状態と許可が残っていれば、アカウント選択・再同意を繰り返さずに再接続できます。アクセストークン自体はブラウザストレージへ保存しません。

## 運営側の初回設定（利用者には不要）

Google Cloud プロジェクトで Google Drive API を有効化し、OAuth 同意画面を公開対象に合わせて設定します。Web と Desktop は別々の OAuth クライアントを使用します。Web クライアントのシークレットはサーバー外へ出してはいけません。Desktop は公開クライアントとして PKCE を使います。Google公式のDesktop OAuth仕様では、トークン交換の `client_secret` は省略可能です。VO-SE DesktopはClient Secretを同梱・送信せず、Client IDとPKCEを使用します。

### Web

1. OAuth クライアントを **Web application** として作成します。
2. VO-SE の本番オリジンと開発オリジンを Authorized JavaScript origins に追加します。
3. 今回のWeb公開Client IDはVO-SEに既定値として組み込み済みです。通常は追加の環境変数設定なしで利用できます。
4. 別のOAuthクライアントへ切り替える場合だけ、Webサーバーの環境変数 `VOSE_GOOGLE_WEB_CLIENT_ID` を設定して再起動します。静的ホスティングでは `VITE_GOOGLE_CLIENT_ID` をビルド時の上書き値として利用できます。
5. サーバーは `GET /api/public-config` で `googleDrive.webClientId` だけを返します。クライアントシークレットやユーザーのトークンは返しません。

### Desktop

1. Google Cloud Console の「API とサービス」→「認証情報」→「認証情報を作成」→「OAuth クライアント ID」を開き、アプリケーションの種類を **Desktop app** にして作成します。**Web application** のクライアントIDは使用できません。
2. 作成したクライアントIDを GitHub リポジトリの Settings → Secrets and variables → Actions → **Variables** に、名前 `VOSE_GOOGLE_DESKTOP_CLIENT_ID` で登録します。
3. Desktop OAuthでは Client Secret を使用しないため、GitHub Actions の Secret 登録は不要です。既存の `VOSE_GOOGLE_DESKTOP_CLIENT_SECRET` はビルド・実行時に参照されません。
4. 公式リリースビルドはGoogleのトークンエンドポイントへダミーの認可コードを送る事前検査を行います。Desktop公開クライアントなら想定どおり `invalid_grant` になり、Webクライアント等で `client_secret is missing` が返る場合はパッケージ作成を停止します。実ユーザーの認可コード・アクセストークン・リフレッシュトークンは要求・保存しません。検査に通過したClient IDだけを `modules/utils/_google_oauth_client_config.py` に生成します。
5. Desktop は PKCE（S256）と loopback state 検証を使用します。認可コード交換・リフレッシュの両方で `client_secret` を送信しません。Google公式仕様でもDesktopアプリのトークン交換における `client_secret` は省略可能です。
6. 開発者がローカルでビルドする場合も、環境変数 `VOSE_GOOGLE_DESKTOP_CLIENT_ID` だけを設定してください。利用者が ID や Secret を入力する画面はありません。
7. 認証時に `invalid_client` が返る場合は、Actions Variablesの `VOSE_GOOGLE_DESKTOP_CLIENT_ID` が有効な **Desktop app** クライアントIDと完全一致しているか確認します。Web application用ID、削除済みクライアント、入力ミスのあるIDでは認証できません。修正後はVariablesを更新し、公式Desktopビルドを作り直してください。

この設定は配布・運営側で一度行えばよく、一般利用者ごとに Google Cloud 設定をさせる必要はありません。Desktop OAuthでClient Secret不足のエラーが返る場合は、GitHub Actions Variablesの `VOSE_GOOGLE_DESKTOP_CLIENT_ID` をWeb application用ではなく有効なDesktop app型Client IDへ置き換えてください。認証コード交換でClient Secretを追加する修正は行わないでください。

## ファイルと権限

Web / Desktop は `https://www.googleapis.com/auth/drive.file` のみを要求します。VO-SE が作成・利用する .vos プロジェクトだけを操作し、利用者の Drive 全体を読み取る権限は要求しません。最初の保存時に My Drive 内に通常の「VO-SE Projects」フォルダを作ります。

保存は毎回新しいスナップショットを作成し、既存ファイルを上書きしません。.vos のマニフェストにある安定したプロジェクトIDと、Drive の非公開アプリメタデータ（世代番号）で同じプロジェクトの履歴を関連付けます。

直前に読み込んだスナップショットより新しい版が別の端末から保存されていた場合、VO-SE は古い編集状態からの保存を競合として拒否します。その場合はDrive一覧を更新し、最新の版を開いてから編集を続けてください。既存の履歴や手元の編集内容は自動で上書き・破棄しません。従来のメタデータがない古いDriveファイルは、初回の新形式保存後から世代管理の対象になります。

これは明示的な保存直前にDrive上の最新版を確認する競合検知です。確認とアップロードは別リクエストのため、完全に同時に行われる複数端末の保存を排他する分散ロックではありません。バックグラウンドの常時同期や同時編集の自動マージでもありません。音源バンクのフォルダやサンプルデータは自動アップロードしません。.vos に含める Wave トラック素材は、ユーザーがプロジェクトに取り込んだファイルに限ります。

## セキュリティと制限

- Web のアクセストークンはメモリ内のみで、localStorage / IndexedDB / .vos / ログに保存しません。
- Desktop は公開クライアントとして PKCE と loopback state 検証を使用し、Client Secretを配布物に含めず、トークン要求にも送信しません。
- Desktop のリフレッシュトークンは OS 資格情報ストアにだけ保存します。利用できない場合は平文ファイルにフォールバックせず、その起動中だけ接続します。通常の再接続では同意画面を強制せず、アカウント変更操作のときだけアカウント選択を表示します。
- OAuth 同意を拒否しても、ローカル編集・ローカル自動保存・.vos の手動保存には影響しません。
- Google Drive は手動の保存・読み込みであり、常時同期や同時編集の自動マージ機能ではありません。
- Google の OAuth 同意画面・公開設定・検証はアプリ運営者側の設定です。公開対象によっては Google 側の審査が必要になる場合があります。
