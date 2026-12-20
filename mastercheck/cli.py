"""Command line.

    mastercheck FILE...            analyze and print suggestions (same as `mastercheck analyze`)
    mastercheck render FILE        apply the suggested chain and write the processed file
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .analyze import CONTENT_TYPES, analyze_audio, analyze_file
from .audio import Audio, load
from .report import _clean, to_json, to_markdown
from .targets import LOUDNESS_TARGETS


def _common(p):
    p.add_argument("--content", choices=("auto",) + CONTENT_TYPES, default="auto",
                   help="what the recording is; sets reference curves and defaults (default: auto)")
    p.add_argument("--target", choices=list(LOUDNESS_TARGETS),
                   help="delivery loudness target (default: streaming for music, podcast for speech)")


def analyze_main(argv) -> int:
    p = argparse.ArgumentParser(
        prog="mastercheck",
        description="Analyze a recording and suggest feedback removal, EQ and mastering steps. "
                    "Use `mastercheck render FILE` to apply them.",
    )
    p.add_argument("files", nargs="+", help="audio files (wav, flac, aiff, mp3, m4a, ...)")
    _common(p)
    p.add_argument("--json", metavar="PATH", help="write the full JSON report (one file: PATH; several: a folder)")
    p.add_argument("--md", metavar="PATH", help="write the Markdown report (one file: PATH; several: a folder)")
    p.add_argument("--quiet", action="store_true", help="don't print the report")
    a = p.parse_args(argv)

    status = 0
    many = len(a.files) > 1
    for path in a.files:
        try:
            report = analyze_file(path, content=a.content, target=a.target)
        except Exception as e:  # report and keep going with the other files
            print(f"mastercheck: {path}: {e}", file=sys.stderr)
            status = 1
            continue
        md = to_markdown(report)
        if not a.quiet:
            print(md)
        for opt, ext, text in ((a.json, ".json", lambda: to_json(report)), (a.md, ".md", lambda: md)):
            if opt:
                out = Path(opt)
                if many:
                    out.mkdir(parents=True, exist_ok=True)
                    out = out / (Path(path).stem + ext)
                out.write_text(text(), encoding="utf-8")
    return status


def render_main(argv) -> int:
    from . import render as R
    from .preview import write_player

    p = argparse.ArgumentParser(
        prog="mastercheck render",
        description="Apply the suggested processing chain to a recording, hit the loudness target, "
                    "re-analyze the result and write a loudness-matched A/B preview.",
    )
    p.add_argument("file", help="audio file to process")
    p.add_argument("-o", "--output", help="output file (default: <name>.mastered.wav next to the input)")
    _common(p)
    p.add_argument("--chain", metavar="REPORT.json",
                   help="use the chain from a saved (and possibly hand-edited) JSON report instead of analyzing")
    p.add_argument("--skip", default="", metavar="STEPS",
                   help="comma-separated steps to leave out, by number, name or processor (e.g. 4,denoise)")
    p.add_argument("--bit-depth", choices=("16", "24", "32f"), default="24",
                   help="output format: 16-bit (dithered), 24-bit or 32-bit float (default: 24)")
    p.add_argument("--no-preview", action="store_true", help="don't write the A/B files")
    p.add_argument("--no-verify", action="store_true", help="don't re-analyze the processed file")
    p.add_argument("--quiet", action="store_true")
    a = p.parse_args(argv)
    say = (lambda m: None) if a.quiet else print

    src = Path(a.file)
    out = Path(a.output) if a.output else src.with_name(src.stem + ".mastered.wav")
    if out.resolve() == src.resolve():
        print("mastercheck: refusing to overwrite the input file", file=sys.stderr)
        return 2
    try:
        audio = load(str(src))
    except Exception as e:
        print(f"mastercheck: {src}: {e}", file=sys.stderr)
        return 1

    t0 = time.time()
    if a.chain:
        report = json.loads(Path(a.chain).read_text(encoding="utf-8"))
        say(f"Using the chain from {a.chain}")
    else:
        say(f"Analyzing {src.name} ...")
        report = analyze_audio(audio, content=a.content, target=a.target)
    skip = [s for s in a.skip.split(",") if s.strip()]
    say("Processing:")
    processed, steps = R.render(audio, report, skip=skip, log=say)
    out.parent.mkdir(parents=True, exist_ok=True)
    R.write_audio(out, processed.data, processed.fs, a.bit_depth)
    say(f"Wrote {out}")

    # A/B first, while the original is still needed; then let it go before
    # re-analyzing, so the two never sit in memory together with the analysis.
    preview = None
    if not a.no_preview:
        orig, ga, gb, level = R.ab_levels(audio, processed, report, skip=skip)
        if level is not None:
            base = out.with_suffix("")
            fa, fb = Path(f"{base}.A-original.wav"), Path(f"{base}.B-processed.wav")
            R.write_audio(fa, orig * 10 ** (ga / 20), audio.fs, "24")
            del orig
            R.write_audio(fb, processed.data * 10 ** (gb / 20), audio.fs, "24")
            preview = {"html": Path(f"{base}.ab.html").name, "a": fa.name, "b": fb.name,
                       "level_lufs": level}
    del audio

    check = None
    if not a.no_verify:
        say("Re-analyzing the result ...")
        check = R.verify(Audio(processed.data, processed.fs, path=str(out)), report)

    if preview:
        stats = []
        if check:
            b, af = check["before"], check["after"]
            stats = [
                ("Loudness (LUFS)", R._f(b["integrated_lufs"]), R._f(af["integrated_lufs"])),
                ("True peak (dBTP)", R._f(b["true_peak_dbtp"]), R._f(af["true_peak_dbtp"])),
                ("Feedback", ", ".join(f"{x} Hz" for x in b["feedback"]) or "none",
                 ", ".join(f"{x} Hz" for x in af["feedback"]) or "none"),
                ("Hum", "yes" if b["hum"] else "no", "yes" if af["hum"] else "no"),
                ("Clipped peaks", b["clipping_events"], af["clipping_events"]),
            ]
        html_path = out.with_suffix("").with_name(preview["html"])
        write_player(html_path, src.name, preview["a"], preview["b"], preview["level_lufs"], stats)
        say(f"Wrote A/B preview {html_path}")

    md = R.render_markdown(str(src), str(out), steps, check, report["target"], preview)
    base = out.with_suffix("")
    Path(f"{base}.render.md").write_text(md, encoding="utf-8")
    result = {"input": str(src), "output": str(out), "steps": steps, "preview": preview,
              "target": report["target"], "chain": report["chain"]}
    if check:
        result["before"], result["after"] = check["before"], check["after"]
    Path(f"{base}.render.json").write_text(json.dumps(_clean(result), indent=2), encoding="utf-8")
    say("")
    say(md)
    say(f"Finished in {time.time() - t0:.1f}s")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "render":
        return render_main(argv[1:])
    if argv and argv[0] == "analyze":
        argv = argv[1:]
    return analyze_main(argv)


if __name__ == "__main__":
    sys.exit(main())
