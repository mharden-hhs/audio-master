"""Phase 4: genre curves, reference-track matching and preset export."""
import csv
import io
import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import soundfile as sf
from scipy import signal

from mastercheck import cli, dsp, presets, reference
from mastercheck.analyze import analyze_audio
from mastercheck.audio import Audio
from mastercheck.report import to_markdown
from tests import synth

FS = synth.FS


def stereo(x, name="x.wav"):
    return Audio(np.column_stack([x, x * 0.97]).astype(np.float32), FS, path=name)


@pytest.fixture(scope="module")
def mix():
    return synth.set_rms(synth.band(20), -18)


def low_gain(report, below=150):
    return sum(b["gain_db"] for b in report["eq"]["bands"] if b["freq_hz"] < below)


# --- genre curves --------------------------------------------------------------------

def test_genre_curve_changes_the_eq(mix):
    hip = analyze_audio(stereo(mix), curve="hiphop")
    cla = analyze_audio(stereo(mix), curve="classical")
    assert hip["eq"]["reference_curve"] == "hiphop" and cla["eq"]["reference_curve"] == "classical"
    assert hip["content"]["used"] == "music"
    assert low_gain(hip) > low_gain(cla) + 4
    assert "hiphop reference" in next(s["reason"] for s in hip["chain"] if s["name"].startswith("Corrective"))


def test_bad_curve_options(mix):
    with pytest.raises(ValueError):
        analyze_audio(stereo(mix), curve="polka")
    with pytest.raises(ValueError):
        analyze_audio(stereo(mix), curve="rock", reference=stereo(mix))


# --- reference matching -------------------------------------------------------------

def test_reference_brighter_track_suggests_treble_boost(mix):
    b, a = dsp.biquad("highshelf", 3000, 6, 0.7, FS)
    ref = stereo(signal.lfilter(b, a, mix) * 1.6, "bright.wav")
    r = analyze_audio(stereo(mix), reference=ref)
    prof = r["reference"]["profile"]
    assert r["target"]["name"] == "reference"
    assert r["target"]["integrated_lufs"] == pytest.approx(prof["loudness"]["integrated_lufs"], abs=0.1)
    assert r["eq"]["reference_curve"] == "reference track (bright.wav)"
    top = [x for x in r["eq"]["bands"] if x["freq_hz"] > 2500]
    assert top and all(x["gain_db"] > 0 for x in top)
    assert not [x for x in r["eq"]["bands"] if x["freq_hz"] < 1000 and abs(x["gain_db"]) > 2]
    md = to_markdown(r)
    assert "Compared with the reference: bright.wav" in md


def test_reference_explicit_target_wins(mix):
    r = analyze_audio(stereo(mix), reference=stereo(mix * 2), target="broadcast-eu")
    assert r["target"]["name"] == "broadcast-eu"


def test_matching_itself_needs_nothing(mix):
    r = analyze_audio(stereo(mix), reference=reference.profile(stereo(mix)))
    assert r["eq"]["balance_error_db"] < 1 and r["eq"]["bands"] == []
    assert abs(r["reference"]["loudness_diff_lu"]) < 0.1


def test_reference_dynamics_note(mix):
    squashed = np.tanh(mix * 12) * 0.9  # very compressed, loud reference
    r = analyze_audio(stereo(mix), reference=stereo(squashed, "loud.wav"))
    notes = " ".join(r["reference"]["notes"])
    assert "more dynamic than loud.wav" in notes
    assert r["reference"]["plr_diff_db"] > 3
    assert "very loud" in notes and any("loud.wav" in n for n in r["notes"])


def test_band_limited_reference_stops_eq_at_its_cutoff(mix):
    sos = signal.butter(24, 11000, fs=FS, output="sos")  # steep, like a lossy encoder's low-pass
    ref = stereo(signal.sosfilt(sos, mix), "mp3ish.wav")
    prof = reference.profile(ref)
    assert prof["range_hz"][1] < 14000
    r = analyze_audio(stereo(mix), reference=prof)
    assert not [b for b in r["eq"]["bands"] if b["freq_hz"] > 12000 and b["gain_db"] < 0]
    assert any("little content above" in n for n in r["reference"]["notes"])


def test_silent_reference_is_an_error():
    with pytest.raises(ValueError):
        reference.profile(stereo(np.zeros(FS * 4)))


# --- presets --------------------------------------------------------------------------

CHAIN = [
    {"name": "High-pass filter", "processor": "filter", "order": 1,
     "params": {"type": "highpass", "freq_hz": 80, "slope_db_per_oct": 18}},
    {"name": "De-hum", "processor": "dehum", "order": 2, "params": {"fundamental_hz": 60, "harmonics": 3, "q": 30}},
    {"name": "Feedback notches", "processor": "eq", "order": 3, "params": {"bands": [
        {"type": "dynamic_notch", "freq_hz": 2512, "gain_db": -30, "q": 24,
         "occurrences": [{"start_s": 12, "end_s": 15}]}]}},
    {"name": "Corrective / tonal EQ", "processor": "eq", "order": 4, "params": {"bands": [
        {"type": "lowshelf", "freq_hz": 100, "gain_db": -3, "q": 0.71},
        {"type": "peak", "freq_hz": 4000, "gain_db": 3, "q": 1.0}]}},
    {"name": "Bus compressor", "processor": "compressor", "order": 5,
     "params": {"ratio": 2.0, "threshold_dbfs": "-18", "attack_ms": 30, "release": "auto",
                "target_gain_reduction_db": "1-2"}},
    {"name": "Loudness + true-peak limiter", "processor": "limiter", "order": 6,
     "params": {"input_gain_db": 2.0, "ceiling_dbtp": -1.0, "lookahead_ms": 5, "release_ms": 100}},
]
TARGET = {"name": "streaming", "integrated_lufs": -14.0, "true_peak_dbtp": -1.0, "description": "Streaming"}


def test_filters_and_response():
    fl = presets.filters(CHAIN, fs=FS)
    assert [f["kind"] for f in fl] == ["highpass", "notch", "notch", "notch", "peak", "lowshelf", "peak"]
    assert fl[4]["dynamic"]
    resp = presets.response_db(fl, FS, [4000, 60, 2512])
    assert resp[0] == pytest.approx(3, abs=0.3)
    assert resp[1] < -20            # the hum notch
    assert resp[2] > -3             # the dynamic notch isn't static
    skipped = presets.filters(CHAIN, skip=["dehum", "1"], fs=FS)
    assert [f["kind"] for f in skipped] == ["peak", "lowshelf", "peak"]


def test_apo_format():
    text = presets.to_apo(presets.filters(CHAIN, fs=FS), FS, "song.wav")
    lines = [ln for ln in text.splitlines() if ln.startswith("Filter")]
    assert lines[0].startswith("Filter 1: ON HPQ Fc 80 Hz Q 1.307")  # 18 dB/oct -> 4th order
    assert lines[1].startswith("Filter 2: ON HPQ Fc 80 Hz Q 0.541")
    assert "Filter 3: ON NO Fc 60 Hz Q 30" in lines
    assert any(ln.startswith("Filter 6: OFF PK Fc 2512 Hz Gain -30.0 dB") for ln in lines)
    assert any("ON LSC Fc 100 Hz Gain -3.0 dB Q 0.71" in ln for ln in lines)
    pre = [ln for ln in text.splitlines() if ln.startswith("Preamp:")][0]
    assert float(pre.split()[1]) <= -2.5  # covers the +3 dB boost


def test_audacity_curve_parses():
    root = ET.fromstring(presets.to_audacity(presets.filters(CHAIN, fs=FS), FS, "song.wav").split("\n", 1)[1])
    pts = root.find("curve").findall("point")
    f = np.array([float(p.get("f")) for p in pts])
    d = np.array([float(p.get("d")) for p in pts])
    assert len(pts) > 100 and np.all(np.diff(f) > 0)
    assert d[np.argmin(abs(f - 4000))] == pytest.approx(3, abs=0.4)
    assert d[np.argmin(abs(f - 120))] > -6      # narrow hum notches stay out of the curve
    full = presets.response_db(presets.filters(CHAIN, fs=FS), FS, [120.0])[0]
    assert full < -20


def test_csv_sheet_and_json(tmp_path):
    paths = presets.export(CHAIN, tmp_path / "song.preset", fs=FS, title="song.wav", target=TARGET)
    assert sorted(p.name for p in paths) == sorted(f"song.preset{s}" for s in presets.FORMATS.values())
    rows = list(csv.DictReader(io.StringIO((tmp_path / "song.preset.eq.csv").read_text())))
    assert len(rows) == 7 and rows[4]["type"] == "dynamic_notch" and rows[4]["active_times"] == "12.0-15.0 s"
    assert float(rows[6]["bandwidth_oct"]) == pytest.approx(1.39, abs=0.01)  # Q 1.0
    sheet = (tmp_path / "song.preset.settings.md").read_text()
    for s in ("## 1. High-pass filter", "ratio 2.0:1", "ceiling -1.0 dBTP", "-14.0 LUFS", "dynamic EQ band"):
        assert s in sheet
    js = json.loads((tmp_path / "song.preset.preset.json").read_text())
    assert js["sample_rate"] == FS and len(js["filters"]) == 7 and len(js["steps"]) == 6
    with pytest.raises(ValueError):
        presets.export(CHAIN, tmp_path / "x", ["fabfilter"])


def test_from_saved_render_includes_recheck_notches():
    render = {"input": "song.wav", "sample_rate": 44100, "chain": CHAIN, "target": TARGET, "steps": [
        {"name": "De-hum", "status": "skipped"},
        {"name": "Feedback re-check 1: notched 800 Hz", "status": "applied", "order": None,
         "bands": [{"type": "dynamic_notch", "freq_hz": 800, "gain_db": -20, "q": 24,
                    "occurrences": [{"start_s": 1, "end_s": 2}]}]}]}
    saved = presets.from_saved(render)
    assert saved["fs"] == 44100 and saved["skip"] == ["De-hum"] and saved["title"] == "song.wav"
    names = [s["name"] for s in saved["chain"]]
    assert names.index("Feedback re-check 1: notched 800 Hz") == names.index("Loudness + true-peak limiter") - 1
    fl = presets.filters(saved["chain"], saved["skip"], saved["fs"])
    assert 800 in [f["freq_hz"] for f in fl] and 60 not in [f["freq_hz"] for f in fl]
    with pytest.raises(ValueError):
        presets.from_saved({"no": "chain"})


def test_cli_export_and_curve(tmp_path, mix):
    wav = tmp_path / "mix.wav"
    sf.write(wav, np.column_stack([mix, mix]), FS, subtype="PCM_24")
    assert cli.main(["export", str(wav), "--curve", "edm", "--format", "apo,sheet"]) == 0
    assert (tmp_path / "mix.preset.apo.txt").exists() and (tmp_path / "mix.preset.settings.md").exists()
    assert "edm reference" in (tmp_path / "mix.preset.settings.md").read_text()
    rep = tmp_path / "mix.json"
    assert cli.main([str(wav), "--reference", str(wav), "--quiet", "--json", str(rep)]) == 0
    data = json.loads(rep.read_text())
    assert data["target"]["name"] == "reference" and data["reference"]["name"] == "mix.wav"
    assert cli.main(["export", str(rep), "-o", str(tmp_path / "out" / "p"), "--format", "csv"]) == 0
    assert (tmp_path / "out" / "p.eq.csv").exists()
    assert cli.main(["export", str(rep), "--format", "nope"]) == 1
