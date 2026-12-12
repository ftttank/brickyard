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
  const trees = [], timers = new Map(), commands = new Map();
  const config = new Emitter(), folders = new Emitter(), focus = new Emitter();
  const calls = { reads: 0, pings: 0, starts: 0, models: 0 };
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
  }
  const mocks = {
    vscode: fake, './client': { ConsoleClient },
    './files': {
      familyOf: (dir) => ({ dir, name: 'demo' }),
      consoleCandidates: (home) => running ? [{ home, port: 1234, pid: 1 }] : [],
      pidAlive: () => true, findClaude: () => 'mock',
    },
    './claude': { extensionPath() {} }, './shared': { joinedBoard: () => ({}) },
    './models': { cliModels: async () => { calls.models++; return []; } },
  };
  // Give only the controller a clock. Extension update timers never run in these tests.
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
  await flush();
  return {
    calls, timers, trees, dispose,
    focus(value) { state.focused = value; focus.fire(state); },
    set(key, value) { settings[key] = value; config.fire({ affectsConfiguration: (k) => k === key }); },
    setFamily(present) { family = present; folders.fire(); },
    refresh: () => commands.get('brickyard.refresh')(),
  };
}

test('side bar defaults to one read per opening across all three views, with no model warmup', async (t) => {
  const props = require(path.join(root, 'package.json')).contributes.configuration.properties;
  assert.equal(props['brickyard.autoRefresh'].default, false);
  assert.equal(props['brickyard.refreshSeconds'].default, 300);
  assert.equal(props['brickyard.refreshSeconds'].minimum, 300);
  const s = await sidebar(t, { settings: { 'brickyard.refreshSeconds': 5 } });
  s.set('brickyard.refreshSeconds', 5);
  s.setFamily(true);
  await flush();
  assert.deepEqual(s.calls, { reads: 0, pings: 0, starts: 0, models: 0 });
  for (const view of s.trees) { view.show(true); await flush(); }
  assert.equal(s.calls.reads, 1);
  assert.equal(s.timers.size, 0);
  s.focus(false); s.focus(true);
  await flush();
  assert.equal(s.calls.reads, 1);
  s.trees.forEach((v) => v.show(false));
  await s.refresh();
  assert.equal(s.calls.reads, 2);
  s.trees[2].show(true);
  await flush();
  assert.equal(s.calls.reads, 3);
  assert.equal(s.calls.models, 0);
});

test('a restored tree waits for focus and auto refresh waits at least 300s, even when the setting says 5 seconds', async (t) => {
  const s = await sidebar(t, { restored: true, focused: false,
    settings: { 'brickyard.autoRefresh': true, 'brickyard.refreshSeconds': 5 } });
  assert.equal(s.timers.size, 0);
  assert.equal(s.calls.reads, 0);
  s.focus(true);
  await flush();
  assert.equal(s.calls.reads, 1);
  assert.deepEqual([...s.timers.values()], [300000]);
  const tick = [...s.timers.keys()][0];
  tick();
  await flush();
  assert.equal(s.calls.reads, 2);
  s.focus(false);
  assert.equal(s.timers.size, 0);
  tick(); // even a queued callback must be harmless
  await flush();
  assert.equal(s.calls.reads, 2);
  s.focus(true);
  s.set('brickyard.refreshSeconds', 600);
  assert.deepEqual([...s.timers.values()], [600000]);
  s.set('brickyard.autoRefresh', false);
  assert.equal(s.timers.size, 0);
  s.set('brickyard.autoRefresh', true);
  s.trees[0].show(false);
  assert.equal(s.timers.size, 1);
  s.trees.slice(1).forEach((v) => v.show(false));
  assert.equal(s.timers.size, 0);
  s.trees[1].show(true);
  await flush();
  assert.equal(s.calls.reads, 3);
  s.setFamily(false);
  await flush();
  assert.equal(s.timers.size, 0);
  s.setFamily(true);
  await flush();
  assert.equal(s.timers.size, 1);
  s.dispose();
  assert.equal(s.timers.size, 0);
});

test('no family or stopped console stays idle, and explicit console startup does not preload state', async (t) => {
  const empty = await sidebar(t, { restored: true, family: false, settings: { 'brickyard.autoRefresh': true } });
  assert.equal(empty.timers.size, 0);
  assert.deepEqual(empty.calls, { reads: 0, pings: 0, starts: 0, models: 0 });
  const stopped = await sidebar(t, { restored: true, running: false });
  assert.deepEqual(stopped.calls, { reads: 0, pings: 0, starts: 0, models: 0 });
  const start = await sidebar(t, { running: false, settings: { 'brickyard.autoStartConsole': true } });
  assert.deepEqual(start.calls, { reads: 0, pings: 0, starts: 1, models: 0 });
  start.trees[0].show(true);
  await flush();
  assert.equal(start.calls.reads, 1);
});
