# Manual diagnostics

These scripts are kept outside the automated test list because they depend on
local fixtures or are exploratory checks.

Run commands from the repository root so the scripts' existing relative paths
continue to resolve:

- `node tests/manual/test_match.js`
- `node tests/manual/test_song_render.cjs`

The song-render diagnostic requires the historical voicebank fixture under
`temp/voicebanks/` and the checked-in files under `public/wasm/`. It writes
`temp_out_song.wav` in the repository root. It is not a CI test and must not
be treated as a substitute for the maintained render regression tests.
