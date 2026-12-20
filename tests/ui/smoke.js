// Browser smoke test for the web UI, run by tests/test_web_ui.py.
// usage: node smoke.js BASE_URL AUDIO_FILE SCREENSHOT
const { chromium } = require('playwright');
const [base, file, shot] = process.argv.slice(2);
const fail = msg => { console.error('FAIL: ' + msg); process.exit(1); };
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1280, height: 900 } });
  const errs = [];
  p.on('pageerror', e => errs.push(e.message));
  p.on('console', m => m.type() === 'error' && errs.push(m.text()));
  await p.goto(base);
  await p.selectOption('#content', 'music');
  await p.setInputFiles('#file', file);
  await p.waitForSelector('#results:not([hidden])', { timeout: 120000 });
  if (!(await p.textContent('#tiles')).includes('LUFS')) fail('no loudness tile');
  const steps = await p.$$('#chain .step');
  if (!steps.length) fail('empty chain');
  // hover tooltip lists every series
  const hit = await p.$('#spectrum-card .hit');
  await hit.scrollIntoViewIfNeeded();
  const bb = await hit.boundingBox();
  await p.mouse.move(bb.x + bb.width / 2, bb.y + bb.height / 2, { steps: 4 });
  const tip = await p.textContent('#tooltip');
  if (!tip.includes('Measured') || !tip.includes('Reference')) fail('tooltip: ' + tip);
  // turning off the first step updates its card and goes into the render's skip list
  await (await steps[0].$('input[type=checkbox]')).uncheck();
  await p.click('#render');
  await p.waitForSelector('#render-result table.compare', { timeout: 180000 });
  if (!(await p.isVisible('#ab'))) fail('A/B switch not shown');
  const ran = await p.$$eval('#render-result .steps-run li', e => e.map(x => x.textContent));
  if (!ran[0].endsWith('skipped')) fail('first step not skipped: ' + ran[0]);
  const href = await p.getAttribute('.downloads a.primary', 'href');
  const r = await p.request.get(base.replace(/\/$/, '') + href);
  if (r.status() !== 200 || (await r.body()).slice(0, 4).toString() !== 'RIFF') fail('download');
  await p.screenshot({ path: shot, fullPage: true });
  if (errs.length) fail('page errors: ' + errs.join(' | '));
  console.log('ok');
  await b.close();
})().catch(e => fail(e.stack || String(e)));
