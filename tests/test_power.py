"""R2267/R2286 family power control: pause / terminate / start + the watchdog's shutdown-marker suppression."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)

from brickyard.board import Board  # noqa: E402
from brickyard.control.spec import parse_spec  # noqa: E402
from brickyard.daemon import power, selfrestart, watchdog  # noqa: E402
from brickyard.procs import proc_ctime  # noqa: E402

PLAN = """# fam

## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 2 | `scripts/` | a |
| mirror | script | script | running | 1 | | b |
"""


def _git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, check=True)   # R11189: no deadline


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = os.path.join(self.tmp.name, '.planning', 'fam')
        os.makedirs(os.path.join(self.fdir, '_runtime'))
        with open(os.path.join(self.fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(PLAN)
        _git(self.fdir, 'init', '-q')
        _git(self.fdir, 'config', 'user.email', 't@t')
        _git(self.fdir, 'config', 'user.name', 't')
        _git(self.fdir, 'add', '-A')
        _git(self.fdir, 'commit', '-q', '-m', 'init')

    def tearDown(self):
        self.tmp.cleanup()

    def plan_text(self):
        with open(os.path.join(self.fdir, 'task_plan.md'), encoding='utf-8') as fh:
            return fh.read()

    def desired(self):
        return {w['name']: w['desired_raw'] for w in parse_spec(self.plan_text())['workloads']}

    def write_rec(self, pid=999999):
        selfrestart.save_record(self.fdir, {'pid': pid, 'ctime': proc_ctime(pid), 'started_t': 1.0,
                                             'argv': ['py', '-m', 'brickyard.daemon', 'run'], 'cwd': self.tmp.name,
                                             'pythonpath': SRC, 'log': os.path.join(self.fdir, 'd.log')})


class PauseTests(Base):
    def test_sets_all_desired_paused_and_commits_ref(self):
        res = power.pause(self.fdir, ref='R2267')
        self.assertTrue(res['ok'])
        self.assertEqual(res['changed'], 2)
        self.assertEqual(self.desired(), {'scripts': 'paused', 'mirror': 'paused'})
        log = subprocess.run(['git', '-C', self.fdir, 'log', '-1', '--format=%s'], capture_output=True,
                             text=True, encoding='utf-8').stdout
        self.assertIn('R2267', log)
        # the table shape survives a round-trip (parse finds both workloads, no errors)
        self.assertEqual(parse_spec(self.plan_text())['errors'], [])

    def test_idempotent(self):
        power.pause(self.fdir, ref='R2267')
        res = power.pause(self.fdir, ref='R2267')
        self.assertEqual(res['changed'], 0)
        self.assertTrue(res['ok'])


class TerminateTests(Base):
    def test_writes_marker_then_kills_recorded_daemon(self):
        self.write_rec()
        killed = []
        res = power.terminate(self.fdir, kill=lambda rec: killed.append(rec['pid']) or True)
        self.assertTrue(res['ok'])
        self.assertTrue(power.is_shutdown(self.fdir))
        self.assertEqual(power.read_shutdown(self.fdir)['by'], 'user')
        self.assertEqual(killed, [999999])

    def test_terminate_stops_the_owner_executor_too(self):
        """R14811: the owner's machine stopped: its executor (and its launcher) stop with the daemon."""
        from brickyard.daemon import ownerexec
        self.write_rec()
        ownerexec.save_record(self.fdir, {'pid': 999998, 'ctime': None, 'exe': None,
                                          'launcher': {'pid': os.getpid(), 'ctime': proc_ctime(os.getpid())}})
        killed = []
        res = power.terminate(self.fdir, kill=lambda rec: killed.append(rec['pid']) or True)
        self.assertTrue(res['ok'], res)
        self.assertEqual(killed, [999999, 999998])
        self.assertIsNone(ownerexec.read_record(self.fdir))
        self.assertIn('owner executor', res['message'])

    def test_marker_written_even_without_a_daemon_record(self):
        res = power.terminate(self.fdir)
        self.assertTrue(res['ok'])
        self.assertTrue(power.is_shutdown(self.fdir))

    def test_reports_failure_when_kill_fails(self):
        self.write_rec()
        res = power.terminate(self.fdir, kill=lambda rec: False)
        self.assertFalse(res['ok'])
        self.assertTrue(power.is_shutdown(self.fdir))

    def test_watchdog_task_removed_when_asked(self):
        # board R36: the console's Terminate also removes the watchdog scheduled task
        seen = []
        res = power.terminate(self.fdir, watchdog_task=True,
                              remove_task=lambda fdir: (seen.append(fdir), (True, 'task removed'))[1])
        self.assertEqual(seen, [os.path.abspath(self.fdir)])
        self.assertTrue(res['ok'])
        self.assertTrue(res['watchdog_task'])
        self.assertIn('task removed', res['message'])

    def test_watchdog_task_not_touched_by_default(self):
        res = power.terminate(self.fdir, remove_task=lambda fdir: self.fail('must not remove without watchdog_task'))
        self.assertIsNone(res['watchdog_task'])

    def test_watchdog_task_removal_failure_keeps_marker(self):
        def boom(fdir):
            raise OSError('Access is denied')
        res = power.terminate(self.fdir, watchdog_task=True, remove_task=boom)
        self.assertTrue(res['ok'])
        self.assertTrue(power.is_shutdown(self.fdir))
        self.assertFalse(res['watchdog_task'])
        self.assertIn('watchdog task NOT removed', res['message'])


class StartTests(Base):
    def test_clears_marker_resumes_and_starts(self):
        power.pause(self.fdir, ref='R2267')
        power.write_shutdown(self.fdir)
        self.write_rec()
        spawned = []

        def fake_ensure(fdir, first_argv=None, console_argv=None, with_console=True):
            spawned.append('started')
            return [{'proc': 'daemon', 'action': 'start', 'ok': True, 'message': 'daemon started: pid 7 (fake)'}]
        res = power.start(self.fdir, ref='R2267', ensure=fake_ensure)
        self.assertTrue(res['ok'])
        self.assertTrue(res['started'])
        self.assertFalse(power.is_shutdown(self.fdir))
        self.assertEqual(self.desired(), {'scripts': 'running', 'mirror': 'running'})
        self.assertEqual(spawned, ['started'])
        self.assertTrue(res['running'])
        self.assertTrue(res['resumed'])

    def test_resume_with_the_daemon_already_up(self):
        # Start on a paused family whose daemon still runs: nothing is spawned, the workloads resume
        power.pause(self.fdir, ref='R2267')

        def up(fdir, first_argv=None, console_argv=None, with_console=True):
            return [{'proc': 'daemon', 'action': 'ok', 'ok': True, 'message': 'daemon pid 7 alive'}]
        res = power.start(self.fdir, ref='R2267', ensure=up)
        self.assertFalse(res['started'])
        self.assertTrue(res['running'])
        self.assertTrue(res['resumed'])
        self.assertFalse(res['cleared_shutdown'])
        self.assertEqual(self.desired(), {'scripts': 'running', 'mirror': 'running'})

    def test_resume_false_only_brings_the_daemon_up(self):
        power.pause(self.fdir, ref='R2267')
        res = power.start(self.fdir, ref='R2267', ensure=self.fake_ensure, resume=False)
        self.assertTrue(res['started'])
        self.assertFalse(res['resumed'])
        self.assertEqual(self.desired(), {'scripts': 'paused', 'mirror': 'paused'})

    def test_start_after_terminate_under_a_live_daemon(self):
        # the marker is set but the daemon still runs (its kill failed, or `run` was started by hand)
        power.write_shutdown(self.fdir)

        def up(fdir, first_argv=None, console_argv=None, with_console=True):
            return [{'proc': 'daemon', 'action': 'ok', 'ok': True, 'message': 'daemon pid 7 alive'}]
        res = power.start(self.fdir, ensure=up)
        self.assertEqual((res['started'], res['running'], res['resumed'], res['cleared_shutdown']),
                         (False, True, False, True))
        self.assertFalse(power.is_shutdown(self.fdir))

    def test_a_marker_that_stays_means_not_running(self):
        # the marker could not be removed (held open, read-only): ensure answers ok without starting anything
        power.write_shutdown(self.fdir)

        def refuses(fdir, first_argv=None, console_argv=None, with_console=True):
            return [{'proc': 'daemon', 'action': 'ok', 'ok': True, 'message': 'daemon stopped by the user; not starting it'}]
        with mock.patch.object(power, 'clear_shutdown', return_value=False):
            res = power.start(self.fdir, ensure=refuses)
        self.assertEqual((res['started'], res['running'], res['cleared_shutdown']), (False, False, False))
        self.assertIn('could not remove the shutdown marker', res['message'])

    def test_never_ticked_family_starts_from_first_argv(self):
        # no daemon.json at all; first_argv lets the real ensure start from zero
        spawned = []

        def spawn(argv, log, cwd=None, env=None):
            spawned.append(argv)
            selfrestart.save_record(self.fdir, {'pid': 4242, 'ctime': None, 'argv': argv})
            return 4242, 'fake'
        res = power.start(self.fdir, first_argv=['py', '-m', 'brickyard.daemon', 'run'],
                          ensure=lambda fdir, **kw: watchdog.ensure(fdir, spawn=spawn, handover_wait=0, **kw))
        self.assertTrue(res['started'])
        self.assertEqual(spawned, [['py', '-m', 'brickyard.daemon', 'run']])

    def fake_ensure(self, fdir, first_argv=None, console_argv=None, with_console=True):
        return [{'proc': 'daemon', 'action': 'start', 'ok': True, 'message': 'daemon started: pid 7 (fake)'}]

    def test_watchdog_task_installed_when_asked(self):
        # board R10: the console's Start also registers the watchdog task, no separate step
        seen = []
        res = power.start(self.fdir, ensure=self.fake_ensure, watchdog_task=True,
                          ensure_task=lambda fdir: (seen.append(fdir), (True, 'task registered'))[1])
        self.assertEqual(seen, [os.path.abspath(self.fdir)])
        self.assertTrue(res['ok'])
        self.assertTrue(res['watchdog_task'])
        self.assertIn('task registered', res['message'])

    def test_watchdog_task_not_touched_by_default(self):
        res = power.start(self.fdir, ensure=self.fake_ensure,
                          ensure_task=lambda fdir: self.fail('must not install without watchdog_task'))
        self.assertIsNone(res['watchdog_task'])

    def test_watchdog_task_failure_keeps_daemon_result(self):
        def boom(fdir):
            raise OSError('Access is denied')
        res = power.start(self.fdir, ensure=self.fake_ensure, watchdog_task=True, ensure_task=boom)
        self.assertTrue(res['ok'])
        self.assertTrue(res['started'])
        self.assertFalse(res['watchdog_task'])
        self.assertIn('watchdog task NOT installed', res['message'])


class WatchdogMarkerTests(Base):
    def setUp(self):
        super().setUp()
        Board(os.path.join(self.fdir, '_board')).ensure()

    def test_marker_present_daemon_not_started_and_no_notice(self):
        self.write_rec()
        r = watchdog.Registry(self.fdir)
        r.data['last_tick'] = time.time() - 3600       # stale: without the marker it would be restarted
        r.save()
        power.write_shutdown(self.fdir)
        spawned = []
        res = watchdog.ensure(self.fdir, spawn=lambda *a, **k: spawned.append(a) or (1, 'x'),
                              kill=lambda rec: self.fail('killed'), handover_wait=0, with_console=False)
        d = [x for x in res if x['proc'] == 'daemon'][0]
        self.assertEqual(d['action'], 'ok')
        self.assertIn('stopped by the user', d['message'])
        self.assertEqual(spawned, [])
        title = watchdog.report(self.fdir, res, toaster=lambda t, b: self.fail('toast'))
        self.assertIsNone(title)
        b = Board(os.path.join(self.fdir, '_board'))
        notices = [i for i in b.fold(b.events(), time.time()).values() if i['kind'] == 'notice']
        self.assertEqual(notices, [])


class ManualNoteTests(Base):
    """R3319: the `ab plan adopt` manual-mode note goes once the workload is the daemon's (Desired running)."""
    def setUp(self):
        super().setUp()
        from brickyard.planinit import manual_note
        self.note = note = manual_note()
        text = self.plan_text().replace('| a |', f'| {note} |').replace(
            '| mirror | script | script | running | 1 | | b |', f'| mirror | script | script | paused | 1 | | {note} |')
        with open(os.path.join(self.fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(text)
        _git(self.fdir, 'commit', '-q', '-am', 'adopt')

    def test_drops_note_on_running_row_only_and_commits(self):
        res = power.retire_manual_note(self.fdir, ref='R3319')
        self.assertTrue(res['ok'])
        self.assertEqual(res['changed'], 1)
        text = self.plan_text()
        self.assertIn('| scripts | long | ai | running | 2 | `scripts/` |  |', text)
        self.assertEqual(text.count(self.note), 1)                       # the paused row keeps it
        self.assertEqual(parse_spec(text)['errors'], [])
        log = subprocess.run(['git', '-C', self.fdir, 'log', '-1', '--format=%s'], capture_output=True,
                             text=True, encoding='utf-8').stdout
        self.assertIn('R3319', log)
        self.assertEqual(power.retire_manual_note(self.fdir)['changed'], 0)   # idempotent

    def test_keeps_other_notes_text(self):
        text = self.plan_text().replace(f'| {self.note} |', f'| {self.note}; owns the db |', 1)
        with open(os.path.join(self.fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(text)
        _git(self.fdir, 'commit', '-q', '-am', 'x')
        power.retire_manual_note(self.fdir)
        self.assertIn('| `scripts/` | owns the db |', self.plan_text())

    def test_refused_commit_leaves_file_as_it_was(self):
        # R17650: an uncommitted spec edit is in the file, so the hook is asked
        before = self.plan_text().replace('| mirror |', '| mirror2 |', 1)
        with open(os.path.join(self.fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(before)
        hook = os.path.join(self.fdir, '.git', 'hooks', 'commit-msg')
        with open(hook, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write('#!/bin/sh\nexit 1\n')
        os.chmod(hook, 0o755)
        res = power.retire_manual_note(self.fdir)
        self.assertFalse(res['ok'])
        self.assertEqual(self.plan_text(), before)

    def test_start_resumes_and_drops_every_note(self):
        res = power.start(self.fdir, ref='R3319', ensure=lambda *a, **k: [])
        self.assertTrue(res['ok'])
        self.assertEqual(self.desired(), {'scripts': 'running', 'mirror': 'running'})
        self.assertNotIn(self.note, self.plan_text())


if __name__ == '__main__':
    unittest.main()
