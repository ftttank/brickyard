// Exercise the compiled activation and controller with local stand-ins for VS Code, timers and the console.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const path = require('node:path');
const { test } = require('node:test');

const root = path.resolve(__dirname, '../../vscode');
const flush = () => new Promise((resolve) => setImmediate(resolve));
class Emitter {
  listeners = new Set();
  event = (fn) => { this.listeners.add(fn); return { dispose: () => this.listeners.delete(fn) }; };
  fire(value) { this.listeners.forEach((fn) => fn(value)); }
  dispose() { this.listeners.clear(); }
}

async function sidebar(t, { restored = false, focused = true, family = true, running = true, settings = {} } = {}) {
  const trees = [], timers = new Map(), commands = new Map(), streams = [];
  const config = new Emitter(), folders = new Emitter(), focus = new Emitter();
  const calls = { reads: 0, pings: 0, starts: 0, listens: 0 };
  const consoleUp = { running };
  const disposable = { dispose() {} };
  const state = { focused };
  const fake = {
    EventEmitter: Emitter, StatusBarAlignment: {}, ProgressLocation: {}, l10n: { t: (s) => s },
    commands: {
      registerCommand(id, fn) { commands.set(id, fn); return disposable; },
      executeCommand() {},
    },
    window: {
      state, onDidChangeWindowState: focus.event,
      createOutputChannel: () => ({ ...disposable, appendLine() {} }),
      createStatusBarItem: () => ({ ...disposable, hide() {}, show() {} }),
      registerUriHandler: () => disposable,
      withProgress: (_, fn) => fn(),
      createTreeView() {
        const event = new Emitter();
        const view = { ...disposable, visible: restored, onDidChangeVisibility: event.event,
          show(visible) { view.visible = visible; event.fire({ visible }); } };
        trees.push(view);
        return view;
      },
    },
    workspace: {
      onDidChangeWorkspaceFolders: folders.event,
      onDidChangeConfiguration: config.event,
      getConfiguration: (ns) => ({
        inspect: (k) => ({ globalValue: settings[ns + '.' + k] }),
        get: (k, fallback) => settings[ns + '.' + k] ?? fallback,
      }),
      findFiles: async () => family ? [{ fsPath: path.join(root, '.planning/demo/_board/board.jsonl') }] : [],
    },
  };
  class ConsoleClient {
    async ping() { calls.pings++; return true; }
    async get(route) { assert.equal(route, '/api/state'); calls.reads++; return {}; }
    // R14225: the console's /api/events stream, driven by the test through `streams`
    listen(onMsg, onEnd) {
      calls.listens++;
      const s = { onMsg, onEnd, open: true };
      streams.push(s);
      return () => { s.open = false; };
    }
  }
  const mocks = {
    vscode: fake, './client': { ConsoleClient },
    './files': {
      familyOf: (dir) => ({ dir, name: 'demo' }),
      consoleCandidates: (home) => consoleUp.running ? [{ home, port: 1234, pid: 1 }] : [],
      pidAlive: () => true, findClaude: () => 'mock',
    },
    './claude': { extensionPath() {} }, './shared': { joinedBoard: () => ({}) },
  };
  // Give only the controller a clock (any interval it sets is recorded). Extension update timers never run here.
  function load(name) {
    const file = path.join(root, 'out', name + '.js'), local = createRequire(file), out = {};
    const req = (id) => mocks[id] ?? local(id);
    const interval = (fn, delay) => { timers.set(fn, delay); return fn; };
    const noop = () => {};
    new Function('exports', 'require', 'setInterval', 'clearInterval', 'setTimeout', 'clearTimeout',
      fs.readFileSync(file, 'utf8'))(out, req, name === 'controller' ? interval : noop, (fn) => timers.delete(fn), noop, noop);
    return out;
  }
  mocks['./controller'] = load('controller');
  mocks['./controller'].Controller.prototype.startConsole = async () => { calls.starts++; return new ConsoleClient(); };
  const ctx = { extensionPath: root, subscriptions: [], workspaceState: { get() {}, update() {} } };
  const dispose = () => ctx.subscriptions.splice(0).forEach((sub) => sub.dispose());
  t.after(dispose);
  load('extension').activate(ctx);
  await flush(); await flush();
  const live = () => streams.filter((s) => s.open);
  return {
    calls, timers, trees, streams, commands, dispose, consoleUp,
    focus(value) { state.focused = value; focus.fire(state); },
    set(key, value) { settings[key] = value; config.fire({ affectsConfiguration: (k) => k === key }); },
    setFamily(present) { family = present; folders.fire(); },
    live,
    async push(msg) { live().forEach((s) => s.onMsg(msg)); await flush(); await flush(); },
    async end(why = 'closed') { live().forEach((s) => { s.open = false; s.onEnd(why); }); await flush(); await flush(); },
  };
}

test('no refresh setting or command is left: the side bar has nothing to poll with', () => {
  const pkg = require(path.join(root, 'package.json'));
  const props = pkg.contributes.configuration.properties;
  assert.equal(props['brickyard.autoRefresh'], undefined);
  assert.equal(props['brickyard.refreshSeconds'], undefined);
  assert.ok(!pkg.contributes.commands.some((c) => c.command === 'brickyard.refresh'));
});

test('the side bar holds the console stream and reads the state only on opening after a pushed change', async (t) => {
  const s = await sidebar(t);
  // a running console is found and its stream held at once; nothing is read while the side bar is closed
  assert.deepEqual(s.calls, { reads: 0, pings: 1, starts: 0, listens: 1 });
  assert.equal(s.commands.has('brickyard.refresh'), false);
  for (const view of s.trees) { view.show(true); await flush(); }
  assert.equal(s.calls.reads, 1);
  // shown: a pushed change is read at once; a pushed summary needs no read
  await s.push({ changed: true });
  assert.equal(s.calls.reads, 2);
  await s.push({ summary: { needs_you: 2, power: 'on' } });
  assert.equal(s.calls.reads, 2);
  // hidden: a change is only remembered, and read on the next opening; no change, no read
  s.trees.forEach((v) => v.show(false));
  await s.push({ changed: true });
  assert.equal(s.calls.reads, 2);
  s.trees[2].show(true);
  await flush(); await flush();
  assert.equal(s.calls.reads, 3);
  s.trees[2].show(false); s.trees[2].show(true);
  await flush();
  assert.equal(s.calls.reads, 3);
  // focus alone reads nothing while the stream is held
  s.focus(false); s.focus(true);
  await flush();
  assert.equal(s.calls.reads, 3);
  assert.equal(s.calls.listens, 1);
  assert.equal(s.timers.size, 0);
});

test('a stream that ends is opened again once; a console gone stays gone until focus or the side bar comes back', async (t) => {
  const s = await sidebar(t);
  await s.end();
  assert.equal(s.calls.listens, 2);
  assert.equal(s.live().length, 1);
  s.consoleUp.running = false;
  await s.end();
  assert.equal(s.calls.listens, 2);
  assert.equal(s.live().length, 0);
  s.consoleUp.running = true;
  s.focus(false);
  await flush();
  assert.equal(s.calls.listens, 2);
  s.focus(true);
  await flush(); await flush();
  assert.equal(s.calls.listens, 3);
  // the family goes away: the stream is let go
  s.setFamily(false);
  await flush(); await flush();
  assert.equal(s.live().length, 0);
  assert.equal(s.timers.size, 0);
});

test('no family or stopped console stays idle, and explicit console startup does not preload state', async (t) => {
  const empty = await sidebar(t, { restored: true, family: false });
  assert.deepEqual(empty.calls, { reads: 0, pings: 0, starts: 0, listens: 0 });
  const stopped = await sidebar(t, { restored: true, running: false });
  assert.deepEqual(stopped.calls, { reads: 0, pings: 0, starts: 0, listens: 0 });
  const start = await sidebar(t, { running: false, settings: { 'brickyard.autoStartConsole': true } });
  assert.deepEqual(start.calls, { reads: 0, pings: 0, starts: 1, listens: 1 });
  start.trees[0].show(true);
  await flush(); await flush();
  assert.equal(start.calls.reads, 1);
  assert.equal(start.timers.size, 0);
});
