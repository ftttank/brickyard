"""R10651 (R10370-3): the run loop's tick runs only the steps whose events fired (daemon/clocks.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.daemon import clocks, core, headclock, mergequeue  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from test_daemon import Base  # noqa: E402

NO_DEADLINE = float('inf')     # R11189: headclock.join waits until the head thread is idle, never gives up
GIT_HEAVY = ('wait_commits', 'restart_waits', 'merge_landings', 'kept_procs', 'stale_merges', 'deadline_waits')
EVENT_STEPS = {name for name, trig in clocks.STEPS if trig is not clocks.ALWAYS}


class GatedTickTests(Base):
    def gtick(self, advance=10.0):
        """-> the steps the tick ran, the head steps it handed to the head thread included (R10866)."""
        self.now += advance
        tick(self.fam, self.rt, now=self.now, gated=True)
        self.assertTrue(headclock.join(self.fam, NO_DEADLINE))
        return set(core.LAST_PHASES['phases']) | set(core.LAST_PHASES.get('head') or ())

    def tearDown(self):
        headclock.join(self.fam, NO_DEADLINE)
        headclock.forget(self.fam)
        clocks.STATE.pop(clocks._key(self.fam), None)
        super().tearDown()

    def test_first_tick_runs_every_step_then_a_quiet_tick_skips_the_event_steps(self):
        first = self.gtick()
        self.assertTrue({'wait_commits', 'restart_waits', 'merge_landings', 'kept_procs', 'cancelled_claims'} <= first)
        quiet = self.gtick()
        self.assertFalse(quiet & set(GIT_HEAVY + ('cancelled_claims', 'wakes', 'rotations', 'denials')), quiet)
        self.assertIn('proposals', quiet)          # dispatch runs in every tick
        self.assertIn('compact_board', quiet)      # self-timed upkeep keeps its own period

    def test_board_change_runs_the_board_steps_only(self):
        self.gtick()
        self.gtick()
        self.board.post('request', 'user', 'scripts', 'a question')
        ran = self.gtick()
        self.assertTrue({'cancelled_claims', 'wakes', 'orphan_replies', 'user_waits', 'gate_waits'} <= ran, ran)
        self.assertFalse(ran & {'wait_commits', 'restart_waits', 'denials'}, ran)   # R14987: kept_procs is a board step

    def test_sweep_runs_no_step_only_the_selfcheck(self):
        """R14987: the watchdog wake (clocks.SWEEP_S) is no step's trigger: it runs the self-check only."""
        self.gtick()
        self.gtick()
        self.assertFalse(set(GIT_HEAVY) & self.gtick(advance=301.0))
        ran = self.gtick(advance=3600.0)
        self.assertIn('selfcheck', ran)
        self.assertFalse(ran & EVENT_STEPS, ran)

    def quiet(self):
        self.gtick()
        self.gtick()

    def event_steps_after(self, emit, advance=10.0):
        self.quiet()
        emit()
        return self.gtick(advance=advance) & EVENT_STEPS

    def expected(self, trigger):
        return {name for name, trig in clocks.STEPS if trig is not clocks.ALWAYS and trigger in trig}

    def test_each_step_runs_on_each_of_its_events_alone(self):
        """R14987 (R14491): only the event a step's input changes with -> that step runs in the gated tick, and the
        steps without that trigger do not."""
        from brickyard.resident import TURN_POKE_FILE, write_turn_poke
        from brickyard.daemon import console
        from brickyard.daemon.registry import runtime_dir
        rt = runtime_dir(self.fam)

        def control():
            with open(os.path.join(rt, 'rewinds.json'), 'w', encoding='utf-8') as fh:
                fh.write('{}\n')

        def head():
            with open(console.record_path(self.fam), 'w', encoding='utf-8') as fh:
                fh.write('{"x": %r}\n' % self.now)
        emits = {clocks.BOARD: lambda: self.board.post('request', 'user', 'scripts', 'a question'),
                 clocks.TURN: lambda: write_turn_poke(os.path.join(rt, TURN_POKE_FILE)),
                 clocks.CONTROL: control, clocks.HEAD: head}
        for trigger, emit in emits.items():
            with self.subTest(trigger=trigger):
                self.assertEqual(self.event_steps_after(emit), self.expected(trigger))

    def head_event_during_a_tick(self, emit):
        """-> the event steps of the tick after, when `emit()` happened once the tick had read what fired."""
        real = clocks.fired

        def fired(*a, **k):
            out = real(*a, **k)
            emit()
            return out
        self.quiet()
        before = clocks.head_token(self.fam)
        with mock.patch.object(clocks, 'fired', fired):
            self.assertNotIn('merge_landings', self.gtick())
        # the run loop does not sleep on it either
        self.assertNotEqual(clocks.wake_token(self.fam)[1], clocks.wake_base(self.fam, before)[1])
        ran = self.gtick() & EVENT_STEPS
        self.assertFalse(self.gtick() & EVENT_STEPS)        # seen once
        return ran

    def test_a_train_that_ends_during_a_tick_is_the_next_ticks_event(self):
        """R19594 (R19374: six minutes without a step after a merge): the tick recorded the train as seen."""
        def end():
            mergequeue.RUNNER.ended += 1
        self.assertEqual(self.head_event_during_a_tick(end), self.expected(clocks.HEAD))

    def test_a_console_restart_during_a_tick_is_the_next_ticks_event(self):
        from brickyard.daemon import console

        def restart():
            with open(console.record_path(self.fam), 'w', encoding='utf-8') as fh:
                fh.write('{"x": 1}\n')
        self.assertEqual(self.head_event_during_a_tick(restart), self.expected(clocks.HEAD))

    def test_each_due_step_runs_when_its_moment_comes(self):
        saved = clocks.due_moments
        want = self.expected(clocks.DUE)
        try:
            self.quiet()
            clocks.due_moments = lambda t: {name: t.now + 5.0 for name in want}
            self.gtick()                    # keeps the moments
            self.assertEqual(self.gtick(advance=10.0) & EVENT_STEPS, want)
        finally:
            clocks.due_moments = saved

    def test_turn_end_alone_runs_merges(self):
        """R14491 (R14384-1): only a turn end, while a branch could be merged: the merge step runs."""
        from brickyard.resident import TURN_POKE_FILE, write_turn_poke
        from brickyard.daemon.registry import runtime_dir
        ran = self.event_steps_after(lambda: write_turn_poke(os.path.join(runtime_dir(self.fam), TURN_POKE_FILE)))
        self.assertIn('merges', ran)

    def test_no_step_depends_on_the_sweep(self):
        for name, trig in clocks.STEPS:
            self.assertTrue(trig is clocks.ALWAYS or (set(trig) - {clocks.SWEEP}), name)
        self.assertNotIn(clocks.SWEEP, clocks.FULL)

    def test_turn_end_runs_the_turn_steps(self):
        from brickyard.resident import TURN_POKE_FILE, write_turn_poke
        from brickyard.daemon.registry import runtime_dir
        self.gtick()
        self.gtick()
        write_turn_poke(os.path.join(runtime_dir(self.fam), TURN_POKE_FILE))
        ran = self.gtick()
        self.assertTrue({'rotations', 'denials', 'stopping', 'instance_status'} <= ran, ran)
        self.assertNotIn('wait_commits', ran)

    def test_held_action_of_a_skipped_step_is_kept(self):
        self.gtick()
        reg = self.reg()
        reg.set_held('wake:scripts', 'spend_over_budget', 'wake scripts', self.now)
        reg.save()
        self.gtick()                               # the registry changed (control): wakes runs, holds nothing
        reg = self.reg()
        reg.set_held('wake:scripts', 'spend_over_budget', 'wake scripts', self.now)
        reg.save()
        clocks.record(self.fam, self.now, self.board.last_seq(), clocks.STATE[clocks._key(self.fam)]['turn'],
                      clocks.head_mark(self.fam, self.board.fold()), set(), {})     # this write as if the daemon's own: nothing fired
        self.gtick()
        self.assertIn('wake:scripts', self.reg().data['held'])

    def test_head_steps_are_planned_in_the_head_thread_and_written_by_the_next_tick(self):
        """R10866: a gated tick hands merge_landings / wait_commits / restart_waits to the head thread and does
        not wait for it; the plan is written (apply) at the start of the next tick, not in the thread."""
        import threading
        gate, applied, planned_in = threading.Event(), [], []

        def plan(view):
            planned_in.append(threading.current_thread().name)
            gate.wait()                 # R11189: no deadline, released below or in finally
            return {'n': 1}
        saved = dict(headclock.PLANS), dict(headclock.APPLIES)
        try:
            for name in headclock.STEPS:
                headclock.PLANS[name] = plan
                headclock.APPLIES[name] = lambda t, p, name=name: applied.append(
                    (name, threading.current_thread().name, type(t).__name__))
            self.now += 10.0
            tick(self.fam, self.rt, now=self.now, gated=True)           # first tick: every step fires
            self.assertEqual(set(core.LAST_PHASES['head']), set(headclock.STEPS))
            self.assertFalse(set(headclock.STEPS) & set(core.LAST_PHASES['phases']))   # not run in the tick
            self.assertTrue(headclock.busy(self.fam))                    # the tick returned while it plans
            base = clocks.wake_base(self.fam, clocks.head_token(self.fam))   # what the run loop reads after the tick
            self.assertEqual(clocks.wake_token(self.fam)[2], base[2])    # nothing finished yet: no wake
            gate.set()
            self.assertTrue(headclock.join(self.fam, NO_DEADLINE))
            self.assertNotEqual(clocks.wake_token(self.fam)[2], base[2])   # a finished plan wakes the run loop
            self.assertEqual(applied, [])
            self.now += 10.0
            tick(self.fam, self.rt, now=self.now, gated=True)
            self.assertEqual([a[0] for a in applied], list(headclock.STEPS))
            self.assertEqual({a[1:] for a in applied}, {(threading.main_thread().name, 'Tick')})
            self.assertEqual(set(planned_in), {'head-clock'})
        finally:
            gate.set()
            headclock.join(self.fam, NO_DEADLINE)
            headclock.PLANS.update(saved[0])
            headclock.APPLIES.update(saved[1])

    def test_ungated_tick_runs_every_step(self):
        self.tick()
        self.tick()
        self.assertTrue(set(GIT_HEAVY) <= set(core.LAST_PHASES['phases']))


class RunsTests(unittest.TestCase):
    def test_due_step_runs_once_due(self):
        self.assertFalse(clocks.runs('deadline_waits', set(), due=100.0, now=99.0))
        self.assertTrue(clocks.runs('deadline_waits', set(), due=100.0, now=100.0))
        self.assertFalse(clocks.runs('deadline_waits', set(), due=None, now=100.0))
        self.assertFalse(clocks.runs('wait_commits', {clocks.BOARD}, now=1.0))
        self.assertTrue(clocks.runs('wait_commits', {clocks.HEAD}, now=1.0))
        self.assertFalse(clocks.runs('kept_procs', {clocks.SWEEP}, now=1.0))     # R14987: the sweep runs no step
        self.assertTrue(clocks.runs('kept_procs', {clocks.TURN}, now=1.0))
        self.assertTrue(clocks.runs('merges', {clocks.TURN}, now=1.0))          # R14491
        self.assertTrue(clocks.runs('kept_procs', {clocks.STARTUP}, now=1.0))
        self.assertTrue(clocks.runs('proposals', set(), now=1.0))

    def tick_like(self, items=(), instances=(), data=None, rt=None):
        from types import SimpleNamespace
        recs = {r['id']: r for r in instances}
        reg = SimpleNamespace(data=data or {}, instances=recs, active=lambda: list(recs.values()))
        return SimpleNamespace(now=1000.0, pol={}, items={it['id']: it for it in items}, reg=reg, STALE_EVERY=600,
                               rt=rt or SimpleNamespace())

    def test_due_moments_of_the_steps_that_ran_only_on_the_sweep(self):
        """R14987: eta_holds (the plan limit's reset), gate_waits (a recheck's deadline, counts of other families),
        kept_procs (a pid that can not be waited on) and the idle health checks get moments of their own."""
        from types import SimpleNamespace
        t = self.tick_like(
            items=[{'id': 'R1', 'seq': 1, 'state': 'claimed', 'instance': 'i1'},
                   {'id': 'R2', 'seq': 2, 'state': 'done', 'recheck': {'on': ['count:board:3'], 't': 100.0,
                                                                         'deadline_s': 50000}}],
            instances=[{'id': 'i1', 'state': 'active', 'turn': {'running': False}, 'limit_cut': True}],
            data={'plan_limit': {'until': 5000.0}, 'gate_waits_t': 900.0, 'kept_unwatched': True, 'kept_procs_t': 800.0,
                  'health_t': 700.0},
            rt=SimpleNamespace(health=lambda h: None))
        due = clocks.due_moments(t)
        self.assertEqual(due['eta_holds'], 5000.0)
        self.assertEqual(due['gate_waits'], 900.0 + clocks.COUNT_EVERY)          # sooner than the deadline
        self.assertEqual(due['kept_procs'], 800.0 + clocks.KEPT_POLL)
        self.assertEqual(due[clocks.HEALTH_DUE], 700.0 + clocks.HEALTH_EVERY)
        t.reg.instances['i1']['health_misses'] = 1
        self.assertEqual(clocks.due_moments(t)[clocks.HEALTH_DUE], 700.0 + clocks.HEALTH_RETRY)
        t.items['R2']['recheck'] = {'on': ['merges:2'], 't': 100.0, 'deadline_s': 600}
        self.assertEqual(clocks.due_moments(t)['gate_waits'], 700.0)             # the recheck's own deadline
        quiet = self.tick_like(instances=[{'id': 'i1', 'state': 'active', 'turn': {'running': True}}])
        self.assertEqual(clocks.due_moments(quiet), {})

    def test_executor_due_moments_are_its_own_steps_and_the_leases(self):
        """R15611: the owner executor wakes for its own steps' moments and the lease renewal, not the daemon's."""
        from brickyard.daemon.boardport import HEARTBEAT_S
        t = self.tick_like(items=[{'id': 'R1', 'seq': 1, 'state': 'claimed',
                                   'waiting': {'pending': ['x'], 't': 100.0, 'deadline_s': 50}}],
                           instances=[{'id': 'i1', 'state': 'active', 'turn': {'running': True}}],
                           data={'heartbeat_t': 900.0})
        self.assertIn('deadline_waits', clocks.due_moments(t))
        due = clocks.executor_due_moments(t)
        self.assertEqual(due, {'heartbeats': 900.0 + HEARTBEAT_S})
        t.reg.data['heartbeat_t'] = 0.0                                          # the last renewal failed
        self.assertEqual(clocks.executor_due_moments(t)['heartbeats'], 1000.0 + clocks.HEARTBEAT_RETRY)
        self.assertEqual(clocks.executor_due_moments(self.tick_like()), {})
        self.assertTrue(clocks.runs('heartbeats', set(), due=5.0, now=5.0))
        self.assertFalse(clocks.runs('heartbeats', {clocks.BOARD, clocks.TURN}, now=1.0))
        self.assertTrue(clocks.runs('executor_starts', set(), now=1.0))       # the dispatch: every tick

    def test_a_members_unstarted_ready_card_gets_a_moment(self):
        """R18251: what held a ready card may end without ringing the member's machine: start_retry."""
        def due(ready=('scripts',), limit=None, over=False, running=0, cap=2):
            t = self.tick_like(instances=[{'id': f'i{n}', 'state': 'active', 'turn': {'running': True}}
                                          for n in range(running)], data={'heartbeat_t': 1000.0})
            t.pol['max_concurrent_turns'] = cap
            t.member_exec, t.member_ready = True, lambda: list(ready)
            t.plan_limit, t.over_budget = lambda: limit, lambda: over
            return clocks.executor_due_moments(t).get('executor_starts')
        self.assertIsNone(due(ready=()))
        self.assertEqual(due(), 1000.0 + clocks.START_RETRY)          # refused by the host, another family's turns
        self.assertEqual(due(limit=5000.0), 5000.0)
        self.assertIsNone(due(running=2))                             # its own turns: their end rings
        self.assertTrue(1000.0 < due(over=True) <= 1000.0 + 86400)    # the next day's budget

    def test_read_head_of_a_branch_also_in_a_bare_repository(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a], check=True,
                                      capture_output=True, text=True).stdout.strip()
            git('init', '-q', '-b', 'master')
            git('commit', '-q', '--allow-empty', '-m', 'one')
            sha = git('rev-parse', 'HEAD')
            git('checkout', '-q', '-b', 'other')
            git('commit', '-q', '--allow-empty', '-m', 'two')
            self.assertEqual(clocks.read_head(d, 'refs/heads/master'), sha)
            git('pack-refs', '--all')
            self.assertEqual(clocks.read_head(os.path.join(d, '.git'), 'refs/heads/master'), sha)
            self.assertEqual(clocks.read_head(d, 'refs/heads/none'), '')

    def test_executor_markers_are_kept_apart_from_the_daemons(self):
        clocks.STATE[clocks._key('x', clocks.EXECUTOR)] = {'due': {'heartbeats': 50.0}}
        try:
            self.assertEqual(clocks.next_due('x', 10.0, slot=clocks.EXECUTOR), 50.0)
            self.assertIsNone(clocks.next_due('x', 10.0))
        finally:
            clocks.STATE.pop(clocks._key('x', clocks.EXECUTOR))

    def test_next_due_is_the_earliest_after(self):
        clocks.STATE[clocks._key('x')] = {'due': {'a': 50.0, 'b': 20.0, 'c': 5.0}}
        try:
            self.assertEqual(clocks.next_due('x', 10.0), 20.0)
            self.assertIsNone(clocks.next_due('x', 60.0))
        finally:
            clocks.STATE.pop(clocks._key('x'))


class ReadHeadTests(unittest.TestCase):
    def git(self, *a):
        return subprocess.run(['git', '-C', self.repo] + list(a), capture_output=True, text=True,
                              check=True).stdout.strip()      # R11189: no deadline

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git('init', '-q', '-b', 'main')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'one')

    def tearDown(self):
        self.tmp.cleanup()

    def test_loose_packed_and_detached(self):
        sha = self.git('rev-parse', 'HEAD')
        self.assertEqual(clocks.read_head(self.repo), sha)
        self.git('pack-refs', '--all')
        self.assertEqual(clocks.read_head(self.repo), sha)
        self.git('checkout', '-q', '--detach')
        self.assertEqual(clocks.read_head(self.repo), sha)
        self.assertEqual(clocks.read_head(os.path.join(self.repo, 'nope')), '')


if __name__ == '__main__':
    unittest.main()
