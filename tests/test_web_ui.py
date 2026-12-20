"""End-to-end browser check of the web UI (skipped without Node + Playwright)."""
import shutil
import subprocess
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from mastercheck.web.server import make_server
from tests import synth

SCRIPT = Path(__file__).parent / "ui" / "smoke.js"


def _playwright_ok():
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "require('playwright')"], capture_output=True)
    return r.returncode == 0


@pytest.mark.skipif(not _playwright_ok(), reason="needs node and playwright")
def test_browser_flow(tmp_path):
    x = synth.set_rms(synth.band(12), -16)
    wav = tmp_path / "band.wav"
    sf.write(wav, np.column_stack([x, x]).astype(np.float32), synth.FS, subtype="PCM_24")
    httpd = make_server(tmp_path / "ws", "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/"
        r = subprocess.run(["node", str(SCRIPT), url, str(wav), str(tmp_path / "ui.png")],
                           capture_output=True, text=True, timeout=400)
        assert r.returncode == 0, r.stdout + r.stderr
    finally:
        httpd.shutdown()
        httpd.server_close()
