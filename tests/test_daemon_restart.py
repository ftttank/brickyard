"""Daemon self-restarts (board R195): propose when the code is newer than the daemon, act on the user's
answer once, hand run.lock over to a successor.

Run: python -m pytest tests/test_daemon_restart.py   (from the repo root)
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_ui import make_family  # noqa: E402

from brickyard.board import Board  # noqa: E402
from brickyard.daemon import cli as dcli, selfrestart  # noqa: E402
from brickyard.daemon.registry import plan_usage_current  # noqa: E402
from brickyard.lock import FileLock, LockTimeout  # noqa: E402
from brickyard.procs import pid_alive  # noqa: E402


class PendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0})
        self.board = Board(os.path.join(self.fdir, '_board'))
        self.rec = {'pid': 4242, 'ctime': 1000.0, 'started_t': 1000.0}
        self.mtime = None   # None: code not newer

    def tearDown(self):
        self.tmp.cleanup()

    def pending(self, propose=True):
        return selfrestart.pending(self.fdir, self.rec, newer=lambda rec: self.mtime, propose=propose)

    def answer(self, rid, text):
        self.board.claim(rid, 'user', 'ui', lease_s=600)
        self.board.done(rid, 'ui', text)

    def requests(self):
        return [i for i in self.board.fold().values() if i.get('type') == selfrestart.TYPE]

    def test_proposes_once_per_code_version(self):
        self.assertEqual(self.pending(), (None, []))               # code not newer: nothing
        self.mtime = 2000.0
        hit, acts = self.pending()
        self.assertIsNone(hit)
        self.assertEqual([a['action'] for a in acts], ['daemon_restart_proposed'])
        (r,) = self.requests()
        self.assertEqual((r['to'], r['from'], r['recommend']), ('user', 'daemon', 'approve'))
        self.assertEqual([o['key'] for o in r['options']], ['approve', 'reject'])
        self.assertEqual(self.pending(), (None, []))               # still open: not asked twice
        self.answer(r['id'], 'reject: Not now')
        hit, acts = self.pending()
        self.assertIsNone(hit)
        self.assertEqual([a['action'] for a in acts], ['daemon_restart'])
        self.assertEqual(self.pending(), (None, []))               # rejected: not re-asked for the same code
        self.assertEqual(len(self.requests()), 1)
        self.mtime = 3000.0                                        # the next change: asked again
        self.assertEqual([a['action'] for a in self.pending()[1]], ['daemon_restart_proposed'])
        self.assertEqual(len(self.requests()), 2)

    def test_approve_is_acted_on_once(self):
        self.mtime = 2000.0
        self.pending()
        (r,) = self.requests()
        self.answer(r['id'], 'approve: Restart the daemon')
        hit, acts = self.pending()
        self.assertEqual(hit['id'], r['id'])
        self.assertEqual(acts, [])                                 # no new proposal while restarting
        self.assertEqual(self.pending(), (None, []))               # handled: never again

    def test_agent_request_reject_tells_the_agent(self):
        rid = self.board.post('request', 'user', 'scripts', 'restart the daemon?', type=selfrestart.TYPE)['id']
        cid = self.board.post('request', 'user', 'scripts', 'restart the daemon?', type=selfrestart.TYPE)['id']
        self.assertEqual(self.pending(), (None, []))               # unanswered: nothing
        self.answer(rid, 'no thanks')
        self.board.cancel(cid, 'ui', 'nah')
        hit, acts = self.pending()
        self.assertIsNone(hit)
        self.assertEqual([a['id'] for a in acts], [rid])
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and rid in i['refs']]
        self.assertEqual([(n['to'], n['from']) for n in notes], [('scripts', 'daemon')])

    def test_proposals_off(self):
        self.mtime = 2000.0
        self.assertEqual(self.pending(propose=False), (None, []))
        self.assertEqual(self.requests(), [])

    def test_code_newer_ignores_ui(self):
        root = os.path.join(self.tmp.name, 'pkg')
        os.makedirs(os.path.join(root, 'ui'))
        os.makedirs(os.path.join(root, 'daemon'))
        ui, core = os.path.join(root, 'ui', 'x.py'), os.path.join(root, 'daemon', 'core.py')
        for f in (ui, core):
            open(f, 'w').close()
        os.utime(core, (900, 900))
        os.utime(ui, (5000, 5000))
        self.assertIsNone(selfrestart.code_newer(self.rec, root))  # only the console's code changed
        os.utime(core, (5000, 5000))
        self.assertEqual(selfrestart.code_newer(self.rec, root), 5000)

    def test_record(self):
        rec = selfrestart.write_record(self.fdir, ['--family-dir', self.fdir, 'run'], log='x.log')
        self.assertEqual(selfrestart.read_record(self.fdir), rec)
        self.assertEqual(rec['pid'], os.getpid())
        self.assertEqual(rec['argv'][1:], ['-m', 'brickyard.daemon', '--family-dir', self.fdir, 'run'])
        self.assertEqual(rec['log'], 'x.log')


class HandOverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0})
        self.rec = selfrestart.write_record(self.fdir, ['run'], log=os.path.join(self.tmp.name, 'out.txt'))
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def release(self):
        self.calls.append('release')

    def reacquire(self, ok=True):
        self.calls.append('reacquire')
        return ok

    def test_successor_reports(self):
        def spawn(rec, fdir):
            self.calls.append('spawn')
            selfrestart.write_record(fdir, ['run'], pid=99999)   # what the successor writes once it holds the lock
            return 99999
        ok, msg = selfrestart.hand_over(self.fdir, self.rec, self.release, self.reacquire, spawn=spawn,
                                        alive=lambda pid: True)
        self.assertTrue(ok, msg)
        self.assertEqual(self.calls, ['spawn', 'release'])
        self.assertIn('handed over to pid 99999', msg)

    def test_successor_dies_old_one_keeps_the_lock(self):
        ok, msg = selfrestart.hand_over(self.fdir, self.rec, self.release, self.reacquire,
                                        spawn=lambda rec, fdir: 99999, alive=lambda pid: False)
        self.assertFalse(ok)
        self.assertEqual(self.calls, ['release', 'reacquire'])
        self.assertIn('keeps running', msg)

    def test_spawn_fails_nothing_released(self):
        def spawn(rec, fdir):
            raise OSError('boom')
        ok, msg = selfrestart.hand_over(self.fdir, self.rec, self.release, self.reacquire, spawn=spawn)
        self.assertFalse(ok)
        self.assertEqual(self.calls, [])

    def test_self_restart_posts_notice_on_failure_only(self):
        b = Board(os.path.join(self.fdir, '_board'))
        rid = b.post('request', 'user', 'daemon', 'restart?', type=selfrestart.TYPE)['id']
        b.claim(rid, 'user', 'ui', lease_s=600)
        b.done(rid, 'ui', 'approve: Restart the daemon')
        logged = []
        done = dcli.self_restart(self.fdir, self.rec, self.release, self.reacquire, logged.append,
                                 hand_over=lambda *a: (False, 'it failed'))
        self.assertFalse(done)
        self.assertEqual([e['action'] for e in logged], ['daemon_restart'])
        notes = [i for i in b.fold().values() if i['kind'] == 'notice' and rid in i['refs']]
        self.assertEqual([n['to'] for n in notes], ['user'])


class PlanUsageTest(unittest.TestCase):
    def test_stale_and_reset_readings_are_void(self):
        self.assertEqual(plan_usage_current({'pct': 98, 't': 100}, 100 + 3600, 5 * 3600)['pct'], 98)
        self.assertIsNone(plan_usage_current({'pct': 98, 't': 100}, 100 + 6 * 3600, 5 * 3600))   # no resetsAt
        self.assertIsNone(plan_usage_current({'pct': 98, 't': 100, 'resets_t': 200}, 300, 5 * 3600))
        self.assertIsNone(plan_usage_current(None, 300, 5 * 3600))


class LiveHandOverTest(unittest.TestCase):
    """A real `run` loop hands run.lock to a real successor after the user approved."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0, 'interval': '1s', 'propose_daemon_restart': False})
        self.log = os.path.join(self.tmp.name, 'daemon.out.txt')
        self.pids = []

    def tearDown(self):
        for pid in self.pids:
            if pid_alive(pid):
                try:
                    os.kill(pid, 15)
                except OSError:
                    pass
        time.sleep(0.5)
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def read_log(self):
        with open(self.log, encoding='utf-8', errors='replace') as fh:
            return fh.read()

    def wait_record(self, not_pid=None, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            rec = selfrestart.read_record(self.fdir)
            if rec and rec['pid'] != not_pid:
                return rec
            time.sleep(0.2)
        self.fail('daemon never wrote its record; log: ' + self.read_log()[-2000:])

    def test_hand_over_a_real_daemon(self):
        env = dict(os.environ, PYTHONPATH=selfrestart.SRC_DIR)
        env.pop(selfrestart.TAKEOVER_ENV, None)
        with open(self.log, 'a', encoding='utf-8') as out:
            # the record's pid is checked against p.pid: a Windows venv python.exe is a launcher whose
            # child is the real interpreter (another pid); brickyard needs no venv package, so start the real one
            real_py = getattr(sys, '_base_executable', None) or sys.executable
            p = subprocess.Popen([real_py, '-m', 'brickyard.daemon', '--family-dir', self.fdir,
                                  '--runtime', 'fake', 'run'], env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, cwd=self.tmp.name)
        self.pids.append(p.pid)
        rec = self.wait_record()
        self.assertEqual(rec['pid'], p.pid)
        self.assertEqual(os.path.normcase(os.path.abspath(rec['log'])), os.path.normcase(os.path.abspath(self.log)))
        b = Board(os.path.join(self.fdir, '_board'))
        rid = b.post('request', 'user', 'daemon', 'restart?', type=selfrestart.TYPE,
                     options=selfrestart.OPTIONS, recommend='approve')['id']
        b.claim(rid, 'user', 'ui', lease_s=600)
        b.done(rid, 'ui', 'approve: Restart the daemon')
        new = self.wait_record(not_pid=p.pid, timeout=60)
        self.pids.append(new['pid'])
        p.wait(timeout=30)                                          # the old one exits
        self.assertEqual(p.returncode, 0)
        self.assertTrue(pid_alive(new['pid']))
        with self.assertRaises(LockTimeout):                         # the successor holds run.lock
            with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=0.5):
                pass
        log = self.read_log()
        self.assertEqual(log.count('daemon: '), 2, log)              # both headers: appended, not overwritten
        self.assertIn(f'took over from pid {p.pid}', log)
        acts = [json.loads(x) for x in open(os.path.join(self.fdir, '_runtime', 'actions.jsonl'), encoding='utf-8')]
        self.assertTrue(any(a['action'] == 'daemon_restart' and a.get('ok') for a in acts))


if __name__ == '__main__':
    unittest.main()
