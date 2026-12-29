# VO-SE_vocal project structure

This document describes the current repository layout and the intended ownership
of code. It is a navigation guide, not a mandate to split large implementation
files or rewrite working subsystems.

## Main areas

| Path | Responsibility |
| --- | --- |
| `main.py` | Official desktop startup entry point and application bootstrap |
| `modules/gui/` | Desktop UI, window orchestration, and UI-specific behavior |
| `modules/gui/mixins/` | Existing cohesive MainWindow capabilities, including project I/O |
| `modules/audio/vo_se_engine.py` | Canonical Python audio engine and desktop render implementation |
| `modules/audio/vo_se_engine_patch.py` | Compatibility exports for older imports; no runtime method injection |
| `modules/audio/` | Voicebank resolution, audio coordination, and render helpers |
| `modules/data/` | UST/OTO parsing, project data, and MIDI input |
| `modules/ffi/` and `modules/bridge/` | Python/native boundary and pipeline bridge |
| `assets/src/` | Native C++ synthesis/rendering implementation |
| `assets/` | Web application source and packaged frontend resources |
| `tests/` | Automated regression tests for desktop, audio, import, and serialization behavior |
| `tests/manual/` | Optional local diagnostics that are not part of normal CI |
| `tests/fixtures/legacy/` | Preserved generated artifacts not used by the current runtime |
| `scripts/` | Maintainer, build, setup, and validation scripts |
| `.github/workflows/` | CI and release automation |
| `docs/archive/` | Historical guides and UI snippets retained for reference |
| `docs/` and `plans/` | Maintainer documentation and implementation plans |

## Integration rules

1. Keep the existing main implementation files; do not split them solely to
   reduce line count.
2. Integrate runtime patch behavior into the owning class or an existing mixin
   when its behavior is stable and its dependencies are clear.
3. Do not use per-instance method injection for behavior already supplied by an
   inherited class. `MainWindow` already inherits `ProjectIOMixin`, so project
   I/O methods belong to that normal inheritance path.
4. Keep compatibility adapters only where older callers or launch paths still
   require them. Document the caller and removal condition.
5. Preserve the public renderer API and test desktop startup, UTAU/UST import,
   voicebank resolution, playback, pitch automation, and rendering after changes.
6. Keep generated artifacts and local state out of source directories.

## Root-level file policy

Keep application entry points and tool-discovered configuration at the
repository root. In particular, `main.py`, `server.js`, `package.json`,
`CMakeLists.txt`, `vite.config.ts`, and dependency/configuration files remain
in place.

Some root files have external path assumptions and are intentionally not moved:
`render_cli.py` is explicitly listed by `.vercelignore` and
`tests/test_vercel_deployment_config.mjs`; `render_driver.cpp` remains at the
root until its native build integration is verified.

One-off diagnostics belong in `tests/manual/`, generated legacy artifacts in
`tests/fixtures/legacy/`, setup scripts in `scripts/setup/`, and obsolete
server-mutation helpers in `scripts/legacy/`. Historical implementation notes
belong in `docs/archive/`. These moves preserve the files; they do not change
the active desktop or Web runtime.

## Remaining integration targets

- `modules/gui/main_window_patch.py`: gradually move the remaining active
  compatibility behavior into the existing `MainWindow` implementation or
  existing mixins. Do not delete behavior based on the filename.
- `modules/gui/update_notification_patch.py`: integrate update methods into
  the existing window/update ownership path without changing startup timing.
- `modules/gui/app_main.py`: confirm whether this secondary launcher is still
  required before changing or removing it; keep startup behavior consistent
  until that is proven.

## Completed work in PR #241

- Removed redundant project-I/O method injection because `MainWindow` already
  inherits `ProjectIOMixin`.
- Moved the active desktop render path into `VO_SE_Engine`: voice-library
  refresh, UST loading, VCV/CVVC resolution, UST Flags/VBR/portamento handling,
  atomic WAV export, native render callbacks, and WAV validation.
- Kept `vo_se_engine_patch.py` as a small compatibility facade for existing
  imports. It no longer changes classes at runtime.
- No source files were split, and the native C++ synthesis implementation was
  not changed in this integration.
