"""A self-contained A/B player page for the original and processed files."""
from __future__ import annotations

import html
import json

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A/B: __TITLE__</title>
<style>
  :root { color-scheme: light dark; --accent: #2f6fde; }
  body { font: 16px/1.5 system-ui, sans-serif; max-width: 640px; margin: 3rem auto; padding: 0 1rem; }
  h1 { font-size: 1.3rem; margin-bottom: .2rem; }
  p.sub { margin-top: 0; opacity: .7; }
  .row { display: flex; gap: .5rem; margin: 1.5rem 0 1rem; }
  button { font: inherit; padding: .7rem 1.2rem; border-radius: .5rem; border: 1px solid #8884;
           background: transparent; cursor: pointer; flex: 1; }
  button.on { background: var(--accent); color: #fff; border-color: var(--accent); }
  #play { flex: .6; }
  input[type=range] { width: 100%; }
  .time { display: flex; justify-content: space-between; font-variant-numeric: tabular-nums; opacity: .7; }
  kbd { border: 1px solid #8886; border-radius: .25rem; padding: 0 .3rem; font-size: .85em; }
  table { border-collapse: collapse; width: 100%; margin-top: 2rem; font-size: .95rem; }
  td, th { text-align: left; padding: .3rem .5rem; border-bottom: 1px solid #8883; }
</style>
</head>
<body>
<h1>__TITLE__</h1>
<p class="sub">Both versions play at __LEVEL__ LUFS, so you hear the processing, not the volume.</p>
<div class="row">
  <button id="play">▶ Play</button>
  <button id="a" class="on">A · Original</button>
  <button id="b">B · Processed</button>
</div>
<input id="seek" type="range" min="0" max="1000" value="0" aria-label="Position">
<div class="time"><span id="cur">0:00</span><span id="dur">0:00</span></div>
<p class="sub"><kbd>Space</kbd> play/pause · <kbd>A</kbd>/<kbd>B</kbd> or <kbd>Tab</kbd> switch · <kbd>←</kbd>/<kbd>→</kbd> 5 s</p>
<table id="stats"></table>
<audio id="ta" src="__A__" preload="auto"></audio>
<audio id="tb" src="__B__" preload="auto"></audio>
<script>
const A = document.getElementById('ta'), B = document.getElementById('tb');
const stats = __STATS__;
let cur = A;
const fmt = s => isFinite(s) ? Math.floor(s / 60) + ':' + String(Math.floor(s % 60)).padStart(2, '0') : '0:00';
function select(which) {
  const next = which === 'b' ? B : A;
  if (next !== cur) {
    next.currentTime = cur.currentTime;
    if (!cur.paused) { next.play(); cur.pause(); }
    cur = next;
  }
  document.getElementById('a').classList.toggle('on', cur === A);
  document.getElementById('b').classList.toggle('on', cur === B);
}
function toggle() {
  if (cur.paused) { cur.play(); } else { cur.pause(); }
}
document.getElementById('a').onclick = () => select('a');
document.getElementById('b').onclick = () => select('b');
document.getElementById('play').onclick = toggle;
for (const el of [A, B]) {
  el.addEventListener('play', () => document.getElementById('play').textContent = '❚❚ Pause');
  el.addEventListener('pause', () => { if (el === cur) document.getElementById('play').textContent = '▶ Play'; });
  el.addEventListener('timeupdate', () => {
    if (el !== cur) return;
    document.getElementById('cur').textContent = fmt(el.currentTime);
    document.getElementById('dur').textContent = fmt(el.duration);
    document.getElementById('seek').value = el.duration ? 1000 * el.currentTime / el.duration : 0;
  });
}
document.getElementById('seek').oninput = e => { if (cur.duration) cur.currentTime = e.target.value / 1000 * cur.duration; };
document.addEventListener('keydown', e => {
  if (e.key === ' ') { e.preventDefault(); toggle(); }
  else if (e.key === 'a' || e.key === 'A') select('a');
  else if (e.key === 'b' || e.key === 'B') select('b');
  else if (e.key === 'Tab') { e.preventDefault(); select(cur === A ? 'b' : 'a'); }
  else if (e.key === 'ArrowRight') cur.currentTime += 5;
  else if (e.key === 'ArrowLeft') cur.currentTime = Math.max(0, cur.currentTime - 5);
});
const t = document.getElementById('stats');
if (stats.length) {
  t.innerHTML = '<tr><th></th><th>Before</th><th>After</th></tr>' +
    stats.map(r => '<tr><td>' + r[0] + '</td><td>' + r[1] + '</td><td>' + r[2] + '</td></tr>').join('');
}
</script>
</body>
</html>
"""


def write_player(path, title: str, a_file: str, b_file: str, level_lufs, stats_rows=()):
    rows = [[html.escape(str(c)) for c in r] for r in stats_rows]
    page = (PAGE.replace("__TITLE__", html.escape(title))
            .replace("__LEVEL__", html.escape(str(level_lufs)))
            .replace("__A__", html.escape(a_file, quote=True))
            .replace("__B__", html.escape(b_file, quote=True))
            .replace("__STATS__", json.dumps(rows).replace("</", "<\\/")))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(page)
