"""Build two synthetic demo recordings, analyze them and render the live one.

    python examples/make_demo.py [OUT_DIR]

clean_band.wav : chords + drums, nothing wrong with it beyond tone/level.
live_show.wav  : the same band with feedback at 2.5 kHz (twice) and 800 Hz,
                 60 Hz hum audible in a gap between songs, and heavy clipping.
"""
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests import synth  # noqa: E402
from mastercheck import cli  # noqa: E402
from mastercheck.analyze import analyze_file  # noqa: E402
from mastercheck.report import to_json, to_markdown  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo")
out.mkdir(parents=True, exist_ok=True)
fs = synth.FS

x = synth.band(60)
y = synth.add_feedback(x, 2512, 12, 15, peak_dbfs=-14)
y = synth.add_feedback(y, 2512, 40, 41.5, peak_dbfs=-16)
y = synth.add_feedback(y, 800, 25, 29, peak_dbfs=-18)
y[31 * fs:35 * fs] *= 0.005                                   # gap between songs
y = y + sum(synth.tone(60 * k, 60, 10 ** (-38 / 20) / k) for k in (1, 2, 3))
y = np.clip(y * 2.2, -1, 1)

for name, sig, content, subtype in (("clean_band", x, "music", "PCM_24"),
                                    ("live_show", y, "live", "PCM_16")):
    wav = out / f"{name}.wav"
    sf.write(wav, np.stack([sig, np.roll(sig, 12) * 0.95], 1), fs, subtype=subtype)
    report = analyze_file(str(wav), content=content)
    (out / f"{name}_report.md").write_text(to_markdown(report), encoding="utf-8")
    (out / f"{name}_report.json").write_text(to_json(report), encoding="utf-8")
    print(f"wrote {wav} and its reports")

# Phase 2: apply the suggested chain to the live recording (+ A/B preview)
cli.main(["render", str(out / "live_show.wav"), "--content", "live", "--quiet"])
print(f"rendered {out / 'live_show.mastered.wav'} (see live_show.mastered.render.md)")
