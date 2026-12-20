"""Rough speech-vs-music guess. Used only when the user doesn't say; the
report always shows it so it can be overridden with --content."""
from __future__ import annotations

import numpy as np

from .. import dsp


def classify(mono, fs, freqs, psd) -> dict:
    rdb = dsp.frame_rms_db(mono, fs, 0.05)
    act = rdb[rdb > -100]
    if len(act) < 40:
        return {"label": "music", "confidence": "low", "features": {}}
    p95 = np.percentile(act, 95)
    pause_ratio = float(np.mean(act < p95 - 25))

    env = 10 ** (dsp.frame_rms_db(mono, fs, 0.01) / 20)
    env = (env - env.mean()) * np.hanning(len(env))
    spec = np.abs(np.fft.rfft(env)) ** 2
    f = np.fft.rfftfreq(len(env), 0.01)
    denom = spec[(f >= 0.5) & (f <= 30)].sum()
    syllabic = float(spec[(f >= 2) & (f <= 8)].sum() / denom) if denom > 0 else 0.0

    total = dsp.band_power(freqs, psd, 20, fs / 2) + 1e-20
    low_db = float(dsp.power_db(dsp.band_power(freqs, psd, 20, 100) / total))

    votes = [pause_ratio > 0.1, syllabic > 0.35, low_db < -15]
    n = sum(votes)
    label = "speech" if n >= 2 else "music"
    return {
        "label": label,
        "confidence": "medium" if n in (0, 3) else "low",
        "features": {"pause_ratio": round(pause_ratio, 3),
                     "syllabic_modulation": round(syllabic, 3),
                     "low_end_rel_db": round(low_db, 1)},
    }
