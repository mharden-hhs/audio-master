"""Render a report as Markdown or JSON."""
from __future__ import annotations

import json
import math

import numpy as np

ICON = {"high": "🔴", "medium": "🟠", "low": "🟡"}


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return round(f, 4) if math.isfinite(f) else None
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def to_json(report: dict, include_spectrum: bool = True) -> str:
    r = _clean(report)
    if not include_spectrum:
        r.get("eq", {}).pop("spectrum", None)
        r.get("loudness", {}).pop("timeline", None)
    return json.dumps(r, indent=2, ensure_ascii=False)


def _fmt(v, unit="", nd=1):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return "–"
    return f"{v:.{nd}f}{unit}"


def _params(step):
    p = step["params"]
    if step["processor"] == "eq":
        rows = []
        for b in p["bands"]:
            kind = b.get("type", "notch")
            extra = ""
            if "occurrences" in b:
                times = ", ".join(f"{o['start_s']:.1f}–{o['end_s']:.1f}s" for o in b["occurrences"][:5])
                extra = f" — at {times}"
            rows.append(f"   - {kind}: {b['freq_hz']:g} Hz, {b['gain_db']:+g} dB, Q {b['q']:g}{extra}")
        return "\n".join(rows)
    if not p:
        return ""
    return "   - " + ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in p.items())


def to_markdown(r: dict) -> str:
    f, L, c, t = r["file"], r["loudness"], r["content"], r["target"]
    out = [f"# mastercheck report: {f['name']}", ""]
    out.append(f"{f['duration_s']:.1f} s · {f['sample_rate']} Hz · {f['channels']} ch · "
               f"{f.get('format', '?')} {f.get('subtype', '')}".rstrip())
    det = c["detected"]
    how = "you set it" if c["requested"] != "auto" else f"auto-detected, {det['confidence']} confidence"
    out.append(f"Content: **{c['used']}** ({how}) · Target: **{t['name']}** "
               f"({t['integrated_lufs']} LUFS, {t['true_peak_dbtp']} dBTP — {t['description']})")
    eq0 = r["eq"]
    if eq0.get("measured"):
        out.append(f"EQ reference: **{eq0['reference_curve']}**")
    out.append("")

    ref = r.get("reference")
    if ref:
        P = ref["profile"]
        out.append(f"## Compared with the reference: {ref['name']}")
        out.append("| | Yours | Reference | Difference |")
        out.append("|---|---|---|---|")
        L, RL, st, rst = r["loudness"], P["loudness"], r["stereo"], P["stereo"]
        for label, a_, b_, d, unit in (
            ("Integrated loudness", L["integrated_lufs"], RL["integrated_lufs"], ref["loudness_diff_lu"], " LUFS"),
            ("True peak", L["true_peak_dbtp"], RL["true_peak_dbtp"], None, " dBTP"),
            ("Peak-to-loudness (PLR)", L["plr_db"], RL["plr_db"], ref["plr_diff_db"], " dB"),
            ("Loudness range", L["loudness_range_lu"], RL["loudness_range_lu"], ref["lra_diff_lu"], " LU"),
            ("Side/mid (width)", st.get("side_to_mid_db"), rst.get("side_to_mid_db"), ref["width_diff_db"], " dB"),
        ):
            out.append(f"| {label} | {_fmt(a_, unit)} | {_fmt(b_, unit)} | "
                       f"{'' if d is None else f'{d:+.1f}'} |")
        if ref.get("tonal_difference_db") is not None:
            out.append(f"| Tonal difference | | | {ref['tonal_difference_db']} dB RMS |")
        out.append("")

    out.append("## Issues")
    if r["issues"]:
        for i in r["issues"]:
            out.append(f"- {ICON[i['severity']]} **{i['area']}** — {i['message']}")
    else:
        out.append("- No problems found.")
    for n in r["notes"]:
        out.append(f"- ℹ️ {n}")
    out.append("")

    out.append("## Suggested processing chain")
    for s in r["chain"]:
        out.append(f"{s['order']}. **{s['name']}** ({s['confidence']} confidence) — {s['reason']}")
        p = _params(s)
        if p:
            out.append(p)
    out.append("")

    out.append("## Measurements")
    out.append("| Metric | Value |")
    out.append("|---|---|")
    rows = [
        ("Integrated loudness", _fmt(L["integrated_lufs"], " LUFS")),
        ("Loudness range (LRA)", _fmt(L["loudness_range_lu"], " LU")),
        ("Short-term max", _fmt(L["short_term_max_lufs"], " LUFS")),
        ("True peak", _fmt(L["true_peak_dbtp"], " dBTP")),
        ("Sample peak", _fmt(L["sample_peak_dbfs"], " dBFS")),
        ("Crest factor", _fmt(L["crest_factor_db"], " dB")),
        ("Peak-to-loudness (PLR)", _fmt(L["plr_db"], " dB")),
    ]
    nf = r["noise"]["noise_floor"]
    if nf.get("estimated") and not nf["has_quiet_gaps"]:
        rows.append(("Noise floor", "not measurable (no quiet gaps)"))
    elif nf.get("estimated"):
        rows.append(("Noise floor (est.)", f"{nf['noise_floor_dbfs']} dBFS, SNR {nf['snr_db']} dB"
                     + (f", {nf['character']}" if nf.get("character") else "")))
    eq = r["eq"]
    if eq.get("measured") and eq["balance_error_db"] is not None:
        rows.append(("Tonal balance error", f"{eq['balance_error_db']} dB RMS vs {eq['reference_curve']} reference"))
    st = r["stereo"]
    if st.get("channels", 1) >= 2:
        if st.get("dual_mono"):
            rows.append(("Stereo", "dual mono"))
        else:
            rows += [
                ("Stereo correlation", f"{st['correlation']} (worst moments {st['worst_block_correlation']})"),
                ("Low-end correlation (<120 Hz)", str(st["low_end_correlation"])),
                ("L/R balance", f"{st['balance_db']:+.1f} dB"),
                ("Side/mid", f"{st['side_to_mid_db']} dB"),
            ]
    for k, v in rows:
        out.append(f"| {k} | {v} |")
    out.append("")

    fb = r["feedback"]["events"]
    if fb:
        out.append("## Feedback candidates")
        out.append("| Freq | Note | Confidence | Prominence | Drift | Total time | Fix |")
        out.append("|---|---|---|---|---|---|---|")
        for e in fb:
            rec = e["recommendation"]
            out.append(f"| {e['freq_hz']:g} Hz | {e['note']} | {e['confidence']} | "
                       f"{e['peak_prominence_db']} dB | {e['pitch_drift_cents']} c | {e['total_time_s']} s | "
                       f"{rec['type'].replace('_', ' ')} {rec['gain_db']:+g} dB Q{rec['q']:g} |")
        out.append("")
    out.append("_Suggestions are starting points from measurements. Always A/B by ear, at matched loudness._")
    return "\n".join(out) + "\n"
