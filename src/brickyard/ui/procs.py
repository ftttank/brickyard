"""Which session owns which process: the console's ownership view over the OS process table.

Sources, per instance (when a pid shows up twice: registered > status > runtime > discovered):
  registered  `ab proc add` entries in `_status/<wl>/<inst>.procs.json` (an agent's background processes;
              an interactive session has no pid the system knows, so this is how its processes are seen)
  status      a `pid` in the instance's status file (a script workload reporting its own process)
  runtime     the `pid` in the daemon registry's runtime handle (the process of the current turn); for a
              resident instance its supervisor and agent child (same pids across turns, creation-time checked)
  discovered  descendants of a status or runtime pid in the process table (a finished turn's children
              still count while they live, when they were created after that turn started)

An instance has ended when the daemon registry says stopped/failed, else when its status is stale or
`ending`, else (known only from its registrations) when it has no board activity within `stale_after`.
Processes of an ended instance that are still running are *orphaned*: listed under the workload and
raised as an alert. Nothing here stops a process.

R665: a daemon instance counts as ended as soon as its turn's `result` line is written, but the agent
process is still shutting down then (hooks, transcript flush, its MCP servers exiting), and the daemon
does not kill a process that already reported its result. With one task per instance every instance ends
this way, so each one used to flash an orphan alert for a few seconds that then cleared itself. For
`ORPHAN_GRACE` seconds after the registry stopped an instance its leftover processes are *exiting*, not
orphaned (policy `orphan_grace` overrides); still running after that, they are orphans as before.

R936: an orphan is listed under its workload at once, but raised as an alert (the waiting-on-you
popup) only once it has stayed orphaned for `ORPHAN_ALERT_AFTER` seconds (policy `orphan_alert_after`
overrides; 0 = at once): most leftovers exit or are taken over on their own within that time. Orphaned
since = when its owner ended: the registry's `stopped_t` + the grace; a stale status's last report +
`stale_after`; an `ending` status's report; the last board activity + `stale_after`. Unknown = long ago.

R1688: a process registered with `ab proc add --keep` is long-running on purpose (a guard, a monitor): it is
listed per workload under `kept`, never under an instance and never as an orphan, whatever its registering
instance does; the daemon reports it once it is gone (daemon.core.Tick.kept_procs).
"""
import os

from ..daemon.registry import TERMINAL
from ..procs import ProcTable, pid_alive, read_all_procs  # noqa: F401  (pid_alive re-exported)

HOW_RANK = {'registered': 0, 'status': 1, 'runtime': 2, 'discovered': 3}
ORPHAN_GRACE = 120.0
ORPHAN_ALERT_AFTER = 1800.0


def orphan_alert_after(snap):
    v = snap.view['policy'].get('orphan_alert_after')
    return ORPHAN_ALERT_AFTER if v is None else float(v)


def alert_worthy(snap, proc):
    """R936: orphaned long enough to raise an alert (unknown start = long ago)."""
    since = proc.get('orphaned_t')
    return since is None or snap.now - since >= orphan_alert_after(snap)


def read_table(runtime=None):
    """The OS table plus any rows the runtime adapter reports itself (`extra_processes()`, optional:
    processes the local table can't show, e.g. on another host, or a demo's recorded table)."""
    t = ProcTable.read()
    extra = getattr(runtime, 'extra_processes', None)
    if extra is not None:
        try:
            t.merge(extra())
        except Exception:
            pass   # an adapter that can't answer must not take the console down
    return t


def _ago(s):
    s = max(0, int(s))
    if s < 3600:
        return f'{s // 60}m'
    return f'{s // 3600}h{(s % 3600) // 60:02d}m' if s < 86400 else f'{s // 86400}d'


def owner_state(snap, inst, last_board):
    """-> {'ended': bool, 'why': str, 'name': str|None} for the instance that owns some process."""
    r = snap.reg.lookup(inst)    # an archived (long-ended) instance still counts as ended (R1024c)
    if r is not None:
        if r['state'] in TERMINAL:
            why = r['state'] + (f': {r["stop_reason"]}' if r.get('stop_reason') else '')
            if r.get('successor'):
                succ = snap.reg.lookup(r['successor']) or {}
                why = f'rotated to {succ.get("name") or r["successor"]}'
            grace = snap.view['policy'].get('orphan_grace')
            grace = ORPHAN_GRACE if grace is None else float(grace)
            stopped = r.get('stopped_t')
            exiting = stopped is not None and snap.now - stopped < grace
            return {'ended': True, 'why': why, 'name': r.get('name'), 'exiting': exiting,
                    'orphaned_t': None if stopped is None else stopped + grace}
        return {'ended': False, 'why': r['state'], 'name': r.get('name')}
    stale_s = snap.view['policy'].get('stale_after') or 1800
    st = snap.status_by.get(inst)
    if st is not None:
        if st.get('stale'):
            return {'ended': True, 'why': f'its status is stale (last report {_ago(snap.now - st["t"])} ago)',
                    'name': None, 'orphaned_t': st['t'] + stale_s if st.get('t') else None}
        if st.get('state') == 'ending':
            return {'ended': True, 'why': 'it reported ending', 'name': None, 'orphaned_t': st.get('t')}
        return {'ended': False, 'why': st.get('state'), 'name': None}
    t = last_board.get(inst)
    if t is not None and snap.now - t <= stale_s:
        return {'ended': False, 'why': 'active on the board', 'name': None}
    return {'ended': True, 'why': 'no status, no daemon record and no recent board activity', 'name': None,
            'orphaned_t': None if t is None else t + stale_s}


def ownership(snap, table):
    """-> {'by_instance': {inst: [proc]}, 'orphans': {workload: [proc]}, 'kept': {workload: [proc]},
           'owners': {inst: owner},
           'procs_only': {workload: [inst]}, 'table_error': str|None}

    proc = {pid, label, exe, cmd, how, alive, since, ppid, depth, instance, workload}; an instance's list
    is in tree order (each discovered process right after its parent, `depth` = indentation)."""
    me = os.getpid()
    entries = {}   # pid -> proc (the best-ranked claim wins)
    roots = []     # (instance, workload, pid, since): where to look for descendants
    insts = {}     # instance -> workload, every instance that has some process

    def claim(p):
        insts.setdefault(p['instance'], p['workload'])
        old = entries.get(p['pid'])
        if old is None or HOW_RANK[p['how']] < HOW_RANK[old['how']]:
            entries[p['pid']] = p

    def resident(r, h):
        """A resident instance: its supervisor and its agent child live across turns (stable pids), each
        checked against the creation time recorded at start."""
        port = h.get('port')
        for key, label in (('supervisor_pid', f'resident supervisor · 127.0.0.1:{port}'),
                           ('child_pid', 'agent process (resident)')):
            try:
                pid = int(h.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if pid <= 0:
                continue
            ct = h.get(key.replace('_pid', '_ctime'))
            alive = table.alive(pid, ct, h.get(key.replace('_pid', '_exe')))   # R1196: unreadable ctime / other exe = reused
            if not alive and r.get('state') in TERMINAL:
                continue   # ended with its instance: nothing to show
            claim({'pid': pid, 'label': label, 'cmd': None, 'exe': table.exe(pid) if alive else None,
                   'how': 'runtime', 'alive': alive, 'since': ct or h.get('started_t'),
                   'ppid': h.get('supervisor_pid') if key == 'child_pid' else None, 'depth': 0,
                   'instance': r['id'], 'workload': r['workload']})
            if alive:
                roots.append((r['id'], r['workload'], pid, None))

    kept = {}   # R1688: `ab proc add --keep` -> workload -> [proc]; never an instance's, never orphaned
    kept_pids = set()
    for doc in read_all_procs(snap.fdir):
        for e in doc['procs']:
            try:
                pid = int(e['pid'])
            except (KeyError, TypeError, ValueError):
                continue
            if e.get('keep'):
                kept_pids.add(pid)
                kept.setdefault(doc['workload'], []).append({
                    'pid': pid, 'label': e.get('label'), 'cmd': e.get('cmd'), 'exe': table.exe(pid) or e.get('exe'),
                    'how': 'registered', 'alive': table.alive(pid, e.get('ctime'), e.get('exe')),
                    'since': e.get('ctime') or e.get('t'), 'ppid': None, 'depth': 0, 'keep': True,
                    'on_exit': e.get('on_exit') or doc['workload'], 'log': e.get('log'),
                    'instance': doc['instance'], 'workload': doc['workload']})
                continue
            claim({'pid': pid, 'label': e.get('label'), 'cmd': e.get('cmd'), 'exe': table.exe(pid) or e.get('exe'),
                   'how': 'registered', 'alive': table.alive(pid, e.get('ctime'), e.get('exe')),
                   'since': e.get('ctime') or e.get('t'), 'ppid': None, 'depth': 0,
                   'instance': doc['instance'], 'workload': doc['workload']})
    for s in snap.statuses:
        try:
            pid = int(s.get('pid') or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        alive = table.alive(pid, s.get('ctime'), s.get('exe'))
        claim({'pid': pid, 'label': 'own process (status file)', 'cmd': None, 'exe': table.exe(pid), 'how': 'status',
               'alive': alive, 'since': (table.ctime(pid) if alive else None) or s.get('started_t'), 'ppid': None,
               'depth': 0, 'instance': s['instance'], 'workload': s['workload']})
        if alive:
            roots.append((s['instance'], s['workload'], pid, None))
    for r in snap.reg.instances.values():
        h = r.get('handle') or {}
        if h.get('supervisor_pid'):
            resident(r, h)
            continue
        try:
            pid = int(h.get('pid') or 0)
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        turn = r.get('turn') or {}
        started = turn.get('started_t')
        alive = table.alive(pid, h.get('ctime'), h.get('exe'))
        if alive and started is not None:
            ct = table.ctime(pid)
            if ct is None:   # R1196: our own turn process is always readable; an unreadable one reused the pid
                alive = not table.ctimes_readable
            else:
                alive = ct + 60 >= started   # an older process that reuses the pid is not this turn
        if alive:
            claim({'pid': pid, 'label': f'turn {turn.get("n") or "?"} process', 'cmd': None, 'exe': table.exe(pid),
                   'how': 'runtime', 'alive': True, 'since': started, 'ppid': None, 'depth': 0,
                   'instance': r['id'], 'workload': r['workload']})
        roots.append((r['id'], r['workload'], pid, None if alive else started))
    if not table.error:
        claimed = set(entries) | kept_pids | {me}
        for inst, wl, pid, since in roots:
            if since is None and not table.alive(pid):
                continue
            for c, parent, depth in table.descendants(pid, since=since, stop=claimed):
                if c in entries:
                    continue
                insts.setdefault(inst, wl)
                entries[c] = {'pid': c, 'label': None, 'cmd': None, 'exe': table.exe(c), 'how': 'discovered',
                              'alive': True, 'since': table.ctime(c), 'ppid': parent, 'depth': depth,
                              'parent_gone': parent not in table, 'instance': inst, 'workload': wl}
    last_board = {}
    for e in snap.events:
        if e.get('instance'):
            last_board[e['instance']] = max(last_board.get(e['instance'], 0), e['t'])
    owners = {inst: owner_state(snap, inst, last_board) for inst in insts}
    by_inst, orphans = {}, {}
    for p in sorted(entries.values(), key=lambda p: (HOW_RANK[p['how']], p['since'] or 0, p['pid'])):
        o = owners[p['instance']]
        if not o['ended']:
            by_inst.setdefault(p['instance'], []).append(p)
        elif p['alive'] and not o.get('exiting'):
            orphans.setdefault(p['workload'], []).append(dict(p, owner_name=o['name'], why=o['why'],
                                                                orphaned_t=o.get('orphaned_t')))
    procs_only = {}
    for inst, wl in sorted(insts.items()):
        if inst not in snap.reg.instances and inst not in snap.status_by and not owners[inst]['ended']:
            procs_only.setdefault(wl, []).append(inst)
    return {'by_instance': {k: tree(v) for k, v in by_inst.items()},
            'orphans': {k: tree(v) for k, v in orphans.items()},
            'kept': kept,
            'owners': owners, 'procs_only': procs_only, 'table_error': table.error}


def tree(procs):
    """Each process right after its parent; `depth` = nesting below the first listed ancestor."""
    pids = {p['pid'] for p in procs}
    kids = {}
    for p in procs:
        if p['ppid'] in pids:
            kids.setdefault(p['ppid'], []).append(p)
    out = []

    def walk(p, depth):
        out.append(dict(p, depth=depth))
        for k in kids.get(p['pid'], ()):
            walk(k, depth + 1)
    for p in procs:
        if p['ppid'] not in pids:
            walk(p, 0)
    return out
