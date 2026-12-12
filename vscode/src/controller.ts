// Which family this window shows, where its console is, and the last state read from it.
import * as cp from 'child_process';
import * as path from 'path';
import * as vscode from 'vscode';
import { ConsoleClient } from './client';
import { cleanEnv } from './env';
import * as files from './files';

const t = (m: string, ...a: Array<string | number>) => vscode.l10n.t(m, ...a);

export interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}

export class Controller implements vscode.Disposable {
  readonly out = vscode.window.createOutputChannel('Brickyard');
  readonly changed = new vscode.EventEmitter<void>();
  families: files.Family[] = [];
  family?: files.Family;
  client?: ConsoleClient;
  state?: any;
  /** R14225: the console's pushed {needs_you, power} for this family (the badge and the status bar). */
  summary?: { needs_you: number | null; power: string | null };
  private unlisten?: () => void;
  private restarting = false;
  private sidebarVisible = false;
  private stale = true;      // a change was told (or none read yet) while the side bar was hidden
  private disposed = false;
  private lastError = '';
  private refreshing?: Promise<void>;

  constructor(private readonly ctx: vscode.ExtensionContext) {}

  get cfg(): vscode.WorkspaceConfiguration {
    return vscode.workspace.getConfiguration('brickyard');
  }

  log(line: string) {
    this.out.appendLine(`[${new Date().toLocaleTimeString()}] ${line}`);
  }

  // ------------------------------------------------------------ families
  private expand(p: string): string {
    const first = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? '';
    return p.replace(/\$\{workspaceFolder\}/g, first);
  }

  async discover(): Promise<void> {
    const found = new Map<string, files.Family>();
    const add = (f: files.Family) => found.set(path.resolve(f.dir).toLowerCase(), f);
    const explicit = this.cfg.get<string>('familyDir', '').trim();
    if (explicit) {
      const dir = path.resolve(this.expand(explicit));
      if (files.hasBoard(dir)) add(files.familyOf(dir));
    } else {
      for (const wf of vscode.workspace.workspaceFolders ?? []) {
        files.familiesIn(path.join(wf.uri.fsPath, '.planning')).forEach(add);
      }
      const uris = await vscode.workspace.findFiles('**/.planning/*/_board/board.jsonl', '**/node_modules/**', 20);
      for (const u of uris) {
        const dir = path.dirname(path.dirname(u.fsPath));
        if (!path.basename(dir).includes('--')) add(files.familyOf(dir));
      }
    }
    if (this.disposed) return;
    this.families = [...found.values()];
    const saved = this.ctx.workspaceState.get<string>('brickyard.family');
    const pick = this.families.find((f) => f.dir === saved) ?? this.families[0];
    this.setFamily(pick);
    void vscode.commands.executeCommand('setContext', 'brickyard.manyFamilies', this.families.length > 1);
  }

  setFamily(fam?: files.Family) {
    const same = fam?.dir === this.family?.dir;
    void vscode.commands.executeCommand('setContext', 'brickyard.hasFamily', !!fam);
    if (same) return;
    this.family = fam;
    this.stopListening();
    this.client = undefined;
    this.state = undefined;
    this.summary = undefined;
    this.stale = true;
    this.refreshing = undefined;
    void vscode.commands.executeCommand('setContext', 'brickyard.consoleUp', false);
    void this.ctx.workspaceState.update('brickyard.family', fam?.dir);
    this.changed.fire();
    void this.attach();
  }

  // ------------------------------------------------------------ console
  get consoleUp(): boolean {
    return !!this.client && this.state !== undefined;
  }

  /** A console that serves this family: its own, or a sibling family's (same .planning folder). */
  async findConsole(allowed = () => true): Promise<ConsoleClient | undefined> {
    const fam = this.family;
    if (!fam) return undefined;
    for (const rec of files.consoleCandidates(fam)) {
      if (!allowed()) break;
      if (!files.pidAlive(rec.pid)) continue;
      const c = new ConsoleClient(`http://127.0.0.1:${rec.port}/`, rec.home.name === fam.name ? undefined : fam.name);
      if (await c.ping()) return c;
    }
    return undefined;
  }

  /** Start a console for this family outside VS Code's process tree (`python -m brickyard.ui --detach`), so a
   * window reload or exit does not end it; then wait for it to write _runtime/console.json and answer. */
  async startConsole(): Promise<ConsoleClient | undefined> {
    const fam = this.family;
    const repo = await this.repo();
    if (!fam || !repo) return undefined;
    const t0 = Date.now() / 1000;
    const port = String(this.cfg.get<number>('consolePort', 0));
    const r = await this.python(repo, ['-m', 'brickyard.ui', '--family-dir', fam.dir, '--port', port, '--detach'], fam.dir);
    if (r.code !== 0) {
      throw new Error(t('The console did not start: {0}', (r.stderr || r.stdout).trim().slice(0, 300)));
    }
    for (let i = 0; i < 40; i++) {
      await sleep(500);
      const rec = files.consoleRecord(fam);
      if (rec && (rec.started_t ?? 0) >= t0 - 2) {
        const c = new ConsoleClient(`http://127.0.0.1:${rec.port}/`);
        if (await c.ping()) return c;
      }
    }
    throw new Error(t('The console was started but did not answer. Its log: {0}', path.join(fam.dir, '_runtime', 'console.log')));
  }

  /** The console client, starting one when `start` and none is running. */
  async ensureConsole(start: boolean, readState = true): Promise<ConsoleClient | undefined> {
    const connected = this.client && await this.client.ping();
    if (!connected) {
      this.stopListening();
      this.client = await this.findConsole();
    }
    if (!this.client && start) {
      this.client = await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Notification, title: t('Starting the Brickyard console…') },
        () => this.startConsole(),
      );
    }
    if (readState && this.client && (!connected || this.state === undefined)) await this.refresh();
    if (this.client && !this.unlisten) this.listen();
    return this.client;
  }

  async refresh(sidebarOnly = false): Promise<void> {
    if (this.refreshing) return this.refreshing;
    const family = this.family;
    const allowed = () => !this.disposed && this.family === family && (!sidebarOnly || this.sidebarVisible);
    const pending = this.doRefresh(allowed).finally(() => {
      if (this.refreshing === pending) this.refreshing = undefined;
    });
    this.refreshing = pending;
    return pending;
  }

  private async doRefresh(allowed: () => boolean): Promise<void> {
    if (!allowed()) return;
    if (!this.family) {
      this.state = undefined;
    } else {
      if (!this.client) {
        const found = await this.findConsole(allowed);
        if (!allowed()) return;
        this.client = found;
      }
      if (this.client) {
        try {
          const state = await this.client.get('/api/state');
          if (!allowed()) return;
          this.state = state;
          this.stale = false;
          this.lastError = '';
          if (!this.unlisten) this.listen();
        } catch (e: any) {
          if (!allowed()) return;
          const msg = String(e?.message ?? e);
          if (msg !== this.lastError) this.log(t('Console not reachable: {0}', msg));
          this.lastError = msg;
          this.stopListening();
          this.client = undefined;
          this.state = undefined;
          this.summary = undefined;
        }
      } else {
        this.state = undefined;
      }
    }
    void vscode.commands.executeCommand('setContext', 'brickyard.consoleUp', this.consoleUp);
    this.changed.fire();
  }

  // ------------------------------------------------------------ told of changes (R14225)
  /** The side bar opened or closed. Opened: read the state if a change was told while it was hidden (or none was
   * read yet), and hold the stream again if it had ended. Nothing is read on a timer. */
  setSidebarVisible(visible: boolean) {
    if (this.disposed) return;
    this.sidebarVisible = visible;
    if (!visible || !this.family) return;
    if (!this.client || !this.unlisten) void this.attach();
    else if (this.stale) void this.refresh(true);
  }

  /** The window got focus again, or the user acted: a stream that ended unexpectedly is opened again. */
  wake() {
    if (!this.disposed && this.family && !this.unlisten) void this.attach();
  }

  /** Find the running console (never start one) and hold its stream; read the state now if the side bar shows. */
  async attach(): Promise<void> {
    const family = this.family;
    if (!family || this.disposed) return;
    if (!this.client) {
      const found = await this.findConsole(() => !this.disposed && this.family === family);
      if (this.disposed || this.family !== family) return;
      this.client = found;
    }
    if (!this.client) {
      void vscode.commands.executeCommand('setContext', 'brickyard.consoleUp', false);
      this.changed.fire();
      return;
    }
    if (!this.unlisten) this.listen();
    if (this.sidebarVisible && this.stale) await this.refresh(true);
  }

  /** GET /api/events: `summary` sets the badge and the status bar; `changed` reads the state while the side bar
   * shows (else it is read on its next opening); `restart` before the console stops for new code. */
  private listen() {
    const cl = this.client;
    if (!cl || this.disposed) return;
    this.stopListening();
    const stop = cl.listen((m) => {
      if (this.client !== cl) return;
      if (m.hello !== undefined) {
        this.restarting = false;
      } else if (m.summary && typeof m.summary === 'object') {
        this.summary = { needs_you: m.summary.needs_you ?? null, power: m.summary.power ?? null };
        this.changed.fire();
      } else if (m.changed) {
        this.stale = true;
        if (this.sidebarVisible) void this.refresh(true);
      } else if (m.restart) {
        this.restarting = true;
      }
    }, (why) => {
      if (this.unlisten !== stop) return;
      this.unlisten = undefined;
      void this.reattach(cl, why);
    });
    this.unlisten = stop;
  }

  /** The stream ended. After `restart`: ask again a few times while the new console comes up (about 30 s).
   * Otherwise once at once (a proxy may close a quiet connection); then the console counts as gone until the
   * side bar opens, the window gets focus or the user acts. */
  private async reattach(cl: ConsoleClient, why: string) {
    const tries = this.restarting ? 10 : 1;
    for (let i = 0; i < tries && !this.disposed && this.client === cl; i++) {
      if (this.restarting) await sleep(3000);
      const found = await this.findConsole(() => !this.disposed);
      if (this.disposed || this.client !== cl) return;
      if (found) {
        this.client = found;
        this.restarting = false;
        this.stale = true;
        this.listen();
        if (this.sidebarVisible) void this.refresh(true);
        return;
      }
    }
    if (this.client !== cl) return;
    this.log(t('Console not reachable: {0}', why));
    this.restarting = false;
    this.client = undefined;
    this.state = undefined;
    this.summary = undefined;
    this.stale = true;
    void vscode.commands.executeCommand('setContext', 'brickyard.consoleUp', false);
    this.changed.fire();
  }

  private stopListening() {
    const stop = this.unlisten;
    this.unlisten = undefined;
    stop?.();
  }

  // ------------------------------------------------------------ python
  /** The brickyard checkout: the setting, else an open workspace folder that is one, else ask once. */
  async repo(ask = true): Promise<string | undefined> {
    const set = this.expand(this.cfg.get<string>('repoPath', '').trim());
    if (set) {
      if (files.isRepo(set)) return set;
      void vscode.window.showErrorMessage(t('brickyard.repoPath does not point at a brickyard checkout: {0}', set));
      return undefined;
    }
    const open = vscode.workspace.workspaceFolders?.map((f) => f.uri.fsPath).find(files.isRepo);
    if (open || !ask) return open;
    const pick = await vscode.window.showOpenDialog({
      canSelectFolders: true, canSelectFiles: false, canSelectMany: false,
      openLabel: t('Use this folder'), title: t('Select the brickyard checkout (the folder with src/brickyard)'),
    });
    const dir = pick?.[0]?.fsPath;
    if (!dir) return undefined;
    if (!files.isRepo(dir)) {
      void vscode.window.showErrorMessage(t('No brickyard checkout in {0}.', dir));
      return undefined;
    }
    await this.cfg.update('repoPath', dir, vscode.ConfigurationTarget.Global);
    return dir;
  }

  pythonExe(): string {
    return this.cfg.get<string>('python', 'python').trim() || 'python';
  }

  python(repo: string, args: string[], cwd?: string, timeoutMs = 120000): Promise<RunResult> {
    const exe = this.pythonExe();
    this.log(`> ${exe} ${args.map((a) => (/\s/.test(a) ? `"${a}"` : a)).join(' ')}`);
    return new Promise((resolve) => {
      cp.execFile(exe, args, { cwd, env: cleanEnv(process.env, repo), windowsHide: true, timeout: timeoutMs,
                               maxBuffer: 16 * 1024 * 1024, encoding: 'utf8' },
        (err, stdout, stderr) => {
          const code = err ? (typeof (err as any).code === 'number' ? (err as any).code : 1) : 0;
          if (stdout.trim()) this.log(stdout.trimEnd());
          if (stderr.trim()) this.log(stderr.trimEnd());
          if (err && typeof (err as any).code !== 'number') this.log(String(err.message));
          resolve({ code, stdout, stderr: stderr || (err && typeof (err as any).code !== 'number' ? err.message : '') });
        });
    });
  }

  dispose() {
    this.disposed = true;
    this.stopListening();
    this.changed.dispose();
    this.out.dispose();
  }
}

export function sleep(ms: number) {
  return new Promise((r) => setTimeout(r, ms));
}
