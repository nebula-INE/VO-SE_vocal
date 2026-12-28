from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from modules.audio.vo_se_engine import VO_SE_Engine
from modules.audio.vo_se_engine_patch import _render_to_wav_v2
from modules.data.data_models import NoteEvent


def test_sampled_curve_accepts_an_explicit_zero_default_for_breath():
    engine = VO_SE_Engine.__new__(VO_SE_Engine)
    note = SimpleNamespace(start_time=0.0, duration=0.5, note_number=60)

    breath_curve = engine._get_sampled_curve([], note, 5, default=0.0)
    neutral_curve = engine._get_sampled_curve([], note, 5)

    np.testing.assert_array_equal(breath_curve, np.zeros(5, dtype=np.float32))
    np.testing.assert_array_equal(neutral_curve, np.full(5, 0.5, dtype=np.float32))

    automation_events = [
        SimpleNamespace(time=0.0, value=0.25),
        SimpleNamespace(time=0.5, value=0.75),
    ]
    edited_breath_curve = engine._get_sampled_curve(
        automation_events, note, 3, default=0.0
    )
    np.testing.assert_allclose(edited_breath_curve, [0.25, 0.5, 0.75])


@pytest.mark.parametrize(("flags", "expected_breath"), [("", 0.0), ("B50", 0.5)])
def test_v2_render_defaults_empty_breath_to_zero_but_keeps_ust_b_flag(
    tmp_path, monkeypatch, flags, expected_breath
):
    from modules.audio import vo_se_engine_patch

    sample_path = tmp_path / "あ.wav"
    sample_path.write_bytes(b"sample")
    output_path = tmp_path / "breath-render.wav"
    note = NoteEvent(
        note_number=60,
        start_time=0.0,
        duration=0.5,
        lyric="あ",
        phonemes=["a"],
    )
    setattr(note, "_ust_flags", flags)

    class FakeAnalyzer:
        @staticmethod
        def align_vocal_timing(notes, _oto_parser, *, tempo_bpm):
            assert tempo_bpm == 120.0
            return notes, []

    curve_defaults = []
    captured_breath = []

    def sampled_curve(_events, _note, resolution, is_pitch=False, default=None):
        curve_defaults.append(default)
        fallback = float(default) if default is not None else (0.0 if is_pitch else 0.5)
        return np.full(resolution, fallback, dtype=np.float32)

    class FakeNativeLibrary:
        @staticmethod
        def execute_render(c_notes, note_count, encoded_path, _mode_flag):
            assert int(note_count) == 1
            frames = int(c_notes[0].pitch_length)
            captured_breath.append(
                np.ctypeslib.as_array(
                    c_notes[0].breath_curve,
                    shape=(frames,),
                ).copy()
            )
            Path(encoded_path.decode("utf-8")).write_bytes(b"fake-rendered-wav")

    monkeypatch.setattr(
        vo_se_engine_patch,
        "_validate_rendered_wav",
        lambda *_args: None,
    )
    engine = SimpleNamespace(
        lib=FakeNativeLibrary(),
        text_analyzer=FakeAnalyzer(),
        oto_parser=None,
        cvvc_resolver=None,
        vcv_resolver=None,
        oto_map={"あ": str(sample_path)},
        _temp_refs=[],
        _get_sampled_curve=sampled_curve,
    )
    parameters = {
        "Pitch": [],
        "Gender": [],
        "Tension": [],
        "Breath": [],
        "Formant": [],
    }

    result = _render_to_wav_v2(
        engine,
        [note],
        parameters,
        str(output_path),
        tempo_bpm=120.0,
    )

    assert result == str(output_path.resolve())
    assert curve_defaults == [None, None, None, 0.0, 0.5]
    assert len(captured_breath) == 1
    np.testing.assert_allclose(
        captured_breath[0],
        np.full(captured_breath[0].shape, expected_breath),
    )
