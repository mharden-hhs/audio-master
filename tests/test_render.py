import json

import numpy as np
import pytest
import soundfile as sf
from scipy import signal

from mastercheck import cli, dsp
from mastercheck.analyze import analyze_audio
from mastercheck.analyzers import loudness, stereo
from mastercheck.audio import Audio, load
from mastercheck.processors import PROCESSORS, _number
from mastercheck.render import ab_pair, render, select_steps

from . import synth
from .synth import FS


def tone_level(x, f, t0=None, t1=None, fs=FS):
    """Level (dB) of the strongest bin near f, in a time window, channel 0."""
    x = x if x.ndim == 1 else x[:, 0]
    seg = x[int((t0 or 0) * fs): int(t1 * fs) if t1 else None].astype(np.float64)
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
    fr = np.fft.rfftfreq(len(seg), 1 / fs)
    return float(dsp.power_db(spec[(fr > f - 3) & (fr < f + 3)].max()))


def apply(name, x, params, ctx=None):
    x = x if x.ndim == 2 else x[:, None]
    return PROCESSORS[name](x.astype(np.float32), FS, params, ctx or {"time_offset_s": 0.0})


def test_number_parsing():
    assert _number("3-6") == 4.5
    assert _number("about -20") == -20
    assert _number(-18) == -18
    assert _number("auto", 7) == 7


def test_highpass():
    x = synth.tone(20, 4, 0.3) + synth.tone(1000, 4, 0.3)
    y = apply("filter", x, {"type": "highpass", "freq_hz": 80, "slope_db_per_oct": 18})
    assert tone_level(x, 20) - tone_level(y, 20) > 30
    assert abs(tone_level(x, 1000) - tone_level(y, 1000)) < 0.2


def test_dehum():
    hum = sum(synth.tone(60 * k, 6, 0.05 / k) for k in (1, 2, 3, 4))
    x = hum + synth.tone(1000, 6, 0.2)
    y = apply("dehum", x, {"fundamental_hz": 60, "harmonics": 4, "q": 30})
    for k in (1, 2, 3, 4):
        assert tone_level(x, 60 * k, t0=1) - tone_level(y, 60 * k, t0=1) > 25
    assert abs(tone_level(x, 1000) - tone_level(y, 1000)) < 0.2


def test_static_and_dynamic_notch(music=None):
    x = synth.shaped_noise(12, "music") + synth.tone(2500, 12, 0.2)
    static = apply("eq", x, {"bands": [{"type": "notch", "freq_hz": 2500, "q": 16, "gain_db": -24}]})
    assert tone_level(x, 2500, t0=1) - tone_level(static, 2500, t0=1) > 20
    occ = [{"start_s": 5.0, "end_s": 8.0}]
    dyn = apply("eq", x, {"bands": [{"type": "dynamic_notch", "freq_hz": 2500, "q": 16, "gain_db": -24,
                                     "occurrences": occ}]})
    assert tone_level(x, 2500, 5.5, 7.5) - tone_level(dyn, 2500, 5.5, 7.5) > 20
    np.testing.assert_array_equal(dyn[: 4 * FS], x[: 4 * FS, None])  # untouched outside the window


def test_dynamic_notch_follows_trim():
    x = synth.tone(2500, 10, 0.2)
    ctx = {"time_offset_s": 0.0}
    trimmed = apply("edit", x, {"trim_start_s": 2.0}, ctx)
    occ = [{"start_s": 6.0, "end_s": 8.0}]  # times in the original file
    y = apply("eq", trimmed, {"bands": [{"type": "dynamic_notch", "freq_hz": 2500, "q": 16,
                                         "gain_db": -24, "occurrences": occ}]}, ctx)
    assert tone_level(y, 2500, 4.5, 5.5) < tone_level(trimmed, 2500, 4.5, 5.5) - 15  # 6.5-7.5 s originally
    assert tone_level(y, 2500, 1.0, 2.0) == pytest.approx(tone_level(trimmed, 2500, 1.0, 2.0), abs=0.1)


def _declip_errors(clean):
    clipped = np.clip(clean, -1, 1).astype(np.float32)
    y = apply("declip", clipped, {"severity": "severe"})[:, 0]
    rms = lambda d: float(np.sqrt(np.mean(d.astype(np.float64) ** 2)))
    return rms(clipped - clean), rms(y - clean), y


def test_declip_restores_tonal_peaks():
    err_clip, err_fix, y = _declip_errors(synth.tone(220, 2, 1.0) * 1.3 + synth.tone(1370, 2, 0.1))
    assert err_fix < 0.6 * err_clip
    assert 1.2 < np.abs(y).max() < 1.5      # true peak is 1.4
    err_clip, err_fix, _ = _declip_errors(synth.tone(220, 2, 1.6))
    assert err_fix < 0.4 * err_clip


@pytest.mark.parametrize("make", [lambda: synth.shaped_noise(3, "music", level_dbfs=-12) * 2.0,
                                  lambda: synth.band(6) * 3.0])
def test_declip_never_makes_dense_material_worse(make):
    err_clip, err_fix, y = _declip_errors(make())
    assert err_fix <= 1.05 * err_clip
    assert np.abs(y).max() <= 2.0 + 1e-6    # capped at +6 dB over the clip level


def test_denoise():
    speech = synth.speech_like(15)
    noise = synth.set_rms(np.random.default_rng(9).standard_normal(len(speech)), -50)
    y = apply("denoise", speech + noise, {"reduction_db": 12})[:, 0]
    gap = slice(int(2.4 * FS), int(2.9 * FS))  # inside a pause in speech_like()
    talk = slice(int(0.1 * FS), int(2.1 * FS))
    rms = lambda a: dsp.amp_db(np.sqrt(np.mean(a.astype(np.float64) ** 2)))
    assert rms((speech + noise)[gap]) - rms(y[gap]) > 8
    assert abs(rms((speech + noise)[talk]) - rms(y[talk])) < 1.5


def test_compressor_reduces_range():
    x = synth.shaped_noise(20, "speech", level_dbfs=-30)
    x[int(5 * FS):int(10 * FS)] *= 6  # a section 15.6 dB louder
    x[int(15 * FS):int(18 * FS)] *= 4
    y = apply("compressor", x, {"ratio": 4, "attack_ms": 10, "release_ms": 100,
                                "target_gain_reduction_db": "3-6"})
    before = loudness.analyze(Audio(x[:, None], FS))["loudness_range_lu"]
    after = loudness.analyze(Audio(y, FS))["loudness_range_lu"]
    assert after < before - 4


def test_leveler():
    x = synth.speech_like(40)
    x[int(20 * FS):] *= 0.2  # second speaker 14 dB quieter
    y = apply("leveler", x, {"target_range_lu": 6})
    before = loudness.analyze(Audio(x[:, None], FS))["loudness_range_lu"]
    after = loudness.analyze(Audio(y, FS))["loudness_range_lu"]
    assert after < before - 5


def test_deesser():
    lp = signal.butter(4, 3000, fs=FS, output="sos")  # real voices roll off steeply above ~3 kHz
    speech = signal.sosfilt(lp, synth.speech_like(10)).astype(np.float32)
    sos = signal.butter(4, [5500, 8500], "band", fs=FS, output="sos")
    burst = signal.sosfilt(sos, np.random.default_rng(2).standard_normal(len(speech)))
    env = np.zeros(len(speech))
    for t in np.arange(0.5, 10, 1.5):
        env[int(t * FS):int((t + 0.08) * FS)] = 1
    x = (speech + synth.set_rms(burst, -20) * env).astype(np.float32)
    y = apply("deesser", x, {"freq_hz": 7000, "reduction_db": 6})[:, 0]
    bursts = env > 0
    hi = lambda a: signal.sosfilt(sos, a.astype(np.float64))
    assert dsp.amp_db(np.std(hi(x)[bursts])) - dsp.amp_db(np.std(hi(y)[bursts])) > 3
    calm = ~bursts
    assert abs(dsp.amp_db(np.std(x[calm])) - dsp.amp_db(np.std(y[calm]))) < 1


def test_limiter_true_peak_and_transparency():
    x = synth.shaped_noise(10, "music", level_dbfs=-12)
    y = apply("limiter", x, {"input_gain_db": 6, "ceiling_dbtp": -1.0})
    assert loudness.true_peak(y) <= 10 ** (-1.0 / 20) + 1e-6
    assert analyze_audio(Audio(y, FS), content="music")["noise"]["clipping"]["events"] == 0
    quiet = synth.shaped_noise(5, "music", level_dbfs=-30)
    np.testing.assert_allclose(apply("limiter", quiet, {"input_gain_db": 0, "ceiling_dbtp": -1}),
                               quiet[:, None], atol=1e-7)


def test_mono_bass():
    rng = np.random.default_rng(4)
    low = signal.sosfilt(signal.butter(4, 90, fs=FS, output="sos"), rng.standard_normal(10 * FS))
    high = signal.sosfilt(signal.butter(4, 2000, "high", fs=FS, output="sos"), rng.standard_normal((10 * FS, 2)), axis=0)
    low2 = signal.sosfilt(signal.butter(4, 90, fs=FS, output="sos"), rng.standard_normal(10 * FS))
    # bass that is partly out of phase between the channels, plus wide highs
    x = np.stack([low + 0.8 * low2, low - 0.8 * low2], axis=1) * 0.3 + high * 0.1
    y = apply("stereo_imager", x.astype(np.float32), {"mono_below_hz": 120})
    s = stereo.analyze(Audio(y, FS))
    assert stereo.analyze(Audio(x.astype(np.float32), FS))["low_end_correlation"] < 0.3
    assert s["low_end_correlation"] > 0.95
    hp = signal.butter(4, 1000, "high", fs=FS, output="sos")
    side_hi_x = signal.sosfilt(hp, x[:, 0] - x[:, 1])
    side_hi_y = signal.sosfilt(hp, y[:, 0] - y[:, 1])
    assert np.std(side_hi_y) == pytest.approx(np.std(side_hi_x), rel=0.02)  # highs keep their width


def test_utility_polarity_and_balance():
    x = synth.shaped_noise(5)
    y = apply("utility", np.stack([x, -x], 1), {"channel": "right"})
    np.testing.assert_allclose(y[:, 0], y[:, 1])
    z = apply("utility", np.stack([x, x * 0.5], 1), {"pan_correction_db": -6.02})
    assert stereo.analyze(Audio(np.stack([z[:, 0], z[:, 1] * 1.0001], 1), FS))["balance_db"] == pytest.approx(0, abs=0.05)


# --- render ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def live_show():
    x = synth.band(30)
    y = synth.add_feedback(x, 2512, 6, 9, peak_dbfs=-16)
    y = synth.add_feedback(y, 800, 15, 18, peak_dbfs=-18)
    y[20 * FS:23 * FS] *= 0.005
    y = y + sum(synth.tone(60 * k, 30, 10 ** (-40 / 20) / k) for k in (1, 2, 3))
    y = np.clip(y * 1.8, -1, 1)
    return synth.audio(y, np.roll(y, 12) * 0.95)


def test_render_fixes_live_show(live_show):
    report = analyze_audio(live_show, content="live")
    out, steps = render(live_show, report)
    after = analyze_audio(out, content="live", target=report["target"]["name"])
    L = after["loudness"]
    assert L["integrated_lufs"] == pytest.approx(-14.0, abs=0.3)
    assert L["true_peak_dbtp"] <= -1.0 + 1e-3
    assert not [e for e in after["feedback"]["events"] if e["confidence"] != "low"]
    assert not after["noise"]["hum"]["detected"]
    assert after["noise"]["clipping"]["events"] == 0
    assert not [i for i in after["issues"] if i["severity"] == "high"]
    assert all(s["status"] == "applied" for s in steps)


def test_render_leaves_clean_audio_alone():
    x = synth.shaped_noise(10, "music", level_dbfs=-20)
    a = synth.audio(x, np.roll(x, 12))
    report = analyze_audio(a, content="music", target="streaming")
    out, steps = render(a, report)
    names = [s["name"] for s in steps]
    assert set(names) <= {"Corrective / tonal EQ", "Loudness + true-peak limiter"}, names
    eq = next((s for s in report["chain"] if s["processor"] == "eq"), None)
    assert eq is None or all(abs(b["gain_db"]) <= 2 for b in eq["params"]["bands"])
    corr = np.corrcoef(out.data[:, 0], a.data[:, 0])[0, 1]
    assert corr > 0.98


def test_skip_steps(live_show):
    report = analyze_audio(live_show, content="live")
    second = report["chain"][1]
    run, skipped = select_steps(report["chain"], ["dehum", str(second["order"])])
    assert {s["processor"] for s in skipped} == {"dehum", second["processor"]}
    assert len(run) == len(report["chain"]) - 2
    _, steps = render(live_show, report, skip=["dehum"])
    assert [s["name"] for s in steps if s["status"] == "skipped"] == ["De-hum"]


def test_ab_pair_is_loudness_matched(live_show):
    report = analyze_audio(live_show, content="live")
    out, _ = render(live_show, report)
    a, b, level = ab_pair(live_show, out, report)
    la = loudness.analyze(Audio(a, FS))["integrated_lufs"]
    lb = loudness.analyze(Audio(b, FS))["integrated_lufs"]
    assert la == pytest.approx(lb, abs=0.1) and la == pytest.approx(level, abs=0.1)
    assert loudness.true_peak(a) <= 10 ** (-1 / 20) * 1.001


def test_cli_render(tmp_path, live_show):
    src = tmp_path / "gig.wav"
    sf.write(src, live_show.data, FS, subtype="PCM_24")
    assert cli.main(["render", str(src), "--content", "live", "--quiet", "--bit-depth", "16"]) == 0
    out = tmp_path / "gig.mastered.wav"
    assert sf.info(out).subtype == "PCM_16"
    for suffix in (".A-original.wav", ".B-processed.wav", ".ab.html", ".render.md", ".render.json"):
        assert (tmp_path / f"gig.mastered{suffix}").exists(), suffix
    result = json.loads((tmp_path / "gig.mastered.render.json").read_text())
    assert result["after"]["feedback"] == []
    assert result["after"]["integrated_lufs"] == pytest.approx(-14, abs=0.3)


def test_cli_render_from_edited_report(tmp_path, live_show):
    src = tmp_path / "gig.wav"
    sf.write(src, live_show.data, FS, subtype="PCM_24")
    rep = tmp_path / "r.json"
    assert cli.main([str(src), "--content", "live", "--json", str(rep), "--quiet"]) == 0
    data = json.loads(rep.read_text())
    data["target"] = {"name": "podcast", "integrated_lufs": -16.0, "true_peak_dbtp": -1.0,
                      "description": "edited"}
    data["chain"][-1]["params"]["ceiling_dbtp"] = -1.0
    rep.write_text(json.dumps(data))
    out = tmp_path / "custom.wav"
    assert cli.main(["render", str(src), "--chain", str(rep), "-o", str(out), "--quiet",
                     "--no-preview", "--no-verify"]) == 0
    assert loudness.analyze(load(str(out)))["integrated_lufs"] == pytest.approx(-16, abs=0.3)
    assert not (tmp_path / "custom.ab.html").exists()


def test_cli_render_refuses_to_overwrite_input(tmp_path):
    src = tmp_path / "a.wav"
    sf.write(src, synth.shaped_noise(3), FS)
    assert cli.main(["render", str(src), "-o", str(src), "--quiet"]) == 2


def test_limiter_ceiling_holds_on_many_signals():
    # Each call draws new noise; inter-sample overshoot used to slip past on some of them.
    for k in range(8):
        x = synth.shaped_noise(4, "music", level_dbfs=-14 + k)
        y = apply("limiter", x, {"input_gain_db": 4 + k, "ceiling_dbtp": -1.0})
        assert loudness.true_peak(y) <= 10 ** (-1.0 / 20) + 1e-6, k
