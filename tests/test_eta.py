"""R652: expected / elapsed in the console, slow vs stuck past it; R4440: no estimates, eta_default only."""
import contextlib
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import cli, eta  # noqa: E402
from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.daemon.policy import load_policy  # noqa: E402
from brickyard.ui import views  # noqa: E402
from polfile import write_policy  # noqa: E402

SPEC = """# fam
## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 2 | `scripts/` | shared scripts |
| me | long | human | running | 1 | | the user |
"""
T0 = 1_800_000_000.0


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def make_family(root, policy=None):
    fdir = os.path.join(root, '.planning', 'fam')
    os.makedirs(fdir)
    with open(os.path.join(fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
        fh.write(SPEC)
    if policy is not None:
        write_policy(fdir, policy)
    Board(os.path.join(fdir, '_board')).ensure()
    return fdir


class GradeTest(unittest.TestCase):
    def it(self, **kw):
        d = {'state': 'claimed', 'claim_t': 1000.0, 'waiting': None}
        d.update(kw)
        return d

    def grade(self, now, **kw):
        return eta.grade(self.it(), now, default_eta_s=300, **kw)

    def test_levels(self):
        self.assertEqual(self.grade(1200)['level'], 'ok')
        self.assertEqual(self.grade(1500)['level'], 'over')                  # 500s > 300s, < 2x
        g = self.grade(1700, last_t=1650)                                    # 700s > 600s, active 50s ago
        self.assertEqual((g['level'], g['quiet_s']), ('slow', 50))
        self.assertEqual(self.grade(1700, last_t=1000)['level'], 'stuck')    # quiet 700s >= 600s
        self.assertEqual(self.grade(1700)['level'], 'stuck')                 # nothing since the claim

    def test_old_estimates_are_ignored(self):   # R4440: claim / eta events of older boards carry eta_s
        g = eta.grade(self.it(eta_s=5000.0, eta_t=1400.0), 1700, default_eta_s=300)
        self.assertEqual((g['eta_s'], g['level']), (300, 'stuck'))
        self.assertNotIn('estimated', g)

    def test_not_graded(self):
        self.assertIsNone(eta.grade(self.it(state='open'), 5000))
        self.assertIsNone(eta.grade(self.it(waiting={'on': ['user']}), 5000))

    def test_fmt(self):
        self.assertEqual([eta.fmt(x) for x in (5, 300, 3900)], ['5s', '5m', '1h05m'])


class BoardEtaTest(unittest.TestCase):
    """R4440: `ab eta`, `claim --eta` and the after-`ab` checkpoint are gone."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.b = Board(os.path.join(self.tmp.name, 'b'), clock=self.clock)
        self.b.ensure()
        self.id = self.b.post('request', 'w', 'user', 'do it')['id']

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(['--board', self.b.root, '--as', 'w', '--instance', 'i1', *args])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue() + err.getvalue()

    def test_gone(self):
        self.assertFalse(hasattr(self.b, 'eta'))
        self.assertFalse(hasattr(eta, 'checkpoint_hint'))
        self.assertNotEqual(self.run_cli('claim', self.id, '--eta', '5m')[0], 0)
        self.assertNotEqual(self.run_cli('eta', self.id, '5m')[0], 0)

    def test_old_eta_events_fold(self):   # an older board's events still fold
        self.b.append({'op': 'claim', 'id': self.id, 'by': 'w', 'instance': 'i1', 'lease_s': 600, 'eta_s': 300})
        self.b.append({'op': 'eta', 'id': self.id, 'by': 'w', 'instance': 'i1', 'eta_s': 600})
        it = self.b.fold()[self.id]
        self.assertEqual(it['state'], 'claimed')
        self.assertNotIn('eta_s', it)

    def test_no_checkpoint_after_ab_calls(self):
        import time
        self.clock.t = time.time() - 5000                    # claimed long ago
        self.b.claim(self.id, 'w', 'i1')
        code, out = self.run_cli('note', self.id, '--text', 'still going')
        self.assertEqual(code, 0, out)
        self.assertNotIn('checkpoint', out)


class BriefTest(unittest.TestCase):
    def test_brief_claim_without_eta(self):
        from brickyard.daemon import briefs
        with tempfile.TemporaryDirectory() as d:
            text = briefs.peer_brief(load_policy(d), {'ab': 'ab', 'handoff': 'hb'}, [], 'fam', 'fam', '/b', '/plan')
        self.assertNotIn('ab claim <id>', text)    # R7216: the daemon claims for it; no self-claim step
        self.assertIn('`ab` in this brief stands for `ab --board "/b" --as fam`', text)   # R381: spelled out once
        self.assertNotIn('--eta', text)
        self.assertNotIn('ab eta', text)                               # R4440: gone
        self.assertIn('ab show <id>', text)
        self.assertIn('ab post --to fam --parent <id>', text)          # R913: a big item is split
        self.assertNotIn('ab wait <id> --on children', text)            # R6275 (#13): `ab post` prints it
        self.assertNotIn('{ab}', text)


class PolicyTest(unittest.TestCase):
    def test_settings(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(eta.settings(load_policy(d)), (600.0, 2.0, 600.0))   # R2787: AI-paced 10m
            write_policy(d, {'eta_default': '5m', 'eta_overrun': 3, 'eta_quiet': '2m'})
            self.assertEqual(eta.settings(load_policy(d)), (300.0, 3.0, 120.0))


class ConsoleEtaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'eta_quiet': '10m', 'eta_overrun': 2, 'eta_default': '5m'})
        self.clock = Clock()
        self.b = Board(os.path.join(self.fdir, '_board'), clock=self.clock)
        self.id = self.b.post('request', 'scripts', 'user', 'fix the retry')['id']
        self.b.claim(self.id, 'scripts', 'inst-1')

    def tearDown(self):
        self.tmp.cleanup()

    def snap(self, dt):
        return views.Snapshot(self.fdir, now=T0 + dt)

    def card(self, snap):
        return next(c for c in views.tasks(snap)['tasks'] if c['id'] == self.id)

    def eta_alerts(self, snap):
        return [w for w in views.waiting(snap)['items'] if str(w.get('id', '')).startswith('eta:')]

    def test_card_shows_expected_and_elapsed(self):
        s = self.snap(120)
        e = self.card(s)['claim']['eta']
        self.assertEqual((e['eta_s'], s.now - e['claim_t'], e['level']), (300, 120, 'ok'))
        self.assertNotIn('elapsed_s', e)   # R1236: the page counts it from claim_t (nothing clock-derived in the state)
        self.assertEqual(self.eta_alerts(s), [])

    def test_stuck_is_a_counted_alert(self):
        s = self.snap(900)                                     # 3x the estimate, nothing since the claim
        self.assertEqual(self.card(s)['claim']['eta']['level'], 'stuck')
        w = views.waiting(s)
        [a] = [x for x in w['items'] if x.get('id') == f'eta:{self.id}']
        self.assertEqual((a['type'], a['level'], a['instance'], a['item']), ('alert', 'warn', 'inst-1', self.id))
        self.assertIn('may be stuck', a['title'])
        self.assertGreaterEqual(w['count'], 1)

    def test_recent_activity_is_slow_not_stuck(self):
        self.clock.t = T0 + 850
        self.b.touch('inst-1')                                 # any `ab` call by the instance
        s = self.snap(900)
        self.assertEqual(self.card(s)['claim']['eta']['level'], 'slow')
        [a] = self.eta_alerts(s)
        self.assertEqual(a['level'], 'info')
        self.assertIn('still active', a['title'])

    def test_runtime_output_counts_as_activity(self):
        class RT:
            def last_output_t(self, handle):
                return T0 + 880

        from brickyard.daemon.registry import Registry
        reg = Registry(self.fdir)
        reg.instances['inst-1'] = {'id': 'inst-1', 'workload': 'scripts', 'state': 'active', 'handle': {'x': 1}}
        s = self.snap(900)
        s.reg = reg
        s.runtime = RT()
        self.assertEqual(views.eta_of(s, self.b.fold()[self.id])['level'], 'slow')

    def _check(self):   # what daemon/core.py Tick.eta_checks posts
        self.clock.t = T0 + 700
        return self.b.post('request', 'scripts', 'daemon', f'check on {self.id}: 11m vs eta 5m, stuck', 'look',
                           refs=[self.id])['id']

    def test_alert_names_its_check_and_its_state(self):   # R4975
        cid = self._check()
        [a] = self.eta_alerts(self.snap(900))
        self.assertEqual((a['check']['id'], a['check']['state'], a['level'], a['checked']), (cid, 'queued', 'warn', False))
        self.assertIn(f'Check {cid} queued', a['reason'])
        self.b.claim(cid, 'scripts', 'inst-2')
        [a] = self.eta_alerts(self.snap(900))
        self.assertEqual(a['check']['state'], 'checking')

    def test_progressing_verdict_turns_it_into_a_grey_line(self):   # R4975
        cid = self._check()
        self.b.claim(cid, 'scripts', 'inst-2')
        self.clock.t = T0 + 800
        self.b.touch('inst-1')
        self.b.done(cid, 'inst-2', 'progressing: running 491 tests')
        w = views.waiting(self.snap(900))
        [a] = [x for x in w['items'] if x.get('id') == f'eta:{self.id}']
        self.assertEqual((a['level'], a['checked'], a['check']['state']), ('info', True, 'progressing'))
        self.assertIn(f'checked by {cid}: progressing', a['title'])
        self.assertIn('491 tests', a['reason'])
        self.assertNotIn(f'eta:{self.id}', [x['id'] for x in w['items'] if x['type'] == 'alert' and x['level'] == 'warn'])
        [a] = self.eta_alerts(self.snap(800 + 700))         # silent for eta_quiet since the verdict: alert again
        self.assertEqual((a['level'], a['checked']), ('warn', False))

    def test_check_that_asked_you_points_at_the_question(self):   # R4975
        cid = self._check()
        self.b.claim(cid, 'scripts', 'inst-2')
        qid = self.b.post('request', 'user', 'scripts', 'stop it?', refs=[self.id])['id']
        self.b.done(cid, 'inst-2', 'stuck; asked')
        [a] = self.eta_alerts(self.snap(900))
        self.assertEqual((a['check']['state'], a['check']['question'], a['level']), ('asked', qid, 'warn'))

    def test_plan_limit_hold_no_alert_and_counts_from_resume(self):   # R7217
        from brickyard.daemon.registry import Registry
        reg = Registry(self.fdir)
        reg.instances['inst-1'] = {'id': 'inst-1', 'workload': 'scripts', 'state': 'active', 'limit_cut': True}
        reg.save()
        s = self.snap(900)
        self.assertIsNone(self.card(s)['claim']['eta'])
        self.assertEqual(self.eta_alerts(s), [])
        reg.instances['inst-1'].pop('limit_cut')
        reg.data['eta_held'] = {self.id: {'claim_t': self.b.fold()[self.id]['claim_t'], 't': T0 + 800}}
        reg.save()
        s = self.snap(900)
        e = self.card(s)['claim']['eta']
        self.assertEqual((e['claim_t'], e['level']), (T0 + 800, 'ok'))
        self.assertEqual(self.eta_alerts(s), [])

    def test_done_or_waiting_is_not_graded(self):
        self.b.wait(self.id, 'inst-1', ['user'], 'x\n怎么验证: y')
        self.assertEqual(self.eta_alerts(self.snap(5000)), [])


class DaemonEtaCheckTest(unittest.TestCase):
    """R329: stuck -> the daemon posts one check card per claim to the same workload (R8249: slow does not)."""

    def setUp(self):
        from brickyard.daemon.registry import Registry
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'eta_quiet': '10m', 'eta_overrun': 2, 'max_total': 0, 'eta_default': '5m'})
        self.clock = Clock()
        self.b = Board(os.path.join(self.fdir, '_board'), clock=self.clock)
        self.id = self.b.post('request', 'scripts', 'user', 'fix the retry')['id']
        self.b.claim(self.id, 'scripts', 'inst-1')
        reg = Registry(self.fdir)
        reg.instances['inst-1'] = {'id': 'inst-1', 'name': 'scripts-1', 'workload': 'scripts', 'state': 'active',
                                   'turn': {}, 'worktree': {'path': '/wt/x'}}
        reg.save()

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, dt):
        from brickyard.daemon.core import Tick
        from brickyard.runtime import FakeRuntime
        t = Tick(self.fdir, FakeRuntime(), now=T0 + dt)
        t.refresh_board()
        t.eta_checks()
        t.save()
        return t

    def checks(self):
        return [i for i in Board(self.b.root).fold().values() if i['from'] == 'daemon' and i['kind'] == 'request']

    def test_one_check_per_claim(self):
        self.tick(500)                                         # over, not past 2x: nothing
        self.assertEqual(self.checks(), [])
        t = self.tick(900)                                     # stuck
        [c] = self.checks()
        self.assertEqual((c['to'], c['refs']), ('scripts', [self.id]))
        self.assertIn(f'check on {self.id}', c['title'])
        self.assertIn('silent for', c['body'])
        self.assertIn('git -C /wt/x', c['body'])
        self.assertIs(c['modify'], False)                      # R8894: a read-only check, stated when posted
        self.assertTrue(any(a['action'] == 'eta_check' for a in t.actions))
        self.assertIn(c['id'], Board(self.b.root).fold()[self.id]['notes'][-1]['text'])
        self.b.claim(c['id'], 'scripts', 'inst-1')             # the check itself running long is not checked
        self.tick(5000)
        self.assertEqual(len(self.checks()), 1)

    def test_slow_gets_no_check(self):   # R8249 (R8215: slow checks were false alarms)
        from brickyard.daemon.registry import Registry
        reg = Registry(self.fdir)
        reg.instances['inst-1']['turn'] = {'started_t': T0 + 800}   # active 100s ago: slow, not stuck
        reg.save()
        self.tick(900)
        self.assertEqual(self.checks(), [])
        self.tick(800 + 700)                                   # silent 700s >= eta_quiet 10m: stuck now
        [c] = self.checks()
        self.assertIn('stuck', c['title'])

    def _hold(self, until=None, cut=None, account=None):
        from brickyard.daemon.registry import Registry
        reg = Registry(self.fdir)
        reg.data['plan_limit'] = None if until is None else {'since': T0, 'until': T0 + until, 'error': 'limit',
                                                             'instance': 'inst-1', 'account': account}
        if cut is not None:
            reg.instances['inst-1']['limit_cut'] = cut
        reg.save()

    def test_plan_limit_hold_stops_the_clock(self):   # R7217 (R7183: 6 of 12 checks were such holds)
        self._hold(until=3000)
        self.tick(900)                                         # past 2x, but its account is held: no check
        self.tick(2900)
        self.assertEqual(self.checks(), [])
        self._hold(until=None, cut=True)                       # window reset, resume turn not delivered yet
        self.tick(3100)
        self.assertEqual(self.checks(), [])
        self._hold(until=None, cut=False)                      # resumed: time counts from the last held tick
        self.tick(3100 + 500)                                  # 500s since the resume: over, not past 2x
        self.assertEqual(self.checks(), [])
        self.tick(3100 + 700)                                  # 700s > 2 x 5m: checked as usual
        [c] = self.checks()
        self.assertIn('11m vs eta 5m', c['title'])

    def test_hold_of_another_account_does_not_stop_the_clock(self):
        self._hold(until=3000, account='other')
        self.tick(900)
        self.assertEqual(len(self.checks()), 1)

    def test_off_and_waiting(self):
        write_policy(self.fdir, {'eta_check': False, 'max_total': 0})
        self.tick(5000)
        self.assertEqual(self.checks(), [])

    # R6127 (expert-family R1310/R1313): the user's Stop on the checker's question stops the instance itself
    def _stop_tick(self, dt, rt):
        from brickyard.daemon.core import Tick
        t = Tick(self.fdir, rt, now=T0 + dt)
        t.refresh_board()
        t.live = {}
        t.stuck_stops()
        t.save()
        return t

    def _ask(self, answer, **kw):
        self.clock.t = T0 + 950                              # asked after the check was posted (T0 + 900)
        q =self.b.post('request', 'user', 'scripts', 'R? looks stuck: stop it?', refs=[self.id],
                        options=[{'key': 'stop', 'label': 'Stop'}, {'key': 'run', 'label': 'Let it run'}], **kw)['id']
        self.b.done(q, 'user', answer, force=True)
        return q

    def _rt(self):
        from brickyard.daemon.registry import Registry
        from brickyard.runtime import FakeRuntime
        rt = FakeRuntime()
        rt.turns['inst-1'] = {'running': True}           # a turn hung on a usage limit: it never ends by itself
        reg = Registry(self.fdir)
        reg.instances['inst-1'].update(handle={'instance': 'inst-1'}, worktree=None, turn={'running': True})
        reg.save()
        return rt

    def test_stop_answer_stops_the_instance_and_requeues(self):
        self.tick(900)
        [c] = self.checks()
        self.assertIn('--type stuck_stop', c['body'])
        self.assertIn('"stop|', c['body'])
        rt = self._rt()
        q = self._ask('stop: 停掉它', type='stuck_stop')
        t = self._stop_tick(1000, rt)
        from brickyard.daemon.registry import Registry
        rec = Registry(self.fdir).instances['inst-1']
        self.assertEqual((rec['state'], rec['stop_by'], rec['turn']['running']), ('stopped', 'user', False))
        self.assertIn({'op': 'stop', 'instance': 'inst-1'}, rt.calls)
        items = Board(self.b.root).fold()
        self.assertEqual(items[self.id]['state'], 'open')
        self.assertIn('Stop', items[q]['notes'][-1]['text'])
        self.assertTrue(any(a['action'] == 'stuck_stop' for a in t.actions))
        self.assertEqual(Registry(self.fdir).data['eta_check_of'], {})

    def test_stop_answer_without_type_is_still_recognised(self):   # R1313 had no type
        self.tick(900)
        rt = self._rt()
        self._ask('stop')
        self._stop_tick(1000, rt)
        self.assertEqual(Board(self.b.root).fold()[self.id]['state'], 'open')

    def test_run_answer_or_a_new_claim_stops_nothing(self):
        self.tick(900)
        rt = self._rt()
        self._ask('run')
        self._stop_tick(1000, rt)
        self.assertEqual(Board(self.b.root).fold()[self.id]['state'], 'claimed')
        self.b.release(self.id, 'inst-1')                  # its claim ended; a later Stop must not touch the new one
        self.b.claim(self.id, 'scripts', 'inst-1')
        self._ask('stop')
        self._stop_tick(1100, rt)
        self.assertEqual(Board(self.b.root).fold()[self.id]['state'], 'claimed')
        self.assertNotIn({'op': 'stop', 'instance': 'inst-1'}, rt.calls)

    def test_open_stop_question_closed_once_item_moved_on(self):   # R6401/R6406 (R6387, R6358 stayed open)
        self.tick(900)
        self.clock.t = T0 + 950
        q = self.b.post('request', 'user', 'scripts', 'looks stuck: stop it?', refs=[self.id], type='stuck_stop',
                        options=[{'key': 'stop', 'label': 'Stop'}, {'key': 'run', 'label': 'Let it run'}])['id']
        other = self.b.post('request', 'user', 'scripts', 'unrelated question', refs=[self.id],
                            options=[{'key': 'a', 'label': 'A'}])['id']
        rt = self._rt()
        self._stop_tick(1000, rt)                          # still claimed: the question stays
        self.assertEqual(Board(self.b.root).fold()[q]['state'], 'open')
        self.b.done(self.id, 'inst-1', 'finished after all')
        t = self._stop_tick(1100, rt)
        items = Board(self.b.root).fold()
        self.assertEqual(items[q]['state'], 'cancelled')
        self.assertIn(f'{self.id} 已经 done', str(items[q]))
        self.assertEqual(items[other]['state'], 'open')
        self.assertNotIn({'op': 'stop', 'instance': 'inst-1'}, rt.calls)
        self.assertTrue(any(a['action'] == 'stuck_stop' and a.get('id') == q for a in t.actions))


if __name__ == '__main__':
    unittest.main()
