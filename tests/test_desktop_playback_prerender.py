from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import wave

from modules.audio.vo_se_engine import VO_SE_Engine
from modules.gui.main_window import (
    _VocalPlaybackPreparationThread,
    _build_playback_render_signature,
    _is_valid_playback_cache,
    _playback_cache_path,
    _prune_playback_cache,
    _voicebank_cache_fingerprint,
)


ROOT = Path(__file__).resolve().parents[1]


def _write_test_wav(path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(44100)
        handle.writeframes(b"\x00\x00" * 256)


def _worker_job(track, notes, *, previous_signature="", previous_path=""):
    return {
        "index": 3,
        "track": track,
        "notes": notes,
        "parameters": {"Pitch": [440.0], "Gender": [], "Tension": [], "Breath": []},
        "voice_id": "voice-A",
        "voice_path": "/voicebanks/voice-A",
        "tempo": 120.0,
        "previous_signature": previous_signature,
        "previous_path": previous_path,
    }


def _stub_renderer(monkeypatch, engine, calls):
    import modules.audio.vo_se_engine_patch as engine_patch

    monkeypatch.setattr(
        engine_patch, "ensure_desktop_export_ready", lambda _engine: None
    )
    monkeypatch.setattr(
        engine_patch,
        "voice_library_transaction",
        lambda *_args, **_kwargs: nullcontext(),
    )

    def render(notes, parameters, path, **kwargs):
        calls.append((notes, parameters, path, kwargs))
        _write_test_wav(path)
        return path

    monkeypatch.setattr(engine, "export_to_wav_v2", render, raising=False)


def test_playback_cache_is_content_addressed_not_track_position(monkeypatch, tmp_path):
    import modules.gui.main_window as main_window_module

    monkeypatch.setattr(
        main_window_module.tempfile, "gettempdir", lambda: str(tmp_path)
    )
    notes = [SimpleNamespace(to_dict=lambda: {"lyric": "あ", "note_number": 60})]
    parameters = {"Pitch": [440.0], "Gender": [], "Tension": [], "Breath": []}
    signature = _build_playback_render_signature(
        notes, parameters, "voice-A", "/voicebanks/voice-A", 120.0
    )

    first_path = _playback_cache_path(signature)
    second_path = _playback_cache_path(signature)

    assert first_path == second_path
    assert Path(first_path).name.endswith(".wav")
    assert len(Path(first_path).stem) == 64


def test_vocal_playback_worker_reuses_valid_disk_cache_after_restart(
    monkeypatch, tmp_path
):
    import modules.gui.main_window as main_window_module

    monkeypatch.setattr(
        main_window_module.tempfile, "gettempdir", lambda: str(tmp_path)
    )
    notes = [SimpleNamespace(to_dict=lambda: {"lyric": "あ", "note_number": 60})]
    parameters = {
        "Pitch": [440.0], "Gender": [], "Tension": [], "Breath": []
    }
    signature = _build_playback_render_signature(
        notes, parameters, "voice-A", "/voicebanks/voice-A", 120.0
    )
    cache_path = _playback_cache_path(signature)
    _write_test_wav(cache_path)
    assert _is_valid_playback_cache(cache_path)

    engine = object.__new__(VO_SE_Engine)
    render_calls = []
    _stub_renderer(monkeypatch, engine, render_calls)
    track = SimpleNamespace(playback_path="", _playback_signature="")
    worker = _VocalPlaybackPreparationThread(
        engine, [_worker_job(track, notes)]
    )
    completed = []
    failures = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == []
    assert render_calls == []
    assert completed
    assert completed[0][0][1] == cache_path


def test_vocal_playback_worker_rebuilds_corrupt_disk_cache(monkeypatch, tmp_path):
    import modules.gui.main_window as main_window_module

    monkeypatch.setattr(
        main_window_module.tempfile, "gettempdir", lambda: str(tmp_path)
    )
    notes = [SimpleNamespace(to_dict=lambda: {"lyric": "あ", "note_number": 60})]
    parameters = {
        "Pitch": [440.0], "Gender": [], "Tension": [], "Breath": []
    }
    signature = _build_playback_render_signature(
        notes, parameters, "voice-A", "/voicebanks/voice-A", 120.0
    )
    cache_path = Path(_playback_cache_path(signature))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(b"truncated cache")
    assert not _is_valid_playback_cache(str(cache_path))

    engine = object.__new__(VO_SE_Engine)
    render_calls = []
    _stub_renderer(monkeypatch, engine, render_calls)
    track = SimpleNamespace(playback_path="", _playback_signature="")
    worker = _VocalPlaybackPreparationThread(
        engine, [_worker_job(track, notes)]
    )
    completed = []
    failures = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == []
    assert len(render_calls) == 1
    assert Path(render_calls[0][2]) == cache_path
    assert completed[0][0][1] == str(cache_path)
    assert _is_valid_playback_cache(str(cache_path))


def test_edit_ahead_prerender_is_debounced_and_keeps_editor_interactive():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(
        encoding="utf-8"
    )
    timeline_commit = source.split(
        "def on_timeline_edit_committed", 1
    )[1].split("# --- マルチトラック操作 ---", 1)[0]
    graph_commit = source.split(
        "def on_graph_edit_committed", 1
    )[1].split("def _queue_effect_history_snapshot", 1)[0]
    prerender = source.split(
        "def _start_vocal_playback_prerender", 1
    )[1].split("def _on_vocal_playback_prerender_completed", 1)[0]
    assert "self._schedule_vocal_playback_prerender()" in timeline_commit
    assert "self._schedule_vocal_playback_prerender()" in graph_commit
    assert "timer.setInterval(1100)" in source
    assert "deepcopy(list(source_notes or []))" in prerender
    assert "_set_playback_preparation_ui(True)" not in prerender
    assert "_engine_cache_worker_active" in prerender
    assert "mixer_busy" in prerender


def test_play_request_waits_for_latest_edit_prerender_then_starts():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(
        encoding="utf-8"
    )
    transport = source.split(
        "def on_play_pause_toggled(self):", 1
    )[1].split("def on_record_toggled", 1)[0]
    completion = source.split(
        "def _on_vocal_playback_prerender_thread_finished", 1
    )[1].split("def on_play_pause_toggled", 1)[0]
    assert "self._playback_start_after_prerender = True" in transport
    assert "self.on_play_pause_toggled()" in completion
    assert "if current_signature != signature" in source
    assert "self._playback_prerender_thread" in source.split(
        "def closeEvent(self, event):", 1
    )[1].split("audio_command_worker", 1)[0]


def test_voicebank_content_changes_invalidate_persistent_render_signature(tmp_path):
    voicebank = tmp_path / "voicebank"
    voicebank.mkdir()
    oto = voicebank / "oto.ini"
    oto.write_text("a.wav=a,0,0,0,0,0\\n", encoding="utf-8")
    notes = [SimpleNamespace(to_dict=lambda: {"lyric": "あ", "note_number": 60})]
    parameters = {
        "Pitch": [440.0], "Gender": [], "Tension": [], "Breath": []
    }

    before = _build_playback_render_signature(
        notes, parameters, "voice-A", str(voicebank), 120.0
    )
    oto.write_text("a.wav=a,10,0,0,0,0\\n", encoding="utf-8")
    after = _build_playback_render_signature(
        notes, parameters, "voice-A", str(voicebank), 120.0
    )

    assert _voicebank_cache_fingerprint(str(voicebank)) != "missing"
    assert before != after


def test_playback_cache_eviction_preserves_paths_referenced_by_tracks(
    monkeypatch, tmp_path
):
    import modules.gui.main_window as main_window_module

    monkeypatch.setattr(
        main_window_module.tempfile, "gettempdir", lambda: str(tmp_path)
    )
    cache_dir = tmp_path / "vose_playback_cache"
    cache_dir.mkdir()
    protected = cache_dir / "protected.wav"
    old_a = cache_dir / "old-a.wav"
    old_b = cache_dir / "old-b.wav"
    for path in (protected, old_a, old_b):
        _write_test_wav(path)

    _prune_playback_cache(
        max_bytes=1,
        max_files=1,
        protected_paths={str(protected)},
    )

    assert protected.is_file()
    assert len(list(cache_dir.glob("*.wav"))) == 1


def test_playback_cache_signature_changes_when_detail_curves_change():
    notes = [SimpleNamespace(to_dict=lambda: {"lyric": "あ", "note_number": 60})]
    base_parameters = {
        "Pitch": [], "Gender": [], "Tension": [], "Breath": [], "Formant": []
    }
    changed_parameters = {
        "Pitch": [],
        "Gender": [],
        "Tension": [],
        "Breath": [],
        "Formant": [SimpleNamespace(time=0.0, value=0.9)],
    }

    base_signature = _build_playback_render_signature(
        notes, base_parameters, "voice-A", "/voicebanks/voice-A", 120.0
    )
    changed_signature = _build_playback_render_signature(
        notes, changed_parameters, "voice-A", "/voicebanks/voice-A", 120.0
    )

    assert base_signature != changed_signature


def test_automation_preview_rebuilds_and_restarts_from_the_current_position():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    preview = source.split("def preview_automation_changes(self) -> None:", 1)[1].split(
        "def setup_voice_gallery", 1
    )[0]
    pause_completion = source.split("if operation == \"pause\":", 1)[1].split(
        "if operation == \"stop\":", 1
    )[0]
    prerender_completion = source.split(
        "def _on_vocal_playback_prerender_thread_finished", 1
    )[1].split("def on_play_pause_toggled", 1)[0]

    assert "self._playback_start_after_prerender = True" in preview
    assert 'self._start_audio_mixer_command("pause")' in preview
    assert "self._schedule_vocal_playback_prerender()" in preview
    assert "self._schedule_vocal_playback_prerender()" in pause_completion
    assert "self.on_play_pause_toggled()" in prerender_completion
    assert "self.current_playback_time = max(0.0, float(position_sec))" in pause_completion


def test_automation_dock_explains_apply_timing_and_offers_preview_action():
    source = (ROOT / "modules" / "gui" / "main_window.py").read_text(encoding="utf-8")
    assert "変更を適用してプレビュー" in source
    assert "編集中の再生音には自動反映されない" in source
    assert "self.automation_preview_button.clicked.connect(self.preview_automation_changes)" in source
