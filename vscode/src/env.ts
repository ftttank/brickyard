// Environment for the Python processes this extension starts. No vscode import (tested under node).
import * as path from 'path';

/** Variables of the extension host that must not reach brickyard: the editor's IPC handles and git askpass
 * (dead once this window closes, and the console / daemon outlive it), ELECTRON_RUN_AS_NODE, the Claude Code
 * session variables of a session this window may have been started from, and TERM_PROGRAM=vscode. */
const DROP = new Set([
  'ELECTRON_RUN_AS_NODE', 'ENABLE_IDE_INTEGRATION', 'AB_INSTANCE',
  'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT',
]);

/** PYTHONPATH with the checkout's src first. */
export function pythonPath(repo: string, current?: string): string {
  const src = path.join(repo, 'src');
  return current ? `${src}${path.delimiter}${current}` : src;
}

export function cleanEnv(env: NodeJS.ProcessEnv, repo?: string): NodeJS.ProcessEnv {
  const out: NodeJS.ProcessEnv = {};
  const termIsEditor = (env.TERM_PROGRAM || '').toLowerCase() === 'vscode';
  for (const [k, v] of Object.entries(env)) {
    const key = k.toUpperCase();
    if (v === undefined || DROP.has(key) || key.startsWith('VSCODE_')) continue;
    if (key === 'GIT_ASKPASS' && /[\\/]extensions[\\/]git[\\/]/i.test(v)) continue;
    if ((key === 'TERM_PROGRAM' || key === 'TERM_PROGRAM_VERSION') && termIsEditor) continue;
    out[k] = v;
  }
  if (repo) {
    const key = Object.keys(out).find((k) => k.toUpperCase() === 'PYTHONPATH') ?? 'PYTHONPATH';
    out[key] = pythonPath(repo, out[key]);
  }
  out.PYTHONIOENCODING = 'utf-8';
  return out;
}

/** Forward slashes, as the brickyard docs write paths. */
export function posix(p: string): string {
  return p.replace(/\\/g, '/');
}

export function samePath(a: string, b: string, win = process.platform === 'win32'): boolean {
  const norm = (p: string) => {
    const r = path.resolve(p).replace(/[\\/]+$/, '');
    return win ? r.toLowerCase() : r;
  };
  return norm(a) === norm(b);
}
