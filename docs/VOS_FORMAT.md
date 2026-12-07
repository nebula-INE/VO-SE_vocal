# .vos project archive format (v1)

VO-SE's portable project file is a standard ZIP container using ZIP method STORE (no compression). STORE keeps browser and desktop readers dependency-free and avoids ambiguous compression behavior. Audio files remain byte-for-byte intact. ZIP64 is not supported in v1.

## Entries

- `manifest.json`: `format: "vo-se-project"`, `format_version: 1`, `project_uuid`, optional `created_at`, and `assets[]`.
- `project.json`: UTF-8 JSON payload compatible with VO-SE's project model.
- `assets/audio/<asset-id>.<ext>`: optional user-owned audio assets.

Each asset record contains `id`, `path`, `media_type`, `size` (uncompressed bytes), `sha256` (lowercase SHA-256), and `file_name` (display metadata only). Tracks refer to audio through `asset_id`. Absolute filesystem paths and browser Blob URLs are not portable references; readers/writers must strip machine-local audio paths from project JSON. Voicebank identity metadata remains, but voicebank folders are never bundled implicitly.

UTAU voicebanks are not copied into the archive by default. User-owned wave-track material can be packaged. Web and Desktop use the same manifest and project JSON layout.

## Safety and compatibility

Readers must reject duplicate entries, path traversal, absolute paths, symlinks, encrypted or compressed entries, undeclared assets, checksum/size mismatches, unsupported major format versions, and archives exceeding 2,048 entries, 256 MiB per entry, or 512 MiB total uncompressed data. V1 requires ZIP STORE, UTF-8 filenames, no data descriptors, no ZIP64, and exactly one central directory record for each entry.

Legacy `.vose` JSON remains importable. Opening and saving a legacy project creates a new `.vos` archive; it never destructively overwrites the source.
