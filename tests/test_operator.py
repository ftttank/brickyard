"""Board R343: stopping one instance (daemon `stop`, console Stop) ends as stopped, not failed; a failed one can
be cleared from the console; a resident process that vanished says when it last answered and what it held.
Zero tokens: FakeRuntime (with a scripted health answer), temp dirs, a fixed clock.

Run: python -m unittest tests.test_operator -v   (from the repo root)
"""
import contextlib
import io
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_daemon import Base, FailingStart, win2  # noqa: E402

from brickyard.control.common import ControlError, read_jsonl  # noqa: E402
from brickyard.daemon import cli, operator  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui import actions, views  # noqa: E402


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

    def started_busy(self):
        """A started instance in its first turn, holding nothing (it let go of its item)."""
        a = self.started()
        self.board.release(self.held, a)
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
    def test_stop_idle_instance_ends_stopped_without_a_turn(self):
        a = self.started_idle()
        sent = len(self.rt.sent(a))
        r = operator.stop(self.fam, a, by='user', now=self.now)
        self.assertEqual(r['state'], 'stopping')
        self.assertEqual(self.rec(a)['state'], 'stopping')
        self.tick()
        rec = self.rec(a)
        self.assertEqual(rec['state'], 'stopped')
        self.assertEqual(rec['stop_by'], 'user')
        self.assertIn('stopped by user', rec['stop_reason'])
        self.assertEqual(len(self.rt.sent(a)), sent)         # no claims: no hand-off turn
        req = [e for e in self.log() if e['action'] == 'stop_requested' and e.get('instance') == a]
        self.assertEqual(req[0]['by'], 'user')
        self.assertNotIn('failed', [e['action'] for e in self.log() if e.get('instance') == a])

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

    def test_stop_waits_for_the_turn_in_flight(self):
        a = self.started_busy()                       # turn 1 still running
        r = operator.stop(self.fam, a, now=self.now)
        self.assertIn('turn in flight', r['message'])
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopping')
        self.rt.finish(a)
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopped')

    def test_find_by_name_tail_and_id_prefix(self):
        a = self.started_idle()
        name = self.rec(a)['name']
        tail = name.rsplit('/', 1)[-1]
        self.assertEqual(operator.find(self.reg(), tail)['id'], a)
        self.assertEqual(operator.find(self.reg(), '#' + tail.rsplit('#', 1)[-1])['id'], a)
        self.assertEqual(operator.find(self.reg(), a[:6])['id'], a)
        with self.assertRaises(ControlError):
            operator.find(self.reg(), 'nobody#99')

    def test_cli_stop(self):
        a = self.started_idle()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(['--family-dir', self.fam, 'stop', a[:8], '--why', 'keep one'])
            rc2 = cli.main(['--family-dir', self.fam, 'stop', 'nobody#99'])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn('stopping', out.getvalue())
        self.assertIn('keep one', self.rec(a)['stop_reason'])
        self.assertEqual(rc2, 4)

    def test_console_stop_route(self):
        a = self.started_idle()
        insts = views.sessions(views.Snapshot(self.fam, self.now))['workloads'][0]['instances']
        self.assertTrue([i for i in insts if i['id'] == a][0]['stoppable'])
        actions.stop_instance(self.fam, a, now=self.now)
        self.assertEqual(self.rec(a)['stop_by'], 'user')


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

    def test_own_turns_after_our_turn_are_recorded_and_shown(self):   # R7702
        a = self.started_idle(keep_claim=True)
        self.assertEqual(self.state(a), 'idle')
        ended = self.rec(a)['turn']['ended_t']
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': ended + 60, 'unsolicited_turns': 2,
                                'unsolicited_busy': False}
        self.now = ended + 120
        self.tick()
        self.assertEqual(self.rec(a)['bg'], {'t': ended + 60, 'turns': 2, 'busy': False})
        self.assertEqual(self.state(a), 'background')
        self.assertEqual(self.rec(a)['status']['bg'], {'t': ended + 60, 'turns': 2, 'busy': False})
        self.assertGreaterEqual(self.rec(a)['status']['t'], ended + 60)
        self.now = ended + 3 * 3600
        self.tick()
        self.assertEqual(self.state(a), 'idle')                           # nothing for hours: idle again
        self.rt.health_of[a]['unsolicited_busy'] = True
        self.tick()
        self.assertEqual(self.state(a), 'background')                     # one in flight counts whatever its age
        self.assertEqual(self.board.fold()[self.held]['state'], 'claimed')

    def test_jobs_left_running_at_turn_end_show_background_at_once(self):   # R7737
        a = self.started()
        # the resident stamps the job count's change inside our turn (before it ended) and says busy after it
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': self.now, 'unsolicited_turns': 0,
                                'unsolicited_busy': True, 'background_jobs': 1}
        self.rt.finish(a)
        self.tick()     # the tick that records the turn's end
        self.tick()     # the next one asks its health between turns
        self.assertEqual(self.state(a), 'background')

    def test_no_rotation_while_its_own_background_command_runs(self):   # R17952 (as R17525)
        """Its work done, the turn ends past rotate_at_tokens with `ab done` still queued in the background: no
        rotation, in the tick that records the turn's end nor later. Refused, it ends a turn of its own: rotated."""
        a = self.started()
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': self.now, 'unsolicited_turns': 0,
                                'unsolicited_busy': True, 'background_jobs': 1}
        self.rt.finish(a, context_tokens=160000)
        self.assertNotIn('rotate', self.kinds(self.tick()))
        self.assertEqual(self.state(a), 'background')
        self.assertNotIn('rotate', self.kinds(self.tick(advance=3600)))
        self.assertEqual((self.rt.sent(a), self.rec(a)['state']), ([], 'active'))
        self.rt.health_of[a].update(unsolicited_t=self.now, unsolicited_turns=1, unsolicited_busy=False,
                                    background_jobs=0)
        self.assertIn('rotate', self.kinds(self.tick()))     # its own output a moment ago does not hold it back
        self.assertIn('160k tokens', self.rt.sent(a)[-1]['text'])

    def test_background_command_that_hands_the_card_in_ends_the_instance(self):   # R17952
        a = self.started()
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': self.now, 'unsolicited_turns': 0,
                                'unsolicited_busy': True, 'background_jobs': 1}
        self.rt.finish(a, context_tokens=160000)
        self.tick()
        self.board.done(self.held, a, 'handed in')
        self.assertNotIn('rotate', self.kinds(self.tick()))
        self.assertEqual((self.rt.sent(a), self.rec(a)['state']), ([], 'stopped'))

    def test_output_before_our_turn_ended_does_not_count(self):
        a = self.started_idle(keep_claim=True)
        ended = self.rec(a)['turn']['ended_t']
        self.rt.health_of[a] = {'ok': True, 'process': True, 'unsolicited_t': ended - 5, 'unsolicited_turns': 1,
                                'unsolicited_busy': False}
        self.tick()
        self.assertNotIn('bg', self.rec(a))
        self.assertEqual(self.state(a), 'idle')
        self.assertNotIn('bg', self.rec(a)['status'])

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

    def test_own_turn_hitting_the_limit_moves_to_a_switched_account(self):   # R9960 + R1686
        self.rt.acct = 'a'
        self.rt.account = lambda: self.rt.acct
        self.rt.account_names = lambda: ['a', 'b']
        a = self.started_idle(keep_claim=True)
        self.own_turn_refused(a, self.rec(a)['turn']['ended_t'] + 3 * 3600)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)                  # a is selected and held: nothing moves
        self.rt.acct = 'b'                                           # the user switches
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        succ = self.rt.started()[1]
        self.assertEqual(succ['env'].get('AB_ACCOUNT'), 'b')
        self.assertEqual((self.rec(a)['state'], self.rec(a)['successor']), ('stopped', succ['instance']))

    def test_own_turn_cost_is_billed_when_the_instance_ends(self):   # R19758: no next turn of ours carries it
        a = self.started_idle(keep_claim=True)
        before, spent = self.rec(a).get('cost_usd') or 0, len(self.reg().data['spend'])
        self.rt.unreported_usd = lambda handle: 0.5
        self.board.done(self.held, a, 'ok')
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopped')
        self.assertEqual(self.rec(a)['cost_usd'], before + 0.5)
        new = self.reg().data['spend'][spent:]
        self.assertEqual([(s['instance'], s['usd']) for s in new], [(a, 0.5)])
        self.tick()
        self.assertEqual(self.rec(a)['cost_usd'], before + 0.5)      # once

    def test_own_turn_ok_clears_nothing_held(self):   # R9960: an own turn that went fine holds nothing
        a = self.started_idle(keep_claim=True)
        self.own_turn_refused(a, self.now + 3600)
        self.rt.health_of[a]['unsolicited_last'].update(ok=True, error=None, plan_usage_pct=40.0)
        self.tick()
        self.assertNotIn('limit_cut', self.rec(a))
        self.assertFalse(self.reg().data.get('plan_limit'))

    def test_empty_notices_after_the_refusal_keep_the_cut(self):   # R12547 (R6914 sat on another family)
        a = self.started_idle(keep_claim=True)
        sent = len(self.rt.sent(a))
        resets = self.rec(a)['turn']['ended_t'] + 30 * 60
        self.own_turn_refused(a, resets)
        self.tick()
        self.assertTrue(self.rec(a).get('limit_cut'))
        last = self.rt.health_of[a]['unsolicited_last']   # then a subagent's failure notice: 'success', ran nothing
        last.update(ok=True, error=None, num_turns=0, cost_usd=0, n=2, ended_t=last['ended_t'] + 0.1)
        self.tick()
        self.assertTrue(self.rec(a).get('limit_cut'))
        # R13056: one carrying its cut-off subagent's cost (R7127: 0.124 USD) ran no turn either
        last.update(cost_usd=0.124, n=3, ended_t=last['ended_t'] + 0.1)
        self.tick()
        self.assertTrue(self.rec(a).get('limit_cut'))
        self.now = resets + 1
        self.tick()
        new = self.rt.sent(a)[sent:]
        self.assertEqual(len(new), 1)
        self.assertIn('cut off by the plan usage limit', new[0]['text'])

    def test_question_to_the_user_open_is_waiting(self):
        a = self.started_idle(keep_claim=True)
        q = self.board.post('request', 'user', 'scripts', 'which one?', instance=a)['id']
        self.tick()
        self.assertEqual(self.state(a), 'waiting')
        self.assertEqual(self.rec(a)['status']['waiting_on'], [q])

    def test_running_turn_is_working_and_ended_says_how(self):
        a = self.started()
        self.assertEqual(self.state(a), 'working')
        operator.stop(self.fam, a, by='user', now=self.now)
        self.tick()
        st = self.rec(a)['status']
        self.assertEqual((st['state'], st.get('detail')), ('ended', self.rec(a)['state']))


class GoneTests(OperatorBase):
    def gone(self, a):
        self.rt.health_of[a] = {'ok': False, 'error': 'agent process exited'}
        return self.tick()

    def test_gone_idle_says_last_answer_and_no_claims(self):
        a = self.started_idle()
        last_ok = self.now
        acts = self.gone(a)
        rec = self.rec(a)
        self.assertEqual(rec['state'], 'failed')
        self.assertEqual(rec['gone'], {'last_ok_t': last_ok, 'claims': [], 'idle': True})
        reason = [e for e in acts if e['action'] == 'failed'][0]['reason']
        self.assertIn('last answered', reason)
        self.assertIn('no claim held', reason)

    def test_gone_holding_a_claim_names_it(self):
        a = self.started_idle(keep_claim=True)
        r = {'id': self.held}
        self.gone(a)
        self.assertEqual(self.rec(a)['gone']['claims'], [r['id']])
        self.assertIn(f'it held {r["id"]}', self.rec(a)['stop_reason'])
        with self.assertRaises(operator.Conflict):     # not a clean stop: can't be relabelled
            operator.stop(self.fam, a, now=self.now)

    def test_gone_while_stopping_is_stopped(self):
        a = self.started_busy()
        operator.stop(self.fam, a, now=self.now)       # asked mid-turn
        self.rt.finish(a)
        self.rt.health_of[a] = {'ok': False, 'error': 'agent process exited'}
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopped')
        self.assertIn('stopped by user', self.rec(a)['stop_reason'])

    def test_stop_on_failed_records_it_as_stopped(self):
        a = self.started_idle()
        self.gone(a)
        r = operator.stop(self.fam, a, by='pln-open', now=self.now)
        rec = self.rec(a)
        self.assertEqual((r['state'], rec['state'], rec['stop_by']), ('stopped', 'stopped', 'pln-open'))
        self.assertIn('resident process gone', rec['failed_reason'])

    def test_clear_hides_a_failed_session_and_its_alert(self):
        a = self.started_idle()
        self.gone(a)
        snap = views.Snapshot(self.fam, self.now)
        inst = [i for w in views.sessions(snap)['workloads'] for i in w['instances'] if i['id'] == a][0]
        self.assertTrue(inst['clearable'])
        self.assertEqual(inst['gone']['claims'], [])
        self.assertIn('failed:' + a, [x['id'] for x in views.alerts(snap)])
        with self.assertRaises(operator.Conflict):
            operator.clear(self.fam, self.rt.started()[-1]['instance'], now=self.now)   # the live replacement
        actions.clear_instance(self.fam, a, now=self.now)
        snap = views.Snapshot(self.fam, self.now)
        ids = [i['id'] for w in views.sessions(snap)['workloads'] for i in w['instances']]
        self.assertNotIn(a, ids)
        self.assertNotIn('failed:' + a, [x['id'] for x in views.alerts(snap)])
        self.assertEqual(self.rec(a)['state'], 'failed')                  # the record stays
        self.assertIn('cleared', [e['action'] for e in self.log() if e.get('instance') == a])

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

    def test_cleanup_worktree_removes_a_kept_worktree_and_branch(self):
        a = self.started_idle()
        calls = []

        def run(args, timeout=None):
            calls.append(args)
            return 0, ''
        self._kept_worktree(a)
        with self.assertRaises(operator.Conflict):     # a live instance's worktree is in use
            operator.cleanup_worktree(self.fam, a, now=self.now, run=run)
        self.assertEqual(calls, [])
        operator.stop(self.fam, a, now=self.now)
        self.tick()
        self.assertEqual(self.rec(a)['state'], 'stopped')
        path = self._kept_worktree(a)
        r = operator.cleanup_worktree(self.fam, a, now=self.now, run=run)
        self.assertIn('discarded worktree', r['message'])
        self.assertEqual([c[2:4] for c in calls], [['worktree', 'remove'], ['branch', '-D']])
        self.assertIs(self.rec(a)['worktree_released'], True)
        ev = [e for e in self.log() if e.get('instance') == a and e['action'] == 'worktree']
        self.assertEqual(ev[-1]['by'], 'user')
        self.assertEqual(calls[0][-1], path)
        self.assertTrue(operator.cleanup_worktree(self.fam, a, now=self.now, run=run)['already'])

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


class RetryStartTests(Base):
    """R18798: Clear on a failed start is that start's retry: its proposal's `actuated` record and its workload's start
    pause (R18795) go, and the next tick starts again."""

    def setUp(self):
        super().setUp()
        self.board.post('request', 'scripts', 'user', 'task')

    def failed(self):
        return [r for r in self.reg().data['instances'].values() if r['state'] == 'failed']

    def test_clear_retries_a_start_that_launched_nothing(self):
        rt = FailingStart(OSError('exe missing'))
        self.tick(rt=rt)
        self.tick(rt=rt)
        (bad,) = self.failed()
        self.assertEqual(self.reg().data['actuated'][bad['proposal']].get('skipped'), 'its start launched nothing')
        self.tick()
        self.assertEqual(self.rt.started(), [])          # skipped, as on 12-22, however often it is woken
        r = operator.clear(self.fam, bad['id'], now=self.now)
        self.assertIn('retrying the start', r['message'])
        self.assertNotIn(bad['proposal'], self.reg().data['actuated'])
        acts = read_jsonl(os.path.join(self.fam, '_runtime', 'actions.jsonl'))
        self.assertTrue([e for e in acts if e['action'] == 'cleared' and e.get('id') == bad['proposal']])
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)

    def test_clear_lifts_a_start_pause(self):
        self.tick(rt=FailingStart(win2()))
        (bad,) = self.failed()
        self.assertIn('scripts', self.reg().data['start_paused'])
        actions.clear_instance(self.fam, bad['id'], now=self.now)      # the console's Clear
        self.assertNotIn('scripts', self.reg().data['start_paused'])
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)

    def test_clear_of_an_already_cleared_failed_start_still_retries(self):
        self.tick(rt=FailingStart(win2()))
        (bad,) = self.failed()
        operator.clear(self.fam, bad['id'], now=self.now)
        reg = self.reg()
        reg.data['start_paused'] = {'scripts': {'t': self.now, 'err': 'x', 'auto': False}}
        reg.save()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['--family-dir', self.fam, 'clear', bad['id']]), 0)   # the CLI's way
        self.assertIn('retrying the start', out.getvalue())
        self.assertNotIn('scripts', self.reg().data['start_paused'])

    def test_clear_of_another_failure_does_not_touch_starts(self):
        self.tick(rt=FailingStart(win2()))
        (bad,) = self.failed()
        reg = self.reg()
        reg.data['instances'][bad['id']]['stop_reason'] = 'process is gone'
        reg.save()
        r = operator.clear(self.fam, bad['id'], now=self.now)
        self.assertNotIn('retry', r['message'])
        self.assertIn('scripts', self.reg().data['start_paused'])


if __name__ == '__main__':
    unittest.main()
