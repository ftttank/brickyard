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

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from realprocs import end_recorded  # noqa: E402
from test_ui import make_family  # noqa: E402

from brickyard import launcher  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.daemon import cli as dcli, selfrestart  # noqa: E402
from brickyard.lock import FileLock, LockTimeout  # noqa: E402
from brickyard.procs import pid_alive  # noqa: E402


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

    def read_log(self):
        with open(self.log, encoding='utf-8', errors='replace') as fh:
            return fh.read()

    def wait_record(self, not_pid=None):
        while True:                                         # R11189: no deadline
            rec = selfrestart.read_record(self.fdir)
            if rec and rec['pid'] != not_pid:
                return rec
            time.sleep(0.2)

    @pytest.mark.always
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
