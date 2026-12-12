// The parts of the VS Code extension that need no VS Code, run against its compiled output:
//   cd vscode && npm test        (compiles, then node --test ../tests/vscode/*.test.js)
const assert = require('assert');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');
const { test } = require('node:test');

const EXT = path.join(__dirname, '..', '..', 'vscode');
const out = (m) => require(path.join(EXT, 'out', m));
const { cleanEnv, samePath } = out('env.js');
const files = out('files.js');
const model = out('model.js');
const page = out('page.js');
const proc = out('proc.js');
const { ConsoleClient } = out('client.js');
const WIN = process.platform === 'win32';
const APP_JS = path.join(EXT, '..', 'src', 'brickyard', 'ui', 'static', 'app.js');

// a demo family's /api/state (python -m brickyard.ui.demo), local paths replaced
const state = JSON.parse(fs.readFileSync(path.join(__dirname, 'state.json'), 'utf-8'));

test("needs-you count: the console's Waiting items and the unrouted tasks", () => {
  const unrouted = state.tasks.tasks.filter((c) => c.unrouted).length;
  assert.ok(unrouted > 0);
  assert.strictEqual(model.needsYouCount(state), state.waiting.count + unrouted);
  assert.strictEqual(model.needsYouCount(undefined), 0);
});

test('waiting items and unrouted tasks map to nodes with the right context values', () => {
  const nodes = model.waitingNodes(state);
  const cards = state.tasks.tasks.filter((c) => c.unrouted);
  // R9064: an unrouted task is a card in Tasks' Needs you, no longer a Waiting item
  assert.ok(cards.length && !state.waiting.items.some((i) => i.type === 'unrouted'));
  assert.strictEqual(nodes.length, state.waiting.items.length + cards.length);
  const ctx = (type) => nodes.filter((n) => n.item.type === type).map((n) => n.contextValue);
  assert.ok(ctx('question').length && ctx('question').every((c) => c === 'question'));
  assert.ok(ctx('proposal').every((c) => c === 'decidable'));
  assert.ok(ctx('alert').every((c) => c === 'alert'));
  const unrouted = nodes.filter((n) => n.contextValue === 'unrouted');
  assert.deepStrictEqual(unrouted.map((n) => n.item.id), cards.map((c) => c.id));
  // the route picker: the card's candidates first, then the other known workloads
  const { candidates, others } = model.routeChoices(unrouted[0].item, state);
  assert.deepStrictEqual(candidates, cards[0].route.candidates);
  assert.deepStrictEqual([...candidates, ...others].sort(), [...state.workloads.known].sort());
  assert.deepStrictEqual(model.routeChoices({ route: { candidates: ['b'] } }, { workloads: { known: ['a', 'b', 'c'] } }),
    { candidates: ['b'], others: ['a', 'c'] });
  // a console from before R9064: the Waiting item carries both lists, and its card is not listed twice
  const old = { waiting: { count: 1, items: [{ type: 'unrouted', id: 'R4', title: 'x', candidates: ['a'], others: ['b'] }] },
    tasks: { tasks: [{ id: 'R4', state: 'open', unrouted: true }] } };
  assert.strictEqual(model.waitingNodes(old).length, 1);
  assert.strictEqual(model.needsYouCount(old), 1);
  assert.deepStrictEqual(model.routeChoices(old.waiting.items[0], old), { candidates: ['a'], others: ['b'] });
  // a routed or dropped card is not counted
  assert.strictEqual(model.needsYouCount({ tasks: { tasks: [{ id: 'R5', state: 'cancelled', unrouted: true }] } }), 0);
});

test('tasks are grouped by bucket, needs-you first', () => {
  const groups = model.taskNodes(state);
  assert.strictEqual(groups[0].id, 'bucket:needs_you');
  const all = groups.flatMap((g) => g.children || []);
  assert.strictEqual(all.length, state.tasks.tasks.length);
  assert.strictEqual(all.find((n) => n.item.id === 'R3').contextValue, 'task.unread');   // done, result unread
  const r1 = all.find((n) => n.item.id === 'R1');                                         // claimed
  assert.strictEqual(r1.contextValue, 'task.live');
  assert.match(r1.description, new RegExp(`context ${Math.round(r1.item.claim.context_pct)}%`));
  const r4 = all.find((n) => n.item.id === 'R4');                                         // unrouted
  assert.strictEqual(r4.contextValue, 'unrouted');
  assert.match(r4.description, /choose a workload/);
  // Cancel Task stays on an unrouted card in Tasks (Choose Workload has its own Drop)
  const menus = JSON.parse(fs.readFileSync(path.join(EXT, 'package.json'), 'utf-8')).contributes.menus['view/item/context'];
  assert.strictEqual(menus.find((m) => m.command === 'brickyard.cancelTask').when,
    'viewItem == task.live || view == brickyard.tasks && viewItem == unrouted');
});

test('sessions: the daemon first, then workloads with their instances', () => {
  const nodes = model.sessionNodes(state);
  assert.strictEqual(nodes[0].id, 'daemon');
  assert.deepStrictEqual(nodes.slice(1).map((n) => n.label), state.sessions.workloads.map((w) => w.name));
  const scripts = nodes.find((n) => n.label === 'scripts');
  assert.ok(scripts.children.length >= 1);
  // ready / claimed come as lists of card ids: counted, and an empty one is left out
  assert.match(scripts.description, / · 2 ready · 1 claimed$/);
  assert.ok(nodes.every((n) => !String(n.description ?? '').includes('{0}')));
  assert.ok(!nodes.find((n) => n.label === 'female').description.includes('ready'));
  // the demo's echo instances have no conversation to open
  assert.ok(scripts.children.every((c) => /^instance(\.stoppable)?$/.test(c.contextValue)));
});

test('Claude Code and Codex instances can be opened; the API backends cannot', () => {
  const uuid = '3cb73573-1111-4222-8333-444455556666';
  const n = model.instanceNode({ id: uuid, name: 'fam/w#1', state: 'active', stoppable: true, context_pct: 40.4 }, 'w');
  assert.strictEqual(n.contextValue, 'instance.conv.stoppable');
  assert.match(n.description, /^Claude Code · active · context 40%/);
  assert.strictEqual(model.instanceNode({ id: uuid, stoppable: true }, 'w', model.plain, 'codex').contextValue,
    'instance.conv.stoppable');
  const ds = model.instanceNode({ id: uuid, stoppable: false }, 'w', model.plain, 'deepseek');
  assert.strictEqual(ds.contextValue, 'instance');
  assert.match(ds.description, /^DeepSeek/);
  const acp = model.instanceNode({ id: uuid, stoppable: true }, 'w', model.plain, 'acp');
  assert.strictEqual(acp.contextValue, 'instance.stoppable');
  assert.match(acp.description, /^ACP/);
  const nodes = model.sessionNodes({ sessions: { daemon: {}, workloads: [{ name: 'w', instances: [{ id: uuid }] }] } },
    model.plain, { [uuid]: 'vertex' });
  assert.strictEqual(nodes[1].children[0].item.agent, 'vertex');
  assert.ok(files.isSessionId('3CB73573-1111-4222-8333-444455556666'));
  assert.ok(!files.isSessionId('echo-4ebc2ff1'));
});

test("the user's own live sessions get no Open Conversation; ended ones and daemon rows do", () => {
  const uuid = '3cb73573-1111-4222-8333-444455556666';
  const ctx = (i) => model.instanceNode({ id: uuid, ...i }, 'w').contextValue;
  assert.strictEqual(ctx({ source: 'daemon', state: 'active' }), 'instance.conv');
  assert.strictEqual(ctx({ source: 'status', state: 'running', live: true }), 'instance');
  assert.strictEqual(ctx({ source: 'status', state: 'idle', live: false }), 'instance.conv');
  assert.strictEqual(ctx({ source: 'procs', state: 'active' }), 'instance');
});

test('the menu and the command use one list of conversation backends', () => {
  const uuid = '3cb73573-1111-4222-8333-444455556666';
  assert.strictEqual(model.instanceNode({ id: uuid }, 'w', model.plain, 'newcli').contextValue, 'instance');
  files.CONVERSATION_AGENTS.push('newcli');
  try {
    assert.strictEqual(model.instanceNode({ id: uuid }, 'w', model.plain, 'newcli').contextValue, 'instance.conv');
  } finally {
    files.CONVERSATION_AGENTS.pop();
  }
  assert.strictEqual(model.isSessionId, undefined);   // one copy, in files.ts
});

test('rotating and ending instances show as live', () => {
  for (const s of ['rotating', 'ending', 'active']) assert.strictEqual(model.instanceNode({ id: 'x', state: s }, 'w').icon, 'vm-running', s);
  assert.strictEqual(model.instanceNode({ id: 'x', state: 'stopped' }, 'w').icon, 'vm-outline');
});

test('daemon state and Start replies are read from the right fields', () => {
  assert.ok(model.daemonDown(undefined));
  assert.ok(model.daemonDown({ sessions: { daemon: { last_tick: null } } }));
  assert.ok(model.daemonDown({ sessions: { daemon: { last_tick: 5, terminated: true } } }));
  assert.ok(!model.daemonDown({ sessions: { daemon: { last_tick: 5, late: true } } }));
  // died without Terminate: run.lock is free
  assert.ok(model.daemonDown({ sessions: { daemon: { last_tick: 5, late: true, running: false } } }));
  // Start was just used: power is 'running' before the first tick
  assert.ok(!model.daemonDown({ sessions: { daemon: { last_tick: null, running: true } }, power: { can_start: false } }));
  assert.ok(model.daemonDown({ sessions: { daemon: { last_tick: null } }, power: { can_start: true } }));
  // Start on a paused family whose daemon is up: nothing spawned, the work resumed
  assert.strictEqual(model.startOutcome({ ok: true, started: false, running: true, resumed: true, watchdog_task: true }), 'resumed');
  assert.strictEqual(model.startOutcome({ ok: true, started: false, running: true, resumed: false }), 'failed');
  assert.strictEqual(model.startOutcome({ ok: true, started: false, running: false, resumed: true }), 'failed');
  // Start after Terminate while the daemon still ran: the marker is gone, the daemon works again
  assert.strictEqual(model.startOutcome({ started: false, running: true, resumed: false, cleared_shutdown: true }), 'resumed');
  assert.strictEqual(model.startOutcome({ started: false, running: true, resumed: true, watchdog_task: false }), 'resumed-no-watchdog');
  // only single `tick`s ran: no run.lock (running null) although it has ticked
  assert.ok(model.daemonDown({ sessions: { daemon: { last_tick: 5, running: null } }, power: { can_start: false } }));
  const died = model.daemonNode({ sessions: { daemon: { has_policy: true, last_tick: 5, age: 3600, running: false, late: true } } });
  assert.match(died.description, /^not running · /);
  // a title-menu command receives the focused tree node; Start Daemon must not take it as `down`
  const ext = fs.readFileSync(path.join(EXT, 'src', 'extension.ts'), 'utf-8');
  assert.match(ext, /reg\('brickyard\.startDaemon', \(\) => startDaemon\(\)\)/);
  // `down` and `resume` come from the state client() has just refreshed, not from the last poll
  assert.match(ext, /const cl = await client\(\);[\s\S]{0,200}const isDown = down \?\? model\.daemonDown\(c\.state\);\s*resume = resume && power\?\.can_start !== false;/);
  const ticked = model.daemonNode({ sessions: { daemon: { has_policy: true, last_tick: 5, age: 1, running: null } } });
  assert.match(ticked.description, /^not running · /);
  // the console no longer sends `age`: it is the state's `now` minus `last_tick`
  const noAge = model.daemonNode({ now: 3605, sessions: { daemon: { has_policy: true, last_tick: 5, running: true } } });
  assert.match(noAge.description, /^running · last tick 60m ago/);
  assert.match(model.daemonNode(state).description, /last tick \d+s ago/);
  assert.match(ext, /startDaemon\(true, false\)/);   // Open Conversation leaves paused workloads paused
  // the console sets ok on every reply; power.start's outcome is in started / watchdog_task
  assert.strictEqual(model.startOutcome({ ok: true, started: false, watchdog_task: false, message: 'x' }), 'failed');
  assert.strictEqual(model.startOutcome({ ok: true, started: true, watchdog_task: true }), 'started');
  assert.strictEqual(model.startOutcome({ ok: true, started: true, watchdog_task: null }), 'started');
  assert.strictEqual(model.startOutcome({ ok: true, started: true, watchdog_task: false }), 'no-watchdog');
  assert.strictEqual(model.startOutcome(null), 'failed');
});

test('the backend and conversation id of a registry record', () => {
  const uuid = '3cb73573-1111-4222-8333-444455556666';
  assert.strictEqual(files.agentOf({ id: uuid }), 'claude');
  assert.strictEqual(files.sessionOf({ id: uuid }), uuid);
  const cx = { id: uuid, handle: { agent: 'codex', session: '0199a213-81c0-7800-8aa1-bbab2a035a53' } };
  assert.strictEqual(files.agentOf(cx), 'codex');
  assert.strictEqual(files.sessionOf(cx), '0199a213-81c0-7800-8aa1-bbab2a035a53');
  assert.strictEqual(files.sessionOf({ id: uuid, handle: { agent: 'codex', session: uuid } }), undefined);  // turn 1 not read yet
  assert.strictEqual(files.agentOf({ id: 'echo-1' }), undefined);
  assert.strictEqual(files.agentOf({ id: uuid, handle: { agent: 'deepseek' } }), 'deepseek');
  assert.strictEqual(files.sessionOf({ id: uuid, handle: { agent: 'deepseek' } }), undefined);
});

test('the Codex CLI is found on PATH or inside the newest Codex VS Code extension', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-codex-'));
  try {
    for (const ver of ['26.1001.1', '26.1117.41037']) {
      const d = path.join(root, '.vscode', 'extensions', `openai.chatgpt-${ver}-win32-x64`, 'bin', 'windows-x86_64');
      fs.mkdirSync(d, { recursive: true });
      fs.writeFileSync(path.join(d, 'codex.exe'), '');
    }
    const got = files.findCodex({ PATH: path.join(root, 'nothing') }, root, true);
    assert.ok(got.includes('openai.chatgpt-26.1117.41037'), got);
    assert.strictEqual(files.findCodex({ AB_CODEX_EXE: 'C:\\x\\codex.exe' }, root, true), 'C:\\x\\codex.exe');
    const bin = path.join(root, 'bin');
    fs.mkdirSync(bin);
    fs.writeFileSync(path.join(bin, 'codex.cmd'), '');
    assert.strictEqual(files.findCodex({ Path: bin }, root, true), path.join(bin, 'codex.cmd'));
    assert.strictEqual(files.findCodex({ PATH: '' }, path.join(root, 'none'), true), undefined);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('a .cmd shim (npm install of codex) runs through cmd.exe; a spawn failure is reported, not thrown', async () => {
  assert.deepStrictEqual(proc.spawnArgs('/usr/bin/codex', ['login', 'status'], false),
    { file: '/usr/bin/codex', args: ['login', 'status'], verbatim: false });
  const s = proc.spawnArgs('C:\\a b\\codex.cmd', ['login', 'x y'], true, 'cmd.exe');
  assert.deepStrictEqual(s, { file: 'cmd.exe', args: ['/d', '/s', '/c', '""C:\\a b\\codex.cmd" login "x y""'], verbatim: true });
  const missing = await proc.run(path.join(os.tmpdir(), 'no-such-dir', 'codex.exe'), ['login', 'status']);
  assert.strictEqual(missing.code, null);
  assert.ok(missing.error);
  if (!WIN) return;
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs cmd '));
  try {
    const shim = path.join(root, 'codex.cmd');
    fs.writeFileSync(shim, '@echo off\r\nif "%1 %2"=="login status" (echo signed in& exit /b 0)\r\nexit /b 3\r\n');
    const ok = await proc.run(shim, ['login', 'status']);
    assert.deepStrictEqual([ok.code, ok.stdout.trim(), ok.error], [0, 'signed in', undefined]);
    assert.strictEqual((await proc.run(shim, ['other'])).code, 3);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('the Claude Code CLI: AB_CLAUDE_EXE, PATH, the desktop CLI, then the extension bundle', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-claude-'));
  try {
    const mk = (rel) => {
      const p = path.join(root, rel);
      fs.mkdirSync(path.dirname(p), { recursive: true });
      fs.writeFileSync(p, '');
      return p;
    };
    const none = { PATH: path.join(root, 'nothing'), LOCALAPPDATA: path.join(root, 'nolocal') };
    assert.strictEqual(files.findClaude(none, root, true), undefined);
    const old = mk('.vscode/extensions/anthropic.claude-code-2.1.9-win32-x64/resources/native-binary/claude.exe');
    const newer = mk('.vscode/extensions/anthropic.claude-code-2.1.330-win32-x64/resources/native-binary/claude.exe');
    assert.strictEqual(files.findClaude(none, root, true), newer);
    // the installed extension (vscode.extensions) wins over the folder scan
    assert.strictEqual(files.findClaude(none, root, true, path.dirname(path.dirname(path.dirname(old)))), old);
    const arch = mk('ext/resources/native-binaries/win32-arm64/claude.exe');
    assert.strictEqual(files.claudeInExtension(path.join(root, 'ext'), 'win32', 'arm64'), arch);
    const desk = mk('local/Claude-Data/claude_1/claude-code/2.1.5/win32-x64/claude.exe');
    mk('local/Claude-Data/claude_1/claude-code/2.0.77/win32-x64/claude.exe');
    assert.strictEqual(files.findClaude({ ...none, LOCALAPPDATA: path.join(root, 'local') }, root, true), desk);
    const bin = mk('bin/claude.cmd');
    assert.strictEqual(files.findClaude({ Path: path.dirname(bin), LOCALAPPDATA: path.join(root, 'local') }, root, true), bin);
    // npm's shim: the native CLI of the package beside it
    const native = mk('bin/node_modules/@anthropic-ai/claude-code/bin/claude.exe');
    assert.strictEqual(files.findClaude({ Path: path.dirname(bin), LOCALAPPDATA: path.join(root, 'local') }, root, true), native);
    assert.strictEqual(files.findClaude({ AB_CLAUDE_EXE: 'C:\\c\\claude.exe' }, root, true), 'C:\\c\\claude.exe');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('a terminal for an instance gets its board identity and brickyard on PYTHONPATH', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-env-'));
  try {
    const fam = files.familyOf(path.join(root, '.planning', 'fam'));
    fs.mkdirSync(path.join(root, '.planning', 'fam--scripts'), { recursive: true });
    const env = files.boardEnv(fam, { id: 'i-1', workload: 'scripts' }, path.join(root, 'repo'), { PythonPath: 'old' });
    assert.deepStrictEqual(env, {
      AB_BOARD: path.join(fam.dir, '_board'), AB_INSTANCE: 'i-1', AB_WORKLOAD: 'scripts',
      AB_PLAN_DIR: path.join(root, '.planning', 'fam--scripts'),
      PythonPath: `${path.join(root, 'repo', 'src')}${path.delimiter}old`,
    });
    assert.deepStrictEqual(Object.keys(files.boardEnv(fam, { id: 'i-2' }, undefined, {})), ['AB_BOARD', 'AB_INSTANCE']);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('Set Up Workspace: init a new plan, adopt a plan without a board, else nothing', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-plan-'));
  try {
    assert.strictEqual(files.planStep(root), 'init');
    fs.writeFileSync(path.join(root, 'task_plan.md'), '# plan\n');
    assert.strictEqual(files.planStep(root), 'adopt');
    fs.mkdirSync(path.join(root, '_board'));
    fs.writeFileSync(path.join(root, '_board', 'board.jsonl'), '');
    assert.strictEqual(files.planStep(root), 'none');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('API key status: a variable, else the key file; writeKey creates it', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-key-'));
  try {
    const spec = { env: ['DEEPSEEK_API_KEY'], file: '~/.config/brickyard/deepseek_api_key' };
    const file = path.join(root, '.config', 'brickyard', 'deepseek_api_key');
    assert.deepStrictEqual(files.keyStatus(spec, {}, root), { present: false, file });
    assert.deepStrictEqual(files.keyStatus(spec, { DEEPSEEK_API_KEY: 'sk' }, root), { present: true, source: 'DEEPSEEK_API_KEY' });
    files.writeKey(file, ' sk-file ');
    assert.strictEqual(fs.readFileSync(file, 'utf-8'), 'sk-file\n');
    assert.strictEqual(files.keyStatus(spec, {}, root).present, true);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('every manifest with an api_key or login entry has what the extension reads', () => {
  const repo = path.join(EXT, '..');
  const found = fs.readdirSync(path.join(repo, 'adapters')).filter((d) => files.manifest(repo, d)?.api_key);
  assert.deepStrictEqual(found, ['deepseek']);   // gemini and vertex: removed in R12838
  for (const folder of found) {
    const k = files.manifest(repo, folder).api_key;
    assert.ok(k.env.length && k.file.startsWith('~/') && k.label && k.url, folder);
  }
  assert.deepStrictEqual(files.manifest(repo, 'codex').login, { check: ['login', 'status'], command: ['login'] });
});

test('translations are applied with {0} placeholders', () => {
  const t = (m, ...a) => model.plain(m === 'context {0}%' ? 'ctx {0} %' : m, ...a);
  assert.match(model.instanceNode({ id: 'x', context_pct: 12 }, 'w', t).description, /ctx 12 %/);
});

test('editor variables are not passed on; PYTHONPATH gets the repo src', () => {
  const env = cleanEnv({
    PATH: 'p', VSCODE_GIT_IPC_HANDLE: 'x', ELECTRON_RUN_AS_NODE: '1', CLAUDE_CODE_SSE_PORT: '1',
    GIT_ASKPASS: 'C:\\VS Code\\resources\\app\\extensions\\git\\dist\\askpass.sh', TERM_PROGRAM: 'vscode',
    PYTHONPATH: 'old',
  }, path.join('R', 'repo'));
  assert.deepStrictEqual(Object.keys(env).sort(), ['PATH', 'PYTHONIOENCODING', 'PYTHONPATH']);
  assert.strictEqual(env.PYTHONPATH, `${path.join('R', 'repo', 'src')}${path.delimiter}old`);
  assert.strictEqual(cleanEnv({ GIT_ASKPASS: 'C:\\mine.exe' }).GIT_ASKPASS, 'C:\\mine.exe');
  assert.ok(samePath('C:\\A\\b\\', 'c:/a/b', true));
});

test('a reply cut off mid-body rejects instead of hanging', async () => {
  const srv = net.createServer((sock) => sock.on('error', () => {}).once('data', () => {
    sock.end('HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{"partial":');   // FIN mid-body
  }));
  await new Promise((r) => srv.listen(0, '127.0.0.1', r));
  try {
    const c = new ConsoleClient(`http://127.0.0.1:${srv.address().port}/`);
    await assert.rejects(c.get('/api/state', {}, 5000), /connection closed/);
  } finally {
    srv.close();
  }
  const slow = net.createServer((sock) => sock.on('error', () => {})
    .once('data', () => sock.write('HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{')));
  await new Promise((r) => slow.listen(0, '127.0.0.1', r));
  try {
    const c = new ConsoleClient(`http://127.0.0.1:${slow.address().port}/`);
    const t0 = Date.now();
    await assert.rejects(c.get('/api/state', {}, 400), /timed out/);
    assert.ok(Date.now() - t0 < 3000);
  } finally {
    slow.close();
    slow.unref();
  }
  const ok = http.createServer((req, res) => res.end(JSON.stringify({ family: 'fam' })));
  await new Promise((r) => ok.listen(0, '127.0.0.1', r));
  try {
    assert.deepStrictEqual(await new ConsoleClient(`http://127.0.0.1:${ok.address().port}/`).get('/api/state'), { family: 'fam' });
  } finally {
    ok.close();
    ok.closeAllConnections();
  }
});

test('the console tab: http(s) links and copies from the page are handed to the extension', () => {
  const html = page.consoleHtml('http://127.0.0.1:8799/?embed=vscode', 'http://127.0.0.1:8799', 'N0nce');
  assert.match(html, /<iframe src="http:\/\/127\.0\.0\.1:8799\/\?embed=vscode" [^>]*allow="clipboard-read; clipboard-write"/);
  assert.match(html, /default-src 'none'; frame-src http:\/\/127\.0\.0\.1:8799; style-src 'unsafe-inline'; script-src 'nonce-N0nce';/);
  // only a message from the frame, sent by the page of the frame's own origin, of one of the two types
  assert.match(html, /const ORIGIN = "http:\/\/127\.0\.0\.1:8799";/);
  assert.match(html, /if \(e\.source === frame\.contentWindow\) \{\s*if \(e\.origin === ORIGIN && TYPES\.includes\(d\.type\)\) vscode\.postMessage/);
  // the other way, the tab's visibility goes into the frame, to the frame's origin only
  assert.match(html, /postMessage\(\{ type: 'brickyard\.visibility', visible: hostVisible && !document\.hidden \}, ORIGIN\)/);
  assert.deepStrictEqual(page.MESSAGE_TYPES, ['brickyard.open', 'brickyard.copy']);
  assert.ok(page.isWebUrl('https://example.com/a?b=1') && page.isWebUrl('http://127.0.0.1:1/'));
  for (const u of ['javascript:alert(1)', 'file:///C:/x', 'command:workbench.action.quit', 'vscode://x', '', 'nope', null]) {
    assert.ok(!page.isWebUrl(u), String(u));
  }
  // what the console posts in embed mode (app.js; tests/test_vscode_support.py checks the page side)
  const js = fs.readFileSync(APP_JS, 'utf-8');
  const posted = [...new Set([...js.matchAll(/toFrame\(\{ type: '([^']+)'/g)].map((m) => m[1]))].sort();
  assert.deepStrictEqual(posted, [...page.MESSAGE_TYPES].sort());
});

test('package.json uses only the texts of package.nls.json', () => {
  const en = Object.keys(JSON.parse(fs.readFileSync(path.join(EXT, 'package.nls.json'), 'utf-8')));
  const pkg = fs.readFileSync(path.join(EXT, 'package.json'), 'utf-8');
  const refs = [...pkg.matchAll(/"%([^%"]+)%"/g)].map((m) => m[1]);
  assert.deepStrictEqual(refs.filter((r) => !en.includes(r)), []);
  assert.deepStrictEqual(en.filter((k) => !refs.includes(k)), []);
});

test('npm test needs Node 22 (node --test with a glob)', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(EXT, 'package.json'), 'utf-8'));
  assert.deepStrictEqual(pkg.devEngines.runtime, { name: 'node', version: '>=22', onFail: 'error' });
  assert.ok(Number(process.versions.node.split('.')[0]) >= 22);
});

test('families: only board folders, not workload plans or the trash', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-'));
  try {
    const mk = (rel) => fs.mkdirSync(path.join(root, rel), { recursive: true });
    const board = (fam) => {
      mk(`.planning/${fam}/_board`);
      fs.writeFileSync(path.join(root, '.planning', fam, '_board', 'board.jsonl'), '');
    };
    board('fam');
    board('other');
    mk('.planning/fam--scripts');
    mk('.planning/_trash/old/_board');
    mk('.planning/noboard');
    const fams = files.familiesIn(path.join(root, '.planning'));
    assert.deepStrictEqual(fams.map((f) => f.name), ['fam', 'other']);
    assert.deepStrictEqual(files.planDirs(fams[0]).map((d) => path.basename(d)), ['fam', 'fam--scripts']);
    assert.strictEqual(files.workloadOf(path.join(root, '.planning', 'fam--scripts')), 'scripts');
    fs.mkdirSync(path.join(root, '.planning', 'other', '_runtime'));
    fs.writeFileSync(path.join(root, '.planning', 'other', '_runtime', 'console.json'), JSON.stringify({ pid: 1, port: 8799 }));
    const cands = files.consoleCandidates(fams[0]);
    assert.strictEqual(cands.length, 1);
    assert.strictEqual(cands[0].home.name, 'other');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('the brickyard checkout: src/brickyard and the adapter manifests', () => {
  assert.ok(files.isRepo(path.join(EXT, '..')));
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'abvs-repo-'));
  try {
    assert.ok(!files.isRepo(root));
    fs.mkdirSync(path.join(root, 'src', 'brickyard'), { recursive: true });
    fs.writeFileSync(path.join(root, 'src', 'brickyard', 'board.py'), '');
    assert.ok(!files.isRepo(root));
    fs.mkdirSync(path.join(root, 'adapters'));
    fs.writeFileSync(path.join(root, 'adapters', 'default_runtime.json'), '{}');
    assert.ok(files.isRepo(root));
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('Set Up Workspace runs ab plan init / adopt from the checkout, and writes nothing else', () => {
  const ext = fs.readFileSync(path.join(EXT, 'src', 'extension.ts'), 'utf-8');
  assert.match(ext, /const args = \['-m', 'brickyard', 'plan', step, fdir, '--workload', name\];/);
  assert.ok(!/writeFileSync|settings\.local\.json/.test(ext));
});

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

test('shared board: the joined board comes from coordinator.json; only its own #token link opens in a tab', () => {
  const fam = fs.mkdtempSync(path.join(os.tmpdir(), 'byd-'));
  try {
    assert.strictEqual(shared.joinedBoard(fam), undefined);
    fs.mkdirSync(path.join(fam, '_runtime'));
    const write = (o) => fs.writeFileSync(path.join(fam, '_runtime', 'coordinator.json'), JSON.stringify(o));
    write({ joining: { state: 'pending', url: 'https://h.example', family: 'fam' } });
    assert.strictEqual(shared.joinedBoard(fam), undefined);
    write({ joining: { state: 'joined', family: 'fam' }, url: 'https://h.example/', token: 'abm_x-1' });
    const b = shared.joinedBoard(fam);
    assert.deepStrictEqual(b, { url: 'https://h.example', token: 'abm_x-1', family: 'fam' });
    assert.ok(shared.isBoardLink('https://h.example/?family=fam#token=abm_x-1', b));
    assert.ok(!shared.isBoardLink('https://h.example/?family=fam', b));
    assert.ok(!shared.isBoardLink('https://other.example/#token=abm_x-1', b));
    assert.ok(!shared.isBoardLink('https://h.example/#token=abm_x-1', undefined));
    assert.strictEqual(shared.hostLink(b), 'https://h.example/?family=fam#token=abm_x-1');
  } finally {
    fs.rmSync(fam, { recursive: true, force: true });
  }
});

const models = out('models.js');

const listen = (srv, port = 0) => new Promise((r) => srv.listen(port, '127.0.0.1', () => r(srv.address().port)));
const LEVELS = ['low', 'medium', 'high', 'xhigh', 'max'];
// the CLI's initialize answer, trimmed
const CLI_LIST = [
  { value: 'default', resolvedModel: 'claude-opus-5-5', displayName: 'Default (recommended)', description: 'Opus 5.5 · Best for everyday, complex tasks', supportsEffort: true, supportedEffortLevels: LEVELS },
  { value: 'opus', resolvedModel: 'claude-opus-5-5', displayName: 'Opus 5.5', description: 'For complex work and everyday tasks', supportsEffort: true, supportedEffortLevels: LEVELS },
  { value: 'sonnet', resolvedModel: 'claude-sonnet-5-5', displayName: 'Sonnet 5.5', description: 'Most efficient for simpler tasks', supportsEffort: true, supportedEffortLevels: LEVELS },
  { value: 'claude-haiku-4-5-20251001', resolvedModel: 'claude-haiku-4-5-20251001', displayName: 'Haiku 4.5', description: 'Fastest for quick answers', overflow: true },
  { value: 'claude-opus-4-6', resolvedModel: 'claude-opus-4-6', displayName: 'Opus 4.6', description: 'Best for everyday, complex tasks', overflow: true, supportsEffort: true, supportedEffortLevels: ['low', 'medium', 'high', 'max'] },
];

test('shared board server: the host\'s page gets the shim, other requests pass on, dialogs are asked here', async () => {
  const seen = [];
  const host = http.createServer((req, res) => {
    let body = '';
    req.on('data', (d) => (body += d));
    req.on('end', () => {
      seen.push({ method: req.method, url: req.url, host: req.headers.host, auth: req.headers.authorization,
        ui: req.headers['x-ab-ui'], origin: req.headers.origin, enc: req.headers['accept-encoding'], body });
      if (req.url === '/' || req.url.startsWith('/?')) {
        res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', ETag: '"p1"', 'Cache-Control': 'max-age=60' });
        return res.end('<!doctype html><html><head><title>x</title></head><body>ü</body></html>');
      }
      res.writeHead(201, { 'Content-Type': 'application/json', ETag: '"e1"' });
      res.end('{"ok":true}');
    });
  });
  const hostAddr = `127.0.0.1:${await listen(host)}`;
  const asked = [];
  const s = new shared.SharedBoardServer(`http://${hostAddr}`, async (d) => {
    asked.push(d);
    return d.kind === 'prompt' ? { ok: true, value: 'v!' } : { ok: true };
  }, { timeoutMs: 5000 });
  const down = new shared.SharedBoardServer('http://127.0.0.1:1', async () => ({ ok: false }), { timeoutMs: 5000 });
  try {
    const port = await s.start();
    assert.strictEqual(s.pageUrl({ url: 'x', token: 'abm_1', family: 'fam' }), `http://127.0.0.1:${port}/?family=fam#token=abm_1`);
    const pg = await httpReq(port, 'GET', '/?family=fam', { 'Accept-Encoding': 'gzip' });
    assert.strictEqual(pg.status, 200);
    // no model names given: the shim only, no picker
    assert.strictEqual(pg.body, '<!doctype html><html><head><script src="/__brickyard/shim.js"></script><title>x</title></head><body>ü</body></html>');
    assert.deepStrictEqual([pg.headers.etag, pg.headers['cache-control']], [undefined, 'no-store']);
    assert.strictEqual(seen[0].enc, 'identity');   // a page edited here is asked for uncompressed
    const shim = await httpReq(port, 'GET', '/__brickyard/shim.js');
    const picker = await httpReq(port, 'GET', '/__brickyard/picker.js');
    assert.match(shim.body, /window\.confirm = /);
    // the shim acts in a VS Code webview only, and posts to it alone
    assert.match(shim.body, /const PARENT = a && a\.length && \/\^vscode-webview:\\\/\\\/\/\.test\(a\[0\]\) \? a\[0\] : '';\s*if \(!PARENT\) return;/);
    assert.ok(!/postMessage\([^)]*'\*'\)/.test(shim.body));
    assert.match(picker.body, /\/__brickyard\/models/);
    new Function(shim.body);   // both parse
    new Function(picker.body);
    assert.strictEqual((await httpReq(port, 'GET', '/__brickyard/models')).status, 404);   // no model names here
    const r = await httpReq(port, 'POST', '/api/read?family=fam', {
      Authorization: 'Bearer abm_1', 'X-AB-UI': '1', 'Content-Type': 'application/json', Origin: `http://127.0.0.1:${port}`,
    }, '{"id":"R1"}');
    assert.deepStrictEqual([r.status, r.body, r.headers.etag], [201, '{"ok":true}', '"e1"']);
    assert.deepStrictEqual(seen[1], { method: 'POST', url: '/api/read?family=fam', host: hostAddr, auth: 'Bearer abm_1',
      ui: '1', origin: undefined, enc: undefined, body: '{"id":"R1"}' });
    // the page's confirm / prompt / alert: answered by the handler (VS Code's own dialogs)
    const ask = async (b) => JSON.parse((await httpReq(port, 'POST', '/__brickyard/dialog', { 'Content-Type': 'application/json' },
      JSON.stringify(b))).body);
    assert.deepStrictEqual(await ask({ kind: 'prompt', message: 'Name?', value: 'a' }), { ok: true, value: 'v!' });
    assert.deepStrictEqual(await ask({ kind: 'confirm', message: 'Sure?\nreally' }), { ok: true });
    assert.deepStrictEqual(await ask({ kind: 'open', message: 'x' }), { ok: false });
    // only a JSON body counts: another origin's page cannot send one without a CORS preflight
    const plain = await httpReq(port, 'POST', '/__brickyard/dialog', { 'Content-Type': 'text/plain' }, '{"kind":"alert","message":"x"}');
    assert.strictEqual(plain.status, 415);
    assert.deepStrictEqual(asked, [{ kind: 'prompt', message: 'Name?', value: 'a' }, { kind: 'confirm', message: 'Sure?\nreally', value: undefined }]);
    // DNS-rebinding guard: a request addressed to another name is refused
    assert.strictEqual((await httpReq(port, 'GET', '/api/state', { Host: `evil.example:${port}` })).status, 403);
    const dport = await down.start();
    for (const p of ['/api/state', '/']) {
      const bad = await httpReq(dport, 'GET', p);
      assert.strictEqual(bad.status, 502);
      assert.match(JSON.parse(bad.body).error, /^cannot reach http:\/\/127\.0\.0\.1:1/);
    }
  } finally {
    s.close();
    down.close();
    host.close();
  }
});

test('shared board server: the picker comes with the model names; state and posts pass through as they are', async () => {
  const seen = [];
  const STATE = '{"member":"me","sessions":{"daemon":{"models":["claude-opus-5-5"]}}}';
  const host = http.createServer((req, res) => {
    let body = '';
    req.on('data', (d) => (body += d));
    req.on('end', () => {
      seen.push({ method: req.method, url: req.url, body });
      if (req.url === '/' || req.url.startsWith('/?')) {
        res.writeHead(200, { 'Content-Type': 'text/html' });
        return res.end('<html><head></head><body></body></html>');
      }
      if (req.url.startsWith('/api/state')) {
        if (req.headers['if-none-match'] === '"s1"') { res.writeHead(304, { ETag: '"s1"' }); return res.end(); }
        res.writeHead(200, { 'Content-Type': 'application/json', ETag: '"s1"' });
        return res.end(STATE);
      }
      res.writeHead(400, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: "unknown model 'x'" }));
    });
  });
  const port0 = await listen(host);
  let menu;
  const s = new shared.SharedBoardServer(`http://127.0.0.1:${port0}`, async () => ({ ok: false }), { timeoutMs: 5000, menu: () => menu });
  try {
    const port = await s.start();
    const pg = await httpReq(port, 'GET', '/?family=fam');
    assert.strictEqual(pg.body, '<html><head><script src="/__brickyard/shim.js"></script><script src="/__brickyard/picker.js" defer></script></head><body></body></html>');
    // the names: none until this machine's list is known (the menu shows the model ids then)
    assert.strictEqual((await httpReq(port, 'GET', '/__brickyard/models')).status, 404);
    menu = models.menu(CLI_LIST);
    assert.deepStrictEqual(JSON.parse((await httpReq(port, 'GET', '/__brickyard/models')).body), JSON.parse(JSON.stringify(menu)));
    // the state is the host's, ETag and 304 included: the menu lists the owner's models, from the page's own select
    const st = await httpReq(port, 'GET', '/api/state?family=fam');
    assert.deepStrictEqual([st.status, st.headers.etag, st.body], [200, '"s1"', STATE]);
    assert.strictEqual((await httpReq(port, 'GET', '/api/state?family=fam', { 'If-None-Match': '"s1"' })).status, 304);
    // a post goes once, as it is, and the host's answer comes back
    const r = await httpReq(port, 'POST', '/api/submit?family=fam', { 'Content-Type': 'application/json', 'X-AB-UI': '1' }, '{"text":"a","model":"x"}');
    assert.deepStrictEqual([r.status, JSON.parse(r.body)], [400, { error: "unknown model 'x'" }]);
    assert.deepStrictEqual(seen.filter((x) => x.method === 'POST').map((x) => x.body), ['{"text":"a","model":"x"}']);
  } finally {
    s.close();
    host.close();
  }
});

test('shared board server: the next start asks for the same port and gets it when it is free', async () => {
  const host = http.createServer((req, res) => res.end('x'));
  const target = `http://127.0.0.1:${await listen(host)}`;
  const s = new shared.SharedBoardServer(target, async () => ({ ok: false }), { port: 0 });
  const busy = http.createServer();
  let again;
  try {
    const port = await s.start();
    s.close();
    await new Promise((r) => setTimeout(r, 50));
    again = new shared.SharedBoardServer(target, async () => ({ ok: false }), { port });
    assert.strictEqual(await again.start(), port);
    again.close();
    await new Promise((r) => setTimeout(r, 50));
    await listen(busy, port);
    again = new shared.SharedBoardServer(target, async () => ({ ok: false }), { port });
    const other = await again.start();
    assert.ok(other > 0 && other !== port);
  } finally {
    s.close();
    again?.close();
    busy.close();
    host.close();
  }
});

test("the picker works on the page's own Model and Effort selects and adds no model to them", () => {
  const js = shared.pickerScript();
  new Function(js);
  assert.match(js, /const values = \(sel\) => \(sel && !sel\.hidden \? \[\.\.\.sel\.options\]\.map\(\(o\) => o\.value\)\.filter\(Boolean\) : \[\]\);/);
  assert.ok(!/insertAdjacentHTML|createElement\('option'\)/.test(js));
  // a pick is made in the select; its change event lets the page refill the Effort select
  assert.match(js, /sel\.dispatchEvent\(new Event\('change', \{ bubbles: true \}\)\);/);
  // the selects as the console draws them (app.js modelOptions / effortOptions / refillEffort)
  const app = fs.readFileSync(APP_JS, 'utf-8');
  assert.match(app, /<select class="model small"/);
  assert.match(app, /<select class="effort small"/);
  assert.match(app, /<option value="">Default \(\$\{d\.model \? esc\(d\.model\) : 'CLI'\}\)<\/option>/);
  assert.match(app, /e\.target\.matches\('select\.model'\)\) \{ refillEffort\(e\.target\); return; \}/);
});

test('models: one entry per model under its full name (aliases folded in); the CLI runs without session variables', () => {
  const m = models.menu(CLI_LIST);
  assert.deepStrictEqual(m.models.map((x) => [x.id, x.name, x.more]), [
    ['claude-opus-5-5', 'Opus 5.5', false], ['claude-sonnet-5-5', 'Sonnet 5.5', false],
    ['claude-haiku-4-5-20251001', 'Haiku 4.5', true], ['claude-opus-4-6', 'Opus 4.6', true]]);
  assert.strictEqual(m.models[0].description, 'For complex work and everyday tasks');
  assert.deepStrictEqual(models.cliEnv({ PATH: 'p', CLAUDECODE: '1', CLAUDE_CODE_ENTRYPOINT: 'x', VSCODE_PID: '1',
    ELECTRON_RUN_AS_NODE: '1', CLAUDE_CONFIG_DIR: 'c', ANTHROPIC_API_KEY: 'k' }), { PATH: 'p', CLAUDE_CONFIG_DIR: 'c', ANTHROPIC_API_KEY: 'k' });
});

test('models: the list from the CLI\'s initialize answer (a stand-in CLI)', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'byd-'));
  const script = (name, body) => {
    const f = path.join(dir, name);
    fs.writeFileSync(f, body);
    return f;
  };
  // answers the initialize request it reads on stdin, after some other output
  const good = script('good.js', [
    "let b = '';",
    "process.stdin.setEncoding('utf8');",
    "process.stdin.on('data', (d) => {",
    "  b += d;",
    "  if (!b.includes('\\n')) return;",
    "  const req = JSON.parse(b.split('\\n')[0]);",
    "  if (req.request.subtype !== 'initialize') process.exit(9);",
    "  process.stdout.write('not json\\n' + JSON.stringify({ type: 'system' }) + '\\n');",
    `  process.stdout.write(JSON.stringify({ type: 'control_response', response: { subtype: 'success', request_id: req.request_id, response: { models: ${JSON.stringify(CLI_LIST)} } } }) + '\\n');`,
    "});",
    "setTimeout(() => {}, 60000);",
  ].join('\n'));
  const refuses = script('refuses.js', "process.stdin.once('data', () => process.stdout.write(JSON.stringify({ type: 'control_response', response: { subtype: 'error', error: 'not logged in' } }) + '\\n')); setTimeout(() => {}, 60000);");
  const ends = script('ends.js', "process.stderr.write('bad flag'); process.exit(3);");
  const silent = script('silent.js', 'setTimeout(() => {}, 60000);');
  try {
    const node = process.execPath;
    assert.deepStrictEqual(await models.cliModels(node, { args: [good], timeoutMs: 15000 }), CLI_LIST);
    await assert.rejects(models.cliModels(node, { args: [refuses], timeoutMs: 15000 }), /not logged in/);
    await assert.rejects(models.cliModels(node, { args: [ends], timeoutMs: 15000 }), /exit 3\).*bad flag/);
    await assert.rejects(models.cliModels(node, { args: [silent], timeoutMs: 700 }), /no model list in 0\.7 s/);
    await assert.rejects(models.cliModels(path.join(dir, 'missing.exe'), { timeoutMs: 5000 }));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
