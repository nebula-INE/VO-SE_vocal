# Web local project persistence

VO-SE Web starts in local mode and does not require a Google account. The active editable project is auto-saved to IndexedDB in the current browser origin after changes settle.

- A versioned snapshot stores project JSON and user-owned Wave track Blobs.
- A visible recovery prompt is shown on the next launch when a previous snapshot exists.
- Restoring re-creates browser object URLs from the saved Blobs and preserves voicebank IDs/names; voicebank folders and sample data are not copied.
- Dismissing recovery removes the snapshot. Importing a project later creates a new local snapshot after the next edit.
- If IndexedDB is unavailable or its quota is exceeded, editing remains available and the UI recommends manual \`.vos\` backups.
- This is per-browser/per-device storage. It is not cross-device synchronization and does not replace downloading \`.vos\` backups.
- Browser storage can be cleared by the user or evicted by the browser. Important projects should still be saved as \`.vos\`.

