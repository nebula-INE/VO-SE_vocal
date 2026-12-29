"""Compatibility exports for callers migrating from the old runtime patch module.

The renderer now lives in modules.audio.vo_se_engine and is implemented directly
by VO_SE_Engine. This module deliberately performs no monkey-patching or runtime
method injection.
"""
from __future__ import annotations

import logging
from typing import Any

from modules.audio.vo_se_engine import (
    VO_SE_Engine,
    _NATIVE_ENGINE_LOCK,
    _build_native_render_callbacks,
    _refresh_voice_library_v2_unlocked,
    _note_duration_frames,
    _phoneme_sequence_aliases,
    _lookup_oto_map_fallback,
    _expected_render_duration_sec,
    _validate_rendered_wav,
    _read_native_render_error,
    _log_native_render_worker_count,
    voice_library_transaction,
    build_vibrato_curves,
    parse_ust_flag_overrides,
    build_portamento_curve,
    ensure_desktop_export_ready,
    UstParser,
    UstConverter,
    UstVibratoParams,
)

__all__ = (
    "VO_SE_Engine",
    "_NATIVE_ENGINE_LOCK",
    "_build_native_render_callbacks",
    "_refresh_voice_library_v2_unlocked",
    "_note_duration_frames",
    "_phoneme_sequence_aliases",
    "_lookup_oto_map_fallback",
    "_expected_render_duration_sec",
    "_validate_rendered_wav",
    "_read_native_render_error",
    "_log_native_render_worker_count",
    "voice_library_transaction",
    "build_vibrato_curves",
    "parse_ust_flag_overrides",
    "build_portamento_curve",
    "ensure_desktop_export_ready",
    "UstParser",
    "UstConverter",
    "UstVibratoParams",
    "_refresh_voice_library_v2",
    "_render_to_wav_v2",
    "_export_to_wav_v2",
    "_load_ust_project",
    "apply_patch",
)

logger = logging.getLogger(__name__)


def _refresh_voice_library_v2(engine: Any) -> None:
    return engine.refresh_voice_library_v2()


def _render_to_wav_v2(engine: VO_SE_Engine, *args: Any, **kwargs: Any) -> str:
    return VO_SE_Engine._render_to_wav_v2(engine, *args, **kwargs)


def _export_to_wav_v2(engine: VO_SE_Engine, *args: Any, **kwargs: Any) -> str:
    return VO_SE_Engine.export_to_wav_v2(engine, *args, **kwargs)


def _load_ust_project(engine: Any, ust_path: str):
    """Compatibility wrapper; the actual implementation is VO_SE_Engine method."""
    return VO_SE_Engine.load_ust_project(engine, ust_path)


def apply_patch(engine_class) -> None:
    """Deprecated compatibility no-op; methods are built into VO_SE_Engine."""
    required = ("refresh_voice_library_v2", "export_to_wav_v2", "load_ust_project")
    missing = [name for name in required if not callable(getattr(engine_class, name, None))]
    if missing:
        raise TypeError(
            "Runtime patching was removed; the supplied class does not expose the "
            "built-in VO-SE renderer methods: " + ", ".join(missing)
        )
    logger.debug("apply_patch() is deprecated; VO_SE_Engine methods are already integrated.")
