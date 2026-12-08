"""Status: each instance reports itself to `_status/<workload>/<instance>.json`.

Written by the instance (an adapter hook, a script's main loop, or by hand) with
an atomic replace, so readers never see a torn file. Fields:

  workload, instance, state (running|idle|ending), t, ts,
  state_since   when the instance entered its current state (kept across reports)
  started_t     first report of this instance
  context_pct, note, tokens, cost_usd   optional telemetry

A status older than the policy's `stale_after` is stale: the instance is
presumed gone and does not count as live.
"""
import os

from .common import UsageError, _safe, iso, now as _now, paths, read_json, write_json

STATES = ('running', 'idle', 'ending')
LIVE_STATES = ('running', 'idle')


def status_path(family_dir, workload, instance):
    return os.path.join(paths(family_dir)['status'], _safe(workload), _safe(instance) + '.json')


def write_status(family_dir, workload, instance, state='running', context_pct=None, note=None,
                 tokens=None, cost_usd=None, now=None, refresh_after=None):
    """refresh_after (R10659, the daemon's per-tick report): leave the file alone (no write, mtime kept) when
    everything but the report time would stay the same and the last report is under refresh_after seconds old.
    `t` doubles as the heartbeat (`stale_after`), so an unchanged status is still re-reported that often."""
    if not workload or not instance:
        raise UsageError('status needs a workload and an instance id')
    if state not in STATES:
        raise UsageError(f'state must be one of {"/".join(STATES)}')
    if context_pct is not None:
        context_pct = float(context_pct)
        if not 0 <= context_pct <= 100:
            raise UsageError('context-pct must be 0..100')
    t = _now() if now is None else float(now)
    path = status_path(family_dir, workload, instance)
    prev = read_json(path, {}) or {}
    st = {
        'workload': workload, 'instance': instance, 'state': state, 't': t, 'ts': iso(t),
        'state_since': prev.get('state_since', t) if prev.get('state') == state else t,
        'started_t': prev.get('started_t', t),
    }
    for k, v in (('context_pct', context_pct), ('note', note), ('tokens', tokens), ('cost_usd', cost_usd)):
        if v is not None:
            st[k] = v
        elif k in prev and k != 'note':
            st[k] = prev[k]   # telemetry persists until re-reported; a note is per report
    if refresh_after is not None and isinstance(prev.get('t'), (int, float)) and 0 <= t - prev['t'] < refresh_after:
        same = {k: v for k, v in st.items() if k not in ('t', 'ts')}
        if same == {k: v for k, v in prev.items() if k not in ('t', 'ts')}:
            return prev
    write_json(path, st)
    return st


def read_statuses(family_dir):
    """All status files, sorted by (workload, instance). Unreadable files are skipped."""
    root = paths(family_dir)['status']
    out = []
    if not os.path.isdir(root):
        return out
    for wdir in sorted(os.listdir(root)):
        d = os.path.join(root, wdir)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith('.json') or f.endswith('.procs.json'):
                continue   # <instance>.procs.json = its registered processes (brickyard.procs), not a status
            st = read_json(os.path.join(d, f))
            if not isinstance(st, dict) or 't' not in st:
                continue
            st.setdefault('workload', wdir)
            st.setdefault('instance', f[:-5])
            st.setdefault('state', 'running')
            st.setdefault('state_since', st['t'])
            out.append(st)
    out.sort(key=lambda s: (s['workload'], s['instance']))
    return out


OLD_DIR = '_old'


def retire_statuses(family_dir, older_than, keep=()):
    """R333: move status files last reported before `older_than` into _status/<workload>/_old/, except
    instances in `keep`. read_statuses (every reconcile, every console request) opened one file per instance
    ever started; a status silent that long is stale anyway (the console hides stale ones that hold nothing).
    <instance>.procs.json stays. Moved, not deleted. -> [(workload dir, instance)] moved."""
    keep = {_safe(k) for k in keep if k}
    root = paths(family_dir)['status']
    moved = []
    if not os.path.isdir(root):
        return moved
    for wdir in sorted(os.listdir(root)):
        d = os.path.join(root, wdir)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith('.json') or f.endswith('.procs.json'):
                continue
            st = read_json(os.path.join(d, f))
            if not isinstance(st, dict) or not isinstance(st.get('t'), (int, float)) or st['t'] >= older_than:
                continue
            if f[:-5] in keep or _safe(str(st.get('instance') or '')) in keep:
                continue
            try:
                os.makedirs(os.path.join(d, OLD_DIR), exist_ok=True)
                os.replace(os.path.join(d, f), os.path.join(d, OLD_DIR, f))
                moved.append((wdir, f[:-5]))
            except OSError:
                pass
    return moved


MARK_KEEP_S = 6 * 3600


def mark_keepers(active_records, items):
    """R333/R402: instances whose marks never move: live registry records (not stopped/failed ones the
    registry still lists) and holders of a claimed item."""
    keep = {r['id'] for r in active_records}
    keep |= {i['instance'] for i in items.values() if i.get('state') == 'claimed' and i.get('instance')}
    return keep


def retire_marks(family_dir, board, now, keep, keep_s=MARK_KEEP_S):
    """R333/R402: move alive/ marks and _status/ files silent for keep_s (and not in keep) to their _old/
    folders. Shared by the daemon's daily tick and the console (R402: a family whose daemon is off, e.g. the
    console's home skills-setup, never got cleaned, so every console restart re-read ~2300 files cold).
    Idempotent and race-safe (a file moved by the other side is skipped). -> (alive moved, statuses moved)"""
    older = now - keep_s
    return board.retire_alive(older, keep), retire_statuses(family_dir, older, keep)


def classify(st, now, stale_after):
    """Annotate in place: stale (no report within stale_after) and live (fresh and running/idle)."""
    st['age'] = now - st['t']
    st['stale'] = st['age'] > stale_after
    st['live'] = not st['stale'] and st['state'] in LIVE_STATES
    return st
