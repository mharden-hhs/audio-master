"""Command line.

    mastercheck FILE...            analyze and print suggestions (same as `mastercheck analyze`)
    mastercheck render FILE        apply the suggested chain and write the processed file
    mastercheck export FILE        write EQ presets and a settings sheet
    mastercheck ui                 open the web UI
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

from .analyze import CONTENT_TYPES, analyze_audio, analyze_file
from .audio import Audio, load
from .report import _clean, to_json, to_markdown
from .targets import CURVE_NAMES, GENRE_CURVES, LOUDNESS_TARGETS


def _common(p):
    p.add_argument("--content", choices=("auto",) + CONTENT_TYPES, default="auto",
                   help="what the recording is; sets reference curves and defaults (default: auto)")
    p.add_argument("--target", choices=list(LOUDNESS_TARGETS),
                   help="delivery loudness target (default: streaming for music, podcast for speech, "
                        "or the reference track's loudness with --reference)")
    p.add_argument("--curve", choices=CURVE_NAMES, metavar="NAME",
                   help="reference EQ curve: music, speech, live, or a genre: " + ", ".join(GENRE_CURVES))
    p.add_argument("--reference", metavar="TRACK",
                   help="a finished track to match: its tonal balance becomes the EQ target and its "
                        "loudness the level target")


def _reference(a):
    """Measure --reference once (shared across files); None if not given."""
    if not getattr(a, "reference", None):
        return None
    if a.curve:
        raise SystemExit("mastercheck: use either --curve or --reference, not both")
    from .reference import profile
    try:
        return profile(a.reference)
    except Exception as e:
        raise SystemExit(f"mastercheck: reference {a.reference}: {e}")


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
    ref = _reference(a)

    status = 0
    many = len(a.files) > 1
    for path in a.files:
        try:
            report = analyze_file(path, content=a.content, target=a.target, curve=a.curve, reference=ref)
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
        report = analyze_audio(audio, content=a.content, target=a.target, curve=a.curve,
                               reference=_reference(a))
    skip = [s for s in a.skip.split(",") if s.strip()]
    del audio  # render_to_files reloads it, so it can free it before re-analysis
    result, _ = R.render_to_files(src, report, out, skip=skip, bit_depth=a.bit_depth,
                                  preview=not a.no_preview, check=not a.no_verify, log=say,
                                  source_name=src.name)
    md = result["markdown"]
    say("")
    say(md)
    say(f"Finished in {time.time() - t0:.1f}s")
    return 0


def export_main(argv) -> int:
    from . import presets

    p = argparse.ArgumentParser(
        prog="mastercheck export",
        description="Write the suggested chain as presets: an Equalizer APO config, an Audacity EQ "
                    "curve, a CSV of filters, a settings sheet for any DAW, and JSON.",
    )
    p.add_argument("input", help="an audio file (analyzed first), a saved report (--json), "
                                 "or a .render.json from `mastercheck render`")
    p.add_argument("-o", "--output", metavar="BASE",
                   help="output path without extension (default: next to the input, <name>.preset)")
    p.add_argument("--format", default="all",
                   help=f"comma-separated: {', '.join(presets.FORMATS)} (default: all)")
    p.add_argument("--skip", default="", metavar="STEPS", help="steps to leave out, by number, name or processor")
    _common(p)
    a = p.parse_args(argv)
    src = Path(a.input)
    try:
        if src.suffix.lower() == ".json":
            saved = presets.from_saved(json.loads(src.read_text(encoding="utf-8")))
        else:
            report = analyze_file(str(src), content=a.content, target=a.target, curve=a.curve,
                                  reference=_reference(a))
            saved = presets.from_saved(report)
        formats = list(presets.FORMATS) if a.format == "all" else [f.strip() for f in a.format.split(",") if f.strip()]
        skip = saved["skip"] + [s for s in a.skip.split(",") if s.strip()]
        stem = src.name.split(".")[0] if src.suffix.lower() == ".json" else src.stem
        base = Path(a.output) if a.output else src.with_name(stem + ".preset")
        paths = presets.export(saved["chain"], base, formats, skip=skip, fs=saved["fs"],
                               title=saved["title"], target=saved["target"])
    except (OSError, ValueError) as e:
        print(f"mastercheck: {e}", file=sys.stderr)
        return 1
    for path in paths:
        print(f"wrote {path}")
    return 0


def ui_main(argv) -> int:
    import webbrowser

    from .web.server import make_server

    p = argparse.ArgumentParser(prog="mastercheck ui",
                                description="Open the mastercheck web UI in your browser.")
    p.add_argument("--port", type=int, default=8765, help="port (default 8765; 0 picks a free one)")
    p.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default 127.0.0.1: this computer only)")
    p.add_argument("--workspace", default=str(Path.home() / ".mastercheck" / "sessions"),
                   help="folder for uploads and results (default ~/.mastercheck/sessions)")
    p.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    a = p.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: the UI has no login. Anyone who can reach this address can upload files "
              "and read your results.", file=sys.stderr)
    try:
        httpd = make_server(Path(a.workspace).expanduser(), a.host, a.port)
    except OSError as e:
        print(f"mastercheck: can't listen on {a.host}:{a.port}: {e} (try --port 0)", file=sys.stderr)
        return 1
    host, port = httpd.server_address[:2]
    url = f"http://{'localhost' if host in ('127.0.0.1', '::1') else host}:{port}/"
    print(f"mastercheck UI at {url}  (workspace: {a.workspace})  Ctrl+C to stop")
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        httpd.server_close()
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "render":
        return render_main(argv[1:])
    if argv and argv[0] == "ui":
        return ui_main(argv[1:])
    if argv and argv[0] == "export":
        return export_main(argv[1:])
    if argv and argv[0] == "analyze":
        argv = argv[1:]
    return analyze_main(argv)


if __name__ == "__main__":
    sys.exit(main())
