"""Board R343: stopping one instance (daemon `stop`, console Stop) ends as stopped, not failed; a failed one can
be cleared from the console; a resident process that vanished says when it last answered and what it held.
Zero tokens: FakeRuntime (with a scripted health answer), temp dirs, a fixed clock.

Run: python -m unittest tests.test_operator -v   (from the repo root)
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_daemon import Base  # noqa: E402

from brickyard.control.common import read_jsonl  # noqa: E402
from brickyard.daemon import operator  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui import views  # noqa: E402


class HealthRuntime(FakeRuntime):
    """A resident-style runtime: health() answers from `self.health_of` (default: ok)."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.health_of = {}

    def health(self, handle):
        return self.health_of.get(handle['instance'], {'ok': True, 'process': True})


class OperatorBase(Base):
    backlog = ('scripts',)   # R7216: the instance starts with this item claimed for it (self.held)

    def setUp(self):
        super().setUp()
        self.rt = HealthRuntime()

    def started(self):
        """One tick: the instance starts holding the backlog item, its first turn still running."""
        self.tick()
        a = self.rt.started()[0]['instance']
        (self.held,) = [i['id'] for i in self.board.fold().values() if i.get('instance') == a]
        return a

    def started_idle(self, keep_claim=False):
        """A started instance whose first turn ended, idle. R5253 (one task per instance is fixed): it holds an
        item (self.held) over its turn's end, else that end ends it; then it lets go of the item (release, no tick
        in between) unless `keep_claim`, so the test sees an idle instance holding nothing. No tick between the
        release and the action under test: that tick's stop_idle_workers would end it (symptom: operator.Conflict
        '... is already stopped', or the instance missing from the list). A tick runs check_resident (gone ->
        failed) before stop_idle_workers, and done_worker looks only at state 'active', so gone/stop still work."""
        a = self.started()
        self.rt.finish(a)
        self.tick()
        if not keep_claim:
            self.board.release(self.held, a)
        return a

    def rec(self, inst):
        return self.reg().data['instances'][inst]

    def log(self):
        return read_jsonl(os.path.join(self.fam, '_runtime', 'actions.jsonl'))


class StopTests(OperatorBase):
    def test_stop_with_a_claim_puts_it_back_without_a_turn(self):
        # R7214: no hand-off turn any more; the card goes back to the queue
        a = self.started_idle(keep_claim=True)
        r = {'id': self.held}
        sent = len(self.rt.sent(a))
        operator.stop(self.fam, a, now=self.now)
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopped')
        self.assertEqual(len(self.rt.sent(a)), sent)
        self.assertEqual(self.board.fold()[r['id']]['state'], 'open')


class BackgroundTests(OperatorBase):
    """R7702: an instance working through its own background jobs between the daemon's turns is not shown idle.
    R8254: the daemon alone works out the status (registry `status`); the console view passes it on as is."""

    def inst(self, a):
        snap = views.Snapshot(self.fam, self.now)
        return [i for w in views.sessions(snap)['workloads'] for i in w['instances'] if i['id'] == a][0]

    def state(self, a):
        st = self.rec(a)['status']
        self.assertEqual(self.inst(a)['activity'], st)    # the view shows the daemon's, works out nothing
        return st['state']

    LIMIT_ERR = "You've hit your 5-hour limit · resets 5:50pm"

    def own_turn_refused(self, a, resets):   # R9960: health reports the agent's own turn the plan limit refused
        ended = self.rec(a)['turn']['ended_t']
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': ended + 60, 'unsolicited_turns': 1,
                                'unsolicited_busy': False,
                                'unsolicited_last': {'ok': False, 'error': self.LIMIT_ERR, 'plan_usage_pct': 100.0,
                                                     'plan_usage_resets_t': resets, 'session': f'sess-{a}', 'n': 1,
                                                     'ended_t': ended + 60}}
        self.now = ended + 120

    def test_own_turn_hitting_the_limit_resumes_after_the_reset(self):   # R9960 (R6493 sat until its lease ran out)
        a = self.started_idle(keep_claim=True)
        sent = len(self.rt.sent(a))
        resets = self.rec(a)['turn']['ended_t'] + 30 * 60
        self.own_turn_refused(a, resets)
        self.tick()
        rec = self.rec(a)
        self.assertEqual((rec['state'], rec.get('limit_cut'), rec['fails']), ('active', True, 0))
        self.assertEqual(self.reg().data['plan_limit']['until'], resets)
        self.tick()
        self.assertEqual(len(self.rt.sent(a)), sent)                 # nothing while the window holds
        self.now = resets + 1
        self.tick()
        new = self.rt.sent(a)[sent:]
        self.assertEqual(len(new), 1)                                # one resume, then no more
        self.assertIn('cut off by the plan usage limit', new[0]['text'])
        self.rt.finish(a)
        self.tick()
        self.tick()
        self.assertEqual(len(self.rt.sent(a)), sent + 1)             # the same report is not judged twice


class GoneTests(OperatorBase):
    def gone(self, a):
        self.rt.health_of[a] = {'ok': False, 'error': 'agent process exited'}
        return self.tick()

    def _kept_worktree(self, a, released=False, **extra):
        """R10291: give instance `a` a worktree the daemon kept (worktree_released False)."""
        from brickyard.daemon.registry import Registry
        path = os.path.join(self.fam, 'wt-' + a[:8])
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, '.git'), 'w') as fh:     # a live worktree has its .git file (else a shell, R18386-3)
            fh.write('gitdir: x\n')
        reg = Registry(self.fam)
        reg.instances[a].update(worktree={'path': path, 'repo': self.fam, 'branch': 'brickyard/' + a[:8],
                                          'base': 'master'}, worktree_released=released, **extra)
        reg.save()
        return path

    def test_cleanup_worktree_refuses_what_the_merge_queue_may_land(self):
        a = self.started_idle()
        operator.stop(self.fam, a, now=self.now)
        self.tick()
        self._kept_worktree(a, released=None)
        with self.assertRaises(operator.Conflict):
            operator.cleanup_worktree(self.fam, a, now=self.now, run=lambda *a, **k: (0, ''))
        self._kept_worktree(a, worktree_to='someone')
        with self.assertRaises(operator.Conflict):
            operator.cleanup_worktree(self.fam, a, now=self.now, run=lambda *a, **k: (0, ''))


if __name__ == '__main__':
    unittest.main()
