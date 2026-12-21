from pathlib import Path
from types import SimpleNamespace
import sys

from modules.audio.voice_manager import VoiceManager


def test_current_voice_path_resolves_selected_local_voicebank(tmp_path):
    voice_dir = tmp_path / "voice-bank"
    voice_dir.mkdir()

    manager = VoiceManager()
    manager.voices["Test Voice"] = str(voice_dir)
    manager.set_current_voice("Test Voice")

    assert manager.get_current_voice_path() == str(voice_dir.resolve())


def test_current_voice_path_rejects_embedded_or_missing_voice(tmp_path):
    manager = VoiceManager()
    manager.voices["VO-SE Official (Embedded)"] = "__INTERNAL__"

    manager.set_current_voice("VO-SE Official (Embedded)")
    assert manager.get_current_voice_path() is None

    manager.set_current_voice("Missing Voice")
    assert manager.get_current_voice_path() is None


def test_batch_voice_analysis_uses_serial_optimizer_and_maps_oto_parameters(
    monkeypatch, tmp_path
):
    voice_dir = tmp_path / "voice-bank"
    voice_dir.mkdir()
    wav_path = voice_dir / "あ.wav"
    wav_path.write_bytes(b"placeholder")

    manager = VoiceManager()
    manager.base_path = str(tmp_path)
    manager.internal_voice_dir = str(tmp_path / "voice_banks")
    manager.voices["Test Voice"] = str(voice_dir)
    manager.set_current_voice("Test Voice")

    captured = {}
    progress = []

    class FakeOptimizer:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def optimize_voice_bank(self, target_dir, progress_callback=None):
            assert target_dir == str(voice_dir.resolve())
            if progress_callback:
                progress_callback(100, wav_path.name)
            return {
                str(wav_path): SimpleNamespace(
                    offset=1.25,
                    overlap=2.5,
                    preutter=3.75,
                )
            }

    fake_module = SimpleNamespace(BatchVoiceOptimizer=FakeOptimizer)
    monkeypatch.setitem(sys.modules, "modules.tools.batch_voice_optimizer", fake_module)

    results = manager.run_batch_voice_analysis(
        str(voice_dir), lambda percent, filename: progress.append((percent, filename))
    )

    assert captured["use_multiprocessing"] is False
    assert captured["max_workers"] == 1
    assert results == {"あ": [1.25, 2.5, 3.75]}
    assert progress == [(100, "あ.wav")]
