// Brickyard for VS Code: the brickyard console in a tab, its tasks / questions / instances in the side bar.
// Everything goes through the console's HTTP API or the brickyard CLI; this extension keeps no board state of
// its own.
import * as path from 'path';
import * as vscode from 'vscode';
import * as claude from './claude';
import { ConsoleClient } from './client';
import { Controller, sleep } from './controller';
import { posix, samePath } from './env';
import * as files from './files';
import * as i18n from './i18n';
import * as model from './model';
import * as models from './models';
import { consoleHtml, isWebUrl } from './page';
import * as proc from './proc';
import * as shared from './shared';

const t = (m: string, ...a: Array<string | number>) => vscode.l10n.t(m, ...a);
const tr: model.Translate = t;

class NodeTree implements vscode.TreeDataProvider<model.TreeNode> {
  private readonly emitter = new vscode.EventEmitter<void>();
  readonly onDidChangeTreeData = this.emitter.event;

  constructor(private readonly build: () => model.TreeNode[]) {}

  refresh() {
    this.emitter.fire();
  }

  getChildren(node?: model.TreeNode): model.TreeNode[] {
    return node ? node.children ?? [] : this.build();
  }

  getTreeItem(n: model.TreeNode): vscode.TreeItem {
    const item = new vscode.TreeItem(n.label, n.children?.length
      ? (n.id.startsWith('bucket:needs_you') || n.id.startsWith('bucket:in_progress') || n.id.startsWith('workload:')
        ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed)
      : vscode.TreeItemCollapsibleState.None);
    item.id = n.id;
    item.description = n.description;
    item.tooltip = n.tooltip ? new vscode.MarkdownString(undefined, true).appendText(n.tooltip) : undefined;
    item.contextValue = n.contextValue;
    if (n.icon) item.iconPath = new vscode.ThemeIcon(n.icon, n.color ? new vscode.ThemeColor(n.color) : undefined);
    if (n.contextValue === 'question') item.command = { command: 'brickyard.answer', title: t('Answer'), arguments: [n] };
    return item;
  }
}

export function activate(ctx: vscode.ExtensionContext) {
  const c = new Controller(ctx);
  ctx.subscriptions.push(c);
  let panel: vscode.WebviewPanel | undefined;

  const waiting = new NodeTree(() => (c.state ? model.waitingNodes(c.state, tr) : []));
  const tasks = new NodeTree(() => (c.state ? model.taskNodes(c.state, tr) : []));
  const agents = () => Object.fromEntries((c.family ? files.instances(c.family) : []).map((r) => [r.id, files.agentOf(r)]));
  const sessions = new NodeTree(() => (c.state ? model.sessionNodes(c.state, tr, agents()) : []));
  const waitingView = vscode.window.createTreeView('brickyard.waiting', { treeDataProvider: waiting });
  const sidebarViews = [
    waitingView,
    vscode.window.createTreeView('brickyard.tasks', { treeDataProvider: tasks }),
    vscode.window.createTreeView('brickyard.sessions', { treeDataProvider: sessions }),
  ];
  ctx.subscriptions.push(...sidebarViews);

  const status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 50);
  status.command = 'brickyard.waiting.focus';
  ctx.subscriptions.push(status);

  c.changed.event(() => {
    waiting.refresh();
    tasks.refresh();
    sessions.refresh();
    const n = c.state ? model.needsYouCount(c.state) : 0;
    waitingView.badge = n ? { value: n, tooltip: t('{0} items need you', n) } : undefined;
    if (c.consoleUp) {
      status.text = `$(checklist) ${n}`;
      status.tooltip = t('Brickyard · {0}: {1} items need you', c.family?.name ?? '', n);
      status.show();
    } else {
      status.hide();
    }
  });

  // ------------------------------------------------------------ helpers
  const fail = (e: unknown) => {
    const msg = String((e as any)?.message ?? e);
    c.log(msg);
    void vscode.window.showErrorMessage(msg);
  };
  const done = (msg: string) => vscode.window.setStatusBarMessage(`$(check) ${msg}`, 4000);

  /** The console client for an action; offers to start the console when none runs. */
  async function client(): Promise<ConsoleClient | undefined> {
    if (!c.family) {
      void vscode.window.showWarningMessage(t('This workspace has no board yet. Run "Brickyard: Set Up Workspace" first.'));
      return undefined;
    }
    const got = await c.ensureConsole(false);
    if (got) return got;
    const start = t('Start Console');
    const pick = await vscode.window.showInformationMessage(t('The Brickyard console is not running.'), start);
    return pick === start ? c.ensureConsole(true) : undefined;
  }

  async function post(p: string, body: Record<string, unknown>, okMsg?: string): Promise<any> {
    const cl = await client();
    if (!cl) return undefined;
    try {
      const res = await cl.post(p, body);
      if (okMsg) done(okMsg);
      await c.refresh();
      return res;
    } catch (e) {
      fail(e);
      return undefined;
    }
  }

  function itemOf(n: any): any {
    return n?.item ?? n;
  }

  // ------------------------------------------------------------ console tab
  /** What the console in the tab posts (page.ts): the joined board's link opens in a tab here, other http(s) links
   *  outside VS Code; copies go to the clipboard. */
  function onConsoleMessage(m: any) {
    if (m?.type === 'brickyard.open' && isWebUrl(m.url)) {
      if (shared.isBoardLink(m.url, joined())) void openSharedBoard();
      else void vscode.env.openExternal(vscode.Uri.parse(m.url, true));
    } else if (m?.type === 'brickyard.copy' && typeof m.text === 'string' && m.text) void vscode.env.clipboard.writeText(m.text);
  }

  // ------------------------------------------------------------ shared board tab (shared.ts)
  let sharedPanel: vscode.WebviewPanel | undefined;
  let sharedServer: shared.SharedBoardServer | undefined;
  const closeShared = () => {
    sharedServer?.close();
    sharedServer = undefined;
  };
  ctx.subscriptions.push({ dispose: closeShared });

  function joined(): shared.Joined | undefined {
    return c.family ? shared.joinedBoard(c.family.dir) : undefined;
  }

  // the names and descriptions of this machine's models (models.ts), for the shared board's model menu: asked
  // once, again after 6 h or on Reload Page
  let cliList: models.CliModel[] | undefined;
  let cliAt = 0;
  let cliLoading: Promise<void> | undefined;
  function loadModels(force = false): Promise<void> {
    if (cliLoading) return cliLoading;
    if (!force && cliList && Date.now() - cliAt < 6 * 3600e3) return Promise.resolve();
    const exe = files.findClaude(process.env, undefined, undefined, claude.extensionPath());
    if (!exe) return Promise.resolve();
    cliLoading = models.cliModels(exe).then((list) => {
      if (list.length) {
        cliList = list;
        cliAt = Date.now();
      }
    }).catch((e) => c.log(t('No model list from the Claude Code CLI: {0}', String(e?.message ?? e))))
      .finally(() => { cliLoading = undefined; });
    return cliLoading;
  }
  // reading /api/state or the model menu never starts the CLI: the list is read when the shared board opens
  const modelMenu = (): models.ModelMenu | undefined => (cliList ? models.menu(cliList) : undefined);
  // the pages' language (i18n.ts): Chinese under a Chinese VS Code until the 中/EN button picks one; both tabs follow
  const PAGE_LANG = 'brickyard.pageLang';
  const pageLang = (): i18n.Lang => {
    const v = ctx.globalState.get<string>(PAGE_LANG);
    return i18n.isLang(v) ? v : vscode.env.language.toLowerCase().startsWith('zh') ? 'zh' : 'en';
  };
  let dict: i18n.Dict | null | undefined;
  const zhDict = (): i18n.Dict | undefined => {
    if (dict === undefined) {
      try {
        dict = i18n.readDict(path.join(ctx.extensionPath, 'i18n', 'zh-cn.json'));
      } catch (e) {
        dict = null;
        c.log(String((e as any)?.message ?? e));
      }
    }
    return dict ?? undefined;
  };
  const langHandlers: shared.PageLang = {
    script: () => {
      const d = zhDict();
      return d ? i18n.i18nScript(d, pageLang()) : undefined;
    },
    setLang: (l) => {
      void ctx.globalState.update(PAGE_LANG, l);
      for (const p of [panel, sharedPanel]) void p?.webview.postMessage({ type: 'brickyard.lang', lang: l });
    },
  };
  // each local server keeps its port (per page address): the page's storage (drafts, theme) belongs to it
  const PORTS = 'brickyard.proxyPorts';
  const portFor = (target: string) => ctx.globalState.get<Record<string, number>>(PORTS)?.[target];
  const keepPort = (target: string, port: number) => {
    const all = ctx.globalState.get<Record<string, number>>(PORTS) ?? {};
    if (all[target] !== port) void ctx.globalState.update(PORTS, { ...all, [target]: port });
  };
  function notJoined() {
    void vscode.window.showWarningMessage(t('This family has not joined a shared board. Use Join in the console first.'));
  }

  /** The shared board page's confirm / prompt / alert, asked here (shared.ts). */
  const onDialog: shared.DialogHandler = async (d) => {
    const [first, ...rest] = d.message.split('\n');
    const detail = rest.join('\n').trim() || undefined;
    if (d.kind === 'prompt') {
      const v = await vscode.window.showInputBox({ prompt: d.message, value: d.value ?? '', ignoreFocusOut: true });
      return v === undefined ? { ok: false } : { ok: true, value: v };
    }
    if (d.kind === 'confirm') {
      const yes = t('OK');
      return { ok: (await vscode.window.showWarningMessage(first, { modal: true, detail }, yes)) === yes };
    }
    await vscode.window.showInformationMessage(first, { modal: true, detail });
    return { ok: true };
  };

  const consoleDir = path.join(ctx.extensionPath, 'out', 'console');
  // Webviews with retained context may keep their iframe alive while hidden.
  // Block upstream reads here as well as suspending timers in the page.
  function watchPanel(p: vscode.WebviewPanel, server: () => shared.SharedBoardServer | undefined) {
    const sync = () => {
      const visible = p.visible && vscode.window.state.focused;
      server()?.setVisible(visible);
      void p.webview.postMessage({ type: 'brickyard.visibility', visible });
    };
    const view = p.onDidChangeViewState(sync);
    const focus = vscode.window.onDidChangeWindowState(sync);
    p.onDidDispose(() => { view.dispose(); focus.dispose(); });
  }

  async function openSharedBoard(reloadModels = false) {
    try {
      const board = joined();
      if (!board) return notJoined();
      if (sharedServer && sharedServer.target !== board.url) closeShared();
      sharedServer ??= new shared.SharedBoardServer(board.url, onDialog,
        { consoleDir, menu: modelMenu, lang: langHandlers, port: portFor(board.url) });
      await sharedServer.start();
      keepPort(board.url, sharedServer.port);
      await Promise.race([loadModels(reloadModels), sleep(8000)]);   // the menu's model names; a slow CLI only delays the tab
      // the token stays in the #fragment: the page reads it, the address handed on carries none
      const [base, frag] = sharedServer.pageUrl(board).split('#');
      const ext = await vscode.env.asExternalUri(vscode.Uri.parse(base));
      const src = `${ext.toString(true)}#${frag}`;
      const origin = `${ext.scheme}://${ext.authority}`;
      if (!sharedPanel) {
        const p = vscode.window.createWebviewPanel('brickyard.sharedBoard', 'Brickyard', vscode.ViewColumn.Active,
          { enableScripts: true, retainContextWhenHidden: true });
        p.iconPath = vscode.Uri.joinPath(ctx.extensionUri, 'media', 'brickyard.svg');
        const sub = p.webview.onDidReceiveMessage(onConsoleMessage);
        p.onDidDispose(() => {
          sub.dispose();
          sharedPanel = undefined;
          closeShared();
        });
        sharedPanel = p;
        watchPanel(p, () => sharedServer);
      }
      sharedServer.setVisible(vscode.window.state.focused);
      sharedPanel.title = t('Shared board · {0}', board.family ?? new URL(board.url).hostname);
      sharedPanel.webview.html = consoleHtml(src, origin);
      sharedPanel.reveal();
    } catch (e) {
      fail(e);
    }
  }

  // this machine's console comes through a local server too (shared.ts, without the dialog shim), for the 中/EN
  // button; without the dictionary it is shown straight from the console
  let consoleServer: shared.SharedBoardServer | undefined;
  const closeConsoleServer = () => {
    consoleServer?.close();
    consoleServer = undefined;
  };
  ctx.subscriptions.push({ dispose: closeConsoleServer });

  async function openConsole() {
    try {
      const cl = await c.ensureConsole(true);
      if (!cl) return;
      // embed=vscode: the console draws its own dialogs (the webview sandbox blocks confirm / prompt / alert)
      let page = cl.url('/', { embed: 'vscode' });
      const target = new URL(cl.base).origin;
      if (consoleServer && consoleServer.target !== target) closeConsoleServer();
      if (zhDict()) {
        consoleServer ??= new shared.SharedBoardServer(target, onDialog, { shim: false, lang: langHandlers, port: portFor(target) });
        await consoleServer.start();
        keepPort(target, consoleServer.port);
        const u = new URL(page);
        page = `http://127.0.0.1:${consoleServer.port}${u.pathname}${u.search}`;
      }
      const ext = await vscode.env.asExternalUri(vscode.Uri.parse(page));
      const src = ext.toString(true);
      const origin = `${ext.scheme}://${ext.authority}`;
      if (!panel) {
        const p = vscode.window.createWebviewPanel('brickyard.console', 'Brickyard', vscode.ViewColumn.Active,
          { enableScripts: true, retainContextWhenHidden: true });
        p.iconPath = vscode.Uri.joinPath(ctx.extensionUri, 'media', 'brickyard.svg');
        const sub = p.webview.onDidReceiveMessage(onConsoleMessage);
        p.onDidDispose(() => {
          sub.dispose();
          panel = undefined;
          closeConsoleServer();
        });
        panel = p;
        watchPanel(p, () => consoleServer);
      }
      consoleServer?.setVisible(vscode.window.state.focused);
      panel.title = `Brickyard · ${c.family?.name ?? ''}`;
      panel.webview.html = consoleHtml(src, origin);
      panel.reveal();
    } catch (e) {
      fail(e);
    }
  }

  // ------------------------------------------------------------ commands
  const reg = (id: string, fn: (...args: any[]) => unknown) =>
    ctx.subscriptions.push(vscode.commands.registerCommand(id, async (...args: any[]) => {
      try {
        await fn(...args);
      } catch (e) {
        fail(e);
      }
    }));

  reg('brickyard.openConsole', openConsole);
  reg('brickyard.openConsoleExternal', async () => {
    const cl = await c.ensureConsole(true);
    if (cl) await vscode.env.openExternal(await vscode.env.asExternalUri(vscode.Uri.parse(cl.url('/'))));
  });
  reg('brickyard.openSharedBoard', () => openSharedBoard());
  reg('brickyard.openSharedBoardExternal', async () => {
    const board = joined();
    if (!board) return notJoined();
    // The remote host may still serve a page that polls once per second. Use
    // the joined family's local member proxy, keeping its token out of the URL.
    const cl = await c.ensureConsole(true);
    if (cl && c.family) {
      const url = cl.url('/', { family: 'shared:' + c.family.name });
      await vscode.env.openExternal(await vscode.env.asExternalUri(vscode.Uri.parse(url, true)));
    }
  });
  reg('brickyard.refresh', async () => {
    await c.discover();
    await c.refresh();
  });
  reg('brickyard.showLog', () => c.out.show());

  // the tab's page loaded again (the panel's html is rebuilt); the shared board also asks for the model names again
  reg('brickyard.reloadPage', async () => {
    const onShared = sharedPanel && (sharedPanel.active || !panel?.active);
    if (onShared) {
      await openSharedBoard(true);
    } else {
      await openConsole();
    }
  });

  reg('brickyard.selectFamily', async () => {
    const pick = await vscode.window.showQuickPick(
      c.families.map((f) => ({ label: f.name, description: f.dir, f })), { placeHolder: t('Family to show') });
    if (pick) {
      c.setFamily(pick.f);
      await c.refresh();
      if (panel) await openConsole();
    }
  });

  reg('brickyard.newTask', async () => {
    const text = await vscode.window.showInputBox({
      title: t('New task for {0}', c.family?.name ?? ''),
      prompt: t('Describe the task. Start with @<workload> to send it to that workload.'),
      ignoreFocusOut: true,
    });
    if (!text?.trim()) return;
    const res = await post('/api/submit', { text });
    if (res?.id) done(res.to && res.to !== 'user' ? t('{0} posted to {1}', res.id, res.to) : t('{0} posted; choose its workload under Needs You', res.id));
  });

  reg('brickyard.answer', async (n?: any) => {
    const it = itemOf(n);
    if (!it?.id) return;
    const opts: any[] = it.options ?? [];
    if (opts.length) {
      type Pick = vscode.QuickPickItem & { key?: string };
      const items: Pick[] = opts.map((o) => ({
        label: o.label || o.key, key: o.key,
        description: o.key === it.recommend ? t('recommended') : undefined, detail: o.desc,
      }));
      items.push({ label: t('Write my own answer…') });
      const rows = Array.isArray(it.rows) ? it.rows.length : 0;
      const title = rows >= 2 ? t('{0} (one pick answers all {1} rows)', it.title, rows) : it.title;
      const pick = await vscode.window.showQuickPick(items, { title, placeHolder: model.oneLine(it.body, 200) });
      if (!pick) return;
      if (pick.key) {
        await post('/api/answer', { id: it.id, option: pick.key, text: '' }, t('Answered {0}', it.id));
        return;
      }
    }
    const text = await vscode.window.showInputBox({
      title: it.title, prompt: model.oneLine(it.body, 300) || undefined, ignoreFocusOut: true,
    });
    if (text?.trim()) await post('/api/answer', { id: it.id, text }, t('Answered {0}', it.id));
  });

  for (const decision of ['approve', 'reject'] as const) {
    reg(`brickyard.${decision}`, async (n?: any) => {
      const it = itemOf(n);
      if (it?.id) await post('/api/decide', { id: it.id, decision }, decision === 'approve' ? t('Approved') : t('Rejected'));
    });
  }

  reg('brickyard.route', async (n?: any) => {
    const it = itemOf(n);
    if (!it?.id) return;
    type Pick = vscode.QuickPickItem & { to?: string; drop?: boolean };
    const { candidates, others } = model.routeChoices(it, c.state);
    const items: Pick[] = candidates.map((w: string) => ({ label: w, to: w }));
    if (others.length) {
      items.push({ label: '', kind: vscode.QuickPickItemKind.Separator });
      items.push(...others.map((w) => ({ label: w, to: w })));
    }
    items.push({ label: '', kind: vscode.QuickPickItemKind.Separator }, { label: t('Drop this task'), drop: true });
    const pick = await vscode.window.showQuickPick(items, { title: it.title, placeHolder: t('Workload for this task') });
    if (pick?.drop) await post('/api/cancel', { id: it.id, reason: '' }, t('Dropped {0}', it.id));
    else if (pick?.to) await post('/api/route', { id: it.id, to: pick.to }, t('{0} sent to {1}', it.id, pick.to));
  });

  reg('brickyard.markRead', async (n?: any) => {
    const it = itemOf(n);
    if (it?.id) await post('/api/read', { id: it.id });
  });

  reg('brickyard.cancelTask', async (n?: any) => {
    const it = itemOf(n);
    if (!it?.id) return;
    const yes = t('Cancel Task');
    if (await vscode.window.showWarningMessage(t('Cancel {0}?', `${it.id} ${model.oneLine(it.title, 80)}`), { modal: true }, yes) === yes) {
      await post('/api/cancel', { id: it.id, reason: '' }, t('Cancelled {0}', it.id));
    }
  });

  reg('brickyard.stopInstance', async (n?: any) => {
    const it = itemOf(n);
    if (!it?.id) return;
    const yes = t('Stop Instance');
    const ok = await vscode.window.showWarningMessage(
      t('Stop {0}?', it.name || it.id), { modal: true,
        detail: t('The daemon lets the current turn finish and asks for a hand-off if the instance holds tasks, then ends it.') }, yes);
    if (ok === yes) await post('/api/stop', { instance: it.id }, t('{0} is stopping', it.name || it.id));
  });

  reg('brickyard.openSession', async (n?: any) => {
    const fam = c.family;
    if (!fam) return;
    let id: string | undefined = itemOf(n)?.id;
    if (!id) {
      const recs = files.instances(fam).filter((r) => files.CONVERSATION_AGENTS.includes(files.agentOf(r) ?? ''));
      if (!recs.length) {
        void vscode.window.showInformationMessage(t('No Claude Code or Codex instance of {0} yet.', fam.name));
        return;
      }
      const pick = await vscode.window.showQuickPick(recs.map((r) => ({
        label: r.name || r.id, description: [files.agentOf(r), r.state, r.workdir].filter(Boolean).join(' · '), id: r.id,
      })), { placeHolder: t('Instance to open') });
      id = pick?.id;
    }
    if (!id) return;
    let rec = files.instance(fam, id);
    const agent = rec ? files.agentOf(rec) : (files.isSessionId(id) ? 'claude' : undefined);
    const name = rec?.name || id;
    if (!agent || !files.CONVERSATION_AGENTS.includes(agent)) {
      void vscode.window.showInformationMessage(
        t('{0} runs on {1}, which has no interactive client. Use Attach in the console to send it a message.',
          name, agent ?? '?'));
      return;
    }
    if (rec && !files.ENDED.includes(rec.state ?? '')) {
      rec = await stopForOpen(fam, rec, name);
      if (!rec) return;
    }
    const workdir = rec?.workdir;
    // the instance's board identity, so `python -m brickyard inbox` works in the terminal
    const env = rec ? files.boardEnv(fam, rec, await c.repo(false)) : undefined;
    if (agent === 'codex') {
      const session = files.sessionOf(rec);
      const exe = files.findCodex();
      if (!session || !exe || !workdir) {
        void vscode.window.showWarningMessage(!exe ? t('The Codex CLI was not found. Install it (npm i -g @openai/codex) or the Codex extension for VS Code.')
          : t('{0} has no Codex thread id yet.', name));
        return;
      }
      claude.openCodexTerminal(exe, workdir, session, name, env);
      return;
    }
    const inWorkspace = !!workdir && (vscode.workspace.workspaceFolders ?? []).some((f) => samePath(f.uri.fsPath, workdir));
    if (inWorkspace && claude.installed()) {
      await claude.openTab(id);
    } else if (workdir) {
      const exe = files.findClaude(process.env, undefined, undefined, claude.extensionPath());
      if (!exe) {
        void vscode.window.showWarningMessage(t('The Claude Code CLI was not found. Install it, or set AB_CLAUDE_EXE to its path.'));
        return;
      }
      claude.openTerminal(exe, workdir, id, name, env);
    } else {
      await claude.openTab(id);
    }
  });

  /** Before an instance's conversation opens here: ask the daemon to stop it (two processes must not drive one
   * conversation) and wait until it has ended. -> the ended record, or undefined (cancelled or not ended yet). */
  async function stopForOpen(fam: files.Family, rec: files.InstanceRecord, name: string): Promise<files.InstanceRecord | undefined> {
    if (!(await client())) return undefined;
    const id = rec.id;
    if (model.daemonDown(c.state)) {
      // only the daemon ends an instance; a stop posted now would wait for a tick that never comes
      const start = t('Start Daemon…');
      const pick = await vscode.window.showWarningMessage(t('{0} is still running in the background.', name), { modal: true,
        detail: t('Two processes must not drive one conversation, and only the daemon can stop {0}. The daemon is not running. Start it, and Brickyard asks it to stop {0} and opens the conversation once it has ended.', name) }, start);
      if (pick !== start || !(await startDaemon(true, false))) return undefined;
    } else {
      const yes = t('Stop and Open');
      const ok = await vscode.window.showWarningMessage(
        t('{0} is still running in the background.', name), { modal: true,
          detail: t('Two processes must not drive one conversation. Brickyard asks the daemon to stop it, waits until it has ended, then opens it here.') }, yes);
      if (ok !== yes) return undefined;
    }
    if (rec.state !== 'stopping' && !(await post('/api/stop', { instance: id }))) return undefined;
    const ended = await vscode.window.withProgress({
      location: vscode.ProgressLocation.Notification, cancellable: true,
      title: t('Waiting for {0} to stop (the daemon acts at its next tick)…', name),
    }, async (_p, token) => {
      const end = Date.now() + 15 * 60 * 1000;
      while (!token.isCancellationRequested && Date.now() < end) {
        const r = files.instance(fam, id);
        if (!r || files.ENDED.includes(r.state ?? '')) return r;
        await sleep(2000);
      }
      return undefined;
    });
    if (ended && files.ENDED.includes(ended.state ?? '')) return ended;
    const now = files.instance(fam, id);
    if (now) {
      void vscode.window.showWarningMessage(t('{0} has not stopped yet ({1}). The daemon ends it at its next tick; run Open Conversation again after that.',
        name, t(now.state ?? '?')));
    }
    return undefined;
  }

  reg('brickyard.chooseBackend', async () => {
    const cl = await client();
    const repo = cl && (await c.repo());
    if (!cl || !repo) return;
    const settings = await cl.get('/api/settings');
    type Pick = vscode.QuickPickItem & { folder?: string; name?: string };
    const items: Pick[] = (settings?.adapters ?? []).map((a: any) => ({
      label: a.name, folder: a.folder, name: a.name,
      description: a.error ? t('bad manifest') : a.selected ? t('current') : undefined,
      detail: a.error || a.description,
    }));
    const pick = await vscode.window.showQuickPick(items, { title: t('Agent backend for {0}', c.family?.name ?? ''),
      placeHolder: t('The daemon starts new instances with the backend picked here') });
    if (!pick?.folder) return;
    const man = files.manifest(repo, pick.folder) ?? {};
    if (man.api_key) {
      const ks = files.keyStatus(man.api_key);
      if (!ks.present && ks.file) {
        const label = man.api_key.label || t('API key');
        const key = await vscode.window.showInputBox({
          title: label, password: true, ignoreFocusOut: true,
          prompt: t('Saved to {0}. Get one at {1}', ks.file, man.api_key.url || ''),
          validateInput: (v) => (v.trim() ? undefined : t('Enter the key, or press Esc to cancel.')),
        });
        if (!key) return;
        files.writeKey(ks.file, key);
      }
    }
    if (man.login) {
      const exe = files.findCodex();
      if (!exe) {
        void vscode.window.showWarningMessage(t('The Codex CLI was not found. Install it (npm i -g @openai/codex) or the Codex extension for VS Code.'));
        return;
      }
      const r = await proc.run(exe, man.login.check);
      if (r.error) {
        fail(t('Could not run {0}: {1}', exe, r.error));
        return;
      }
      if (r.code !== 0 && !process.env.CODEX_API_KEY) {
        const signIn = t('Sign In');
        if (await vscode.window.showWarningMessage(t('Codex is not signed in on this machine.'), signIn) === signIn) {
          claude.runInTerminal(exe, man.login.command, t('Codex sign-in'));
        }
        return;
      }
    }
    const res = await post('/api/adapter', { adapter: pick.folder });
    if (res) {
      void vscode.window.showInformationMessage(t('{0} is now the backend of {1}. New instances use it after the daemon restarts.',
        pick.name ?? pick.folder, c.family?.name ?? ''));
    }
  });

  /** Start Daemon, after a modal. -> true when the daemon runs afterwards. Whether the daemon is down
   * (model.daemonDown: then the console's can_start, which counts a daemon that died as running, is skipped) is
   * read after client() has refreshed the state, unless the caller says so. Paused workloads are resumed only
   * where the console itself offers Start / Resume (can_start); a restart after a crash or for Open Conversation
   * (`resume` false) leaves them paused. */
  async function startDaemon(down?: boolean, resume = true): Promise<boolean> {
    const cl = await client();
    if (!cl) return false;
    const name = c.family?.name ?? '';
    const power = c.state?.power;
    const isDown = down ?? model.daemonDown(c.state);
    resume = resume && power?.can_start !== false;
    if (power && !power.can_start && !isDown) {
      void vscode.window.showInformationMessage(t('The daemon of {0} is already running.', name));
      return false;
    }
    const yes = t('Start Daemon');
    const ok = await vscode.window.showWarningMessage(t('Start the daemon for {0}?', name), {
      modal: true,
      detail: t('It starts agent instances as policy.json allows, and they spend tokens. Start also registers the family\'s watchdog as a Windows scheduled task. Stop it with Pause Family or Terminate Family.')
        + '\n\n' + (resume ? t('Paused workloads are set to running again (committed to task_plan.md).')
          : t('Paused workloads stay paused.')),
    }, yes);
    if (ok !== yes) return false;
    const res = await post('/api/start', resume ? {} : { resume: false });
    if (!res) return false;
    const msg = String(res.message ?? '');
    c.log(msg);
    switch (model.startOutcome(res)) {
      case 'started':
        done(res.resumed ? t('Daemon started; paused workloads resumed') : t('Daemon started'));
        return true;
      case 'resumed':
        done(t('Resumed {0}', name));
        return true;
      case 'no-watchdog':
        void vscode.window.showWarningMessage(t('The daemon started, but its watchdog task was not registered: {0}', msg));
        return true;
      case 'resumed-no-watchdog':
        void vscode.window.showWarningMessage(t('Resumed {0}, but its watchdog task was not registered: {1}', name, msg));
        return true;
      default:
        void vscode.window.showWarningMessage(msg || t('The daemon did not start.'));
        return false;
    }
  }
  // a title-menu command gets the focused tree node as its argument: never pass it on
  reg('brickyard.startDaemon', () => startDaemon());

  reg('brickyard.pauseFamily', async () => {
    if (!(await client())) return;
    const name = c.family?.name ?? '';
    const power = c.state?.power;
    if (power && !power.can_pause) {
      void vscode.window.showInformationMessage(power.state === 'paused' ? t('{0} is already paused.', name)
        : t('The daemon of {0} is not running.', name));
      return;
    }
    const yes = t('Pause');
    const ok = await vscode.window.showWarningMessage(t('Pause {0}?', name), {
      modal: true, detail: t('Every workload is set to paused, and the daemon stops the running instances. Start Daemon resumes them.'),
    }, yes);
    if (ok !== yes) return;
    const res = await post('/api/pause', {});
    if (res) {
      c.log(String(res.message ?? ''));
      void vscode.window.showInformationMessage(String(res.message ?? ''));
    }
  });

  reg('brickyard.terminateFamily', async () => {
    if (!(await client())) return;
    const name = c.family?.name ?? '';
    const power = c.state?.power;
    if (power && !power.can_terminate) {
      void vscode.window.showInformationMessage(t('The daemon of {0} is not running.', name));
      return;
    }
    const yes = t('Terminate');
    const ok = await vscode.window.showWarningMessage(t('Terminate {0}?', name), {
      modal: true, detail: t('The daemon stops and its watchdog task is removed. It stays down until you run Start Daemon.'),
    }, yes);
    if (ok !== yes) return;
    const res = await post('/api/terminate', {});
    if (res) {
      const msg = String(res.message ?? '');
      c.log(msg);
      if (res.watchdog_task === false) void vscode.window.showWarningMessage(msg);
      else void vscode.window.showInformationMessage(msg);
    }
  });

  reg('brickyard.setupWorkspace', async () => {
    const repo = await c.repo();
    if (!repo) return;
    const folders = vscode.workspace.workspaceFolders ?? [];
    if (!folders.length) {
      void vscode.window.showWarningMessage(t('Open a project folder first.'));
      return;
    }
    const wf = folders.length === 1 ? folders[0] : await vscode.window.showWorkspaceFolderPick({ placeHolder: t('Project to set up') });
    if (!wf) return;
    const root = wf.uri.fsPath;
    const defName = path.basename(root).toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'project';
    const name = await vscode.window.showInputBox({
      title: t('Set Up Workspace'), prompt: t('Family name (folder under .planning)'), value: defName, ignoreFocusOut: true,
      validateInput: (v) => (/^[a-z0-9][a-z0-9_-]*$/i.test(v) && !v.includes('--') ? undefined
        : t('Letters, digits, - and _ only, no "--".')),
    });
    if (!name) return;
    const fdir = path.join(root, '.planning', name);
    const rel = posix(path.relative(root, fdir));
    // a new plan (ab plan init), an existing task_plan.md without a board (ab plan adopt), or both there
    const step = files.planStep(fdir);
    if (step === 'none') {
      await c.discover();
      await c.refresh();
      void vscode.window.showInformationMessage(t('{0} has a plan and a board already.', rel));
      return;
    }
    let goal = '';
    if (step === 'init') {
      const g = await vscode.window.showInputBox({
        title: t('Set Up Workspace'), prompt: t('Goal of this family, one sentence (you can edit task_plan.md later)'),
        ignoreFocusOut: true,
      });
      if (g === undefined) return;
      goal = g.trim();
    }
    const lines = [
      t('Writes (no daemon is started):'),
      '• ' + (step === 'init' ? t('{0}: plan and board', rel) : t('{0}: a board for the existing task_plan.md (ab plan adopt)', rel)),
    ];
    const yes = t('Set Up');
    const ok = await vscode.window.showWarningMessage(t('Set up Brickyard in {0}?', wf.name), { modal: true, detail: lines.join('\n') }, yes);
    if (ok !== yes) return;
    const args = ['-m', 'brickyard', 'plan', step, fdir, '--workload', name];
    if (goal) args.push('--goal', goal);
    const r = await c.python(repo, args, root);
    if (r.code !== 0) {
      fail(t('ab plan {0} failed: {1}', step, (r.stderr || r.stdout).trim().slice(0, 300)));
      return;
    }
    await c.discover();
    await c.refresh();
    if (!files.hasBoard(fdir)) {
      fail(t('No board was made in {0}. See the Brickyard log.', fdir));
      return;
    }
    done(t('Brickyard is set up in {0}.', rel));
  });

  // ------------------------------------------------------------ start
  // Aggregate all three trees. Restored views may be visible before the initial discovery finishes.
  let ready = false;
  const syncSidebar = () => {
    if (ready) c.syncSidebar(sidebarViews.some((v) => v.visible), vscode.window.state.focused);
  };
  ctx.subscriptions.push(
    ...sidebarViews.map((view) => view.onDidChangeVisibility(syncSidebar)),
    vscode.window.onDidChangeWindowState(syncSidebar),
    vscode.workspace.onDidChangeWorkspaceFolders(() => void c.discover()),
    vscode.workspace.onDidChangeConfiguration((e) => {
      const changed = (key: string) => e.affectsConfiguration('brickyard.' + key);
      if (changed('familyDir')) void c.discover();
      if (changed('autoRefresh') || changed('refreshSeconds')) c.configurePolling();
    }),
  );
  void (async () => {
    await c.discover();
    if (c.family && c.cfg.get<boolean>('autoStartConsole', false)) {
      try {
        await c.ensureConsole(true, false);
      } catch (e) {
        c.log(String((e as any)?.message ?? e));
      }
    }
    ready = true;
    syncSidebar();
  })();
}

export function deactivate() {
  /* the console and the daemon keep running on their own */
}
