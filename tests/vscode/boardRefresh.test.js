// Real console controls, fake clock, no remote requests.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const vm = require('node:vm');
const path = require('node:path');
const fs = require('node:fs');
const { SharedBoardServer } = require('../../vscode/out/shared.js');
const consoleDir = path.join(__dirname, '../../vscode/out/console');
const app = fs.readFileSync(path.join(consoleDir,'app.js'),'utf8');

function controls({ shared = true, supported = true, token = false } = {}) {
  const calls = [], timers = new Map();
  const state = { member: shared, families: [{ current: true }] };
  const widget = () => ({ addEventListener(event, fn) { this[event] = fn; }, setAttribute(k,v) { this[k] = v; } });
  const toggle = widget(), manual = widget(), status = widget();
  const doc = { ...widget(), hidden: false }, win = { ...widget(), parent: {} };
  const g = {
    setTimeout(fn, ms) { timers.set(fn, ms); return fn; }, clearTimeout(id) { timers.delete(id); },
    AbortController, PARENT: 'vscode-webview://test', window: win, document: doc, S: { state },
    TOKEN: token ? 'demo' : '', FAMILY: shared && !token ? 'shared:demo' : 'demo',
    $: id => ({ '#btn-auto-refresh':toggle, '#btn-refresh':manual, '#hstat':status }[id]),
    refresh: async (force) => calls.push(force ? 'manual' : 'local state'),
    joinPoll() {}, runnerPoll() {}, renderFamilies() {}, famPath: p => p, authed: () => ({}),
    fetch: async (p) => { calls.push(p); return { ok: supported, json: async () => ({ needs_you: 3, power:'running' }) }; }
  };
  const body = app.slice(app.indexOf('function installRefreshControls()'),app.indexOf('// ------------------------------------------------------------------ boot'));
  const period = app.match(/const POLL_MS = [\d_]+;/)[0];
  vm.runInNewContext(period + '\n' + body + '\ninstallRefreshControls();',g);
  const fire = async () => {
    const [[fn, ms]] = timers;
    assert.equal(ms,300000);
    timers.delete(fn);
    await fn();
  };
  return {calls,timers,toggle,manual,doc,win,fire,state,status};
}
test('shared view is manual by default, suspends while hidden and only schedules summaries', async () => {
  for (const token of [false,true]) {
    const c = controls({ token });
    assert.equal(c.timers.size,0);
    assert.equal(c.calls.length,0);
    c.toggle.click();
    c.doc.hidden = true;
    c.doc.visibilitychange();
    assert.equal(c.timers.size,0);
    c.doc.hidden = false;
    c.doc.visibilitychange();
    const visible = value => c.win.message({source:c.win.parent,origin:'vscode-webview://test',data:{ type:'brickyard.visibility', visible:value }});
    visible(false);
    assert.equal(c.timers.size,0);
    visible(true);
    assert.equal(c.timers.size,1);
    await c.fire();
    assert.deepEqual(c.calls,['/api/summary']);
    assert.equal(c.state.families[0].needs_you,3);
    await c.manual.click();
    assert.deepEqual(c.calls,['/api/summary','manual']);
    c.win.pagehide();
    assert.equal(c.timers.size,0);
    assert.equal(c.toggle['aria-pressed'],'false');
  }
  assert.doesNotMatch(app,/setInterval\([^\n]*(refresh\(|loadAttach\(|runnerPoll\(|joinPoll\()/);
});
test('unsupported host disables automatic checks without downloading state',async () => {
  const c = controls({ supported:false });
  c.toggle.click();
  await c.fire();
  assert.deepEqual(c.calls,['/api/summary']);
  assert.equal(c.timers.size,0);
  assert.equal(c.toggle['aria-pressed'],'false');
  assert.match(c.status.textContent,/unavailable/);
});
test('local board waits for opt-in and uses a single 300s timer',async () => {
  const c = controls({ shared:false });
  assert.equal(c.timers.size,0);
  c.toggle.click();
  await c.fire();
  assert.deepEqual(c.calls,['local state']);
  c.toggle.click();
  assert.equal(c.timers.size,0);
});

test('old upstream cannot supply background timers, hidden pages cannot issue reads, bounded summary',async t => {
  const seen = [];
  let answer = 'summary';
  const host = http.createServer((req,res) => {
    seen.push(req.url);
    if (answer === 'oversize') return res.end('x'.repeat(5000));
    if (answer === 'old') { res.writeHead(404); return res.end(); }
    if (answer === 'redirect') { res.writeHead(302, { Location: '/api/state' }); return res.end(); }
    if (answer === 'hang') { res.writeHead(200); res.write('partial'); return; }
    res.end(JSON.stringify({ needs_you: 2, power:'running', extra: 'must not pass' }));
  });
  await new Promise(resolve=>host.listen(0,'127.0.0.1',resolve));
  const proxy = new SharedBoardServer('http://127.0.0.1:'+host.address().port,async()=>({ok:false}),{consoleDir});
  t.after(()=>{proxy.close();host.closeAllConnections();host.close();});
  const port = await proxy.start();
  const get = p=>fetch('http://127.0.0.1:'+port+p);
  assert.match(await (await get('/')).text(),/id="btn-auto-refresh"/);
  assert.equal(await (await get('/app.js')).text(),app);
  assert.deepEqual(seen,[]);
  proxy.setVisible(false);
  for (const p of ['/api/state','/api/summary','/api/runner']) assert.equal((await get(p)).status,409);
  assert.deepEqual(seen,[]);
  proxy.setVisible(true);
  assert.deepEqual(await (await get('/api/summary')).json(),{needs_you:2,power:'running'});
  for (answer of ['old','oversize','redirect']) assert.equal((await get('/api/summary')).status,502);
  assert.deepEqual(seen,Array(4).fill('/api/summary'));
  answer = 'hang';
  const started = new Promise(resolve=>host.once('request',resolve));
  const pending = get('/api/summary');
  await started;
  proxy.setVisible(false);
  assert.equal((await pending).status,502);
});
