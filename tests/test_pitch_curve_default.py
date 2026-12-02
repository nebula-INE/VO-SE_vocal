from types import SimpleNamespace

import numpy as np

from modules.audio.vo_se_engine import VO_SE_Engine


def test_empty_pitch_curve_uses_note_base_frequency_in_hz():
    engine = VO_SE_Engine.__new__(VO_SE_Engine)

    c4 = SimpleNamespace(note_number=60)
    a4 = SimpleNamespace(note_number=69)
    default_note = SimpleNamespace()

    np.testing.assert_allclose(
        engine._get_sampled_curve([], c4, 4, is_pitch=True),
        np.full(4, 261.625565, dtype=np.float32),
        rtol=1e-6,
    )
    np.testing.assert_allclose(
        engine._get_sampled_curve([], a4, 3, is_pitch=True),
        np.full(3, 440.0, dtype=np.float32),
        rtol=1e-6,
    )
    np.testing.assert_allclose(
        engine._get_sampled_curve([], default_note, 2, is_pitch=True),
        np.full(2, 261.625565, dtype=np.float32),
        rtol=1e-6,
    )


def test_empty_non_pitch_curve_keeps_explicit_default():
    engine = VO_SE_Engine.__new__(VO_SE_Engine)
    note = SimpleNamespace(note_number=60)

    breath = engine._get_sampled_curve([], note, 5, default=0.0)
    neutral = engine._get_sampled_curve([], note, 5)

    np.testing.assert_array_equal(breath, np.zeros(5, dtype=np.float32))
    np.testing.assert_array_equal(neutral, np.full(5, 0.5, dtype=np.float32))
