"""Run every analyzer on a file and assemble the report."""
from __future__ import annotations

import os

import numpy as np

from . import __version__, chain, dsp
from .analyzers import content as content_mod
from .analyzers import eq, feedback, loudness, noise, stereo
from .audio import Audio, load
from . import reference as reference_mod
from .targets import CURVE_NAMES, GENRE_CURVES, resolve_target

CONTENT_TYPES = ("music", "speech", "live")
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def analyze_file(path: str, content: str = "auto", target: str | None = None,
                 curve: str | None = None, reference=None) -> dict:
    return analyze_audio(load(path), content=content, target=target, curve=curve, reference=reference)


def analyze_audio(audio: Audio, content: str = "auto", target: str | dict | None = None,
                  progress=None, curve: str | None = None, reference=None) -> dict:
    """Analyze a recording and build the suggested chain.

    `target` is a target name or an already resolved target dict.
    `progress`, if given, is called with a short description of each stage.
    `curve` names a reference EQ curve (a content type or a genre) to use in
    place of the content type's own. `reference` is a reference track (a path,
    an Audio, or a profile from `reference.profile`): its tonal balance becomes
    the EQ target and, unless `target` is given, its loudness the level target.
    """
    if content not in CONTENT_TYPES + ("auto",):
        raise ValueError(f"content must be one of auto, {', '.join(CONTENT_TYPES)}")
    if curve is not None and curve not in CURVE_NAMES:
        raise ValueError(f"unknown curve {curve!r}; choose from {', '.join(CURVE_NAMES)}")
    if curve and reference is not None:
        raise ValueError("use either a reference curve or a reference track, not both")
    say = progress or (lambda stage: None)
    ref = None
    if reference is not None:
        say("Measuring the reference track")
        ref = reference if isinstance(reference, dict) else reference_mod.profile(reference)
    say = progress or (lambda stage: None)
    say("Measuring the spectrum")
    mono = audio.mono()
    # Average the channels' spectra rather than analyzing the downmix: a small
    # delay between channels comb-filters the downmix (a notch at 2 kHz for
    # 0.25 ms) that no one listening in stereo hears.
    specs = [dsp.ltas(audio.data[:, c], audio.fs, quiet_below=1100) for c in range(audio.n_channels)]
    freqs = specs[0][0]
    psd = np.mean([sp[1] for sp in specs], axis=0)
    quiet = np.mean([sp[2] for sp in specs], axis=0)
    guess = content_mod.classify(mono, audio.fs, freqs, psd)
    used = guess["label"] if content == "auto" else content
    if content == "auto" and (curve in GENRE_CURVES or ref is not None):
        used = "music"  # a genre curve or a reference track means music

    x24, fs24 = dsp.resample_to(mono, audio.fs, 24000)
    say("Checking hum, clipping and noise")
    noise_r = noise.analyze(audio, mono, freqs, psd, used, quiet)
    hum_freqs = noise_r["hum"].get("harmonic_freqs", []) if noise_r["hum"].get("detected") else []
    say("Looking for feedback")
    feedback_r = feedback.analyze(x24, fs24, audio.duration, exclude_freqs=hum_freqs)
    notched = hum_freqs + [e["freq_hz"] for e in feedback_r["events"] if e["confidence"] != "low"]

    say("Measuring loudness, tone and stereo")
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
        "content": {"requested": content, "used": used, "detected": guess, "curve": curve},
        "target": (dict(target) if isinstance(target, dict)
                   else reference_mod.target(ref) if ref is not None and target is None
                   else resolve_target(target, used, audio.n_channels)),
        "loudness": loudness.analyze(audio),
        "noise": noise_r,
        "feedback": feedback_r,
        "eq": eq.analyze(freqs, psd, audio.fs, used, x24, fs24, exclude_freqs=notched,
                         curve=reference_mod.curve(ref) if ref is not None else curve,
                         curve_label=f"reference track ({ref['name']})" if ref is not None else None,
                         curve_range=ref["range_hz"] if ref is not None else None),
        "stereo": stereo.analyze(audio),
    }
    issues, steps, notes = chain.build(report)
    issues.sort(key=lambda i: SEVERITY_ORDER[i["severity"]])
    for n, s in enumerate(steps, 1):
        s["order"] = n
    report["issues"] = issues
    report["chain"] = steps
    report["notes"] = notes
    if ref is not None:
        report["reference"] = reference_mod.compare(report, ref)
        report["notes"] = notes + report["reference"]["notes"]
    return report
