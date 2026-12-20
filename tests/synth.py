"""Synthetic test signals with known problems."""
import numpy as np
from scipy import signal

from mastercheck.audio import Audio
from mastercheck.targets import target_curve

FS = 48000
RNG = np.random.default_rng(1234)


def shaped_noise(seconds, content="music", fs=FS, level_dbfs=-20.0):
    """Noise whose long-term spectrum matches a reference curve exactly."""
    n = int(seconds * fs)
    spec = np.fft.rfft(RNG.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / fs)
    f[0] = f[1]
    gain = np.sqrt(10 ** (target_curve(content, f) / 10) / f)  # band power -> density
    gain[f < 15] = 0
    x = np.fft.irfft(spec * gain, n)
    return set_rms(x, level_dbfs)


def set_rms(x, dbfs):
    return (x / np.sqrt(np.mean(x ** 2)) * 10 ** (dbfs / 20)).astype(np.float32)


def tone(freq, seconds, amp, fs=FS):
    t = np.arange(int(seconds * fs)) / fs
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def add_feedback(x, freq, start, end, peak_dbfs=-12.0, fs=FS):
    """Exponentially growing then sustained sine, like a howl."""
    y = x.copy()
    n0, n1 = int(start * fs), int(end * fs)
    t = np.arange(n1 - n0) / fs
    env_db = np.minimum(peak_dbfs, peak_dbfs - 40 + 60 * t)  # +60 dB/s rise
    y[n0:n1] += (10 ** (env_db / 20) * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    return y


def add_note(x, f0, start, end, amp=0.1, vibrato_cents=0.0, fs=FS):
    """A harmonic note (fundamental + 5 harmonics), optionally with vibrato."""
    y = x.copy()
    n0, n1 = int(start * fs), int(end * fs)
    t = np.arange(n1 - n0) / fs
    inst = f0 * 2 ** (vibrato_cents / 1200 * np.sin(2 * np.pi * 5.5 * t))
    phase = 2 * np.pi * np.cumsum(inst) / fs
    for h in range(1, 7):
        y[n0:n1] += (amp / h * np.sin(h * phase)).astype(np.float32)
    return y


def speech_like(seconds, fs=FS):
    """Band-limited noise bursts at a syllable rate, with pauses."""
    n = int(seconds * fs)
    sos = signal.butter(4, [150, 5000], btype="band", fs=fs, output="sos")
    x = signal.sosfilt(sos, RNG.standard_normal(n))
    t = np.arange(n) / fs
    syll = np.clip(np.sin(2 * np.pi * 4 * t), 0, None) ** 2
    phrase = ((t % 3.0) < 2.2).astype(float)
    x = x * syll * phrase + 1e-4 * RNG.standard_normal(n)
    return set_rms(x, -22)


def audio(*channels, fs=FS):
    return Audio(np.stack(channels, axis=1).astype(np.float32), fs, path="synthetic.wav",
                 info={"format": "WAV", "subtype": "FLOAT"})


def band(seconds, fs=FS, seed=7):
    """Chord progression of harmonic notes (some with vibrato), a quantized
    kick every 0.5 s and off-beat hats, over a quiet noise bed."""
    rng = np.random.default_rng(seed)
    x = shaped_noise(seconds, "music", fs=fs, level_dbfs=-32)
    roots = [220, 196, 175, 262]
    for i, t0 in enumerate(np.arange(0, seconds - 2, 2.0)):
        for ratio in (1, 1.26, 1.5, 2):
            x = add_note(x, roots[i % 4] * ratio, t0, t0 + 2.0, amp=0.04,
                         vibrato_cents=rng.choice([0, 0, 25]), fs=fs)
    t = np.arange(int(0.25 * fs)) / fs
    kick = (np.sin(2 * np.pi * (50 + 80 * np.exp(-t * 30)) * t) * np.exp(-t * 12) * 0.5).astype(np.float32)
    nh = int(0.05 * fs)
    hp = signal.butter(4, 7000, "high", fs=fs, output="sos")
    hat = (signal.sosfilt(hp, rng.standard_normal(nh)) * np.exp(-np.arange(nh) / fs * 80) * 0.15).astype(np.float32)
    for b in np.arange(0, seconds - 0.3, 0.5):
        i, j = int(b * fs), int((b + 0.25) * fs)
        x[i:i + len(kick)] += kick
        x[j:j + len(hat)] += hat
    return x
