"""Runtime registry `<family>/_runtime/instances.json` and action log `<family>/_runtime/actions.jsonl`.

The registry is the daemon's memory across restarts. It is written atomically after every change
that matters for idempotency (in particular *before* a start is launched), so a crash can at worst
leave an instance record without a process, never a process without a record.

    {"version": 1,
     "instances": {"<id>": {
         "id", "workload", "kind" (long), "name", "reason" (start|scale|rotate),
         "proposal", "predecessor", "successor",
         "state": starting|active|rotating|stopping|stopped|failed,
         "handle": {... adapter-owned: pid, session, log paths ...},
         "started_t", "stopped_t", "stop_reason",
         "turn": {"n", "running", "started_t", "ended_t", "kind" (start|wake|rotate|quote)},
         "port", "supervisor_pid", "child_pid"   (resident runtimes: copied from the handle),
         "health_misses"                          (ticks a resident process didn't answer),
         "bg": {"t", "turns", "busy"}   (R7702: turns the agent ran by itself since our last turn ended),
         "status": {"state" (working|background|waiting|idle|ended), "since", "t" (last activity), "detail",
                    "bg", "waiting_on"}   (R8254: worked out only here, instance_status; readers only show it),
         "health_ok_t", "gone": {"last_ok_t", "claims", "idle"}   (R343: last heartbeat; set when found gone),
         "stop_by", "stop_requested_t", "failed_reason", "cleared_t", "cleared_by"   (R343: operator stop / clear),
         "context_pct", "tokens", "cost_usd" (cumulative), "last_error",
         "start_seq" (board seq at start), "rotate_attempts", "status_closed"}},
     "actuated": {"<proposal or action id>": {"t", "action", "instances"}},
     "consumed": {"<held action id>": t}      user approvals already used
     "workloads": {"<wl>": {"seq": n, "count": n}},
     "spend": [{"instance", "turn", "usd", "t", "day"}],
     "plan_usage": {"pct", "t", "account"},   the latest reading; "plan_usage_by": {account or "": reading} (R478)
     "plan_limit": {"since", "until", "error", "instance"}   R1575: a turn hit the limit; no start/turn before until
     "held": {"<key>": {"reason", "since", "summary"}},
     "last_tick": t,
     "archive_day": "YYYY-MM-DD"}         the last day archive() ran

Cold files (R1024c; N = policy board_compact_after, the board snapshot's age too; nothing is ever deleted):
  instances_history.jsonl   one line per ended instance record that left `instances`: ended more than N days
                            ago and nothing live still points at it. Append-only; a crash between the append
                            and the registry save can repeat a line, and lookups take the last line per id.
  actions/YYYY-MM-DD.jsonl  the action log's lines of days older than N days, moved out of actions.jsonl once
                            a day. `actions.jsonl` keeps the last N days. Appends and the move share actions.lock.
"""
import json
import os
from datetime import datetime

from ..control.common import atomic_write, iso, read_json, read_jsonl
from ..lock import FileLock

TERMINAL = ('stopped', 'failed')
SPEND_KEEP_DAYS = 14
DAY_S = 86400
_HISTORY_CACHE = {}   # history path -> ((size, mtime), {id: record}); a console reads it once per file change


def runtime_dir(family_dir):
    return os.path.join(os.path.abspath(family_dir), '_runtime')


def sibling_registries(family_dir):
    """R3143: usd_per_day and max_concurrent_turns are limits over ALL families (R3124=A), not per daemon.
    -> [(family_dir, registry data)] of the other families next to this one: the directories beside it (or
    under AB_FAMILIES_ROOT; 'off' = none) that hold `_runtime/instances.json`. Read-only: every daemon owns
    its own registry and writes it atomically, so a reader sees a whole file. Chosen over one shared counter
    file because the registries already hold the facts (spend lines, running turns) and nothing has to be
    kept in step; the cost is a small race (two daemons starting in the same second can both see a free slot)."""
    root = os.environ.get('AB_FAMILIES_ROOT')
    if root == 'off':
        return []
    me = os.path.normcase(os.path.abspath(family_dir))
    root = os.path.abspath(root) if root else os.path.dirname(me)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for n in names:
        d = os.path.join(root, n)
        if os.path.normcase(os.path.abspath(d)) == me:
            continue
        data = read_json(os.path.join(runtime_dir(d), 'instances.json'), None)
        if isinstance(data, dict):
            out.append((d, data))
    return out


def daemon_running(family_dir):
    """R16142: -> True when a process holds the family's `_runtime/run.lock` (watchdog.lock_held, the same test as
    the watchdog's and the console's "down"). Never by how long ago it last ticked: since R14207 a daemon ticks on
    events, sleeps up to the hourly net when idle and may run one step for many minutes, so no time window tells
    a live daemon from a dead one; the lock does. A stuck one (holding it) is the watchdog's to restart."""
    if not family_dir:
        return False
    from .watchdog import lock_held
    return lock_held(family_dir)


def others_spent_on(others, day):
    """Spend on `day` (YYYY-MM-DD) of the families in `others` (sibling_registries)."""
    return round(sum(float(s.get('usd') or 0) for _, d in others for s in (d.get('spend') or [])
                     if isinstance(s, dict) and s.get('day') == day), 6)


def others_running(others):
    """Turns running now in the families in `others`; a family whose daemon is not running (daemon_running) is
    left out (its records can no longer be trusted to end, so they would hold slots forever)."""
    n = 0
    for fd, d in others:
        if not daemon_running(fd):
            continue
        n += sum(1 for r in (d.get('instances') or {}).values() if isinstance(r, dict)
                 and r.get('state') not in TERMINAL and (r.get('turn') or {}).get('running'))
    return n


BG_RECENT_S = 30 * 60   # R7702: its own last output this long ago and none in flight -> idle again
STATUSES = ('working', 'background', 'waiting', 'idle', 'ended')


def instance_status(rec, now, waiting_on=(), last_t=None):
    """R8254: the one place an instance's status is worked out (the console and `daemon status` only show it):
    -> {state, since, t, detail?, bg?, waiting_on?}, kept as the record's `status` by Tick.note_statuses.
    state, first that fits: ended (stopping / stopped / failed: `detail` says which); working (starting,
    rotating, or a turn of ours runs); background (R7702/R7737: no turn of ours, but it works through its own
    background jobs: one in flight, or its own output under BG_RECENT_S ago); waiting (`waiting_on`: questions it
    asked the user still open, items it parked with `ab wait`); else idle. t = its newest sign of life (`last_t`,
    its own output), since = when this state began (kept from the previous status while the state holds)."""
    st, turn, bg = rec.get('state'), rec.get('turn') or {}, rec.get('bg') or {}
    out = {}
    if st in ('stopping',) + TERMINAL:
        out = {'state': 'ended', 'detail': st}
    elif st in ('starting', 'rotating') or turn.get('running'):
        out = {'state': 'working'} if st == 'active' else {'state': 'working', 'detail': st}
    elif bg.get('t') and (bg.get('busy') or now - bg['t'] < BG_RECENT_S):
        out = {'state': 'background'}
    elif waiting_on:
        out = {'state': 'waiting', 'waiting_on': list(waiting_on)}
    else:
        out = {'state': 'idle'}
    if bg.get('t') and out['state'] != 'ended':
        out['bg'] = {'t': bg['t'], 'turns': int(bg.get('turns') or 0), 'busy': bool(bg.get('busy'))}
    ts = [t for t in (last_t, bg.get('t'), turn.get('started_t'), turn.get('ended_t'),
                      rec.get('stopped_t') if out['state'] == 'ended' else None, rec.get('started_t')) if t]
    out['t'] = max(ts) if ts else None
    prev = rec.get('status') or {}
    out['since'] = prev['since'] if prev.get('state') == out['state'] and prev.get('since') else now
    return out


def day_of(t):
    return datetime.fromtimestamp(t).strftime('%Y-%m-%d')


REGISTRY_LOCK = 'registry.lock'   # R15612: one save()'s read-merge-write of instances.json, nothing longer
WORK_LOCK = 'work.lock'           # R15612: the working half's lock (work_lock), never held by the deciding half
_MISSING = object()


def work_lock(family_dir, timeout):
    """R15612: the lock of the working half of a family (what acts on its instances: starts, turns sent, stops).
    Held for a tick by whichever process runs that half -- the owner executor, or the daemon while no executor
    runs -- and by the console's attach and the operator's stop / clear / cleanup. The daemon's deciding half
    (reconcile, merges, waits, orphan replies ...) never takes it, so the two halves no longer wait for each
    other's whole tick; what they share in the registry is merged at save (Registry.save)."""
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    return FileLock(os.path.join(runtime_dir(family_dir), WORK_LOCK), timeout=timeout)


def _read_text(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return fh.read()
    except OSError:
        return None


def _parse(text):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def merge3(base, ours, theirs):
    """R15612: three-way merge of JSON values (git's merge rule, per dict key at every depth): a key ours left as
    it was in `base` keeps theirs (their change, their delete); a key ours changed or added takes ours (merged
    further when both sides are dicts); a key ours deleted is deleted. Non-dict values are replaced whole."""
    if not (isinstance(ours, dict) and isinstance(theirs, dict)):
        return ours
    if not isinstance(base, dict):
        base = {}
    out = dict(theirs)
    for k in set(base) | set(ours):
        b, o = base.get(k, _MISSING), ours.get(k, _MISSING)
        if o == b:
            continue
        if o is _MISSING:
            out.pop(k, None)
            continue
        t = theirs.get(k, _MISSING)
        out[k] = o if t is _MISSING else merge3(None if b is _MISSING else b, o, t)
    return out


def _empty():
    return {'version': 1, 'instances': {}, 'actuated': {}, 'consumed': {}, 'workloads': {}, 'spend': [],
            'plan_usage': None, 'held': {}, 'last_tick': None}


class Registry:
    def __init__(self, family_dir, dry_run=False):
        self.dir = runtime_dir(family_dir)
        self.path = os.path.join(self.dir, 'instances.json')
        self.log_path = os.path.join(self.dir, 'actions.jsonl')
        self.history_path = os.path.join(self.dir, 'instances_history.jsonl')
        self.actions_dir = os.path.join(self.dir, 'actions')
        self.log_lock = os.path.join(self.dir, 'actions.lock')
        self.dry_run = dry_run
        self.base_text = _read_text(self.path)   # R15612: what this object read, for save()'s three-way merge
        data = _parse(self.base_text)
        self.data = _empty()
        if isinstance(data, dict):
            self.data.update(data)

    # ---------- persistence ----------
    def save(self):
        """R15612: writes only what this object changed since it read the file (or since its last save): under a
        short lock (registry.lock: the read-merge-write, not a whole tick) the file is read again and, when another
        process wrote it meanwhile (the owner executor and the daemon tick side by side, an operator stop), this
        object's changes are merged into that content key by key (merge3; on the same key ours wins). In-memory
        `data` stays this object's view (the records the caller holds are not swapped)."""
        if self.dry_run:
            return
        os.makedirs(self.dir, exist_ok=True)
        ours = json.dumps(self.data, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
        with FileLock(os.path.join(self.dir, REGISTRY_LOCK), timeout=60.0):
            disk = _read_text(self.path)
            if disk == self.base_text or disk is None:
                out = ours
            else:
                theirs = _parse(disk)
                if not isinstance(theirs, dict):     # a torn / foreign file: ours, as before
                    out = ours
                else:
                    base = _parse(self.base_text)
                    merged = merge3(base if isinstance(base, dict) else {}, json.loads(ours), theirs)
                    out = json.dumps(merged, ensure_ascii=False, indent=1, sort_keys=True) + '\n'
            atomic_write(self.path, out)
        self.base_text = ours

    def saved(self):
        """R19938: -> {id: record} as this object last read or saved them (not its unsaved changes)."""
        data = _parse(self.base_text)
        return (data.get('instances') or {}) if isinstance(data, dict) else {}

    def log(self, entry):
        if self.dry_run:
            return
        os.makedirs(self.dir, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n'
        with FileLock(self.log_lock):      # roll_actions rewrites the file under the same lock
            with open(self.log_path, 'a', encoding='utf-8', newline='\n') as fh:
                fh.write(line)

    def actions(self, since_t=None):
        """The action log, oldest first: the hot file (the last archive_after_days days), plus, when `since_t`
        is given, the rolled day files from that day on (e.g. one instance's whole life).
        R15933: each file is parsed once per version (famcount._records: kept by mtime and size for the process), so
        a gate waiting since days ago no longer re-parses every day file since then at each tick (1-4 s a tick on the
        real log). The records are shared with the other readers of the process: callers must not change them."""
        from ..famcount import _records
        hot = _records(self.log_path)
        if since_t is None or (hot and (hot[0].get('t') or 0) <= since_t):
            return list(hot)
        first = day_of(since_t)
        out = []
        for name in self.rolled_days():
            if name[:-len('.jsonl')] >= first:
                out += _records(os.path.join(self.actions_dir, name))
        return out + hot

    def rolled_days(self):
        try:
            return sorted(n for n in os.listdir(self.actions_dir) if n.endswith('.jsonl'))
        except OSError:
            return []

    def roll_actions(self, now, keep_s):
        """Move the action-log lines of days before the day `keep_s` seconds ago to actions/<day>.jsonl
        (appended). -> number of lines moved. Appending to the day file comes first, so a crash repeats lines,
        never loses one."""
        if self.dry_run or not keep_s or not os.path.exists(self.log_path):
            return 0
        keep_from = day_of(now - keep_s)
        with FileLock(self.log_lock):
            with open(self.log_path, encoding='utf-8') as fh:
                lines = fh.readlines()
            keep, old = [], {}
            for raw in lines:
                if not raw.strip():
                    continue
                if not raw.endswith('\n'):
                    raw += '\n'
                try:
                    t = json.loads(raw).get('t')
                except ValueError:
                    t = None
                d = day_of(t) if isinstance(t, (int, float)) else None
                if d is not None and d < keep_from:
                    old.setdefault(d, []).append(raw)
                else:
                    keep.append(raw)
            if not old:
                return 0
            os.makedirs(self.actions_dir, exist_ok=True)
            for d in sorted(old):
                with open(os.path.join(self.actions_dir, d + '.jsonl'), 'a', encoding='utf-8', newline='\n') as fh:
                    fh.writelines(old[d])
            atomic_write(self.log_path, ''.join(keep))
        return sum(len(v) for v in old.values())

    # ---------- instance history ----------
    def history(self):
        """-> {id: record} of the archived instances (instances_history.jsonl; the last line per id wins)."""
        try:
            st = os.stat(self.history_path)
        except OSError:
            return {}
        key = (st.st_size, st.st_mtime_ns)
        hit = _HISTORY_CACHE.get(self.history_path)
        if hit and hit[0] == key:
            return hit[1]
        recs = {r['id']: r for r in read_jsonl(self.history_path) if isinstance(r, dict) and r.get('id')}
        _HISTORY_CACHE[self.history_path] = (key, recs)
        return recs

    def lookup(self, inst):
        """-> the record of `inst`, live or archived, or None."""
        if not inst:
            return None
        return self.instances.get(inst) or self.history().get(inst)

    def archivable(self, rec, cutoff, keep=()):
        """An ended record that may leave `instances`: ended before `cutoff`, not named in `keep` (e.g. it still
        holds a claim), no worktree branch still to land or remove, not mid-merge."""
        if rec['state'] not in TERMINAL or rec['id'] in keep or rec.get('merging'):
            return False
        if (rec.get('stopped_t') or rec.get('started_t') or 0) >= cutoff:
            return False
        if rec.get('worktree') and not rec.get('worktree_released') and not rec.get('worktree_to'):
            return False    # the merge queue may still land or remove it
        return True

    def archive_instances(self, now, keep_s, keep=()):
        """Move records that ended more than `keep_s` seconds ago to instances_history.jsonl. -> the ids moved.
        Records a live one still points at (predecessor, successor, worktree_from/to) stay. The caller saves."""
        if self.dry_run or not keep_s:
            return []
        cutoff = now - keep_s
        live = [r for r in self.instances.values() if r['state'] not in TERMINAL]
        pinned = set(keep)
        for r in live:
            pinned.update(x for x in (r.get('predecessor'), r.get('successor'), r.get('worktree_from'),
                                      r.get('worktree_to')) if x)
        out = [r for r in self.instances.values() if self.archivable(r, cutoff, pinned)]
        if not out:
            return []
        out.sort(key=lambda r: (r.get('stopped_t') or r.get('started_t') or 0, r['id']))
        os.makedirs(self.dir, exist_ok=True)
        with open(self.history_path, 'a', encoding='utf-8', newline='\n') as fh:
            for r in out:
                fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + '\n')
        scan = self.data.get('denial_scan') or {}
        for r in out:
            scan.pop(r['id'], None)
            del self.instances[r['id']]
        return [r['id'] for r in out]

    # ---------- instances ----------
    @property
    def instances(self):
        return self.data['instances']

    def active(self, workload=None):
        """Non-terminal instance records (starting/active/rotating/stopping), oldest first."""
        out = [r for r in self.instances.values() if r['state'] not in TERMINAL
               and (workload is None or r['workload'] == workload)]
        return sorted(out, key=lambda r: (r.get('started_t') or 0, r['id']))

    def wl(self, workload):
        return self.data['workloads'].setdefault(workload, {'seq': 0, 'count': 0})

    # ---------- spend ----------
    def add_spend(self, instance, turn, usd, t):
        if usd is None:
            return
        self.data['spend'].append({'instance': instance, 'turn': turn, 'usd': round(float(usd), 6), 't': t,
                                   'day': day_of(t)})
        cutoff = t - SPEND_KEEP_DAYS * 86400
        self.data['spend'] = [s for s in self.data['spend'] if s['t'] >= cutoff]

    def spent_on(self, day):
        return round(sum(s['usd'] for s in self.data['spend'] if s['day'] == day), 6)

    # ---------- held (waiting on the user) ----------
    def set_held(self, key, reason, summary, now):
        """-> True when this is new or the reason changed (worth logging)."""
        old = self.data['held'].get(key)
        if old and old['reason'] == reason:
            old['seen'] = now
            return False
        self.data['held'][key] = {'reason': reason, 'summary': summary, 'since': (old or {}).get('since', now),
                                  'seen': now}
        return True

    def prune_held(self, seen_keys):
        for k in list(self.data['held']):
            if k not in seen_keys:
                del self.data['held'][k]


ANY_ACCOUNT = object()   # R478: no account filter (the caller looks at the stored hold itself)


def plan_limit_current(pl, now, account=ANY_ACCOUNT):
    """R1575: the stored plan-limit hold if it still holds (its window has not reset yet), else None.
    R478: with `account` (a name, None = the CLI's own login) only a hold that account ran into counts:
    the limit belongs to the account, so the other account is not held by it."""
    if not isinstance(pl, dict) or (pl.get('until') or 0) <= now:
        return None
    if account is not ANY_ACCOUNT and (pl.get('account') or None) != (account or None):
        return None
    return pl


def plan_usage_of(data, account):
    """R478: the raw plan-usage reading of `account` (None = the CLI's own login) in registry `data`: the
    per-account store, else the latest reading when that account made it (readings from before R478 carry
    no account = the CLI's own login)."""
    by = data.get('plan_usage_by')
    pu = by.get(account or '') if isinstance(by, dict) else None
    if pu is None:
        pu = data.get('plan_usage')
        if not isinstance(pu, dict) or (pu.get('account') or None) != (account or None):
            return None
    return pu


def plan_usage_current(pu, now, max_age):
    """The stored plan-usage reading if it still counts, else None: older than `max_age` seconds (this also
    retires readings stored before resetsAt was recorded), or its window has reset (board R142 / R195)."""
    if not isinstance(pu, dict) or pu.get('pct') is None or not pu.get('t'):
        return None
    if max_age is not None and now - pu['t'] > max_age:
        return None
    if pu.get('resets_t') and now >= pu['resets_t']:
        return None
    if isinstance(pu.get('windows'), dict):   # R661: the same two tests for each named window
        pu = dict(pu, windows={k: w for k, w in pu['windows'].items() if _window_counts(w, now, max_age)})
    return pu


def _window_counts(w, now, max_age):
    if not isinstance(w, dict) or w.get('pct') is None:
        return False
    if max_age is not None and now - (w.get('t') or 0) > max_age:
        return False
    return not (w.get('resets_t') and now >= w['resets_t'])


def plan_window_label(name):
    """R661: a short label for a plan-usage window name of the CLI: five_hour -> '5h', seven_day -> 'week'
    (the whole account's weekly limit), seven_day_<x> -> 'week <x>' (a limit of its own inside the week,
    e.g. one model's); any other name as it is."""
    name = str(name)
    if name == 'five_hour':
        return '5h'
    if name == 'seven_day':
        return 'week'
    if name.startswith('seven_day_'):
        return 'week ' + name[len('seven_day_'):].replace('_', ' ')
    return name.replace('_', ' ')


def plan_windows_text(pu):
    """R661: 'label N%' of each window of reading `pu`, shortest window first: [(label, pct)]; [] when the
    reading has no named windows (then only its single `pct` is known)."""
    wins = pu.get('windows') if isinstance(pu, dict) else None
    if not isinstance(wins, dict):
        return []
    order = {'five_hour': 0, 'seven_day': 1}
    return [(plan_window_label(k), wins[k]['pct']) for k in sorted(wins, key=lambda k: (order.get(k, 2), k))]


def merge_plan_windows(prev, windows, now):
    """R661: the named windows to store with a new plan-usage reading: this turn's `windows`
    ({name: {pct, resets_t}}, stamped `now`) over the ones of the account's previous reading `prev` that
    have not reset; a turn often reports only one window (five_hour) and the others would vanish."""
    out = {}
    old = prev.get('windows') if isinstance(prev, dict) else None
    for k, w in (old.items() if isinstance(old, dict) else ()):
        if isinstance(w, dict) and w.get('pct') is not None and w.get('resets_t') and now < w['resets_t']:
            out[k] = w
    for k, w in (windows.items() if isinstance(windows, dict) else ()):
        if isinstance(w, dict) and w.get('pct') is not None:
            out[k] = {'pct': float(w['pct']), 't': now, 'resets_t': w.get('resets_t')}
    return out


def action(now, what, dry_run=False, **kw):
    e = {'t': now, 'ts': iso(now), 'action': what}
    if dry_run:
        e['dry_run'] = True
    e.update({k: v for k, v in kw.items() if v is not None})
    return e
