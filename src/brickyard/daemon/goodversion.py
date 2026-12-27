"""R19954: the working side of rollback.py, in the process that dispatches cards: the owner's daemon, a member's
executor. After every tick it says how the version it runs is doing here:

  good      an instance started since this process (and, on the owner's machine, the owner executor) started has ended a
            turn well, and the family's other processes run the same code: rollback.confirm
  bad       FAILS ticks in a row ended in an error, or FAILS starts failed and none worked: the copy goes back
            (rollback.failed) and the process exits launcher.BACK; its launcher starts it on the good version
  went back once the good version ticks (SETTLE_S after, so that a crash of it is known): one notice to the user and
            one repair card; the same fault for the second time, or a good version that fails too: only a question to the
            user. The copy moves forward again when the repair has merged, or as the user says

The owner's machine: the family whose Code repo the run copy follows reports and releases; a member's machine: its
executor, and the card is the member's own (memberwork.post), worked on the machine where the fault shows. On a
version already good, ticks that keep failing are told to the user once."""
import os
import socket
import sys
import time

from .. import launcher, release, rollback
from ..board_options import picked_option
from ..prompttext import texts
from .registry import Registry

TEXT = texts(__file__)
SETTLE_S = 60.0         # s after going back before it is reported
RETRY_S = 20.0          # s to the next tick after a failed one on a version still on trial


def did_a_job(instances, since):
    """-> True when an instance started after `since` has ended a turn without an error."""
    return any((r.get('started_t') or 0) >= since and r.get('state') != 'failed' and not r.get('last_error')
               and ((r.get('turn') or {}).get('ended_t') or (r.get('turn') or {}).get('n', 0) > 1)
               for r in instances)


def note_start(data, worked, why=None):
    """core_starts made a start on the version this process runs: it worked, or it launched nothing, at whatever step.
    Kept in the registry's `data` per version (R19950), so the daemon judges the owner executor's starts too."""
    if launcher.COPY:
        v = data.get('version_starts') or {}
        if v.get('sha') != launcher.COPY['sha']:
            v = {'sha': launcher.COPY['sha'], 'failed': 0, 'worked': False}
        v.update({'worked': True} if worked else {'failed': v['failed'] + 1, 'why': str(why)[:500]})
        data['version_starts'] = v


def retry_start(data):
    """-> True while a start that launched nothing is tried again: on a version on trial none of whose starts worked,
    until FAILS of them have failed. Elsewhere it is not (core_starts.recheck: no respawn loop)."""
    v, c = data.get('version_starts') or {}, launcher.COPY
    return bool(c and v.get('sha') == c['sha'] and not v['worked'] and 0 < v['failed'] < rollback.FAILS
                and rollback.on_trial(c['path'], c['sha']))


def starts_fail(data, sha):
    """-> the last error when FAILS starts on version `sha` failed and none worked, else None."""
    v = data.get('version_starts') or {}
    return v.get('why') if v.get('sha') == sha and not v['worked'] and v['failed'] >= rollback.FAILS else None


class Watch:
    """`board`: the port the reports go through (default the owner's); `member`: this is a member's executor, `name` its
    machine; `moved()`: called when the copy may move forward again (default: follow the development repo now)."""

    def __init__(self, fdir, proc, board=None, member=False, name=None, moved=None, copy=None, clock=time.time,
                 toaster=None):
        self.fdir, self.proc, self.board, self.member = os.path.abspath(fdir), proc, board, member
        self.name, self.moved = name or socket.gethostname(), moved
        self.copy = copy if copy is not None else launcher.COPY
        self.clock, self.toaster, self.since = clock, toaster, clock()
        self.fails, self.told, self.good = 0, False, False

    # ---------------------------------------------------------------- after a tick
    def tick_failed(self, text):
        """-> True: exit launcher.BACK now."""
        self.fails += 1
        if self.fails < rollback.FAILS:
            return False
        if self._bad(text):
            return True
        if not self.told and not (self.copy and rollback.on_trial(self.copy['path'], self.copy['sha'])):
            self.told = True
            title = TEXT('ticks.title', proc=self.proc)
            (self.toaster or rollback.toast)(title, text.strip().splitlines()[-1][:250])
            self._try(lambda: self._board().post('notice', 'user', 'daemon', title[:200],
                                                 TEXT('ticks.body', n=self.fails, error=text[-rollback.TAIL:])))
        return False

    def tick_ok(self):
        """-> True: exit launcher.BACK now."""
        self.fails, self.told = 0, False
        return bool(self.copy) and bool(self._try(self._look))

    def retry_in(self, secs):
        """How long the loop may sleep: a failed tick on trial is tried again soon, a report is not left waiting."""
        if not self.copy:
            return secs
        if 0 < self.fails < rollback.FAILS:
            return min(secs, RETRY_S)
        pin = rollback.pinned(self.copy['path'])
        if pin and not pin.get('item') and self.maintains():
            return min(secs, max(1.0, pin['t'] + SETTLE_S - self.clock()))
        return secs

    def _try(self, fn):
        try:
            return fn()
        except Exception as e:      # noqa: BLE001 - the next tick looks again; never the end of the process
            print(f'{self.proc}: version check: {e!r}', file=sys.stderr, flush=True)
            return None

    def _bad(self, text):
        c = self.copy
        if not c or not rollback.on_trial(c['path'], c['sha']):
            return False
        python = None if self.member else (release.target() or {}).get('python')
        return self._try(lambda: rollback.failed(c['path'], c['sha'], self.proc, rollback.no_home(text), python,
                                                 times=rollback.FAILS, toaster=self.toaster)) == 'back'

    def _look(self):
        pin = rollback.pinned(self.copy['path'])
        if pin:
            if not self.maintains():
                return False
            if not pin.get('item'):
                if self.clock() >= pin['t'] + SETTLE_S:
                    self.report(pin)
            elif pin.get('family') == self.fdir:
                self.settle(pin)
            return False
        if self.good:
            return False
        reg = Registry(self.fdir, dry_run=True)
        recs = list(reg.instances.values())
        why = starts_fail(reg.data, self.copy['sha'])
        if why and self._bad(why):
            return True
        self.good = self._confirm(recs)
        return False

    # ---------------------------------------------------------------- good
    def _confirm(self, recs):
        since = self.since
        if not self.member:
            from .. import boardsvc
            from . import console, ownerexec
            home = ownerexec.service_home(self.fdir)
            ex = ownerexec.read_record(self.fdir)
            for rec in (console.find_record(self.fdir), boardsvc.read_record(home), ex):
                if rec and (console.is_running(rec) or launcher.running(rec)) \
                        and (not console.is_running(rec) or console.code_newer(rec)):
                    return False            # still on the old code, or between two children
            if ex and console.is_running(ex):
                since = max(since, ex.get('started_t') or 0)
        if not did_a_job(recs, since):
            return False
        root, sha = self.copy['path'], self.copy['sha']
        now = rollback.head(root)
        if not now or not rollback.same_program(root, sha, now):
            return False                    # newer code waits for this process to restart
        if not rollback.confirm(root, now, self.proc):
            return False
        print(f'{self.proc}: version {now[:8]} has done a job here: it is the good version now', flush=True)
        return True

    # ---------------------------------------------------------------- went back
    def _repo(self):
        """-> (workload, repo, base) of the Code repo the run copy follows when this family changes it, else None."""
        from .policy import load_policy, read_policy_raw
        src = release.source(self.copy['path'])
        raw = read_policy_raw(self.fdir)
        wts = load_policy(self.fdir).get('worktrees') or (raw if isinstance(raw, dict) else {}).get('worktrees') or {}
        for wl, c in wts.items() if src else ():
            if isinstance(c, dict) and c.get('repo') and release._same_dir(c['repo'], src['repo']):
                return wl if wl != '*' else os.path.basename(self.fdir), src['repo'], src['branch']
        return None

    def maintains(self):
        return self.member or bool(self._try(self._repo))

    def _board(self):
        if self.board is not None:
            return self.board
        from .boardport import owner_port
        return owner_port(self.fdir)

    def _workload(self):
        if not self.member:
            return self._repo()[0]
        recs = sorted(Registry(self.fdir, dry_run=True).instances.values(), key=lambda r: r.get('started_t') or 0)
        return recs[-1]['workload'] if recs else os.path.basename(self.fdir)

    def _values(self, pin):
        rc, log = rollback.git(self.copy['path'], 'log', '--oneline', '-n40', f'{pin["good"]}..{pin["bad"]}')
        return {'name': self.name, 'proc': pin['proc'], 'bad': pin['bad'][:10], 'good': pin['good'][:10],
                'error': pin.get('text') or '?', 'commits': log if rc == 0 else '?',
                'still': (pin.get('still') or {}).get('text')}

    def report(self, pin):
        v, board = self._values(pin), self._board()
        ask = bool(pin.get('still') or pin.get('repeat'))
        if ask:
            title = TEXT('ask.title', name=v['name'], good=v['good'], still=v['still'])
            body = TEXT('ask.body', proc=v['proc'], bad=v['bad'], good=v['good'], error=v['error'], still=v['still'])
            ev = board.post('request', 'user', 'daemon', title[:200], body, options=[
                {'key': 'repair', 'label': TEXT('ask.repair'), 'desc': TEXT('ask.repair.why')},
                {'key': 'retry', 'label': TEXT('ask.retry'), 'desc': TEXT('ask.retry.why')}], recommend='repair')
            self._keep(item=ev['id'], ask=True)
        else:
            iid = self.repair(v, board)
            board.post('notice', 'user', 'daemon', TEXT('notice.title', name=v['name'])[:200],
                       TEXT('notice.body', proc=v['proc'], bad=v['bad'], good=v['good'], item=iid, error=v['error']),
                       refs=[iid])

    def repair(self, v, board):
        """The repair card, noted before anything else can fail. -> its id."""
        more = {} if self.member else {'modify': True}
        title = TEXT('repair.title', name=v['name'], bad=v['bad'], good=v['good'])
        body = TEXT('repair.body', name=v['name'], proc=v['proc'], bad=v['bad'], good=v['good'], error=v['error'],
                    commits=v['commits'])
        ev = board.post('request', self._workload(), 'daemon', title[:200], body, **more)
        self._keep(item=ev['id'], ask=False)
        return ev['id']

    def _keep(self, **kw):
        with rollback.edit(self.copy['path']) as st:
            if st.get('pin'):
                st['pin'].update(kw, family=self.fdir)

    def settle(self, pin):
        """The repair card merged or closed, or the user answered: let the copy move forward again."""
        board = self._board()
        it = board.fold().get(pin['item'])
        if not it:
            return
        closed = it['state'] in ('done', 'cancelled')
        merge = (it.get('merge') or {}).get('state')
        if pin.get('ask'):
            if not closed:
                return
            if it['state'] == 'done' and picked_option(it) != 'retry':
                self.repair(self._values(pin), board)
                return
        elif not (merge == 'merged' or closed and merge not in ('pending', 'failed')):
            return              # a repair card that waits on its own restart is not closed: its merge counts
        if self.moved is None:
            from .mergequeue import RUNNER
            if RUNNER.busy(self.fdir):
                return          # its train follows by itself; the next tick lets go
        rollback.release(self.copy['path'])
        got = self.moved() if self.moved else self._follow()
        print(f'{self.proc}: {pin["item"]} is settled: the newest version is tried again ({got})', flush=True)

    def _follow(self):
        _wl, repo, base = self._repo()
        return (release.follow(repo, base) or {}).get('status')
