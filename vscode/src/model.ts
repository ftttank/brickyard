// Console state (GET /api/state) -> plain tree nodes. No vscode import, so it runs under `node --test`.
import { CONVERSATION_AGENTS, isSessionId } from './files';

export type Translate = (message: string, ...args: Array<string | number>) => string;

export interface TreeNode {
  id: string;
  label: string;
  description?: string;
  tooltip?: string;
  icon?: string;
  /** colour id for the icon (a VS Code theme colour), e.g. 'list.warningForeground' */
  color?: string;
  contextValue?: string;
  children?: TreeNode[];
  /** the raw item, for commands run on the node */
  item?: any;
}

/** Plain-English fallback with {0} placeholders, the same format vscode.l10n.t uses. */
export const plain: Translate = (message, ...args) =>
  message.replace(/\{(\d+)\}/g, (m, i) => (args[Number(i)] !== undefined ? String(args[Number(i)]) : m));

export function oneLine(s: unknown, max = 120): string {
  const t = String(s ?? '').replace(/\s+/g, ' ').trim();
  return t.length > max ? t.slice(0, max - 1) + '…' : t;
}

export function needsYouCount(state: any): number {
  const n = state?.waiting?.count;
  return (typeof n === 'number' ? n : 0) + unroutedCards(state).length;
}

/** Since R9064 an unrouted task is a card in Tasks' Needs you, not a Waiting item. The Needs You view lists it as
 * well; a console from before R9064 has it among its Waiting items already. */
export function unroutedCards(state: any): any[] {
  const listed = new Set((state?.waiting?.items ?? []).filter((i: any) => i?.type === 'unrouted').map((i: any) => i.id));
  const cards: any[] = state?.tasks?.tasks ?? [];
  return cards.filter((c) => c?.unrouted && (c.state === 'open' || c.state === 'claimed') && !listed.has(c.id));
}

function unroutedNode(it: any, t: Translate): TreeNode {
  return {
    id: `waiting:unrouted:${it.id}`, label: oneLine(it.title), item: it, contextValue: 'unrouted', icon: 'milestone',
    description: t('choose a workload'), tooltip: [it.text, it.reason ?? it.route?.reason].filter(Boolean).join('\n\n'),
  };
}

/** Nothing acts on a stop until the daemon is started: it was terminated, its run.lock is free (it died without
 * Terminate), it only ever ran single ticks (`tick`: no run.lock at all, running null), or it has never ticked
 * and Start has not just been used (power is 'running' then and the first tick is on its way). */
export function daemonDown(state: any): boolean {
  const d = state?.sessions?.daemon;
  if (!d || d.terminated || d.running === false) return true;
  if (d.running === null && d.last_tick != null) return true;
  return d.last_tick == null && state?.power?.can_start !== false;
}

export type StartOutcome = 'started' | 'resumed' | 'no-watchdog' | 'resumed-no-watchdog' | 'failed';

/** POST /api/start's reply -> what to tell the user. The console sets `ok` on every reply, so the outcome is
 * in `started` (a daemon was spawned), `running` (a daemon runs afterwards), `resumed` (paused workloads were set
 * to running), `cleared_shutdown` (the shutdown marker was removed) and `watchdog_task` (false: its scheduled
 * task was not registered). 'resumed' = nothing was spawned, but a running daemon now works for the family again. */
export function startOutcome(res: any): StartOutcome {
  const revived = !res?.started && !!res?.running && (!!res?.resumed || !!res?.cleared_shutdown);
  if (!res?.started && !revived) return 'failed';
  if (res.watchdog_task === false) return revived ? 'resumed-no-watchdog' : 'no-watchdog';
  return revived ? 'resumed' : 'started';
}

// ---------------------------------------------------------------- Needs you
export function waitingNodes(state: any, t: Translate = plain): TreeNode[] {
  const items: any[] = state?.waiting?.items ?? [];
  const out: TreeNode[] = [];
  for (const it of items) {
    const id = `waiting:${it.type}:${it.id}`;
    switch (it.type) {
      case 'question': {
        const from = it.from ? t('from {0}', it.from) : '';
        const opts = (it.options ?? []).length;
        out.push({
          id, label: oneLine(it.title), item: it, contextValue: 'question', icon: 'question',
          description: [from, opts ? t('{0} options', opts) : ''].filter(Boolean).join(' · '),
          tooltip: [it.title, it.body].filter(Boolean).join('\n\n'),
        });
        break;
      }
      case 'proposal':
      case 'held': {
        const decided = it.decided ? t('recorded: {0}', it.decided) : '';
        const canDecide = (it.actions ?? []).includes('approve');
        out.push({
          id, label: oneLine(it.title || it.id), item: it, icon: it.type === 'held' ? 'debug-pause' : 'git-pull-request',
          contextValue: canDecide ? 'decidable' : 'decided',
          description: decided || oneLine(it.held || it.reason, 80),
          tooltip: [it.title, it.reason, it.held, it.action].filter(Boolean).join('\n'),
        });
        break;
      }
      case 'unrouted':
        out.push(unroutedNode(it, t));
        break;
      case 'alert': {
        const level = it.level === 'error' ? 'error' : it.level === 'warn' ? 'warning' : 'info';
        out.push({
          id, label: oneLine(it.title), item: it, contextValue: 'alert', icon: level,
          color: level === 'error' ? 'list.errorForeground' : level === 'warning' ? 'list.warningForeground' : undefined,
          description: oneLine(it.reason, 80), tooltip: [it.title, it.reason].filter(Boolean).join('\n'),
        });
        break;
      }
      default:
        out.push({ id, label: oneLine(it.title || it.id), item: it, contextValue: 'other', description: it.type });
    }
  }
  for (const c of unroutedCards(state)) out.push(unroutedNode(c, t));
  return out;
}

/** The workloads an unrouted task can go to. A Waiting item (consoles before R9064) carries `candidates` and
 * `others`; since R9064 an unrouted task is a card in Tasks' Needs you with `route.candidates`, and the
 * other known workloads are the rest. */
export function routeChoices(it: any, state: any): { candidates: string[]; others: string[] } {
  const candidates: string[] = it?.candidates ?? it?.route?.candidates ?? [];
  const known: string[] = state?.workloads?.known ?? [];
  const others: string[] = it?.others ?? known.filter((w) => !candidates.includes(w));
  return { candidates, others };
}

// ---------------------------------------------------------------- Tasks
const BUCKETS: Array<[string, string]> = [['needs_you', 'Needs you'], ['in_progress', 'In progress'], ['done', 'Done']];

function taskIcon(c: any): string {
  if (c.bucket === 'needs_you') return c.unread ? 'mail' : 'bell';
  if (c.stage === 'working') return 'sync';
  if (c.stage === 'waiting') return 'watch';
  if (c.stage === 'queued') return 'clock';
  return c.state === 'cancelled' ? 'circle-slash' : 'pass';
}

function taskDescription(c: any, t: Translate): string {
  const parts: string[] = [];
  if (c.to && c.to !== 'user') parts.push(c.to);
  if (c.unrouted) parts.push(t('choose a workload'));
  if (c.bucket === 'in_progress' && c.stage) parts.push(t(c.stage));
  const cl = c.claim;
  if (cl?.instance_name) parts.push(cl.instance_name);
  if (typeof cl?.context_pct === 'number') parts.push(t('context {0}%', Math.round(cl.context_pct)));
  if (c.unread) parts.push(t('unread'));
  if (c.state === 'cancelled') parts.push(t('cancelled'));
  return parts.join(' · ');
}

export function taskNode(c: any, t: Translate = plain): TreeNode {
  const live = c.state === 'open' || c.state === 'claimed';
  const finished = c.state === 'done' || c.state === 'cancelled';
  return {
    id: `task:${c.id}`,
    label: `${c.id}  ${oneLine(c.title, 100)}`,
    description: taskDescription(c, t),
    tooltip: [c.title, c.result ? t('Result: {0}', oneLine(c.result, 600)) : ''].filter(Boolean).join('\n\n'),
    icon: taskIcon(c),
    contextValue: c.unrouted && live ? 'unrouted' : finished && c.unread ? 'task.unread' : live ? 'task.live' : 'task',
    item: c,
  };
}

export function taskNodes(state: any, t: Translate = plain): TreeNode[] {
  const cards: any[] = state?.tasks?.tasks ?? [];
  const out: TreeNode[] = [];
  for (const [bucket, title] of BUCKETS) {
    const inBucket = cards.filter((c) => c.bucket === bucket);
    const total = state?.tasks?.counts?.[bucket];
    const n = typeof total === 'number' ? total : inBucket.length;
    if (!inBucket.length && !n) continue;
    out.push({
      id: `bucket:${bucket}`, label: t(title), description: String(n), contextValue: 'bucket',
      children: inBucket.map((c) => taskNode(c, t)),
    });
  }
  return out;
}

// ---------------------------------------------------------------- Sessions
function ago(seconds: unknown, t: Translate): string {
  const s = typeof seconds === 'number' ? seconds : NaN;
  if (!isFinite(s)) return '';
  if (s < 90) return t('{0}s ago', Math.round(s));
  if (s < 5400) return t('{0}m ago', Math.round(s / 60));
  return t('{0}h ago', Math.round(s / 3600));
}

function usd(v: unknown): string {
  return typeof v === 'number' ? `$${v.toFixed(2)}` : '';
}

export function daemonNode(state: any, t: Translate = plain): TreeNode {
  const d = state?.sessions?.daemon ?? {};
  // an older console sends `age`; the console page works it out from `last_tick` and the state's `now`
  const age = typeof d.age === 'number' ? d.age
    : typeof state?.now === 'number' && typeof d.last_tick === 'number' ? state.now - d.last_tick : undefined;
  let description: string;
  let icon = 'server-process';
  let color: string | undefined;
  if (!d.has_policy) {
    description = t('no policy.json');
    icon = 'circle-slash';
  } else if (d.terminated) {
    description = t('terminated');
    icon = 'debug-stop';
  } else if (d.last_tick == null) {
    description = t('not started');
    icon = 'circle-outline';
  } else if (d.running === false || d.running === null) {
    // run.lock is free: the daemon ended without Terminate (crash, kill, reboot); none at all: only single ticks ran
    description = `${t('not running')} · ${t('last tick {0}', ago(age, t))}`;
    icon = 'warning';
    color = 'list.warningForeground';
  } else {
    const parts = [d.late ? t('late') : t('running'), t('last tick {0}', ago(age, t))];
    if (typeof d.spent_today === 'number') {
      parts.push(typeof d.usd_per_day === 'number' ? `${usd(d.spent_today)} / ${usd(d.usd_per_day)}` : usd(d.spent_today));
    }
    if (d.turns_in_flight) parts.push(t('{0} turns running', d.turns_in_flight));
    description = parts.join(' · ');
    if (d.late) {
      icon = 'warning';
      color = 'list.warningForeground';
    }
  }
  return { id: 'daemon', label: t('Daemon'), description, icon, color, contextValue: 'daemon', item: d };
}

const AGENT_NAMES: Record<string, string> = {
  claude: 'Claude Code', codex: 'Codex', deepseek: 'DeepSeek', acp: 'ACP',
  gemini: 'Gemini', vertex: 'Vertex',   // removed in R12838: instances recorded before that
};

/** States with a process behind them: registry (starting, active, rotating, stopping) and status files (running,
 * idle, ending). */
const LIVE = ['active', 'running', 'starting', 'idle', 'rotating', 'stopping', 'ending'];

/** `agent`: the backend from the registry handle (files.agentOf); without one, a UUID id means Claude Code. */
export function instanceNode(i: any, workload: string, t: Translate = plain, agent?: string): TreeNode {
  const who = agent ?? (isSessionId(i.id) ? 'claude' : undefined);
  const parts: string[] = [];
  if (who && AGENT_NAMES[who]) parts.push(AGENT_NAMES[who]);
  if (i.state) parts.push(t(i.state));
  if (i.turn?.running || i.busy) parts.push(t('turn running'));
  if (typeof i.context_pct === 'number') parts.push(t('context {0}%', Math.round(i.context_pct)));
  if (typeof i.usd_today === 'number' && i.usd_today > 0) parts.push(t('{0} today', usd(i.usd_today)));
  if (i.port) parts.push(`:${i.port}`);
  // A session the daemon does not run (a status file or a process only) is the user's own: while it is live
  // another window drives it, so it gets no Open Conversation.
  const own = i.source === 'status' || i.source === 'procs';
  const canOpen = !!who && CONVERSATION_AGENTS.includes(who) && !(own && i.live !== false);
  const contextValue = (canOpen ? 'instance.conv' : 'instance') + (i.stoppable ? '.stoppable' : '');
  const live = LIVE.includes(i.state);
  return {
    id: `instance:${i.id}`,
    label: i.name || i.id,
    description: parts.join(' · '),
    tooltip: [i.id, i.note, i.last_error].filter(Boolean).join('\n'),
    icon: i.last_error ? 'error' : live ? 'vm-running' : 'vm-outline',
    contextValue,
    item: { ...i, workload, agent: who },
  };
}

/** `agents`: instance id -> backend, from the daemon's registry (the console state does not carry it). */
export function sessionNodes(state: any, t: Translate = plain, agents: Record<string, string | undefined> = {}): TreeNode[] {
  const out: TreeNode[] = [daemonNode(state, t)];
  for (const w of state?.sessions?.workloads ?? []) {
    const insts: any[] = w.instances ?? [];
    const parts: string[] = [];
    if (w.desired) parts.push(t(w.desired));
    if (typeof w.live === 'number') parts.push(t('{0}/{1} live', w.live, w.max ?? '?'));
    // a count, or (consoles since R2612) the list of card ids
    const count = (v: unknown) => (Array.isArray(v) ? v.length : typeof v === 'number' ? v : 0);
    if (count(w.ready)) parts.push(t('{0} ready', count(w.ready)));
    if (count(w.claimed)) parts.push(t('{0} claimed', count(w.claimed)));
    out.push({
      id: `workload:${w.name}`, label: w.name, description: parts.join(' · '), icon: 'symbol-namespace',
      contextValue: 'workload', item: w,
      children: insts.map((i) => instanceNode(i, w.name, t, agents[i.id])),
    });
  }
  return out;
}
