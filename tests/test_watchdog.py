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
from brickyard.daemon.core import ended_with_host  # noqa: E402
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

    def test_idle_daemon_rung_and_not_woken_is_stuck_however_far_its_wake_time(self):
        """R16121-2 (R16144): an idle daemon rung 10 minutes ago with no wake record since is stuck now, not 30 minutes
        after its own wake time (up to ~1.5h); asleep long with nothing rung is fine (no duration counts)."""
        from brickyard import wakeup
        from brickyard.lock import FileLock
        now = time.time()
        rt = os.path.join(self.fdir, '_runtime')
        self.write_daemon_rec(os.getpid(), started=now - 7200)
        self.mark('idle', now - 1200, until=now + 3000)
        wakeup._record(rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': False}, now=now - 1200)
        with FileLock(os.path.join(rt, 'run.lock'), timeout=1):
            self.assertTrue(watchdog.daemon_state(self.fdir, now=now)['ok'])     # asleep 20m, nothing rung
            self.mark('idle', now - 5000, until=now + 3000)
            wakeup._record(rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': False}, now=now - 5000)
            self.assertTrue(watchdog.daemon_state(self.fdir, now=now)['ok'])     # asleep 83m: still fine
            wakeup._record(rt, wakeup.PORT_FILE, wakeup.RUNG, {}, now=now - 600)
            st = watchdog.daemon_state(self.fdir, now=now)
            self.assertFalse(st['ok'], st)
            self.assertTrue(st['alive'])
            self.assertIn('rung 10m00s ago and not woken', st['why'])
            killed = []
            res = watchdog.ensure(self.fdir, now=now, spawn=self.spawn, kill=lambda r: killed.append(r['pid']) or True)
            self.assertEqual((killed, res[0]['action']), ([os.getpid()], 'start'))
            wakeup._record(rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': True}, now=now - 599)
            self.assertTrue(watchdog.daemon_state(self.fdir, now=now)['ok'])     # it answered
            self.mark('idle', now - 4000, until=now - 120)                       # own wake time 2m past, none since
            st = watchdog.daemon_state(self.fdir, now=now)
            self.assertFalse(st['ok'], st)
            self.assertIn('due 2m00s ago and not woken', st['why'])

    def test_idle_daemon_without_wake_records_is_left_alone(self):
        """A daemon from before R16140 writes no wake record: it cannot be told, so it is not restarted."""
        from brickyard.lock import FileLock
        now = time.time()
        self.write_daemon_rec(os.getpid(), started=now - 7200)
        self.mark('idle', now - 5400, until=now - 3600)
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            self.assertTrue(watchdog.daemon_state(self.fdir, now=now)['ok'])

    def test_step_left_by_a_predecessor_counts_from_the_new_process_start(self):
        self.write_daemon_rec(os.getpid(), started=time.time() - 60)
        self.mark('reconcile', time.time() - 3 * 3600)    # written by the daemon before this one
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            self.assertTrue(watchdog.daemon_state(self.fdir)['ok'])

    def status_out(self):
        import argparse
        import contextlib
        import io
        from brickyard.daemon.cli import cmd_status
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_status(argparse.Namespace(json=False), self.fdir)
        return buf.getvalue()

    def test_status_shows_the_current_step_and_wake_time_not_the_last_tick_age(self):
        """R16146: ticks are event-driven (R14207); an idle daemon 50 minutes after its last tick is healthy, so
        `status` says what step it is in and, idle, when it wakes, instead of "last tick 50m ago"."""
        now = time.time()
        self.write_daemon_rec(os.getpid(), started=now - 7200)
        self.set_tick(now - 3000)
        self.mark('idle', now - 2990, until=now + 600)
        from brickyard.lock import FileLock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            out = self.status_out()
        self.assertNotIn('last tick', out)
        wake = time.strftime('%H:%M', time.localtime(now + 600))
        self.assertIn(f'daemon idle, wakes {wake}', out)
        self.mark('reconcile', now - 90)
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            self.assertIn('daemon reconcile for 1m', self.status_out())
        self.assertIn('daemon restarting', self.status_out())     # no lock, its recorded process still alive
        self.write_daemon_rec()
        self.assertIn('daemon not running', self.status_out())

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

    def test_owner_executor_started_beside_the_board_service(self):
        """R14811: `daemon start` / the watchdog start the owner executor once the board service runs, with the
        daemon's own global options; a running one (or a terminated family) is left alone."""
        from unittest import mock
        from brickyard import boardsvc
        from brickyard.daemon import ownerexec, power
        self.write_daemon_rec()
        selfrestart.save_record(self.fdir, dict(selfrestart.read_record(self.fdir),
                                                argv=['py', '-m', 'brickyard.daemon', '--family-dir', self.fdir,
                                                      '--runtime', 'fake', 'run']))
        console.save_record(self.fdir, {'pid': os.getpid(), 'ctime': proc_ctime(os.getpid()), 'argv': ['py'],
                                        'cwd': self.tmp.name, 'pythonpath': SRC, 'url': 'http://x/'})
        env = {k: v for k, v in os.environ.items() if k not in ('AB_BOARDSVC', 'AB_OWNEREXEC')}
        with mock.patch.dict(os.environ, env, clear=True):
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
            self.assertEqual([r['proc'] for r in res if r['proc'] == 'ownerexec'], [])   # just the service, not yet
            self.assertEqual(self.spawned[-1][0][-3:], ['brickyard.boardsvc', '--family-dir', self.fdir])
            boardsvc.write_record(self.fdir, '127.0.0.1', 1)        # this process stands in for the service
            n = len(self.spawned)
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
            x = [r for r in res if r['proc'] == 'ownerexec'][0]
            self.assertEqual(x['action'], 'start', x)
            sx = [s for s in self.spawned[n:] if 'executor' in s[0]][0]
            self.assertEqual(sx[0][-6:], ['--family-dir', self.fdir, '--runtime', 'fake', 'executor',
                                                       '--owner'])
            self.assertEqual(sx[1], ownerexec.log_path(self.fdir))
            ownerexec.write_record(self.fdir, ['test'])                # it runs now
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
            self.assertEqual([r['action'] for r in res if r['proc'] == 'ownerexec'], ['ok'])
            ownerexec.drop_record(self.fdir)
            power.write_shutdown(self.fdir)
            n = len(self.spawned)
            res = watchdog.ensure(self.fdir, spawn=self.spawn, kill=lambda r: True, handover_wait=0)
            self.assertEqual([r for r in res if r['proc'] == 'ownerexec'], [])
            self.assertFalse(any('executor' in s[0] for s in self.spawned[n:]))

    def test_task_command_runs_the_machine_check_without_window(self):
        exe, args = watchdog.task_command()
        if os.name == 'nt' and os.path.isfile(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')):
            self.assertTrue(exe.lower().endswith('pythonw.exe'))
        self.assertIn('machine_main', args)
        self.assertNotIn('--family-dir', args)     # R14498: one task for the machine, not one per family
        self.assertIn(SRC, args)
        self.assertIn(detach.LOG_ENV, args)
        self.assertIn(watchdog.machine_log(), args)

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

    def test_ensure_task_watches_the_family_and_installs_the_machine_task_only_when_missing(self):
        # board R10 / R14498: Start's watchdog step is idempotent; the family goes on the machine's list
        if os.name != 'nt':
            self.skipTest('Windows only')
        calls = []
        info = '{"state":"Ready","last_run":"","last_result":0,"next_run":""}'

        def ps_present(script, timeout=60):     # the machine task is there, no old per-family task
            calls.append(script)
            if 'Get-ScheduledTask' in script:
                return (0, info) if f"'{watchdog.TASK_PREFIX}'" in script else (0, '')
            return 0, 'OK'
        ok, msg = watchdog.ensure_task(self.fdir, ps=ps_present)
        self.assertTrue(ok)
        self.assertIn('already installed', msg)
        self.assertFalse(any(c.lstrip().startswith('$a =') or ' Register-ScheduledTask' in c for c in calls))
        self.assertEqual(watchdog.load_watch()['families'], [os.path.abspath(self.fdir)])
        calls.clear()

        def ps_missing_old_there(script, timeout=60):   # no machine task yet; the per-family task of before is
            calls.append(script)
            if 'Get-ScheduledTask' in script:
                return (0, info) if watchdog.old_task_name(self.fdir) in script else (0, '')
            return 0, 'OK'
        ok, msg = watchdog.ensure_task(self.fdir, ps=ps_missing_old_there)
        self.assertTrue(ok, msg)
        self.assertIn('registered', msg)
        self.assertIn('old per-family task', msg)
        self.assertTrue(any(f"Unregister-ScheduledTask -TaskName '{watchdog.old_task_name(self.fdir)}'" in c
                            for c in calls))
        self.assertTrue(any(f"Register-ScheduledTask -TaskName '{watchdog.TASK_PREFIX}'" in c for c in calls))
        self.assertEqual(len(watchdog.load_watch()['families']), 1)     # listed once

    def test_remove_task_unwatches_and_removes_the_machine_task_only_when_nothing_is_left(self):
        # board R36 / R14498: Terminate's watchdog step is idempotent; another family keeps the machine task
        if os.name != 'nt':
            self.skipTest('Windows only')
        calls = []
        info = '{"state":"Ready","last_run":"","last_result":0,"next_run":""}'

        def ps(script, timeout=60):
            calls.append(script)
            if 'Get-ScheduledTask' in script:
                return (0, info) if f"'{watchdog.TASK_PREFIX}'" in script else (0, '')
            return 0, 'OK'
        other = os.path.join(self.tmp.name, '.planning', 'other')
        watchdog.watch_family(self.fdir)
        watchdog.watch_family(other)
        ok, msg = watchdog.remove_task(self.fdir, ps=ps)
        self.assertTrue(ok)
        self.assertIn('stays', msg)
        self.assertFalse(any('Unregister-ScheduledTask' in c for c in calls))
        self.assertEqual(watchdog.load_watch()['families'], [os.path.abspath(other)])
        ok, msg = watchdog.remove_task(other, ps=ps)
        self.assertTrue(ok)
        self.assertIn('removed', msg)
        self.assertTrue(any(f"Unregister-ScheduledTask -TaskName '{watchdog.TASK_PREFIX}'" in c for c in calls))
        calls.clear()
        ok, msg = watchdog.remove_task(other, ps=lambda s, timeout=60: calls.append(s) or (0, ''))
        self.assertTrue(ok)
        self.assertIn('not installed', msg)
        self.assertFalse(any('Unregister-ScheduledTask' in c for c in calls))


class MachineWatchdogTests(unittest.TestCase):
    """R14498: one watchdog per machine keeps every Started family and every member executor of the machine up; a
    crashed executor is restarted at most CRASH_LIMIT times in a row, then left down with the reason shown."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, 'runner')
        os.makedirs(self.home)
        self.config = os.path.join(self.tmp.name, 'runner.json')
        with open(self.config, 'w', encoding='utf-8') as fh:
            json.dump({'home': self.home}, fh)
        self.spawned = []

    def tearDown(self):
        self.tmp.cleanup()

    def spawn(self, argv, log, cwd=None, env=None):
        self.spawned.append((argv, log, env))
        return 4242, 'fake'

    def round(self, now):
        return watchdog.run_machine(spawn=self.spawn, now=now, toaster=None, run_family=lambda f: 0)

    def test_crashed_member_executor_is_restarted_then_given_up_with_the_reason_in_its_status(self):
        """The R14394 reproduction: the executor's launcher ended with a crash (exit 1, not 75) and nobody started
        it again. Now the machine's round starts it, CRASH_LIMIT times in a row, then shows why it stopped."""
        from brickyard import memberhome
        memberhome.ended({'home': self.home, 'config_path': self.config}, 1, out=lambda s: None)  # crash: still
        watchdog.watch_member(self.config, self.home)                                             # on the list
        t = 1000.0
        for n in range(1, watchdog.CRASH_LIMIT + 1):
            self.assertEqual(self.round(t), 0)
            self.assertEqual(len(self.spawned), n)
            argv, log, env = self.spawned[-1]
            self.assertEqual(argv[-3:], ['executor', '--member', os.path.abspath(self.config)])
            self.assertEqual(log, os.path.join(self.home, 'executor.log'))
            self.assertEqual(env[watchdog.FROM_WATCHDOG_ENV], '1')
            self.round(t + 10)                       # within START_GRACE_S: starting, not started twice
            self.assertEqual(len(self.spawned), n)
            t += 300                                 # the next scheduled round: it crashed again
        self.assertEqual(self.round(t), 1)          # gives up: the round fails once (logged, toast)
        self.assertEqual(len(self.spawned), watchdog.CRASH_LIMIT)
        st = memberhome.console_status(self.config)
        msg = st['status']['problems']['watchdog']
        self.assertIn('no longer restarts', msg)
        self.assertIn('last exit code 1', msg)
        self.assertFalse(st['running'])
        self.assertEqual(self.round(t + 300), 0)    # later rounds: quiet, still nothing started
        self.assertEqual(len(self.spawned), watchdog.CRASH_LIMIT)
        with open(watchdog.machine_log(), encoding='utf-8') as fh:
            self.assertIn('no longer restarts', fh.read())
        watchdog.watch_member(self.config, self.home)      # the member starts it again: a fresh streak
        self.round(t + 600)
        self.assertEqual(len(self.spawned), watchdog.CRASH_LIMIT + 1)

    def test_running_member_executor_is_left_alone_and_its_streak_ends(self):
        from brickyard.lock import FileLock
        watchdog.watch_member(self.config, self.home)
        self.round(1000.0)                           # down: started (crash 1)
        with FileLock(os.path.join(self.home, 'launcher.lock'), timeout=1):    # its launcher runs now
            self.round(1000.0 + watchdog.STABLE_S)
        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(watchdog.load_watch()['members'][watchdog._key(self.config)]['crashes'], 0)

    def test_executor_launcher_registers_itself_and_a_clean_stop_unregisters(self):
        """Q9 a: the executor's start puts it under the machine's watchdog, its stop (exit 0) takes it off; a
        launcher the watchdog started keeps the crash streak."""
        from brickyard import launcher, memberhome
        cfg = {'home': self.home, 'config_path': self.config, 'repo': 'x', 'base': None, 'url': 'u', 'token': 't',
               'family': 'f'}
        seen = []

        class Repo:
            path = "x"

            def __init__(self, *a):
                pass

            def pull(self):
                pass

            def code_root(self):
                return None

        def call(argv, env=None, cwd=None):
            seen.append(dict(watchdog.load_watch()['members']))
            return 0
        from unittest import mock
        with mock.patch.object(memberhome, 'Repo', Repo), mock.patch.object(memberhome, 'git_env', lambda c: {}):
            self.assertEqual(memberhome.supervise(cfg, ['executor', '--member', self.config], call=call,
                                                  out=lambda s: None), 0)
            self.assertIn(watchdog._key(self.config), seen[0])          # watched while it ran
            self.assertEqual(watchdog.load_watch()['members'], {})       # a clean stop: unwatched
            watchdog.watch_member(self.config, self.home)
            watchdog.edit_watch(lambda d: d['members'][watchdog._key(self.config)].update(crashes=2))
            with mock.patch.dict(os.environ, {watchdog.FROM_WATCHDOG_ENV: '1'}):
                memberhome.supervise(cfg, ['x'], call=lambda *a, **k: launcher.RESTART + 1, out=lambda s: None)
            g = watchdog.load_watch()['members'][watchdog._key(self.config)]
            self.assertEqual(g['crashes'], 2)                            # started by the watchdog: streak kept
            self.assertEqual(watchdog.last_exit(self.home)['rc'], launcher.RESTART + 1)

    def test_watched_families_are_checked_and_a_gone_folder_leaves_the_list(self):
        fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(fam)
        gone = os.path.join(self.tmp.name, 'gone')
        watchdog.watch_family(fam)
        watchdog.watch_family(gone)
        ran = []
        watchdog.run_machine(spawn=self.spawn, toaster=None, run_family=lambda f: ran.append(f) or 0)
        self.assertEqual(ran, [os.path.abspath(fam)])
        self.assertEqual(watchdog.load_watch()['families'], [os.path.abspath(fam)])


class OwnerExecutorCrashTests(unittest.TestCase):
    """R14498: the owner's executor, too, is restarted after a crash at most CRASH_LIMIT times in a row (the daemon's
    tick and the watchdog both go through ownerexec.ensure); the console's Start starts it over."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = os.path.join(self.tmp.name, 'fam')
        os.makedirs(os.path.join(self.fdir, '_runtime'))
        self.spawned = []

    def tearDown(self):
        self.tmp.cleanup()

    def spawn(self, argv, log, cwd=None, env=None):
        self.spawned.append(argv)
        return 4242, 'fake'

    def test_crash_streak_gives_up_and_start_resets(self):
        from unittest import mock
        from brickyard.daemon import ownerexec
        crashed = {'pid': 999999, 'ctime': None, 'exe': None}      # a record left behind = it crashed
        clock = [1000.0]
        with mock.patch.object(ownerexec, 'service_running', lambda f: True), \
                mock.patch.object(ownerexec, 'enabled', lambda f, p=None: True), \
                mock.patch.object(ownerexec.time, 'time', lambda: clock[0]):
            self.assertEqual(ownerexec.ensure(self.fdir, spawn=self.spawn)[0], 'start')    # first start
            clock[0] += 10
            self.assertEqual(ownerexec.ensure(self.fdir, spawn=self.spawn)[0], 'ok')       # starting
            for n in range(1, watchdog.CRASH_LIMIT + 1):
                clock[0] += 300
                ownerexec.save_record(self.fdir, crashed)
                action, msg = ownerexec.ensure(self.fdir, spawn=self.spawn)
                self.assertEqual(action, 'start', msg)
                self.assertIn(f'restart {n} of {watchdog.CRASH_LIMIT}', msg)
            clock[0] += 300
            action, msg = ownerexec.ensure(self.fdir, spawn=self.spawn)
            self.assertEqual(action, 'gave_up')
            self.assertIn('no longer restarts', msg)
            self.assertEqual(len(self.spawned), watchdog.CRASH_LIMIT + 1)
            ownerexec.reset_gate(self.fdir)                          # the console's Start (power.start)
            clock[0] += 300
            self.assertEqual(ownerexec.ensure(self.fdir, spawn=self.spawn)[0], 'start')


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
        self.assertIn(ended_with_host(), rec['stop_reason'])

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
