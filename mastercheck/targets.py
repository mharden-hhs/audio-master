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

# Genre curves: the same idea, shaped for common styles. Approximate starting
# points drawn from typical published spectra of commercial releases, not
# fitted to a measured corpus. Each name also says which content type's
# rules (EQ range, dynamics) apply when content is "auto".
GENRE_CURVES = {
    "pop": ({10: -40, 20: -7, 40: 6, 60: 8, 100: 7, 200: 3, 500: 1, 1000: 0, 2000: -2,
             4000: -4, 8000: -7, 12000: -10, 16000: -15, 20000: -24}, "Pop: solid lows, bright top"),
    "rock": ({10: -42, 20: -10, 40: 3, 60: 5, 100: 5, 200: 3, 500: 2, 1000: 0, 2000: -1,
              4000: -4, 8000: -8, 12000: -12, 16000: -17, 20000: -26}, "Rock: forward mids"),
    "hiphop": ({10: -34, 20: -2, 40: 10, 60: 11, 100: 9, 200: 4, 500: 1, 1000: 0, 2000: -2,
                4000: -5, 8000: -8, 12000: -12, 16000: -17, 20000: -26}, "Hip-hop / R&B: heavy sub and bass"),
    "edm": ({10: -34, 20: -3, 40: 9, 60: 10, 100: 8, 200: 3, 500: 0, 1000: 0, 2000: -1,
             4000: -3, 8000: -6, 12000: -9, 16000: -13, 20000: -22}, "EDM / dance: big lows, bright top"),
    "acoustic": ({10: -48, 20: -16, 40: -2, 60: 2, 100: 3, 200: 3, 500: 1, 1000: 0, 2000: -2,
                  4000: -5, 8000: -9, 12000: -13, 16000: -18, 20000: -26}, "Acoustic / folk: light lows"),
    "jazz": ({10: -46, 20: -13, 40: 1, 60: 4, 100: 4, 200: 3, 500: 1, 1000: 0, 2000: -3,
              4000: -6, 8000: -10, 12000: -14, 16000: -19, 20000: -28}, "Jazz: warm, gentle top"),
    "classical": ({10: -50, 20: -18, 40: -4, 60: 0, 100: 2, 200: 3, 500: 2, 1000: 0, 2000: -3,
                   4000: -7, 8000: -12, 12000: -16, 16000: -21, 20000: -30}, "Classical / orchestral: natural, dark top"),
}
CURVE_NAMES = tuple(_CURVES) + tuple(GENRE_CURVES)

# Frequency range (Hz) over which EQ suggestions are made, per content type.
ANALYSIS_RANGE = {"music": (30, 16000), "speech": (90, 12000), "live": (40, 16000)}


def curve_points(name: str) -> dict:
    if name in _CURVES:
        return _CURVES[name]
    if name in GENRE_CURVES:
        return GENRE_CURVES[name][0]
    raise ValueError(f"unknown curve {name!r}; choose from {', '.join(CURVE_NAMES)}")


def target_curve(curve, freqs: np.ndarray) -> np.ndarray:
    """`curve` is a curve name or a {freq_hz: dB} mapping (e.g. from a reference track)."""
    pts = curve_points(curve) if isinstance(curve, str) else curve
    f = np.log2(np.array([float(k) for k in pts.keys()]))
    v = np.array(list(pts.values()), dtype=float)
    order = np.argsort(f)
    return np.interp(np.log2(freqs), f[order], v[order])
