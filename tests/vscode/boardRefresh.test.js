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

// R14211: the page has no Refresh / Auto buttons any more: it reads when the console's /api/events says so
// (tests/test_console_ux.py covers that in Python); here only: no timer reads anything.
test('the console page reads nothing on a timer', () => {
  assert.doesNotMatch(app,/setInterval\([^\n]*(refresh\(|loadAttach\(|runnerPoll\(|joinPoll\(|fetch\()/);
  assert.doesNotMatch(app,/POLL_MS|btn-auto-refresh/);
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
  assert.match(await (await get('/')).text(),/id="hstat"/);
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
