// What the extension reads straight from a family's files (no vscode import; tested under node).
//   <project>/.planning/<family>/_board/board.jsonl      the board
//   <project>/.planning/<family>--<workload>/            a workload's plan
//   <family>/_runtime/console.json                       the running console (pid, port, url), written by it
//   <family>/_runtime/instances.json                     the daemon's registry (workdir of each instance)
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { pythonPath } from './env';

export interface Family {
  name: string;
  dir: string;
}

export function familyOf(dir: string): Family {
  return { name: path.basename(dir), dir };
}

export function hasBoard(dir: string): boolean {
  return fs.existsSync(path.join(dir, '_board', 'board.jsonl'));
}

/** What Set Up Workspace does for a plan folder: `ab plan init` (no task_plan.md), `ab plan adopt` (a plan
 * without a board), or nothing (both there). */
export function planStep(dir: string): 'init' | 'adopt' | 'none' {
  if (!fs.existsSync(path.join(dir, 'task_plan.md'))) return 'init';
  return hasBoard(dir) ? 'none' : 'adopt';
}

/** Board families in one `.planning` folder (not `<family>--<workload>` plans, not `_trash`). */
export function familiesIn(planning: string): Family[] {
  let names: string[];
  try {
    names = fs.readdirSync(planning).sort();
  } catch {
    return [];
  }
  return names
    .filter((n) => !n.includes('--') && !n.startsWith('.') && !n.startsWith('_'))
    .map((n) => path.join(planning, n))
    .filter(hasBoard)
    .map(familyOf);
}

/** The family's own plan and its workload plans: `<family>` and `<family>--*` next to it. */
export function planDirs(fam: Family): string[] {
  const planning = path.dirname(fam.dir);
  let names: string[] = [];
  try {
    names = fs.readdirSync(planning);
  } catch {
    /* no folder */
  }
  const out = [fam.dir];
  for (const n of names.sort()) {
    if (n.startsWith(fam.name + '--') && fs.statSync(path.join(planning, n)).isDirectory()) {
      out.push(path.join(planning, n));
    }
  }
  return out;
}

export function workloadOf(planDir: string): string {
  const n = path.basename(planDir);
  const i = n.indexOf('--');
  return i >= 0 ? n.slice(i + 2) : n;
}

function readJson(p: string): any {
  try {
    return JSON.parse(fs.readFileSync(p, 'utf-8'));
  } catch {
    return null;
  }
}

export interface ConsoleRecord {
  pid?: number;
  port?: number;
  url?: string;
  started_t?: number;
  /** the family this record belongs to (a console serves its siblings too, with ?family=<name>) */
  home: Family;
}

export function consoleRecord(fam: Family): ConsoleRecord | null {
  const rec = readJson(path.join(fam.dir, '_runtime', 'console.json'));
  if (!rec || typeof rec !== 'object' || !rec.port) return null;
  return { ...rec, home: fam };
}

/** This family's console record first, then those of its sibling families (same `.planning` folder). */
export function consoleCandidates(fam: Family): ConsoleRecord[] {
  const own = consoleRecord(fam);
  const others = familiesIn(path.dirname(fam.dir))
    .filter((f) => f.name !== fam.name)
    .map(consoleRecord)
    .filter((r): r is ConsoleRecord => r !== null);
  return own ? [own, ...others] : others;
}

export function pidAlive(pid: unknown): boolean {
  if (typeof pid !== 'number' || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (e: any) {
    return e?.code === 'EPERM';
  }
}

export interface InstanceRecord {
  id: string;
  name?: string;
  workload?: string;
  state?: string;
  workdir?: string;
  started_t?: number;
  turn?: { running?: boolean };
  /** the runtime adapter's handle: `agent` (codex, deepseek, acp; none for Claude Code), `session` */
  handle?: { agent?: string; session?: string };
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A daemon instance of the Claude Code runtime: its id is the conversation's session id. */
export function isSessionId(id: unknown): boolean {
  return typeof id === 'string' && UUID.test(id);
}

/** Which backend runs an instance. Claude Code handles carry no `agent`; their id is the session id (a UUID). */
export function agentOf(rec: InstanceRecord | undefined): string | undefined {
  if (!rec) return undefined;
  if (rec.handle?.agent) return rec.handle.agent;
  return isSessionId(rec.id) ? 'claude' : undefined;
}

/** The backend's own conversation id: Claude Code uses the instance id, Codex the thread id it picked. */
export function sessionOf(rec: InstanceRecord | undefined): string | undefined {
  const agent = agentOf(rec);
  if (agent === 'claude') return rec!.id;
  if (agent === 'codex') {
    const s = rec!.handle?.session;
    return s && s !== rec!.id ? s : undefined;
  }
  return undefined;
}

/** Backends with an interactive client that can open an instance's conversation. */
export const CONVERSATION_AGENTS = ['claude', 'codex'];

/** The first of `names` in a PATH folder. */
function onPath(env: NodeJS.ProcessEnv, names: string[]): string | undefined {
  const pathVar = Object.entries(env).find(([k]) => k.toUpperCase() === 'PATH')?.[1] ?? '';
  for (const dir of pathVar.split(path.delimiter).filter(Boolean)) {
    for (const n of names) {
      const p = path.join(dir, n);
      if (fs.existsSync(p)) return p;
    }
  }
  return undefined;
}

function listDir(dir: string): string[] {
  try {
    return fs.readdirSync(dir);
  } catch {
    return [];
  }
}

/** The Codex CLI: $AB_CODEX_EXE, `codex` on PATH, else the CLI bundled with the newest Codex VS Code extension. */
export function findCodex(env: NodeJS.ProcessEnv = process.env, home = os.homedir(), win = process.platform === 'win32'): string | undefined {
  if (env.AB_CODEX_EXE) return env.AB_CODEX_EXE;
  const found = onPath(env, win ? ['codex.exe', 'codex.cmd'] : ['codex']);
  if (found) return found;
  const ext = path.join(home, '.vscode', 'extensions');
  let best: { ver: number[]; p: string } | undefined;
  let dirs: string[] = [];
  try {
    dirs = fs.readdirSync(ext);
  } catch {
    /* no extensions folder */
  }
  for (const d of dirs) {
    const m = /^openai\.chatgpt-(\d+(?:\.\d+)*)/.exec(d);
    if (!m) continue;
    let plats: string[] = [];
    try {
      plats = fs.readdirSync(path.join(ext, d, 'bin'));
    } catch {
      continue;
    }
    for (const plat of plats) {
      const p = path.join(ext, d, 'bin', plat, win ? 'codex.exe' : 'codex');
      if (!fs.existsSync(p)) continue;
      const ver = m[1].split('.').map(Number);
      if (!best || compareVersions(ver, best.ver) > 0) best = { ver, p };
    }
  }
  return best?.p;
}

/** The CLI inside one Claude Code extension folder: resources/native-binaries/<platform>-<arch>/ (on Windows
 * arm64 also win32-x64), then resources/native-binary/ (as runtime_claude.extension_binary looks). */
export function claudeInExtension(dir: string, plat: string = process.platform, arch: string = process.arch): string | undefined {
  const exe = plat === 'win32' ? 'claude.exe' : 'claude';
  const res = path.join(dir, 'resources');
  const tries = [path.join(res, 'native-binaries', `${plat}-${arch}`, exe)];
  if (plat === 'win32' && arch === 'arm64') tries.push(path.join(res, 'native-binaries', 'win32-x64', exe));
  tries.push(path.join(res, 'native-binary', exe));
  return tries.find((p) => fs.existsSync(p));
}

/** The claude.exe of the npm package beside npm's claude.cmd: Node starts no .cmd without a shell. */
function npmNative(shim: string): string | undefined {
  if (!/\.(cmd|bat)$/i.test(shim)) return undefined;
  const exe = path.join(path.dirname(shim), 'node_modules', '@anthropic-ai', 'claude-code', 'bin', 'claude.exe');
  return fs.existsSync(exe) ? exe : undefined;
}

/** The Claude Code CLI, looked up like runtime_claude.find_exe: $AB_CLAUDE_EXE, `claude` on PATH, the newest
 * desktop-bundled CLI (Windows), else the CLI of the Claude Code extension: `extDir` (the installed one), else
 * the newest under ~/.vscode/extensions. */
export function findClaude(env: NodeJS.ProcessEnv = process.env, home = os.homedir(), win = process.platform === 'win32',
                           extDir?: string): string | undefined {
  if (env.AB_CLAUDE_EXE) return env.AB_CLAUDE_EXE;
  const found = onPath(env, win ? ['claude.exe', 'claude.cmd'] : ['claude']);
  if (found) return npmNative(found) ?? found;
  const plat = win ? 'win32' : process.platform === 'win32' ? 'linux' : process.platform;   // `win` false in a test on Windows
  if (win) {
    const base = path.join(env.LOCALAPPDATA || path.join(home, 'AppData', 'Local'), 'Claude-Data');
    let best: { ver: number[]; p: string } | undefined;
    for (const app of listDir(base).filter((d) => d.startsWith('claude_'))) {
      const cc = path.join(base, app, 'claude-code');
      for (const v of listDir(cc)) {
        for (const sub of listDir(path.join(cc, v))) {
          const p = path.join(cc, v, sub, 'claude.exe');
          const ver = v.split(/[^0-9]+/).filter(Boolean).map(Number);
          if (fs.existsSync(p) && (!best || compareVersions(ver, best.ver) > 0)) best = { ver, p };
        }
      }
    }
    if (best) return best.p;
  }
  if (extDir) {
    const p = claudeInExtension(extDir, plat);
    if (p) return p;
  }
  const ext = path.join(home, '.vscode', 'extensions');
  let best: { ver: number[]; p: string } | undefined;
  for (const d of listDir(ext)) {
    const m = /^anthropic\.claude-code-(\d+(?:\.\d+)*)/.exec(d);
    const p = m && claudeInExtension(path.join(ext, d), plat);
    if (!m || !p) continue;
    const ver = m[1].split('.').map(Number);
    if (!best || compareVersions(ver, best.ver) > 0) best = { ver, p };
  }
  return best?.p;
}

function compareVersions(a: number[], b: number[]): number {
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const d = (a[i] ?? 0) - (b[i] ?? 0);
    if (d) return d;
  }
  return 0;
}

/** An adapter's manifest (adapters/<folder>/adapter.json), or null. */
export function manifest(repo: string, folder: string): any {
  return readJson(path.join(repo, 'adapters', folder, 'adapter.json'));
}

export interface KeySpec {
  env?: string[];
  file?: string;
  label?: string;
  url?: string;
}

export function expandHome(p: string, home = os.homedir()): string {
  return p.startsWith('~') ? path.join(home, p.slice(1).replace(/^[\\/]+/, '')) : p;
}

/** Whether an adapter's API key (manifest `api_key`) is set: in one of its variables, or in its key file. */
export function keyStatus(spec: KeySpec, env: NodeJS.ProcessEnv = process.env, home = os.homedir()):
    { present: boolean; source?: string; file?: string } {
  for (const k of spec.env ?? []) {
    if ((env[k] ?? '').trim()) return { present: true, source: k };
  }
  const file = spec.file ? expandHome(spec.file, home) : undefined;
  if (file) {
    try {
      if (fs.readFileSync(file, 'utf-8').trim()) return { present: true, source: file, file };
    } catch {
      /* missing */
    }
  }
  return { present: false, file };
}

/** Write a key file (one line), creating its folder. */
export function writeKey(file: string, key: string): void {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, key.trim() + '\n', { encoding: 'utf-8', mode: 0o600 });
}

export function instances(fam: Family): InstanceRecord[] {
  const reg = readJson(path.join(fam.dir, '_runtime', 'instances.json'));
  const all = reg?.instances ?? {};
  return Object.values(all as Record<string, InstanceRecord>).sort((a, b) => (b.started_t ?? 0) - (a.started_t ?? 0));
}

export function instance(fam: Family, id: string): InstanceRecord | undefined {
  return instances(fam).find((r) => r.id === id);
}

/** Registry states after which no process drives the conversation (brickyard daemon/registry.py TERMINAL). */
export const ENDED = ['stopped', 'failed'];

/** Variables for a terminal that continues an instance's conversation: its board identity (what the daemon
 * gives its turns), so `python -m brickyard inbox` works there, and brickyard importable from `repo`. */
export function boardEnv(fam: Family, rec: InstanceRecord, repo?: string, env: NodeJS.ProcessEnv = process.env):
    Record<string, string> {
  const out: Record<string, string> = { AB_BOARD: path.join(fam.dir, '_board'), AB_INSTANCE: rec.id };
  if (rec.workload) {
    out.AB_WORKLOAD = rec.workload;
    const plan = planDirs(fam).find((d) => workloadOf(d) === rec.workload);
    if (plan) out.AB_PLAN_DIR = plan;
  }
  if (repo) {
    const key = Object.keys(env).find((k) => k.toUpperCase() === 'PYTHONPATH') ?? 'PYTHONPATH';
    out[key] = pythonPath(repo, env[key]);
  }
  return out;
}

/** A brickyard checkout: src/brickyard (the console runs from it) and adapters/ (the backend manifests). */
export function isRepo(dir: string): boolean {
  return fs.existsSync(path.join(dir, 'src', 'brickyard', 'board.py'))
    && fs.existsSync(path.join(dir, 'adapters', 'default_runtime.json'));
}
