"""Native regression tests for voicebank WAV sample-rate normalization."""
from __future__ import annotations

import ctypes
import os
import platform
import wave
from pathlib import Path

import numpy as np
import pytest

from modules.ffi import CNoteEvent, as_c_double_array


pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGET_HZ = 261.63
FRAME_COUNT = 120  # 600 ms at the native core's 5 ms frame period.


def _engine_path() -> Path:
    configured = os.environ.get("ENGINE_PATH")
    if configured:
        return Path(configured).expanduser()
    filename = {
        "Windows": "vose_core.dll",
        "Darwin": "libvose_core.dylib",
    }.get(platform.system(), "libvose_core.so")
    return REPO_ROOT / "bin" / filename


def _write_vowel(path: Path, sample_rate: int, f0: float = 220.0) -> None:
    """Write a mono 16-bit PCM vowel-like signal supported by WORLD's WAV reader."""
    times = np.arange(int(sample_rate), dtype=np.float64) / sample_rate
    samples = np.zeros_like(times)
    formants = (
        (800.0, 90.0, 1.0),
        (1200.0, 110.0, 0.6),
        (2600.0, 160.0, 0.25),
        (3500.0, 200.0, 0.12),
    )
    harmonic_limit = min(9000.0, sample_rate / 2.0 - 200.0)
    for harmonic in range(1, int(harmonic_limit / f0)):
        frequency = harmonic * f0
        amplitude = sum(
            strength * np.exp(-0.5 * ((frequency - center) / bandwidth) ** 2)
            for center, bandwidth, strength in formants
        ) + 0.002
        samples += (
            amplitude
            / harmonic**0.3
            * np.sin(2.0 * np.pi * frequency * times)
        )

    peak = float(np.max(np.abs(samples)))
    if not np.isfinite(peak) or peak <= 0.0:
        raise ValueError("Failed to synthesize the test vowel.")
    pcm = np.clip(samples / peak * 0.7, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")

    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm16.tobytes())


def _measure_f0(path: Path) -> float:
    with wave.open(str(path), "rb") as wav:
        sample_rate = wav.getframerate()
        channels = wav.getnchannels()
        sample_width = wav.getsampwidth()
        frames = wav.readframes(wav.getnframes())

    if sample_width != 2:
        raise AssertionError(f"Expected 16-bit PCM output, got {sample_width * 8}-bit.")
    signal = np.frombuffer(frames, dtype="<i2").astype(np.float64)
    if channels > 1:
        signal = signal.reshape(-1, channels).mean(axis=1)
    signal /= 32768.0

    start = int(0.15 * sample_rate)
    end = int(0.45 * sample_rate)
    segment = signal[start:end]
    if segment.size < 16:
        raise AssertionError("Rendered WAV is too short for F0 analysis.")
    segment -= segment.mean()

    fft_length = 1 << (2 * segment.size - 1).bit_length()
    spectrum = np.fft.rfft(segment, n=fft_length)
    autocorrelation = np.fft.irfft(spectrum * np.conjugate(spectrum), n=fft_length)
    autocorrelation = autocorrelation[:segment.size]
    if autocorrelation[0] <= 1e-12:
        raise AssertionError("Rendered WAV is silent in the F0 measurement window.")
    autocorrelation /= autocorrelation[0]

    min_lag = max(1, int(sample_rate / 1000.0))
    max_lag = min(segment.size, int(sample_rate / 80.0))
    lag = min_lag + int(np.argmax(autocorrelation[min_lag:max_lag]))
    return sample_rate / lag


def _render(lib: ctypes.CDLL, source: Path, output: Path) -> None:
    lib.execute_render.argtypes = [
        ctypes.POINTER(CNoteEvent),
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    lib.execute_render.restype = None

    pitch = as_c_double_array([TARGET_HZ] * FRAME_COUNT)
    source_path = os.fsencode(source)
    note = CNoteEvent()
    note.wav_path = source_path
    note.pitch_curve = pitch
    note.pitch_length = FRAME_COUNT
    note.intensity = 100.0
    note.modulation = 0.0
    note.start_time_ms = 0.0
    note.preutterance_ms = 0.0
    note.overlap_ms = 0.0

    lib.execute_render((CNoteEvent * 1)(note), 1, os.fsencode(output), 0)


def _load_engine() -> ctypes.CDLL:
    engine_path = _engine_path()
    if not engine_path.is_file():
        pytest.skip(f"Native core binary is not available: {engine_path}")
    return ctypes.CDLL(str(engine_path.resolve()))


@pytest.mark.skipif(
    os.environ.get("VOSE_RUN_NATIVE_RENDER_TEST") != "1",
    reason="native render integration tests run after the core has been built",
)
@pytest.mark.parametrize("wav_rate", [44100, 22050, 32000, 48000])
def test_voicebank_rate_does_not_transpose_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wav_rate: int,
) -> None:
    monkeypatch.chdir(tmp_path)  # Native analysis cache is written under ./cache.
    lib = _load_engine()
    source = tmp_path / f"voice_{wav_rate}.wav"
    output = tmp_path / f"render_{wav_rate}.wav"
    _write_vowel(source, wav_rate)

    _render(lib, source, output)

    assert output.is_file()
    with wave.open(str(output), "rb") as rendered:
        assert rendered.getframerate() == 44100
        assert rendered.getnframes() > 0
    assert _measure_f0(output) == pytest.approx(TARGET_HZ, rel=0.03)


@pytest.mark.skipif(
    os.environ.get("VOSE_RUN_NATIVE_RENDER_TEST") != "1",
    reason="native render integration tests run after the core has been built",
)
def test_replacing_voicebank_file_invalidates_memory_analysis_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reusing a WAV path after a sample-rate/content change must not reuse old analysis."""
    monkeypatch.chdir(tmp_path)
    lib = _load_engine()
    source = tmp_path / "same_voice.wav"

    _write_vowel(source, 22050, f0=220.0)
    first_output = tmp_path / "first.wav"
    _render(lib, source, first_output)
    assert _measure_f0(first_output) == pytest.approx(TARGET_HZ, rel=0.03)

    # A different length/size also makes the file replacement visible on filesystems
    # whose mtime resolution is only one second.
    _write_vowel(source, 48000, f0=330.0)
    second_output = tmp_path / "second.wav"
    _render(lib, source, second_output)
    assert _measure_f0(second_output) == pytest.approx(TARGET_HZ, rel=0.03)
