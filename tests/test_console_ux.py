"""Console UX (board R73-R75): answer options, Active-until-read with read / quote / rewind, and console
restarts the daemon carries out after the user approves them.

Run: python -m pytest tests/test_console_ux.py   (from the repo root)
"""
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

from brickyard.daemon import console  # noqa: E402


# ====================================================================== R75 options
# ====================================================================== R73 read / quote / rewind
# ====================================================================== R74 console restarts
class ConsoleRestartLiveTest(unittest.TestCase):
    """The real thing: a real console process is stopped and started again from its record."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)
        self.recs = []

    def tearDown(self):
        end_recorded(self.recs)
        # Windows frees a killed process's files (console.log) a moment after TerminateProcess,
        # longer under the full suite's load: retry the delete (R6658)
        while True:                                         # R11189: no deadline
            try:
                self.tmp.cleanup()
                return
            except PermissionError:
                time.sleep(0.2)

    def wait_record(self, not_pid=None):
        while True:                                         # R11189: no deadline
            rec = console.read_record(self.fdir)
            if rec and rec['pid'] != not_pid:
                return rec
            time.sleep(0.2)

    def log(self):
        try:
            with open(console.log_path(self.fdir), encoding='utf-8', errors='replace') as fh:
                return fh.read()[-2000:]
        except OSError:
            return '(no log)'

    @pytest.mark.always
    def test_restart_a_real_console(self):
        env = dict(os.environ, PYTHONPATH=console.SRC_DIR)
        # the record's pid is checked against p.pid: a Windows venv python.exe is a launcher whose child is
        # the real interpreter (another pid); brickyard needs no venv package, so start the real one
        real_py = getattr(sys, '_base_executable', None) or sys.executable
        p = subprocess.Popen([real_py, '-m', 'brickyard.ui', '--family-dir', self.fdir, '--port', '0',
                              '--no-attach'], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        rec = self.wait_record()
        self.recs += [rec, rec['launcher']]                          # children first: then the launcher
        self.assertEqual(rec['launcher']['pid'], p.pid)              # R10306-4: the console proper is its child
        ok, msg = console.restart(self.fdir, wait_s=float('inf'))   # R11189: no deadline on the real restart
        self.assertTrue(ok, msg + '\n' + self.log())
        new = console.read_record(self.fdir)
        self.recs.insert(0, new)
        self.assertNotEqual(new['pid'], rec['pid'])
        self.assertIn(f'now pid {new["pid"]}', msg)
        self.assertEqual(new['launcher']['pid'], p.pid)              # restarted by the same launcher
        self.assertIsNone(p.poll())
        self.assertTrue(console.is_running(new))

# ====================================================================== R85 turn history


if __name__ == '__main__':
    unittest.main()
