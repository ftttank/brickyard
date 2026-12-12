"""R10651 (R10370-3): the run loop's tick runs only the steps whose events fired (daemon/clocks.py)."""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.daemon import clocks, core, headclock  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from test_daemon import Base  # noqa: E402

NO_DEADLINE = float('inf')     # R11189: headclock.join waits until the head thread is idle, never gives up
GIT_HEAVY = ('wait_commits', 'restart_waits', 'merge_landings', 'kept_procs', 'stale_merges', 'deadline_waits')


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
        self.assertFalse(ran & {'wait_commits', 'restart_waits', 'kept_procs', 'denials'}, ran)

    def test_sweep_runs_every_step(self):
        self.gtick()
        self.gtick()
        self.assertFalse(set(GIT_HEAVY) & self.gtick(advance=301.0))   # R14207: 5 minutes no longer sweeps
        ran = self.gtick(advance=3600.0)           # the hourly safety net (clocks.SWEEP_S)
        self.assertTrue(set(GIT_HEAVY) - {'stale_merges', 'deadline_waits'} <= ran, ran)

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
                      self.board.fold(), set(), {})     # this write as if the daemon's own: nothing fired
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
            base = clocks.wake_base(self.fam)                            # what the run loop reads after the tick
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
        self.assertTrue(clocks.runs('kept_procs', {clocks.SWEEP}, now=1.0))
        self.assertTrue(clocks.runs('proposals', set(), now=1.0))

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
