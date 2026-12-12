// The extension in Chinese: the console page (vscode/src/i18n.ts) and its route through the local server
// (shared.ts), and VS Code's own texts (package.nls, l10n). Run against the compiled output: cd vscode && npm test
const assert = require('assert');
const cp = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');
const { test } = require('node:test');

const EXT = path.join(__dirname, '..', '..', 'vscode');
const out = (m) => require(path.join(EXT, 'out', m));
const i18n = out('i18n.js');
const page = out('page.js');
const shared = out('shared.js');

function httpReq(port, method, p, headers = {}, body) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, method, path: p, headers }, (res) => {
      let data = '';
      res.setEncoding('utf-8');
      res.on('data', (d) => (data += d));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body: data }));
    });
    req.on('error', reject);
    req.end(body);
  });
}
const listen = (srv) => new Promise((r) => srv.listen(0, '127.0.0.1', () => r(srv.address().port)));

const DICT = {
  text: { Done: '已完成', 'Needs you': '待处理', ago: '前', system: '跟随系统' },
  tpl: [['{0} ago', '{0}前'], ['{0} ago · {1}', '{0}前 · {1}'], ['Theme: {0}', '主题：{0}'], ['Rename {0}…', '重命名 {0}…'],
    ['{0}handed on', '{0}已转交'], ['id="{0}"', 'id="{0}"'], ['· since {0}', '· 始于 {0}前'], ['{0} tasks', '{0} 个任务'],
    ['by {0}', '由 {0} 发送'], ['plan{0} {1}', '套餐用量{0} {1}']],
  rules: [[String.raw`^in (\d+[smhd](?:\d+m)?)$`, '$1后']],
};

test('translator: whole texts, templates, and the text beside an element', () => {
  const tr = i18n.translator(DICT);
  assert.strictEqual(tr('Done'), '已完成');
  assert.strictEqual(tr('  Needs   you \n'), '  待处理 \n');   // spacing inside is the page's; around it is kept
  assert.strictEqual(tr('5m ago'), '5m前');
  assert.strictEqual(tr(' ago · Merged into master'), ' 前 · Merged into master');   // the 5m is an element of its own
  assert.strictEqual(tr('handed on'), '已转交');
  assert.strictEqual(tr('Theme: system'), '主题：跟随系统');   // a part is translated in turn
  assert.strictEqual(tr('Theme: Solarized'), '主题：Solarized');
  assert.strictEqual(tr('Rename brickyard…'), '重命名 brickyard…');
  assert.strictEqual(tr('in 1h05m'), '1h05m后');   // a time, by a rule
  assert.strictEqual(tr('in master'), undefined);
  // a {n} at an end that matched nothing is the element there: the Chinese beyond it is left out
  assert.strictEqual(tr(' · since '), ' · 始于 ');
  assert.strictEqual(tr('· since 3h'), '· 始于 3h前');
  assert.strictEqual(tr(' tasks'), ' 个任务');
  // one word and a {n}: only as "{0} word"
  assert.strictEqual(tr('by the way'), undefined);
  assert.strictEqual(tr('plan format (ab/v1)'), undefined);
  // no match inside a longer word; an entry that is the same in both is no entry; numbers alone are left
  for (const s of ['Chicago', 'id="x"', 'Nothing here', '42', '5m', '']) assert.strictEqual(tr(s), undefined, s);
});

test('dictionary: what the package carries is well formed', () => {
  const dict = i18n.readDict(path.join(EXT, 'i18n', 'zh-cn.json'));
  assert.ok(Object.keys(dict.text).length > 300 && dict.tpl.length > 50, 'a dictionary of the whole page');
  const holes = (s) => [...s.matchAll(/\{(\d+)\}/g)].map((m) => m[1]).sort().join(',');
  for (const [en, zh] of dict.tpl) assert.strictEqual(holes(zh), holes(en), `${en} -> ${zh}`);
  for (const [en, zh] of [...Object.entries(dict.text), ...dict.tpl]) {
    assert.ok(!/[\u2028\u2029]/.test(zh) && zh.trim(), en);
    assert.ok(!zh.includes('才'), `${en} -> ${zh}`);   // the house style for UI text
  }
  // a broken file: entries of the wrong shape are left out
  const tmp = path.join(require('os').tmpdir(), `byd-dict-${process.pid}.json`);
  fs.writeFileSync(tmp, JSON.stringify({ text: { a: 1, Ok: '好', '  ': 'x' }, tpl: [['{0} x', 2], 'y', ['{0} z', '{0} 字']],
    rules: [['^a$', 'b'], ['(', 'x'], [1, 2]] }));
  try {
    assert.deepStrictEqual(i18n.readDict(tmp), { text: { Ok: '好' }, tpl: [['{0} z', '{0} 字']], rules: [['^a$', 'b']] });
  } finally {
    fs.rmSync(tmp, { force: true });
  }
});

test('the page script parses, starts in the language given, and carries its button', () => {
  for (const lang of ['zh', 'en']) {
    const js = i18n.i18nScript(DICT, lang);
    new Function(js);
    assert.ok(js.includes(`, "${lang}", "/__brickyard/lang", `));
  }
  const js = i18n.i18nScript(DICT, 'zh');
  assert.match(js, /id = 'byi-lang'/);
  assert.match(js, /Object\.defineProperty\(Node\.prototype, 'textContent'/);   // the page's code reads its English
  assert.match(js, /\.title,\.body,\.text,/);   // card titles and messages are left alone
  assert.ok(i18n.isLang('zh') && i18n.isLang('en') && !i18n.isLang('fr') && !i18n.isLang(undefined));
  // the picker follows the page: both sets of its texts, switched on the page's event
  const picker = shared.pickerScript();
  new Function(picker);
  assert.match(picker, /"zh":\{"model":"模型","effort":"思考强度"/);
  assert.match(picker, /addEventListener\('brickyard:lang'/);
  assert.deepStrictEqual(Object.keys(shared.PICKER_STRINGS.zh), Object.keys(shared.PICKER_STRINGS.en));
});

test('local server: the language script first, the 中/EN pick reported', async () => {
  const host = http.createServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end('<html><head><title>c</title></head><body></body></html>');
  });
  const target = `http://127.0.0.1:${await listen(host)}`;
  const picked = [];
  let lang = 'zh';
  const opts = { shim: false, lang: { script: () => i18n.i18nScript(DICT, lang), setLang: (l) => picked.push(l) } };
  const s = new shared.SharedBoardServer(target, async () => ({ ok: false }), opts);
  try {
    const port = await s.start();
    const pg = await httpReq(port, 'GET', '/?embed=vscode');
    assert.strictEqual(pg.body, '<html><head><script src="/__brickyard/i18n.js"></script><title>c</title></head><body></body></html>');
    let js = await httpReq(port, 'GET', '/__brickyard/i18n.js');
    assert.deepStrictEqual([js.status, js.headers['cache-control']], [200, 'no-store']);
    assert.ok(js.body.includes(', "zh", '));
    lang = 'en';   // asked at each load: the language picked last
    js = await httpReq(port, 'GET', '/__brickyard/i18n.js');
    assert.ok(js.body.includes(', "en", '));
    const post = (b) => httpReq(port, 'POST', '/__brickyard/lang', { 'Content-Type': 'application/json' }, b);
    assert.deepStrictEqual([(await post('{"lang":"en"}')).status, (await post('{"lang":"fr"}')).status, (await post('nope')).status], [200, 400, 400]);
    // JSON only, as the dialog requests: another origin's page cannot send that without a CORS preflight
    assert.strictEqual((await httpReq(port, 'POST', '/__brickyard/lang', { 'Content-Type': 'text/plain' }, '{"lang":"zh"}')).status, 415);
    assert.deepStrictEqual(picked, ['en']);
  } finally {
    s.close();
    host.close();
  }
});

test('without a language script the local server says so', async () => {
  const host = http.createServer((req, res) => res.end('x'));
  const s = new shared.SharedBoardServer(`http://127.0.0.1:${await listen(host)}`, async () => ({ ok: false }), { timeoutMs: 5000 });
  try {
    const port = await s.start();
    assert.strictEqual((await httpReq(port, 'GET', '/__brickyard/i18n.js')).status, 404);
    assert.strictEqual((await httpReq(port, 'POST', '/__brickyard/lang', { 'Content-Type': 'application/json' }, '{"lang":"zh"}')).status, 400);
    assert.strictEqual((await httpReq(port, 'POST', '/__brickyard/lang', {}, '{"lang":"zh"}')).status, 415);   // JSON only
  } finally {
    s.close();
    host.close();
  }
});

test('the language reaches both tabs: the console tab passes it into its frame, the shim translates dialogs', () => {
  const html = page.consoleHtml('http://127.0.0.1:8799/?embed=vscode', 'http://127.0.0.1:8799', 'N0nce');
  assert.match(html, /d\.type === 'brickyard\.lang'\) \{[\s\S]*frame\.contentWindow\.postMessage\(\{ type: 'brickyard\.lang', lang: String\(d\.lang\) \}, ORIGIN\)/);
  assert.match(shared.SHIM, /const msg = \(m\) => \(window\.__byTr \? window\.__byTr\(str\(m\)\) : str\(m\)\);/);
});

// ---------------------------------------------------------------- VS Code's own texts
function literals(file) {
  const src = fs.readFileSync(path.join(EXT, 'src', file), 'utf-8');
  return [...src.matchAll(/\bt\(('(?:[^'\\]|\\.)*')/g)].map((m) => Function(`return ${m[1]}`)());
}

// model.ts passes these through t() as values (task stages, buckets, registry and spec states)
const DYNAMIC = ['Needs you', 'In progress', 'Done', 'working', 'waiting', 'queued', 'active', 'idle', 'starting',
  'rotating', 'stopping', 'ending', 'stopped', 'failed', 'paused', 'running', 'cancelled'];

test('zh-cn bundle covers every runtime string and holds nothing stale', () => {
  const used = new Set([...['controller.ts', 'extension.ts', 'model.ts'].flatMap(literals), ...DYNAMIC]);
  const bundle = JSON.parse(fs.readFileSync(path.join(EXT, 'l10n', 'bundle.l10n.zh-cn.json'), 'utf-8'));
  assert.deepStrictEqual([...used].filter((k) => !(k in bundle)), []);
  assert.deepStrictEqual(Object.keys(bundle).filter((k) => !used.has(k)), []);
});

test('package.nls.zh-cn.json has the keys of package.nls.json; package.json names the l10n folder', () => {
  const read = (f) => JSON.parse(fs.readFileSync(path.join(EXT, f), 'utf-8'));
  assert.deepStrictEqual(Object.keys(read('package.nls.zh-cn.json')).sort(), Object.keys(read('package.nls.json')).sort());
  assert.strictEqual(read('package.json').l10n, './l10n');
  for (const f of ['package.nls.zh-cn.json', 'l10n/bundle.l10n.zh-cn.json']) {
    for (const [k, v] of Object.entries(read(f))) assert.ok(!v.includes('才'), `${f}: ${k}`);
  }
});

test('the coverage script lists the page text the dictionary lacks, and never fails', () => {
  const r = cp.spawnSync(process.execPath, [path.join(EXT, 'scripts', 'i18n-missing.js')], { encoding: 'utf-8', windowsHide: true });
  assert.strictEqual(r.status, 0, r.stderr);
  assert.match(r.stdout, /^missing: \d+ \(text \d+, tpl \d+, lower \d+\)$/m);
});
