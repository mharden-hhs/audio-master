"""Shared signal-processing helpers. Everything here works in chunks so long
recordings don't need gigabytes of memory."""
from __future__ import annotations

from fractions import Fraction

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import signal

EPS = 1e-20


def power_db(p):
    return 10.0 * np.log10(np.maximum(p, EPS))


def amp_db(a):
    return 20.0 * np.log10(np.maximum(np.abs(a), 1e-10))


def resample_to(x: np.ndarray, fs: int, target: int) -> tuple[np.ndarray, int]:
    """Downsample to `target` Hz if the signal is above it."""
    if fs <= target:
        return x, fs
    ratio = Fraction(target, fs).limit_denominator(1000)
    y = signal.resample_poly(x.astype(np.float32), ratio.numerator, ratio.denominator)
    return y.astype(np.float32), int(round(fs * ratio.numerator / ratio.denominator))


def iter_stft_power(x: np.ndarray, nfft: int, hop: int, batch: int = 1024, scale: str = "sine"):
    """Yield (first_frame_index, power[frames, bins]) using a Hann window.

    scale="sine": a full-scale sine reads about 0 dB in its peak bin.
    scale="density": one-sided power spectral density (units^2 / Hz) needs fs,
    so it is handled in `ltas` instead; here we return raw |X|^2.
    """
    x = np.asarray(x, dtype=np.float32)
    if len(x) < nfft:
        x = np.pad(x, (0, nfft - len(x)))
    win = signal.windows.hann(nfft, sym=False).astype(np.float32)
    norm = (win.sum() / 2.0) ** 2 if scale == "sine" else 1.0
    frames = sliding_window_view(x, nfft)[::hop]
    for s in range(0, len(frames), batch):
        spec = np.fft.rfft(frames[s:s + batch] * win, axis=1)
        p = (spec.real ** 2 + spec.imag ** 2) / norm
        yield s, p.astype(np.float32)


def ltas(x: np.ndarray, fs: int, nperseg: int | None = None, quiet_below: float | None = None):
    """Long-term average spectrum (Welch PSD), ~1 Hz resolution by default.

    With `quiet_below`, also returns the average spectrum (below that limit)
    of the quietest 5% of segments: steady sounds such as hum stand out there,
    in pauses and between songs, where music doesn't mask them.
    """
    if nperseg is None:
        nperseg = int(2 ** np.ceil(np.log2(fs)))
    if len(x) < nperseg:
        nperseg = max(256, int(2 ** np.floor(np.log2(max(len(x), 256)))))
    win = signal.windows.hann(nperseg, sym=False)
    freqs = np.fft.rfftfreq(nperseg, 1.0 / fs)
    kq = int(np.searchsorted(freqs, quiet_below)) if quiet_below else 0
    acc = np.zeros(nperseg // 2 + 1)
    lows, energy = [], []
    count = 0
    for _, p in iter_stft_power(x, nperseg, nperseg // 2, batch=64, scale="raw"):
        acc += p.sum(axis=0, dtype=np.float64)
        count += p.shape[0]
        if kq:
            lows.append(p[:, :kq])
            energy.append(p.sum(axis=1))
    norm = 2.0 / (fs * np.sum(win ** 2))
    psd = acc / max(count, 1) * norm
    psd[0] /= 2
    psd[-1] /= 2
    if not quiet_below:
        return freqs, psd
    lows, energy = np.concatenate(lows), np.concatenate(energy)
    n_quiet = max(3, int(round(0.05 * len(energy))))
    quietest = np.argsort(energy)[:n_quiet]
    quiet = lows[quietest].mean(axis=0, dtype=np.float64) * norm
    return freqs, psd, quiet


def band_power(freqs, psd, lo, hi):
    df = freqs[1] - freqs[0]
    m = (freqs >= lo) & (freqs < hi)
    return float(psd[m].sum() * df)


def fractional_octave_centers(fraction: int, fmin: float, fmax: float) -> np.ndarray:
    kmin = int(np.ceil(fraction * np.log2(fmin / 1000.0)))
    kmax = int(np.floor(fraction * np.log2(fmax / 1000.0)))
    return 1000.0 * 2.0 ** (np.arange(kmin, kmax + 1) / fraction)


def band_powers(freqs, psd, centers, fraction: int) -> np.ndarray:
    df = freqs[1] - freqs[0]
    cs = np.concatenate([[0.0], np.cumsum(psd * df)])
    half = 2.0 ** (1.0 / (2 * fraction))
    out = np.empty(len(centers))
    for i, c in enumerate(centers):
        lo, hi = np.searchsorted(freqs, [c / half, c * half])
        if hi > lo:
            out[i] = cs[hi] - cs[lo]
        else:  # band narrower than one bin: interpolate the density
            out[i] = np.interp(c, freqs, psd) * (c * half - c / half)
    return out


CHUNK = 1 << 20


def dot(a: np.ndarray, b: np.ndarray) -> float:
    """float64-accurate dot product without a full-length float64 copy."""
    return float(sum(np.dot(a[i:i + CHUNK].astype(np.float64), b[i:i + CHUNK])
                     for i in range(0, len(a), CHUNK)))


def frame_rms_db(x: np.ndarray, fs: int, win_s: float) -> np.ndarray:
    n = max(1, int(round(win_s * fs)))
    m = len(x) // n
    if m == 0:
        return np.array([amp_db(np.sqrt(dot(x, x) / max(len(x), 1)))])
    step = max(1, CHUNK // n)
    out = np.empty(m)
    for i in range(0, m, step):
        j = min(m, i + step)
        seg = x[i * n:j * n].astype(np.float64).reshape(j - i, n)
        out[i:j] = np.mean(seg * seg, axis=1)
    return amp_db(np.sqrt(out))


# --- biquads (RBJ Audio EQ Cookbook) ---------------------------------------

def biquad(kind: str, f0: float, gain_db: float, q: float, fs: int):
    f0 = min(f0, 0.49 * fs)
    a_lin = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / fs
    cw, sw = np.cos(w0), np.sin(w0)
    alpha = sw / (2 * q)
    if kind == "peak":
        b = [1 + alpha * a_lin, -2 * cw, 1 - alpha * a_lin]
        a = [1 + alpha / a_lin, -2 * cw, 1 - alpha / a_lin]
    elif kind == "lowshelf":
        sa = 2 * np.sqrt(a_lin) * alpha
        b = [a_lin * ((a_lin + 1) - (a_lin - 1) * cw + sa),
             2 * a_lin * ((a_lin - 1) - (a_lin + 1) * cw),
             a_lin * ((a_lin + 1) - (a_lin - 1) * cw - sa)]
        a = [(a_lin + 1) + (a_lin - 1) * cw + sa,
             -2 * ((a_lin - 1) + (a_lin + 1) * cw),
             (a_lin + 1) + (a_lin - 1) * cw - sa]
    elif kind == "highshelf":
        sa = 2 * np.sqrt(a_lin) * alpha
        b = [a_lin * ((a_lin + 1) + (a_lin - 1) * cw + sa),
             -2 * a_lin * ((a_lin - 1) + (a_lin + 1) * cw),
             a_lin * ((a_lin + 1) + (a_lin - 1) * cw - sa)]
        a = [(a_lin + 1) - (a_lin - 1) * cw + sa,
             2 * ((a_lin - 1) - (a_lin + 1) * cw),
             (a_lin + 1) - (a_lin - 1) * cw - sa]
    else:
        raise ValueError(kind)
    b, a = np.array(b), np.array(a)
    return b / a[0], a / a[0]


def biquad_response_db(kind, f0, gain_db, q, fs, freqs) -> np.ndarray:
    b, a = biquad(kind, f0, gain_db, q, fs)
    _, h = signal.freqz(b, a, worN=np.asarray(freqs, dtype=float), fs=fs)
    return amp_db(h)


NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(freq: float) -> str:
    midi = 69 + 12 * np.log2(freq / 440.0)
    n = int(round(midi))
    cents = int(round((midi - n) * 100))
    return f"{NOTE_NAMES[n % 12]}{n // 12 - 1}{cents:+d}c"
