"""Acoustic feedback (howl/ring) detection.

Feedback shows up as a narrow spectral peak that
  * stands well above the surrounding spectrum (high prominence),
  * holds an almost perfectly steady pitch (no vibrato, no drift),
  * has no harmonic series around it (a sung or played note does),
  * often grows exponentially in level when it starts,
  * lasts from a few hundred ms to many seconds.

We track narrow peaks frame-to-frame across a spectrogram, score each track
on those traits, then group tracks at the same frequency into events with
notch-filter suggestions.
"""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from .. import dsp

NFFT = 4096           # at 24 kHz: 5.9 Hz bins
HOP = 1024            # 43 ms
FMIN, FMAX = 150.0, 10000.0
PROM_DB = 12.0        # min peak height above local spectrum
MAX_PEAKS_PER_FRAME = 8
MAX_GAP = 2           # frames a track may skip
MIN_DURATION_S = 0.4
MIN_SCORE = 0.55


BG_WIDTH = 31         # bins in the running-median background (~180 Hz)
BG_STRIDE = 4


def _background(db: np.ndarray) -> np.ndarray:
    """Running median across frequency: the 'typical' level around each bin,
    which narrow peaks don't pull up. Evaluated every BG_STRIDE bins and
    interpolated, since the background varies slowly."""
    half = BG_WIDTH // 2
    padded = np.pad(db, ((0, 0), (half, half)), mode="edge")
    win = sliding_window_view(padded, BG_WIDTH, axis=1)[:, ::BG_STRIDE]
    med = np.median(win, axis=-1)
    xs = np.arange(0, db.shape[1], BG_STRIDE)
    out = np.empty_like(db)
    grid = np.arange(db.shape[1])
    for i in range(db.shape[0]):
        out[i] = np.interp(grid, xs, med[i])
    return out


def _harmonic_evidence(prom, db, fi, kf, df, level):
    """True where a peak looks like one partial of a musical note.

    For each assumed harmonic number n (fundamental f/n, at least 60 Hz) we
    look for partner partials at f*(n-2)/n ... f*(n+2)/n in the same frame.
    A partner counts if it is a real peak and not far below this one in level
    (instrument partials are comparable; distortion products of a howl are
    much weaker). Two partners are needed, and for n >= 2 one of them must lie
    below f: distortion of a lone sine only adds partials above it.
    """
    nb = prom.shape[1]
    offs = np.array([-1, 0, 1])
    rows = np.arange(len(fi))
    result = np.zeros(len(fi), dtype=bool)
    for n in range(1, 9):
        ok = kf / n * df >= 60
        if not ok.any():
            break
        tol = 20.0
        count = np.zeros(len(fi), dtype=int)
        below = np.zeros(len(fi), dtype=bool)
        for m in (n - 2, n - 1, n + 1, n + 2):
            if m < 1:
                continue
            km = np.rint(kf * m / n).astype(int)
            idx = np.clip(km[:, None] + offs, 0, nb - 1)
            pp = prom[fi[:, None], idx]
            j = np.argmax(pp, axis=1)
            hit = (km + 1 < nb) & (pp[rows, j] > 10) & (db[fi, idx[rows, j]] > level - tol)
            count += hit
            if m < n:
                below |= hit
        result |= ok & (count >= 2) & ((n == 1) | below)
    return result


def _detect_peaks(x: np.ndarray, fs: int):
    df = fs / NFFT
    kmin = max(2, int(np.ceil(FMIN / df)))
    kmax = min(int(FMAX / df), NFFT // 2 - 3)
    cols = {k: [] for k in ("frame", "bin", "freq", "level", "prom", "harm")}
    for start, p in dsp.iter_stft_power(x, NFFT, HOP, batch=1024):
        db = dsp.power_db(p)
        prom = db - _background(db)
        lvl = db[:, kmin:kmax]
        c, left, right = prom[:, kmin:kmax], prom[:, kmin - 1:kmax - 1], prom[:, kmin + 1:kmax + 1]
        frame_max = lvl.max(axis=1, keepdims=True)
        cand = (c > left) & (c >= right) & (c > PROM_DB) & (lvl > -90) & (lvl > frame_max - 40)
        fi, bi = np.nonzero(cand)
        if len(fi) == 0:
            continue
        k = bi + kmin
        a, b, g = db[fi, k - 1], db[fi, k], db[fi, k + 1]
        den = a - 2 * b + g
        delta = np.where(np.abs(den) > 1e-9, 0.5 * (a - g) / np.where(den == 0, 1, den), 0.0)
        kf = k + np.clip(delta, -0.5, 0.5)
        cols["frame"].append(fi + start)
        cols["bin"].append(k)
        cols["freq"].append(kf * df)
        cols["level"].append(b)
        cols["prom"].append(c[fi, bi])
        cols["harm"].append(_harmonic_evidence(prom, db, fi, kf, df, b))
    if not cols["frame"]:
        return None
    out = {k: np.concatenate(v) for k, v in cols.items()}
    order = np.lexsort((-out["prom"], out["frame"]))
    return {k: v[order] for k, v in out.items()}


def _track(peaks):
    """Link peaks in neighbouring bins across frames into tracks."""
    frames, bins = peaks["frame"], peaks["bin"]
    by_bin: dict[int, dict] = {}
    done = []
    bounds = np.flatnonzero(np.diff(frames)) + 1
    for rows in np.split(np.arange(len(frames)), bounds):
        f = int(frames[rows[0]])
        for r in rows[:MAX_PEAKS_PER_FRAME]:
            k = int(bins[r])
            best = None
            for dk in (0, -1, 1):
                t = by_bin.get(k + dk)
                if t is not None and t["last"] != f and f - t["last"] <= MAX_GAP + 1:
                    best = (k + dk, t)
                    break
            if best:
                old_k, t = best
                del by_bin[old_k]
            else:
                t = {"rows": []}
            occupant = by_bin.get(k)
            if occupant is not None:
                done.append(occupant)
            t["rows"].append(r)
            t["last"] = f
            by_bin[k] = t
    done.extend(by_bin.values())
    return [np.array(t["rows"]) for t in done]


def _score_track(rows, peaks, hop_s, exclude):
    frames = peaks["frame"][rows]
    span = int(frames[-1] - frames[0] + 1)
    if len(rows) * hop_s < MIN_DURATION_S or len(rows) / span < 0.6:
        return None
    freqs = peaks["freq"][rows]
    fmed = float(np.median(freqs))
    if any(abs(fmed / e - 1) < 0.02 for e in exclude):
        return None
    drift = float(np.std(1200 * np.log2(freqs / fmed)))
    harm_frac = float(np.mean(peaks["harm"][rows]))
    if harm_frac >= 0.5:  # part of a note's harmonic series most of the time
        return None
    prom = float(np.mean(peaks["prom"][rows]))
    lv = peaks["level"][rows]
    n_g = min(len(rows), int(round(1.0 / hop_s)))
    growth = float(np.polyfit(frames[:n_g] * hop_s, lv[:n_g], 1)[0]) if n_g >= 3 else 0.0
    duration = span * hop_s

    score = 0.0
    score += 0.30 if drift < 3 else 0.15 if drift < 8 else 0.0
    score += 0.30 if harm_frac < 0.2 else 0.10 if harm_frac < 0.5 else 0.0
    score += 0.20 if prom > 25 else 0.12 if prom > 18 else 0.05
    score += 0.10 if growth > 15 else 0.0
    score += 0.10 if duration > 1.5 else 0.0
    if score < MIN_SCORE:
        return None
    return {
        "freq": fmed, "start": float(frames[0] * hop_s), "end": float((frames[-1] + 1) * hop_s),
        "score": score, "prom": prom, "level": float(lv.max()), "drift": drift,
        "harm_frac": harm_frac, "growth": growth,
    }


def analyze(x: np.ndarray, fs: int, duration_s: float, exclude_freqs=()) -> dict:
    """`x` is mono, ideally already downsampled to ~24 kHz."""
    hop_s = HOP / fs
    peaks = _detect_peaks(x, fs)
    if peaks is None:
        return {"detected": False, "events": [], "tracks_considered": 0}
    tracks = _track(peaks)
    scored = [s for s in (_score_track(r, peaks, hop_s, exclude_freqs) for r in tracks) if s]

    # Group tracks at (nearly) the same frequency into one event.
    scored.sort(key=lambda s: s["freq"])
    groups: list[list[dict]] = []
    for s in scored:
        if groups and s["freq"] / groups[-1][-1]["freq"] - 1 < 0.015:
            groups[-1].append(s)
        else:
            groups.append([s])

    events = []
    for g in groups:
        freq = float(np.median([s["freq"] for s in g]))
        score = max(s["score"] for s in g)
        prom = max(s["prom"] for s in g)
        occ = sorted(({"start_s": round(s["start"], 2), "end_s": round(s["end"], 2)} for s in g),
                     key=lambda o: o["start_s"])
        total = sum(o["end_s"] - o["start_s"] for o in occ)
        static = total > 0.2 * duration_s or len(occ) >= 3
        events.append({
            "freq_hz": round(freq, 1),
            "note": dsp.note_name(freq),
            "confidence": "high" if score >= 0.8 else "medium" if score >= 0.65 else "low",
            "score": round(score, 2),
            "peak_prominence_db": round(prom, 1),
            "peak_level_dbfs": round(max(s["level"] for s in g), 1),
            "pitch_drift_cents": round(min(s["drift"] for s in g), 1),
            "onset_growth_db_per_s": round(max(s["growth"] for s in g), 1),
            "total_time_s": round(total, 2),
            "occurrences": occ,
            "recommendation": {
                "type": "notch" if static else "dynamic_notch",
                "freq_hz": round(freq, 1),
                "q": 16.0 if prom < 25 else 24.0,
                # Narrow cuts cost little musically; a brief dynamic notch can go deeper than a
                # permanent one. Leave ~6 dB so the frequency isn't hollowed out.
                "gain_db": -round(float(np.clip(prom - 6, 6, 24 if static else 36)), 1),
                "note": ("Feedback occurs often or for long stretches: use a static notch."
                         if static else
                         "Feedback is brief: use a dynamic notch, or automate/spectral-repair the listed times."),
            },
        })
    events.sort(key=lambda e: -e["score"])
    events = events[:8]
    return {
        "detected": any(e["confidence"] in ("high", "medium") for e in events),
        "events": events,
        "tracks_considered": len(tracks),
    }
