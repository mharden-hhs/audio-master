"""Tonal balance: compare the long-term spectrum with a reference curve and fit
a small set of parametric EQ bands that move it part-way toward the reference."""
from __future__ import annotations

import numpy as np
from scipy import ndimage

from .. import dsp
from ..targets import ANALYSIS_RANGE, target_curve

FRACTION = 6          # 1/6-octave analysis bands
STRENGTH = 0.75       # correct 75% of the measured deviation
MAX_BANDS = 6
MIN_GAIN = 1.5        # don't bother with corrections smaller than this (dB)
MAX_BOOST, MAX_CUT = 4.0, -6.0
SMOOTH_BANDS = 5      # ~5/6 octave: tonal balance is broad, ignore note-by-note ripple
MAX_BOOST_Q = 1.4     # boosts at least an octave wide; only cuts may be narrow

ZONES = [
    ("low end", 40, 120, "boomy / heavy low end", "thin / lacking low end"),
    ("mud", 200, 500, "muddy / thick low-mids", None),
    ("boxiness", 500, 1000, "boxy / honky", None),
    ("harshness", 2000, 5000, "harsh / aggressive upper mids", "dull / lacking presence"),
    ("sibilance", 5000, 9000, "bright / sibilant", None),
    ("air", 10000, 16000, "brittle top end", "lacking air / sparkle"),
]


def _fit(desired, centers, usable, fs):
    resid = desired.copy()
    blocked = ~usable
    idxs = np.flatnonzero(usable)
    first, last = idxs[0], idxs[-1]
    bands = []
    for _ in range(MAX_BANDS):
        r = np.where(blocked, 0.0, resid)
        i = int(np.argmax(np.abs(r)))
        g = float(r[i])
        if abs(g) < MIN_GAIN:
            break
        sign, half = np.sign(g), abs(g) / 2
        lo = i
        while lo - 1 >= first and sign * resid[lo - 1] > half:
            lo -= 1
        hi = i
        while hi + 1 <= last and sign * resid[hi + 1] > half:
            hi += 1
        gain = float(np.clip(g, MAX_CUT, MAX_BOOST))
        if lo == first and centers[i] < 150:
            kind, f0, q = "lowshelf", centers[hi], 0.707
        elif hi == last and centers[i] > 6000:
            kind, f0, q = "highshelf", centers[lo], 0.707
        else:
            bw = max((hi - lo + 1) / FRACTION, 1 / 3)
            kind, f0 = "peak", centers[i]
            q = float(np.clip(np.sqrt(2 ** bw) / (2 ** bw - 1), 0.4, 4.0 if gain < 0 else MAX_BOOST_Q))
        resid -= dsp.biquad_response_db(kind, f0, gain, q, fs, centers)
        blocked[lo:hi + 1] = True
        bands.append({"type": kind, "freq_hz": float(f0), "gain_db": gain, "q": q})
    return bands


def _round_band(b):
    return {"type": b["type"], "freq_hz": float(f"{b['freq_hz']:.3g}"),
            "gain_db": round(b["gain_db"] * 2) / 2, "q": round(b["q"], 2)}


def sibilance(x24, fs24) -> dict:
    """Ratio of 5-9 kHz energy to the whole voice band, frame by frame."""
    if fs24 < 20000:
        return {"measured": False}
    nfft, hop = 512, 256
    f = np.fft.rfftfreq(nfft, 1 / fs24)
    sib_b = (f >= 5000) & (f < 9000)
    tot_b = (f >= 100) & (f < 10000)
    hf_b = np.flatnonzero((f >= 4000) & (f < 10000))
    ratios, totals, peaks = [], [], []
    for _, p in dsp.iter_stft_power(x24, nfft, hop, batch=4096):
        totals.append(p[:, tot_b].sum(axis=1))
        ratios.append(p[:, sib_b].sum(axis=1) / (totals[-1] + 1e-20))
        peaks.append(f[hf_b][np.argmax(p[:, hf_b], axis=1)])
    tot = dsp.power_db(np.concatenate(totals))
    ratio = dsp.power_db(np.concatenate(ratios))
    pk = np.concatenate(peaks)
    act = tot > tot.max() - 40
    if act.sum() < 50:
        return {"measured": False}
    r = ratio[act]
    p99 = np.percentile(r, 99)
    excess = float(p99 - np.median(r))
    top = pk[act][r >= p99]
    return {
        "measured": True,
        "burst_excess_db": round(excess, 1),
        "typical_freq_hz": float(f"{np.median(top):.3g}") if len(top) else None,
        "detected": excess > 12,
    }


def _remove_tones(freqs, psd, tones):
    """Replace narrow regions around `tones` with the surrounding level."""
    psd = psd.copy()
    for f in tones:
        w = max(3.0, f * 0.02)
        inner = (freqs > f - w) & (freqs < f + w)
        ring = ((freqs > f - 4 * w) & (freqs <= f - w)) | ((freqs >= f + w) & (freqs < f + 4 * w))
        if inner.any() and ring.any():
            psd[inner] = np.median(psd[ring])
    return psd


def analyze(freqs, psd, fs, content, x24=None, fs24=None, exclude_freqs=(),
            curve=None, curve_label=None, curve_range=None) -> dict:
    """`curve` (a curve name or a {freq_hz: dB} mapping) replaces the content
    type's reference curve; `curve_range` limits the EQ to where it has content."""
    psd = _remove_tones(freqs, psd, exclude_freqs)
    fmax = min(20000.0, fs * 0.45)
    centers = dsp.fractional_octave_centers(FRACTION, 25, fmax)
    meas = dsp.power_db(dsp.band_powers(freqs, psd, centers, FRACTION))
    if not np.isfinite(meas).all() or meas.max() < -150:
        return {"measured": False}
    label = curve_label or (curve if isinstance(curve, str) else content)
    tgt = target_curve(curve if curve is not None else content, centers)
    lo, hi = ANALYSIS_RANGE[content]
    if curve_range:
        lo, hi = max(lo, curve_range[0]), min(hi, curve_range[1])
    in_range = (centers >= lo) & (centers <= min(hi, fmax))
    ref = (centers >= 200) & (centers <= 5000)
    offset = float(np.mean(meas[ref] - tgt[ref]))
    rel = meas - offset
    dev = ndimage.uniform_filter1d(rel - tgt, SMOOTH_BANDS, mode="nearest")

    # Don't try to boost bands the source simply doesn't contain.
    usable = in_range.copy()
    notes = []
    idx = np.flatnonzero(in_range)
    j = idx[-1]
    while j > idx[0] and dev[j] < -15:
        usable[j] = False
        j -= 1
    if j < idx[-1]:
        notes.append(f"Little content above ~{centers[j]:.0f} Hz (band-limited source, e.g. "
                     "low-bitrate or phone/lavalier mic). Boosting there only raises noise.")
    j = idx[0]
    while j < idx[-1] and dev[j] < -15:
        usable[j] = False
        j += 1
    if j > idx[0] and content != "speech":
        notes.append(f"Little content below ~{centers[j]:.0f} Hz.")

    desired = np.where(usable, -STRENGTH * dev, 0.0)
    bands = _fit(desired, centers, usable, fs) if usable.any() else []
    curve = np.zeros_like(centers)
    for b in bands:
        curve += dsp.biquad_response_db(b["type"], b["freq_hz"], b["gain_db"], b["q"], fs, centers)

    zones = []
    for name, zlo, zhi, too_much, too_little in ZONES:
        m = (centers >= zlo) & (centers < zhi) & usable
        if not m.any():
            continue
        d = float(dev[m].mean())
        if d > 3:
            zones.append({"zone": name, "deviation_db": round(d, 1), "verdict": too_much})
        elif d < -4 and too_little:
            zones.append({"zone": name, "deviation_db": round(d, 1), "verdict": too_little})

    out = {
        "measured": True,
        "reference_curve": label,
        "balance_error_db": round(float(np.sqrt(np.mean(dev[usable] ** 2))), 1) if usable.any() else None,
        "bands": [_round_band(b) for b in bands],
        "zones": zones,
        "notes": notes,
        "spectrum": {
            "freq_hz": [round(float(c), 1) for c in centers],
            "measured_db": [round(float(v), 1) for v in rel],
            "reference_db": [round(float(v), 1) for v in tgt],
            "eq_curve_db": [round(float(v), 2) for v in curve],
        },
    }
    if x24 is not None:
        out["sibilance"] = sibilance(x24, fs24)
    return out
