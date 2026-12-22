"""Operator actions on single daemon instances (board R343): stop one, clear a failed one.

stop   `python -m brickyard.daemon stop <instance|name>` and the console's Stop button. Under the working
       half's lock (registry.work_lock, R15612) the instance goes to `stopping` with who stopped it; the next
       tick does the rest exactly as for a pause (Tick.stopping): the cards it holds go back to the queue (no hand-off turn since R7214) and it
       ends as `stopped`, never `failed`. A turn in flight finishes first. On an instance the daemon
       already marked failed (its process was ended by hand) it records the stop: failed -> stopped, by whom,
       keeping the daemon's reason in `failed_reason`; refused when it ended holding claims.
clear  the console's Clear button on a failed session: it leaves the Sessions column and the alerts (the
       record and actions.jsonl keep everything; `cleared_t` / `cleared_by` say who and when). On a failed start
       (`start failed: …`) it is that start's retry (R18798): its proposal's `actuated` record and its workload's
       start pause (R18795) go, and the daemon and the owner executor are woken.
cleanup_worktree  the console's Cleanup button on a Leftover worktrees row (R10291): removes the kept worktree
       and its branch.

Each writes one actions.jsonl entry (`stop_requested` with by=, `cleared`, `worktree` with by=).
"""
from ..control.common import ControlError, UsageError, iso, now as _now
from ..lock import LockTimeout
from .registry import TERMINAL, Registry, action, runtime_dir, work_lock


class Busy(ControlError):
    code = 3


class Conflict(ControlError):
    code = 3


def find(reg, target):
    """-> the instance record named by an id, an id prefix (4+ chars), a full name (`wl/wl#8`) or a name tail
    (`wl#8`, `#8`). Raises ControlError (not found) / UsageError (ambiguous)."""
    t = (target or '').strip()
    if not t:
        raise UsageError('which instance? give its id, an id prefix or its name (e.g. skills-setup#8)')
    recs = list(reg.instances.values())
    if t in reg.instances:
        return reg.instances[t]
    hits = [r for r in recs if (r.get('name') or '') == t]
    if not hits:
        hits = [r for r in recs if (r.get('name') or '').endswith('/' + t) or (t.startswith('#') and
                                                                                (r.get('name') or '').endswith(t))]
    if not hits and len(t) >= 4:
        hits = [r for r in recs if r['id'].startswith(t)]
    if not hits:
        raise ControlError(f'no instance {t!r} in the daemon registry (see `status`)')
    if len(hits) > 1:
        live = [r for r in hits if r['state'] not in TERMINAL]
        if len(live) == 1:
            return live[0]
        raise UsageError(f'{t!r} matches {len(hits)} instances: ' + ', '.join(f'{r.get("name")} {r["id"]}' for r in hits))
    return hits[0]


def _locked(fdir, lock_timeout):
    try:
        # R15612: the working half's lock (the owner executor's tick, or the daemon's while no executor runs)
        lock = work_lock(fdir, lock_timeout)
        lock.__enter__()
    except LockTimeout:
        raise Busy('the daemon is in the middle of a tick; try again in a moment') from None
    return lock


def stop(fdir, target, by='user', why=None, now=None, lock_timeout=10.0):
    """Ask the daemon to stop one instance. -> {'instance', 'name', 'state', 'message'}."""
    now = _now() if now is None else float(now)
    lock = _locked(fdir, lock_timeout)
    try:
        reg = Registry(fdir)
        rec = find(reg, target)
        name = rec.get('name') or rec['id']
        if rec['state'] == 'failed':
            # it already ended (e.g. its process was stopped by hand, and the daemon saw it gone): the person who
            # stopped it says so, and it is recorded as stopped. Not when it ended holding work.
            held = (rec.get('gone') or {}).get('claims')
            if held:
                raise Conflict(f'{name} failed while holding {", ".join(held)}; that was not a clean stop '
                               '(Clear it instead once the claims are handled)')
            old = rec.get('stop_reason') or rec.get('last_error') or 'failed'
            reason = f'stopped by {by}' + (f': {why}' if why else '') + f' ({iso(now)}; the daemon had recorded: {old})'
            rec.update(state='stopped', stop_reason=reason, stop_by=by, failed_reason=old)
            reg.log(action(now, 'stop', workload=rec['workload'], instance=rec['id'], by=by, reason=reason))
            reg.save()
            return {'instance': rec['id'], 'name': name, 'state': 'stopped',
                    'message': f'{name}: recorded as stopped by {by} (was failed: {old})'}
        if rec['state'] in TERMINAL:
            raise Conflict(f'{name} is already {rec["state"]}')
        if rec['state'] == 'stopping':
            return {'instance': rec['id'], 'name': name, 'state': 'stopping', 'already': True,
                    'message': f'{name} is already stopping ({rec.get("stop_reason")})'}
        reason = f'stopped by {by}' + (f': {why}' if why else '') + f' ({iso(now)})'
        rec.update(state='stopping', stop_reason=reason, stop_by=by, stop_requested_t=now)
        reg.log(action(now, 'stop_requested', workload=rec['workload'], instance=rec['id'], by=by, reason=reason))
        reg.save()
        busy = (rec.get('turn') or {}).get('running')
        return {'instance': rec['id'], 'name': name, 'state': 'stopping',
                'message': f'{name}: stopping. At the next tick the daemon '
                           + ('lets the turn in flight finish, then ' if busy else '')
                           + 'puts the cards it holds back in the queue and ends it; it is recorded as stopped'}
    finally:
        lock.__exit__(None, None, None)


def clear(fdir, target, by='user', now=None, lock_timeout=10.0):
    """Hide a failed instance from the Sessions column and the alerts; its record and log stay. R18798: on a failed
    start it is also that start's retry (_retry_start)."""
    now = _now() if now is None else float(now)
    lock = _locked(fdir, lock_timeout)
    retry = ''
    try:
        reg = Registry(fdir)
        rec = find(reg, target)
        name = rec.get('name') or rec['id']
        if rec['state'] != 'failed':
            raise Conflict(f'{name} is {rec["state"]}; only failed sessions are cleared')
        retry = _retry_start(reg, rec, by, now)
        if rec.get('cleared_t'):
            if retry:
                reg.save()
            return {'instance': rec['id'], 'name': name, 'already': True,
                    'message': f'{name} was already cleared' + (f'; {retry}' if retry else '')}
        rec.update(cleared_t=now, cleared_by=by)
        reg.log(action(now, 'cleared', workload=rec['workload'], instance=rec['id'], by=by,
                       reason=f'failed session cleared by {by} (was: {rec.get("stop_reason") or "?"})'))
        reg.save()
        return {'instance': rec['id'], 'name': name, 'message': f'{name}: cleared' + (f'; {retry}' if retry else '')}
    finally:
        lock.__exit__(None, None, None)
        if retry:   # R18798: the daemon and the owner executor tick now, not at their next event
            from .. import wakeup
            wakeup.ring(runtime_dir(fdir))


def _retry_start(reg, rec, by, now):
    """R18798: Clear on an instance whose launch failed (`start failed: …`) is the retry of that start: its proposal's
    `actuated` record goes (core_starts.recheck skipped it: `its start launched nothing`, until the proposal left the
    list) and so does its workload's start pause (R18795, core_starts.pause_starts). Each logs one `cleared`. -> what
    was retried (for the message), or ''."""
    if not (rec.get('stop_reason') or '').startswith('start failed:'):
        return ''
    wl, pid, done = rec['workload'], rec.get('proposal'), []
    if pid and pid in reg.data.get('actuated', {}):
        reg.data['actuated'].pop(pid)
        reg.log(action(now, 'cleared', id=pid, workload=wl, by=by,
                       reason=f'retry: {by} cleared the failed start {rec.get("name") or rec["id"]}'))
        done.append(pid)
    if wl in (reg.data.get('start_paused') or {}):
        sp = reg.data['start_paused'].pop(wl)
        (reg.data.get('start_resumed') or {}).pop(wl, None)
        reg.log(action(now, 'cleared', workload=wl, by=by,
                       reason=f'retry: {by} lifted the start pause ({sp.get("err")})'[:300]))
        done.append(f'{wl} start pause')
    return f'retrying the start ({", ".join(done)})' if done else ''


def cleanup_worktree(fdir, target, by='user', now=None, lock_timeout=10.0, run=None):
    """R10291: the console's Cleanup button on a Leftover worktrees row. Removes the worktree the daemon kept
    for an ended instance (uncommitted changes too) and deletes its branch, unmerged commits and all
    (worktrees.discard, the same as answering "discard" on a cancelled task's branch). Only a worktree the
    daemon gave up on: the instance ended, `worktree_released` is False (None = the merge queue may still land
    it) and no successor took it over (`worktree_to`). Logs one `worktree` action with by=."""
    from . import worktrees
    now = _now() if now is None else float(now)
    lock = _locked(fdir, lock_timeout)
    try:
        reg = Registry(fdir)
        rec = find(reg, target)
        name = rec.get('name') or rec['id']
        wt = rec.get('worktree')
        if not isinstance(wt, dict) or not wt.get('path'):
            raise Conflict(f'{name} has no worktree')
        if rec['state'] not in TERMINAL:
            raise Conflict(f'{name} is {rec["state"]}; its worktree is still in use')
        if rec.get('worktree_to'):
            raise Conflict(f'{name} handed its worktree to {rec["worktree_to"]}, which still uses it')
        if rec.get('worktree_released') is True:
            return {'instance': rec['id'], 'name': name, 'already': True,
                    'message': f'{wt["path"]} was already removed'}
        if rec.get('worktree_released') is not False:
            raise Conflict(f'the merge queue may still land {wt.get("branch")}; wait for it')
        removed, msg = worktrees.discard(wt, run=run or worktrees.git)
        if removed:
            rec['worktree_released'] = True
        reg.log(action(now, 'worktree', workload=rec['workload'], instance=rec['id'], by=by,
                       reason=f'cleanup by {by}: {msg}'))
        reg.save()
        if not removed:
            raise Conflict(msg)
        return {'instance': rec['id'], 'name': name, 'message': msg}
    finally:
        lock.__exit__(None, None, None)
