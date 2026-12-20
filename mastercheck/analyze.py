"""Run every analyzer on a file and assemble the report."""
from __future__ import annotations

import os

from . import __version__, chain, dsp
from .analyzers import content as content_mod
from .analyzers import eq, feedback, loudness, noise, stereo
from .audio import Audio, load
from .targets import resolve_target

CONTENT_TYPES = ("music", "speech", "live")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def analyze_file(path: str, content: str = "auto", target: str | None = None) -> dict:
    return analyze_audio(load(path), content=content, target=target)


def analyze_audio(audio: Audio, content: str = "auto", target: str | None = None) -> dict:
    if content not in CONTENT_TYPES + ("auto",):
        raise ValueError(f"content must be one of auto, {', '.join(CONTENT_TYPES)}")
    mono = audio.mono()
    freqs, psd, quiet = dsp.ltas(mono, audio.fs, quiet_below=1100)
    guess = content_mod.classify(mono, audio.fs, freqs, psd)
    used = guess["label"] if content == "auto" else content

    x24, fs24 = dsp.resample_to(mono, audio.fs, 24000)
    noise_r = noise.analyze(audio, mono, freqs, psd, used, quiet)
    hum_freqs = noise_r["hum"].get("harmonic_freqs", []) if noise_r["hum"].get("detected") else []
    feedback_r = feedback.analyze(x24, fs24, audio.duration, exclude_freqs=hum_freqs)
    notched = hum_freqs + [e["freq_hz"] for e in feedback_r["events"] if e["confidence"] != "low"]

    report = {
        "tool": {"name": "mastercheck", "version": __version__},
        "file": {
            "path": audio.path,
            "name": os.path.basename(audio.path) if audio.path else None,
            "sample_rate": audio.fs,
            "channels": audio.n_channels,
            "duration_s": round(audio.duration, 2),
            **audio.info,
        },
        "content": {"requested": content, "used": used, "detected": guess},
        "target": resolve_target(target, used, audio.n_channels),
        "loudness": loudness.analyze(audio),
        "noise": noise_r,
        "feedback": feedback_r,
        "eq": eq.analyze(freqs, psd, audio.fs, used, x24, fs24, exclude_freqs=notched),
        "stereo": stereo.analyze(audio),
    }
    issues, steps, notes = chain.build(report)
    issues.sort(key=lambda i: SEVERITY_ORDER[i["severity"]])
    for n, s in enumerate(steps, 1):
        s["order"] = n
    report["issues"] = issues
    report["chain"] = steps
    report["notes"] = notes
    return report
