"""Local web UI: a small standard-library HTTP server over the analyzer and renderer.

Everything stays on this machine. Each uploaded file gets a session folder in
the workspace holding the source, the analysis report and render outputs.
Long work (analysis, rendering) runs in background threads; the page polls
`/api/jobs/<id>` for progress.

Security: the server binds to 127.0.0.1 by default and has no accounts, so it
must not be reachable from other machines. Requests whose Host header isn't
this server's are refused (DNS rebinding), and every state-changing request
must carry an `X-Mastercheck` header, which a web page on another origin
can't send without a CORS preflight this server never approves.
"""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import threading
import time
import traceback
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import numpy as np

from .. import __version__
from ..analyze import CONTENT_TYPES, analyze_audio
from ..audio import load
from ..report import _clean
from ..targets import _CURVES, CURVE_NAMES, GENRE_CURVES, LOUDNESS_TARGETS, resolve_target
from .. import presets

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 4 << 30  # 4 GiB
AUDIO_EXT = {".wav", ".wave", ".flac", ".aif", ".aiff", ".mp3", ".m4a", ".aac", ".ogg", ".opus"}
BROWSER_PLAYABLE = {".wav", ".wave", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus"}
OVERVIEW_POINTS = 2000
SID = re.compile(r"[0-9a-f]{32}")

# Files a session may serve, by URL name -> file name in the session folder.
SERVABLE = {
    "source": None,  # resolved from meta
    "preview": "preview.wav",
    "mastered.wav": "mastered.wav",
    "A-original.wav": "mastered.A-original.wav",
    "B-processed.wav": "mastered.B-processed.wav",
    "report.json": "report.json",
    "render.json": "mastered.render.json",
    "render.md": "mastered.render.md",
    **{f"export{suf}": f"export{suf}" for suf in presets.FORMATS.values()},
}


def overview(data: np.ndarray, points: int = OVERVIEW_POINTS) -> dict:
    """Min/max envelope of the downmix in `points` buckets, for drawing a waveform."""
    mono = data.mean(axis=1) if data.ndim == 2 else data
    n = len(mono)
    points = max(1, min(points, n))
    edges = np.linspace(0, n, points + 1).astype(int)
    mins = np.minimum.reduceat(mono, edges[:-1])
    maxs = np.maximum.reduceat(mono, edges[:-1])
    return {"min": np.round(mins, 4).tolist(), "max": np.round(maxs, 4).tolist()}


class Workspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    # sessions -----------------------------------------------------------------
    def dir(self, sid: str) -> Path:
        if not SID.fullmatch(sid or ""):
            raise KeyError(sid)
        d = self.root / sid
        if not (d / "meta.json").exists():
            raise KeyError(sid)
        return d

    def meta(self, sid: str) -> dict:
        return json.loads((self.dir(sid) / "meta.json").read_text(encoding="utf-8"))

    def save_meta(self, sid: str, meta: dict):
        (self.root / sid / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def create(self, filename: str, stream, length: int) -> str:
        name = Path(filename).name or "recording"
        ext = Path(name).suffix.lower()
        if ext not in AUDIO_EXT:
            raise ValueError(f"unsupported file type {ext or '(none)'}; "
                             f"use one of {', '.join(sorted(AUDIO_EXT))}")
        sid = uuid.uuid4().hex
        d = self.root / sid
        d.mkdir()
        try:
            _receive(stream, length, d / f"source{ext}")
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        self.save_meta(sid, {"id": sid, "name": name, "ext": ext, "created": time.time(),
                             "size": length, "analyzed": False, "rendered": False})
        return sid

    def set_reference(self, sid: str, filename: str, stream, length: int) -> dict:
        name = Path(filename).name or "reference"
        ext = Path(name).suffix.lower()
        if ext not in AUDIO_EXT:
            raise ValueError(f"unsupported file type {ext or '(none)'}")
        d = self.dir(sid)
        self.clear_reference(sid)
        _receive(stream, length, d / f"reference{ext}")
        meta = self.meta(sid)
        meta["reference"] = {"name": name, "ext": ext}
        self.save_meta(sid, meta)
        return meta

    def clear_reference(self, sid: str):
        d = self.dir(sid)
        for p in d.glob("reference*"):
            p.unlink()
        meta = self.meta(sid)
        if meta.pop("reference", None) is not None:
            self.save_meta(sid, meta)

    def reference_profile(self, sid: str, progress):
        from ..reference import profile
        meta = self.meta(sid)
        ref = meta.get("reference")
        if not ref:
            raise ValueError("no reference track uploaded")
        cache = self.dir(sid) / "reference-profile.json"
        if cache.exists():
            return json.loads(cache.read_text(encoding="utf-8"))
        progress("Measuring the reference track")
        prof = profile(str(self.dir(sid) / f"reference{ref['ext']}"), name=ref["name"])
        self.write_json(sid, "reference-profile.json", prof)
        return prof

    def list(self) -> list[dict]:
        out = []
        for d in self.root.iterdir():
            if SID.fullmatch(d.name) and (d / "meta.json").exists():
                try:
                    out.append(json.loads((d / "meta.json").read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return sorted(out, key=lambda m: -m.get("created", 0))

    def delete(self, sid: str):
        shutil.rmtree(self.dir(sid))

    def source(self, sid: str) -> Path:
        return self.dir(sid) / f"source{self.meta(sid)['ext']}"

    def read_json(self, sid: str, name: str):
        p = self.dir(sid) / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def write_json(self, sid: str, name: str, obj):
        (self.dir(sid) / name).write_text(json.dumps(_clean(obj)), encoding="utf-8")

    # jobs ---------------------------------------------------------------------
    def start_job(self, sid: str, kind: str, fn) -> dict:
        with self.lock:
            busy = [j for j in self.jobs.values()
                    if j["session"] == sid and j["state"] in ("queued", "running")]
            if busy:
                raise RuntimeError("this file is already being processed")
            job = {"id": uuid.uuid4().hex, "session": sid, "kind": kind, "state": "running",
                   "stage": "Starting", "log": [], "started": time.time(), "error": None}
            self.jobs[job["id"]] = job

        def progress(msg):
            job["stage"] = str(msg).strip()
            job["log"].append(job["stage"])

        def run():
            try:
                fn(progress)
                job["state"] = "done"
                job["stage"] = "Done"
            except Exception as e:  # surfaced to the page
                job["state"] = "error"
                job["error"] = f"{type(e).__name__}: {e}"
                job["trace"] = traceback.format_exc(limit=5)
            job["finished"] = time.time()

        threading.Thread(target=run, daemon=True, name=f"{kind}-{sid[:6]}").start()
        return job

    # work ---------------------------------------------------------------------
    def analyze(self, sid: str, content: str, target: str | None, progress, curve=None, use_reference=False):
        ref = self.reference_profile(sid, progress) if use_reference else None
        progress("Loading the file")
        audio = load(str(self.source(sid)))
        audio.path = self.meta(sid)["name"]
        report = analyze_audio(audio, content=content, target=target, progress=progress,
                               curve=curve, reference=ref)
        progress("Drawing the waveform")
        self.write_json(sid, "report.json", report)
        self.write_json(sid, "overview.json", overview(audio.data))
        meta = self.meta(sid)
        if meta["ext"] not in BROWSER_PLAYABLE:  # e.g. AIFF: give the page something it can play
            from ..render import write_audio
            write_audio(self.dir(sid) / "preview.wav", audio.data, audio.fs, "16")
        meta.update(analyzed=True, rendered=False, content=report["content"]["used"],
                    target=report["target"]["name"], curve=curve, used_reference=bool(ref))
        self.save_meta(sid, meta)
        for stale in ("render.json", "overview-processed.json"):
            (self.dir(sid) / stale).unlink(missing_ok=True)

    def render(self, sid: str, chain: list, skip: list, target: str | None, bit_depth: str, progress):
        from ..render import render_to_files
        report = self.read_json(sid, "report.json")
        if report is None:
            raise ValueError("analyze the file before rendering it")
        if chain is not None:
            report["chain"] = chain
        if target == "reference" and report.get("reference"):
            from ..reference import target as ref_target
            report["target"] = ref_target(report["reference"]["profile"])
        elif target:
            report["target"] = resolve_target(target, report["content"]["used"], report["file"]["channels"])
            for step in report["chain"]:
                if step["processor"] == "limiter":
                    step.setdefault("params", {})["ceiling_dbtp"] = report["target"]["true_peak_dbtp"]
        meta = self.meta(sid)
        result, processed = render_to_files(self.source(sid), report, self.dir(sid) / "mastered.wav",
                                            skip=skip, bit_depth=bit_depth, log=progress,
                                            source_name=meta["name"])
        progress("Drawing the waveform")
        self.write_json(sid, "overview-processed.json", overview(processed.data))
        self.write_json(sid, "render.json", result)
        meta.update(rendered=True, bit_depth=bit_depth, render_target=report["target"]["name"])
        self.save_meta(sid, meta)


    def export(self, sid: str, chain: list, skip: list, formats: list) -> list[str]:
        report = self.read_json(sid, "report.json")
        if report is None:
            raise ValueError("analyze the file first")
        render = self.read_json(sid, "render.json")
        saved = presets.from_saved(report)
        same = render and json.dumps(render.get("chain")) == json.dumps(chain) and \
            sorted(s["name"] for s in render.get("steps", []) if s.get("status") == "skipped") == \
            sorted(s["name"] for s in chain if str(s.get("order")) in set(skip))
        if same:  # include the notches the render's feedback re-check added
            saved = presets.from_saved(dict(render, sample_rate=saved["fs"]))
            chain, skip = saved["chain"], saved["skip"]
        target = render["target"] if same else report["target"]
        paths = presets.export(chain, self.dir(sid) / "export", formats, skip=skip, fs=saved["fs"],
                               title=self.meta(sid)["name"], target=target)
        return [p.name for p in paths]


def _receive(stream, length: int, path: Path):
    remaining = length
    with open(path, "wb") as fh:
        while remaining > 0:
            chunk = stream.read(min(1 << 20, remaining))
            if not chunk:
                raise ValueError("upload ended early")
            fh.write(chunk)
            remaining -= len(chunk)


class Handler(BaseHTTPRequestHandler):
    server_version = f"mastercheck/{__version__}"
    ws: Workspace  # set by make_server
    quiet = True

    def log_message(self, fmt, *args):
        if not self.quiet:
            super().log_message(fmt, *args)

    # helpers --------------------------------------------------------------------
    def _send_json(self, obj, status=200):
        body = json.dumps(_clean(obj)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._send_json({"error": message}, status)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 16 << 20:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(n) or b"{}")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        bound = self.server.server_address[0]
        if bound not in ("127.0.0.1", "localhost", "::1"):
            allowed.add(f"{bound}:{port}")
        return host in allowed or getattr(self.server, "allow_any_host", False)

    def _guard(self, mutating: bool) -> bool:
        if not self._host_ok():
            self._error(HTTPStatus.FORBIDDEN, "unexpected Host header")
            return False
        if mutating and self.headers.get("X-Mastercheck") != "1":
            self._error(HTTPStatus.FORBIDDEN, "missing X-Mastercheck header")
            return False
        return True

    def _route(self):
        return [unquote(p) for p in urlparse(self.path).path.split("/") if p]

    # methods ------------------------------------------------------------------
    def do_GET(self):
        if not self._guard(False):
            return
        parts = self._route()
        try:
            if not parts or parts == ["index.html"]:
                return self._static("index.html")
            if parts[0] == "static" and len(parts) == 2:
                return self._static(parts[1])
            if parts[0] != "api":
                return self._error(404, "not found")
            return self._api_get(parts[1:])
        except KeyError:
            return self._error(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            return None

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._guard(True):
            return
        parts = self._route()
        try:
            if parts == ["api", "sessions"]:
                return self._upload()
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] in ("analyze", "render"):
                return self._start(parts[2], parts[3])
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "reference":
                return self._reference(parts[2])
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "export":
                return self._export(parts[2])
            return self._error(404, "not found")
        except KeyError:
            return self._error(404, "not found")
        except RuntimeError as e:
            return self._error(HTTPStatus.CONFLICT, str(e))
        except ValueError as e:
            return self._error(HTTPStatus.BAD_REQUEST, str(e))

    def do_DELETE(self):
        if not self._guard(True):
            return
        parts = self._route()
        try:
            if len(parts) == 3 and parts[:2] == ["api", "sessions"]:
                self.ws.delete(parts[2])
                return self._send_json({"deleted": parts[2]})
            if len(parts) == 4 and parts[:2] == ["api", "sessions"] and parts[3] == "reference":
                self.ws.clear_reference(parts[2])
                return self._send_json({"meta": self.ws.meta(parts[2])})
        except KeyError:
            return self._error(404, "not found")
        return self._error(404, "not found")

    # routes -------------------------------------------------------------------
    def _static(self, name):
        path = (STATIC / name).resolve()
        if STATIC.resolve() not in path.parents or not path.is_file():
            return self._error(404, "not found")
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; media-src 'self' blob:; img-src 'self' data:; "
                         "style-src 'self'; script-src 'self'; connect-src 'self'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _api_get(self, parts):
        ws = self.ws
        if parts == ["config"]:
            return self._send_json({
                "version": __version__,
                "content_types": list(CONTENT_TYPES),
                "targets": [{"name": k, "lufs": v[0], "true_peak": v[1], "description": v[2]}
                            for k, v in LOUDNESS_TARGETS.items()],
                "extensions": sorted(AUDIO_EXT),
                "curves": [{"name": k, "description": f"{k} (content type)"} for k in _CURVES]
                + [{"name": k, "description": v[1]} for k, v in GENRE_CURVES.items()],
                "export_formats": list(presets.FORMATS),
            })
        if parts == ["sessions"]:
            return self._send_json({"sessions": ws.list()})
        if len(parts) == 2 and parts[0] == "jobs":
            job = ws.jobs.get(parts[1])
            if not job:
                return self._error(404, "no such job")
            return self._send_json({k: v for k, v in job.items() if k != "trace"})
        if len(parts) == 2 and parts[0] == "sessions":
            sid = parts[1]
            meta = ws.meta(sid)
            return self._send_json({
                "meta": meta,
                "report": ws.read_json(sid, "report.json"),
                "overview": ws.read_json(sid, "overview.json"),
                "render": ws.read_json(sid, "render.json"),
                "overview_processed": ws.read_json(sid, "overview-processed.json"),
                "playable": meta["ext"] in BROWSER_PLAYABLE,
            })
        if len(parts) == 4 and parts[0] == "sessions" and parts[2] == "files":
            return self._file(parts[1], parts[3])
        return self._error(404, "not found")

    def _upload(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValueError("empty upload")
        if length > MAX_UPLOAD:
            raise ValueError("file is larger than 4 GB")
        name = unquote(self.headers.get("X-Filename") or "recording.wav")
        sid = self.ws.create(name, self.rfile, length)
        return self._send_json({"id": sid, "meta": self.ws.meta(sid)}, HTTPStatus.CREATED)

    def _reference(self, sid):
        self.ws.dir(sid)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise ValueError("empty upload")
        if length > MAX_UPLOAD:
            raise ValueError("file is larger than 4 GB")
        name = unquote(self.headers.get("X-Filename") or "reference.wav")
        return self._send_json({"meta": self.ws.set_reference(sid, name, self.rfile, length)})

    def _export(self, sid):
        self.ws.dir(sid)
        body = self._read_json()
        chain = body.get("chain")
        if not isinstance(chain, list):
            raise ValueError("chain must be a list of steps")
        formats = body.get("formats") or list(presets.FORMATS)
        names = self.ws.export(sid, chain, [str(x) for x in body.get("skip") or []], formats)
        return self._send_json({"files": names})

    def _start(self, sid, kind):
        self.ws.dir(sid)  # 404 if unknown
        body = self._read_json()
        if kind == "analyze":
            content = body.get("content") or "auto"
            if content not in CONTENT_TYPES + ("auto",):
                raise ValueError("bad content type")
            target = body.get("target") or None
            if target and target not in LOUDNESS_TARGETS:
                raise ValueError("bad target")
            curve = body.get("curve") or None
            if curve and curve not in CURVE_NAMES:
                raise ValueError("bad curve")
            use_ref = bool(body.get("use_reference"))
            if use_ref and curve:
                raise ValueError("use either a reference curve or a reference track, not both")
            if use_ref and not self.ws.meta(sid).get("reference"):
                raise ValueError("no reference track uploaded")
            job = self.ws.start_job(sid, kind, lambda p: self.ws.analyze(sid, content, target, p, curve, use_ref))
        else:
            chain = body.get("chain")
            if chain is not None and not isinstance(chain, list):
                raise ValueError("chain must be a list of steps")
            skip = [str(s) for s in body.get("skip") or []]
            target = body.get("target") or None
            if target and target not in LOUDNESS_TARGETS and target != "reference":
                raise ValueError("bad target")
            bit_depth = str(body.get("bit_depth") or "24")
            if bit_depth not in ("16", "24", "32f"):
                raise ValueError("bad bit depth")
            job = self.ws.start_job(sid, kind, lambda p: self.ws.render(sid, chain, skip, target, bit_depth, p))
        return self._send_json({k: v for k, v in job.items() if k != "trace"}, HTTPStatus.ACCEPTED)

    def _file(self, sid, name):
        d = self.ws.dir(sid)
        if name not in SERVABLE:
            return self._error(404, "not found")
        meta = self.ws.meta(sid)
        path = self.ws.source(sid) if name == "source" else d / SERVABLE[name]
        if not path.is_file():
            return self._error(404, "not found")
        size = path.stat().st_size
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m or (not m.group(1) and not m.group(2)):
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return None
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            if start > end or start >= size:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return None
            status = 206
        self.send_response(status)
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() in (".wav", ".wave"):
            ctype = "audio/wav"
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if "download" in parse_qs(urlparse(self.path).query):
            stem = Path(meta["name"]).stem
            fname = {"source": meta["name"], "mastered.wav": f"{stem}.mastered.wav",
                     "A-original.wav": f"{stem}.A-original.wav",
                     "B-processed.wav": f"{stem}.B-processed.wav"}.get(
                name, stem + name[len("export"):] if name.startswith("export.") else f"{stem}.{name}")
            safe = re.sub(r'[^A-Za-z0-9._ -]', "_", fname)
            self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command == "HEAD":
            return None
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = fh.read(min(1 << 20, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        return None


def make_server(workspace: Path, host="127.0.0.1", port=8765) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"ws": Workspace(workspace)})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    return httpd
