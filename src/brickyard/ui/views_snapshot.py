"""Console read side, part of ui.views (R3058): the per-request Snapshot every view reads from, the shared
constants and helpers (_clip, instance names), and whether the daemon is down or terminated."""
import os
import re

from ..board import CLAIMABLE, Board, host_tasks, is_user_task
from ..control.common import paths, read_json, now as _now
from ..control.reconcile import DEFAULT_POLICY as CONTROL_DEFAULTS, load_policy as load_control_policy, reconcile
from ..daemon.policy import load_policy as load_daemon_policy
from ..daemon.registry import Registry
from .procs import ownership, read_table

UI_INSTANCE = 'ui'
USER = 'user'
_ID = re.compile(r'\b[RDCPNI]\d+\b')
DAY = 86400


def _clip(s, n=400):
    s = str(s or '')
    return s if len(s) <= n else s[:n - 1] + '…'


class _InstNames:
    """{instance id: name}: the registry's records, then (only for an id not there) the archived ones in
    instances_history.jsonl (R1024c), so an old item still shows who did it."""

    def __init__(self, reg):
        self.reg = reg

    def get(self, inst, default=None):
        r = self.reg.lookup(inst)
        return (r.get('name') if r else None) or default


class Snapshot:
    """Everything read once per request."""

    def __init__(self, family_dir, now=None, runtime=None, proc_table=None):
        self.fdir = os.path.abspath(family_dir)
        self.family = os.path.basename(os.path.normpath(self.fdir))   # = the top workload's name (router fallback)
        self.runtime = runtime
        self._table = proc_table      # a ProcTable to use instead of the OS one (tests, replays)
        self._own = None
        self._actions = None
        self.now = _now() if now is None else float(now)
        self.p = paths(self.fdir)
        self.problems = []
        try:
            self.dpol = load_daemon_policy(self.fdir)
        except Exception as e:   # a broken policy.json must not take the console down
            self.dpol = None
            self.problems.append(f'policy.json: {e}')
        try:
            cpol = load_control_policy(self.fdir, {'max_total': (self.dpol or {}).get('max_total')})
        except Exception as e:
            self.problems.append(f'control.json: {e}')
            cpol = dict(CONTROL_DEFAULTS, max_total=(self.dpol or {}).get('max_total'))
        self.live_doc, self.view, _ = reconcile(self.fdir, self.now, cpol, write=False)
        self.spec = self.view['spec']
        self.items = self.view['items']
        self.events = self.view['events']
        self.statuses = self.view['statuses']
        self.reg = Registry(self.fdir, dry_run=True)
        self.saved = read_json(self.p['proposals'], {}) or {}
        self.human = set(self.view['human'])
        self.known = sorted({w['name'] for w in self.view['workloads']} - self.human)
        self.inst_names = _InstNames(self.reg)
        self.status_by = {s['instance']: s for s in self.statuses}
        self._wait_missing = None
        self._restart = None     # restart_state(), once per snapshot
        self._archived = None    # item id -> its events from the board's cold archive (R1024)
        # R168: indexes built once per snapshot, so per-question lookups do not rescan every item / event
        self._ev_by_id = None    # item id -> its events (board order)
        self._mention_memo = {}  # item id -> the ids it names (mentions)
        self._named_by = None    # item id -> the items that name it (mentions), seq order
        self._result_names = None   # item id -> the items whose result names it, seq order
        self._task_ids = None    # R5289: the user's task ids
        self._hosts = {}         # R5289: item id -> host_tasks
        self._ended = None       # R5289: item id -> its last done / cancel time

    def wait_missing(self, key='missing'):
        """-> {item id: [shas]} from the daemon's _runtime/wait_commits.json: `missing` = restart waits whose
        commit is on no branch of base (R579); `merged` / `unmerged` = on base already / not yet (R747)."""
        if self._wait_missing is None:
            from ..daemon.mergequeue import load_wait_state
            st = load_wait_state(self.fdir)
            self._wait_missing = {k: v for k, v in st.items() if isinstance(v, dict)}
        return self._wait_missing.get(key) or {}

    def table(self):
        """The process table, read once per snapshot (= per request)."""
        if self._table is None:
            self._table = read_table(self.runtime)
        return self._table

    def procs(self):
        """Process ownership (ui/procs.py), computed once per snapshot."""
        if self._own is None:
            self._own = ownership(self, self.table())
        return self._own

    def actions(self):
        """The daemon's action log, read once per snapshot."""
        if self._actions is None:
            self._actions = self.reg.actions()
        return self._actions

    # ------------------------------------------------------------ helpers
    def item_events(self, item_id):
        """The item's events; a compacted item's come back from the board's cold archive (R1024)."""
        if self._ev_by_id is None:
            idx = {}
            for e in self.events:
                idx.setdefault(e.get('id'), []).append(e)
            self._ev_by_id = idx
        evs = list(self._ev_by_id.get(item_id, ()))
        it = self.items.get(item_id) or {}
        if it.get('archived') and (not evs or evs[0]['op'] != 'post'):
            if self._archived is None:
                self._archived = {}
            if item_id not in self._archived:
                self._archived[item_id] = Board(self.p['board']).archived_events(item_id)
            seen = {e['seq'] for e in evs}
            evs = [e for e in self._archived[item_id] if e['seq'] not in seen] + evs
        return evs

    def mentions(self, it):
        """The ids `it` names (refs, after, parent, ids in title/body); memoised per board item (R168)."""
        cached = self.items.get(it['id']) is it
        if cached and it['id'] in self._mention_memo:
            return self._mention_memo[it['id']]
        ids = set(it.get('refs') or []) | set(it.get('after') or [])
        if it.get('parent'):
            ids.add(it['parent'])
        ids |= set(_ID.findall((it.get('title') or '') + '\n' + (it.get('body') or '')))
        ids.discard(it['id'])
        ids = frozenset(ids)
        if cached:
            self._mention_memo[it['id']] = ids
        return ids

    def named_by(self, item_id):
        """R168: the items that name `item_id` (mentions), in seq order -- one pass over the board per snapshot
        instead of one per question."""
        if self._named_by is None:
            idx = {}
            for o in sorted(self.items.values(), key=lambda i: i['seq']):
                for i in self.mentions(o):
                    idx.setdefault(i, []).append(o)
            self._named_by = idx
        return self._named_by.get(item_id, [])

    def result_naming(self, item_id):
        """R168: the items whose result names `item_id`, in seq order (built once per snapshot)."""
        if self._result_names is None:
            idx = {}
            for o in sorted(self.items.values(), key=lambda i: i['seq']):
                for i in set(_ID.findall(o.get('result') or '')) - {o['id']}:
                    idx.setdefault(i, []).append(o)
            self._result_names = idx
        return self._result_names.get(item_id, [])

    def task_ids(self):
        """The ids of the user's tasks (board_text.is_user_task), once per snapshot."""
        if self._task_ids is None:
            self._task_ids = frozenset(i for i, it in self.items.items() if is_user_task(it))
        return self._task_ids

    def hosts(self, it):
        """R5289: board_text.host_tasks for this snapshot (memoised): {user task id: [why]}; {} = the Alerts block (R9064)."""
        if it['id'] not in self._hosts:
            self._hosts[it['id']] = host_tasks(self.items, it, self.human | {USER}, task_ids=self.task_ids())
        return self._hosts[it['id']]

    def ended(self):
        """{item id: time of its last done / cancel} from the board's events, once per snapshot (answer_taken)."""
        if self._ended is None:
            self._ended = {}
            for e in self.events:
                if e['op'] in ('done', 'cancel') and e.get('id'):
                    self._ended[e['id']] = max(self._ended.get(e['id'], 0), e['t'])
        return self._ended

    def is_question(self, it):
        return it['kind'] in CLAIMABLE and it['to'] in self.human and it.get('from') != USER

    def is_unrouted(self, it):
        return it['kind'] == 'request' and it.get('from') == USER and it['to'] in self.human




def daemon_running(snap):
    """R10370-1: a process holds the daemon's run.lock (the same test as the watchdog's). Read once per snapshot."""
    if getattr(snap, '_daemon_running', None) is None:
        from ..daemon.watchdog import lock_held
        snap._daemon_running = lock_held(snap.fdir)
    return snap._daemon_running


def daemon_down(snap):
    """-> None while the daemon's process runs, else why nothing is being started ('never ticked' / not running).
    R10370-1: down = no process holds run.lock; a slow tick is not down (it shows as the current step instead)."""
    if snap.dpol is None:
        return 'no daemon policy here'
    if daemon_running(snap):
        return None
    last = snap.reg.data.get('last_tick')
    if not last:
        return 'the daemon has never ticked'
    return 'the daemon is not running (no process holds its run.lock)'   # no age here: R1236, the page counts


def terminated(snap):
    """R46: the user pressed Terminate (shutdown marker present): a daemon that does not tick is intended, not an
    error, so no 'Daemon down' alert / badge; the power card already says 已终止 and offers Start."""
    from ..daemon import power
    return power.is_shutdown(snap.fdir)

