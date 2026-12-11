"""ASan/UBSan stress tests for continuous-legato rendering and short notes."""
from __future__ import annotations

import ctypes
import os
import platform
from pathlib import Path

import numpy as np
import pytest
from scipy.io import wavfile

from modules.ffi import CNoteEvent, as_c_double_array


pytestmark = pytest.mark.integration
REPO_ROOT = Path(__file__).resolve().parents[1]
FS = 44100


def _engine_path() -> Path:
    configured = os.environ.get("ENGINE_PATH")
    if configured:
        return Path(configured)
    filename = {
        "Windows": "vose_core.dll",
        "Darwin": "libvose_core.dylib",
    }.get(platform.system(), "libvose_core.so")
    return REPO_ROOT / "bin" / filename


def _voice(f0: float, seconds: float, noise_lead: float = 0.0, seed: int = 0) -> np.ndarray:
    sample_count = int(FS * seconds)
    time = np.arange(sample_count, dtype=np.float64) / FS
    signal = np.zeros(sample_count, dtype=np.float64)
    formants = (
        (700.0, 90.0, 1.0),
        (1100.0, 110.0, 0.6),
        (2500.0, 160.0, 0.25),
        (3400.0, 200.0, 0.12),
    )
    for harmonic in range(1, int(8000.0 / f0)):
        frequency = harmonic * f0
        amplitude = sum(
            strength * np.exp(-0.5 * ((frequency - center) / bandwidth) ** 2)
            for center, bandwidth, strength in formants
        ) + 0.002
        signal += (
            amplitude
            / harmonic**0.3
            * np.sin(2.0 * np.pi * frequency * time + 0.3 * harmonic)
        )

    peak = float(np.max(np.abs(signal)))
    if not np.isfinite(peak) or peak <= 0.0:
        raise ValueError("Failed to generate the native test voice.")
    signal = signal / peak * 0.6

    if noise_lead > 0.0:
        noise_count = int(FS * noise_lead)
        burst = (
            np.random.default_rng(seed).standard_normal(noise_count)
            * 0.25
            * np.hanning(noise_count)
        )
        signal = np.concatenate([burst, signal])
    return np.clip(signal * 32767.0, -32768, 32767).astype(np.int16)


@pytest.fixture(scope="module")
def engine():
    if os.environ.get("VOSE_RUN_NATIVE_RENDER_TEST") != "1":
        pytest.skip("native render integration tests are opt-in")
    path = _engine_path()
    if not path.is_file():
        pytest.skip(f"native core binary not found at {path}")

    lib = ctypes.CDLL(str(path.resolve()))
    lib.execute_render.argtypes = [
        ctypes.POINTER(CNoteEvent),
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    lib.execute_render.restype = None
    lib.load_embedded_resource.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(ctypes.c_int16),
        ctypes.c_int,
    ]
    lib.load_embedded_resource.restype = ctypes.c_int
    if hasattr(lib, "init_official_engine"):
        lib.init_official_engine()

    buffers = []
    resources = {
        b"legato_a": _voice(220.0, 1.2),
        b"legato_hi": _voice(480.0, 0.6, seed=2),
        b"legato_ka": _voice(200.0, 0.9, noise_lead=0.07, seed=1),
    }
    for key, samples in resources.items():
        buffer = (ctypes.c_int16 * len(samples))(*samples.tolist())
        buffers.append(buffer)
        lib.load_embedded_resource(key, buffer, len(samples))
    # Keep the backing arrays alive for the full module lifetime.
    lib._keep_alive = buffers
    return lib


def _melody(seed: int):
    rng = np.random.default_rng(seed)
    preutterance, overlap = (
        (20.0, 12.0),
        (30.0, 20.0),
        (45.0, 25.0),
        (60.0, 30.0),
    )[seed % 4]
    start_ms = 0.0
    midi = int(rng.integers(52, 72))
    notes = []
    keep_alive = []

    for _ in range(int(rng.integers(3, 9))):
        frames = int(rng.choice([20, 40, 60, 100]))
        midi = int(np.clip(midi + rng.choice([-5, -2, 0, 0, 2, 5]), 48, 80))
        frequency = 440.0 * 2.0 ** ((midi - 69) / 12.0)
        pitch = as_c_double_array(
            frequency
            * (
                1.0
                + 0.03
                * np.sin(np.linspace(0.0, rng.uniform(2.0, 20.0), frames))
            )
        )
        wav_key = bytes(rng.choice([b"legato_a", b"legato_hi", b"legato_ka"]))
        keep_alive.extend([pitch, wav_key])

        note = CNoteEvent()
        note.wav_path = wav_key
        note.pitch_curve = pitch
        note.pitch_length = frames
        note.intensity = 100.0
        note.modulation = 0.0
        note.start_time_ms = start_ms
        note.preutterance_ms = preutterance
        note.overlap_ms = overlap
        notes.append(note)
        start_ms += frames * 5.0

    return notes, keep_alive


def _render(
    lib: ctypes.CDLL,
    notes: list[CNoteEvent],
    output: Path,
    legato: bool,
    max_run_ms: str,
    monkeypatch: pytest.MonkeyPatch,
) -> np.ndarray | None:
    monkeypatch.setenv("VOSE_CONTINUOUS_LEGATO_RUNS", "1" if legato else "0")
    monkeypatch.setenv("VOSE_MAX_LEGATO_RUN_MS", max_run_ms)
    if output.exists():
        output.unlink()

    note_array = (CNoteEvent * len(notes))(*notes)
    lib.execute_render(note_array, len(notes), os.fsencode(output), 0)
    if not output.is_file():
        return None
    _, samples = wavfile.read(str(output))
    return samples.astype(np.float64) / 32768.0


def _rms(samples: np.ndarray) -> float:
    return float(np.sqrt(np.mean(samples**2)) + 1e-12)


@pytest.mark.parametrize("seed", range(12))
def test_legato_render_matches_per_note_render_in_length_and_level(
    engine, tmp_path, monkeypatch, seed
):
    notes, keep_alive = _melody(seed)
    # Seed 2 forms a two-note run, then exceeds 400 ms on its third note.\n    max_run_ms = ["400", "1500", "400", "20000"][seed % 4]
    per_note = _render(
        engine, notes, tmp_path / "per_note.wav", False, max_run_ms, monkeypatch
    )
    legato = _render(
        engine, notes, tmp_path / "legato.wav", True, max_run_ms, monkeypatch
    )

    assert per_note is not None and legato is not None
    assert len(legato) == len(per_note)
    assert np.isfinite(legato).all()
    assert np.abs(legato).max() <= 1.0 + 1e-4
    level_difference_db = 20.0 * np.log10(_rms(legato) / _rms(per_note))
    assert abs(level_difference_db) < 1.0
    del keep_alive


@pytest.mark.parametrize("frames", [1, 2, 3])
def test_very_short_notes_do_not_read_out_of_bounds(
    engine, tmp_path, monkeypatch, frames
):
    """WORLD needs at least two F0 frames; the native wrapper must pad one-frame notes."""
    pitch = as_c_double_array([262.0] * frames)
    note = CNoteEvent()
    note.wav_path = b"legato_a"
    note.pitch_curve = pitch
    note.pitch_length = frames
    note.intensity = 100.0
    note.modulation = 0.0
    note.start_time_ms = 0.0
    note.preutterance_ms = 0.0
    note.overlap_ms = 0.0

    for legato in (False, True):
        _render(
            engine,
            [note],
            tmp_path / "short.wav",
            legato,
            "6000",
            monkeypatch,
        )
