// Names and descriptions of the models this machine's Claude Code login offers, for the model menu of a shared
// board's tab (no vscode import; tested under node). Asked the way the Agent SDK asks: the CLI in stream-json mode
// gets an `initialize` control request and answers with its model list. No prompt is sent, so no model runs and
// nothing is spent.
import { spawn } from 'child_process';
import * as os from 'os';
import * as path from 'path';

/** One entry of the CLI's list. */
export interface CliModel {
  value: string;
  resolvedModel?: string;
  displayName?: string;
  description?: string;
  overflow?: boolean;
}

export interface MenuModel {
  id: string;           // the full model name, as an adapter manifest's `models` lists it
  name: string;
  description: string;
  more: boolean;        // older models, listed under "More models"
}

export interface ModelMenu {
  models: MenuModel[];
}

export const INIT_ARGS = ['-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose'];

/** The environment for the CLI: without the variables that tell it it runs inside another session or VS Code. */
export function cliEnv(env: NodeJS.ProcessEnv): NodeJS.ProcessEnv {
  const out: NodeJS.ProcessEnv = {};
  for (const [k, v] of Object.entries(env)) {
    const u = k.toUpperCase();
    if (u === 'CLAUDECODE' || u === 'CLAUDE_CODE_ENTRYPOINT' || u === 'ELECTRON_RUN_AS_NODE' || u.startsWith('VSCODE_')) continue;
    out[k] = v;
  }
  return out;
}

/** The CLI's model list (its `initialize` answer); `args` replaces the CLI's arguments (tests). */
export function cliModels(exe: string, opts: { args?: string[]; timeoutMs?: number; env?: NodeJS.ProcessEnv; cwd?: string } = {}): Promise<CliModel[]> {
  const timeoutMs = opts.timeoutMs ?? 30000;
  return new Promise((resolve, reject) => {
    let child: ReturnType<typeof spawn>;
    try {
      child = spawn(exe, opts.args ?? INIT_ARGS, { cwd: opts.cwd ?? os.tmpdir(), env: opts.env ?? cliEnv(process.env),
        windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
    } catch (e) {
      return reject(e);
    }
    let buf = '';
    let err = '';
    let done = false;
    const finish = (e?: Error, models?: CliModel[]) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      try {
        child.stdin?.end();
        child.kill();
      } catch {
        /* gone already */
      }
      if (e) reject(e);
      else resolve(models ?? []);
    };
    const name = path.basename(exe);
    const timer = setTimeout(() => finish(new Error(`${name} gave no model list in ${timeoutMs / 1000} s`)), timeoutMs);
    child.on('error', (e) => finish(e));
    child.on('exit', (code) => finish(new Error(`${name} ended (exit ${code}) before its model list: ${err.trim().slice(-300)}`)));
    child.stderr?.setEncoding('utf-8');
    child.stderr?.on('data', (d: string) => { err = (err + d).slice(-2000); });
    child.stdout?.setEncoding('utf-8');
    child.stdout?.on('data', (d: string) => {
      buf += d;
      for (let i = buf.indexOf('\n'); i >= 0; i = buf.indexOf('\n')) {
        const line = buf.slice(0, i).trim();
        buf = buf.slice(i + 1);
        let j: any;
        try {
          j = JSON.parse(line);
        } catch {
          continue;
        }
        if (j?.type !== 'control_response') continue;
        const r = j.response;
        if (r?.subtype === 'error') return finish(new Error(`${name}: ${String(r.error ?? 'initialize failed')}`));
        const ms = r?.response?.models;
        return finish(undefined, Array.isArray(ms) ? ms.filter((m: any) => m && typeof m.value === 'string') : []);
      }
    });
    child.stdin?.on('error', () => { /* it ended first: 'exit' says why */ });
    child.stdin?.write(JSON.stringify({ type: 'control_request', request_id: 'brickyard-models', request: { subtype: 'initialize' } }) + '\n');
  });
}

/** One entry per model, under its full name (the CLI's aliases, as `opus`, folded into the model they stand for). */
export function menu(models: CliModel[]): ModelMenu {
  const out: MenuModel[] = [];
  for (const m of models) {
    const id = m.resolvedModel || m.value;
    if (m.value === 'default' || out.some((x) => x.id === id)) continue;
    out.push({ id, name: m.displayName || id, description: m.description || '', more: !!m.overflow });
  }
  return { models: out };
}
