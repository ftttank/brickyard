'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const S = require('../src/shell');

test('parseArgs takes --k=v and --k v, ignores unknown keys', () => {
  assert.deepStrictEqual(S.parseArgs(['app', '--family-dir=C:/f', '--python', 'py', '--inspect', '--port', '9']),
    { 'family-dir': 'C:/f', python: 'py', port: '9' });
});

test('resolveConfig: argv over env over saved; python default per platform', () => {
  const c = S.resolveConfig({ argv: ['--family-dir', '/a'], env: { BRICKYARD_FAMILY_DIR: '/b', BRICKYARD_PORT: '8766' },
    saved: { familyDir: '/c', srcDir: '/src' }, platform: 'linux' });
  assert.deepStrictEqual(c, { familyDir: '/a', python: 'python3', srcDir: '/src', url: '', port: 8766 });
  assert.strictEqual(S.resolveConfig({ platform: 'win32' }).python, 'pythonw');
  assert.strictEqual(S.resolveConfig({ platform: 'darwin' }).python, 'python3');
});

test('the console record gives python and code folder, unless python is given', () => {
  const record = { argv: ['C:/v/pythonw.exe', '-m', 'brickyard.ui'], pythonpath: 'C:/stable/src' };
  const c = S.resolveConfig({ saved: { familyDir: '/f' }, record, platform: 'win32' });
  assert.strictEqual(c.python, 'C:/v/pythonw.exe');
  assert.strictEqual(c.srcDir, 'C:/stable/src');
  const own = S.resolveConfig({ argv: ['--python', 'py'], record, platform: 'win32' });
  assert.deepStrictEqual([own.python, own.srcDir], ['py', '']);
  assert.deepStrictEqual(S.fromRecord(null), {});
});

test('ensureCommand runs --ensure, puts srcDir first on PYTHONPATH', () => {
  const r = S.ensureCommand({ familyDir: '/f', python: 'python3', srcDir: '/src', port: 9 }, { PYTHONPATH: '/x' });
  assert.deepStrictEqual(r.args, ['-m', 'brickyard.ui', '--family-dir', '/f', '--ensure', '--port', '9']);
  assert.strictEqual(r.options.cwd, '/src');
  assert.strictEqual(r.options.env.PYTHONPATH, '/src' + path.delimiter + '/x');
  assert.strictEqual(r.options.windowsHide, true);
  const plain = S.ensureCommand({ familyDir: '/f', python: 'p' }, {});
  assert.strictEqual(plain.options.cwd, undefined);
  assert.strictEqual(plain.options.env.PYTHONPATH, undefined);
});

test('parseUrl takes the last url line only', () => {
  assert.strictEqual(S.parseUrl('daemon: ok\r\nconsole: runs\r\nurl: http://127.0.0.1:8765/\r\n'), 'http://127.0.0.1:8765/');
  assert.strictEqual(S.parseUrl('console: no running console reported a url'), null);
  assert.strictEqual(S.parseUrl(''), null);
});

test('sameOrigin and externalOk', () => {
  assert.ok(S.sameOrigin('http://127.0.0.1:8765/x?y', 'http://127.0.0.1:8765/'));
  assert.ok(!S.sameOrigin('http://127.0.0.1:8766/', 'http://127.0.0.1:8765/'));
  assert.ok(!S.sameOrigin('nonsense', 'http://127.0.0.1:8765/'));
  assert.ok(S.externalOk('https://example.org/'));
  assert.ok(!S.externalOk('file:///etc/passwd'));
  assert.ok(!S.externalOk('javascript:alert(1)'));
});

test('statusPage escapes its text', () => {
  const u = S.statusPage('a<b', 'x & "y"');
  const html = decodeURIComponent(u.slice(u.indexOf(',') + 1));
  assert.ok(html.includes('a&lt;b') && html.includes('x &amp; &quot;y&quot;'));
  assert.ok(!html.includes('a<b'));
});
