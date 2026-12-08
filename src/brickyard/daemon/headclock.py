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

from ..board import Conflict, awaiting_merge
from . import mergequeue, worktrees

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
def plan_wait_commits(t):
    """R11095-4b: a wait's commit is on base when its content is (worktrees.content_in on HEAD): rebased by the
    train, cherry-picked with a conflict fixed or redone by another card alike; no rewrites, twins or item ids."""
    from . import loaded
    from .core_lib import WAIT_MISSING_AFTER
    waits = [it for it in t.board.fold().values()
             if it['state'] == 'claimed' and (it.get('waiting') or {}).get('commit') and any(
                 p.split(' ', 1)[0].startswith('restart:') for p in it['waiting'].get('pending') or ())]
    # tests swap code_repo; R9163: on the run copy, the dev repo the waits' shas come from
    repo = waits and (getattr(t, 'code_repo', None) or loaded.wait_repo(t.family_dir, run=t.git))
    missing, known = {}, {}
    merged, unmerged = {}, {}       # R747: per item, for the console (已合并 / 等待合并)
    for it in (waits if repo else ()):
        w = it['waiting']
        for sha in loaded.SHA_RE.findall(str(w['commit']).lower()):
            if sha not in known:
                known[sha] = worktrees.content_in(repo, 'HEAD', sha, run=t.git) is True
            if known[sha]:
                merged.setdefault(it['id'], []).append(sha[:12])
                continue
            unmerged.setdefault(it['id'], []).append(sha[:12])
            if t.now - (w.get('t') or t.now) >= WAIT_MISSING_AFTER:
                missing.setdefault(it['id'], []).append(sha)

    # R1963: missing and its content on no branch either (dropped by a `rebase --skip`): it can never land, so the
    # wait is released back to open with a note. R9163: a train rebases the branch (the old sha itself is on no
    # branch then), so a branch whose content holds the change means it is still on its way.
    heads = None

    def on_branch(s):    # an unknown object (pruned / never existed) is on no branch
        nonlocal heads
        if t.git(['-C', repo, 'cat-file', '-e', s + '^{commit}'])[0] != 0:
            return False
        if heads is None:
            rc, out = t.git(['-C', repo, 'for-each-ref', '--no-merged', 'HEAD', '--format=%(refname)', 'refs/heads/'])
            heads = out.split() if rc == 0 else False
        if heads is False:
            return True                         # can't tell: keep waiting
        return any(worktrees.content_in(repo, h, s, run=t.git) is not False for h in heads)
    lost = {iid: shas for iid, shas in missing.items() if not any(on_branch(s) for s in shas)}
    return {'missing': missing, 'merged': merged, 'unmerged': unmerged, 'lost': lost}


def apply_wait_commits(t, p):
    old = mergequeue.load_wait_state(t.family_dir)
    missing, merged, unmerged = p['missing'], p['merged'], p['unmerged']
    if [old.get(k) or {} for k in ('missing', 'merged', 'unmerged')] != [missing, merged, unmerged]:
        mergequeue.save_wait_state(t.family_dir, {'t': t.now, 'missing': missing, 'merged': merged,
                                                  'unmerged': unmerged})
        if missing and (old.get('missing') or {}) != missing:
            t.log('wait_commit_missing', items=missing)
    if p['lost'] and t.board.release_lost_commit_waits(p['lost']):     # re-checks each is still waiting
        t.log('wait_commit_lost_released', items=p['lost'])


# ------------------------------------------------------------------ restart_waits (R300, R331, R373, R9157)
def _procs():
    from . import console, selfrestart
    return (('daemon', selfrestart.read_record, lambda r: True),
            ('console', console.find_record, console.is_running))   # R60: a sibling's console


def plan_restart_waits(t):
    """-> {'procs': [(proc, start, {commit: loaded verdict})], 'logs'}: for each running daemon / console, the
    moment its code counts from and, for every wait on its restart that names a commit, whether it has it."""
    from . import loaded
    base_loaded = getattr(t, 'commit_loaded', loaded.commit_loaded)       # tests swap
    items = t.board.fold()
    out, logs = [], []
    for proc, find, running in _procs():
        try:
            rec = find(t.family_dir)
            if not (rec and running(rec)):
                continue
            # code on disk no newer than the process: it runs everything merged so far. Otherwise only what was
            # merged before it started; a wait naming its commit is checked against that (R331).
            start = t.now if not t.restart_code_newer[proc](rec) else loaded.started(rec)
            if not start:
                continue
            key, verdicts = f'restart:{proc}', {}
            for it in items.values():
                w = it.get('waiting')
                if w and it['state'] == 'claimed' and key in w['on'] and key not in w['resolved'] and w.get('commit'):
                    if w['commit'] not in verdicts:
                        # a sha the merge queue's rebase rewrote counts by its content (R373, R11095-4b); R9157: a
                        # dev sha the run copy does not have yet is not loaded (looked up in the Code repos)
                        verdicts[w['commit']] = base_loaded(w['commit'], loaded.with_dev(rec, t.family_dir))
            out.append((proc, start, verdicts))
        except Exception as e:      # never fail a tick over this
            logs.append(('restart_waits_error', {'proc': proc, 'error': repr(e)[:200]}))
    return {'procs': out, 'logs': logs}


def apply_restart_waits(t, p):
    for what, kw in p['logs']:
        t.log(what, **kw)
    for proc, start, verdicts in p['procs']:
        try:    # a commit the plan did not look at (a wait posted since) keeps waiting until the next plan
            n = t.board.resolve_restarts(proc, start, loaded=lambda c, v=verdicts: v.get(c, False))
            if n:
                t.log('restart_waits_met', proc=proc, n=n)
        except Exception as e:
            t.log('restart_waits_error', proc=proc, error=repr(e)[:200])


# ------------------------------------------------------------------ merge_landings (R8198, R579, R8746, R9551)
def plan_merge_landings(t):
    """-> {'marks': [(kind, item, branch, fix)]}: kind 'merged' / 'dropped' / 'failed' (for 'merged', `fix` is the
    commit base holds for it, or None: R12135). A dropped card is judged
    by the same rule (R11095-4: a drop only means "stop waiting"): merged once its content is in base."""
    items = t.board.fold()
    cards = [it for it in items.values() if awaiting_merge(it) or (
        it.get('state') == 'done' and (it.get('merge') or {}).get('state') == 'dropped'
        and (it['merge'].get('shas') and it['merge'].get('repo')))]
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
        since = (last.get('t') or 0) >= (it.get('closed_t') or 0)
        # R12135: the commit base holds for it, from the train of its branch that ran after it closed; None when
        # its content got into base some other way (no train of this daemon says which commit)
        landed = last.get('commit') if since and last.get('status') == 'merged' else None
        if m.get('state') == 'dropped':
            if mergequeue.card_merged(m['repo'], m.get('base') or 'HEAD', m['shas'], run=t.git):
                marks.append(('merged', it['id'], m.get('branch'), landed))
            continue
        # R11095-4: the one rule: merging its commits into base would change nothing (however they got there)
        if not m.get('shas') or mergequeue.card_merged(m['repo'], m.get('base') or 'HEAD', m['shas'], run=t.git):
            marks.append(('merged', it['id'], m.get('branch'), landed))
        elif m.get('state') == 'failed' and (items.get(m.get('fix')) or {}).get('state') == 'cancelled':
            # R8746 B (game-family R1691/R1695): the repair was called off, so nothing will land this branch
            marks.append(('dropped', it['id'], m.get('branch'), m.get('fix')))
        elif since and last.get('status') in mergequeue.FAILED_STATES and m.get('state') == 'pending':
            marks.append(('failed', it['id'], m.get('branch'), last.get('item')))
    return {'marks': marks}


def apply_merge_landings(t, p):
    from ..board import AUTO
    for kind, iid, branch, fix in p['marks']:
        try:    # the board re-checks the card still awaits its merge (Conflict: someone marked it meanwhile)
            if kind == 'merged':
                new = t.board.mark_merge(iid, 'merged', landed=fix)     # the 4th field: the landed commit
                t.log('merge_landed', item=iid, branch=branch, followup=new, commit=fix)
            elif kind == 'dropped':
                t.board.drop_merge(iid, f'合并失败后修复卡 {fix} 已被取消，这个分支不会再合', 'daemon', AUTO)
                t.log('merge_dropped', item=iid, branch=branch, fix=fix)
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
