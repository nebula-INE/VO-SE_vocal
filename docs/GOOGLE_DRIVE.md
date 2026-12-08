# Google Drive ログイン（Web / Desktop 共通）

VO-SE は、利用者が Google Cloud の画面を開いたり OAuth クライアント ID を入力したりせずに、**「Googleでログイン」ボタンから Google Drive に接続できる**設計です。ログインは任意で、接続しなくてもローカル編集・自動保存・.vos の手動保存は引き続き利用できます。

## 利用者の操作

- Web：プロジェクト画面の「Googleでログイン」を押し、Google アカウントを選んで許可します。
- Desktop：ファイル → Google Drive → Googleでログイン を押し、既定ブラウザで Google アカウントを選んで許可します。
- ログイン後、Web / Desktop 共通の「VO-SE Projects」フォルダに .vos プロジェクトを保存・読み込みできます。
- Desktop は OS の資格情報ストア（Windows Credential Manager / macOS Keychain / Linux Secret Service）が利用できれば、次回起動時に自動再接続します。利用できない場合はセッション内だけ有効です。
- Web はアクセストークンをメモリ内だけに保持します。ページを再読み込みした後は「Googleでログイン」をもう一度押してください。Google のログイン状態と許可が残っていれば、再同意なしで進められます。

## 運営側の初回設定（利用者には不要）

Google Cloud プロジェクトで Google Drive API を有効化し、OAuth 同意画面を公開対象に合わせて設定します。OAuth クライアント ID は公開識別子であり、クライアントシークレットをアプリに入れてはいけません。

### Web

1. OAuth クライアントを **Web application** として作成します。
2. VO-SE の本番オリジンと開発オリジンを Authorized JavaScript origins に追加します。
3. Web サーバーの環境変数 `VOSE_GOOGLE_WEB_CLIENT_ID` に Web クライアント ID を設定して再起動します。
4. サーバーは `GET /api/public-config` で `googleDrive.webClientId` だけを返します。クライアントシークレットやユーザーのトークンは返しません。既存ホスティングがビルド時の設定のみを使う場合は `VITE_GOOGLE_CLIENT_ID` を fallback として設定できます。

### Desktop

1. OAuth クライアントを **Desktop app** として作成します。
2. GitHub リポジトリの Settings → Secrets and variables → Actions → Variables に `VOSE_GOOGLE_DESKTOP_CLIENT_ID` を登録します。
3. 公式 Desktop Release のビルド時にこの公開 ID を専用の Python モジュールとして内蔵します。利用者が ID を入力する画面はありません。
4. 開発者がローカルでビルドする場合は環境変数 `VOSE_GOOGLE_DESKTOP_CLIENT_ID` を設定できます。

この設定は配布・運営側で一度行えばよく、一般利用者ごとに Google Cloud 設定をさせる必要はありません。OAuth クライアント ID を含めてもクライアントシークレットは含まれません。

## ファイルと権限

Web / Desktop は `https://www.googleapis.com/auth/drive.file` のみを要求します。VO-SE が作成・利用する .vos プロジェクトだけを操作し、利用者の Drive 全体を読み取る権限は要求しません。最初の保存時に My Drive 内に通常の「VO-SE Projects」フォルダを作ります。

保存は毎回新しいスナップショットを作成し、既存ファイルを上書きしません。音源バンクのフォルダやサンプルデータは自動アップロードしません。.vos に含める Wave トラック素材は、ユーザーがプロジェクトに取り込んだファイルに限ります。

## セキュリティと制限

- Web のアクセストークンはメモリ内のみで、localStorage / IndexedDB / .vos / ログに保存しません。
- Desktop のリフレッシュトークンは OS 資格情報ストアにだけ保存します。利用できない場合は平文ファイルにフォールバックしません。
- OAuth 同意を拒否しても、ローカル編集・ローカル自動保存・.vos の手動保存には影響しません。
- Google Drive は手動の保存・読み込みであり、常時同期や同時編集の自動マージ機能ではありません。
- Google の OAuth 同意画面・公開設定・検証はアプリ運営者側の設定です。公開対象によっては Google 側の審査が必要になる場合があります。
