"""Processes: the OS process table (parsing, descendants, pid-reuse guards), `ab proc` registrations,
which session owns which process, orphan detection, and the sessions view's JSON shape.
Zero tokens, no process is started except one `python -c pass` that has exited before it is used.

Run: python -m unittest discover -s tests -v   (from the repo root)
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

from brickyard.board import Board  # noqa: E402
from brickyard.control.status import read_statuses, write_status  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.procs import (ProcTable, add_proc, ctimes_readable, pid_alive, proc_ctime,  # noqa: E402
                              proc_exe, procs_path, read_all_procs, read_procs, remove_proc, same_exe,
                              same_process)
from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui import views  # noqa: E402
from brickyard.ui.procs import ownership, read_table  # noqa: E402
from test_ui import make_family  # noqa: E402


T0 = 1.7e9   # a plausible epoch (Windows can't format times near 0)


def rows(*spec):
    """(pid, ppid, exe, ctime) tuples -> table rows."""
    return [{'pid': p, 'ppid': pp, 'exe': e, 'ctime': c} for p, pp, e, c in spec]


# ====================================================================== the table
class TableTest(unittest.TestCase):
    def test_descendants_tree_and_stop(self):
        t = ProcTable(rows((10, 1, 'root', 100), (11, 10, 'a', 101), (12, 10, 'b', 102), (13, 11, 'a1', 103),
                           (14, 13, 'a2', 104), (20, 1, 'other', 50)))
        self.assertEqual(t.descendants(10), [(11, 10, 1), (12, 10, 1), (13, 11, 2), (14, 13, 3)])
        self.assertEqual(t.descendants(10, stop={13}), [(11, 10, 1), (12, 10, 1)])   # 13's subtree belongs elsewhere
        self.assertEqual(t.descendants(99), [])
        self.assertEqual(t.exe(13), 'a1')

    def test_pid_reuse_guards(self):
        # 31 claims parent 30 but was created before it: 30 reused the pid of 31's real (dead) parent
        t = ProcTable(rows((30, 1, 'root', 200), (31, 30, 'stale-link', 150), (32, 30, 'child', 210)))
        self.assertEqual([c for c, _, _ in t.descendants(30)], [32])
        self.assertTrue(t.alive(30))
        self.assertTrue(t.alive(30, ctime=200.5))
        self.assertFalse(t.alive(30, ctime=120))   # recorded ctime differs: another process now has this pid
        self.assertFalse(t.alive(33))

    def test_reused_by_unreadable_process(self):
        # R1196: #45's resident child was pid 20376 (claude.exe, ctime recorded); now 20376 is a SYSTEM
        # svchost.exe whose creation time can't be read (OpenProcess denied) -> not ours, not alive
        t = ProcTable([{'pid': 20376, 'ppid': 900, 'exe': 'svchost.exe'}], ctime_fn=lambda pid: None)
        self.assertFalse(t.alive(20376, ctime=1795036956.0))
        self.assertFalse(t.alive(20376, ctime=1795036956.0, exe='claude.exe'))
        self.assertFalse(t.alive(20376, exe='claude.exe'))          # exe alone differs: reused
        self.assertTrue(t.alive(20376))                             # nothing recorded: plain liveness
        self.assertTrue(t.alive(20376, exe='SVCHOST.EXE'))
        # where the OS gives no creation times at all (`ps` rows), unknown can't mean "someone else's"
        t2 = ProcTable([{'pid': 20376, 'ppid': 900, 'exe': 'claude', 'ctime': None}], ctimes_readable=False)
        self.assertTrue(t2.alive(20376, ctime=1795036956.0, exe='claude'))
        # a child whose creation time can't be read is not discovered under our dead turn process
        t3 = ProcTable(rows((51, 50, 'node', 505), (52, 50, 'svchost.exe', None)))
        self.assertEqual(t3.descendants(50, since=500), [(51, 50, 1)])

    def test_same_process_rule(self):
        live = lambda pid: True   # noqa: E731
        self.assertFalse(same_process(20376, 1795036956.0, alive_fn=live, ctime_fn=lambda p: None))
        self.assertFalse(same_process(20376, 100.0, alive_fn=live, ctime_fn=lambda p: 200.0))
        self.assertTrue(same_process(20376, 100.0, alive_fn=live, ctime_fn=lambda p: 101.0))
        self.assertFalse(same_process(20376, 100.0, 'claude.exe', alive_fn=live, ctime_fn=lambda p: 100.0,
                                      exe_fn=lambda p: 'svchost.exe'))
        self.assertTrue(same_process(20376, 100.0, 'C:\\x\\claude.exe', alive_fn=live, ctime_fn=lambda p: 100.0,
                                     exe_fn=lambda p: 'claude.exe'))
        self.assertTrue(same_process(20376, None, None, alive_fn=live))
        self.assertFalse(same_process(20376, 100.0, alive_fn=lambda p: False))
        self.assertFalse(same_process(None, 100.0))
        self.assertTrue(same_exe('python3.14-config', 'python3.14-conf'))   # Linux comm: 15 characters
        self.assertFalse(same_exe('claude.exe', 'svchost.exe'))

    def test_real_unreadable_pid_is_not_ours(self):
        # on this machine: a running process we can't open (another user / SYSTEM) never counts as a recorded
        # one, and this process (always readable) still does
        me = os.getpid()
        self.assertTrue(same_process(me, proc_ctime(me), proc_exe(me)))
        if not ctimes_readable():
            self.skipTest('this platform gives no creation times')
        self.assertFalse(same_process(me, (proc_ctime(me) or 0) - 1000))
        self.assertFalse(same_process(me, proc_ctime(me), 'svchost.exe'))
        t = ProcTable.read()
        other = next((p for p in t.rows if p > 4 and pid_alive(p) and proc_ctime(p) is None), None)
        if other is None:
            self.skipTest('no unreadable process here')
        self.assertFalse(same_process(other, time.time() - 3600))
        self.assertFalse(t.alive(other, time.time() - 3600))

    def test_dead_parent_children_need_a_since(self):
        # the turn process 40 has exited; Windows keeps 40 as its children's parent pid
        t = ProcTable(rows((41, 40, 'server', 505), (42, 41, 'bundler', 506), (43, 40, 'older', 300)))
        self.assertEqual(t.descendants(40), [])                       # no since: the pid may be anyone's
        self.assertEqual(t.descendants(40, since=500), [(41, 40, 1), (42, 41, 2)])

    def test_merge_overrides_and_lazy_ctime(self):
        calls = []
        t = ProcTable([{'pid': 5, 'ppid': 1, 'exe': 'x'}], ctime_fn=lambda pid: calls.append(pid) or 77.0)
        self.assertEqual(t.ctime(5), 77.0)
        self.assertEqual(t.ctime(5), 77.0)
        self.assertEqual(calls, [5])                                  # looked up once
        t.merge(rows((5, 2, 'y', 1.0)))
        self.assertEqual((t.exe(5), t.ctime(5), t.kids), ('y', 1.0, {1: [], 2: [5]}))   # moved to its new parent
        t.merge([{'pid': 'bad'}, {'nope': 1}])                        # junk rows are skipped
        self.assertEqual(len(t.rows), 1)

    def test_os_table_has_this_process(self):
        t = ProcTable.read()
        self.assertIsNone(t.error)
        me = os.getpid()
        self.assertIn(me, t)
        self.assertTrue(t.exe(me))
        self.assertEqual(t.rows[me]['ppid'], os.getppid())
        ct = t.ctime(me)
        if ct is not None:
            self.assertLess(ct, time.time() + 1)
            self.assertTrue(t.alive(me, ct))
        self.assertIn((me, os.getppid()), [(c, p) for c, p, _ in t.descendants(os.getppid())])   # R11189: no time bound

    def test_extra_rows_from_the_runtime(self):
        class R:
            def extra_processes(self):
                return rows((9100001, 1, 'remote', 1.0))

        class Broken:
            def extra_processes(self):
                raise RuntimeError('no')
        self.assertIn(9100001, read_table(R()))
        self.assertIn(os.getpid(), read_table(Broken()))


# ====================================================================== registrations + `ab proc`
def ab(fdir, wl, inst, *args):
    env = dict(os.environ, PYTHONPATH=SRC)
    for k in ('AB_CONFIG', 'AB_INSTANCE', 'AB_WORKLOAD', 'AB_BOARD', 'AB_PLAN_DIR'):
        env.pop(k, None)
    cmd = [sys.executable, '-m', 'brickyard', '--board', os.path.join(fdir, '_board')]
    cmd += (['--as', wl] if wl else []) + (['--instance', inst] if inst else []) + list(args)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_relabel_remove(self):
        add_proc(self.fdir, 'scripts', 's1', 123, 'dev server', cmd='npm run dev', now=T0 + 10, ctime=T0 + 5, exe='node')
        add_proc(self.fdir, 'scripts', 's1', 124, 'watcher', now=T0 + 11, ctime=T0 + 6, exe='python')
        add_proc(self.fdir, 'scripts', 's1', 123, 'dev server :5173', now=T0 + 12, ctime=T0 + 5, exe='node')   # re-label
        got = read_procs(self.fdir, 'scripts', 's1')
        self.assertEqual([(p['pid'], p['label']) for p in got], [(124, 'watcher'), (123, 'dev server :5173')])
        self.assertEqual(read_all_procs(self.fdir)[0]['instance'], 's1')
        self.assertEqual(remove_proc(self.fdir, 'scripts', 's1', 124)['label'], 'watcher')
        self.assertIsNone(remove_proc(self.fdir, 'scripts', 's1', 999))
        remove_proc(self.fdir, 'scripts', 's1', 123)
        self.assertFalse(os.path.exists(procs_path(self.fdir, 'scripts', 's1')))   # empty -> file removed

    def test_procs_file_is_not_a_status(self):
        write_status(self.fdir, 'scripts', 's1', 'running')
        add_proc(self.fdir, 'scripts', 's1', 123, 'x', ctime=T0, exe='x')
        self.assertEqual([s['instance'] for s in read_statuses(self.fdir)], ['s1'])

    def test_cli(self):
        me = os.getpid()
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'test runner',
                     '--cmd', 'python -m unittest')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'registered pid {me}', out)
        e = read_procs(self.fdir, 'scripts', 's1')[0]
        self.assertEqual((e['pid'], e['label'], e['cmd']), (me, 'test runner', 'python -m unittest'))
        self.assertTrue(e.get('exe'))
        if os.name == 'nt' or os.path.isdir('/proc'):
            self.assertIn('ctime', e)
        rc, out = ab(self.fdir, 'scripts', 's1', '--json', 'proc', 'list')
        self.assertEqual(rc, 0, out)
        self.assertEqual([(x['pid'], x['alive']) for x in json.loads(out)], [(me, True)])
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'list')
        self.assertIn('running', out)
        self.assertEqual(ab(self.fdir, 'scripts', 's2', '--json', 'proc', 'list'), (0, '[]'))   # per instance
        self.assertEqual(ab(self.fdir, 'scripts', 's1', 'proc', 'rm', '--pid', str(me))[0], 0)
        self.assertEqual(ab(self.fdir, 'scripts', 's1', 'proc', 'rm', '--pid', str(me))[0], 4)
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(dead.pid), '--label', 'gone')
        self.assertEqual(rc, 4, out)
        self.assertEqual(ab(self.fdir, 'scripts', None, 'proc', 'list')[0], 2)   # no instance id


# ====================================================================== R1688: `ab proc add --keep`
class KeepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)   # a cleanup, not tearDown: runs after _stop (cleanups are LIFO)
        self.fdir = make_family(self.tmp.name)

    def test_cli_keep_fields(self):
        me = os.getpid()
        log = os.path.join(self.tmp.name, 'guard.log')
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'guard', '--keep',
                     '--on-exit', 'user', '--log', log)
        self.assertEqual(rc, 0, out)
        self.assertIn('reported to user', out)
        e = read_procs(self.fdir, 'scripts', 's1')[0]
        self.assertEqual((e['keep'], e['on_exit'], e['log']), (True, 'user', os.path.abspath(log)))
        self.assertIn('[keep]', ab(self.fdir, 'scripts', 's1', 'proc', 'list')[1])
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'x', '--on-exit', 'user')
        self.assertEqual(rc, 2, out)   # --on-exit without --keep

    def test_kept_is_never_orphaned(self):
        add_proc(self.fdir, 'upkeep', 'gone-sess', 8000, 'net guard', ctime=T0, exe='python', keep=True)
        add_proc(self.fdir, 'upkeep', 'gone-sess', 8004, 'old kernel', ctime=T0, exe='python')
        table = ProcTable(rows((8000, 1, 'python', T0), (8004, 1, 'python', T0)))
        snap = views.Snapshot(self.fdir, proc_table=table)
        own = ownership(snap, table)
        self.assertEqual([p['pid'] for p in own['orphans']['upkeep']], [8004])
        self.assertEqual([(p['pid'], p['on_exit'], p['alive']) for p in own['kept']['upkeep']], [(8000, 'upkeep', True)])
        self.assertNotIn('gone-sess', own['by_instance'])
        alert = {a['id']: a for a in views.alerts(snap)}['orphans:upkeep']
        self.assertEqual(alert['pids'], [8004])
        wl = next(w for w in views.sessions(snap)['workloads'] if w['name'] == 'upkeep')
        self.assertEqual([(p['pid'], p['keep']) for p in wl['kept']], [(8000, True)])

    def test_daemon_reports_a_kept_process_once_it_is_gone(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        log = os.path.join(self.tmp.name, 'guard.log')
        with open(log, 'w', encoding='utf-8') as fh:
            fh.write(''.join(f'line {i}\n' for i in range(40)) + 'link down\n')
        add_proc(self.fdir, 'scripts', 's1', p.pid, 'net guard', cmd='python guard.py', keep=True, log=log)
        add_proc(self.fdir, 'scripts', 's1', 9100001, 'to the user', ctime=T0, exe='python', keep=True, on_exit='user')
        rt = FakeRuntime()
        board = Board(os.path.join(self.fdir, '_board'))

        def cards():
            return sorted((i for i in board.fold().values() if i['title'].startswith('long-running process stopped')),
                          key=lambda i: i['seq'])
        tick(self.fdir, rt)
        self.assertEqual([(c['to'], c['title']) for c in cards()],
                         [('user', 'long-running process stopped: to the user')])   # 9100001 never ran
        self.assertEqual([e['label'] for e in read_procs(self.fdir, 'scripts', 's1')], ['net guard'])
        p.kill()
        p.wait()
        tick(self.fdir, rt)
        got = cards()
        self.assertEqual([(c['to'], c['kind']) for c in got], [('user', 'request'), ('scripts', 'request')])
        self.assertEqual([c.get('modify') for c in got], [None, True])   # R8894: the worker's card states it
        body = got[1]['body']
        for want in ('net guard', 'python guard.py', 'link down', 'line 39', 'ab proc add --keep'):
            self.assertIn(want, body)
        self.assertNotIn('line 20\n', body)   # only the tail
        self.assertEqual(read_procs(self.fdir, 'scripts', 's1'), [])
        tick(self.fdir, rt)
        self.assertEqual(len(cards()), 2)   # reported once

    # ------------------------------------------------------------------ R11199: proc:<pid> wait gate
    def test_keep_puts_the_held_card_on_proc_and_its_exit_gives_the_card_back(self):
        board = Board(os.path.join(self.fdir, '_board'))
        card = board.post('request', 'scripts', 'user', 'train it')['id']
        board.claim(card, 'scripts', 's1')
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(p.pid), '--label', 'train', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'{card} now waits on it (proc:{p.pid})', out)
        it = board.fold()[card]
        self.assertEqual((it['state'], it['waiting']['on'], it['waiting'].get('resume')),
                         ('claimed', [f'proc:{p.pid}'], True))
        rt = FakeRuntime()
        tick(self.fdir, rt)
        it = board.fold()[card]
        self.assertEqual((it['state'], it['waiting']['pending']), ('claimed', [f'proc:{p.pid}']))   # still running
        p.kill()
        p.wait()
        tick(self.fdir, rt)
        it = board.fold()[card]
        self.assertFalse(it.get('waiting'))                      # back to open (a fresh instance may claim it)
        self.assertNotEqual(it['state'], 'done')
        self.assertTrue(any('`train`' in n['text'] and '已结束' in n['text'] for n in it['notes']))
        self.assertFalse([i for i in board.fold().values() if i['title'].startswith('long-running process stopped')])
        self.assertEqual(read_procs(self.fdir, 'scripts', 's1'), [])

    def test_keep_without_a_held_card_keeps_the_old_card(self):
        me = os.getpid()
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'guard', '--keep')
        self.assertEqual(rc, 0, out)
        self.assertIn('reported to scripts', out)

    def test_wait_on_an_unregistered_pid(self):
        board = Board(os.path.join(self.fdir, '_board'))
        card = board.post('request', 'scripts', 'user', 'watch it')['id']
        board.claim(card, 'scripts', 's1')
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        board.wait(card, 's1', [f'proc:{dead.pid}'], 'finish')
        self.assertEqual(board.proc_gates(), {dead.pid: [card]})
        tick(self.fdir, FakeRuntime())
        it = board.fold()[card]
        self.assertFalse(it.get('waiting'))
        self.assertTrue(any(f'pid {dead.pid} 已结束' in n['text'] for n in it['notes']))

    # ------------------------------------------------------------------ R1709: --on-exit restart
    def test_cli_restart_needs_cmd_and_records_cwd(self):
        me = os.getpid()
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'g', '--keep',
                     '--on-exit', 'restart')
        self.assertEqual(rc, 2, out)
        self.assertEqual(read_procs(self.fdir, 'scripts', 's1'), [])
        rc, out = ab(self.fdir, 'scripts', 's1', 'proc', 'add', '--pid', str(me), '--label', 'g', '--keep',
                     '--on-exit', 'restart', '--cmd', 'python guard.py')
        self.assertEqual(rc, 0, out)
        self.assertIn('restarts it', out)
        e = read_procs(self.fdir, 'scripts', 's1')[0]
        self.assertEqual((e['on_exit'], e['cmd'], e['cwd']), ('restart', 'python guard.py', os.getcwd()))
        with self.assertRaises(ValueError):
            add_proc(self.fdir, 'scripts', 's1', me, 'g', keep=True, on_exit='restart')

    def _stop(self, pid):
        """The daemon-started process (we hold no handle) exits once the file 'stop' exists in its cwd; wait
        until the OS says it is gone."""
        open(os.path.join(self.tmp.name, 'stop'), 'w').close()
        while pid_alive(pid) is not False:             # R11189: no deadline
            time.sleep(0.05)

    def test_daemon_restarts_a_gone_process_then_gives_up(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        log = os.path.join(self.tmp.name, 'guard.log')
        cmd = subprocess.list2cmdline([sys.executable, '-c', 'import os, time; print("up", flush=True); '
                                       '[time.sleep(0.05) for _ in iter(lambda: os.path.exists("stop"), True)]'])
        add_proc(self.fdir, 'scripts', 's1', p.pid, 'net guard', cmd=cmd, keep=True, on_exit='restart', log=log,
                 cwd=self.tmp.name)
        rt = FakeRuntime()
        board = Board(os.path.join(self.fdir, '_board'))

        def cards():
            return [i for i in board.fold().values() if i['title'].startswith('long-running process stopped')]
        tick(self.fdir, rt)
        self.assertEqual(read_procs(self.fdir, 'scripts', 's1')[0]['pid'], p.pid)   # still running: untouched
        p.kill()
        p.wait()
        tick(self.fdir, rt)
        self.assertEqual(cards(), [])   # restarted: no card
        e = read_procs(self.fdir, 'scripts', 's1')[0]
        self.addCleanup(self._stop, e['pid'])
        self.assertNotEqual(e['pid'], p.pid)
        self.assertTrue(pid_alive(e['pid']))
        self.assertEqual((e['label'], e['cmd'], e['keep'], e['on_exit'], e['log'], e['cwd'], len(e['restarts'])),
                         ('net guard', cmd, True, 'restart', log, self.tmp.name, 1))
        acts = [json.loads(x) for x in open(os.path.join(self.fdir, '_runtime', 'actions.jsonl'), encoding='utf-8')]
        self.assertTrue(any(a.get('action') == 'kept_proc_restart' and a.get('pid') == e['pid'] for a in acts), acts)
        while 'up' not in open(log, encoding='utf-8').read():   # its output goes to the log; R11189: no deadline
            time.sleep(0.05)
        # crash loop: three restarts within the hour -> no fourth, a card to the registering workload
        now = time.time()
        add_proc(self.fdir, 'scripts', 's1', e['pid'], 'net guard', cmd=cmd, keep=True, on_exit='restart', log=log,
                 cwd=self.tmp.name, restarts=[now - 7200, now - 600, now - 300, now - 60])
        self._stop(e['pid'])
        self.assertIs(pid_alive(e['pid']), False)
        tick(self.fdir, rt)
        got = cards()
        self.assertEqual([(c['to'], c['kind']) for c in got], [('scripts', 'request')])
        self.assertIn('already restarted 3 times', got[0]['body'])
        self.assertEqual(read_procs(self.fdir, 'scripts', 's1'), [])


# ====================================================================== ownership + orphans
class OwnershipTest(unittest.TestCase):
    # R1540 (from PR #1): the fake pids below; the table also holds this process's real pid, one row per pid
    FAKE_PIDS = {5000, 5004, 5008, 5012, 6000, 6004, 6008, 7000, 7004, 8000, 8004, 9000, 9100}

    def setUp(self):
        if os.getpid() in self.FAKE_PIDS:   # Windows pids are low multiples of 4, so a test worker can get one
            self.skipTest(f'this process has pid {os.getpid()}, one of the fake pids')
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 4,   # Desired = warm count
                                                 'scale_by_backlog': False})
        self.rt = FakeRuntime()
        board = Board(os.path.join(self.fdir, '_board'))
        for wl in ('scripts', 'female'):   # R7216: an instance starts only with an item the daemon claims for it;
            board.post('request', wl, 'user', f'held by {wl}')   # R5253: it holds it, so it stays after the turn
        tick(self.fdir, self.rt)
        for inst in list(self.rt.turns):
            self.rt.finish(inst, cost_usd=0.1, context_pct=20.0, result='ok')
        tick(self.fdir, self.rt)
        reg = Registry(self.fdir)
        self.S = next(r['id'] for r in reg.active() if r['workload'] == 'scripts')
        self.F = next(r['id'] for r in reg.active() if r['workload'] == 'female')
        now = time.time()
        T = reg.instances[self.S]['turn']['started_t']
        reg.instances[self.S]['handle']['pid'] = 5000          # its last turn has exited
        reg.instances[self.F]['handle']['pid'] = 6000          # its turn process is still there
        Tf = reg.instances[self.F]['turn']['started_t']
        reg.instances['old-1'] = {'id': 'old-1', 'workload': 'scripts', 'name': 'fam/scripts#0', 'state': 'stopped',
                                  'successor': self.S, 'stopped_t': now - 3600,'handle': {'pid': 7000},
                                  'turn': {'n': 3, 'started_t': now - 4000, 'running': False}}
        reg.save()
        # an interactive upkeep session went stale; one session lives only on the board; one is gone
        write_status(self.fdir, 'upkeep', 'sess-x', 'idle', now=now - 3 * 3600)
        add_proc(self.fdir, 'upkeep', 'sess-x', 8000, 'docs server', ctime=now - 4 * 3600, exe='python')
        add_proc(self.fdir, 'upkeep', 'sess-x', 8004, 'exited server', ctime=now - 4 * 3600, exe='python')
        Board(os.path.join(self.fdir, '_board')).post('report', 'user', 'analysis', 'working', instance='live-sess')
        add_proc(self.fdir, 'analysis', 'live-sess', 9000, 'notebook kernel', ctime=now - 60, exe='python')
        add_proc(self.fdir, 'analysis', 'gone-sess', 9100, 'old kernel', ctime=now - 9000, exe='python')
        add_proc(self.fdir, 'female', self.F, 6008, 'preview :8000', ctime=Tf + 3, exe='python')
        self.table = ProcTable(rows(
            (5004, 5000, 'node', T + 1), (5008, 5004, 'esbuild', T + 2),   # left running by S's last turn
            (5012, 5000, 'unrelated', T - 5000),                          # pid 5000 belonged to someone else then
            (6000, 1, 'agent-turn', Tf), (6004, 6000, 'bash', Tf + 1), (6008, 6004, 'python', Tf + 3),
            (os.getpid(), 6000, 'console', Tf + 4),                       # never listed as anyone's child
            (7004, 7000, 'tail', now - 3900),                             # child of the rotated instance's turn
            (8000, 1, 'python', now - 4 * 3600),
            (9000, 1, 'python', now - 60), (9100, 1, 'python', now - 9000)))
        self.snap = views.Snapshot(self.fdir, proc_table=self.table)

    def tearDown(self):
        self.tmp.cleanup()

    def test_assignment(self):
        own = ownership(self.snap, self.table)
        s = [(p['pid'], p['how'], p['depth'], p.get('parent_gone')) for p in own['by_instance'][self.S]]
        self.assertEqual(s, [(5004, 'discovered', 0, True), (5008, 'discovered', 1, False)])
        f = [(p['pid'], p['how'], p['depth']) for p in own['by_instance'][self.F]]
        # registered wins over discovered for 6008; the console's own pid is never listed
        self.assertEqual(sorted(f), [(6000, 'runtime', 0), (6004, 'discovered', 1), (6008, 'registered', 0)])
        self.assertEqual([p['pid'] for p in own['by_instance']['live-sess']], [9000])
        self.assertEqual(own['procs_only'], {'analysis': ['live-sess']})
        self.assertNotIn(os.getpid(), [p['pid'] for ps in own['by_instance'].values() for p in ps])

    def test_orphans(self):
        own = ownership(self.snap, self.table)
        orph = {wl: [(p['pid'], p['instance']) for p in ps] for wl, ps in own['orphans'].items()}
        self.assertEqual(orph, {'scripts': [(7004, 'old-1')], 'upkeep': [(8000, 'sess-x')],
                                'analysis': [(9100, 'gone-sess')]})   # 8004 has exited: not listed
        why = {p['instance']: p['why'] for ps in own['orphans'].values() for p in ps}
        self.assertIn('rotated to', why['old-1'])
        self.assertIn('stale', why['sess-x'])
        self.assertIn('no recent board activity', why['gone-sess'])
        alerts = {a['id']: a for a in views.alerts(self.snap)}
        self.assertEqual(alerts['orphans:upkeep']['pids'], [8000])
        self.assertEqual(alerts['orphans:upkeep']['level'], 'warn')
        self.assertIn('docs server', alerts['orphans:upkeep']['reason'])
        self.assertIn('orphans:scripts', alerts)
        waiting = views.waiting(self.snap)
        self.assertIn('orphans:analysis', [x['id'] for x in waiting['items'] if x['type'] == 'alert'])

    def test_just_stopped_instance_is_exiting_not_orphaned(self):
        # R665: an instance stopped seconds ago (its turn wrote its result; the agent process and its MCP
        # servers are still shutting down) is not an orphan alert; past the grace it is one again
        reg = Registry(self.fdir)
        reg.instances['old-1']['stopped_t'] = time.time() - 10
        reg.save()
        snap = views.Snapshot(self.fdir, proc_table=self.table)
        own = ownership(snap, self.table)
        self.assertNotIn('scripts', own['orphans'])
        self.assertNotIn('orphans:scripts', {a['id'] for a in views.alerts(snap)})
        snap.view['policy']['orphan_grace'] = 5
        self.assertEqual([p['pid'] for p in ownership(snap, self.table)['orphans']['scripts']], [7004])

    def test_recent_orphan_is_listed_but_not_alerted(self):
        # R936: orphaned 10 minutes ago: listed under its workload, no alert until `orphan_alert_after`
        reg = Registry(self.fdir)
        reg.instances['old-1']['stopped_t'] = time.time() - 600
        reg.save()
        snap = views.Snapshot(self.fdir, proc_table=self.table)
        self.assertEqual([p['pid'] for p in ownership(snap, self.table)['orphans']['scripts']], [7004])
        ids = {a['id'] for a in views.alerts(snap)}
        self.assertNotIn('orphans:scripts', ids)
        self.assertIn('orphans:upkeep', ids)          # stale for hours: alerted
        self.assertIn('orphans:analysis', ids)        # no known end time: alerted
        snap = views.Snapshot(self.fdir, proc_table=self.table)
        snap.view['policy']['orphan_alert_after'] = 300
        self.assertIn('orphans:scripts', {a['id'] for a in views.alerts(snap)})

    def test_sessions_shape(self):
        s = views.sessions(self.snap)
        self.assertEqual(set(s), {'daemon', 'monitors', 'residual_worktrees', 'workloads', 'queue', 'health',
                                  'activity', 'activity_total', 'actions_file'})
        self.assertEqual(s['daemon']['console']['pid'], os.getpid())
        self.assertIsNone(s['daemon']['proc_table_error'])
        wl = {w['name']: w for w in s['workloads']}
        inst = {i['id']: i for w in s['workloads'] for i in w['instances']}
        self.assertEqual([p['pid'] for p in inst[self.S]['processes']], [5004, 5008])
        p = inst[self.S]['processes'][0]
        self.assertEqual(set(p), {'pid', 'label', 'exe', 'cmd', 'how', 'alive', 'since', 'ppid', 'depth',
                                  'parent_gone'})
        self.assertLessEqual(len(inst[self.S]['actions']), 3)
        self.assertEqual(inst[self.S]['actions'][0]['action'], 'turn_end')   # newest first
        self.assertEqual(inst['live-sess']['source'], 'procs')
        o = wl['upkeep']['orphans'][0]
        self.assertEqual((o['pid'], o['instance'], o['label']), (8000, 'sess-x', 'docs server'))
        self.assertEqual([o['pid'] for o in wl['scripts']['orphans']], [7004])
        # family-level log only: entries without an instance (held / approve …)
        self.assertTrue(s['activity'])
        self.assertTrue(all(a['action'] in ('held', 'approve') for a in s['activity']), s['activity'])

    def test_demo_has_every_kind(self):
        from brickyard.ui.demo import EchoRuntime, build_demo, demo_policy_path
        with tempfile.TemporaryDirectory() as d:
            fdir = build_demo(d)
            with open(demo_policy_path(fdir), encoding='utf-8') as fh:
                opts = json.load(fh)['runtime']['options']
            snap = views.Snapshot(fdir, runtime=EchoRuntime(**opts))
            s = views.sessions(snap)
            hows = [p['how'] for w in s['workloads'] for i in w['instances'] for p in i['processes']]
            self.assertEqual(hows.count('discovered'), 2)
            self.assertEqual(hows.count('registered'), 1)
            self.assertEqual(hows.count('status'), 1)
            self.assertEqual([len(w['orphans']) for w in s['workloads'] if w['orphans']], [1])
            self.assertIn('orphans:upkeep', [a['id'] for a in views.alerts(snap)])


if __name__ == '__main__':
    unittest.main()
