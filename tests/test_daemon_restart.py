"""Daemon self-restarts (board R195): propose when the code is newer than the daemon, act on the user's
answer once, exit for the launcher to start the new code (R10306-4).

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

from realprocs import end_recorded  # noqa: E402
from test_ui import make_family  # noqa: E402

from brickyard import launcher  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.daemon import cli as dcli, selfrestart  # noqa: E402
from brickyard.daemon.registry import plan_usage_current  # noqa: E402
from brickyard.lock import FileLock, LockTimeout  # noqa: E402
from brickyard.procs import pid_alive, proc_ctime, proc_exe  # noqa: E402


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


class ApprovedRestartTest(unittest.TestCase):
    """R10306-4: an approved restart = exit for the launcher; no hand-over that can half-fail."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0})
        self.rec = selfrestart.write_record(self.fdir, ['run'], log=os.path.join(self.tmp.name, 'out.txt'),
                                            launcher=os.getpid())
        self.board = Board(os.path.join(self.fdir, '_board'))

    def tearDown(self):
        self.tmp.cleanup()

    def approve(self, asker):
        rid = self.board.post('request', 'user', asker, 'restart?', type=selfrestart.TYPE)['id']
        self.board.claim(rid, 'user', 'ui', lease_s=600)
        self.board.done(rid, 'ui', 'approve: Restart the daemon')
        return rid

    def test_record_names_the_launcher(self):
        self.assertEqual(self.rec['launcher']['pid'], os.getpid())
        self.assertTrue(launcher.running(self.rec))
        self.assertFalse(launcher.running(dict(self.rec, launcher=dict(self.rec['launcher'], ctime=1.0))))

    def test_user_approval_restarts_without_a_notice(self):
        rid = self.approve('daemon')
        logged = []
        self.assertTrue(dcli.self_restart(self.fdir, self.rec, logged.append))
        self.assertEqual([(e['action'], e['id'], e['ok']) for e in logged], [('daemon_restart', rid, True)])
        self.assertIn(f'its launcher (pid {os.getpid()})', logged[0]['reason'])
        self.assertFalse([i for i in self.board.fold().values() if i['kind'] == 'notice'])

    def test_an_agent_that_asked_hears_back(self):
        rid = self.approve('w-1')
        self.assertTrue(dcli.self_restart(self.fdir, self.rec, lambda e: e))
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and rid in i['refs']]
        self.assertEqual([n['to'] for n in notes], ['w-1'])


class PlanUsageTest(unittest.TestCase):
    def test_stale_and_reset_readings_are_void(self):
        self.assertEqual(plan_usage_current({'pct': 98, 't': 100}, 100 + 3600, 5 * 3600)['pct'], 98)
        self.assertIsNone(plan_usage_current({'pct': 98, 't': 100}, 100 + 6 * 3600, 5 * 3600))   # no resetsAt
        self.assertIsNone(plan_usage_current({'pct': 98, 't': 100, 'resets_t': 200}, 300, 5 * 3600))
        self.assertIsNone(plan_usage_current(None, 300, 5 * 3600))


class LiveLauncherTest(unittest.TestCase):
    """A real `run` is a launcher: after the user approved, its child exits and it starts a new one (R10306-4)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0, 'interval': '1s', 'propose_daemon_restart': False})
        self.log = os.path.join(self.tmp.name, 'daemon.out.txt')
        self.recs = []

    def tearDown(self):
        end_recorded(self.recs)
        time.sleep(0.5)
        try:
            self.tmp.cleanup()
        except OSError:
            pass

    def test_teardown_spares_a_process_that_got_the_pid_of_an_ended_one(self):
        """R18272: the daemon the restart ended is in the list, and its pid may by now be another test's `ab`."""
        real_py = getattr(sys, '_base_executable', None) or sys.executable
        for age, ends in ((60, False), (0, True)):       # 60: the ended one had the pid a minute earlier
            p = subprocess.Popen([real_py, '-c', 'print(input())'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 text=True)
            end_recorded([{'pid': p.pid, 'ctime': proc_ctime(p.pid) - age, 'exe': proc_exe(p.pid)}])
            # it answers, or not: poll() may still say None for a moment after the process was ended
            out, _ = p.communicate('alive')
            self.assertEqual((out.strip(), p.returncode != 0), ('', True) if ends else ('alive', False))

    def read_log(self):
        with open(self.log, encoding='utf-8', errors='replace') as fh:
            return fh.read()

    def wait_record(self, not_pid=None):
        while True:                                         # R11189: no deadline
            rec = selfrestart.read_record(self.fdir)
            if rec and rec['pid'] != not_pid:
                return rec
            time.sleep(0.2)

    def test_restart_a_real_daemon_through_its_launcher(self):
        env = dict(os.environ, PYTHONPATH=selfrestart.SRC_DIR, AB_RELEASE='off')
        env.pop(selfrestart.TAKEOVER_ENV, None)
        env.pop(launcher.ENV, None)
        with open(self.log, 'a', encoding='utf-8') as out:
            # the record's launcher pid is checked against p.pid: a Windows venv python.exe is a launcher whose
            # child is the real interpreter (another pid); brickyard needs no venv package, so start the real one
            real_py = getattr(sys, '_base_executable', None) or sys.executable
            p = subprocess.Popen([real_py, '-m', 'brickyard.daemon', '--family-dir', self.fdir,
                                  '--runtime', 'fake', 'run'], env=env, stdin=subprocess.DEVNULL, stdout=out,
                                 stderr=subprocess.STDOUT, cwd=self.tmp.name)
        rec = self.wait_record()
        self.recs += [rec, rec['launcher']]                          # children first: then the launcher
        self.assertNotEqual(rec['pid'], p.pid)                       # R10306-4: the daemon proper is its child
        self.assertEqual(rec['launcher']['pid'], p.pid)
        self.assertEqual(os.path.normcase(os.path.abspath(rec['log'])), os.path.normcase(os.path.abspath(self.log)))
        with self.assertRaises(LockTimeout):                         # one launcher per family
            with FileLock(dcli.launcher_lock(self.fdir), timeout=0.5):
                pass
        b = Board(os.path.join(self.fdir, '_board'))
        rid = b.post('request', 'user', 'daemon', 'restart?', type=selfrestart.TYPE,
                     options=selfrestart.OPTIONS, recommend='approve')['id']
        b.claim(rid, 'user', 'ui', lease_s=600)
        b.done(rid, 'ui', 'approve: Restart the daemon')
        new = self.wait_record(not_pid=rec['pid'])
        self.recs.insert(0, new)
        self.assertEqual(new['launcher']['pid'], p.pid)              # the same launcher started it
        self.assertIsNone(p.poll())
        while pid_alive(rec['pid']):                                 # R11189: no deadline; the old child goes
            time.sleep(0.2)
        self.assertTrue(pid_alive(new['pid']))
        with self.assertRaises(LockTimeout):                         # the new child holds run.lock
            with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=0.5):
                pass
        log = self.read_log()
        heads = [x for x in log.splitlines() if x.startswith('daemon: ') and ' with runtime ' in x]
        self.assertEqual(len(heads), 2, log)     # both headers: appended, not overwritten (R16285: a loaded
        #                                          machine also logs "<time> daemon: slow tick ...": not a header)
        self.assertIn(f'took over from pid {rec["pid"]}', log)       # no cold startup tick after a restart
        acts = [json.loads(x) for x in open(os.path.join(self.fdir, '_runtime', 'actions.jsonl'), encoding='utf-8')]
        self.assertTrue(any(a['action'] == 'daemon_restart' and a.get('ok') for a in acts))


if __name__ == '__main__':
    unittest.main()
