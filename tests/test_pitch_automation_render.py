"""Desktop pitch automation must reach the rendered F0 curve."""

from pathlib import Path

import ctypes

import numpy as np
import pytest

from modules.audio.vo_se_engine import VO_SE_Engine
from modules.data.data_models import NoteEvent, PitchEvent
from modules.ffi.vose_types import CNoteEvent

pytestmark = pytest.mark.smoke


def _engine() -> VO_SE_Engine:
    engine = VO_SE_Engine.__new__(VO_SE_Engine)
    engine.aural_ai = None
    return engine


def _base_hz(note_number: int) -> float:
    return 440.0 * (2.0 ** ((note_number - 69.0) / 12.0))


def test_graph_pitch_bend_values_are_scaled_to_the_visible_two_semitone_range():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=0.0, duration=1.0)
    events = [
        PitchEvent(time=0.0, value=4095.5),
        PitchEvent(time=1.0, value=4095.5),
    ]

    curve = engine._get_render_pitch_curve(events, note, 3)

    expected = _base_hz(60) * (2.0 ** (1.0 / 12.0))
    assert np.allclose(curve, expected, rtol=1e-6)


def test_ust_mode2_note_curve_is_applied_to_the_rendered_f0_curve():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=0.0, duration=1.0)
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"

    curve = engine._get_render_pitch_curve([], note, 201)
    base = _base_hz(60)

    assert curve[0] == pytest.approx(base, rel=1e-6)
    assert curve[50] == pytest.approx(base * (2.0 ** (2.0 / 12.0)), rel=1e-6)
    assert curve[-1] == pytest.approx(base, rel=1e-6)


def test_graph_and_ust_pitch_automation_are_composed_in_semitones():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=0.0, duration=1.0)
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"
    graph_events = [
        PitchEvent(time=0.0, value=4095.5),
        PitchEvent(time=1.0, value=4095.5),
    ]

    curve = engine._get_render_pitch_curve(graph_events, note, 201)
    base = _base_hz(60)

    assert curve[0] == pytest.approx(base * (2.0 ** (1.0 / 12.0)), rel=1e-6)
    assert curve[50] == pytest.approx(base * (2.0 ** (3.0 / 12.0)), rel=1e-6)
    assert curve[-1] == pytest.approx(base * (2.0 ** (1.0 / 12.0)), rel=1e-6)


def test_graph_copy_of_ust_curve_is_not_applied_a_second_time():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=1.0, duration=1.0)
    note._ust_pbs = "0;0"
    note._ust_pbw = "250"
    note._ust_pby = "20"
    note._ust_pbm = "s"

    resolution = 201
    local_offsets = engine._get_note_ust_pitch_offset_curve(note, resolution)
    sample_times = np.linspace(
        note.start_time, note.start_time + note.duration, resolution
    )
    graph_events = [
        PitchEvent(time=float(time_value), value=float(offset) * 8191.0 / 2.0)
        for time_value, offset in zip(sample_times, local_offsets)
    ]

    rendered = engine._get_render_pitch_curve(graph_events, note, resolution)
    expected = _base_hz(60) * np.exp2(local_offsets / 12.0)

    assert np.allclose(rendered, expected, rtol=1e-6, atol=1e-6)


def test_invalid_optional_ust_pitch_curve_does_not_break_render_preparation():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=0.0, duration=1.0)
    note._ust_pbs = "invalid"
    note._ust_pbw = "not-a-width"
    note._ust_pby = "not-a-height"
    note._ust_pbm = "s"

    curve = engine._get_render_pitch_curve([], note, 5)

    assert np.allclose(curve, _base_hz(60), rtol=1e-6)


def test_gender_tension_and_breath_curves_change_the_sampled_note_parameters():
    engine = _engine()
    note = NoteEvent(note_number=60, start_time=0.0, duration=1.0)

    for parameter_name in ("Gender", "Tension", "Breath", "Formant"):
        low = [
            PitchEvent(time=0.0, value=0.2),
            PitchEvent(time=1.0, value=0.2),
        ]
        high = [
            PitchEvent(time=0.0, value=0.8),
            PitchEvent(time=1.0, value=0.8),
        ]
        low_curve = engine._get_sampled_curve(
            low, note, 5, default=0.0 if parameter_name == "Breath" else None
        )
        high_curve = engine._get_sampled_curve(
            high, note, 5, default=0.0 if parameter_name == "Breath" else None
        )

        assert np.allclose(low_curve, 0.2)
        assert np.allclose(high_curve, 0.8)
        assert not np.allclose(low_curve, high_curve), parameter_name


def test_detail_automation_curves_are_passed_to_and_used_by_the_native_renderer():
    root = Path(__file__).resolve().parents[1]
    patch_source = (root / "modules" / "audio" / "vo_se_engine_patch.py").read_text(
        encoding="utf-8"
    )
    core_source = (root / "assets" / "src" / "vose_core.cpp").read_text(
        encoding="utf-8"
    )

    for parameter_name, curve_name in (
        ("Gender", "gender_curve"),
        ("Tension", "tension_curve"),
        ("Breath", "breath_curve"),
        ("Formant", "formant_curve"),
    ):
        if parameter_name == "Formant":
            assert 'parameters.get("Formant"' in patch_source
        else:
            assert f'parameters["{parameter_name}"]' in patch_source
        assert f"c_notes_array[i].{curve_name} =" in patch_source
        assert f"n.{curve_name}" in core_source

    assert "const double formant = n.formant_curve" in core_source
    assert "apply_gender_shift(sr, spec_bins, gender, formant" in core_source
    assert "apply_tension_breath(sr, ar, spec_bins, tension, breath)" in core_source



def test_formant_curve_is_appended_to_the_native_note_event_abi():
    assert ctypes.sizeof(CNoteEvent) == 136
    assert CNoteEvent.formant_curve.offset == 128
