"""Audio processors, one per chain step `processor` name.

Each processor is `fn(x, fs, params, ctx) -> y` where x and y are float32
arrays of shape (n_samples, n_channels). `ctx` carries state between steps
(currently the time offset introduced by trimming, so steps that act at
specific times still line up).
"""
from __future__ import annotations

import re

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import ndimage, signal

from . import dsp
from .analyzers import loudness
from .analyzers.noise import FLAT_TOLERANCE

PROCESSORS: dict = {}


def processor(name):
    def wrap(fn):
        PROCESSORS[name] = fn
        return fn
    return wrap


# --- helpers ------------------------------------------------------------------

def _per_channel(x, fn):
    y = np.empty_like(x, dtype=np.float32)
    for c in range(x.shape[1]):
        y[:, c] = fn(x[:, c].astype(np.float64), c)
    return y


def _sosfilt(sos, x):
    return _per_channel(x, lambda col, c: signal.sosfilt(sos, col))


def _biquad_sos(kind, f0, gain_db, q, fs):
    b, a = dsp.biquad(kind, f0, gain_db, q, fs)
    return np.concatenate([b, a])[None, :]


def _ramp(n):
    """Raised-cosine ramp from 0 to 1 over n samples."""
    return 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n)) if n > 0 else np.zeros(0)


def _block_power(x, block):
    """Mean power per block, averaged over channels."""
    nb = -(-len(x) // block)
    out = np.zeros(nb)
    for c in range(x.shape[1]):
        col = x[:, c].astype(np.float64)
        col = np.pad(col, (0, nb * block - len(col)))
        out += (col.reshape(nb, block) ** 2).mean(axis=1)
    return out / x.shape[1]


def _to_samples(g_blocks, block, n):
    centers = (np.arange(len(g_blocks)) + 0.5) * block
    return np.interp(np.arange(n), centers, g_blocks).astype(np.float32)


def _smooth_gr(gr_db, attack_blocks, release_blocks):
    """Attack/release smoothing of a gain-reduction curve (dB, positive = cut)."""
    a_att = np.exp(-1.0 / max(attack_blocks, 1e-9))
    a_rel = np.exp(-1.0 / max(release_blocks, 1e-9))
    out = np.empty_like(gr_db)
    prev = 0.0
    for i, g in enumerate(gr_db.tolist()):
        a = a_att if g > prev else a_rel
        prev = a * prev + (1 - a) * g
        out[i] = prev
    return out


def _number(v, default=None):
    """Numbers from params that may be written as text ('3-6', 'about -20')."""
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        rng = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", v)
        if rng:  # a range such as "3-6": use the middle
            return (float(rng.group(1)) + float(rng.group(2))) / 2
        m = re.search(r"-?\d+(?:\.\d+)?", v)
        if m:
            return float(m.group())
    return default


# --- edits and utilities --------------------------------------------------------

@processor("edit")
def trim(x, fs, p, ctx):
    a = int(round(p.get("trim_start_s", 0) * fs))
    b = x.shape[0] - int(round(p.get("trim_end_s", 0) * fs))
    if b - a < 0.1 * fs:
        return x
    y = x[a:b].copy()
    ctx["time_offset_s"] = ctx.get("time_offset_s", 0.0) + a / fs
    fi = min(len(y) // 4, int(p.get("fade_in_ms", 0) * fs / 1000))
    fo = min(len(y) // 4, int(p.get("fade_out_ms", 0) * fs / 1000))
    if fi:
        y[:fi] *= _ramp(fi)[:, None]
    if fo:
        y[len(y) - fo:] *= _ramp(fo)[::-1, None]
    return y


@processor("utility")
def utility(x, fs, p, ctx):
    y = x.astype(np.float32, copy=True)
    if "channel" in p and x.shape[1] >= 2:
        y[:, 1 if p["channel"] == "right" else 0] *= -1
    if "pan_correction_db" in p and x.shape[1] >= 2:
        c = float(p["pan_correction_db"])
        y[:, 0] *= 10 ** (c / 40)
        y[:, 1] *= 10 ** (-c / 40)
    if "gain_db" in p:
        y *= 10 ** (float(p["gain_db"]) / 20)
    return y


@processor("dc_filter")
def dc_filter(x, fs, p, ctx):
    return _sosfilt(signal.butter(2, 5.0, "high", fs=fs, output="sos"), x)


@processor("filter")
def highpass(x, fs, p, ctx):
    order = max(1, int(round(p.get("slope_db_per_oct", 12) / 6)))
    kind = "low" if p.get("type") == "lowpass" else "high"
    return _sosfilt(signal.butter(order, p["freq_hz"], kind, fs=fs, output="sos"), x)


@processor("dehum")
def dehum(x, fs, p, ctx):
    f0, q = float(p["fundamental_hz"]), float(p.get("q", 30))
    rows = []
    for k in range(1, int(p.get("harmonics", 4)) + 1):
        if k * f0 >= 0.45 * fs:
            break
        b, a = signal.iirnotch(k * f0, q, fs)
        rows.append(np.concatenate([b, a]))
    return _sosfilt(np.array(rows), x) if rows else x


# --- EQ and feedback notches --------------------------------------------------

def _occurrence_env(occurrences, n, fs, offset, pre=0.3, post=0.5, ramp=0.05):
    env = np.zeros(n, dtype=np.float32)
    for o in occurrences:
        a = max(0, int((o["start_s"] - offset - pre) * fs))
        b = min(n, int((o["end_s"] - offset + post) * fs))
        if b > a:
            env[a:b] = 1.0
    r = max(1, int(ramp * fs))
    return ndimage.uniform_filter1d(env, r) if env.any() else env


@processor("eq")
def eq(x, fs, p, ctx):
    static, dynamic = [], []
    for b in p.get("bands", []):
        kind = b.get("type", "peak")
        if b["freq_hz"] >= 0.49 * fs:
            continue
        biq = "peak" if kind in ("notch", "dynamic_notch") else kind
        sos = _biquad_sos(biq, b["freq_hz"], b["gain_db"], b.get("q", 1.0), fs)
        if kind == "dynamic_notch" and b.get("occurrences"):
            dynamic.append((sos, b["occurrences"]))
        else:
            static.append(sos)
    y = _sosfilt(np.vstack(static), x) if static else x.astype(np.float32)
    for sos, occ in dynamic:
        env = _occurrence_env(occ, len(y), fs, ctx.get("time_offset_s", 0.0))
        if env.any():
            y = y + env[:, None] * (_sosfilt(sos, y) - y)
    return y


# --- repair ---------------------------------------------------------------------

DECLIP_DAMPING = 0.7  # fraction of the slope-predicted overshoot to restore


@processor("declip")
def declip(x, fs, p, ctx):
    """Rebuild each flat-topped run with a cubic Hermite curve that leaves the
    clip level with the waveform's own slope going in and comes back with its
    slope coming out.

    Splines fitted through nearby samples look better on paper but extrapolate
    wildly across long runs in dense, broadband material and can make it
    worse than the clipping. The slope-matched curve's overshoot is bounded by
    those slopes, and is damped further and capped at +6 dB, so on material
    where the true peak can't be known it falls back to roughly doing nothing.
    """
    y = x.astype(np.float32, copy=True)
    k = 2  # slope measured over 2 samples
    for c in range(y.shape[1]):
        col = y[:, c]
        peak = float(np.abs(col).max())
        if peak < 0.05:
            continue
        mask = np.abs(col) >= peak * FLAT_TOLERANCE
        d = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
        starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
        n = len(col)
        src = col.astype(np.float64)
        for s, e in zip(starts, ends):
            length = e - s
            if length < 2 or s - k - 1 < 0 or e + k >= n or mask[s - k - 1:s].any() or mask[e:e + k + 1].any():
                continue
            sign = np.sign(src[s])
            level = abs(src[s])
            m_in = max(0.0, (src[s - 1] - src[s - 1 - k]) / k * sign)    # rising into the clip
            m_out = min(0.0, (src[e + k] - src[e]) / k * sign)           # falling out of it
            span = length + 1
            t = np.arange(1, length + 1) / span
            rise = DECLIP_DAMPING * span * ((t ** 3 - 2 * t ** 2 + t) * m_in + (t ** 3 - t ** 2) * m_out)
            col[s:e] = sign * (level + np.clip(rise, 0, level))  # at most +6 dB over the clip level
    return y


def _frames(col, nfft, hop):
    xp = np.pad(col, (nfft, 2 * nfft))
    return xp, sliding_window_view(xp, nfft)[::hop]


@processor("denoise")
def denoise(x, fs, p, ctx):
    """Spectral subtraction against a noise profile learned from the quietest
    10% of frames, with a gain floor set by `reduction_db` and time/frequency
    smoothing of the gain to keep 'musical noise' down."""
    floor = 10 ** (-float(p.get("reduction_db", 10)) / 20)
    nfft = 2048 if fs <= 48000 else 4096
    hop = nfft // 4
    win = np.sqrt(signal.windows.hann(nfft, sym=False))

    # Pick the quietest frames from the downmix, then learn each channel's profile there.
    _, mono_frames = _frames(x.mean(axis=1, dtype=np.float32), nfft, hop)
    energy = np.concatenate([(mono_frames[s:s + 4096] ** 2).sum(axis=1)
                             for s in range(0, len(mono_frames), 4096)])
    live = np.flatnonzero(energy > 1e-12)
    if len(live) < 20:
        return x
    quiet = live[np.argsort(energy[live])[: max(10, len(live) // 10)]]
    quiet = quiet[np.linspace(0, len(quiet) - 1, min(len(quiet), 2000)).astype(int)]

    def gate(col, c):
        xp, frames = _frames(col, nfft, hop)
        prof = np.mean(np.abs(np.fft.rfft(frames[quiet] * win, axis=1)) ** 2, axis=0)
        out = np.zeros(len(xp))
        for s in range(0, len(frames), 512):
            spec = np.fft.rfft(frames[s:s + 512] * win, axis=1)
            power = spec.real ** 2 + spec.imag ** 2
            g = np.sqrt(np.clip(1 - 2.0 * prof / (power + 1e-30), 0, 1))
            g = np.maximum(ndimage.uniform_filter(g, size=(3, 3)), floor)
            yb = np.fft.irfft(spec * g, nfft, axis=1) * win
            for r in range(4):  # frames r, r+4, ... don't overlap: add them as one slice
                flat = yb[r::4].reshape(-1)
                start = (s + r) * hop
                out[start:start + len(flat)] += flat
        return out[nfft:nfft + len(col)] / 2.0  # sqrt-Hann^2 at 75% overlap sums to 2

    return _per_channel(x, gate)


# --- dynamics -------------------------------------------------------------------

@processor("deesser")
def deesser(x, fs, p, ctx):
    f = _number(p.get("freq_hz"), 6500.0)
    max_red = float(p.get("reduction_db", 4))
    fc = float(np.clip(0.7 * f, 3000, 0.4 * fs))
    # Zero-phase, so x - (1 - g) * high really removes (1 - g) of the band.
    sos = signal.butter(2, fc, "high", fs=fs, output="sos")
    high = _per_channel(x, lambda col, c: signal.sosfiltfilt(sos, col))
    block = max(1, int(0.005 * fs))
    e_hi, e_all = _block_power(high, block), _block_power(x, block)
    ratio = dsp.power_db(e_hi / (e_all + 1e-20))
    # Only blocks within 40 dB of the loud passages: pauses full of hiss would
    # otherwise set a high 'typical' ratio and the threshold would never trip.
    active = e_all > np.percentile(e_all, 95) * 1e-4
    if active.sum() < 10:
        return x
    thr = np.median(ratio[active]) + 6
    gr = np.where(active, np.clip((ratio - thr) * 0.75, 0, max_red), 0.0)
    gr = _smooth_gr(gr, attack_blocks=0.2, release_blocks=12)
    g = _to_samples(10 ** (-gr / 20), block, len(x))
    return (x - high + high * g[:, None]).astype(np.float32)


def _gain_computer(level_db, threshold, ratio, knee=6.0):
    over = level_db - threshold
    gr = np.where(over >= knee / 2, (1 - 1 / ratio) * over, 0.0)
    in_knee = np.abs(over) < knee / 2
    gr = np.where(in_knee, (1 - 1 / ratio) * (over + knee / 2) ** 2 / (2 * knee), gr)
    return gr  # positive dB of gain reduction


@processor("compressor")
def compressor(x, fs, p, ctx):
    """Feed-forward, stereo-linked RMS compressor. If a target amount of gain
    reduction is given, the threshold is set so the loud passages (90th
    percentile) get that much, which is more reliable than a fixed dBFS."""
    ratio = float(p.get("ratio", 2.0))
    attack = float(p.get("attack_ms", 10))
    release = p.get("release_ms")
    release = float(release) if isinstance(release, (int, float)) else 150.0
    block = max(1, int(0.001 * fs))
    power = ndimage.uniform_filter1d(_block_power(x, block), 10)  # ~10 ms RMS
    level = dsp.power_db(power)
    active = level > level.max() - 50
    if active.sum() < 10:
        return x
    target = _number(p.get("target_gain_reduction_db"))
    if target:
        thr = np.percentile(level[active], 90) - target / (1 - 1 / ratio)
    else:
        thr = _number(p.get("threshold_dbfs"), -20.0)
    gr = _smooth_gr(_gain_computer(level, thr, ratio), attack, release)
    g = _to_samples(10 ** (-gr / 20), block, len(x))
    return (x * g[:, None]).astype(np.float32)


@processor("leveler")
def leveler(x, fs, p, ctx):
    """Slow gain riding: move each passage part-way toward the median
    short-term loudness, so the loudness range shrinks to about the target."""
    target_range = float(p.get("target_range_lu", 6))
    zsub = loudness._subblock_power(x, fs)
    if len(zsub) < 40:
        return x
    z_short = np.convolve(zsub, np.ones(30) / 30, "same")
    st = loudness._lufs(z_short)
    lra = loudness.loudness_range(np.convolve(zsub, np.ones(30) / 30, "valid"))
    blocks = np.convolve(zsub, np.ones(4) / 4, "valid")
    gate = loudness.integrated_from_blocks(blocks) - 20
    voiced = st > gate
    if voiced.sum() < 10 or lra <= target_range:
        return x
    amount = 1 - target_range / lra
    g_db = np.clip((np.median(st[voiced]) - st) * amount, -9, 9)
    idx = np.flatnonzero(voiced)  # hold the gain through pauses so noise isn't pumped up
    g_db = np.interp(np.arange(len(st)), idx, g_db[idx])
    g_db = ndimage.uniform_filter1d(g_db, 20)  # 2 s
    g = _to_samples(10 ** (g_db / 20), int(round(0.1 * fs)), len(x))
    return (x * g[:, None]).astype(np.float32)


@processor("stereo_imager")
def mono_bass(x, fs, p, ctx):
    if x.shape[1] < 2:
        return x
    sos = signal.butter(2, float(p.get("mono_below_hz", 120)), "low", fs=fs, output="sos")
    left, right = x[:, 0].astype(np.float64), x[:, 1].astype(np.float64)
    mid, side = (left + right) / 2, (left - right) / 2
    side = side - signal.sosfiltfilt(sos, side)  # zero-phase, so the low end cancels exactly
    y = x.astype(np.float32, copy=True)
    y[:, 0], y[:, 1] = mid + side, mid - side
    return y


# --- limiter --------------------------------------------------------------------

def _block_true_peaks(y, block):
    """Max |sample| per block, after 4x oversampling, linked across channels."""
    n = len(y)
    nb = -(-n // block)
    out = np.zeros(nb)
    chunk, pad = block * 32768, 256
    for c in range(y.shape[1]):
        col = y[:, c]
        for s in range(0, n, chunk):
            e = min(n, s + chunk)
            a, b = max(0, s - pad), min(n, e + pad)
            up = np.abs(signal.resample_poly(col[a:b].astype(np.float64), 4, 1))[(s - a) * 4:(e - a) * 4]
            up = np.maximum(up, np.repeat(np.abs(col[s:e]), 4))
            k = -(-len(up) // (4 * block))
            up = np.pad(up, (0, k * 4 * block - len(up)))
            bi = s // block
            out[bi:bi + k] = np.maximum(out[bi:bi + k], up.reshape(k, 4 * block).max(axis=1))
    return out


def _limit_once(y, fs, ceiling, lookahead_ms, release_ms, block=32):
    peaks = _block_true_peaks(y, block)
    need = np.minimum(1.0, ceiling / np.maximum(peaks, 1e-12))
    if need.min() >= 1.0:
        return y
    L = max(1, int(np.ceil(lookahead_ms * fs / 1000 / block)))
    # look ahead: the lowest gain needed in the next L blocks...
    g1 = sliding_window_view(np.concatenate([need, np.ones(L)]), L + 1).min(axis=1)
    # ...reached by a ramp of L blocks, which never overshoots what's needed
    g2 = np.convolve(np.concatenate([np.ones(L), g1]), np.ones(L + 1) / (L + 1), "valid")
    a = np.exp(-1.0 / max(release_ms * fs / 1000 / block, 1e-9))
    g3 = np.empty_like(g2)
    prev = 1.0
    for i, g in enumerate(g2.tolist()):
        prev = g if g < prev else prev + (g - prev) * (1 - a)
        g3[i] = prev
    edges = np.minimum(np.concatenate([[g3[0]], g3]), np.concatenate([g3, [g3[-1]]]))
    g = np.interp(np.arange(len(y)), np.arange(len(edges)) * block, edges).astype(np.float32)
    return y * g[:, None]


@processor("limiter")
def limiter(x, fs, p, ctx):
    """Lookahead true-peak limiter after `input_gain_db`."""
    ceiling = 10 ** (float(p.get("ceiling_dbtp", -1.0)) / 20)
    aim = ceiling * 10 ** (-0.1 / 20)  # margin, so the final safety clip never has work to do
    y = (x * 10 ** (float(p.get("input_gain_db", 0.0)) / 20)).astype(np.float32)
    look, rel = float(p.get("lookahead_ms", 5)), float(p.get("release_ms", 100))
    for i in range(6):
        y = _limit_once(y, fs, aim, look, rel)
        tp = loudness.true_peak(y)
        if tp <= ceiling:
            break
        if i >= 1:  # gain changes inside a block can create new inter-sample peaks: aim lower
            aim *= 10 ** (-0.1 / 20)
    else:
        # Rare leftovers (a few hundredths of a dB): scale, so the ceiling is a guarantee.
        y = y * np.float32(ceiling / tp * 0.999)
    return np.clip(y, -ceiling, ceiling)
