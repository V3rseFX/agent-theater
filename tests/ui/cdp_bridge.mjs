// Minimal Chrome DevTools Protocol bridge: starts a headless Edge (own temp profile), loads a URL,
// then answers JSON commands on stdin ({"cmd":"eval","expr":"...","tag":"x"} / {"cmd":"logs"} / {"cmd":"quit"}).
// No window is shown and no screenshots are taken.
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import readline from 'node:readline';

const [url, dbgPort = '9344', width = '1600', height = '1000'] = process.argv.slice(2);
const EDGE = 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const prof = mkdtempSync(path.join(tmpdir(), 'at-edge-'));
const proc = spawn(EDGE, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  `--user-data-dir=${prof}`, `--remote-debugging-port=${dbgPort}`, `--window-size=${width},${height}`,
  '--autoplay-policy=no-user-gesture-required',
  '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding', '--disable-background-timer-throttling',
  '--disable-features=CalculateNativeWinOcclusion', 'about:blank',
], { stdio: 'ignore' });
console.log('EDGEPID ' + proc.pid);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const jget = async p => (await fetch(`http://127.0.0.1:${dbgPort}${p}`)).json();

let target = null;
for (let i = 0; i < 80 && !target; i++) {
  try { target = (await jget('/json/list')).find(t => t.type === 'page'); } catch { /* not up yet */ }
  if (!target) await sleep(250);
}
if (!target) { console.log('FATAL no page target'); process.exit(2); }

const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise(r => ws.addEventListener('open', r));
let nid = 0;
const pending = new Map();
const logs = [];
ws.addEventListener('message', ev => {
  const m = JSON.parse(ev.data);
  if (m.id && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); return; }
  if (m.method === 'Runtime.consoleAPICalled') logs.push(`console.${m.params.type}: ` + m.params.args.map(a => a.value ?? a.description).join(' '));
  else if (m.method === 'Runtime.exceptionThrown') logs.push('EXCEPTION: ' + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  else if (m.method === 'Log.entryAdded') logs.push(`log.${m.params.entry.level}: ${m.params.entry.text} ${m.params.entry.url || ''}`);
});
const send = (method, params = {}) => new Promise(res => { const i = ++nid; pending.set(i, res); ws.send(JSON.stringify({ id: i, method, params })); });
await send('Runtime.enable'); await send('Log.enable'); await send('Page.enable');
await send('Emulation.setDeviceMetricsOverride', { width: +width, height: +height, deviceScaleFactor: 1, mobile: false });
await send('Emulation.setFocusEmulationEnabled', { enabled: true });
await send('Page.bringToFront');
// a fresh profile would open in Space once (it is new); these checks start in Grid and switch by themselves
await send('Page.addScriptToEvaluateOnNewDocument', { source: "try { localStorage.setItem('theater.space.seen', '1'); } catch (e) {}" });
await send('Page.navigate', { url });
console.log('READY');

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', async line => {
  let cmd; try { cmd = JSON.parse(line); } catch { return; }
  if (cmd.cmd === 'eval') {
    const r = await send('Runtime.evaluate', { expression: cmd.expr, awaitPromise: true, returnByValue: true });
    const ex = r.result?.exceptionDetails;
    console.log('RESULT ' + JSON.stringify({ tag: cmd.tag, value: r.result?.result?.value, error: ex ? (ex.exception?.description || ex.text) : (r.error ? r.error.message : undefined) }));
  } else if (cmd.cmd === 'viewport') {
    await send('Emulation.setDeviceMetricsOverride', { width: cmd.w, height: cmd.h, deviceScaleFactor: 1, mobile: false });
    console.log('RESULT ' + JSON.stringify({ tag: cmd.tag, value: true }));
  } else if (cmd.cmd === 'media') {
    await send('Emulation.setEmulatedMedia', { features: cmd.features || [] });
    console.log('RESULT ' + JSON.stringify({ tag: cmd.tag, value: true }));
  } else if (cmd.cmd === 'shot') {
    // a picture of THIS headless page only (never the real window), written to cmd.path
    const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    let ok = false;
    try { writeFileSync(cmd.path, Buffer.from(r.result.data, 'base64')); ok = true; } catch { /* reported below */ }
    console.log('RESULT ' + JSON.stringify({ tag: cmd.tag, value: ok }));
  } else if (cmd.cmd === 'logs') {
    console.log('RESULT ' + JSON.stringify({ tag: cmd.tag, value: logs.splice(0) }));
  } else if (cmd.cmd === 'quit') {
    try { await send('Browser.close'); } catch { /* ignore */ }
    try { proc.kill(); } catch { /* ignore */ }
    await sleep(1500);   // let Edge release its profile files before deleting them
    try { rmSync(prof, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 }); } catch { /* ignore */ }
    process.exit(0);
  }
});
