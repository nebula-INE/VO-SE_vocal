#!/usr/bin/env python3
"""Compare simple spectral indicators for synthetic vocal WAV files.

Usage:
    VOSE_AP_NATURALNESS=0.0 <render command>  # legacy behavior
    VOSE_AP_NATURALNESS=0.5 <render command>  # halfway
    VOSE_AP_NATURALNESS=1.0 <render command>  # relaxed AP behavior
    python scripts/audio_quality_metrics.py legacy.wav halfway.wav natural.wav

The metrics are directional aids, not objective measures of vocal quality.
Listening to the same phrase remains the final comparison.
"""
import sys

import numpy as np
from scipy.io import wavfile
from scipy.ndimage import maximum_filter1d
from scipy.signal import stft


def load(path):
    sr, raw = wavfile.read(path)
    if raw.size == 0:
        raise ValueError(f"{path}: WAV contains no samples")

    if np.issubdtype(raw.dtype, np.integer):
        info = np.iinfo(raw.dtype)
        scale = float(max(abs(info.min), info.max))
        x = raw.astype(np.float64) / scale
    else:
        x = raw.astype(np.float64)

    if x.ndim > 1:
        x = x.mean(axis=1)
    if sr <= 0:
        raise ValueError(f"{path}: invalid sample rate {sr}")
    return sr, x


def metrics(path):
    sr, x = load(path)
    if not np.all(np.isfinite(x)):
        raise ValueError(f"{path}: audio contains NaN or infinity")

    nper = min(1024, len(x))
    if nper < 1:
        raise ValueError(f"{path}: WAV contains no samples")
    hop = max(1, int(sr * 0.005))
    noverlap = max(0, min(nper - 1, nper - hop))
    f, _, z = stft(x, fs=sr, nperseg=nper, noverlap=noverlap)
    power = np.abs(z) ** 2
    total_power = float(power.sum())

    frame_energy = power.sum(axis=0)
    max_energy = float(frame_energy.max()) if frame_energy.size else 0.0
    voiced = frame_energy > max_energy * 1e-4 if max_energy > 0.0 else np.zeros(
        frame_energy.shape, dtype=bool
    )

    hf_bins = f >= 8000
    hf8k = (
        float(power[hf_bins].sum() / total_power * 100.0)
        if hf_bins.any() and total_power > 0.0
        else float("nan")
    )

    flat_bins = (f >= 3000) & (f < 8000)
    if flat_bins.any() and voiced.any():
        band_power = power[flat_bins][:, voiced] + 1e-20
        flat_by_frame = np.exp(np.mean(np.log(band_power), axis=0)) / np.mean(
            band_power, axis=0
        )
        flat = float(np.median(flat_by_frame))
    else:
        flat = float("nan")

    jump_bins = (f >= 4000) & (f < 8000)
    if jump_bins.any() and len(frame_energy) > 1:
        band_energy = power[jump_bins].sum(axis=0)
        energy_db = 10.0 * np.log10(band_energy + 1e-20)
        differences = np.abs(np.diff(energy_db))
        adjacent_voiced = voiced[1:] & voiced[:-1]
        jump = (
            float(np.median(differences[adjacent_voiced]))
            if adjacent_voiced.any()
            else float("nan")
        )
    else:
        jump = float("nan")

    gap_hop = max(1, int(sr * 0.005))
    frame_count = len(x) // gap_hop
    if frame_count:
        peak_per_frame = np.abs(x[: frame_count * gap_hop]).reshape(
            frame_count, gap_hop
        ).max(axis=1)
        quiet = peak_per_frame < 1e-4
        active = maximum_filter1d(
            (~quiet).astype(np.uint8), size=41, mode="constant"
        ).astype(bool)
        gap = float(quiet[active].mean() * 100.0) if active.any() else float("nan")
    else:
        gap = float("nan")

    return {
        "hf8k_pct": hf8k,
        "flat_3_8k": flat,
        "hf_jump_db": jump,
        "gap_zero_pct": gap,
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    keys = ["hf8k_pct", "flat_3_8k", "hf_jump_db", "gap_zero_pct"]
    print(f"{'file':40s}" + "".join(f"{key:>14s}" for key in keys))
    failed = False
    for path in sys.argv[1:]:
        try:
            values = metrics(path)
            print(
                f"{path[-40:]:40s}"
                + "".join(f"{values[key]:14.4f}" for key in keys)
            )
        except (OSError, ValueError) as exc:
            failed = True
            print(f"{path}: {exc}", file=sys.stderr)
    sys.exit(1 if failed else 0)
