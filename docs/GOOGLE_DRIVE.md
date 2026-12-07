# Google Drive sign-in for VO-SE

Google Drive login is optional. Local editing, local autosave, rendering, and .vos import/export work without a Google account.

## What the user does

Once the app publisher has configured the VO-SE OAuth clients, users do not need to create a Google Cloud project, find a client ID, or enter any settings.

- **Web:** open Project / Files, choose **Googleでログイン**, select a Google account, and approve VO-SE's Drive file access.
- **Desktop:** choose **File → Google Drive → Googleでログイン**, then select the account in the system browser and approve access.
- After login, save and open .vos projects from the VO-SE Projects folder. The first Drive save creates this folder automatically.

The requested scope is only https://www.googleapis.com/auth/drive.file. VO-SE does not request full Drive access. Existing files are not overwritten: each save creates a new snapshot. Voicebank directories and voicebank samples are never uploaded implicitly.

## One-time setup by the app publisher

Google requires an OAuth client belonging to the application publisher. Web and native Desktop apps use separate Google OAuth client IDs because they have different client types and redirect flows. These are public client identifiers, not secrets; never ship a client secret.

1. Create or select the VO-SE Google Cloud project and enable the Google Drive API.
2. Configure the Google Auth Platform consent screen with VO-SE's app name, support email, privacy/contact information, and the production audience. Set the external app to **In production** before opening sign-in to everyone. While it is in Testing, only listed test users can sign in; refresh tokens for an external Testing app expire after 7 days unless the requested scopes are limited to basic profile information. VO-SE requests Drive access, so Testing is suitable only for short-lived development checks.
3. Create a **Web application** OAuth client. Add the actual production VO-SE origin under Authorized JavaScript origins.
4. Create a **Desktop app** OAuth client for the native app.
5. Set VITE_GOOGLE_CLIENT_ID in the Web hosting provider's **build environment**, then rebuild and redeploy the Web app.
6. In GitHub repository **Settings → Secrets and variables → Actions → Variables**, add VOSE_GOOGLE_DESKTOP_CLIENT_ID with the Desktop app client ID. The desktop release workflow embeds this public ID into Windows, macOS, and Linux builds automatically.

The Desktop build script deliberately leaves the packaged client ID empty if the repository variable is absent. The app then shows a friendly app-not-configured message instead of asking each user to paste an OAuth ID. Setting the GitHub variable does not retroactively change already-published installers; publish a new release after it is configured.

For local development, developers may set VITE_GOOGLE_CLIENT_ID and VOSE_GOOGLE_DESKTOP_CLIENT_ID in their local environment. End users do not need either variable.

## Security and storage

- Web uses Google Identity Services and keeps the short-lived access token in memory only. The authentication library is preloaded before enabling the sign-in button so popup blockers are less likely to interfere.
- Desktop uses the installed-app OAuth flow with a localhost loopback callback and PKCE S256. Refresh tokens are stored through the operating system credential manager (Windows Credential Manager, macOS Keychain, or a supported Linux Secret Service backend). No client secret is used.
- If the OS credential manager is unavailable, Desktop keeps credentials in memory for the current session only and does not write tokens to plaintext files.
- Disconnecting or denying Google access never disables local editing, local autosave, or manual .vos backups.

## Drive storage behavior

VO-SE creates a normal, user-visible VO-SE Projects folder in My Drive. It lists and opens only .vos project files in that folder. A Drive-opened project is validated using the normal .vos reader before it replaces the current project.

Every save creates a new .vos snapshot. This is manual Save/Open, not continuous synchronization; there is no automatic cross-device merge or background sync.
