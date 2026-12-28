from types import SimpleNamespace

import numpy as np
import soundfile as sf
import pytest

from modules.audio.project_mixdown import mixdown_tracks_to_wav
from modules.gui.mixins.project_io_mixin import _ProjectMixdownWorker


def _track(path, **overrides):
    values = {
        "name": "Track",
        "track_type": "wave",
        "audio_path": str(path),
        "playback_path": "",
        "volume": 1.0,
        "pan": 0.0,
        "is_muted": False,
        "is_solo": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _write(path, data, sample_rate=8000):
    sf.write(path, np.asarray(data, dtype=np.float32), sample_rate, subtype="FLOAT")


def test_project_mixdown_current_index_prefers_visible_track_selection():
    from modules.gui.mixins.project_io_mixin import _resolve_project_mixdown_current_index

    class TrackList:
        def currentRow(self):
            return 1

    # A stale cached index must not associate the live timeline with Vocal A.
    window = SimpleNamespace(current_track_idx=0, track_list_widget=TrackList())
    assert _resolve_project_mixdown_current_index(window, 2) == 1


def test_project_mixdown_current_index_falls_back_when_no_row_is_selected():
    from modules.gui.mixins.project_io_mixin import _resolve_project_mixdown_current_index

    class TrackList:
        def currentRow(self):
            return -1

    window = SimpleNamespace(current_track_idx=1, track_list_widget=TrackList())
    assert _resolve_project_mixdown_current_index(window, 2) == 1


def test_project_mixdown_snapshots_notes_from_every_track_and_uses_selected_row(
    monkeypatch, tmp_path
):
    from modules.gui.mixins import project_io_mixin

    class Signal:
        def __init__(self):
            self.callbacks = []

        def connect(self, callback):
            self.callbacks.append(callback)

    class FakeWorker:
        def __init__(self, engine, tracks, parameters, tempo, output_path, **kwargs):
            self.tracks = tracks
            self.parameters = parameters
            self.progress = Signal()
            self.completed = Signal()
            self.failed = Signal()
            self.finished = Signal()
            self.started = False

        def start(self):
            self.started = True

        def deleteLater(self):
            pass

    class FakeTimer:
        def __init__(self, _parent=None):
            self.timeout = Signal()

        def setInterval(self, _interval):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def deleteLater(self):
            pass

    class TrackList:
        def currentRow(self):
            return 1

    class StatusBar:
        def showMessage(self, *_args):
            pass

    first_note = SimpleNamespace(lyrics="あ", note_number=60, start_time=0.0, duration=0.2)
    second_saved_note = SimpleNamespace(lyrics="い", note_number=62, start_time=0.2, duration=0.2)
    second_live_note = SimpleNamespace(lyrics="う", note_number=64, start_time=0.4, duration=0.2)
    first_track = _track(
        "", track_type="vocal", audio_path="", notes=[first_note], name="Vocal A"
    )
    second_track = _track(
        "", track_type="vocal", audio_path="", notes=[second_saved_note], name="Vocal B"
    )

    monkeypatch.setattr(
        project_io_mixin.QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: (str(tmp_path / "project.wav"), "WAV Files (*.wav)"),
    )
    monkeypatch.setattr(project_io_mixin, "QTimer", FakeTimer)
    monkeypatch.setattr(project_io_mixin, "_ProjectMixdownWorker", FakeWorker)
    monkeypatch.setattr(
        "modules.data.licensing.LicenseManager.is_pro",
        staticmethod(lambda: False),
    )

    window = SimpleNamespace(
        timeline_widget=SimpleNamespace(notes_list=[second_live_note]),
        graph_editor_widget=SimpleNamespace(all_parameters={
            "Formant": [SimpleNamespace(time=0.0, value=0.8)]
        }),
        tracks=[first_track, second_track],
        current_track_idx=0,  # Intentionally stale; the visible row is track 2.
        track_list_widget=TrackList(),
        vo_se_engine=object(),
        current_voice_id="",
        audio_mixer=None,
        current_worker=None,
        _native_render_active=False,
        _playback_prepare_thread=None,
        _audio_mixer_command_thread=None,
        _project_mixdown_worker=None,
        statusBar=lambda: StatusBar(),
        _set_project_mixdown_paint_suspended=lambda *_args: None,
        _set_playback_preparation_ui=lambda *_args: None,
        _on_project_mixdown_progress=lambda *_args: None,
        _on_project_mixdown_completed=lambda *_args: None,
        _on_project_mixdown_failed=lambda *_args: None,
        _on_project_mixdown_thread_finished=lambda *_args: None,
    )

    assert project_io_mixin.ProjectIOMixin.export_project_mixdown(window) is True
    worker = window._project_mixdown_worker
    assert worker.started is True
    assert len(worker.tracks) == 2
    assert worker.tracks[0].notes == [first_note]
    assert worker.tracks[1].notes == [second_live_note]
    assert worker.parameters["Formant"][0].value == 0.8
    assert first_track.notes == [first_note]
    assert second_track.notes == [second_live_note]


def test_project_mixdown_matches_live_mixer_gain_pan_mute_and_solo(tmp_path):
    left_input = tmp_path / "left.wav"
    muted_input = tmp_path / "muted.wav"
    left = np.column_stack(
        [np.full(16, 0.5, dtype=np.float32), np.full(16, 0.25, dtype=np.float32)]
    )
    muted = np.full((16, 2), 0.75, dtype=np.float32)
    _write(left_input, left)
    _write(muted_input, muted)

    tracks = [
        _track(left_input, volume=0.5, pan=-1.0),
        _track(muted_input, is_muted=True),
        # A path-less track remains in the track-state list but adds no source audio.
        _track("", audio_path="", is_solo=False),
    ]
    output = tmp_path / "mix.wav"

    result = mixdown_tracks_to_wav(
        tracks, output, sample_rate=8000, block_size=5
    )

    data, rate = sf.read(result, dtype="float32", always_2d=True)
    assert rate == 8000
    assert data.shape == (16, 2)
    assert np.allclose(data[:, 0], 0.25, atol=2e-5)
    assert np.allclose(data[:, 1], 0.0, atol=2e-5)


def test_project_mixdown_uses_solo_state_even_when_solo_track_is_muted(tmp_path):
    audible_input = tmp_path / "audible.wav"
    solo_input = tmp_path / "solo.wav"
    _write(audible_input, np.full((12, 2), 0.5, dtype=np.float32))
    _write(solo_input, np.full((12, 2), 0.9, dtype=np.float32))

    output = tmp_path / "mix.wav"
    tracks = [
        _track(audible_input),
        _track(solo_input, is_solo=True, is_muted=True),
    ]
    mixdown_tracks_to_wav(tracks, output, sample_rate=8000, block_size=4)

    data, _ = sf.read(output, dtype="float32", always_2d=True)
    assert np.allclose(data, 0.0, atol=2e-5)


def test_project_mixdown_resamples_mono_source_and_preserves_duration(tmp_path):
    source = tmp_path / "mono.wav"
    ramp = np.linspace(0.0, 1.0, 400, dtype=np.float32)
    _write(source, ramp, sample_rate=4000)
    output = tmp_path / "mix.wav"

    mixdown_tracks_to_wav(
        [_track(source)], output, sample_rate=8000, block_size=64
    )
    data, rate = sf.read(output, dtype="float32", always_2d=True)

    assert rate == 8000
    assert data.shape == (800, 2)
    assert np.allclose(data[:, 0], data[:, 1], atol=2e-5)
    # Interior of the ramp (away from replicated endpoints) is reproduced.
    expected = (np.arange(800) / 2.0 / 399.0) * np.sqrt(0.5)
    assert np.allclose(data[60:740, 0], expected[60:740], atol=1e-3)


def test_project_mixdown_does_not_replace_existing_output_on_invalid_source(tmp_path):
    output = tmp_path / "mix.wav"
    output.write_bytes(b"existing-output")
    missing = tmp_path / "missing.wav"

    with pytest.raises(RuntimeError):
        mixdown_tracks_to_wav(
            [_track(missing)], output, sample_rate=8000, block_size=4
        )

    assert output.read_bytes() == b"existing-output"


def test_project_mixdown_refuses_to_overwrite_a_source_file(tmp_path):
    source = tmp_path / "source.wav"
    _write(source, np.ones((8, 2), dtype=np.float32))
    original = source.read_bytes()

    with pytest.raises(ValueError, match="入力音声ファイル"):
        mixdown_tracks_to_wav(
            [_track(source)], source, sample_rate=8000, block_size=4
        )

    assert source.read_bytes() == original


def test_project_mixdown_cancel_keeps_previous_output(tmp_path):
    source = tmp_path / "source.wav"
    _write(source, np.ones((16, 2), dtype=np.float32))
    output = tmp_path / "mix.wav"
    output.write_bytes(b"old-mix")

    with pytest.raises(RuntimeError, match="キャンセル"):
        mixdown_tracks_to_wav(
            [_track(source)],
            output,
            sample_rate=8000,
            block_size=4,
            cancel_check=lambda: True,
        )

    assert output.read_bytes() == b"old-mix"


def test_project_mixdown_clips_the_combined_signal_like_live_playback(tmp_path):
    first = tmp_path / "first.wav"
    second = tmp_path / "second.wav"
    _write(first, np.full((8, 2), 0.8, dtype=np.float32))
    _write(second, np.full((8, 2), 0.8, dtype=np.float32))
    output = tmp_path / "mix.wav"

    mixdown_tracks_to_wav(
        [_track(first), _track(second)],
        output,
        sample_rate=8000,
        block_size=3,
    )
    data, _ = sf.read(output, dtype="float32", always_2d=True)

    assert data.shape == (8, 2)
    assert np.all(data <= 1.0)
    assert np.all(data >= -1.0)
    assert np.allclose(data, 1.0, atol=2e-5)


def test_project_mixdown_uses_the_longest_track_as_project_duration(tmp_path):
    short_track = tmp_path / "short.wav"
    long_track = tmp_path / "long.wav"
    _write(short_track, np.full((4, 2), 0.25, dtype=np.float32))
    _write(long_track, np.full((9, 2), 0.25, dtype=np.float32))
    output = tmp_path / "mix.wav"

    mixdown_tracks_to_wav(
        [_track(short_track), _track(long_track)],
        output,
        sample_rate=8000,
        block_size=4,
    )
    data, _ = sf.read(output, dtype="float32", always_2d=True)

    assert data.shape == (9, 2)
    assert np.allclose(data[:4], 0.5 * np.sqrt(0.5), atol=2e-5)
    assert np.allclose(data[4:], 0.25 * np.sqrt(0.5), atol=2e-5)


def test_project_mixdown_protects_original_audio_path_behind_vocal_cache(tmp_path):
    original = tmp_path / "guide.wav"
    cached_render = tmp_path / "rendered-vocal.wav"
    _write(original, np.full((8, 2), 0.2, dtype=np.float32))
    _write(cached_render, np.full((8, 2), 0.4, dtype=np.float32))
    vocal = _track(
        original,
        track_type="vocal",
        notes=[object()],
        playback_path=str(cached_render),
    )
    original_bytes = original.read_bytes()

    with pytest.raises(ValueError, match="入力音声ファイル"):
        mixdown_tracks_to_wav(
            [vocal], original, sample_rate=8000, block_size=4
        )

    assert original.read_bytes() == original_bytes


def test_project_worker_renders_each_vocal_then_mixes_audio_tracks(tmp_path):
    audio_path = tmp_path / "instrument.wav"
    _write(audio_path, np.full((16, 2), 0.3, dtype=np.float32), sample_rate=44100)

    original_note_a = SimpleNamespace(value="original-a")
    original_note_b = SimpleNamespace(value="original-b")
    vocal_a = _track("", track_type="vocal", audio_path="", notes=[original_note_a], name="Vocal A")
    vocal_b = _track("", track_type="vocal", audio_path="", notes=[original_note_b], name="Vocal B")
    instrument = _track(audio_path, name="Instrument")
    output = tmp_path / "project.wav"

    class FakeEngine:
        def __init__(self):
            self.calls = []

        def export_to_wav_v2(self, notes, parameters, file_path, **kwargs):
            self.calls.append({
                "notes": notes,
                "parameters": parameters,
                "mode_flag": kwargs.get("mode_flag"),
                "tempo_bpm": kwargs.get("tempo_bpm"),
            })
            # Simulate a renderer that annotates/mutates NoteEvent objects.
            notes[0].value = "mutated-by-renderer"
            value = 0.1 if len(self.calls) == 1 else 0.2
            sf.write(
                file_path,
                np.full((16, 2), value, dtype=np.float32),
                44100,
                subtype="FLOAT",
            )
            callback = kwargs.get("progress_callback")
            if callable(callback):
                callback(100)
            return file_path

    engine = FakeEngine()
    completed = []
    failed = []
    worker = _ProjectMixdownWorker(
        engine,
        [vocal_a, vocal_b, instrument],
        {"Pitch": [], "Gender": [], "Tension": [], "Breath": []},
        120.0,
        str(output),
        mode_flag=1,
    )
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)

    # Calling run() directly gives deterministic unit coverage without audio
    # devices or a real native synthesis library.
    worker.run()

    assert failed == []
    assert completed == [str(output)]
    assert len(engine.calls) == 2
    assert [call["mode_flag"] for call in engine.calls] == [1, 1]
    assert [call["tempo_bpm"] for call in engine.calls] == [120.0, 120.0]
    assert original_note_a.value == "original-a"
    assert original_note_b.value == "original-b"

    data, rate = sf.read(output, dtype="float32", always_2d=True)
    assert rate == 44100
    assert data.shape == (16, 2)
    assert np.allclose(data, 0.6 * np.sqrt(0.5), atol=2e-5)

def test_project_worker_reports_vocal_render_cancellation_as_cancelled(tmp_path):
    original_note = SimpleNamespace(value="original")
    vocal = _track(
        "",
        track_type="vocal",
        audio_path="",
        notes=[original_note],
        name="Cancelled Vocal",
    )
    output = tmp_path / "cancelled-project.wav"
    worker_ref = {}
    failed = []
    completed = []

    class CancellingEngine:
        def export_to_wav_v2(self, notes, parameters, file_path, **kwargs):
            # Emulate export_to_wav_v2 returning None after a cancel request.
            worker_ref["worker"].request_cancel()
            return None

    worker = _ProjectMixdownWorker(
        CancellingEngine(),
        [vocal],
        {"Pitch": [], "Gender": [], "Tension": [], "Breath": []},
        120.0,
        str(output),
        mode_flag=0,
    )
    worker_ref["worker"] = worker
    worker.failed.connect(failed.append)
    worker.completed.connect(completed.append)

    worker.run()

    assert completed == []
    assert len(failed) == 1
    assert "キャンセル" in failed[0]
    assert "パスが不正" not in failed[0]
    assert not output.exists()
    assert original_note.value == "original"



def test_project_mixdown_applies_master_reverb_and_writes_the_tail(tmp_path):
    source = tmp_path / "impulse.wav"
    impulse = np.zeros((128, 2), dtype=np.float32)
    impulse[0] = (0.8, 0.8)
    _write(source, impulse, sample_rate=8000)

    dry_output = tmp_path / "dry.wav"
    wet_output = tmp_path / "wet.wav"
    tracks = [_track(source)]

    mixdown_tracks_to_wav(
        tracks,
        dry_output,
        sample_rate=8000,
        block_size=128,
    )
    mixdown_tracks_to_wav(
        tracks,
        wet_output,
        sample_rate=8000,
        block_size=128,
        effect_chain=[{
            "id": "project-reverb",
            "type": "reverb",
            "enabled": True,
            "params": {
                "room_size": 0.55,
                "damping": 0.4,
                "wet": 0.5,
                "dry": 0.5,
                "width": 0.8,
            },
        }],
    )

    dry, _ = sf.read(dry_output, dtype="float32", always_2d=True)
    wet, _ = sf.read(wet_output, dtype="float32", always_2d=True)
    assert dry.shape == (128, 2)
    assert wet.shape[0] > dry.shape[0]
    assert float(np.max(np.abs(wet[128:]))) > 1e-5


def test_project_mixdown_disabled_master_effect_is_a_noop(tmp_path):
    source = tmp_path / "source.wav"
    audio = np.full((64, 2), 0.25, dtype=np.float32)
    _write(source, audio, sample_rate=8000)

    plain_output = tmp_path / "plain.wav"
    disabled_output = tmp_path / "disabled.wav"
    tracks = [_track(source)]
    mixdown_tracks_to_wav(tracks, plain_output, sample_rate=8000, block_size=16)
    mixdown_tracks_to_wav(
        tracks,
        disabled_output,
        sample_rate=8000,
        block_size=16,
        effect_chain=[{
            "id": "disabled-eq",
            "type": "eq",
            "enabled": False,
            "params": {"gain_db": 12.0},
        }],
    )

    plain, _ = sf.read(plain_output, dtype="float32", always_2d=True)
    disabled, _ = sf.read(disabled_output, dtype="float32", always_2d=True)
    assert np.array_equal(plain, disabled)



def test_project_worker_routes_each_vocal_through_nested_voicebank_oto_and_restores_engine(tmp_path):
    voice_a = tmp_path / "voice-a"
    voice_b = tmp_path / "voice-b"
    global_voice = tmp_path / "global-voice"
    for voice in (voice_a, voice_b, global_voice):
        layer = voice / "normal"
        layer.mkdir(parents=True)
        # The voicebank root intentionally has no oto.ini: the desktop parser
        # supports voicebanks whose oto.ini lives in a nested layer directory.
        (layer / "oto.ini").write_text("a.wav=a,0,0,0,0,0\\n", encoding="utf-8")
        assert not (voice / "oto.ini").exists()

    vocal_a = _track(
        "", track_type="vocal", audio_path="", notes=[SimpleNamespace(value="a")],
        name="Vocal A", voicebank_id=str(voice_a), _voicebank_render_path=str(voice_a),
    )
    vocal_b = _track(
        "", track_type="vocal", audio_path="", notes=[SimpleNamespace(value="b")],
        name="Vocal B", voicebank_id=str(voice_b), _voicebank_render_path=str(voice_b),
    )
    output = tmp_path / "per-voicebank-mix.wav"

    class VoiceAwareEngine:
        def __init__(self):
            self.voice_lib_path = str(global_voice)
            self._default_voice_lib_path = str(global_voice)
            self.active_paths = []
            self.refresh_paths = []

        def refresh_voice_library_v2(self):
            self.refresh_paths.append(self.voice_lib_path)

        def export_to_wav_v2(self, notes, parameters, file_path, **kwargs):
            self.active_paths.append(self.voice_lib_path)
            _write(file_path, np.full((16, 2), 0.1, dtype=np.float32), sample_rate=44100)
            return file_path

    engine = VoiceAwareEngine()
    worker = _ProjectMixdownWorker(
        engine,
        [vocal_a, vocal_b],
        {"Pitch": [], "Gender": [], "Tension": [], "Breath": []},
        120.0,
        str(output),
    )
    completed = []
    failed = []
    worker.completed.connect(completed.append)
    worker.failed.connect(failed.append)
    worker.run()

    assert failed == []
    assert completed == [str(output)]
    assert engine.active_paths == [str(voice_a), str(voice_b)]
    assert engine.voice_lib_path == str(global_voice)
    assert engine.refresh_paths == [
        str(voice_a), str(global_voice), str(voice_b), str(global_voice)
    ]



def test_project_mixdown_applies_track_effects_and_preserves_track_tail(tmp_path):
    source = tmp_path / "vocal.wav"
    impulse = np.zeros((128, 2), dtype=np.float32)
    impulse[0] = (0.8, 0.8)
    _write(source, impulse, sample_rate=8000)
    output = tmp_path / "track-reverb.wav"
    vocal = _track(
        source,
        track_type="vocal",
        effects=[{
            "id": "track-room",
            "type": "reverb",
            "enabled": True,
            "params": {
                "room_size": 0.55,
                "damping": 0.4,
                "wet": 0.5,
                "dry": 0.5,
                "width": 0.8,
            },
        }],
    )

    mixdown_tracks_to_wav([vocal], output, sample_rate=8000, block_size=128)
    data, rate = sf.read(output, dtype="float32", always_2d=True)

    assert rate == 8000
    assert data.shape[0] > len(impulse)
    assert float(np.max(np.abs(data[len(impulse):]))) > 1e-5
