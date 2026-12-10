'use strict';
// brickyard desktop shell (R12785): an Electron window around the existing web console, nothing more.
// The console and the daemon stay Python processes started detached (`python -m brickyard.ui --ensure`), so
// closing this window stops neither. No system notifications yet (R12764). The packaging config in package.json
// follows Omnigent's web/electron/package.json (Apache-2.0, https://github.com/omnigent-ai/omnigent).

const { app, BrowserWindow, Menu, dialog, shell } = require('electron');
const { execFile } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const S = require('./shell');

const ENSURE_TIMEOUT_MS = 60000;
const MAX_RETRIES = 5;

let win = null;
let consoleUrl = null;
let retries = 0;

function configPath() {
  return path.join(app.getPath('userData'), 'config.json');
}

function loadSaved() {
  try {
    return JSON.parse(fs.readFileSync(configPath(), 'utf8'));
  } catch {
    return {};
  }
}

function save(patch) {
  const next = { ...loadSaved(), ...patch };
  fs.mkdirSync(path.dirname(configPath()), { recursive: true });
  fs.writeFileSync(configPath(), JSON.stringify(next, null, 2));
}

function show(title, detail) {
  if (win) win.loadURL(S.statusPage(title, detail));
}

async function chooseFamily() {
  const r = await dialog.showOpenDialog(win, {
    title: 'Choose the brickyard family folder (the one with _board and policy.json)',
    properties: ['openDirectory'],
  });
  if (r.canceled || !r.filePaths.length) return null;
  save({ familyDir: r.filePaths[0] });
  return r.filePaths[0];
}

function runEnsure(cfg) {
  const { cmd, args, options } = S.ensureCommand(cfg, process.env);
  return new Promise((resolve) => {
    execFile(cmd, args, { ...options, timeout: ENSURE_TIMEOUT_MS }, (err, stdout, stderr) => {
      resolve({ url: S.parseUrl(stdout), out: [stdout, stderr, err && err.message].filter(Boolean).join('\n') });
    });
  });
}

function readRecord(familyDir) {
  try {
    return JSON.parse(fs.readFileSync(path.join(familyDir, '_runtime', 'console.json'), 'utf8'));
  } catch {
    return {};
  }
}

async function start() {
  const base = { argv: process.argv, env: process.env, saved: loadSaved() };
  let cfg = S.resolveConfig(base);
  if (cfg.url) {                      // a console started elsewhere (another machine, WSL -> Windows host)
    consoleUrl = cfg.url;
    win.loadURL(consoleUrl);
    return;
  }
  const familyDir = cfg.familyDir || await chooseFamily();
  if (!familyDir) {
    show('No family folder chosen', 'Menu brickyard > Choose family folder…, or start with --family-dir <dir>.');
    return;
  }
  cfg = { ...S.resolveConfig({ ...base, record: readRecord(familyDir) }), familyDir };
  show('Starting the brickyard console…', `${cfg.familyDir}\n${cfg.python} -m brickyard.ui --ensure`);
  const r = await runEnsure(cfg);
  if (!r.url) {
    show('The console did not start', `${r.out}\n\nCheck python (--python), the family folder (--family-dir) and ` +
      'the code folder (--src-dir); then Ctrl+R to try again.');
    return;
  }
  consoleUrl = r.url;
  win.loadURL(consoleUrl);
}

function buildMenu() {
  const tpl = [
    {
      label: 'brickyard',
      submenu: [
        { label: 'Reload', accelerator: 'CmdOrCtrl+R', click: () => { retries = 0; consoleUrl ? win.loadURL(consoleUrl) : start(); } },
        { label: 'Start again', click: () => { retries = 0; consoleUrl = null; start(); } },
        { label: 'Choose family folder…', click: async () => { if (await chooseFamily()) { consoleUrl = null; start(); } } },
        { label: 'Open in browser', click: () => { if (consoleUrl) shell.openExternal(consoleUrl); } },
        { type: 'separator' },
        { role: 'quit' },
      ],
    },
    { role: 'editMenu' },
    {
      label: 'View',
      submenu: [{ role: 'zoomIn' }, { role: 'zoomOut' }, { role: 'resetZoom' }, { type: 'separator' },
        { role: 'togglefullscreen' }, { role: 'toggleDevTools' }],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(tpl));
}

function createWindow() {
  const bounds = loadSaved().bounds || { width: 1280, height: 860 };
  win = new BrowserWindow({
    ...bounds,
    title: 'brickyard',
    autoHideMenuBar: true,
    icon: path.join(__dirname, '..', 'icons', 'icon.png'),
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  // Only the console's own pages load in the window; other http(s) links open in the default browser.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (consoleUrl && S.sameOrigin(url, consoleUrl)) return { action: 'allow' };
    if (S.externalOk(url)) shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => {
    if (url.startsWith('data:') || (consoleUrl && S.sameOrigin(url, consoleUrl))) return;
    e.preventDefault();
    if (S.externalOk(url)) shell.openExternal(url);
  });
  // The console restarts on new code (exit 75, R10306-4) or the watchdog brings it back: try again a few times.
  win.webContents.on('did-fail-load', (_e, code, desc, url, isMain) => {
    if (!isMain || !consoleUrl || !S.sameOrigin(url, consoleUrl)) return;
    if (retries >= MAX_RETRIES) {
      show('The console does not answer', `${url}: ${desc} (${code}). Ctrl+R to try again.`);
      return;
    }
    retries += 1;
    show('The console is restarting…', `${url}: ${desc}; try ${retries} of ${MAX_RETRIES}`);
    setTimeout(() => { if (win) start(); }, 2000);   // --ensure again: the watchdog path brings a dead console back
  });
  win.webContents.on('did-finish-load', () => {
    if (consoleUrl && S.sameOrigin(win.webContents.getURL(), consoleUrl)) retries = 0;
  });
  win.on('close', () => save({ bounds: win.getBounds() }));
  win.on('closed', () => { win = null; });
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.whenReady().then(() => {
    buildMenu();
    createWindow();
    start();
    app.on('activate', () => { if (!win) { createWindow(); start(); } });   // macOS dock click
  });
  app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
}
