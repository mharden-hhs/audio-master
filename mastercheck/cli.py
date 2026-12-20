"""Command-line entry point: `mastercheck FILE [options]`."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .analyze import CONTENT_TYPES, analyze_file
from .report import to_json, to_markdown
from .targets import LOUDNESS_TARGETS


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        prog="mastercheck",
        description="Analyze a recording and suggest feedback removal, EQ and mastering steps.",
    )
    p.add_argument("files", nargs="+", help="audio files (wav, flac, aiff, mp3, m4a, ...)")
    p.add_argument("--content", choices=("auto",) + CONTENT_TYPES, default="auto",
                   help="what the recording is; sets reference curves and defaults (default: auto)")
    p.add_argument("--target", choices=list(LOUDNESS_TARGETS),
                   help="delivery loudness target (default: streaming for music, podcast for speech)")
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


if __name__ == "__main__":
    sys.exit(main())
