"""Automatic restarts of the console and the daemon (board R397).

Before R397 every merge made both processes "older than their code" (R282 looked at the whole package) and the
daemon asked the user each time: 19 restart requests in 80 minutes (04:22-05:43 on 2026-11-18), all approved.
With policy `auto_restart` (default on) the daemon restarts them itself and leaves a notice; off, it asks as
before. Three rules:

  1. a process is stale only when a file it loaded changed after it started (`modules` in its record,
     daemon/loaded.py): a merge that touched only ui/ restarts only the console;
  2. only once merges settled: no brickyard .py changed for `restart_quiet` (3m), and no instance turn runs
     (unless the first change it waits for is older than `restart_max_defer`, 30m: a busy family must not
     keep the code stale forever; since R773 this cap also ends the quiet wait, which steady merges reset),
     and (daemon only, R826) no merge train runs in it: a train is waited for even past the cap;
  3. once per process and change: a restart that failed is not retried until the code changes again.

R837 (policy `merge_cadence`, default 3m): the merge queue runs on a beat, one train per round at most, and
the time between the end of a train and the start of the next is the restart window: rule 2's quiet wait is
dropped (code changes only when a train merges), a stale process restarts as soon as no turn runs, and the next
train starts only after that restart (Daemon.merges / restart_pending). merge_cadence 0 = the behaviour above.

The console goes first (inside the tick, which waits until the new console reports), the daemon after (between
ticks, by handing run.lock to a successor), so the two never restart at the same time.
"""
import time

from . import loaded


TRAIN_MAX = 3 * 3600    # R826: longest a merge train is waited for (its suite + rerun are each capped at 30m)


def blocking_turns(rt, recs):
    """R281: how many running turns a restart of the daemon / console would cut off. With a runtime whose turns
    live outside these processes (`turns_survive_restart`, the resident supervisor: started detached, it owns the
    agent's pipes; the daemon only polls it and its observe step picks a turn that ended meanwhile up on the next
    tick) none: before R281 rule 2 waited for 0 turns anyway, and a family with several instances almost never
    has that, so every merge sat out the whole restart_max_defer (R252: 30 minutes) and then restarted all the
    same."""
    if getattr(rt, 'turns_survive_restart', False):
        return 0
    return sum(1 for r in recs if (r.get('turn') or {}).get('running'))


def hold(pol, now, changed, turns_running, newest=None, merging=None):
    """-> None when a stale process may be restarted now, else why not, as data the console shows (R610):
    {'why': 'quiet', 'changed_t', 'quiet', 'eta'} (merges still landing; eta = newest change + quiet) or
    {'why': 'turns', 'turns', 'eta'} (eta = the restart_max_defer cap, None without one) or
    {'why': 'merge', 'started_t', 'eta': None} (R826: a merge train runs in this process).
    `changed` = [(file, mtime)] of the process (non-empty), `turns_running` = number of turns in flight,
    `merging` = start time of the merge train this process runs, None when none runs (only the daemon runs
    trains). Restarting kills the train's thread mid-suite: minutes of tests lost and the branches redone. A
    train is bounded (test timeouts), so it is waited for past restart_max_defer, up to TRAIN_MAX; the daemon
    starts no new train while this hold is on (Daemon.merges), so back-to-back trains cannot defer forever."""
    newest = loaded.newest_change() if newest is None else newest
    # R837: with merge_cadence on, code changes land once per round (a train's ff merge) and the gap after it is
    # the restart window, so there is nothing to settle: no quiet wait (restart_quiet applies with cadence off).
    quiet = 0 if pol.get('merge_cadence') else (pol.get('restart_quiet') or 0)
    oldest = min(m for _, m in changed)
    cap = pol.get('restart_max_defer')
    # R773: the quiet wait is capped too. Merges landing every 2-3 minutes kept pushing the restart back by
    # restart_quiet each time ("预计 15:53 … 等代码稳定 3m" moving forever); after restart_max_defer it goes ahead.
    if newest and now - newest < quiet and (cap is None or now - oldest < cap):
        latest = None if cap is None else oldest + cap
        return {'why': 'quiet', 'changed_t': newest, 'quiet': quiet,
                'eta': newest + quiet if latest is None else min(newest + quiet, latest), 'latest': latest}
    if turns_running:
        if cap is None or now - oldest < cap:
            return {'why': 'turns', 'turns': turns_running, 'eta': None if cap is None else oldest + cap}
    if merging is not None and now - merging < TRAIN_MAX:
        return {'why': 'merge', 'started_t': merging, 'eta': None}
    return None


def gate(pol, now, changed, turns_running, newest=None, merging=None):
    """-> None when a stale process may be restarted now, else why not (a short reason)."""
    h = hold(pol, now, changed, turns_running, newest=newest, merging=merging)
    if h is None:
        return None
    if h['why'] == 'quiet':
        return f'code changed {now - h["changed_t"]:.0f}s ago (waits {h["quiet"]:.0f}s for merges to settle)'
    if h['why'] == 'merge':
        return f'merge train running for {now - h["started_t"]:.0f}s (waits for its tests)'
    return f'{h["turns"]} turn(s) running'


def describe(proc, rec, changed, run=None):
    """-> (title, body) of the notice the daemon leaves after an automatic restart."""
    files = [f for f, _ in changed]
    commits = loaded.commits_since(rec, files, run=run)
    shown = ', '.join(files[:8]) + (f' (+{len(files) - 8} more)' if len(files) > 8 else '')
    title = f'auto-restarted the {proc}: ' + (commits[0] if len(commits) == 1 else
                                              f'{len(commits)} commits' if commits else shown)
    body = (f'The {proc} (pid {rec.get("pid")}, started {time.strftime("%H:%M", time.localtime(loaded.started(rec) or 0))}) '
            f'loaded code that changed since: {shown}.\n\n'
            + ('Commits:\n' + '\n'.join(f'- {c}' for c in commits) + '\n\n' if commits else '')
            + 'Restarted automatically (policy auto_restart, board R397); nothing to approve. '
              'Set "auto_restart": false in policy.json to be asked instead.')
    return title[:200], body
