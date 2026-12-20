"""Web UI server: API round trip, file serving and request guards."""
import http.client
import json
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from mastercheck.web.server import make_server, overview
from tests import synth


@pytest.fixture()
def server(tmp_path):
    httpd = make_server(tmp_path / "ws", "127.0.0.1", 0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def request(httpd, method, path, body=None, headers=None, raw=False):
    host, port = httpd.server_address[:2]
    c = http.client.HTTPConnection(host, port, timeout=60)
    h = {"Host": f"127.0.0.1:{port}"}
    if method != "GET":
        h["X-Mastercheck"] = "1"
    h.update(headers or {})
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    if raw:
        return r, data
    return r.status, (json.loads(data) if data else None)


def wait(httpd, job, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, j = request(httpd, "GET", f"/api/jobs/{job['id']}")
        assert st == 200
        if j["state"] == "done":
            return j
        assert j["state"] != "error", j["error"]
        time.sleep(0.2)
    raise AssertionError("job timed out")


def wav_bytes(tmp_path, seconds=8.0, fs=48000):
    x = synth.shaped_noise(seconds, fs=fs)
    x = synth.set_rms(x, -20)
    x = x + sum(synth.tone(60 * k, seconds, 10 ** (-30 / 20) / k, fs=fs) for k in (1, 2, 3, 4))  # hum
    p = tmp_path / "take one.wav"
    sf.write(p, np.column_stack([x, x * 0.9]).astype(np.float32), fs, subtype="PCM_24")
    return p.read_bytes()


def test_overview_buckets():
    x = np.zeros((1000, 2), np.float32)
    x[10, :] = 0.5
    x[900, :] = -0.25
    ov = overview(x, 10)
    assert len(ov["min"]) == len(ov["max"]) == 10
    assert ov["max"][0] == 0.5 and ov["min"][9] == -0.25


def test_full_round_trip(server, tmp_path):
    st, cfg = request(server, "GET", "/api/config")
    assert st == 200 and any(t["name"] == "streaming" for t in cfg["targets"])

    st, page = request(server, "GET", "/", raw=True)
    assert st.status == 200 and b"mastercheck" in page
    assert "script-src 'self'" in st.getheader("Content-Security-Policy")

    data = wav_bytes(tmp_path)
    st, up = request(server, "POST", "/api/sessions", body=data,
                     headers={"X-Filename": "take%20one.wav", "Content-Type": "application/octet-stream"})
    assert st == 201, up
    sid = up["id"]
    assert up["meta"]["name"] == "take one.wav"

    st, job = request(server, "POST", f"/api/sessions/{sid}/analyze", {"content": "music", "target": None})
    assert st == 202
    done = wait(server, job)
    assert "Looking for feedback" in done["log"]

    st, s = request(server, "GET", f"/api/sessions/{sid}")
    assert st == 200
    assert s["report"]["content"]["used"] == "music"
    assert len(s["overview"]["min"]) > 100
    assert s["render"] is None and s["playable"]
    procs = [x["processor"] for x in s["report"]["chain"]]
    assert "dehum" in procs and "limiter" in procs

    # A second job on the same file while one runs is refused.
    chain = s["report"]["chain"]
    skip = [str(x["order"]) for x in chain if x["processor"] == "dehum"]
    st, job = request(server, "POST", f"/api/sessions/{sid}/render",
                      {"chain": chain, "skip": skip, "target": "broadcast-eu", "bit_depth": "16"})
    assert st == 202
    st2, err = request(server, "POST", f"/api/sessions/{sid}/analyze", {})
    assert st2 == 409 and "already" in err["error"]
    wait(server, job)

    st, s = request(server, "GET", f"/api/sessions/{sid}")
    R = s["render"]
    assert R["target"]["name"] == "broadcast-eu"
    assert abs(R["after"]["integrated_lufs"] + 23) < 0.5
    assert R["after"]["hum"]  # de-hum was skipped
    assert any(x["status"] == "skipped" and x["name"] == "De-hum" for x in R["steps"])
    lim = next(x for x in R["chain"] if x["processor"] == "limiter")
    assert lim["params"]["ceiling_dbtp"] == -1.0
    assert s["overview_processed"] and s["meta"]["rendered"]
    assert R["after_loudness_timeline"]["short_term_lufs"]

    # Files: full, ranged, download name, and a 16-bit output
    r, body = request(server, "GET", f"/api/sessions/{sid}/files/mastered.wav", raw=True)
    assert r.status == 200 and body[:4] == b"RIFF"
    info = sf.info(tmp_path / "ws" / sid / "mastered.wav")
    assert info.subtype == "PCM_16"
    r, part = request(server, "GET", f"/api/sessions/{sid}/files/B-processed.wav", raw=True,
                      headers={"Range": "bytes=0-99"})
    assert r.status == 206 and len(part) == 100 and r.getheader("Content-Range").startswith("bytes 0-99/")
    r, _ = request(server, "GET", f"/api/sessions/{sid}/files/A-original.wav", raw=True,
                   headers={"Range": "bytes=-10"})
    assert r.status == 206 and r.getheader("Content-Length") == "10"
    r, _ = request(server, "GET", f"/api/sessions/{sid}/files/mastered.wav?download=1", raw=True)
    assert 'filename="take one.mastered.wav"' in r.getheader("Content-Disposition")
    r, _ = request(server, "GET", f"/api/sessions/{sid}/files/meta.json", raw=True)
    assert r.status == 404

    # Re-analysis clears the old render
    st, job = request(server, "POST", f"/api/sessions/{sid}/analyze", {"content": "auto"})
    wait(server, job)
    st, s = request(server, "GET", f"/api/sessions/{sid}")
    assert s["render"] is None

    st, lst = request(server, "GET", "/api/sessions")
    assert [m["id"] for m in lst["sessions"]] == [sid]
    st, _ = request(server, "DELETE", f"/api/sessions/{sid}")
    assert st == 200
    st, _ = request(server, "GET", f"/api/sessions/{sid}")
    assert st == 404


def test_guards(server, tmp_path):
    data = wav_bytes(tmp_path, seconds=1.0)
    # No CSRF header -> refused, and nothing stored
    st, err = request(server, "POST", "/api/sessions", body=data, headers={"X-Mastercheck": "", "X-Filename": "a.wav"})
    assert st == 403
    assert request(server, "GET", "/api/sessions")[1]["sessions"] == []
    # Foreign Host header (DNS rebinding) -> refused, even for GET
    st, err = request(server, "GET", "/api/config", headers={"Host": "evil.example:80"})
    assert st == 403
    # Unsupported extension
    st, err = request(server, "POST", "/api/sessions", body=b"hello", headers={"X-Filename": "notes.txt"})
    assert st == 400 and "unsupported" in err["error"]
    # Path tricks
    assert request(server, "GET", "/api/sessions/..%2F..%2Fetc")[0] == 404
    assert request(server, "GET", "/static/..%2Fserver.py")[0] == 404
    st, _ = request(server, "GET", "/api/sessions/" + "0" * 32)
    assert st == 404
    # Bad options
    st, up = request(server, "POST", "/api/sessions", body=data, headers={"X-Filename": "a.wav"})
    sid = up["id"]
    assert request(server, "POST", f"/api/sessions/{sid}/analyze", {"content": "jazz"})[0] == 400
    assert request(server, "POST", f"/api/sessions/{sid}/render", {"bit_depth": "8"})[0] == 400
    # Rendering before analysis is reported as a job error, not a crash
    st, job = request(server, "POST", f"/api/sessions/{sid}/render", {})
    for _ in range(50):
        j = request(server, "GET", f"/api/jobs/{job['id']}")[1]
        if j["state"] != "running":
            break
        time.sleep(0.1)
    assert j["state"] == "error" and "analyze" in j["error"]


def test_aiff_gets_a_preview(server, tmp_path):
    fs = 44100
    x = synth.set_rms(synth.shaped_noise(3.0, fs=fs), -20)
    p = tmp_path / "t.aiff"
    sf.write(p, np.column_stack([x, x]).astype(np.float32), fs, format="AIFF", subtype="PCM_16")
    st, up = request(server, "POST", "/api/sessions", body=p.read_bytes(), headers={"X-Filename": "t.aiff"})
    sid = up["id"]
    wait(server, request(server, "POST", f"/api/sessions/{sid}/analyze", {})[1])
    st, s = request(server, "GET", f"/api/sessions/{sid}")
    assert not s["playable"]
    r, body = request(server, "GET", f"/api/sessions/{sid}/files/preview", raw=True)
    assert r.status == 200 and body[:4] == b"RIFF"


def test_reference_curve_and_export(server, tmp_path):
    data = wav_bytes(tmp_path)
    st, cfg = request(server, "GET", "/api/config")
    assert any(c["name"] == "rock" for c in cfg["curves"]) and "apo" in cfg["export_formats"]
    st, up = request(server, "POST", "/api/sessions", body=data, headers={"X-Filename": "mix.wav"})
    sid = up["id"]
    # a genre curve
    wait(server, request(server, "POST", f"/api/sessions/{sid}/analyze", {"curve": "rock"})[1])
    s = request(server, "GET", f"/api/sessions/{sid}")[1]
    assert s["report"]["eq"]["reference_curve"] == "rock" and s["meta"]["curve"] == "rock"
    assert request(server, "POST", f"/api/sessions/{sid}/analyze", {"curve": "polka"})[0] == 400
    assert request(server, "POST", f"/api/sessions/{sid}/analyze", {"use_reference": True})[0] == 400

    # a reference track: louder copy -> reference loudness target
    x, fs = sf.read(io_bytes(data), dtype="float32")
    ref = tmp_path / "ref.wav"
    sf.write(ref, x * 2, fs, subtype="PCM_24")
    st, r = request(server, "POST", f"/api/sessions/{sid}/reference", body=ref.read_bytes(),
                    headers={"X-Filename": "ref%20song.wav"})
    assert st == 200 and r["meta"]["reference"]["name"] == "ref song.wav"
    assert request(server, "POST", f"/api/sessions/{sid}/analyze",
                   {"use_reference": True, "curve": "rock"})[0] == 400
    wait(server, request(server, "POST", f"/api/sessions/{sid}/analyze", {"use_reference": True})[1])
    s = request(server, "GET", f"/api/sessions/{sid}")[1]
    rep = s["report"]
    assert rep["target"]["name"] == "reference" and rep["reference"]["name"] == "ref song.wav"
    assert rep["reference"]["loudness_diff_lu"] == pytest.approx(-6.0, abs=0.3)

    # export the chain as shown, then download a preset
    chain = rep["chain"]
    st, ex = request(server, "POST", f"/api/sessions/{sid}/export", {"chain": chain, "skip": []})
    assert st == 200 and "export.apo.txt" in ex["files"] and len(ex["files"]) == 5
    r, body = request(server, "GET", f"/api/sessions/{sid}/files/export.apo.txt?download=1", raw=True)
    assert r.status == 200 and body.startswith(b"# mastercheck EQ for mix.wav")
    assert 'filename="mix.apo.txt"' in r.getheader("Content-Disposition")
    assert request(server, "POST", f"/api/sessions/{sid}/export", {"chain": "x"})[0] == 400

    # render to the reference target
    wait(server, request(server, "POST", f"/api/sessions/{sid}/render",
                         {"chain": chain, "target": "reference", "bit_depth": "24"})[1])
    R = request(server, "GET", f"/api/sessions/{sid}")[1]["render"]
    assert R["target"]["name"] == "reference"
    assert R["after"]["integrated_lufs"] == pytest.approx(rep["target"]["integrated_lufs"], abs=0.5)

    # removing the reference
    st, r = request(server, "DELETE", f"/api/sessions/{sid}/reference")
    assert st == 200 and "reference" not in r["meta"]
    assert not list((tmp_path / "ws" / sid).glob("reference*"))


def io_bytes(b):
    import io
    return io.BytesIO(b)
