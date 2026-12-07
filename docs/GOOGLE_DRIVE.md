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

## Revision safety and limitations

When a cloud project is opened, VO-SE retains its Drive file ID, version, and ETag in memory. A later save checks the current remote revision and uses an HTTP conditional update. If the remote revision changed, VO-SE refuses the overwrite so the newer cloud copy is not silently replaced. The user can reopen the latest copy or save a separate copy.

This first Web integration is manual Save/Open, not continuous cloud sync. There is no cross-device background sync or automatic merge of simultaneous edits. A Google account is never mandatory, and disconnecting/denying Google access does not disable local editing.

## Desktop status

The browser token flow is Web-specific. Desktop requires its own native OAuth authorization-code flow with PKCE and OS credential storage; it must use a separate native OAuth client and must not embed a client secret. The desktop Drive adapter is a follow-up implementation. The shared .vos format remains the transfer path between Web and Desktop.
