"""Loudness, peaks and dynamics per ITU-R BS.1770-4 / EBU R128.

All channels get weight 1.0 (correct for mono and stereo; surround LFE
weighting is not handled).
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from ..dsp import EPS, amp_db, dot


def k_weighting_sos(fs: int) -> np.ndarray:
    """K-weighting filter for any sample rate (same design as libebur128)."""
    # Stage 1: high-shelf (head effects)
    gain, q, fc = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    k = np.tan(np.pi * fc / fs)
    vh = 10 ** (gain / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    s1 = [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
          1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    # Stage 2: RLB high-pass
    q, fc = 0.5003270373238773, 38.13547087602444
    k = np.tan(np.pi * fc / fs)
    a0 = 1 + k / q + k * k
    s2 = [1.0, -2.0, 1.0, 1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    return np.array([s1, s2])


def _lufs(z):
    return -0.691 + 10 * np.log10(np.maximum(z, EPS))


def _subblock_power(data: np.ndarray, fs: int) -> np.ndarray:
    """K-weighted mean square of each 100 ms sub-block, summed over channels."""
    sub = int(round(fs * 0.1))
    n_sub = data.shape[0] // sub
    sos = k_weighting_sos(fs)
    total = np.zeros(n_sub)
    chunk = 100  # sub-blocks per filtering chunk (10 s)
    for c in range(data.shape[1]):
        zi = np.zeros((sos.shape[0], 2))
        for j in range(0, n_sub, chunk):
            seg = data[j * sub:(j + chunk) * sub, c].astype(np.float64)
            y, zi = signal.sosfilt(sos, seg, zi=zi)
            k = min(len(seg) // sub, n_sub - j)
            total[j:j + k] += np.mean(y[: k * sub].reshape(k, sub) ** 2, axis=1)
    return total


def integrated_from_blocks(z_blocks: np.ndarray) -> float:
    if len(z_blocks) == 0:
        return float("-inf")
    loud = _lufs(z_blocks)
    gated = z_blocks[loud > -70]
    if len(gated) == 0:
        return float("-inf")
    rel = _lufs(gated.mean()) - 10
    final = z_blocks[(loud > -70) & (loud > rel)]
    return float(_lufs(final.mean())) if len(final) else float("-inf")


def loudness_range(z_short: np.ndarray) -> float:
    if len(z_short) == 0:
        return 0.0
    loud = _lufs(z_short)
    gated = z_short[loud > -70]
    if len(gated) == 0:
        return 0.0
    rel = _lufs(gated.mean()) - 20
    vals = loud[(loud > -70) & (loud > rel)]
    if len(vals) < 2:
        return 0.0
    return float(np.percentile(vals, 95) - np.percentile(vals, 10))


def true_peak(data: np.ndarray) -> float:
    """Max absolute value after 4x oversampling (BS.1770 Annex 2 style)."""
    peak = 0.0
    n = data.shape[0]
    chunk, pad = 1 << 20, 256
    for c in range(data.shape[1]):
        col = data[:, c]
        for s in range(0, n, chunk):
            a, b = max(0, s - pad), min(n, s + chunk + pad)
            up = signal.resample_poly(col[a:b].astype(np.float64), 4, 1)
            i0 = (s - a) * 4
            i1 = i0 + (min(n, s + chunk) - s) * 4
            peak = max(peak, float(np.abs(up[i0:i1]).max()))
    return max(peak, float(np.abs(data).max()))


def analyze(audio) -> dict:
    data, fs = audio.data, audio.fs
    zsub = _subblock_power(data, fs)
    z_block = np.convolve(zsub, np.ones(4) / 4, "valid") if len(zsub) >= 4 else np.array([])
    z_short = np.convolve(zsub, np.ones(30) / 30, "valid") if len(zsub) >= 30 else np.array([])

    integrated = integrated_from_blocks(z_block)
    lra = loudness_range(z_short)
    sample_peak = float(np.abs(data).max())
    tp = true_peak(data)
    rms = float(np.sqrt(sum(dot(data[:, c], data[:, c]) for c in range(data.shape[1])) / data.size))

    st_lufs = _lufs(z_short) if len(z_short) else np.array([])
    timeline = {
        "hop_s": 1.0,
        "short_term_lufs": [round(float(v), 1) for v in st_lufs[::10]],
    }
    active_st = st_lufs[st_lufs > integrated - 20] if np.isfinite(integrated) else st_lufs
    return {
        "integrated_lufs": integrated,
        "loudness_range_lu": lra,
        "momentary_max_lufs": float(_lufs(z_block).max()) if len(z_block) else float("-inf"),
        "short_term_max_lufs": float(st_lufs.max()) if len(st_lufs) else float("-inf"),
        "short_term_median_lufs": float(np.median(active_st)) if len(active_st) else float("-inf"),
        "sample_peak_dbfs": float(amp_db(sample_peak)),
        "true_peak_dbtp": float(amp_db(tp)),
        "rms_dbfs": float(amp_db(rms)),
        "crest_factor_db": float(amp_db(sample_peak) - amp_db(rms)),
        "plr_db": float(amp_db(tp) - integrated) if np.isfinite(integrated) else None,
        "timeline": timeline,
    }
