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
| `modules/audio/` | Python audio engine, voicebank resolution, and render coordination |
| `modules/data/` | UST/OTO parsing, project data, and MIDI input |
| `modules/ffi/` and `modules/bridge/` | Python/native boundary and pipeline bridge |
| `assets/src/` | Native C++ synthesis/rendering implementation |
| `assets/` | Web application source and packaged frontend resources |
| `tests/` | Regression tests for desktop, audio, import, and serialization behavior |
| `.github/workflows/` | CI and release automation |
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

## Follow-up integration targets

- `modules/gui/main_window_patch.py`: gradually move the remaining active
  compatibility behavior into the existing `MainWindow` implementation or
  existing mixins. Do not delete behavior based on the filename.
- `modules/gui/update_notification_patch.py`: integrate update methods into
  the existing window/update ownership path without changing startup timing.
- `modules/audio/vo_se_engine_patch.py (互換窓口。実装は vo_se_engine.py に統合)`: move the renderer methods into
  `VO_SE_Engine` in a behavior-preserving change. Keep shared helper functions
  and native-render locking semantics intact.
- `modules/gui/app_main.py`: confirm whether this secondary launcher is still
  required before changing or removing it; keep startup behavior consistent
  until that is proven.

## Scope of this first step

The project I/O patch was redundant: `MainWindow` already inherits
`ProjectIOMixin`. The patch module previously attempted to attach those same
methods to each instance only when they were not already present. That no-op
injection has been removed; the existing mixin remains the source of truth.
No synthesis, UTAU resolution, playback, pitch, or rendering implementation was
changed in this step.
