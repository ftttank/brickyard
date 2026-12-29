"""R20694 (R21316 A): the merged worktrees of ended instances are removed in a thread of their own.

Removing one takes over a second (git status, the merge check, `worktree remove`, `branch -D`), and a train of 22
kept the run loop's tick, and so the dispatch, for half a minute. In the run loop the tick now queues each removal
here (core.Tick.release_tree) and goes on; one thread per family does them one after the other. The tick alone
writes the registry: it takes what is finished (Tick.trees_apply) and records it. The end of the queue bumps `seq`,
which the run loop watches (clocks.wake_token).

The record says `releasing` from the queueing until its result is written. A daemon that ends in between forgets the
queue; merge_candidate of the next one finds the mark and queues the removal again (worktrees.release copes with a
half-removed folder)."""
import os
import threading

from .. import wakeup

_LOCK = threading.Lock()
_JOBS = {}      # normcase family dir -> {'thread', 'todo': [(inst, fn)], 'held': {inst}, 'out', 'seq', 'taken'}


def _job(fdir):
    return _JOBS.setdefault(os.path.normcase(os.path.abspath(fdir)),
                            {'thread': None, 'todo': [], 'held': set(), 'out': [], 'seq': 0, 'taken': 0})


def queue(fdir, inst, fn):
    """Run `fn()` -> (removed, message) for instance `inst` in the family's thread; nothing when it is pending."""
    with _LOCK:
        st = _job(fdir)
        if inst in st['held']:
            return
        st['held'].add(inst)
        st['todo'].append((inst, fn))
        if st['thread'] is None:
            st['thread'] = threading.Thread(target=_work, args=(st,), name='tree-drop', daemon=True)
            st['thread'].start()


def _work(st):
    while True:
        with _LOCK:
            if not st['todo']:
                st['thread'] = None
                st['seq'] += 1
                break
            inst, fn = st['todo'].pop(0)
        try:
            res = fn()
        except Exception as e:      # never kill the thread: the record keeps the worktree, with the reason
            res = (False, f'kept worktree: {e!r}'[:300])
        with _LOCK:
            st['out'].append((inst, res))
    wakeup.notify()


def take(fdir):
    """-> [(inst, (removed, message))] finished since the last take."""
    with _LOCK:
        st = _job(fdir)
        out, st['out'] = st['out'], []
        st['held'] -= {inst for inst, _ in out}
        st['taken'] = st['seq']
        return out


def pending(fdir, inst):
    """-> True from queue() until take() gave its result out."""
    with _LOCK:
        return inst in _job(fdir)['held']


def seq(fdir):
    with _LOCK:
        return _job(fdir)['seq']


def taken(fdir):
    with _LOCK:
        return _job(fdir)['taken']


def join(fdir, timeout=30.0):
    """Wait until nothing is queued or running. -> True when so."""
    with _LOCK:
        th = _job(fdir)['thread']
    if th is not None:
        th.join(timeout)
    return th is None or not th.is_alive()


def stop(fdir, timeout=30.0):
    """The run loop ends: drop what has not begun and let the removal under way finish, so no folder is left half
    removed by a restart. The next process takes the dropped ones up (`releasing`)."""
    with _LOCK:
        _job(fdir)['todo'].clear()
    return join(fdir, timeout)
