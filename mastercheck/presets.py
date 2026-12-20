"""Export the suggested chain as presets and settings for other tools.

Formats:
  apo       Equalizer APO config (also read by Peace and other APO front-ends):
            every static filter, parametric.
  audacity  An Audacity Filter Curve EQ curve (Import in "Manage Curves"): the
            combined broad EQ as points. Narrow notches don't fit a curve and
            are left to the Notch Filter effect (listed in the file).
  csv       One row per filter, for typing into any parametric EQ.
  sheet     A Markdown settings sheet: every step with the settings to dial
            into whatever plugins you use, in order.
  json      Machine-readable filters and steps.

Plugin-native preset files (FabFilter, Waves, iZotope, ...) are proprietary
binary formats, so they aren't written; the sheet and CSV carry the same numbers.
"""
from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path

import numpy as np
from scipy import signal

from . import dsp
from .render import select_steps

FORMATS = {"apo": ".apo.txt", "audacity": ".audacity.xml", "csv": ".eq.csv",
           "sheet": ".settings.md", "json": ".preset.json"}


def _bw_octaves(q: float) -> float:
    return 2 / math.log(2) * math.asinh(1 / (2 * q))


def _butter_qs(order: int) -> list[float]:
    """Q of each 2nd-order section of an even-order Butterworth filter."""
    return [1 / (2 * math.sin((2 * i - 1) * math.pi / (2 * order))) for i in range(1, order // 2 + 1)]


def filters(chain: list[dict], skip=(), fs: int = 48000) -> list[dict]:
    """Every frequency-domain filter of the enabled steps, in chain order.

    Each: {step, kind (highpass|lowpass|notch|peak|lowshelf|highshelf), freq_hz,
    gain_db, q, slope_db_per_oct, dynamic, occurrences}.
    """
    run, _ = select_steps(chain, skip)
    out = []
    for s in run:
        p = s.get("params") or {}
        if s["processor"] == "filter" and p.get("freq_hz"):
            out.append({"step": s["name"], "kind": "lowpass" if p.get("type") == "lowpass" else "highpass",
                        "freq_hz": float(p["freq_hz"]), "slope_db_per_oct": int(p.get("slope_db_per_oct", 12))})
        elif s["processor"] == "dehum":
            f0, q = float(p["fundamental_hz"]), float(p.get("q", 30))
            for k in range(1, int(p.get("harmonics", 4)) + 1):
                if k * f0 >= 0.45 * fs:
                    break
                out.append({"step": s["name"], "kind": "notch", "freq_hz": round(k * f0, 2), "q": q,
                            "harmonic": k})
        elif s["processor"] == "eq":
            for b in p.get("bands", []):
                t = b.get("type", "peak")
                f = {"step": s["name"], "kind": "peak" if t in ("notch", "dynamic_notch") else t,
                     "freq_hz": float(b["freq_hz"]), "gain_db": float(b["gain_db"]),
                     "q": float(b.get("q", 1.0))}
                if t == "dynamic_notch" and b.get("occurrences"):
                    f["dynamic"] = True
                    f["occurrences"] = b["occurrences"]
                out.append(f)
    return out


def response_db(fl: list[dict], fs: int, freqs, broad_only=False) -> np.ndarray:
    """Combined static magnitude response. `broad_only` leaves out notches and
    narrow (Q > 6) or dynamic cuts, which a drawn curve can't represent."""
    freqs = np.asarray(freqs, dtype=float)
    total = np.zeros_like(freqs)
    for f in fl:
        if f["freq_hz"] >= 0.49 * fs:
            continue
        narrow = f["kind"] == "notch" or f.get("dynamic") or f.get("q", 0) > 6
        if broad_only and narrow:
            continue
        if f.get("dynamic"):
            continue  # only acts during the listed times
        if f["kind"] in ("highpass", "lowpass"):
            order = max(1, round(f["slope_db_per_oct"] / 6))
            sos = signal.butter(order, f["freq_hz"], "high" if f["kind"] == "highpass" else "low",
                                fs=fs, output="sos")
            _, h = signal.sosfreqz(sos, worN=freqs, fs=fs)
        elif f["kind"] == "notch":
            b, a = signal.iirnotch(f["freq_hz"], f["q"], fs)
            _, h = signal.freqz(b, a, worN=freqs, fs=fs)
        else:
            total += dsp.biquad_response_db(f["kind"], f["freq_hz"], f["gain_db"], f["q"], fs, freqs)
            continue
        total += 20 * np.log10(np.maximum(np.abs(h), 1e-10))
    return total


def _grid(fs):
    top = min(20000.0, 0.49 * fs)
    n = int(round(np.log2(top / 20) * 24)) + 1  # 1/24 octave
    return 20 * 2 ** (np.arange(n) / 24)


def _preamp(fl, fs) -> float:
    peak = float(response_db(fl, fs, _grid(fs)).max())
    return -math.ceil(max(0.0, peak) * 10) / 10


def _times(f):
    return ", ".join(f"{o['start_s']:.1f}-{o['end_s']:.1f} s" for o in f.get("occurrences", []))


# --- writers -----------------------------------------------------------------------

def to_apo(fl, fs, title) -> str:
    lines = [f"# mastercheck EQ for {title} ({fs} Hz)",
             "# Equalizer APO: paste into config.txt, or reference this file with Include:",
             f"Preamp: {_preamp(fl, fs):.1f} dB"]
    n = 0

    def add(text, note=None, state="ON"):
        nonlocal n
        n += 1
        if note:
            lines.append(f"# {note}")
        lines.append(f"Filter {n}: {state} {text}")

    for f in fl:
        k = f["kind"]
        if k in ("highpass", "lowpass"):
            order = max(2, 2 * math.ceil(round(f["slope_db_per_oct"] / 6) / 2))
            note = f"{f['step']}: {f['slope_db_per_oct']} dB/oct"
            if order * 6 != f["slope_db_per_oct"]:
                note += f" (APO has no odd-order filter; this is {order * 6} dB/oct)"
            for i, q in enumerate(_butter_qs(order)):
                add(f"{'HPQ' if k == 'highpass' else 'LPQ'} Fc {f['freq_hz']:g} Hz Q {q:.3f}", note if i == 0 else None)
        elif k == "notch":
            add(f"NO Fc {f['freq_hz']:g} Hz Q {f['q']:g}", f"{f['step']}: harmonic {f.get('harmonic', 1)}")
        else:
            code = {"peak": "PK", "lowshelf": "LSC", "highshelf": "HSC"}[k]
            note, state = f["step"], "ON"
            if f.get("dynamic"):
                state = "OFF"
                note += (f": dynamic in the chain (active {_times(f)}). APO filters are static, so this "
                         "is OFF; turn it ON only if the feedback runs through the whole track")
            add(f"{code} Fc {f['freq_hz']:g} Hz Gain {f['gain_db']:.1f} dB Q {f['q']:.2f}", note, state)
    return "\n".join(lines) + "\n"


def to_audacity(fl, fs, title) -> str:
    grid = 20 * 2 ** (np.arange(0, 121) / 12)  # 1/12 octave, 20 Hz - 20.5 kHz
    grid = grid[grid <= min(20000.0, 0.49 * fs)]
    db = response_db(fl, fs, grid, broad_only=True)
    skipped = [f for f in fl if f["kind"] == "notch" or f.get("dynamic") or f.get("q", 0) > 6]
    out = ['<?xml version="1.0" standalone="no" ?>']
    if skipped:
        out.append("<!-- Narrow filters a curve can't hold; apply with Effect > Notch Filter: "
                   + "; ".join(f"{f['freq_hz']:g} Hz Q {f.get('q', 0):g}" for f in skipped) + " -->")
    name = "mastercheck " + "".join(ch for ch in title if ch.isalnum() or ch in " ._-")[:60]
    out += ["<equalizationeffect>", f'\t<curve name="{name}">']
    out += [f'\t\t<point f="{f:.6f}" d="{d:.6f}"/>' for f, d in zip(grid, db)]
    out += ["\t</curve>", "</equalizationeffect>"]
    return "\n".join(out) + "\n"


def to_csv(fl, fs, title) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["step", "type", "freq_hz", "gain_db", "q", "bandwidth_oct", "slope_db_per_oct", "active_times"])
    for f in fl:
        q = f.get("q")
        w.writerow([f["step"], ("dynamic_notch" if f.get("dynamic") else f["kind"]), f"{f['freq_hz']:g}",
                    "" if "gain_db" not in f else f"{f['gain_db']:.1f}",
                    "" if q is None else f"{q:.3g}", "" if q is None else f"{_bw_octaves(q):.2f}",
                    f.get("slope_db_per_oct", ""), _times(f)])
    return buf.getvalue()


def _step_lines(s, fs) -> list[str]:
    p, proc = s.get("params") or {}, s["processor"]
    if proc == "edit":
        return [f"Trim {p.get('trim_start_s', 0)} s from the start and {p.get('trim_end_s', 0)} s from the end; "
                f"fade in {p.get('fade_in_ms', 20)} ms, fade out {p.get('fade_out_ms', 500)} ms."]
    if proc == "utility":
        if "channel" in p:
            return [f"Invert the polarity of the {p['channel']} channel (any utility/trim plugin)."]
        if "pan_correction_db" in p:
            return [f"Balance: shift {abs(p['pan_correction_db']):.1f} dB toward the "
                    f"{'right' if p['pan_correction_db'] < 0 else 'left'} (balance or utility plugin)."]
        return ["Raise the gain, then re-analyze."]
    if proc == "dc_filter":
        return ["DC offset removal (most EQs: a high-pass at 5 Hz does it)."]
    if proc == "filter":
        return [f"{'Low' if p.get('type') == 'lowpass' else 'High'}-pass at {p['freq_hz']:g} Hz, "
                f"{p.get('slope_db_per_oct', 12)} dB/oct."]
    if proc == "dehum":
        return [f"De-hum at {p['fundamental_hz']:g} Hz with {p.get('harmonics', 4)} harmonics (a de-hum plugin), "
                f"or narrow notches (Q {p.get('q', 30)}) at "
                + ", ".join(f"{p['fundamental_hz'] * k:g}" for k in range(1, int(p.get("harmonics", 4)) + 1))
                + " Hz."]
    if proc == "eq":
        rows = ["| Type | Freq | Gain | Q | Bandwidth | When |", "|---|---|---|---|---|---|"]
        for b in p.get("bands", []):
            q = float(b.get("q", 1.0))
            when = ", ".join(f"{o['start_s']:.1f}-{o['end_s']:.1f} s" for o in b.get("occurrences", [])) \
                if b.get("type") == "dynamic_notch" else "always"
            rows.append(f"| {b.get('type', 'peak').replace('_', ' ')} | {b['freq_hz']:g} Hz | {b['gain_db']:+.1f} dB | "
                        f"{q:.2f} | {_bw_octaves(q):.2f} oct | {when} |")
        if any(b.get("type") == "dynamic_notch" for b in p.get("bands", [])):
            rows.append("")
            rows.append("Dynamic notches: use a dynamic EQ band that only cuts when that frequency rings "
                        "(threshold just above the normal level), or automate a static notch over the listed times.")
        return rows
    if proc == "declip":
        return [f"De-clip ({p.get('severity', '')} clipping): a de-clipper plugin, threshold just under the "
                "clipped level. Spectral repair for the worst spots."]
    if proc == "denoise":
        return [f"Spectral noise reduction, about {p.get('reduction_db', 6)} dB ({p.get('strength', '')}). "
                f"Learn the noise from the {p.get('learn_from', 'quietest passages')}. Back off if it sounds watery."]
    if proc == "deesser":
        return [f"De-esser centred near {p.get('freq_hz', 7000):g} Hz, up to {p.get('reduction_db', 4)} dB of reduction."]
    if proc == "compressor":
        bits = [f"ratio {p.get('ratio', 2)}:1"]
        if "threshold_dbfs" in p:
            bits.append(f"threshold around {p['threshold_dbfs']} dBFS (set by gain reduction, below)")
        if "attack_ms" in p:
            bits.append(f"attack {p['attack_ms']} ms")
        rel = p.get("release_ms", p.get("release"))
        if rel is not None:
            bits.append(f"release {rel}{' ms' if isinstance(rel, (int, float)) else ''}")
        if "target_gain_reduction_db" in p:
            bits.append(f"aim for {p['target_gain_reduction_db']} dB of gain reduction")
        return ["Compressor: " + ", ".join(bits) + "."]
    if proc == "leveler":
        return [f"Leveler / gain riding toward a loudness range of about {p.get('target_range_lu', 8)} LU."]
    if proc == "stereo_imager":
        return [f"Make everything below {p.get('mono_below_hz', 120):g} Hz mono (mono-maker or mid/side EQ)."]
    if proc == "limiter":
        return [f"True-peak limiter: ceiling {p.get('ceiling_dbtp', -1.0)} dBTP, lookahead {p.get('lookahead_ms', 5)} ms, "
                f"release {p.get('release_ms', 100)} ms. Raise the input gain until the integrated loudness "
                "reads the target on a loudness meter"
                + (f" (about {p['input_gain_db']:+.1f} dB from the unprocessed file)." if "input_gain_db" in p else ".")]
    return [json.dumps(p)]


def to_sheet(chain, skip, fs, title, target) -> str:
    run, skipped = select_steps(chain, skip)
    out = [f"# Mastering settings: {title}", ""]
    if target:
        out.append(f"Target: **{target['integrated_lufs']} LUFS** integrated, true peak at most "
                   f"**{target['true_peak_dbtp']} dBTP** ({target.get('description', target.get('name', ''))}).")
        out.append("")
    out.append("Set these up in this order on the master bus (or in your editor), then check by ear at "
               "matched loudness.")
    out.append("")
    for n, s in enumerate(run, 1):
        out.append(f"## {n}. {s['name']}")
        out += _step_lines(s, fs)
        if s.get("reason"):
            out.append("")
            out.append(f"_Why: {s['reason']}_")
        out.append("")
    if skipped:
        out.append("Left out: " + ", ".join(s["name"] for s in skipped) + ".")
        out.append("")
    out.append("Q and bandwidth: plugins that ask for bandwidth in octaves use the Bandwidth column. "
               "Shelf Q 0.71 is a standard (Butterworth) shelf.")
    return "\n".join(out) + "\n"


def to_json(chain, skip, fs, title, target, fl) -> str:
    run, skipped = select_steps(chain, skip)
    return json.dumps({"tool": "mastercheck", "title": title, "sample_rate": fs, "target": target,
                       "preamp_db": _preamp(fl, fs), "filters": fl, "steps": run,
                       "skipped": [s["name"] for s in skipped]}, indent=2)


def export(chain: list[dict], out_base, formats=None, skip=(), fs: int = 48000,
           title: str = "recording", target: dict | None = None) -> list[Path]:
    """Write the chosen formats as `<out_base><suffix>`; returns the paths."""
    formats = list(formats or FORMATS)
    bad = [f for f in formats if f not in FORMATS]
    if bad:
        raise ValueError(f"unknown format {', '.join(bad)}; choose from {', '.join(FORMATS)}")
    fl = filters(chain, skip, fs)
    out_base = Path(out_base)
    out_base.parent.mkdir(parents=True, exist_ok=True)
    paths = []
    for fmt in formats:
        if fmt == "apo":
            text = to_apo(fl, fs, title)
        elif fmt == "audacity":
            text = to_audacity(fl, fs, title)
        elif fmt == "csv":
            text = to_csv(fl, fs, title)
        elif fmt == "sheet":
            text = to_sheet(chain, skip, fs, title, target)
        else:
            text = to_json(chain, skip, fs, title, target, fl)
        p = Path(f"{out_base}{FORMATS[fmt]}")
        p.write_text(text, encoding="utf-8")
        paths.append(p)
    return paths


def from_saved(data: dict) -> dict:
    """Chain, skips, sample rate, title and target from a saved analysis report
    (`--json`) or a render result (`.render.json`)."""
    if "chain" not in data:
        raise ValueError("this JSON has no processing chain (expected a mastercheck report or render result)")
    steps = data.get("steps", [])
    skip = [s["name"] for s in steps if s.get("status") == "skipped"]
    chain = list(data["chain"])
    # Notches the render's feedback re-check added: they ran just before the limiter.
    extra = [{"name": s["name"], "processor": "eq", "params": {"bands": s["bands"]}, "order": None,
              "reason": "Added when the render re-checked the result for feedback."}
             for s in steps if s.get("bands") and s.get("status") == "applied"]
    if extra:
        at = next((i for i, s in enumerate(chain) if s["processor"] == "limiter"), len(chain))
        chain[at:at] = extra
    fs = (data.get("file") or {}).get("sample_rate") or data.get("sample_rate") or 48000
    title = (data.get("file") or {}).get("name") or data.get("input") or "recording"
    return {"chain": chain, "skip": skip, "fs": int(fs), "title": Path(str(title)).name,
            "target": data.get("target")}
