"""R10653 (R10603-1): pull and push with the cloud (Cooperate on) in one thread of their own, not in the merge train.

No queue: a push sends the base tip as it is then, so several landings go up in one push. Per repo, each pass:
- fetch when due (every PULL_EVERY, at once when switched on or after a rejected push); no lock, base not touched;
- base only behind the cloud: fast-forward it (in the base lock, lock.base_lock, as every move of base);
- base ahead: push, unless a failed push's back-off (1, 2, 4 ... minutes, at most BACKOFF_MAX) is not over;
- both moved: nothing here. The join needs the suite, so it is the train's (mergequeue.join in a train with
  branches, mergequeue.join_train when there are none); `changes` grows so the daemon's run loop ticks and core
  starts one. R11095-1: the family's knowledge repository (knowledge.knowledge_repo) is synced whenever it has a
  remote, Cooperate on or off; it has no suite, so both moved -> a merge commit here (mergequeue.join, base lock).
A pass runs on wake() (core: after a train's results), every BASE_POLL (base moved by a direct commit, from any
process), or when a fetch or a push retry is due. What happened goes to events() for core to log (`cloud_sync`)."""
import os
import threading
import time

from . import mergequeue, worktrees
from .. import wakeup
from ..lock import LockTimeout, base_lock

# s between fetches (R10603). R14208 (R14145-1): kept a timer, not made event-driven: the cloud (GitHub) cannot hold
# a request until its branch moves (git fetch/ls-remote answer at once; the REST events API asks to be polled);
# a webhook would need an address on this machine the internet can reach, which a home machine does not have.
PULL_EVERY = 300
BASE_POLL = 30          # s: a pass at least this often notices a direct commit on base
BACKOFF_FIRST = 60      # s after the first failed push; doubled each failure
BACKOFF_MAX = 1800      # s: never longer than this between tries (R10603)
LOCK_WAIT = 10          # s for the base lock before a fast-forward; else the next pass tries again


def backoff(fails):
    """-> seconds to wait after `fails` failed pushes in a row: 60, 120, 240 ... at most BACKOFF_MAX."""
    return min(BACKOFF_FIRST * 2 ** max(0, fails - 1), BACKOFF_MAX)


class Pusher:
    """One per process (PUSHER). core.merges calls update() every tick (the family's repos, Cooperate on/off) and
    wake() after a train; the thread runs step() for each family that is on."""

    def __init__(self, run=worktrees.git, clock=time.time):
        self.run, self.clock = run, clock
        self.cond = threading.Condition()
        self.fams = {}          # family_dir -> {'repos': [(repo, base)], 'on': bool, 'state': {repo: {...}}, 'events': []}
        self.changes = 0        # grows when core should look (diverged, base pulled): cli's run loop ticks at once
        self.thread = None
        self.woken = False

    # ---------------------------------------------------------------- what core calls
    def update(self, fdir, repos, on, knowledge=(), guard=None):
        """The family's code repos and whether Cooperate is on; R11095-1: `knowledge`, its knowledge repository
        [(repo, base)], synced whatever the switch says (no suite: both moved -> merged here). Switched on (or a repo
        added): fetched at once. `guard` (R11349, mergequeue.push_guard): the privacy scan before each push of a
        code repo (the knowledge repository is private: not scanned)."""
        fdir = os.path.abspath(fdir)
        want = list(repos) if on else []
        want += [r for r in knowledge if r not in want]
        with self.cond:
            f = self.fams.setdefault(fdir, {'repos': [], 'on': False, 'state': {}, 'events': [], 'merge': set()})
            new = bool(want) and (not f['on'] or set(want) != set(f['repos']))
            f['repos'], f['on'], f['merge'] = want, bool(want), {r for r, _ in knowledge}
            f['guard'] = guard
            f['state'] = {r: s for r, s in f['state'].items() if r in {w for w, _ in want}}
        if new:
            self.wake(fdir)
        elif want:
            self._ensure()

    def wake(self, fdir=None):
        """Base moved (a train landed) or the switch turned on: a pass now."""
        with self.cond:
            self.woken = True
            self.cond.notify_all()
        self._ensure()

    def state(self, fdir):
        """-> {repo: last relation to the cloud} (copies): `status` same | ahead | behind | diverged | unfetched |
        fetch_failed | no_upstream ..., `remote_sha`, `sha`, `push` (last outcome), `fails`, `next_push`."""
        with self.cond:
            f = self.fams.get(os.path.abspath(fdir)) or {}
            return {r: dict(s) for r, s in (f.get('state') or {}).items()}

    def events(self, fdir):
        """-> what happened since the last call (sync dicts with `repo`), and forgets them."""
        with self.cond:
            f = self.fams.get(os.path.abspath(fdir))
            if not f:
                return []
            ev, f['events'] = f['events'], []
            return ev

    # ---------------------------------------------------------------- the work
    def step(self, fdir, now=None):
        """One pass over the family's repos (see the module doc). -> seconds until the next one is due."""
        now = self.clock() if now is None else now
        fdir = os.path.abspath(fdir)
        with self.cond:
            f = self.fams.get(fdir)
            if not f or not f['on']:
                return None
            repos, merge, guard = list(f['repos']), set(f.get('merge') or ()), f.get('guard')
        due = []
        for repo, base in repos:
            with self.cond:
                st = dict(f['state'].get(repo) or {'next_pull': 0, 'fails': 0, 'next_push': 0})
            try:
                ev = self._repo(repo, base, st, now, merge=repo in merge, guard=None if repo in merge else guard)
            except Exception as e:      # never lose the thread over one repo
                ev = [{'status': 'error', 'output': repr(e)[:500]}]
            with self.cond:
                if not f['on']:
                    return None
                f['state'][repo] = st
                f['events'] += [dict(e, repo=repo, **({'knowledge': True} if repo in merge else {})) for e in ev]
                if any(e.get('status') in ('diverged', 'pulled') for e in ev):
                    self.changes += 1
                    wakeup.notify()     # R14207: the run loop sleeps until rung
            due += [st['next_pull'] - now] + ([st['next_push'] - now] if st.get('status') == 'ahead' else [])
        return max(0.0, min(due + [BASE_POLL]))

    def _repo(self, repo, base, st, now, merge=False, guard=None):
        run, info, ev = self.run, {'repo': repo, 'base': base, 'guard': guard}, []
        if now >= st['next_pull']:
            st['next_pull'] = now + PULL_EVERY
            s = mergequeue.fetch(run, info)
            if s['status'] != 'fetched':
                if st.get('status') != s['status']:        # each failing state logged once, not every pass
                    ev.append(s)
                st['status'] = s['status']
                return ev
        s = mergequeue.relate(run, info)
        prev = (st.get('status'), st.get('remote_sha'))
        st.update(status=s['status'], remote_sha=s.get('remote_sha'), sha=s.get('sha'))
        if s['status'] == 'behind':
            try:
                with base_lock(repo, timeout=LOCK_WAIT):
                    s = mergequeue.join(run, info)          # behind -> ff; changed meanwhile -> whatever is now
            except LockTimeout:
                return ev
            if s['status'] != 'pulled':                     # a merge commit is never made here (no suite)
                st['status'] = s['status']
                return ev + ([s] if s['status'] not in ('same', 'ahead') else [])
            st.update(status='same', sha=s.get('sha'))
            return ev + [s]
        if s['status'] == 'diverged' and merge:
            # R11095-1: a knowledge repository has no suite, so no train: the merge commit is made here, once per
            # pair of tips (a conflict or a dirty checkout is tried again only after one side moved)
            pair = (s.get('sha'), s.get('remote_sha'))
            if st.get('tried') == list(pair):
                return ev
            try:
                with base_lock(repo, timeout=LOCK_WAIT):
                    j = mergequeue.join(run, info)
            except LockTimeout:
                return ev
            if j['status'] != 'joined':
                st.update(status=j['status'], tried=list(pair))
                return ev + [j]
            ev.append(j)
            s = mergequeue.relate(run, info)       # now ahead: pushed below
            st.update(status=s['status'], remote_sha=s.get('remote_sha'), sha=s.get('sha'))
        if s['status'] == 'diverged':
            return ev + ([s] if prev != ('diverged', s.get('remote_sha')) else [])
        if s['status'] != 'ahead':
            st.update(fails=0, next_push=0)
            return ev + ([s] if s['status'] not in ('same', 'unfetched') and prev[0] != s['status'] else [])
        if st.get('push') == 'blocked' and st.get('blocked_sha') != s.get('sha'):
            st['next_push'] = 0         # R11349: base moved since the scan found something: scan again now
        if now < st['next_push']:
            return ev
        p = mergequeue.sync_out(run, info, s)
        st['push'] = p['push']
        st['blocked_sha'] = p.get('sha') if p['push'] == 'blocked' else None
        if p['push'] in ('pushed', 'nothing'):
            st.update(status='same', remote_sha=p.get('pushed') or st.get('remote_sha'), fails=0, next_push=0)
        else:
            st['fails'] = st.get('fails', 0) + 1
            st['next_push'] = now + backoff(st['fails'])
            if p['push'] == 'rejected':     # the cloud moved: fetch on the next pass, then join or pull
                st['next_pull'] = now
            p = dict(p, fails=st['fails'], retry_in=backoff(st['fails']))
        return ev + [p]

    # ---------------------------------------------------------------- the thread
    def _ensure(self):
        with self.cond:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._loop, name='cloud-sync', daemon=True)
            self.thread.start()

    def _loop(self):
        while True:
            with self.cond:
                self.woken = False
                fams = [d for d, f in self.fams.items() if f['on']]
            wait = BASE_POLL
            for d in fams:
                w = self.step(d)
                if w is not None:
                    wait = min(wait, w)
            with self.cond:
                if not self.woken:
                    self.cond.wait(timeout=max(1.0, wait))


class InlinePusher(Pusher):
    """Tests: no thread; update() / wake() run the pass at once (as mergequeue.SyncRunner runs the train)."""

    def _ensure(self):
        for d, f in list(self.fams.items()):
            if f['on']:
                self.step(d)


PUSHER = Pusher()
