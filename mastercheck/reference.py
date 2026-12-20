"""Reference-track matching: measure a finished track you like and use it as the
target for tonal balance and loudness, and compare dynamics and stereo width."""
from __future__ import annotations

import os

import numpy as np
from scipy import ndimage

from . import dsp
from .analyzers import loudness, stereo
from .audio import Audio, load

FRACTION = 6
CONTENT_FLOOR_DB = -45.0   # bands this far below 1 kHz count as "no content" (e.g. MP3 low-pass)


def profile(audio: Audio | str, name: str | None = None) -> dict:
    """Measure a reference track: 1/6-octave tonal balance, loudness, dynamics, width."""
    if isinstance(audio, (str, os.PathLike)):
        audio = load(str(audio))
    name = name or (os.path.basename(audio.path) if audio.path else "reference")
    psd = None
    for c in range(audio.n_channels):
        freqs, p = dsp.ltas(audio.data[:, c], audio.fs)
        psd = p if psd is None else psd + p
    psd /= audio.n_channels
    fmax = min(20000.0, audio.fs * 0.45)
    centers = dsp.fractional_octave_centers(FRACTION, 25, fmax)
    meas = dsp.power_db(dsp.band_powers(freqs, psd, centers, FRACTION))
    if not np.isfinite(meas).all() or meas.max() < -150:
        raise ValueError(f"{name}: the reference is silent or too short to measure")
    # A reference is one finished mix: smooth out its individual notes.
    meas = ndimage.uniform_filter1d(meas, 3, mode="nearest")
    rel = meas - float(np.interp(np.log2(1000), np.log2(centers), meas))
    has = np.flatnonzero(rel > CONTENT_FLOOR_DB)
    lo, hi = float(centers[has[0]]), float(centers[has[-1]])

    L = loudness.analyze(audio)
    st = stereo.analyze(audio)
    return {
        "name": name,
        "duration_s": round(audio.duration, 2),
        "sample_rate": audio.fs,
        "channels": audio.n_channels,
        "loudness": {k: L[k] for k in ("integrated_lufs", "loudness_range_lu", "true_peak_dbtp",
                                       "plr_db", "crest_factor_db", "short_term_max_lufs")},
        "stereo": {k: st.get(k) for k in ("correlation", "side_to_mid_db", "low_end_side_db", "dual_mono")},
        "spectrum": {"freq_hz": [round(float(c), 1) for c in centers],
                     "level_db": [round(float(v), 2) for v in rel]},
        "range_hz": [round(lo, 1), round(hi, 1)],
    }


def curve(prof: dict) -> dict:
    """The reference's tonal balance as a {freq_hz: dB} curve for the EQ analyzer."""
    sp = prof["spectrum"]
    return dict(zip(sp["freq_hz"], sp["level_db"]))


def target(prof: dict, ceiling_dbtp: float = -1.0) -> dict:
    """A loudness target that matches the reference's integrated loudness."""
    return {"name": "reference", "integrated_lufs": round(prof["loudness"]["integrated_lufs"], 1),
            "true_peak_dbtp": ceiling_dbtp, "description": f"match {prof['name']}"}


def _d(a, b):
    return None if a is None or b is None else round(a - b, 1)


def compare(report: dict, prof: dict) -> dict:
    """Your recording vs the reference: differences and plain-language notes."""
    L, RL = report["loudness"], prof["loudness"]
    st, rst = report["stereo"], prof["stereo"]
    out = {
        "name": prof["name"],
        "profile": prof,
        "loudness_diff_lu": _d(L["integrated_lufs"], RL["integrated_lufs"]),
        "plr_diff_db": _d(L["plr_db"], RL["plr_db"]),
        "lra_diff_lu": _d(L["loudness_range_lu"], RL["loudness_range_lu"]),
        "width_diff_db": _d(st.get("side_to_mid_db"), rst.get("side_to_mid_db")),
        "notes": [],
    }
    eq = report["eq"]
    if eq.get("measured") and eq.get("balance_error_db") is not None:
        out["tonal_difference_db"] = eq["balance_error_db"]
    notes = out["notes"]
    plr = out["plr_diff_db"]
    if plr is not None and plr > 3:
        notes.append(f"Your recording is more dynamic than {prof['name']} (peak-to-loudness {L['plr_db']:.1f} "
                     f"vs {RL['plr_db']:.1f} dB). Matching its loudness takes about {plr:.0f} dB more peak "
                     "reduction; split it between bus compression and the limiter rather than limiting it all.")
    elif plr is not None and plr < -3:
        notes.append(f"Your recording is already more compressed than {prof['name']} (peak-to-loudness "
                     f"{L['plr_db']:.1f} vs {RL['plr_db']:.1f} dB). Don't add more compression to match it.")
    lra = out["lra_diff_lu"]
    if lra is not None and abs(lra) > 4:
        more = "more" if lra > 0 else "less"
        notes.append(f"Loudness range is {abs(lra):.0f} LU {more} than {prof['name']}'s "
                     f"({L['loudness_range_lu']:.1f} vs {RL['loudness_range_lu']:.1f} LU)"
                     + ("." if lra <= 0 else
                        "; riding the gain between sections (a leveler) would bring it closer." if plr is not None and plr < -3
                        else "; a leveler or gentle compression would bring it closer."))
    w = out["width_diff_db"]
    if w is not None and not st.get("dual_mono") and not rst.get("dual_mono") and abs(w) > 4:
        if w < 0:
            notes.append(f"Your recording is narrower than {prof['name']} (side/mid {st['side_to_mid_db']} vs "
                         f"{rst['side_to_mid_db']} dB). Widen in the mix, or gently with a mid/side EQ on "
                         "the upper mids; keep the low end mono.")
        else:
            notes.append(f"Your recording is wider than {prof['name']} (side/mid {st['side_to_mid_db']} vs "
                         f"{rst['side_to_mid_db']} dB). Check that it holds up in mono.")
    if RL["integrated_lufs"] > -10:
        notes.append(f"{prof['name']} is very loud ({RL['integrated_lufs']:.1f} LUFS). Streaming services "
                     "turn tracks this loud down, so matching it mostly costs dynamics; consider the "
                     "streaming target instead.")
    lo, hi = prof["range_hz"]
    if hi < 15000:
        notes.append(f"{prof['name']} has little content above {hi:.0f} Hz (a lossy file, or a dark mix). "
                     "EQ matching stops there; use a lossless copy if you have one.")
    return out
