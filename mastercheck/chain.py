"""Turn analyzer results into a ranked issue list and an ordered processing chain."""
from __future__ import annotations

import math


def _step(name, processor, params, reason, confidence="medium"):
    return {"name": name, "processor": processor, "params": params,
            "reason": reason, "confidence": confidence}


def build(r: dict) -> tuple[list[dict], list[dict], list[str]]:
    content = r["content"]["used"]
    loud, noise, fb, eq, st = r["loudness"], r["noise"], r["feedback"], r["eq"], r["stereo"]
    tgt = r["target"]
    issues, chain, notes = [], [], []

    def issue(sev, area, msg):
        issues.append({"severity": sev, "area": area, "message": msg})

    # 0. Edits
    sil = noise["edge_silence"]
    if sil.get("all_silent"):
        issue("high", "level", "The file is silent (nothing above -60 dBFS).")
        return issues, chain, notes
    lim_lead, lim_tail = (1.0, 2.0) if content == "speech" else (2.0, 4.0)
    if sil["leading_s"] > lim_lead or sil["trailing_s"] > lim_tail:
        issue("low", "edit", f"Silence at start/end: {sil['leading_s']} s / {sil['trailing_s']} s.")
        chain.append(_step("Trim and fade", "edit",
                           {"trim_start_s": max(0.0, round(sil["leading_s"] - 0.3, 2)),
                            "trim_end_s": max(0.0, round(sil["trailing_s"] - 0.5, 2)),
                            "fade_in_ms": 20, "fade_out_ms": 500},
                           "Long silent head/tail.", "high"))

    # 1. Polarity
    if st.get("polarity_inverted"):
        issue("high", "stereo", f"Channels are out of polarity (correlation {st['correlation']}). "
                                "The track will nearly vanish in mono.")
        chain.append(_step("Invert polarity of one channel", "utility", {"channel": "right"},
                           "L/R correlation is strongly negative.", "high"))

    # 2. DC offset
    if noise["dc_offset"]["detected"]:
        issue("low", "noise", f"DC offset ({noise['dc_offset']['worst_dbfs']} dBFS).")
        chain.append(_step("Remove DC offset", "dc_filter", {}, "Non-zero mean wastes headroom "
                           "and can click at edits.", "high"))

    # 3. High-pass
    rum = noise["rumble"]
    if rum["suggested_hpf_hz"]:
        if rum["detected"]:
            issue("medium", "noise", "Low-frequency rumble / sub-sonic energy.")
        chain.append(_step("High-pass filter", "filter",
                           {"type": "highpass", "freq_hz": rum["suggested_hpf_hz"],
                            "slope_db_per_oct": 18 if content == "speech" else 12},
                           rum["reason"], "high" if rum["detected"] else "medium"))

    # 4. Hum
    hum = noise["hum"]
    if hum.get("detected"):
        sev = "high" if hum["strongest_prominence_db"] > 15 else "medium"
        issue(sev, "noise", f"Mains hum at {hum['fundamental_hz']:.0f} Hz with "
                            f"{hum['harmonic_count']} harmonics (up to {hum['strongest_prominence_db']} dB).")
        chain.append(_step("De-hum", "dehum",
                           {"fundamental_hz": hum["fundamental_hz"],
                            "harmonics": hum["harmonic_count"], "q": 30},
                           "Steady tonal peaks at multiples of the mains frequency. Use a de-hum "
                           "plugin, or a comb of narrow notches.", "high"))

    # 5. Feedback
    real = [e for e in fb["events"] if e["confidence"] in ("high", "medium")]
    weak = [e for e in fb["events"] if e["confidence"] == "low"]
    if real:
        sev = "high" if any(e["confidence"] == "high" for e in real) else "medium"
        freqs = ", ".join(f"{e['freq_hz']:.0f} Hz" for e in real)
        issue(sev, "feedback", f"Feedback / ringing at {freqs}.")
        chain.append(_step("Feedback notches", "eq",
                           {"bands": [dict(e["recommendation"], occurrences=e["occurrences"][:10])
                                      for e in real]},
                           "Narrow, pitch-stable peaks without harmonics. Check the listed times "
                           "by ear before cutting.", sev))
    if weak:
        notes.append("Possible ringing (low confidence, could be sustained notes): "
                     + ", ".join(f"{e['freq_hz']:.0f} Hz ({e['note']})" for e in weak[:3]) + ".")

    # 6. Clipping
    clip = noise["clipping"]
    if clip["detected"]:
        sev = {"light": "low", "moderate": "medium", "severe": "high"}[clip["severity"]]
        msg = f"Clipping: {clip['events']} flat-topped peaks ({clip['events_per_minute']}/min)."
        if clip["below_full_scale"]:
            msg += " Peaks are below 0 dBFS, so it was probably clipped earlier and turned down."
        issue(sev, "damage", msg)
        chain.append(_step("De-clip", "declip", {"severity": clip["severity"]},
                           "Rebuilds flattened peaks. Severe clipping cannot be fully repaired; "
                           "re-record or re-export from the session if possible.",
                           "high" if clip["severity"] != "light" else "medium"))

    # 7. Noise reduction
    nf = noise["noise_floor"]
    if nf.get("recommend_reduction"):
        rec = nf["recommend_reduction"]
        issue("medium" if rec["strength"] != "light" else "low", "noise",
              f"Background noise ({nf['character'] or 'broadband'}) at {nf['noise_floor_dbfs']} dBFS, "
              f"{nf['snr_db']} dB below the signal.")
        chain.append(_step("Noise reduction", "denoise",
                           {"reduction_db": rec["reduction_db"], "strength": rec["strength"],
                            "learn_from": "quietest passages"},
                           "Use a spectral denoiser; go lighter if you hear watery artifacts.",
                           nf["confidence"]))

    # 8. EQ
    if eq.get("measured"):
        for z in eq["zones"]:
            issue("low", "tone", f"{z['verdict'].capitalize()} ({z['deviation_db']:+.1f} dB vs reference).")
        notes.extend(eq["notes"])
        if eq["bands"]:
            chain.append(_step("Corrective / tonal EQ", "eq", {"bands": eq["bands"]},
                               f"Moves the long-term spectrum about 75% of the way to the "
                               f"{eq['reference_curve']} reference. Treat as a starting point and "
                               "trust your ears.",
                               "medium"))

    # 9. De-esser
    sib = eq.get("sibilance", {})
    if sib.get("detected") and content == "speech":
        issue("medium", "tone", f"Sibilant bursts {sib['burst_excess_db']} dB above typical.")
        chain.append(_step("De-esser", "deesser",
                           {"freq_hz": sib["typical_freq_hz"], "reduction_db": 4},
                           "Sharp 's' sounds; dynamic control works better than static EQ.", "medium"))

    # 10. Dynamics
    chain.extend(_dynamics(loud, content, issue))

    # 11. Stereo fixes (after dynamics, before the limiter)
    if st.get("channels", 1) >= 2 and not st.get("dual_mono") and not st.get("polarity_inverted"):
        if abs(st["balance_db"]) > 1.5:
            side = "left" if st["balance_db"] > 0 else "right"
            issue("low", "stereo", f"Image leans {side} by {abs(st['balance_db']):.1f} dB.")
            chain.append(_step("Balance", "utility", {"pan_correction_db": -st["balance_db"]},
                               "Re-centre the image.", "medium"))
        if st["low_end_correlation"] < 0.5 or st["low_end_side_db"] > -10:
            issue("medium", "stereo", "Wide or out-of-phase low end (below 120 Hz).")
            chain.append(_step("Mono bass", "stereo_imager", {"mono_below_hz": 120},
                               "Out-of-phase bass weakens on mono speakers and clubs.", "medium"))
        if 0 <= st["correlation"] < 0.2:
            issue("low", "stereo", "Very wide image; check mono compatibility.")
    if st.get("dual_mono"):
        notes.append("Both channels are identical (dual mono). Exporting mono halves the file size "
                     "with no loss.")

    # 12. Loudness / limiter
    chain.append(_loudness(loud, tgt, issue))
    return issues, chain, notes


def _dynamics(loud, content, issue):
    lra = loud["loudness_range_lu"]
    plr = loud["plr_db"]
    thr = loud["short_term_median_lufs"]
    thr_s = f"{thr:.0f}" if math.isfinite(thr) else "about -20"
    steps = []
    if content == "speech":
        if lra > 12:
            issue("medium", "dynamics", f"Big level swings for speech (LRA {lra:.1f} LU).")
            steps.append(_step("Leveler", "leveler", {"target_range_lu": 6},
                               "Ride gain between quiet and loud speakers/phrases before compressing.",
                               "medium"))
        if lra > 6:
            steps.append(_step("Compressor", "compressor",
                               {"ratio": 4.0 if lra > 12 else 3.0, "threshold_dbfs": thr_s,
                                "attack_ms": 10, "release_ms": 100, "target_gain_reduction_db": "3-6"},
                               f"Even out speech dynamics (LRA {lra:.1f} LU; spoken word sits best at 4-8).",
                               "medium"))
    else:
        if plr is not None and plr < 8:
            issue("medium", "dynamics", f"Already heavily limited (peak-to-loudness {plr:.1f} dB).")
        elif plr is not None and plr > 16 or lra > 15:
            if content == "live" and lra > 15:
                steps.append(_step("Leveler", "leveler", {"target_range_lu": 10},
                                   "Large song-to-song or section level jumps.", "low"))
            steps.append(_step("Bus compressor", "compressor",
                               {"ratio": 2.0, "threshold_dbfs": thr_s, "attack_ms": 30,
                                "release": "auto", "target_gain_reduction_db": "1-2"},
                               f"Gentle glue: peaks stand {plr:.1f} dB above average loudness.",
                               "low"))
    return steps


def _loudness(loud, tgt, issue):
    integ, tp = loud["integrated_lufs"], loud["true_peak_dbtp"]
    if not math.isfinite(integ):
        issue("high", "level", "Too quiet to measure loudness (below -70 LUFS).")
        return _step("Gain", "utility", {}, "Raise the level, then re-analyze.", "high")
    gain =tgt["integrated_lufs"] - integ
    new_peak = tp + gain
    ceiling = tgt["true_peak_dbtp"]
    gr = max(0.0, new_peak - ceiling)
    if tp > ceiling:
        issue("medium", "level", f"True peak {tp:.1f} dBTP is over the {ceiling} dBTP ceiling; "
                                 "lossy encoding may distort.")
    if abs(gain) > 1:
        issue("low" if abs(gain) < 4 else "medium", "level",
              f"Loudness {integ:.1f} LUFS vs target {tgt['integrated_lufs']} LUFS ({gain:+.1f} dB).")
    reason = f"Reach {tgt['integrated_lufs']} LUFS for {tgt['description']}."
    if gr > 6:
        reason += (f" The limiter would need about {gr:.0f} dB of gain reduction, which tends to "
                   "sound squashed; compress earlier in the chain or choose a quieter target.")
        issue("medium", "dynamics", f"Hitting the target needs {gr:.0f} dB of limiting.")
    reason += " Re-measure after the earlier steps, since they change loudness."
    return _step("Loudness + true-peak limiter", "limiter",
                 {"input_gain_db": round(gain, 1), "ceiling_dbtp": ceiling,
                  "expected_gain_reduction_db": round(gr, 1), "lookahead_ms": 5, "release_ms": 100},
                 reason, "high")
