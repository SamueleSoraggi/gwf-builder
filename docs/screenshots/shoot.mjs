// Take the documentation screenshots with headless Chrome over the DevTools protocol.
// Run through make_screenshots.sh, which starts the servers this script visits.
// Needs Node >= 22 (built-in WebSocket) and Chrome (set CHROME to its path if needed).
import { spawn } from 'node:child_process';
import { writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const [outDir, editorBranching, editorLocal, viewBranching, viewLocal, viewExpanded] = process.argv.slice(2);
const chromePath = process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';

// Clicks a block on the canvas the way a user does (pointerdown + pointerup without moving).
const clickBlock = name => `(() => {
  const el = [...document.querySelectorAll('.block')].find(e => e.querySelector('.name span').textContent === '${name}');
  el.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerId: 1 })); el.onpointerup(); })();`;
const openHelp = text => `[...document.querySelectorAll('button.q')].find(b => b.getAttribute('aria-label') === 'Help: ${text}').click();`;

const shots = [
  { file: 'editor-overview.png', url: editorBranching, w: 2560, h: 620, dpr: 1.25 },
  { file: 'editor-settings.png', url: editorBranching, w: 1500, h: 900, js: openHelp('Globals (name = value)') },
  { file: 'editor-block-help.png', url: editorBranching, w: 1500, h: 900,
    js: clickBlock('call') + openHelp('Parallelize over (name = values)') },
  { file: 'editor-command.png', url: editorBranching, w: 1500, h: 900,
    js: clickBlock('merge') + `document.querySelector('#command').scrollIntoView();` + openHelp('Command') },
  { file: 'editor-template.png', url: editorBranching, w: 1500, h: 900,
    js: clickBlock('align') + openHelp('Template arguments (name = value)') },
  { file: 'editor-environment.png', url: editorBranching, w: 1500, h: 900,
    js: clickBlock('annotate') + `document.querySelector('#environment').scrollIntoView({ block: 'center' });` + openHelp('Environment') },
  { file: 'editor-usage.png', url: editorLocal, w: 1500, h: 900,
    js: clickBlock('summarize') + `document.querySelector('#usage-toggle').click(); document.querySelector('#usage').scrollIntoView();` },
  { file: 'viewer-branching.png', url: viewBranching, w: 1150, h: 340 },
  { file: 'viewer-local-run.png', url: viewLocal, w: 800, h: 220 },
  { file: 'viewer-expanded.png', url: viewExpanded, w: 900, h: 620 },
];

const chrome = spawn(chromePath, ['--headless', '--disable-gpu', '--hide-scrollbars', '--remote-debugging-port=9333',
  `--user-data-dir=${mkdtempSync(join(tmpdir(), 'gwfb-shots-'))}`, 'about:blank']);
const sleep = ms => new Promise(r => setTimeout(r, ms));
let tabs;
for (let i = 0; i < 50 && !tabs; i++) {
  try { tabs = await (await fetch('http://127.0.0.1:9333/json')).json(); } catch { await sleep(200); }
}
const ws = new WebSocket(tabs.find(t => t.type === 'page').webSocketDebuggerUrl);
await new Promise(r => (ws.onopen = r));
let id = 0;
const pending = {};
ws.onmessage = m => { const d = JSON.parse(m.data); pending[d.id]?.(d); };
const cmd = (method, params = {}) => new Promise(r => { pending[++id] = r; ws.send(JSON.stringify({ id, method, params })); });

for (const s of shots) {
  await cmd('Emulation.setDeviceMetricsOverride', { width: s.w, height: s.h, deviceScaleFactor: s.dpr || 2, mobile: false });
  await cmd('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'light' }] });
  await cmd('Page.navigate', { url: s.url });
  await sleep(2500);
  // Show repo-relative paths instead of the absolute path of the machine taking the shots.
  const mask = `for (const el of document.querySelectorAll('#file, body > small')) el.innerHTML = el.innerHTML.replace(${JSON.stringify(process.env.ROOT + '/')}, '');`;
  {
    const r = await cmd('Runtime.evaluate', { expression: mask + (s.js || '') });
    if (r.result?.exceptionDetails) throw new Error(`${s.file}: ${r.result.exceptionDetails.exception?.description}`);
  }
  await sleep(400);
  const { result } = await cmd('Page.captureScreenshot', { format: 'png' });
  writeFileSync(join(outDir, s.file), Buffer.from(result.data, 'base64'));
  console.log('wrote', s.file);
}
chrome.kill();
process.exit(0);
