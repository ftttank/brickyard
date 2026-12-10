'use strict';
// Pure helpers of the desktop shell (R12785): which family, which python, how to start the console, what url it
// reports, which links stay in the window. No Electron import here, so `node --test` covers it on any platform.

const path = require('node:path');

const KEYS = ['family-dir', 'python', 'src-dir', 'url', 'port'];

// --key=value or --key value, anywhere in argv (dev runs `electron . --x`, a packaged app gets `app --x`).
function parseArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const a = String(argv[i]);
    if (!a.startsWith('--')) continue;
    const eq = a.indexOf('=');
    const key = eq > 0 ? a.slice(2, eq) : a.slice(2);
    if (!KEYS.includes(key)) continue;
    if (eq > 0) out[key] = a.slice(eq + 1);
    else if (i + 1 < argv.length && !String(argv[i + 1]).startsWith('--')) out[key] = String(argv[++i]);
  }
  return out;
}

function defaultPython(platform) {
  // pythonw on Windows: the daemon and console it starts detached then show no console box (as the .lnk, R1814)
  return platform === 'win32' ? 'pythonw' : 'python3';
}

// What the family's last console ran with (<family>/_runtime/console.json): its python and code folder, so the
// shell starts the same brickyard the daemon runs without being told.
function fromRecord(rec) {
  if (!rec || typeof rec !== 'object') return {};
  const out = {};
  if (Array.isArray(rec.argv) && rec.argv[0]) out.python = String(rec.argv[0]);
  if (rec.pythonpath) out.srcDir = String(rec.pythonpath);
  return out;
}

// Command line, then environment, then the saved config.json, then the console record; python falls back to the
// platform's default.
function resolveConfig({ argv = [], env = {}, saved = {}, record = {}, platform = process.platform } = {}) {
  const a = parseArgs(argv);
  const pick = (k, e, s) => a[k] || env[e] || saved[s] || '';
  const port = pick('port', 'BRICKYARD_PORT', 'port');
  const python = pick('python', 'BRICKYARD_PYTHON', 'python');
  const srcDir = pick('src-dir', 'BRICKYARD_SRC_DIR', 'srcDir');
  const rec = python ? {} : fromRecord(record);   // a python given by hand is not paired with the record's code
  return {
    familyDir: pick('family-dir', 'BRICKYARD_FAMILY_DIR', 'familyDir'),
    python: python || rec.python || defaultPython(platform),
    srcDir: srcDir || rec.srcDir || '',
    url: pick('url', 'BRICKYARD_URL', 'url'),
    port: port ? Number(port) : null,
  };
}

// `python -m brickyard.ui --family-dir <dir> --ensure`: starts the daemon and the console when they are down
// (detached, they outlive this window) and prints `url: <url>` last. srcDir: run that checkout's code.
function ensureCommand(cfg, env = {}) {
  const args = ['-m', 'brickyard.ui', '--family-dir', cfg.familyDir, '--ensure'];
  if (cfg.port) args.push('--port', String(cfg.port));
  const options = { env: { ...env, PYTHONIOENCODING: 'utf-8' }, windowsHide: true };
  if (cfg.srcDir) {
    options.cwd = cfg.srcDir;
    const sep = path.delimiter;
    options.env.PYTHONPATH = env.PYTHONPATH ? cfg.srcDir + sep + env.PYTHONPATH : cfg.srcDir;
  }
  return { cmd: cfg.python, args, options };
}

function parseUrl(stdout) {
  const lines = String(stdout || '').split(/\r?\n/).reverse();
  for (const l of lines) {
    const m = /^url: (https?:\/\/\S+)\s*$/.exec(l.trim());
    if (m) return m[1];
  }
  return null;
}

function sameOrigin(a, b) {
  try {
    return new URL(a).origin === new URL(b).origin;
  } catch {
    return false;
  }
}

// A link the window does not follow: http(s) goes to the default browser, anything else is dropped.
function externalOk(url) {
  try {
    return ['http:', 'https:'].includes(new URL(url).protocol);
  } catch {
    return false;
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

// The page shown while starting or after a failure (a data: url, so it needs no server).
function statusPage(title, detail) {
  const body = `<!doctype html><meta charset="utf-8"><title>brickyard</title>
<style>body{font:14px system-ui,sans-serif;margin:3em;color:#333}pre{white-space:pre-wrap;background:#f4f4f4;padding:1em}</style>
<h2>${escapeHtml(title)}</h2>${detail ? `<pre>${escapeHtml(detail)}</pre>` : ''}`;
  return 'data:text/html;charset=utf-8,' + encodeURIComponent(body);
}

module.exports = { parseArgs, defaultPython, fromRecord, resolveConfig, ensureCommand, parseUrl, sameOrigin, externalOk,
  escapeHtml, statusPage };
