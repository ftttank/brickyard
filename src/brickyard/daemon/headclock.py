"""R10866 (R10370-3c): the code-HEAD steps of a tick in their own thread.

After R10651 the run loop's tick runs merge_landings, wait_commits and restart_waits only when a code HEAD moved,
a wait on a commit / restart came or went, or (merge_landings) the board changed; but they still ran in the tick,
so dispatch waited for their git work (daemon.out.txt slow-tick lines: 5-50 s each after a merge). In the run loop
(`tick(..., gated=True)`) the tick now hands them to one background thread per family (`kick`) and goes on.

The split (R10370: threads, not processes; only the dispatch tick writes the registry and the board):
  plan_<step>(view)   reads only: the board as read from its file in the thread, a copy of the registry's
                      instance records, git; -> a plan (what to write), never writes.
  apply_<step>(t, p)  the dispatch tick writes it (`Tick.head_apply`, at the start of its next tick). Every board
                      write it makes re-checks the card's state when it lands (Board.append's check, resolve
                      skipping a met wait), so a plan made from an older board does nothing wrong, only nothing.

`tick()` outside the run loop (`daemon tick`, the tests, the console) is not gated: the step methods run plan and
apply one after the other in the tick, as before. A plan finished in the thread bumps `seq`; the run loop wakes on
it (clocks.wake_token vs wake_base: `taken` is the seq the last tick applied)."""
import os
import threading

from .. import wakeup
from .. import board_repair
from ..board import Conflict, merge_tracked
from . import mergequeue

STEPS = ('merge_landings', 'wait_commits', 'restart_waits')     # in Tick.run's order (clocks.STEPS)
INLINE = False          # tests: run the plans in the caller's thread
_LOCK = threading.Lock()
_JOBS = {}              # normcase family dir -> {'thread', 'next', 'out', 'seq', 'taken'}


def _key(fdir):
    return os.path.normcase(os.path.abspath(fdir))


def _job(fdir):
    return _JOBS.setdefault(_key(fdir), {'thread': None, 'next': None, 'out': [], 'seq': 0, 'taken': 0})


def kick(fdir, steps, make_view):
    """Plan `steps` in the family's head thread. `make_view()` -> the read-only tick view (made in the thread, so
    its `now` is when the plan starts). A run already going takes them as its next round. -> True if started."""
    steps = [s for s in STEPS if s in set(steps)]
    if not steps:
        return False
    with _LOCK:
        st = _job(fdir)
        if st['thread'] is not None:
            nxt = st['next'] or {'steps': []}
            st['next'] = {'steps': [s for s in STEPS if s in set(nxt['steps']) | set(steps)], 'make': make_view}
            return False
        job = {'steps': steps, 'make': make_view}
        if INLINE:
            st['thread'] = 'inline'
        else:
            st['thread'] = threading.Thread(target=_work, args=(fdir, job), name='head-clock', daemon=True)
            th = st['thread']
    if INLINE:
        _work(fdir, job)
    else:
        th.start()
    return True


def _work(fdir, job):
    while job:
        out = []
        try:
            view = job['make']()
        except Exception as e:      # never kill the thread: logged by the tick that applies it
            view, out = None, [('head_clock', {'error': repr(e)[:200]})]
        for name in job['steps'] if view is not None else ():
            try:
                out.append((name, PLANS[name](view)))
            except Exception as e:
                out.append((name, {'error': repr(e)[:200]}))
        with _LOCK:
            st = _job(fdir)
            st['out'].extend(out)
            st['seq'] += 1
            job, st['next'] = st['next'], None
            if job is None:
                st['thread'] = None
        wakeup.notify()     # R14207: a plan is ready for the next tick; the run loop sleeps until rung


def take(fdir):
    """-> the plans finished since the last take, oldest first (the dispatch tick applies them)."""
    with _LOCK:
        st = _job(fdir)
        out, st['out'] = st['out'], []
        st['taken'] = st['seq']
        return out


def seq(fdir):
    with _LOCK:
        return _job(fdir)['seq']


def taken(fdir):
    with _LOCK:
        return _job(fdir)['taken']


def busy(fdir):
    with _LOCK:
        return _job(fdir)['thread'] is not None


def join(fdir, timeout=30.0):
    """Tests: wait until the family's head thread is idle. -> True when idle."""
    import time
    end = time.monotonic() + timeout
    while busy(fdir):
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def forget(fdir):
    with _LOCK:
        _JOBS.pop(_key(fdir), None)


def apply(t, name, plan):
    """Write one finished plan in the dispatch tick `t`."""
    if plan.get('error'):
        t.log(f'{name}_error', error=plan['error'])
        return
    APPLIES[name](t, plan)


# ------------------------------------------------------------------ wait_commits (R579, R1963, R9163, R9602)
UNKNOWN_WHY = {
    'nolanded': 'merged, but its merge record has no landed commit (merged before R12137, or its content got into '
                'the base some other way), and the commit the wait names is not on it',
    'landed': 'the commit it landed as is in no repo the daemon knows',
    'commit': 'the commit the wait names is in no repo the daemon knows'}


def plan_wait_commits(t):
    """R12137 (R12122-2..4): where each `restart:*` wait's change stands, for the console, by the card's own record
    and plain git ancestry (loaded.restart_target): 'merged' = its landed commit (or the commit the wait names) is
    on base; 'unmerged' = its branch has not landed yet; 'missing' = a commit outside a worktree still not on base
    WAIT_MISSING_AFTER after the wait; 'unknown' = {id: why} nothing exact can be said (shown as "cannot tell": the
    wait is never met by a guess). Cards whose branch was given up are released by apply (release_dropped_waits).
    Gone: the content trial merge and "commit on no branch -> back to open" (R1963)."""
    from . import loaded
    from .core_lib import WAIT_MISSING_AFTER
    # R16997: a card taken up again after its wait keeps its merge record but waits on nothing (waiting None)
    waits = [it for it in t.board.fold().values()
             if it['state'] == 'claimed' and it.get('waiting') and (it['waiting'].get('commit') or it.get('merge'))
             and any(p.split(' ', 1)[0].startswith('restart:') for p in it['waiting'].get('pending') or ())]
    # tests swap code_repo; R9163: on the run copy, the dev repo the waits' shas come from
    repo = waits and (getattr(t, 'code_repo', None) or loaded.wait_repo(t.family_dir, run=t.git))
    missing, merged, unmerged, unknown = {}, {}, {}, {}     # R747: per item, for the console
    dropped = False
    base = repo and loaded.current_head(repo, t.git)        # a sha: 'HEAD' would mean another commit in a worktree
    for it in (waits if base else ()):
        w = it['waiting']
        kind, shas = loaded.restart_target(it)
        if kind == 'dropped':
            dropped = True
            continue
        if kind is None:
            continue
        on = loaded.commit_loaded(' '.join(shas), {'head': base}, repo=repo, run=t.git,
                                  repos=loaded.card_repos(it)) if shas else None
        if on is None:      # R19678: landed in a repo the processes do not run: on its base there
            on = loaded.other_repo_landed(it, {'head': base}, repo=repo, run=t.git)
        if on is True:
            merged[it['id']] = [s[:12] for s in shas]
        elif kind == 'pending':
            unmerged[it['id']] = [s[:12] for s in shas] or [(it.get('merge') or {}).get('branch') or '?']
        elif kind == 'nolanded' or on is None:
            unknown[it['id']] = UNKNOWN_WHY[kind]
        else:           # 'landed' / 'commit' not on base (yet)
            unmerged[it['id']] = [s[:12] for s in shas]
            if kind == 'commit' and t.now - (w.get('t') or t.now) >= WAIT_MISSING_AFTER:
                missing[it['id']] = shas
    return {'missing': missing, 'merged': merged, 'unmerged': unmerged, 'unknown': unknown, 'dropped': dropped}


def apply_wait_commits(t, p):
    old = mergequeue.load_wait_state(t.family_dir)
    keys = ('missing', 'merged', 'unmerged', 'unknown')
    if [old.get(k) or {} for k in keys] != [p.get(k) or {} for k in keys]:
        mergequeue.save_wait_state(t.family_dir, dict({k: p.get(k) or {} for k in keys}, t=t.now))
        if p['missing'] and (old.get('missing') or {}) != p['missing']:
            t.log('wait_commit_missing', items=p['missing'])
        if p.get('unknown') and (old.get('unknown') or {}) != p['unknown']:
            t.log('wait_commit_unknown', items=p['unknown'])
    if p.get('dropped'):
        ids = t.board.release_dropped_waits()      # re-checks each is still waiting
        if ids:
            t.log('wait_dropped_released', items=ids)


# ------------------------------------------------------------------ restart_waits (R300, R331, R373, R9157)
def _procs():
    from . import console, selfrestart
    return (('daemon', selfrestart.read_record, lambda r: True),
            ('console', console.find_record, console.is_running))   # R60: a sibling's console


def _verdict_key(it):
    """R14002: a verdict is about one card's wait as it stood when planned: its id and what the wait is checked by
    (loaded.restart_target: the commit it names / its branch landed as), and when it was posted (R19678: a commit of
    another repo is judged by that time). A wait re-pointed or posted again before apply has another key, so apply
    finds no verdict for it and it keeps waiting until the next plan."""
    from . import loaded
    kind, shas = loaded.restart_target(it)
    return (it['id'], kind, tuple(shas), (it.get('waiting') or {}).get('t'))


def _judge(t, proc, rec, key, items, base_loaded):
    """-> (start, {verdict key: loaded verdict}) of one process, or None when its start is not known.
    Code on disk no newer than the process: it runs everything merged so far. Otherwise only what was merged before
    it started; a wait naming its commit is checked against that (R331)."""
    from . import loaded
    start = t.now if not t.restart_code_newer[proc](rec) else loaded.started(rec)
    if not start:
        return None
    verdicts = {}
    for it in items.values():
        w = it.get('waiting')
        if w and it['state'] == 'claimed' and key in w['on'] and key not in w['resolved'] \
                and (w.get('commit') or it.get('merge')):
            # R12137: by the commit its branch landed as (merge record), plain ancestry; None: can't tell
            verdicts[_verdict_key(it)] = base_loaded(it, rec)
    return start, verdicts


def _all_loaded(vs):
    """R14811: every process has it -> True; one has not -> False; else None (can't tell)."""
    if any(v is False for v in vs):
        return False
    return True if all(v is True for v in vs) else None


def plan_restart_waits(t):
    """-> {'procs': [(proc, start, {verdict key: loaded verdict})], 'logs'}: for each running daemon / console, the
    moment its code counts from and, for every wait on its restart that names a commit, whether it has it."""
    from . import loaded
    base_loaded = getattr(t, 'card_loaded', loaded.card_loaded)       # tests swap
    items = t.board.fold()
    out, logs = [], []
    for proc, find, running in _procs():
        try:
            rec = find(t.family_dir)
            if not (rec and running(rec)):
                continue
            recs = [rec]
            if proc == 'daemon':
                # R14811: on the owner's machine `restart:daemon` means the daemon and its owner executor (the
                # starting / waking code) both run the commit; while that one restarts nothing is met
                from . import ownerexec
                xrec = ownerexec.read_record(t.family_dir)
                if xrec and ownerexec.running(t.family_dir):
                    if not ownerexec.alive(xrec):
                        continue
                    recs.append(xrec)
            key = f'restart:{proc}'
            judged = [_judge(t, proc, r, key, items, base_loaded) for r in recs]
            if any(j is None for j in judged):
                continue
            start = min(j[0] for j in judged)
            verdicts = {k: _all_loaded([j[1][k] for j in judged]) for k in judged[0][1]}
            out.append((proc, start, verdicts))
        except Exception as e:      # never fail a tick over this
            logs.append(('restart_waits_error', {'proc': proc, 'error': repr(e)[:200]}))
    return {'procs': out, 'logs': logs}


def apply_restart_waits(t, p):
    for what, kw in p['logs']:
        t.log(what, **kw)
    for proc, start, verdicts in p['procs']:
        try:    # a commit the plan did not look at (a wait posted or re-pointed since) waits for the next plan
            n = t.board.resolve_restarts(proc, start, loaded=lambda it, v=verdicts: v.get(_verdict_key(it), False))
            if n:
                t.log('restart_waits_met', proc=proc, n=n)
        except Exception as e:
            t.log('restart_waits_error', proc=proc, error=repr(e)[:200])


# ------------------------------------------------------------------ merge_landings (R8198, R579, R9551, R16438)
def plan_merge_landings(t):
    """-> {'marks': [(kind, item, branch, fix)]}: kind 'merged' / 'failed' (for 'merged', `fix` is the
    commit base holds for it, or None: R12135). A dropped card is judged
    by the same rule (R11095-4: a drop only means "stop waiting"): merged once its content is in base."""
    items = t.board.fold()
    # R12137: a card waiting (on a restart) with its branch recorded is marked too: its wait reads `landed`
    cards = [it for it in items.values() if merge_tracked(it) and (
        (it.get('merge') or {}).get('state') in ('pending', 'failed')
        # (R16253: not one thrown away with its cancelled plan: its train landed it in the plan's branch only)
        or ((it.get('merge') or {}).get('state') == 'dropped' and it['merge'].get('shas') and it['merge'].get('repo')
            and not it['merge'].get('plan')))]
    marks = []
    if not cards:
        return {'marks': marks}
    for it in cards:
        m = it['merge']
        recs = [r for r in t.reg.instances.values()
                if m.get('branch') and (r.get('worktree') or {}).get('branch') == m['branch']]
        if (any(r.get('merging') for r in recs)
                or ((t.reg.data.get('deliveries') or {}).get(it['id']) or {}).get('state') == 'merging'):
            continue    # R12135: its train runs; merge_done / delivery_done mark it with the commit it landed as
        last = max((r.get('merge') or {} for r in recs), key=lambda x: x.get('t') or 0, default={})
        handed = m.get('handed_t') or it.get('closed_t') or (it.get('waiting') or {}).get('t') or 0
        since = (last.get('t') or 0) >= handed
        # R12135: the commit base holds for it, from the train of its branch that ran after it was handed in (by the
        # card or its repair card: handed_t); None when its content got into base some other way (no train says
        # which commit)
        landed = last.get('commit') if since and last.get('status') == 'merged' else None
        if landed:      # R12137: the train landed it as `landed`: merged, by the record, not by its content
            marks.append(('merged', it['id'], m.get('branch'), landed))
            continue
        if m.get('state') == 'dropped':
            if mergequeue.card_merged(m['repo'], m.get('base') or 'HEAD', m['shas'], run=t.git):
                marks.append(('merged', it['id'], m.get('branch'), landed))
            continue
        if board_repair.being_repaired(items, it):
            continue    # R16438: one record with its repair card: what that one hands in decides
        # R11095-4: the one rule: merging its commits into base would change nothing (however they got there)
        if not m.get('shas') or mergequeue.card_merged(m['repo'], m.get('base') or 'HEAD', m['shas'], run=t.git):
            marks.append(('merged', it['id'], m.get('branch'), m.get('landed')))
        elif since and last.get('status') in mergequeue.FAILED_STATES and m.get('state') == 'pending':
            marks.append(('failed', it['id'], m.get('branch'), last.get('item')))
    return {'marks': marks}


def apply_merge_landings(t, p):
    for kind, iid, branch, fix in p['marks']:
        try:    # the board re-checks the card still awaits its merge (Conflict: someone marked it meanwhile)
            if kind == 'merged':
                new = t.board.mark_merge(iid, 'merged', landed=fix)     # the 4th field: the landed commit
                t.log('merge_landed', item=iid, branch=branch, followup=new, commit=fix)
            elif kind == 'failed':
                if ((t.board.fold().get(iid) or {}).get('merge') or {}).get('state') != 'pending':
                    continue
                t.board.mark_merge(iid, 'failed', fix=fix)
                t.log('merge_landing_failed', item=iid, branch=branch, fix=fix)
        except Conflict:
            continue


PLANS = {'merge_landings': plan_merge_landings, 'wait_commits': plan_wait_commits,
         'restart_waits': plan_restart_waits}
APPLIES = {'merge_landings': apply_merge_landings, 'wait_commits': apply_wait_commits,
           'restart_waits': apply_restart_waits}
