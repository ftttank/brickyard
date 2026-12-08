"""R464: detached starts (detach.py), the watchdog (daemon/watchdog.py), instances that ended while no daemon ran,
the console's red tick age. One test starts a real detached process (Windows: through WMI) and checks it is
outside our process tree; the rest use fakes.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)

from brickyard import detach  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.daemon import console, selfrestart, watchdog  # noqa: E402
from brickyard.daemon.core import ENDED_WITH_HOST  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.procs import pid_alive, proc_ctime  # noqa: E402
from test_daemon import Base, M  # noqa: E402


def _kill(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


class DetachTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_env_drops_session_vars_and_sets_log(self):
        e = detach.child_env({'PATH': 'x', 'AB_INSTANCE': 'i', 'AB_DAEMON_TAKEOVER': '7'}, 'L')
        self.assertEqual(e, {'PATH': 'x', 'AB_DAEMON_TAKEOVER': '7', detach.LOG_ENV: 'L'})

    @unittest.skipUnless(os.name == 'nt', 'Windows: WMI first, then CreateProcess')
    def test_falls_back_to_breakaway_then_plain(self):
        seen = []

        def wmi(*a):
            raise OSError('wmi off')

        def popen(argv, cwd, env, log, kw):
            seen.append(kw['creationflags'])
            if kw['creationflags'] & 0x01000000:
                raise OSError('breakaway not allowed')
            return 42
        pid, how = detach.spawn(['x'], os.path.join(self.tmp.name, 'l.txt'), env={}, wmi=wmi, popen=popen)
        self.assertEqual(pid, 42)
        self.assertEqual(len(seen), 2)
        self.assertIn("caller's job", how)
        self.assertIn('wmi off', how)

    def test_steady_cwd_leaves_linked_worktrees(self):
        # R5497: a console started from an instance worktree kept that folder open, so it could not be deleted
        main = os.path.join(self.tmp.name, 'repo')
        wt = os.path.join(self.tmp.name, 'repo-wt-1234abcd')
        os.makedirs(os.path.join(main, '.git'))
        os.makedirs(os.path.join(wt, 'src'))
        with open(os.path.join(wt, '.git'), 'w') as fh:
            fh.write('gitdir: C:/x/repo/.git/worktrees/repo-wt-1234abcd\n')
        home = os.path.expanduser('~')
        self.assertEqual(detach.steady_cwd(os.path.join(wt, 'src')), home)
        self.assertEqual(detach.steady_cwd(wt), home)
        self.assertEqual(detach.steady_cwd(main), main)
        self.assertEqual(detach.steady_cwd(self.tmp.name), self.tmp.name)
        self.assertEqual(detach.steady_cwd(os.path.join(self.tmp.name, 'gone')), home)
        self.assertIsNone(detach.steady_cwd(None))
        seen = []
        detach.spawn(['x'], os.path.join(self.tmp.name, 'l.txt'), cwd=wt, env={},
                     wmi=lambda argv, cwd, env: seen.append(cwd) or 7, popen=lambda *a: seen.append(a[1]) or 7)
        self.assertEqual(seen, [home])

    def test_real_detached_process_writes_its_log(self):
        log = os.path.join(self.tmp.name, 'logs', 'out.txt')
        code = ('import os,sys;sys.path.insert(0,os.environ["ABT_SRC"]);from brickyard.detach import adopt_log;'
                'adopt_log();print("hello", os.environ.get("ABT_X"), os.environ.get("AB_STDIO_LOG"), flush=True);'
                'import time;time.sleep(3600)')     # R11189: lives until _kill below, not a race with a sleep
        env = dict(os.environ, ABT_X='from-parent', ABT_SRC=SRC)
        pid, how = detach.spawn([sys.executable, '-c', code], log, cwd=self.tmp.name, env=env)
        try:
            text = ''
            while True:                                 # R11189: no deadline
                if os.path.exists(log):
                    with open(log, encoding='utf-8') as fh:
                        text = fh.read()
                    if 'hello' in text:
                        break
                time.sleep(0.2)
            self.assertIn('hello from-parent None', text, how)   # env passed whole; the log var consumed
            self.assertTrue(pid_alive(pid))
            if os.name == 'nt':
                self.assertTrue(how.startswith('WMI'), how)
                r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command',
                                    f'(Get-CimInstance Win32_Process -Filter "ProcessId={pid}").ParentProcessId'],
                                   capture_output=True, text=True)      # R11189: no deadline
                ppid = int(r.stdout.strip())
                self.assertNotEqual(ppid, os.getpid())
                r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command',
                                    f'(Get-Process -Id {ppid} -ErrorAction SilentlyContinue).ProcessName'],
                                   capture_output=True, text=True)      # R11189: no deadline
                self.assertEqual(r.stdout.strip().lower(), 'wmiprvse')
        finally:
            _kill(pid)


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = os.path.join(self.tmp.name, '.planning', 'fam')
        os.makedirs(os.path.join(self.fdir, '_runtime'))
        Board(os.path.join(self.fdir, '_board')).ensure()
        self.spawned = []

    def tearDown(self):
        self.tmp.cleanup()

    def set_tick(self, t):
        r = Registry(self.fdir)
        r.data['last_tick'] = t
        r.save()

    def write_daemon_rec(self, pid=999999, started=None):
        selfrestart.save_record(self.fdir, {'pid': pid, 'ctime': proc_ctime(pid), 'started_t': started or 1.0,
                                            'argv': ['py', '-m', 'brickyard.daemon', 'run'], 'cwd': self.tmp.name,
                                            'pythonpath': SRC, 'log': os.path.join(self.fdir, 'd.log')})

    def spawn(self, argv, log, cwd=None, env=None):
        self.spawned.append((argv, log, env.get('PYTHONPATH', '').split(os.pathsep)[0]))
        return 4242, 'fake'

    def test_down_daemon_is_started_from_its_record_and_user_notified(self):
        self.write_daemon_rec()
        self.set_tick(time.time() - 3600)
        res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
        d = [r for r in res if r['proc'] == 'daemon'][0]
        self.assertEqual(d['action'], 'start')
        self.assertEqual(self.spawned[0][0], ['py', '-m', 'brickyard.daemon', 'run'])
        self.assertEqual(self.spawned[0][2], SRC)
        toasts = []
        title = watchdog.report(self.fdir, res, toaster=lambda t, b: toasts.append(t))
        self.assertIn('daemon', title)
        self.assertEqual(toasts, [title])
        b = Board(os.path.join(self.fdir, '_board'))
        notices = [i for i in b.fold(b.events(), time.time()).values() if i['kind'] == 'notice' and i['to'] == 'user']
        self.assertEqual(len(notices), 1)
        self.assertIn('看门狗', notices[0]['title'])
        with open(watchdog.log_path(self.fdir), encoding='utf-8') as fh:
            self.assertIn('daemon', fh.read())

    def test_ticking_daemon_left_alone_and_nothing_posted(self):
        self.write_daemon_rec(os.getpid())
        self.set_tick(time.time() - 30)
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: self.fail('killed'))
        self.assertEqual([r['action'] for r in res if r['proc'] == 'daemon'], ['ok'])
        self.assertEqual(self.spawned, [])
        self.assertIsNone(watchdog.report(self.fdir, res, toaster=lambda t, b: self.fail('toast')))

    def mark(self, step, since, until=None):
        from brickyard.daemon import progress
        progress.enable(self.fdir)
        try:
            progress.mark(self.fdir, step, until=until, now=since)
        finally:
            progress.disable(self.fdir)

    def test_stuck_daemon_holding_the_lock_is_stopped_then_started(self):
        # R10370-1: stuck = one step of its run loop has run past watchdog_stale (30m)
        self.write_daemon_rec(os.getpid())
        self.set_tick(time.time() - 3600)
        self.mark('wait_commits', time.time() - 31 * 60)
        killed = []
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            st = watchdog.daemon_state(self.fdir)
            self.assertFalse(st['ok'])
            self.assertIn('stuck: wait_commits has run for 31m', st['why'])
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: killed.append(r['pid']) or True)
        self.assertEqual(killed, [os.getpid()])
        self.assertEqual(res[0]['action'], 'start')
        self.assertIn('stopped pid', res[0]['message'])

    def test_tree_kill_spares_resident_subtrees(self):
        """R10370-4: the stuck daemon's tree goes (git, test runs) but a resident instance and the agent under it stay."""
        from brickyard.procs import ProcTable
        rows = [{'pid': 10, 'ppid': 1, 'exe': 'python.exe', 'ctime': 100.0},     # daemon
                {'pid': 11, 'ppid': 10, 'exe': 'git.exe', 'ctime': 200.0},       # its git call
                {'pid': 12, 'ppid': 11, 'exe': 'git.exe', 'ctime': 201.0},
                {'pid': 20, 'ppid': 10, 'exe': 'python.exe', 'ctime': 150.0},    # resident supervisor
                {'pid': 21, 'ppid': 20, 'exe': 'claude.exe', 'ctime': 151.0}]    # its agent
        pids = watchdog.tree_pids(10, spare={20}, table=ProcTable(rows))
        self.assertEqual(pids, [12, 11, 10])
        self.assertEqual(sorted(watchdog.tree_pids(10, table=ProcTable(rows))), [10, 11, 12, 20, 21])

    def test_tree_kill_spares_the_venv_redirector_above_a_resident(self):
        """R10671: from a venv, the supervisor (30) runs under the venv's python.exe redirector (25), whose job ends
        the supervisor when the redirector is killed: 2026-12-07 20:16 three working instances went that way."""
        from brickyard.procs import ProcTable
        rows = [{'pid': 10, 'ppid': 1, 'exe': 'python.exe', 'ctime': 100.0},     # daemon
                {'pid': 11, 'ppid': 10, 'exe': 'git.exe', 'ctime': 200.0},
                {'pid': 25, 'ppid': 10, 'exe': 'python.exe', 'ctime': 150.0},    # venv redirector
                {'pid': 30, 'ppid': 25, 'exe': 'python.exe', 'ctime': 150.5},    # resident supervisor
                {'pid': 31, 'ppid': 30, 'exe': 'claude.exe', 'ctime': 151.0},
                {'pid': 5, 'ppid': 1, 'exe': 'python.exe', 'ctime': 90.0}]       # (launcher case: root above)
        rows[0]['ppid'] = 5
        self.assertEqual(watchdog.tree_pids(10, spare={30}, table=ProcTable(rows)), [11, 10])
        # killing the launcher first: the daemon is between it and the resident, so it is left for its own kill
        self.assertEqual(watchdog.tree_pids(5, spare={30}, table=ProcTable(rows)), [11, 5])

    def test_resident_pids_are_live_supervisors_of_active_instances(self):
        r = Registry(self.fdir)
        me = os.getpid()
        r.data['instances'] = {
            'a': {'id': 'a', 'state': 'active', 'workload': 'w', 'handle': {
                'supervisor_pid': me, 'supervisor_ctime': proc_ctime(me)}},
            'b': {'id': 'b', 'state': 'stopped', 'workload': 'w', 'handle': {'supervisor_pid': me}},
            'c': {'id': 'c', 'state': 'active', 'workload': 'w', 'handle': {
                'supervisor_pid': me, 'supervisor_ctime': (proc_ctime(me) or 0) + 999}},   # pid reused
            'd': {'id': 'd', 'state': 'active', 'workload': 'w', 'handle': {}}}
        r.save()
        self.assertEqual(watchdog.resident_pids(self.fdir), {me})
        r.data['instances'].pop('a')
        r.save()
        self.assertEqual(watchdog.resident_pids(self.fdir), set())

    def test_slow_step_under_30m_is_left_running(self):
        """R10370-1 (R10354): a tick slow for minutes used to count as down after 3m and the watchdog killed the live
        daemon; now only the current step's age counts, and under 30m it is left alone."""
        self.write_daemon_rec(os.getpid())
        self.set_tick(time.time() - 600)                 # last tick began 10 minutes ago
        self.mark('restart_waits', time.time() - 8 * 60)
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            st = watchdog.daemon_state(self.fdir)
            self.assertTrue(st['ok'], st)
            self.assertEqual(st['step'], 'restart_waits')
            self.assertIn('restart_waits for 8m', st['why'])
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: self.fail('killed'))
        self.assertEqual([r['action'] for r in res if r['proc'] == 'daemon'], ['ok'])

    def test_step_left_by_a_predecessor_counts_from_the_new_process_start(self):
        self.write_daemon_rec(os.getpid(), started=time.time() - 60)
        self.mark('reconcile', time.time() - 3 * 3600)    # written by the daemon before this one
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            self.assertTrue(watchdog.daemon_state(self.fdir)['ok'])

    def test_record_written_only_by_an_enabled_run_loop(self):
        from brickyard.daemon import progress
        progress.mark(self.fdir, 'tick')
        self.assertIsNone(progress.read(self.fdir))
        self.mark('idle', 100.0, until=160.0)
        self.assertEqual({k: progress.read(self.fdir)[k] for k in ('step', 'since', 'until')},
                         {'step': 'idle', 'since': 100.0, 'until': 160.0})

    def test_between_two_children_of_a_live_launcher_nothing_is_started(self):
        """R10306-4: the child exited to restart, its launcher (here: this process) starts the next one; the watchdog
        waits for run.lock instead of starting a second daemon or console."""
        from brickyard import launcher
        rec = {'pid': 999999, 'ctime': None, 'started_t': 1.0, 'argv': ['py', '-m', 'brickyard.daemon', 'run'],
               'cwd': self.tmp.name, 'launcher': launcher.info(os.getpid())}
        selfrestart.save_record(self.fdir, rec)
        console.save_record(self.fdir, dict(rec, argv=['py', '-m', 'brickyard.ui'], url='http://x/'))
        st = watchdog.daemon_state(self.fdir)
        self.assertTrue(st['alive'])
        waited = []
        res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: self.fail('killed'), handover_wait=5,
                              sleep=lambda s: (waited.append(s), self._take_lock()))
        self.assertEqual([r['action'] for r in res], ['ok', 'ok'])
        self.assertTrue(waited)
        self.assertEqual(self.spawned, [])
        self.lock.__exit__(None, None, None)

    def _take_lock(self):
        from brickyard.lock import FileLock
        if not getattr(self, 'lock', None):
            self.lock = FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1).__enter__()
            self.set_tick(time.time())

    def test_no_record_and_no_arguments_says_how_to_start(self):
        res = watchdog.ensure(self.fdir, spawn=self.spawn, handover_wait=0)
        self.assertFalse(res[0]['ok'])
        self.assertIn('start it once', res[0]['message'])
        res = watchdog.ensure(self.fdir, spawn=self.spawn, handover_wait=0, first_argv=['py', 'run'],
                              console_argv=['py', '-m', 'brickyard.ui', '--port', '1'])
        self.assertEqual([s[0] for s in self.spawned], [['py', 'run'], ['py', '-m', 'brickyard.ui', '--port', '1']])

    def test_gone_console_is_started_again(self):
        self.write_daemon_rec()
        console.save_record(self.fdir, {'pid': 999999, 'ctime': None, 'argv': ['py', '-m', 'brickyard.ui'],
                                        'cwd': self.tmp.name, 'pythonpath': SRC, 'url': 'http://x/'})
        res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
        c = [r for r in res if r['proc'] == 'console'][0]
        self.assertEqual(c['action'], 'start')
        self.assertEqual(self.spawned[-1][1], console.log_path(self.fdir))

    def test_task_command_runs_watchdog_without_window(self):
        exe, args = watchdog.task_command(self.fdir)
        if os.name == 'nt' and os.path.isfile(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')):
            self.assertTrue(exe.lower().endswith('pythonw.exe'))
        self.assertIn('watchdog', args)
        self.assertIn(SRC, args)
        self.assertIn(detach.LOG_ENV, args)

    def test_install_falls_back_to_repeating_trigger(self):
        if os.name != 'nt':
            self.skipTest('Windows only')
        calls = []

        def ps(script, timeout=60):
            calls.append(script)
            return (1, 'Access is denied') if 'AtLogOn' in script else (0, 'OK')
        ok, msg = watchdog.install(self.fdir, ps=ps)
        self.assertTrue(ok)
        self.assertIn('logon trigger was refused', msg)
        self.assertEqual(len(calls), 2)
        self.assertIn('RepetitionInterval (New-TimeSpan -Minutes 5)', calls[1])

    def test_ensure_task_installs_only_when_missing(self):
        # board R10: Start's watchdog step is idempotent
        if os.name != 'nt':
            self.skipTest('Windows only')
        calls = []

        def ps_present(script, timeout=60):
            calls.append(script)
            return 0, '{"state":"Ready","last_run":"","last_result":0,"next_run":""}'
        ok, msg = watchdog.ensure_task(self.fdir, ps=ps_present)
        self.assertTrue(ok)
        self.assertIn('already installed', msg)
        self.assertFalse(any('Register-ScheduledTask' in c for c in calls))
        calls.clear()

        def ps_missing(script, timeout=60):
            calls.append(script)
            return (0, '') if 'Get-ScheduledTask' in script else (0, 'OK')
        ok, msg = watchdog.ensure_task(self.fdir, ps=ps_missing)
        self.assertTrue(ok)
        self.assertIn('registered', msg)
        self.assertTrue(any('Register-ScheduledTask' in c for c in calls))

    def test_remove_task_unregisters_only_when_present(self):
        # board R36: Terminate's watchdog step is idempotent
        if os.name != 'nt':
            self.skipTest('Windows only')
        calls = []

        def ps_missing(script, timeout=60):
            calls.append(script)
            return 0, ''
        ok, msg = watchdog.remove_task(self.fdir, ps=ps_missing)
        self.assertTrue(ok)
        self.assertIn('not installed', msg)
        new = f"Unregister-ScheduledTask -TaskName '{watchdog.task_name(self.fdir)}'"
        self.assertFalse(any(new in c for c in calls))
        calls.clear()

        def ps_present(script, timeout=60):
            calls.append(script)
            if 'Get-ScheduledTask ' in script:
                return 0, '{"state":"Ready","last_run":"","last_result":0,"next_run":""}'
            return 0, 'OK'
        ok, msg = watchdog.remove_task(self.fdir, ps=ps_present)
        self.assertTrue(ok)
        self.assertIn('removed', msg)
        self.assertTrue(any('Unregister-ScheduledTask' in c for c in calls))


class EndedWhileDownTests(Base):
    rows = ('| scripts | long | ai | running | 1 | | |',)
    backlog = ('scripts',)     # R7216: an instance starts only with a ready item

    def kill_turn(self):
        inst = next(iter(self.rt.turns))
        self.rt.turns[inst]['running'] = False
        self.rt.turns[inst]['tele'] = {'ended': True, 'ok': False, 'error': 'process exited without a result'}
        return inst

    def test_first_tick_records_stopped_not_failed(self):
        self.tick()
        inst = self.kill_turn()
        from brickyard.daemon import tick
        self.now += M
        tick(self.fam, self.rt, now=self.now, startup=True)
        rec = self.reg().data['instances'][inst]
        self.assertEqual(rec['state'], 'stopped')
        self.assertIn(ENDED_WITH_HOST, rec['stop_reason'])

    def test_later_ticks_keep_the_failure_path(self):
        self.tick()
        inst = self.kill_turn()
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'failed')


class ConsoleRecordTests(unittest.TestCase):
    def test_family_dir_not_repeated(self):
        self.assertEqual(console._without_family_dir(['--family-dir', 'a', '--port', '1', '--family-dir=b']),
                         ['--port', '1'])


if __name__ == '__main__':
    unittest.main()
