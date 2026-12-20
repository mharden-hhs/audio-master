import numpy as np
import pyloudnorm
import pytest
import soundfile as sf
from scipy import signal

from mastercheck import cli, dsp
from mastercheck.analyze import analyze_audio
from mastercheck.analyzers import feedback, loudness
from mastercheck.report import to_json, to_markdown

from . import synth
from .synth import FS


@pytest.fixture(scope="module")
def music():
    return synth.shaped_noise(12, "music")


def run(*channels, **kw):
    return analyze_audio(synth.audio(*channels), **kw)


# --- loudness ---------------------------------------------------------------

def test_integrated_loudness_matches_pyloudnorm(music):
    stereo = np.stack([music, np.roll(music, 1000) * 0.7], axis=1)
    ours = loudness.analyze(synth.audio(stereo[:, 0], stereo[:, 1]))["integrated_lufs"]
    ref = pyloudnorm.Meter(FS).integrated_loudness(stereo.astype(np.float64))
    assert ours == pytest.approx(ref, abs=0.1)


@pytest.mark.parametrize("fs", [44100, 48000, 96000])
def test_sine_reference_level(fs):
    # BS.1770: a 997 Hz sine at 0 dBFS in one channel reads -3.01 LUFS
    x = synth.tone(997, 5, 1.0, fs=fs)
    r = loudness.analyze(synth.audio(x, fs=fs))
    assert r["integrated_lufs"] == pytest.approx(-3.01, abs=0.05)


def test_true_peak_catches_intersample_peaks():
    # fs/4 sine at 45 degrees phase: samples sit at 0.707 of the real peak
    n = np.arange(48000)
    x = np.sin(np.pi / 2 * n + np.pi / 4).astype(np.float32)
    r = loudness.analyze(synth.audio(x))
    assert r["sample_peak_dbfs"] == pytest.approx(-3.01, abs=0.05)
    assert r["true_peak_dbtp"] > -0.5


# --- feedback ---------------------------------------------------------------

def test_detects_feedback(music):
    x = synth.add_feedback(music, 2480, 4.0, 7.0)
    r = run(x, content="music")
    real = [e for e in r["feedback"]["events"] if e["confidence"] in ("high", "medium")]
    assert len(real) == 1
    e = real[0]
    assert e["freq_hz"] == pytest.approx(2480, rel=0.01)
    assert e["occurrences"][0]["start_s"] == pytest.approx(4.0, abs=0.4)
    assert e["recommendation"]["gain_db"] <= -6
    assert any(s["name"] == "Feedback notches" for s in r["chain"])


def test_multiple_feedback_frequencies(music):
    x = synth.add_feedback(music, 630, 2.0, 5.0, peak_dbfs=-15)
    x = synth.add_feedback(x, 3150, 6.0, 9.0, peak_dbfs=-18)
    r = run(x, content="live")
    found = sorted(e["freq_hz"] for e in r["feedback"]["events"] if e["confidence"] != "low")
    assert found == [pytest.approx(630, rel=0.01), pytest.approx(3150, rel=0.01)]


def test_no_feedback_in_clean_material(music):
    r = run(music, content="music")
    assert not r["feedback"]["detected"]


def test_musical_notes_are_not_feedback(music):
    x = synth.add_note(music, 440, 1.0, 6.0, amp=0.3)                    # steady harmonic note
    x = synth.add_note(x, 330, 6.0, 11.0, amp=0.3, vibrato_cents=40)     # sung note with vibrato
    r = run(x, content="music")
    assert not r["feedback"]["detected"], r["feedback"]["events"]


# --- noise & damage ---------------------------------------------------------

def test_detects_60hz_hum(music):
    hum = sum(synth.tone(60 * k, 12, 10 ** (-30 / 20) / k) for k in (1, 2, 3, 4))
    r = run(music + hum, content="music")
    h = r["noise"]["hum"]
    assert h["detected"] and h["fundamental_hz"] == 60
    assert any(s["processor"] == "dehum" for s in r["chain"])
    # hum harmonics must not be reported as feedback too
    assert not any(abs(e["freq_hz"] % 60) < 2 for e in r["feedback"]["events"] if e["freq_hz"] < 400)


def test_quiet_hum_under_speech():
    x = synth.speech_like(15)
    hum = sum(synth.tone(60 * k, 15, 10 ** (-50 / 20) / k) for k in (1, 2, 3, 5))
    r = run(x + hum, content="speech")
    assert r["noise"]["hum"]["detected"] and r["noise"]["hum"]["fundamental_hz"] == 60


def test_detects_50hz_hum(music):
    hum = synth.tone(50, 12, 0.03) + synth.tone(150, 12, 0.02)
    assert run(music + hum, content="music")["noise"]["hum"]["fundamental_hz"] == 50


def test_no_hum_in_clean_material(music):
    assert not run(music, content="music")["noise"]["hum"]["detected"]


def test_clipping():
    x = np.clip(synth.tone(440, 5, 2.0), -1, 1)
    c = run(x, content="music")["noise"]["clipping"]
    assert c["detected"] and c["severity"] == "severe"
    clean = run(synth.tone(440, 5, 0.5), content="music")["noise"]["clipping"]
    assert not clean["detected"]


def test_clipped_then_turned_down():
    x = np.clip(synth.tone(440, 5, 2.0), -1, 1) * 0.5
    c = run(x, content="music")["noise"]["clipping"]
    assert c["detected"] and c["below_full_scale"]


def test_dc_offset(music):
    assert run(music + 0.02, content="music")["noise"]["dc_offset"]["detected"]
    assert not run(music, content="music")["noise"]["dc_offset"]["detected"]


def test_speech_noise_floor_and_hpf():
    x = synth.speech_like(15)
    noisy = x + synth.set_rms(np.random.default_rng(5).standard_normal(len(x)), -52)
    r = run(noisy, content="speech")
    nf = r["noise"]["noise_floor"]
    assert nf["recommend_reduction"] is not None
    assert nf["character"].startswith("hiss")
    steps = [s["processor"] for s in r["chain"]]
    assert "denoise" in steps and "filter" in steps
    assert steps.index("filter") < steps.index("denoise") < steps.index("limiter")


def test_edge_silence_trim(music):
    x = np.concatenate([np.zeros(FS * 5, np.float32), music, np.zeros(FS * 6, np.float32)])
    r = run(x, content="music")
    assert r["noise"]["edge_silence"]["leading_s"] == pytest.approx(5, abs=0.1)
    assert r["chain"][0]["name"] == "Trim and fade"


# --- EQ ---------------------------------------------------------------------

def test_balanced_material_needs_little_eq(music):
    r = run(music, content="music")
    assert all(abs(b["gain_db"]) <= 2 for b in r["eq"]["bands"]), r["eq"]["bands"]


def test_finds_muddy_low_mids(music):
    b, a = dsp.biquad("peak", 300, 8.0, 1.0, FS)
    muddy = signal.lfilter(b, a, music).astype(np.float32)
    eq = run(muddy, content="music")["eq"]
    cuts = [x for x in eq["bands"] if x["gain_db"] <= -3 and 200 <= x["freq_hz"] <= 450]
    assert cuts, eq["bands"]
    assert any(z["zone"] == "mud" for z in eq["zones"])


def test_dull_top_gets_high_shelf(music):
    b, a = dsp.biquad("highshelf", 4000, -9.0, 0.707, FS)
    dull = signal.lfilter(b, a, music).astype(np.float32)
    eq = run(dull, content="music")["eq"]
    assert any(x["gain_db"] > 2 and x["freq_hz"] > 2500 for x in eq["bands"]), eq["bands"]


def test_eq_limits(music):
    b, a = dsp.biquad("peak", 1000, 20.0, 1.0, FS)
    extreme = signal.lfilter(b, a, music).astype(np.float32)
    for band in run(extreme, content="music")["eq"]["bands"]:
        assert -6 <= band["gain_db"] <= 4


def test_band_limited_source_not_boosted(music):
    sos = signal.butter(8, 4000, fs=FS, output="sos")
    lowpassed = signal.sosfilt(sos, music).astype(np.float32)
    eq = run(lowpassed, content="music")["eq"]
    assert eq["notes"] and "band-limited" in eq["notes"][0]
    assert not any(x["freq_hz"] > 6000 and x["gain_db"] > 0 for x in eq["bands"])


# --- stereo -----------------------------------------------------------------

def test_inverted_polarity(music):
    r = run(music, -music, content="music")
    assert r["stereo"]["polarity_inverted"]
    assert r["chain"][0]["name"] == "Invert polarity of one channel"
    # analysis still works on the cancelled signal
    assert r["eq"]["measured"]


def test_dual_mono(music):
    r = run(music, music, content="music")
    assert r["stereo"]["dual_mono"]


def test_balance(music):
    r = run(music, music * 0.6 + 0.05 * synth.shaped_noise(12), content="music")
    assert r["stereo"]["balance_db"] > 3
    assert any(s["name"] == "Balance" for s in r["chain"])


# --- content, loudness target, chain ----------------------------------------

def test_classifier():
    assert run(synth.speech_like(15))["content"]["used"] == "speech"
    assert run(synth.shaped_noise(15))["content"]["used"] == "music"


def test_target_gain(music):
    r = run(music, content="music", target="streaming")
    lim = r["chain"][-1]
    assert lim["processor"] == "limiter"
    assert lim["params"]["input_gain_db"] == pytest.approx(-14 - r["loudness"]["integrated_lufs"], abs=0.1)


def test_silent_file():
    r = run(np.zeros(FS * 3, np.float32))
    assert r["issues"][0]["severity"] == "high"
    to_markdown(r)
    to_json(r)


def test_short_file():
    r = run(synth.shaped_noise(0.3))
    to_markdown(r)


# --- CLI end to end ---------------------------------------------------------

def test_cli(tmp_path, music):
    wav = tmp_path / "take.wav"
    x = synth.add_feedback(music, 1250, 3, 6)
    sf.write(wav, np.stack([x, x * 0.98], 1), FS, subtype="PCM_24")
    js, md = tmp_path / "r.json", tmp_path / "r.md"
    assert cli.main([str(wav), "--content", "live", "--json", str(js), "--md", str(md), "--quiet"]) == 0
    import json
    data = json.loads(js.read_text())
    assert data["feedback"]["events"][0]["freq_hz"] == pytest.approx(1250, rel=0.01)
    assert "Feedback notches" in md.read_text()


def test_cli_mp3_via_ffmpeg(tmp_path, music):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    wav, m4a = tmp_path / "a.wav", tmp_path / "a.m4a"
    sf.write(wav, music, FS)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), str(m4a)], check=True)
    assert cli.main([str(m4a), "--quiet"]) == 0


def test_cli_bad_file(tmp_path):
    bad = tmp_path / "x.wav"
    bad.write_text("not audio")
    assert cli.main([str(bad), "--quiet"]) == 1


def test_clip_run_across_chunk_boundary():
    from mastercheck.analyzers import noise
    x = np.zeros(dsp.CHUNK * 2, np.float32)
    x[dsp.CHUNK - 2: dsp.CHUNK + 3] = 1.0   # one 5-sample flat run straddling the boundary
    x[100:102] = 1.0                          # 2 samples: too short to count
    c = noise.clipping(synth.audio(x))
    assert c["events"] == 1


def test_no_rumble_flag_on_balanced_material(music):
    for content in ("music", "live"):
        r = run(music, content=content)
        assert not r["noise"]["rumble"]["detected"], content


def test_live_rumble():
    x = synth.shaped_noise(12, "live")
    sos = signal.butter(2, [18, 38], btype="band", fs=FS, output="sos")
    rumble = synth.set_rms(signal.sosfilt(sos, np.random.default_rng(3).standard_normal(len(x))), -14)
    r = run(x + rumble, content="live")
    assert r["noise"]["rumble"]["detected"]
    assert r["chain"][0]["params"]["freq_hz"] == 35


def test_hum_found_in_quiet_gap():
    loud = synth.shaped_noise(20, "music", level_dbfs=-14)
    loud[int(8 * FS):int(12 * FS)] *= 0.003            # a 4 s gap between songs
    hum = sum(synth.tone(60 * k, 20, 10 ** (-48 / 20) / k) for k in (1, 2, 3))
    h = run(loud + hum, content="live")["noise"]["hum"]
    assert h["detected"] and h["found_in"] == "quiet passages"


def test_eq_ignores_feedback_tone(music):
    x = synth.add_feedback(music, 2500, 1.0, 11.0, peak_dbfs=-10)
    r = run(x, content="music")
    assert not any(1800 < b["freq_hz"] < 3500 and b["gain_db"] < -2 for b in r["eq"]["bands"]), r["eq"]["bands"]


@pytest.fixture(scope="module")
def band():
    return synth.band(30)


def test_band_has_no_false_feedback_or_hum(band):
    r = run(band, content="music")
    assert r["feedback"]["events"] == [], r["feedback"]["events"]
    assert not r["noise"]["hum"]["detected"]   # quantized beat = lines every 2 Hz


def test_feedback_in_band(band):
    x = synth.add_feedback(band, 1600, 10, 13, peak_dbfs=-20)
    events = run(x, content="live")["feedback"]["events"]
    assert [e["freq_hz"] for e in events] == [pytest.approx(1600, rel=0.01)]
