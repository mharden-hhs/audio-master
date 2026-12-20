"""Delivery loudness targets and reference tonal-balance curves."""
from __future__ import annotations

import numpy as np

# name: (integrated LUFS, true-peak ceiling dBTP, description)
LOUDNESS_TARGETS = {
    "streaming": (-14.0, -1.0, "Spotify / YouTube / Tidal"),
    "apple": (-16.0, -1.0, "Apple Music (Sound Check)"),
    "podcast": (-16.0, -1.0, "Podcast, stereo (Apple/Spotify spec)"),
    "podcast-mono": (-19.0, -1.0, "Podcast, mono"),
    "broadcast-eu": (-23.0, -1.0, "EBU R128 broadcast"),
    "broadcast-us": (-24.0, -2.0, "ATSC A/85 broadcast"),
    "loud": (-9.0, -1.0, "Loud modern master (club/CD style)"),
}


def resolve_target(name: str | None, content: str, n_channels: int) -> dict:
    if name is None:
        if content == "speech":
            name = "podcast" if n_channels > 1 else "podcast-mono"
        else:
            name = "streaming"
    if name not in LOUDNESS_TARGETS:
        raise ValueError(f"unknown target {name!r}; choose from {', '.join(LOUDNESS_TARGETS)}")
    lufs, ceiling, desc = LOUDNESS_TARGETS[name]
    return {"name": name, "integrated_lufs": lufs, "true_peak_dbtp": ceiling, "description": desc}


# Reference curves: 1/6-octave band power relative to the 1 kHz band (dB).
# These are approximate averages of well-balanced material, meant as a
# starting point, not a rule. Band *power* in constant-Q bands, so pink noise
# would read flat.
_CURVES = {
    "music": {10: -40, 20: -8, 40: 5, 60: 7, 100: 6, 200: 3, 500: 1, 1000: 0, 2000: -2,
              4000: -5, 8000: -9, 12000: -13, 16000: -18, 20000: -26},
    "speech": {10: -60, 20: -30, 60: -18, 100: -6, 150: -1, 250: 1, 500: 1, 1000: 0, 2000: -3,
               4000: -6, 8000: -12, 12000: -17, 16000: -24, 20000: -32},
    "live": {10: -45, 20: -12, 40: 3, 60: 5, 100: 5, 200: 3, 500: 1, 1000: 0, 2000: -2,
             4000: -5, 8000: -9, 12000: -13, 16000: -18, 20000: -26},
}

# Frequency range (Hz) over which EQ suggestions are made, per content type.
ANALYSIS_RANGE = {"music": (30, 16000), "speech": (90, 12000), "live": (40, 16000)}


def target_curve(content: str, freqs: np.ndarray) -> np.ndarray:
    pts = _CURVES[content]
    f = np.log2(np.array(list(pts.keys()), dtype=float))
    v = np.array(list(pts.values()), dtype=float)
    return np.interp(np.log2(freqs), f, v)
