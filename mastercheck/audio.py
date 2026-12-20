"""Loading audio files into a common in-memory form."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field

import numpy as np
import soundfile as sf


@dataclass
class Audio:
    data: np.ndarray  # shape (n_samples, n_channels), float32 in [-1, 1]
    fs: int
    path: str | None = None
    info: dict = field(default_factory=dict)
    _mono: np.ndarray | None = field(default=None, repr=False)

    @property
    def n_channels(self) -> int:
        return self.data.shape[1]

    @property
    def n_samples(self) -> int:
        return self.data.shape[0]

    @property
    def duration(self) -> float:
        return self.n_samples / self.fs

    def mono(self) -> np.ndarray:
        """Mono signal for spectral analysis.

        A plain (L+R)/2 downmix cancels when one channel is polarity-inverted,
        which would hide every other problem, so in that case L-R is used.
        """
        if self._mono is None:
            if self.n_channels == 1:
                self._mono = self.data[:, 0]
            else:
                left, right = self.data[:, 0], self.data[:, 1]
                from .dsp import dot
                lr, ll, rr = dot(left, right), dot(left, left), dot(right, right)
                corr = lr / np.sqrt(ll * rr) if ll > 0 and rr > 0 else 0.0
                if corr < -0.3:
                    self._mono = ((left - right) * 0.5).astype(np.float32)
                else:
                    self._mono = self.data.mean(axis=1, dtype=np.float32)
        return self._mono


def load(path: str) -> Audio:
    """Read WAV/FLAC/AIFF/OGG/MP3 with libsndfile, falling back to ffmpeg."""
    try:
        data, fs = sf.read(path, dtype="float32", always_2d=True)
        sfinfo = sf.info(path)
        info = {"format": sfinfo.format, "subtype": sfinfo.subtype, "decoder": "libsndfile"}
    except (sf.LibsndfileError, RuntimeError, TypeError):
        data, fs, info = _load_ffmpeg(path)
    if data.shape[0] == 0:
        raise ValueError(f"{path}: file contains no audio samples")
    return Audio(data=np.ascontiguousarray(data), fs=int(fs), path=path, info=info)


def _load_ffmpeg(path: str):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError(f"{path}: unsupported format and ffmpeg is not installed")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate,channels,codec_name", "-of", "json", path],
        capture_output=True, text=True, check=True,
    )
    streams = json.loads(probe.stdout).get("streams", [])
    if not streams:
        raise ValueError(f"{path}: no audio stream found")
    st = streams[0]
    fs, ch = int(st["sample_rate"]), int(st["channels"])
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-f", "f32le", "-acodec", "pcm_f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    data = np.frombuffer(raw, dtype="<f4").reshape(-1, ch).copy()
    return data, fs, {"format": st.get("codec_name", "?"), "subtype": "decoded float", "decoder": "ffmpeg"}
