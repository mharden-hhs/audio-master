"""Apply a suggested chain to audio, hit the loudness target, verify the result."""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from . import dsp
from .analyze import analyze_audio
from .analyzers import feedback, loudness
from .audio import Audio
from .processors import PROCESSORS, trim

FEEDBACK_PASSES = 3


def _integrated(y, fs):
    return loudness.analyze(Audio(y, fs))["integrated_lufs"]


def select_steps(chain: list[dict], skip=()) -> tuple[list[dict], list[dict]]:
    """Split the chain into steps to run and steps skipped by name or number."""
    skip = {str(s).strip().lower() for s in skip if str(s).strip()}
    run, skipped = [], []
    for s in chain:
        keys = {str(s.get("order")), s["processor"].lower(), s["name"].lower()}
        (skipped if keys & skip else run).append(s)
    return run, skipped


def render(audio: Audio, report: dict, skip=(), log=None) -> tuple[Audio, list[dict]]:
    """Run every step of `report['chain']` except those in `skip`.

    The limiter step is handled last: the earlier steps change loudness, so
    the limiter's input gain is re-derived from the processed audio and
    refined until the integrated loudness is within 0.2 LU of the target.
    """
    log = log or (lambda msg: None)
    steps, skipped = select_steps(report["chain"], skip)
    fs = audio.fs
    y = audio.data.astype(np.float32, copy=True)
    ctx = {"time_offset_s": 0.0}
    done = [{"order": s.get("order"), "name": s["name"], "status": "skipped"} for s in skipped]
    limit_step = None
    for s in steps:
        if s["processor"] == "limiter":
            limit_step = s
            continue
        fn = PROCESSORS.get(s["processor"])
        if fn is None:
            done.append({"order": s.get("order"), "name": s["name"], "status": "unsupported"})
            log(f"  skip  {s['name']}: no processor for '{s['processor']}'")
            continue
        t = time.time()
        y = np.nan_to_num(fn(y, fs, s.get("params", {}), ctx)).astype(np.float32)
        done.append({"order": s.get("order"), "name": s["name"], "status": "applied",
                     "seconds": round(time.time() - t, 2)})
        log(f"  done  {s['name']} ({time.time() - t:.1f}s)")

    if not skip_feedback_check(skipped):
        y, extra = _feedback_cleanup(y, fs, report, log)
        done.extend(extra)

    if limit_step:
        t = time.time()
        y, info = _loudness_and_limit(y, fs, limit_step["params"], report["target"]["integrated_lufs"])
        done.append({"order": limit_step.get("order"), "name": limit_step["name"], "status": "applied",
                     "seconds": round(time.time() - t, 2), **info})
        log(f"  done  {limit_step['name']} (gain {info['input_gain_db']:+.1f} dB, "
            f"{info['passes']} pass{'es' if info['passes'] > 1 else ''}, {time.time() - t:.1f}s)")
    last = max((s.get("order") or 0 for s in steps if s["processor"] != "limiter"), default=0)
    for d in done:
        if d["order"] is None:  # re-check passes run after the other repairs, before the limiter
            d["sort"] = last + 0.5
    done.sort(key=lambda d: d.get("sort", d["order"] or 0))
    for d in done:
        d.pop("sort", None)
    return Audio(y, fs, path=audio.path, info=dict(audio.info)), done


def skip_feedback_check(skipped):
    """The re-check is part of the feedback step: skipping that step skips it."""
    return any(s["name"] == "Feedback notches" for s in skipped)


def _feedback_cleanup(y, fs, report, log):
    """Re-run the feedback detector on the processed audio and notch what is
    left. Catches howls the first analysis underestimated, and ones hidden
    by clipping that only show once it is repaired."""
    hum = report["noise"]["hum"]
    exclude = hum.get("harmonic_freqs", []) if hum.get("detected") else []
    added = []
    for n in range(1, FEEDBACK_PASSES + 1):
        x24, fs24 = dsp.resample_to(Audio(y, fs).mono(), fs, 24000)
        found = feedback.analyze(x24, fs24, len(y) / fs, exclude_freqs=exclude)
        events = [e for e in found["events"] if e["confidence"] in ("high", "medium")]
        if not events:
            break
        t = time.time()
        bands = [dict(e["recommendation"], occurrences=e["occurrences"]) for e in events]
        y = PROCESSORS["eq"](y, fs, {"bands": bands}, {"time_offset_s": 0.0})
        freqs = ", ".join(f"{e['freq_hz']:.0f} Hz" for e in events)
        added.append({"order": None, "name": f"Feedback re-check {n}: notched {freqs}",
                      "status": "applied", "seconds": round(time.time() - t, 2),
                      "bands": bands})
        log(f"  done  feedback re-check {n}: notched {freqs}")
    return y, added


def _loudness_and_limit(y, fs, params, target):
    before = _integrated(y, fs)
    if not np.isfinite(before):
        return y, {"input_gain_db": 0.0, "passes": 0, "note": "too quiet to measure"}
    gain = target - before
    p = dict(params)
    out, measured, passes = y, before, 0
    for passes in range(1, 5):
        p["input_gain_db"] = gain
        out = PROCESSORS["limiter"](y, fs, p, {})
        measured = _integrated(out, fs)
        err = target - measured
        if abs(err) < 0.2:
            break
        gain += err
    return out, {"input_gain_db": round(gain, 2), "passes": passes,
                 "result_lufs": round(float(measured), 2)}


# --- output -----------------------------------------------------------------

SUBTYPES = {"16": "PCM_16", "24": "PCM_24", "32f": "FLOAT"}


def write_audio(path, data, fs, bit_depth="24"):
    data = np.asarray(data, dtype=np.float32)
    if bit_depth == "16":  # TPDF dither before truncating to 16 bits
        rng = np.random.default_rng(0)
        lsb = 1 / 32768
        data = data + (rng.random(data.shape, np.float32) - rng.random(data.shape, np.float32)) * lsb
    if bit_depth != "32f":
        data = np.clip(data, -1.0, 1.0 - 1 / 32768)
    sf.write(str(path), data, fs, subtype=SUBTYPES[bit_depth])


def ab_levels(original: Audio, processed: Audio, report: dict, skip=()):
    """Gains that put the original and processed versions at the same
    integrated loudness, for a fair A/B.

    Louder almost always sounds 'better', so both go to the quieter of the
    two levels at which neither needs to exceed -1 dBTP. Returns the trimmed
    original, the two gains in dB and the common level (None if unmeasurable).
    """
    fs = original.fs
    orig = original.data
    for s in select_steps(report["chain"], skip)[0]:
        if s["processor"] == "edit":  # trim the original the same way, so they stay in sync
            orig = trim(orig, fs, s["params"], {})
    lo, lp = _integrated(orig, fs), _integrated(processed.data, fs)
    if not (np.isfinite(lo) and np.isfinite(lp)):
        return orig, 0.0, 0.0, None
    headroom_o = -1.0 - 20 * np.log10(max(loudness.true_peak(orig), 1e-9))
    level = min(lp, lo + headroom_o)
    return orig, level - lo, level - lp, round(float(level), 1)


def ab_pair(original: Audio, processed: Audio, report: dict, skip=()):
    orig, ga, gb, level = ab_levels(original, processed, report, skip)
    a = (orig * 10 ** (ga / 20)).astype(np.float32)
    b = (processed.data * 10 ** (gb / 20)).astype(np.float32)
    return a, b, level


# --- verification -----------------------------------------------------------

def _summary(r: dict) -> dict:
    fb = [e for e in r["feedback"]["events"] if e["confidence"] != "low"]
    nf = r["noise"]["noise_floor"]
    sev = [i["severity"] for i in r["issues"]]
    return {
        "integrated_lufs": r["loudness"]["integrated_lufs"],
        "true_peak_dbtp": r["loudness"]["true_peak_dbtp"],
        "loudness_range_lu": r["loudness"]["loudness_range_lu"],
        "feedback": [round(e["freq_hz"]) for e in fb],
        "hum": r["noise"]["hum"].get("detected", False),
        "clipping_events": r["noise"]["clipping"]["events"],
        "noise_floor_dbfs": nf.get("noise_floor_dbfs") if nf.get("has_quiet_gaps") else None,
        "tonal_balance_error_db": r["eq"].get("balance_error_db"),
        "issues": {k: sev.count(k) for k in ("high", "medium", "low")},
    }


def verify(processed: Audio, report: dict) -> dict:
    # Same content type, target and EQ reference as the original analysis, so
    # before and after are measured against the same yardstick.
    after = analyze_audio(processed, content=report["content"]["used"], target=report["target"],
                          curve=report["content"].get("curve"),
                          reference=(report.get("reference") or {}).get("profile"))
    return {"before": _summary(report), "after": _summary(after), "after_report": after}


# --- report -----------------------------------------------------------------

def _f(v, unit="", nd=1):
    if v is None or (isinstance(v, float) and not np.isfinite(v)):
        return "–"
    return f"{v:.{nd}f}{unit}"


def render_markdown(src: str, out: str, steps: list[dict], check: dict | None, target: dict,
                    preview: dict | None) -> str:
    lines = [f"# mastercheck render: {Path(src).name}", "",
             f"Output: `{Path(out).name}` · Target: {target['name']} "
             f"({target['integrated_lufs']} LUFS, {target['true_peak_dbtp']} dBTP)", "",
             "## Steps"]
    for s in steps:
        extra = ""
        if s["status"] == "applied" and "input_gain_db" in s:
            extra = f" — gain {s['input_gain_db']:+.1f} dB, {s['passes']} pass(es), result {s.get('result_lufs')} LUFS"
        elif s["status"] == "applied":
            extra = f" — {s['seconds']} s"
        num = f"{s['order']}." if s["order"] is not None else "   -"
        lines.append(f"{num} {s['name']}: **{s['status']}**{extra}")
    if check:
        b, a = check["before"], check["after"]
        lines += ["", "## Before / after", "| | Before | After |", "|---|---|---|"]
        rows = [
            ("Integrated loudness", _f(b["integrated_lufs"], " LUFS"), _f(a["integrated_lufs"], " LUFS")),
            ("True peak", _f(b["true_peak_dbtp"], " dBTP"), _f(a["true_peak_dbtp"], " dBTP")),
            ("Loudness range", _f(b["loudness_range_lu"], " LU"), _f(a["loudness_range_lu"], " LU")),
            ("Feedback (Hz)", ", ".join(map(str, b["feedback"])) or "none",
             ", ".join(map(str, a["feedback"])) or "none"),
            ("Mains hum", "yes" if b["hum"] else "no", "yes" if a["hum"] else "no"),
            ("Clipped peaks", str(b["clipping_events"]), str(a["clipping_events"])),
            ("Noise floor", _f(b["noise_floor_dbfs"], " dBFS"), _f(a["noise_floor_dbfs"], " dBFS")),
            ("Tonal balance error", _f(b["tonal_balance_error_db"], " dB"), _f(a["tonal_balance_error_db"], " dB")),
            ("Issues (high/med/low)", "/".join(str(b["issues"][k]) for k in ("high", "medium", "low")),
             "/".join(str(a["issues"][k]) for k in ("high", "medium", "low"))),
        ]
        lines += [f"| {k} | {x} | {y} |" for k, x, y in rows]
        remaining = [i for i in check["after_report"]["issues"] if i["severity"] != "low"]
        if remaining:
            lines += ["", "Still flagged after processing:"]
            lines += [f"- {i['severity']}: {i['message']}" for i in remaining]
    if preview:
        lines += ["", "## A/B",
                  f"Open `{preview['html']}` to switch between the original and the processed version "
                  f"at the same loudness ({preview['level_lufs']} LUFS)."]
    lines += ["", "_Listen before you trust the numbers: processing can remove problems the analyzer "
              "measures while adding ones it doesn't (pumping, artifacts, dullness)._"]
    return "\n".join(lines) + "\n"


# --- the whole render flow, shared by the CLI and the web UI ---------------------

def render_to_files(source, report: dict, out, skip=(), bit_depth="24", preview=True,
                    check=True, log=None, source_name=None):
    """Render, write the output, the A/B pair and player, re-analyze, and write
    `<out>.render.md` / `.render.json`. Returns (result dict, processed Audio).

    `source` is the input's path (or an Audio). Given a path, this function
    holds the only reference to the original and releases it before
    re-analysis, so the two never sit in memory with the analysis.
    """
    from .audio import load
    from .preview import write_player
    from .report import _clean

    say = log or (lambda msg: None)
    audio = source if isinstance(source, Audio) else load(str(source))
    out = Path(out)
    src_name = source_name or Path(audio.path or "input").name
    say("Processing")
    processed, steps = render(audio, report, skip=skip, log=say)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_audio(out, processed.data, processed.fs, bit_depth)
    say(f"Wrote {out}")
    base = out.with_suffix("")

    pv = None
    if preview:
        orig, ga, gb, level = ab_levels(audio, processed, report, skip=skip)
        if level is not None:
            fa, fb = Path(f"{base}.A-original.wav"), Path(f"{base}.B-processed.wav")
            write_audio(fa, orig * 10 ** (ga / 20), audio.fs, "24")
            del orig
            write_audio(fb, processed.data * 10 ** (gb / 20), audio.fs, "24")
            pv = {"html": f"{base.name}.ab.html", "a": fa.name, "b": fb.name, "level_lufs": level}
    del audio

    chk = None
    if check:
        say("Re-analyzing the result")
        chk = verify(Audio(processed.data, processed.fs, path=str(out)), report)

    if pv:
        stats = []
        if chk:
            b, af = chk["before"], chk["after"]
            stats = [
                ("Loudness (LUFS)", _f(b["integrated_lufs"]), _f(af["integrated_lufs"])),
                ("True peak (dBTP)", _f(b["true_peak_dbtp"]), _f(af["true_peak_dbtp"])),
                ("Feedback", ", ".join(f"{x} Hz" for x in b["feedback"]) or "none",
                 ", ".join(f"{x} Hz" for x in af["feedback"]) or "none"),
                ("Hum", "yes" if b["hum"] else "no", "yes" if af["hum"] else "no"),
                ("Clipped peaks", b["clipping_events"], af["clipping_events"]),
            ]
        write_player(out.parent / pv["html"], src_name, pv["a"], pv["b"], pv["level_lufs"], stats)
        say(f"Wrote A/B preview {out.parent / pv['html']}")

    md = render_markdown(src_name, str(out), steps, chk, report["target"], pv)
    Path(f"{base}.render.md").write_text(md, encoding="utf-8")
    result = {"input": src_name, "output": out.name, "sample_rate": processed.fs, "steps": steps, "preview": pv,
              "target": report["target"], "chain": report["chain"], "markdown": md}
    if chk:
        result["before"], result["after"] = chk["before"], chk["after"]
        result["after_issues"] = chk["after_report"]["issues"]
        result["after_loudness_timeline"] = chk["after_report"]["loudness"]["timeline"]
    result = _clean(result)
    Path(f"{base}.render.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result, processed
