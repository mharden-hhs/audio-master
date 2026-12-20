"""Noise and damage: DC offset, clipping, mains hum, rumble, noise floor, edge silence."""
from __future__ import annotations

import numpy as np

from .. import dsp


def dc_offset(audio) -> dict:
    means = audio.data.mean(axis=0, dtype=np.float64)
    worst = float(np.abs(means).max())
    return {
        "per_channel": [round(float(m), 6) for m in means],
        "worst_dbfs": round(float(dsp.amp_db(worst)), 1),
        "detected": worst > 0.003,  # -50 dBFS; asymmetric music alone can reach -60
    }


# Clipped samples sit exactly at the clip level. Allow only rounding error:
# a 0.1% tolerance also matches the gently rounded crests of loud bass notes,
# which every limited master has plenty of.
FLAT_TOLERANCE = 1 - 1e-5


def clipping(audio) -> dict:
    events = clipped = 0
    peak_all = 0.0
    for c in range(audio.n_channels):
        col = audio.data[:, c]
        peak = float(max(np.abs(col[i:i + dsp.CHUNK]).max() for i in range(0, len(col), dsp.CHUNK)))
        peak_all = max(peak_all, peak)
        if peak < 0.05:
            continue
        thr = peak * FLAT_TOLERANCE
        carry = 0  # length of a flat run continuing from the previous chunk
        for i in range(0, len(col), dsp.CHUNK):
            mask = (np.abs(col[i:i + dsp.CHUNK]) >= thr).astype(np.int8)
            d = np.diff(np.concatenate(([0], mask, [0])))
            starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
            lengths = ends - starts
            if carry and len(starts) and starts[0] == 0:
                lengths[0] += carry
            elif carry >= 3:
                events += 1
                clipped += carry
            carry = 0
            if len(ends) and ends[-1] == len(mask):  # run reaches the chunk edge
                carry, lengths = int(lengths[-1]), lengths[:-1]
            runs = lengths[lengths >= 3]  # 3+ consecutive samples flat at the peak
            events += len(runs)
            clipped += int(runs.sum())
        if carry >= 3:
            events += 1
            clipped += carry
    minutes = audio.duration / 60
    per_min = events / minutes if minutes > 0 else 0.0
    frac = clipped / (audio.n_samples * audio.n_channels)
    if events == 0:
        severity = "none"
    elif per_min > 30 or frac > 1e-3:
        severity = "severe"
    elif per_min > 3 or frac > 1e-4:
        severity = "moderate"
    else:
        severity = "light"
    return {
        "detected": events > 0,
        "severity": severity,
        "events": events,
        "events_per_minute": round(per_min, 2),
        "clipped_sample_fraction": frac,
        "peak_dbfs": round(float(dsp.amp_db(peak_all)), 2),
        "below_full_scale": events > 0 and peak_all < 0.9,
    }


def _prominence(freqs, pdb, f):
    df = freqs[1] - freqs[0]
    i = int(round(f / df))
    w = max(1, int(round(1.5 / df)))
    peak = pdb[max(0, i - w): i + w + 1].max()
    lo = (freqs >= f - 15) & (freqs <= f - 4)
    hi = (freqs >= f + 4) & (freqs <= f + 15)
    bg = np.median(pdb[lo | hi])
    return float(peak - bg)


def _family(freqs, pdb, fs, f0):
    harmonics = []
    for k in range(1, 13):
        fk = k * f0
        if fk > min(fs / 2 - 20, freqs[-1] - 20, 1000):
            break
        harmonics.append({"freq_hz": round(fk, 2), "prominence_db": round(_prominence(freqs, pdb, fk), 1)})
    strong = [h for h in harmonics if h["prominence_db"] >= 6]
    return harmonics, strong, sum(min(h["prominence_db"], 30) for h in strong)


# Fundamentals that are not mains frequencies. Music with an exactly repeating
# beat (quantized loops) has spectral lines everywhere at multiples of the beat
# rate; real hum must stand out from these control families too.
_CONTROLS = (47.3, 53.7, 56.6, 63.4, 66.9)


def _hum(freqs, psd, fs) -> dict:
    df = freqs[1] - freqs[0]
    if df > 2.0:
        return {"detected": False, "note": "recording too short to resolve mains hum"}
    pdb = dsp.power_db(psd)
    best = None
    for f0 in (50.0, 60.0):
        harmonics, strong, score = _family(freqs, pdb, fs, f0)
        if best is None or score > best["score"]:
            best = {"fundamental_hz": f0, "harmonics": harmonics, "strong": strong, "score": score}
    control = max(_family(freqs, pdb, fs, f0)[2] for f0 in _CONTROLS)
    low_strong = [h for h in best["strong"] if h["freq_hz"] <= 3 * best["fundamental_hz"]]
    detected = (len(best["strong"]) >= 2 and bool(low_strong)
                and best["score"] > 2 * control + 6)
    out = {"detected": detected, "fundamental_hz": best["fundamental_hz"],
           "harmonics": best["harmonics"], "score": round(best["score"], 1),
           "control_score": round(control, 1)}
    if detected:
        out["strongest_prominence_db"] = max(h["prominence_db"] for h in best["strong"])
        out["harmonic_count"] = int(round(max(h["freq_hz"] for h in best["strong"]) / best["fundamental_hz"]))
        out["harmonic_freqs"] = [h["freq_hz"] for h in best["strong"]]
    return out


def hum(freqs, psd, fs, quiet=None) -> dict:
    best = _hum(freqs, psd, fs)
    best["found_in"] = "whole recording"
    if quiet is not None and best.get("note") is None:
        q = _hum(freqs[: len(quiet)], quiet, fs)
        if q["detected"] and (not best["detected"] or
                              q["strongest_prominence_db"] > best["strongest_prominence_db"]):
            best, best["found_in"] = q, "quiet passages"
    return best


def rumble(freqs, psd, fs, content) -> dict:
    total = dsp.band_power(freqs, psd, 20, fs / 2) + 1e-20
    rel = lambda lo, hi: float(dsp.power_db(dsp.band_power(freqs, psd, lo, hi) / total))
    sub20, r20_40, r20_70 = rel(1, 20), rel(20, 40), rel(20, 70)
    # Thresholds sit ~6 dB above what well-balanced reference material measures.
    subsonic = sub20 > -22
    hpf = None
    reason = None
    if content == "speech":
        hpf = 80
        reason = ("Standard for voice: removes handling noise, plosive thumps and room rumble."
                  + (" Low-frequency energy below 70 Hz is high." if r20_70 > -19 else ""))
        detected = r20_70 > -19 or subsonic
    elif content == "live" and (r20_40 > -8 or subsonic):
        hpf = 35
        reason = "Stage/room rumble below 40 Hz is eating headroom."
        detected = True
    elif subsonic:
        hpf = 20
        reason = "Sub-sonic energy below 20 Hz is inaudible but uses headroom and limiter range."
        detected = True
    else:
        detected = False
    return {
        "subsonic_rel_db": round(sub20, 1),
        "band_20_40_rel_db": round(r20_40, 1),
        "band_20_70_rel_db": round(r20_70, 1),
        "detected": detected,
        "suggested_hpf_hz": hpf,
        "reason": reason,
    }


def noise_floor(mono, fs, content) -> dict:
    win = 0.05
    rdb = dsp.frame_rms_db(mono, fs, win)
    active = rdb > -100
    if active.sum() < 20:
        return {"estimated": False}
    vals = rdb[active]
    floor = float(np.percentile(vals, 5))
    sig = float(np.percentile(vals, 95))
    snr = sig - floor

    # Is the floor real background noise? Look for >=0.5 s stretches near it.
    near = (rdb <= floor + 4) & active
    d = np.diff(np.concatenate(([0], near.astype(np.int8), [0])))
    runs = np.flatnonzero(d == -1) - np.flatnonzero(d == 1)
    has_gaps = bool(len(runs) and runs.max() * win >= 0.5)

    # Spectral character of the quietest frames
    n = int(round(win * fs))
    idx = np.flatnonzero(near)[:300]
    character = None
    if len(idx) >= 5 and n >= 256:
        segs = np.stack([mono[i * n:(i + 1) * n] for i in idx if (i + 1) * n <= len(mono)])
        spec = np.mean(np.abs(np.fft.rfft(segs * np.hanning(n), axis=1)) ** 2, axis=0)
        f = np.fft.rfftfreq(n, 1 / fs)
        low = spec[(f >= 100) & (f < 1000)].mean()
        high_band = (f >= 4000) & (f < min(12000, fs / 2))
        if high_band.any() and low > 0:
            tilt = float(dsp.power_db(spec[high_band].mean() / low))
            character = ("hiss (high-frequency)" if tilt > -6 else
                         "broadband" if tilt > -18 else "low-frequency (HVAC, traffic, rumble)")

    recommend = None
    if has_gaps and floor > -75 and snr >= 12:  # closer than that, the 'floor' is the signal
        threshold = 40 if content == "speech" else 30
        if snr < threshold:
            if snr >= threshold - 5:
                strength, reduction = "light", 6
            elif snr >= threshold - 15:
                strength, reduction = "moderate", 10
            else:
                strength, reduction = "strong", 12
            recommend = {"strength": strength, "reduction_db": reduction}
    return {
        "estimated": True,
        "noise_floor_dbfs": round(floor, 1),
        "signal_level_dbfs": round(sig, 1),
        "snr_db": round(snr, 1),
        "has_quiet_gaps": has_gaps,
        "character": character,
        "recommend_reduction": recommend,
        "confidence": "medium" if (has_gaps and content == "speech") else "low",
    }


def edge_silence(mono, fs) -> dict:
    rdb = dsp.frame_rms_db(mono, fs, 0.05)
    loud = np.flatnonzero(rdb > -60)
    if len(loud) == 0:
        return {"leading_s": round(len(mono) / fs, 2), "trailing_s": 0.0, "all_silent": True}
    lead = loud[0] * 0.05
    trail = (len(rdb) - 1 - loud[-1]) * 0.05
    return {"leading_s": round(lead, 2), "trailing_s": round(trail, 2), "all_silent": False}


def analyze(audio, mono, freqs, psd, content, quiet=None) -> dict:
    return {
        "dc_offset": dc_offset(audio),
        "clipping": clipping(audio),
        "hum": hum(freqs, psd, audio.fs, quiet),
        "rumble": rumble(freqs, psd, audio.fs, content),
        "noise_floor": noise_floor(mono, audio.fs, content),
        "edge_silence": edge_silence(mono, audio.fs),
    }
