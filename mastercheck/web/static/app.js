'use strict';
/* mastercheck web UI. Plain JS, no build step. All text goes in via textContent. */

const $ = (s, r = document) => r.querySelector(s);
const SVGNS = 'http://www.w3.org/2000/svg';

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  setAttrs(e, attrs);
  for (const k of kids.flat()) if (k != null && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
function sv(tag, attrs = {}) {
  const e = document.createElementNS(SVGNS, tag);
  setAttrs(e, attrs);
  return e;
}
function setAttrs(e, attrs) {
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === 'class') e.setAttribute('class', v);
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? '' : v);
  }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
const fmt = (v, d = 1) => (v == null || !isFinite(v)) ? '–' : Number(v).toFixed(d).replace('-', '−');
const sgn = (v, d = 1) => (v == null || !isFinite(v)) ? '–' : (v > 0 ? '+' : '') + fmt(v, d);
const clock = s => (!isFinite(s) || s < 0) ? '0:00' : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const hz = f => f >= 1000 ? `${fmt(f / 1000, f >= 10000 ? 0 : 1)} kHz` : `${Math.round(f)} Hz`;
const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const clone = o => JSON.parse(JSON.stringify(o));

// ---------------------------------------------------------------------------- API

async function api(method, path, body) {
  const opt = { method, headers: {} };
  if (method !== 'GET') opt.headers['X-Mastercheck'] = '1';
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `${r.status} ${r.statusText}`);
  return j;
}

function upload(file, onProgress, path = '/api/sessions') {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('POST', path);
    x.setRequestHeader('X-Mastercheck', '1');
    x.setRequestHeader('X-Filename', encodeURIComponent(file.name));
    x.setRequestHeader('Content-Type', 'application/octet-stream');
    x.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => {
      let j = {};
      try { j = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
      x.status < 300 ? resolve(j) : reject(new Error(j.error || `upload failed (${x.status})`));
    };
    x.onerror = () => reject(new Error('upload failed: the server could not be reached'));
    x.send(file);
  });
}

// --------------------------------------------------------------------------- state

const S = {
  config: null,
  sid: null,
  data: null,       // GET /api/sessions/<id>
  chain: [],        // working copy of the chain
  enabled: [],      // parallel to chain
  view: 'A',
  busy: false,
};

function showAlert(msg) {
  const a = $('#alert');
  a.textContent = msg;
  a.hidden = !msg;
  if (msg) a.scrollIntoView({ block: 'nearest' });
}

function progress(title, frac, stage) {
  const p = $('#progress');
  p.hidden = false;
  $('#progress-title').textContent = title;
  $('#progress-stage').textContent = stage || '';
  const bar = $('#progress-bar').parentElement;
  bar.classList.toggle('indeterminate', frac == null);
  $('#progress-bar').style.width = frac == null ? '' : `${Math.round(frac * 100)}%`;
}
function progressDone() { $('#progress').hidden = true; $('#progress-time').textContent = ''; }

async function runJob(job, title) {
  const t0 = Date.now();
  progress(title, null, job.stage);
  for (;;) {
    await sleep(400);
    job = await api('GET', `/api/jobs/${job.id}`);
    $('#progress-time').textContent = `${Math.round((Date.now() - t0) / 1000)} s`;
    progress(title, null, job.stage);
    if (job.state === 'done') { progressDone(); return job; }
    if (job.state === 'error') { progressDone(); throw new Error(job.error || 'the job failed'); }
  }
}

function setBusy(b) {
  S.busy = b;
  for (const id of ['render', 'reanalyze', 'new-file', 'export', 'ref-file2']) $(`#${id}`).disabled = b;
}

// ------------------------------------------------------------------------ start page

async function init() {
  try {
    S.config = await api('GET', '/api/config');
  } catch (e) {
    showAlert(`Can't reach the mastercheck server: ${e.message}`);
    return;
  }
  $('#version').textContent = `v${S.config.version}`;
  for (const sel of [$('#target'), $('#render-target')]) {
    for (const t of S.config.targets) {
      sel.append(el('option', { value: t.name, text: `${t.name} · ${fmt(t.lufs, 0)} LUFS (${t.description})` }));
    }
  }
  for (const sel of [$('#curve'), $('#reanalyze-curve')]) {
    for (const c of S.config.curves) sel.append(el('option', { value: c.name, text: c.description }));
  }
  wireStart();
  wirePlayer();
  wireResults();
  window.addEventListener('hashchange', route);
  await route();
}

async function route() {
  const m = location.hash.match(/^#s=([0-9a-f]{32})$/);
  if (m) {
    if (m[1] !== S.sid) await openSession(m[1]);
  } else {
    showStart();
  }
}

function showStart() {
  S.sid = null;
  S.data = null;
  stopAudio();
  $('#results').hidden = true;
  $('#start').hidden = false;
  loadSessions();
}

async function loadSessions() {
  let list = [];
  try { list = (await api('GET', '/api/sessions')).sessions; } catch (e) { return; }
  const ul = $('#sessions');
  ul.replaceChildren();
  $('#sessions-wrap').hidden = !list.length;
  for (const m of list) {
    const when = new Date(m.created * 1000).toLocaleString();
    const state = m.rendered ? 'rendered' : m.analyzed ? 'analyzed' : 'not analyzed';
    ul.append(el('li', {},
      el('span', { class: 'name', text: m.name }),
      el('span', { class: 'muted small', text: `${state} · ${when}` }),
      el('button', { type: 'button', text: 'Open', onclick: () => { location.hash = `s=${m.id}`; } }),
      el('button', {
        type: 'button', text: 'Delete', 'aria-label': `Delete ${m.name}`,
        onclick: async () => {
          if (!confirm(`Delete "${m.name}" and its results from the workspace?`)) return;
          try { await api('DELETE', `/api/sessions/${m.id}`); } catch (e) { showAlert(e.message); }
          loadSessions();
        },
      })));
  }
}

function wireStart() {
  const drop = $('#drop');
  $('#file').addEventListener('change', e => e.target.files[0] && handleFile(e.target.files[0]));
  $('#ref-file').addEventListener('change', () => {
    const has = !!$('#ref-file').files.length;
    $('#curve').disabled = has;
    if (has) $('#curve').value = '';
  });
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => {
    e.preventDefault();
    drop.classList.remove('over');
    const f = e.dataTransfer.files[0];
    if (f) handleFile(f);
  });
}

async function handleFile(file) {
  showAlert('');
  const ext = (file.name.match(/\.[^.]+$/) || [''])[0].toLowerCase();
  if (!S.config.extensions.includes(ext)) {
    showAlert(`"${file.name}" isn't a supported audio file. Use one of: ${S.config.extensions.join(', ')}.`);
    return;
  }
  const ref = $('#ref-file').files[0];
  if (ref && !S.config.extensions.includes((ref.name.match(/\.[^.]+$/) || [''])[0].toLowerCase())) {
    showAlert(`The reference "${ref.name}" isn't a supported audio file.`);
    return;
  }
  $('#start').hidden = true;
  try {
    const res = await upload(file, f => progress(`Uploading ${file.name}`, f, `${Math.round(f * 100)}%`));
    progressDone();
    S.sid = res.id;
    history.replaceState(null, '', `#s=${res.id}`);
    if (ref) {
      await upload(ref, f => progress(`Uploading the reference ${ref.name}`, f, `${Math.round(f * 100)}%`),
        `/api/sessions/${res.id}/reference`);
      progressDone();
    }
    await analyze($('#content').value, $('#target').value, ref ? '' : $('#curve').value, !!ref);
  } catch (e) {
    progressDone();
    showAlert(e.message);
    $('#start').hidden = false;
  }
  $('#file').value = '';
}

async function analyze(content, target, curve = '', useReference = false) {
  setBusy(true);
  try {
    const job = await api('POST', `/api/sessions/${S.sid}/analyze`,
      { content, target: target || null, curve: curve || null, use_reference: useReference });
    await runJob(job, 'Analyzing');
    await openSession(S.sid, true);
  } finally {
    setBusy(false);
  }
}

async function openSession(sid, fresh = false) {
  showAlert('');
  try {
    S.data = await api('GET', `/api/sessions/${sid}`);
  } catch (e) {
    showAlert(`Couldn't open that file: ${e.message}`);
    history.replaceState(null, '', location.pathname);
    showStart();
    return;
  }
  S.sid = sid;
  if (!S.data.report) {
    $('#start').hidden = true;
    try { await analyze('auto', ''); } catch (e) { showAlert(e.message); showStart(); }
    return;
  }
  S.chain = clone(S.data.report.chain);
  S.enabled = S.chain.map(() => true);
  if (S.data.render && !fresh) restoreSkips(S.data.render);
  $('#start').hidden = true;
  $('#results').hidden = false;
  renderAll();
}

function restoreSkips(render) {
  // A previous render's chain and skipped steps become the working copy.
  if (render.chain) S.chain = clone(render.chain);
  const skipped = new Set((render.steps || []).filter(s => s.status === 'skipped').map(s => s.name));
  S.enabled = S.chain.map(s => !skipped.has(s.name));
}

// ------------------------------------------------------------------------- results

function wireResults() {
  $('#new-file').addEventListener('click', () => { location.hash = ''; });
  $('#reanalyze').addEventListener('click', async () => {
    showAlert('');
    const c = $('#reanalyze-curve').value;
    try {
      await analyze($('#reanalyze-content').value, '', c === '__ref__' ? '' : c, c === '__ref__');
    } catch (e) { showAlert(e.message); }
  });
  $('#ref-file2').addEventListener('change', async e => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f || S.busy) return;
    showAlert('');
    try {
      await upload(f, x => progress(`Uploading the reference ${f.name}`, x, `${Math.round(x * 100)}%`),
        `/api/sessions/${S.sid}/reference`);
      progressDone();
      await analyze($('#reanalyze-content').value, '', '', true);
    } catch (err) { progressDone(); showAlert(err.message); }
  });
  $('#export').addEventListener('click', doExport);
  $('#reset-chain').addEventListener('click', () => {
    S.chain = clone(S.data.report.chain);
    S.enabled = S.chain.map(() => true);
    renderChain();
    updateEqCharts();
  });
  $('#render').addEventListener('click', doRender);
}

function renderAll() {
  const { report, meta } = S.data;
  const f = report.file;
  $('#file-name').textContent = meta.name;
  $('#file-info').textContent = [
    `${clock(f.duration_s)}`, `${(f.sample_rate / 1000).toFixed(1)} kHz`,
    f.channels === 1 ? 'mono' : f.channels === 2 ? 'stereo' : `${f.channels} ch`,
    f.subtype ? f.subtype.replace('PCM_', '') + '-bit' : null,
    `analyzed as ${report.content.used}` + (report.content.requested === 'auto' ? ' (detected)' : ''),
  ].filter(Boolean).join(' · ');
  $('#reanalyze-content').value = report.content.requested || 'auto';
  const rc = $('#reanalyze-curve');
  rc.querySelectorAll('option[value="__ref__"]').forEach(o => o.remove());
  if (meta.reference) rc.append(el('option', { value: '__ref__', text: `reference track: ${meta.reference.name}` }));
  rc.value = report.reference ? '__ref__' : (meta.curve || '');
  const rt = $('#render-target');
  rt.querySelectorAll('option[value="reference"]').forEach(o => o.remove());
  if (report.reference) {
    rt.prepend(el('option', { value: 'reference',
      text: `match the reference · ${fmt(report.reference.profile.loudness.integrated_lufs)} LUFS` }));
  }
  rt.value = report.target.name;
  $('#export-result').replaceChildren();
  renderTiles();
  renderReference();
  renderIssues();
  setupPlayer();
  renderChain();
  updateEqCharts();
  renderLoudness();
  renderRenderResult();
}

function status(sev, label) {
  const icon = { high: '▲', critical: '▲', medium: '●', warning: '●', low: '○', good: '✓' }[sev] || '○';
  return el('span', { class: `status ${sev}` }, el('span', { class: 'icon', 'aria-hidden': 'true', text: icon }), label);
}

function tile(label, value, unit, sub, st) {
  return el('div', { class: 'tile' },
    el('div', { class: 'label', text: label }),
    el('div', { class: 'value' }, value, unit ? el('small', { text: ` ${unit}` }) : null),
    sub ? el('div', { class: 'sub', text: sub }) : null,
    st || null);
}

function renderTiles() {
  const r = S.data.report, L = r.loudness, T = r.target;
  const diff = L.integrated_lufs - T.integrated_lufs;
  const counts = { high: 0, medium: 0, low: 0 };
  for (const i of r.issues) counts[i.severity] = (counts[i.severity] || 0) + 1;
  const over = L.true_peak_dbtp > T.true_peak_dbtp;
  $('#tiles').replaceChildren(
    tile('Integrated loudness', fmt(L.integrated_lufs), 'LUFS',
      `${sgn(diff)} dB vs ${T.name} (${fmt(T.integrated_lufs, 0)})`),
    tile('True peak', fmt(L.true_peak_dbtp), 'dBTP', `ceiling ${fmt(T.true_peak_dbtp)} dBTP`,
      over ? status('high', 'over the ceiling') : status('good', 'within the ceiling')),
    tile('Loudness range', fmt(L.loudness_range_lu), 'LU', `crest factor ${fmt(L.crest_factor_db)} dB`),
    tile('Issues', String(r.issues.length), '', null,
      el('div', {}, status('high', `${counts.high} high`), ' ', status('medium', `${counts.medium} medium`),
        ' ', status('low', `${counts.low} low`))),
  );
}

function renderIssues() {
  const r = S.data.report;
  const ul = $('#issues');
  ul.replaceChildren();
  if (!r.issues.length) ul.append(el('li', { class: 'none', text: 'No problems found.' }));
  for (const i of r.issues) {
    ul.append(el('li', {}, status(i.severity, i.severity), el('span', { class: 'area', text: i.area }),
      el('span', { text: i.message })));
  }
  const notes = $('#notes');
  notes.replaceChildren(...(r.notes || []).map(n => el('li', { text: typeof n === 'string' ? n : n.message })));
}

function renderReference() {
  const card = $('#reference-card');
  const ref = S.data.report.reference;
  card.hidden = !ref;
  if (!ref) { card.replaceChildren(); return; }
  const r = S.data.report, P = ref.profile, L = r.loudness, RL = P.loudness;
  const row = (label, a, b, d, unit) => el('tr', {},
    el('th', { text: label }), el('td', { text: a == null ? '–' : `${fmt(a)} ${unit}` }),
    el('td', { text: b == null ? '–' : `${fmt(b)} ${unit}` }), el('td', { text: d == null ? '' : sgn(d) }));
  card.replaceChildren(
    el('h2', { text: `Compared with the reference: ${ref.name}` }),
    el('table', { class: 'compare' },
      el('thead', {}, el('tr', {}, ['', 'Yours', 'Reference', 'Difference'].map(h => el('th', { text: h })))),
      el('tbody', {},
        row('Integrated loudness', L.integrated_lufs, RL.integrated_lufs, ref.loudness_diff_lu, 'LUFS'),
        row('True peak', L.true_peak_dbtp, RL.true_peak_dbtp, null, 'dBTP'),
        row('Peak-to-loudness (PLR)', L.plr_db, RL.plr_db, ref.plr_diff_db, 'dB'),
        row('Loudness range', L.loudness_range_lu, RL.loudness_range_lu, ref.lra_diff_lu, 'LU'),
        row('Side/mid (width)', r.stereo.side_to_mid_db, P.stereo.side_to_mid_db, ref.width_diff_db, 'dB'),
        ref.tonal_difference_db != null
          ? el('tr', {}, el('th', { text: 'Tonal difference' }), el('td'), el('td'),
            el('td', { text: `${fmt(ref.tonal_difference_db)} dB RMS` })) : null)),
    el('p', { class: 'muted small', text: 'The tonal balance chart uses the reference as its target curve, and the level target matches its loudness unless you choose another.' }),
    ref.notes.length ? el('ul', { class: 'ref-notes' }, ref.notes.map(n => el('li', { text: n }))) : null);
}

const EXPORT_LABELS = {
  apo: ['Equalizer APO', '.apo.txt'], audacity: ['Audacity EQ curve', '.audacity.xml'],
  csv: ['Filters (CSV)', '.eq.csv'], sheet: ['Settings sheet (any DAW)', '.settings.md'], json: ['JSON', '.preset.json'],
};

async function doExport() {
  showAlert('');
  const chain = S.chain.map((s, i) => Object.assign(clone(s), { order: i + 1 }));
  const skip = chain.filter((s, i) => !S.enabled[i]).map(s => String(s.order));
  try {
    const res = await api('POST', `/api/sessions/${S.sid}/export`, { chain, skip });
    const links = res.files.map(name => {
      const fmtName = Object.keys(EXPORT_LABELS).find(k => name.endsWith(EXPORT_LABELS[k][1]));
      return el('a', { href: fileUrl(name, true), download: '', text: `⬇ ${fmtName ? EXPORT_LABELS[fmtName][0] : name}` });
    });
    $('#export-result').replaceChildren(el('div', { class: 'export-box' },
      el('strong', { text: 'Presets for the chain as shown' }),
      el('div', { class: 'muted small', text: 'Equalizer APO and Audacity get the EQ and filters; the settings sheet lists every step with values to dial into any plugin. Plugin-native preset files (FabFilter, Waves, iZotope…) are closed formats, so use the sheet or CSV for those.' }),
      el('div', { class: 'downloads' }, links)));
  } catch (e) {
    showAlert(`Export failed: ${e.message}`);
  }
}

// -------------------------------------------------------------------------- player

const audio = () => $('#audio');

function fileUrl(name, download) {
  return `/api/sessions/${S.sid}/files/${name}${download ? '?download=1' : ''}`;
}

function setupPlayer() {
  const d = S.data;
  const rendered = d.render && d.render.preview;
  $('#ab').hidden = !rendered;
  S.view = 'A';
  setView('A', false);
  $('#ab-note').textContent = rendered
    ? `A and B play at ${fmt(d.render.preview.level_lufs)} LUFS, so you hear the processing, not the volume. Press A / B to switch.`
    : '';
}

function setView(v, keepTime = true) {
  const a = audio();
  const rendered = S.data.render && S.data.render.preview;
  const t = a.currentTime, playing = !a.paused;
  S.view = rendered ? v : 'A';
  let src;
  if (rendered) src = fileUrl(S.view === 'A' ? 'A-original.wav' : 'B-processed.wav');
  else src = fileUrl(S.data.playable ? 'source' : 'preview');
  if (!a.src.endsWith(src)) {
    a.src = src;
    if (keepTime) {
      a.addEventListener('loadedmetadata', () => {
        a.currentTime = Math.min(t, a.duration || t);
        if (playing) a.play().catch(() => {});
      }, { once: true });
    }
  }
  for (const b of $('#ab').querySelectorAll('button')) b.classList.toggle('on', b.dataset.v === S.view);
  drawWave();
}

function stopAudio() {
  const a = audio();
  a.pause();
  a.removeAttribute('src');
  a.load();
  $('#play').textContent = '▶ Play';
}

function wirePlayer() {
  const a = audio();
  $('#play').addEventListener('click', () => (a.paused ? a.play().catch(e => showAlert(`Can't play: ${e.message}`)) : a.pause()));
  a.addEventListener('play', () => { $('#play').textContent = '❚❚ Pause'; tick(); });
  a.addEventListener('pause', () => { $('#play').textContent = '▶ Play'; });
  a.addEventListener('timeupdate', updateClock);
  a.addEventListener('loadedmetadata', updateClock);
  $('#ab').addEventListener('click', e => e.target.dataset.v && setView(e.target.dataset.v));
  $('#wave').addEventListener('click', e => {
    const r = e.currentTarget.getBoundingClientRect();
    const dur = a.duration || (S.data && S.data.report.file.duration_s) || 0;
    if (dur) { a.currentTime = ((e.clientX - r.left) / r.width) * dur; drawWave(); }
  });
  document.addEventListener('keydown', e => {
    if ($('#results').hidden || e.target.matches('input, select, textarea')) return;
    if (e.key === ' ' && e.target.matches('button, a, summary')) return;  // native activation
    if (e.key === ' ') { e.preventDefault(); $('#play').click(); }
    else if ((e.key === 'a' || e.key === 'b') && !$('#ab').hidden) setView(e.key.toUpperCase());
    else if (e.key === 'ArrowLeft') a.currentTime = Math.max(0, a.currentTime - 5);
    else if (e.key === 'ArrowRight') a.currentTime = a.currentTime + 5;
  });
  let rz = null;
  window.addEventListener('resize', () => {
    if (!S.data) return;
    drawWave();
    clearTimeout(rz);
    rz = setTimeout(() => { if (!$('#results').hidden) { updateEqCharts(); renderLoudness(); } }, 150);
  });
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => S.data && drawWave());
}

function tick() {
  drawWave();
  if (!audio().paused) requestAnimationFrame(tick);
}

function updateClock() {
  const a = audio();
  $('#clock').textContent = `${clock(a.currentTime)} / ${clock(a.duration || (S.data && S.data.report.file.duration_s))}`;
}

function drawWave() {
  const c = $('#wave');
  if (!S.data || c.offsetParent === null) return;
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (c.width !== Math.round(w * dpr)) c.width = Math.round(w * dpr);
  c.height = Math.round(h * dpr);
  const g = c.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const ov = S.view === 'B' && S.data.overview_processed ? S.data.overview_processed : S.data.overview;
  const dur = S.data.report.file.duration_s;
  const mid = h / 2;
  // feedback washes on the original: status color + icon + label
  const legend = [];
  if (S.view === 'A') {
    g.font = '11px system-ui, sans-serif';
    for (const ev of (S.data.report.feedback.events || [])) {
      if (ev.confidence === 'low') continue;
      for (const o of ev.occurrences || []) {
        const x0 = (o.start_s / dur) * w, x1 = Math.max(x0 + 2, (o.end_s / dur) * w);
        g.fillStyle = cssVar('--wash');
        g.fillRect(x0, 0, x1 - x0, h);
        g.fillStyle = cssVar('--critical');
        g.fillRect(x0, 0, x1 - x0, 3);
        g.fillStyle = cssVar('--ink');
        g.fillText(`▲ ${Math.round(ev.freq_hz)} Hz`, x0 + 3, 15);
      }
      legend.push(`${Math.round(ev.freq_hz)} Hz at ${(ev.occurrences || []).map(o => clock(o.start_s)).join(', ')}`);
    }
  }
  if (ov) {
    const n = ov.min.length;
    g.fillStyle = cssVar('--s1');
    for (let i = 0; i < n; i++) {
      const x = (i / n) * w;
      const top = mid - ov.max[i] * mid * 0.95, bot = mid - ov.min[i] * mid * 0.95;
      g.fillRect(x, top, Math.max(1, w / n + 0.3), Math.max(1, bot - top));
    }
  }
  g.fillStyle = cssVar('--axis');
  g.fillRect(0, mid, w, 1);
  const a = audio();
  const total = a.duration || dur;
  if (total) {
    const x = (a.currentTime / total) * w;
    g.fillStyle = cssVar('--ink');
    g.fillRect(x - 1, 0, 2, h);
  }
  $('#wave-legend').textContent = legend.length
    ? `▲ Feedback marked in the original: ${legend.join('; ')}. Click the waveform to jump there.`
    : (S.view === 'B' ? 'Processed version.' : '');
}

// -------------------------------------------------------------------------- charts

/**
 * Line chart with a crosshair tooltip and a table view.
 * series: [{name, cls ('s1'|'s2'|'ref'), x: [], y: []}]
 */
function lineChart(card, opt) {
  card.replaceChildren();
  const head = el('div', { class: 'card-head' }, el('h2', { text: opt.title }));
  const toggle = el('button', { type: 'button', text: 'Table view', 'aria-pressed': 'false' });
  head.append(toggle);
  card.append(head);
  if (opt.sub) card.append(el('p', { class: 'chart-sub', text: opt.sub }));
  const shown = opt.series.filter(s => s.x.length);
  if (shown.length >= 2) {
    card.append(el('div', { class: 'legend' },
      shown.map(s => el('span', {}, el('i', { class: s.cls }), s.name))));
  }
  const box = el('div', { class: 'chart' });
  card.append(box);
  const W = Math.max(320, Math.round(box.clientWidth || 560)), H = opt.height || 260;
  const m = { l: 44, r: 12, t: 22, b: 30 };
  card._chart = opt;
  const iw = W - m.l - m.r, ih = H - m.t - m.b;
  const logx = opt.xScale === 'log';
  const [x0, x1] = opt.xDomain, [y0, y1] = opt.yDomain;
  const X = v => m.l + (logx ? Math.log(v / x0) / Math.log(x1 / x0) : (v - x0) / (x1 - x0)) * iw;
  const Y = v => m.t + (1 - (Math.min(y1, Math.max(y0, v)) - y0) / (y1 - y0)) * ih;
  const svg = sv('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': opt.title });
  const grid = sv('g', { class: 'grid' }), axis = sv('g', { class: 'axis' });
  for (const t of opt.yTicks) {
    grid.append(sv('line', { x1: m.l, x2: W - m.r, y1: Y(t), y2: Y(t) }));
    const tx = sv('text', { x: m.l - 6, y: Y(t) + 3.5, 'text-anchor': 'end' });
    tx.textContent = opt.yFmt ? opt.yFmt(t) : String(t);
    axis.append(tx);
  }
  axis.append(sv('line', { x1: m.l, x2: W - m.r, y1: m.t + ih, y2: m.t + ih }));
  for (const t of opt.xTicks) {
    const tx = sv('text', { x: X(t), y: H - m.b + 16, 'text-anchor': 'middle' });
    tx.textContent = opt.xFmt(t);
    axis.append(tx);
  }
  const yl = sv('text', { x: 4, y: 11, class: 'title' });
  yl.textContent = opt.yLabel;
  axis.append(yl);
  svg.append(grid, axis);
  if (opt.zero != null && opt.zero > y0 && opt.zero < y1) {
    svg.append(sv('line', { class: 'zero', x1: m.l, x2: W - m.r, y1: Y(opt.zero), y2: Y(opt.zero) }));
  }
  for (const s of opt.series) {
    if (!s.x.length) continue;
    const d = s.x.map((xv, i) => `${i ? 'L' : 'M'}${X(xv).toFixed(1)},${Y(s.y[i]).toFixed(1)}`).join('');
    svg.append(sv('path', { class: `line ${s.cls}`, d }));
  }
  for (const p of opt.points || []) {
    svg.append(sv('circle', { class: p.cut ? 'dot cut' : 'dot', cx: X(p.x), cy: Y(p.y), r: 5 }));
  }
  // hover layer
  const cross = sv('line', { class: 'crosshair', y1: m.t, y2: m.t + ih, visibility: 'hidden' });
  const dots = shown.map(s => sv('circle', { class: `hover-dot ${s.cls}`, r: 4, visibility: 'hidden' }));
  const hit = sv('rect', { class: 'hit', x: m.l, y: m.t, width: iw, height: ih });
  svg.append(cross, ...dots, hit);
  const tip = $('#tooltip');
  const invX = px => {
    const f = (px - m.l) / iw;
    return logx ? x0 * Math.pow(x1 / x0, f) : x0 + f * (x1 - x0);
  };
  const nearest = (arr, v) => {
    let best = 0, bd = Infinity;
    for (let i = 0; i < arr.length; i++) {
      const dd = Math.abs(logx ? Math.log(arr[i] / v) : arr[i] - v);
      if (dd < bd) { bd = dd; best = i; }
    }
    return best;
  };
  const move = e => {
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const xv = invX(px);
    const ref = shown[0];
    if (!ref) return;
    const xi = ref.x[nearest(ref.x, xv)];
    cross.setAttribute('x1', X(xi)); cross.setAttribute('x2', X(xi));
    cross.setAttribute('visibility', 'visible');
    const rows = [];
    shown.forEach((s, k) => {
      const i = nearest(s.x, xi);
      dots[k].setAttribute('cx', X(s.x[i])); dots[k].setAttribute('cy', Y(s.y[i]));
      dots[k].setAttribute('visibility', 'visible');
      rows.push(el('div', { class: 'tt-row' }, el('span', {}, el('i', { class: s.cls }), s.name),
        el('strong', { text: opt.yFmtTip ? opt.yFmtTip(s.y[i]) : fmt(s.y[i]) })));
    });
    tip.replaceChildren(el('div', { class: 'tt-head', text: opt.xFmtTip(xi) }), ...rows);
    tip.hidden = false;
    const tx = e.clientX + 14, ty = e.clientY + 14;
    tip.style.left = `${Math.min(tx, innerWidth - tip.offsetWidth - 8)}px`;
    tip.style.top = `${Math.min(ty, innerHeight - tip.offsetHeight - 8)}px`;
  };
  const leave = () => {
    tip.hidden = true;
    cross.setAttribute('visibility', 'hidden');
    dots.forEach(d => d.setAttribute('visibility', 'hidden'));
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerleave', leave);
  box.append(svg);
  // table view
  const table = el('div', { class: 'table-scroll', hidden: true });
  toggle.addEventListener('click', () => {
    const on = table.hidden;
    if (on && !table.firstChild) table.append(buildTable(opt, shown));
    table.hidden = !on;
    svg.style.display = on ? 'none' : '';
    toggle.textContent = on ? 'Chart view' : 'Table view';
    toggle.setAttribute('aria-pressed', String(on));
  });
  box.append(table);
}

function buildTable(opt, shown) {
  const xs = [...new Set(shown.flatMap(s => s.x))].sort((a, b) => a - b);
  const maps = shown.map(s => new Map(s.x.map((x, i) => [x, s.y[i]])));
  return el('table', {},
    el('thead', {}, el('tr', {}, el('th', { text: opt.xName }), shown.map(s => el('th', { text: s.name })))),
    el('tbody', {}, xs.map(x => el('tr', {}, el('td', { text: opt.xFmtTip(x) }),
      maps.map(mp => el('td', { text: mp.has(x) ? fmt(mp.get(x)) : '' }))))));
}

const FREQ_TICKS = [20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
const fTick = f => f >= 1000 ? `${f / 1000}k` : String(f);
const ticks = (lo, hi, step) => { const t = []; for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) t.push(v); return t; };

// RBJ biquad magnitude, matching mastercheck.dsp.biquad
function biquadDb(kind, f0, gain, q, fs, f) {
  f0 = Math.min(f0, 0.49 * fs);
  const A = Math.pow(10, gain / 40), w0 = 2 * Math.PI * f0 / fs, cw = Math.cos(w0), sw = Math.sin(w0);
  const al = sw / (2 * q);
  let b, a;
  if (kind === 'lowshelf' || kind === 'highshelf') {
    const sa = 2 * Math.sqrt(A) * al, s = kind === 'lowshelf' ? 1 : -1;
    b = [A * ((A + 1) - s * (A - 1) * cw + sa), s * 2 * A * ((A - 1) - s * (A + 1) * cw), A * ((A + 1) - s * (A - 1) * cw - sa)];
    a = [(A + 1) + s * (A - 1) * cw + sa, -s * 2 * ((A - 1) + s * (A + 1) * cw), (A + 1) + s * (A - 1) * cw - sa];
  } else {
    b = [1 + al * A, -2 * cw, 1 - al * A];
    a = [1 + al / A, -2 * cw, 1 - al / A];
  }
  const w = 2 * Math.PI * f / fs, c1 = Math.cos(w), s1 = Math.sin(w), c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
  const nr = b[0] + b[1] * c1 + b[2] * c2, ni = -(b[1] * s1 + b[2] * s2);
  const dr = a[0] + a[1] * c1 + a[2] * c2, di = -(a[1] * s1 + a[2] * s2);
  return 10 * Math.log10((nr * nr + ni * ni) / (dr * dr + di * di));
}

/** Static response (dB) of the enabled filtering steps at frequency f. */
function chainResponseDb(f, fs, which = 'all') {
  let db = 0;
  S.chain.forEach((s, i) => {
    if (!S.enabled[i]) return;
    const p = s.params || {};
    if (s.processor === 'eq' && (which === 'all' || which === 'eq')) {
      for (const b of p.bands || []) {
        if (!(b.freq_hz > 0 && b.q > 0) || b.type === 'dynamic_notch' || b.freq_hz >= 0.49 * fs) continue;
        const kind = b.type === 'notch' ? 'peak' : b.type;
        db += biquadDb(kind, b.freq_hz, Number(b.gain_db) || 0, b.q, fs, f);
      }
    } else if (s.processor === 'filter' && which === 'all' && p.freq_hz > 0) {
      const n = Math.max(1, Math.round((p.slope_db_per_oct || 12) / 6));
      const ratio = p.type === 'lowpass' ? f / p.freq_hz : p.freq_hz / f;
      db += -10 * Math.log10(1 + Math.pow(ratio, 2 * n));
    }
  });
  return db;
}

function eqBands() {
  const out = [];
  S.chain.forEach((s, i) => {
    if (S.enabled[i] && s.processor === 'eq') for (const b of s.params.bands || []) out.push(b);
  });
  return out;
}

function updateEqCharts() {
  const eq = S.data.report.eq, fs = S.data.report.file.sample_rate;
  if (!eq.measured || !eq.spectrum) {
    $('#spectrum-card').replaceChildren(el('h2', { text: 'Spectrum' }),
      el('p', { class: 'muted', text: 'Not measured: the file is too short or silent.' }));
    $('#eq-card').replaceChildren();
    return;
  }
  const sp = eq.spectrum, fx = sp.freq_hz;
  const predicted = sp.measured_db.map((v, i) => v + chainResponseDb(fx[i], fs));
  const all = [...sp.measured_db, ...sp.reference_db, ...predicted];
  const lo = Math.floor(Math.min(...all) / 6) * 6, hi = Math.ceil(Math.max(...all) / 6) * 6;
  lineChart($('#spectrum-card'), {
    title: 'Tonal balance',
    sub: `1/6-octave band level relative to 1 kHz. Target: ${eq.reference_curve}. Balance error ${fmt(eq.balance_error_db)} dB.`,
    series: [
      { name: 'Measured', cls: 's1', x: fx, y: sp.measured_db },
      { name: 'After the chain (predicted)', cls: 's2', x: fx, y: predicted },
      { name: S.data.report.reference ? 'Reference track' : `Reference (${eq.reference_curve})`, cls: 'ref', x: fx, y: sp.reference_db },
    ],
    xScale: 'log', xDomain: [20, 20000], xTicks: FREQ_TICKS, xFmt: fTick, xFmtTip: hz, xName: 'Frequency',
    yDomain: [lo, hi], yTicks: ticks(lo, hi, 6), yLabel: 'dB', yFmtTip: v => `${sgn(v)} dB`,
  });
  // EQ curve: dense sampling of the enabled EQ steps
  const nyq = Math.min(20000, fs * 0.49);
  const xs = [];
  for (let i = 0; i <= 240; i++) xs.push(20 * Math.pow(nyq / 20, i / 240));
  const ys = xs.map(f => chainResponseDb(f, fs, 'eq'));
  const bands = eqBands().filter(b => b.type !== 'dynamic_notch' && b.freq_hz < nyq);
  const ext = Math.max(6, ...ys.map(Math.abs), ...bands.map(b => Math.abs(b.gain_db || 0)));
  const lim = Math.min(48, Math.ceil(ext / 3) * 3);
  const dyn = eqBands().filter(b => b.type === 'dynamic_notch');
  lineChart($('#eq-card'), {
    title: 'EQ curve',
    sub: 'Combined response of the enabled EQ and notch bands.' +
      (dyn.length ? ` Dynamic notches (${dyn.map(b => hz(b.freq_hz)).join(', ')}) only act while feedback rings, so they are not drawn.` : ''),
    series: [{ name: 'EQ gain', cls: 's1', x: xs, y: ys }],
    points: bands.map(b => ({ x: b.freq_hz, y: chainResponseDb(b.freq_hz, fs, 'eq'), cut: b.gain_db < 0 })),
    xScale: 'log', xDomain: [20, 20000], xTicks: FREQ_TICKS, xFmt: fTick, xFmtTip: hz, xName: 'Frequency',
    yDomain: [-lim, lim], yTicks: ticks(-lim, lim, lim > 12 ? 6 : 3), yLabel: 'dB', zero: 0,
    yFmtTip: v => `${sgn(v)} dB`,
  });
}

function renderLoudness() {
  const r = S.data.report, tl = r.loudness.timeline;
  const card = $('#loudness-card');
  if (!tl || !tl.short_term_lufs || !tl.short_term_lufs.length) {
    card.replaceChildren(el('h2', { text: 'Loudness over time' }),
      el('p', { class: 'muted', text: 'The file is too short for a loudness timeline.' }));
    return;
  }
  const mk = t => {
    const x = [], y = [];
    t.short_term_lufs.forEach((v, i) => { if (v != null && isFinite(v) && v > -70) { x.push(1.5 + i * t.hop_s); y.push(v); } });
    return { x, y };
  };
  const a = mk(tl);
  const series = [{ name: 'Original', cls: 's1', ...a }];
  const after = S.data.render && S.data.render.after_loudness_timeline;
  if (after) series.push({ name: 'Processed', cls: 's2', ...mk(after) });
  const target = r.target.integrated_lufs;
  const xmax = Math.max(r.file.duration_s, 1);
  series.push({ name: `Target (${fmt(target, 0)} LUFS)`, cls: 'ref', x: a.x, y: a.x.map(() => target) });
  const vals = series.flatMap(s => s.y);
  // Quiet gaps can read far below the music; values under the floor are pinned to it.
  const lo = Math.max(Math.floor((target - 30) / 6) * 6, Math.floor((Math.min(...vals) - 2) / 6) * 6), hi = Math.ceil((Math.max(...vals) + 1) / 6) * 6;
  const step = xmax > 1200 ? 300 : xmax > 300 ? 60 : xmax > 60 ? 15 : 5;
  lineChart(card, {
    title: 'Loudness over time',
    sub: 'Short-term loudness (3 s window).' + (Math.min(...vals) < lo
      ? ' Quieter passages are drawn at the bottom edge; hover for exact values.' : ''),
    series, height: 200,
    xScale: 'lin', xDomain: [0, xmax], xTicks: ticks(0, xmax, step), xFmt: clock, xFmtTip: clock, xName: 'Time',
    yDomain: [lo, hi], yTicks: ticks(lo, hi, 6), yLabel: 'LUFS', yFmtTip: v => `${fmt(v)} LUFS`,
  });
}

// --------------------------------------------------------------------- chain editor

const BAND_TYPES = ['peak', 'lowshelf', 'highshelf', 'notch', 'dynamic_notch'];
const PARAM_LABELS = {
  freq_hz: 'Frequency (Hz)', gain_db: 'Gain (dB)', q: 'Q', fundamental_hz: 'Fundamental (Hz)',
  harmonics: 'Harmonics', reduction_db: 'Reduction (dB)', input_gain_db: 'Input gain (dB)',
  ceiling_dbtp: 'Ceiling (dBTP)', lookahead_ms: 'Lookahead (ms)', release_ms: 'Release (ms)',
  slope_db_per_oct: 'Slope (dB/oct)', threshold_db: 'Threshold (dB)', ratio: 'Ratio',
  attack_ms: 'Attack (ms)', mono_below_hz: 'Mono below (Hz)', target_range_lu: 'Target range (LU)',
  trim_start_s: 'Trim start (s)', trim_end_s: 'Trim end (s)', pan_correction_db: 'Pan correction (dB)',
};
const READ_ONLY = new Set(['input_gain_db', 'expected_gain_reduction_db', 'learn_from', 'strength', 'severity', 'note']);

let eqTimer = null;
function chainChanged() {
  clearTimeout(eqTimer);
  eqTimer = setTimeout(updateEqCharts, 60);
}

function renderChain() {
  const ol = $('#chain');
  ol.replaceChildren();
  S.chain.forEach((s, i) => {
    const li = el('li', { class: S.enabled[i] ? 'step' : 'step off' });
    const cb = el('input', { type: 'checkbox', id: `step-${i}`, 'aria-label': `Use ${s.name}` });
    cb.checked = S.enabled[i];
    cb.addEventListener('change', () => {
      S.enabled[i] = cb.checked;
      li.classList.toggle('off', !cb.checked);
      chainChanged();
    });
    li.append(el('div', { class: 'step-head' }, cb,
      el('label', { class: 'title', for: `step-${i}`, text: `${i + 1}. ${s.name}` }),
      el('span', { class: 'badge', text: s.processor }),
      s.confidence ? el('span', { class: 'badge', text: `${s.confidence} confidence` }) : null));
    if (s.reason) li.append(el('details', {}, el('summary', { text: 'Why' }), el('p', { text: s.reason })));
    li.append(paramEditor(s));
    ol.append(li);
  });
  if (!S.chain.length) ol.append(el('li', { class: 'none', text: 'Nothing to do: the file already meets the target.' }));
}

function numberInput(value, onChange, step = 'any') {
  const inp = el('input', { type: 'number', step });
  inp.value = value;
  inp.addEventListener('input', () => {
    const v = parseFloat(inp.value);
    if (isFinite(v)) { onChange(v); chainChanged(); }
  });
  return inp;
}

function paramEditor(s) {
  const wrap = el('div', {});
  const p = s.params || (s.params = {});
  const fields = el('div', { class: 'params' });
  for (const [k, v] of Object.entries(p)) {
    if (k === 'bands') continue;
    const label = PARAM_LABELS[k] || k.replace(/_/g, ' ');
    if (typeof v === 'number' && !READ_ONLY.has(k)) {
      fields.append(el('label', {}, label, numberInput(v, nv => { p[k] = nv; })));
    } else if (typeof v === 'boolean') {
      const c = el('input', { type: 'checkbox' });
      c.checked = v;
      c.addEventListener('change', () => { p[k] = c.checked; });
      fields.append(el('label', {}, label, c));
    } else if (v != null && typeof v !== 'object') {
      fields.append(el('span', { class: 'ro' }, `${label}: ${v}`));
    }
  }
  if (fields.childElementCount) wrap.append(fields);
  if (Array.isArray(p.bands)) wrap.append(bandTable(s));
  return wrap;
}

function bandTable(s) {
  const bands = s.params.bands;
  const box = el('div', {});
  const draw = () => {
    const tb = el('tbody', {});
    bands.forEach((b, j) => {
      const type = el('select', { 'aria-label': 'Band type' }, BAND_TYPES.map(t => el('option', { value: t, text: t.replace('_', ' ') })));
      if (!BAND_TYPES.includes(b.type)) type.append(el('option', { value: b.type, text: b.type }));
      type.value = b.type;
      type.addEventListener('change', () => { b.type = type.value; chainChanged(); draw(); });
      const occ = (b.occurrences || []).map(o => `${clock(o.start_s)}–${clock(o.end_s)}`).join(', ');
      tb.append(el('tr', {},
        el('td', {}, type),
        el('td', {}, numberInput(b.freq_hz, v => { b.freq_hz = v; }, '1')),
        el('td', {}, numberInput(b.gain_db, v => { b.gain_db = v; }, '0.5')),
        el('td', {}, numberInput(b.q ?? 1, v => { b.q = v; }, '0.1')),
        el('td', { class: 'when', text: b.type === 'dynamic_notch' ? (occ ? `active ${occ}` : 'no times: acts as a static notch') : '' }),
        el('td', {}, el('button', {
          type: 'button', class: 'link', text: 'Remove', 'aria-label': `Remove band ${j + 1}`,
          onclick: () => { bands.splice(j, 1); chainChanged(); draw(); },
        }))));
    });
    box.replaceChildren(
      el('table', { class: 'bands' },
        el('thead', {}, el('tr', {}, ['Type', 'Freq (Hz)', 'Gain (dB)', 'Q', '', ''].map(h => el('th', { text: h })))),
        tb),
      el('button', {
        type: 'button', class: 'add-band', text: '+ Add band',
        onclick: () => { bands.push({ type: 'peak', freq_hz: 1000, gain_db: 0, q: 1.0 }); chainChanged(); draw(); },
      }));
  };
  draw();
  return box;
}

// -------------------------------------------------------------------------- render

async function doRender() {
  if (S.busy) return;
  showAlert('');
  const chain = S.chain.map((s, i) => Object.assign(clone(s), { order: i + 1 }));
  const skip = chain.filter((s, i) => !S.enabled[i]).map(s => String(s.order));
  setBusy(true);
  stopAudio();
  $('#render-result').replaceChildren();
  try {
    const job = await api('POST', `/api/sessions/${S.sid}/render`, {
      chain, skip, target: $('#render-target').value, bit_depth: $('#bit-depth').value,
    });
    await runJob(job, 'Rendering');
    const keepChain = S.chain, keepEnabled = S.enabled;
    S.data = await api('GET', `/api/sessions/${S.sid}`);
    S.chain = keepChain;
    S.enabled = keepEnabled;
    setupPlayer();
    setView('B', false);
    renderLoudness();
    renderRenderResult();
    $('#render-result').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    showAlert(`Render failed: ${e.message}`);
    setupPlayer();
  } finally {
    setBusy(false);
  }
}

function renderRenderResult() {
  const box = $('#render-result');
  box.replaceChildren();
  const R = S.data.render;
  if (!R) return;
  const b = R.before, a = R.after;
  box.append(el('h2', { text: `Result · ${R.target.name} (${fmt(R.target.integrated_lufs, 0)} LUFS, ${fmt(R.target.true_peak_dbtp)} dBTP)` }));
  if (b && a) {
    const yes = v => v ? 'yes' : 'no';
    const list = v => (v && v.length) ? v.map(x => `${x} Hz`).join(', ') : 'none';
    const cnt = i => `${i.high} high · ${i.medium} medium · ${i.low} low`;
    const rows = [
      ['Integrated loudness', `${fmt(b.integrated_lufs)} LUFS`, `${fmt(a.integrated_lufs)} LUFS`],
      ['True peak', `${fmt(b.true_peak_dbtp)} dBTP`, `${fmt(a.true_peak_dbtp)} dBTP`],
      ['Loudness range', `${fmt(b.loudness_range_lu)} LU`, `${fmt(a.loudness_range_lu)} LU`],
      ['Feedback', list(b.feedback), list(a.feedback)],
      ['Hum', yes(b.hum), yes(a.hum)],
      ['Clipped peaks', String(b.clipping_events), String(a.clipping_events)],
      ['Noise floor', b.noise_floor_dbfs == null ? 'not measurable' : `${fmt(b.noise_floor_dbfs)} dBFS`,
        a.noise_floor_dbfs == null ? 'not measurable' : `${fmt(a.noise_floor_dbfs)} dBFS`],
      ['Tonal balance error', `${fmt(b.tonal_balance_error_db)} dB`, `${fmt(a.tonal_balance_error_db)} dB`],
      ['Issues', cnt(b.issues), cnt(a.issues)],
    ];
    box.append(el('table', { class: 'compare' },
      el('thead', {}, el('tr', {}, el('th', { text: '' }), el('th', { text: 'Before' }), el('th', { text: 'After' }))),
      el('tbody', {}, rows.map(r => el('tr', {}, r.map((c, i) => el(i ? 'td' : 'th', { text: c })))))));
  }
  const dl = (name, label, primary) => el('a', { href: fileUrl(name, true), class: primary ? 'primary' : null, text: label, download: '' });
  box.append(el('div', { class: 'downloads' },
    dl('mastered.wav', `⬇ Processed file (${S.data.meta.bit_depth === '32f' ? '32-bit float' : `${S.data.meta.bit_depth || 24}-bit`} WAV)`, true),
    R.preview ? dl('A-original.wav', 'A (original, level-matched)') : null,
    R.preview ? dl('B-processed.wav', 'B (processed, level-matched)') : null,
    dl('render.md', 'Render report (Markdown)'),
    dl('report.json', 'Analysis (JSON)')));
  const left = R.after_issues || [];
  box.append(el('h2', { text: 'Still to check' }));
  const ul = el('ul', { class: 'issues' });
  if (!left.length) ul.append(el('li', { class: 'none', text: 'The re-analysis found no remaining issues.' }));
  for (const i of left) {
    ul.append(el('li', {}, status(i.severity, i.severity), el('span', { class: 'area', text: i.area }), el('span', { text: i.message })));
  }
  box.append(ul);
  box.append(el('details', {}, el('summary', { text: 'Steps run' }),
    el('ol', { class: 'steps-run' }, (R.steps || []).map(s =>
      el('li', { text: `${s.name}: ${s.status}${s.seconds != null ? ` (${fmt(s.seconds, 2)} s)` : ''}` })))));
}

document.addEventListener('DOMContentLoaded', init);
