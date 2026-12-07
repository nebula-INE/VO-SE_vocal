# Optional Google Drive project storage

VO-SE keeps local editing available without a Google account. Google Drive is an optional cloud destination for portable `.vos` projects; it is not required for launch, editing, rendering, local autosave, or manual file export.

## Web configuration

1. Create a Google Cloud project and enable the Google Drive API.
2. Configure the OAuth consent screen for the intended testing/production audience.
3. Create an OAuth Client ID of type **Web application**.
4. Add the deployed VO-SE origin (and the exact local development origin) to **Authorized JavaScript origins**.
5. Set `VITE_GOOGLE_CLIENT_ID=<Web OAuth client ID>` in the Web build environment and rebuild/redeploy.

Do not create or ship a client secret for the browser. The Web app uses Google Identity Services' token client and requests only the `drive.file` scope. The access token remains in memory and is never written to localStorage, IndexedDB, the project archive, or application logs.

## Files and permissions

The first Drive operation creates a normal, user-visible `VO-SE Projects` folder in My Drive. VO-SE lists and opens only `.vos` project files in that folder. Saving a project creates a normal Drive file; opening downloads its bytes and passes them through the same .vos validation path used by local imports.

Voicebank folders, sample data, and other files are never uploaded. Wave audio included in the .vos archive is user-owned material already selected into the project; the archive export rules and size limits still apply.

## Version-safe saving

Every Drive save creates a new `.vos` snapshot in the VO-SE Projects folder. Existing Drive files are never overwritten by this first implementation. This is intentionally non-destructive: the current Drive API references do not establish a documented atomic compare-and-swap contract for the conditional content update flow used here, so client-side revision checks alone would not be sufficient to guarantee that simultaneous saves cannot overwrite one another.

The project list is sorted by Drive's modification time. Users can reopen an earlier snapshot or save a new snapshot from any device. Duplicate base names are disambiguated by adding a timestamp to later saves. This is manual Save/Open, not continuous sync or automatic merging of concurrent edits.

A Google account is never mandatory. Disconnecting or denying Google access does not disable local editing, IndexedDB autosave, or manual .vos export.

## Desktop configuration

Desktop uses a separate Google Cloud OAuth client of type **Desktop app**. In the VO-SE Desktop app, open **File → Google Drive (optional) → Google Drive connection setup** and paste the Desktop OAuth client ID. The app stores this public client ID in QSettings; it is not a secret. Do not paste or embed a client secret.

The native flow opens the system browser and receives the authorization response on a random localhost loopback port. It uses PKCE S256 and the same narrow `drive.file` scope. The OAuth client secret is not used. The refresh token is stored through the operating system credential manager using Python `keyring` (Windows Credential Manager, macOS Keychain, or a supported Linux Secret Service backend). If no secure backend is available, VO-SE does not write the token to a file: the connection remains in memory for the current session and the user may need to reconnect after restarting the app.

The Desktop File menu provides Connect, Save new snapshot, Open from Drive, and Disconnect. Drive operations run in a background Qt thread. Each save creates a new `.vos` history file; existing snapshots are never overwritten. Opening a Drive project validates the archive with the same Desktop .vos reader before applying it. A cloud-opened project has no local writable path, so the normal Save shortcut offers a local Save As while Drive snapshots remain a separate action.

## Shared limitations

Google Drive is still manual Save/Open, not continuous synchronization. There is no cross-device background sync or automatic merge. The shared .vos format remains the transfer path between Web and Desktop.
