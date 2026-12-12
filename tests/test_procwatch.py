"""R14207: daemon/procwatch.py -- an instance process that ends is known at once (the OS exit notification)."""
import os
import subprocess
import sys
import threading
import unittest

from brickyard.daemon import procwatch
from brickyard.procs import proc_ctime


class TestProcWatch(unittest.TestCase):
    def setUp(self):
        procwatch._FIRED.clear()

    def test_real_process_exit_fires_once(self):
        p = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE)
        fired = threading.Event()
        calls = []

        def on_exit():
            calls.append(1)
            fired.set()
        try:
            pids = [(p.pid, proc_ctime(p.pid))]
            self.assertEqual(procwatch.watch(pids, on_exit), 1)
            self.assertEqual(procwatch.watch(pids, on_exit), 0)        # already watched: no second waiter
            p.stdin.close()                                            # it ends by itself
            p.wait()
            fired.wait()                                               # no time bound (R11189)
        finally:
            if p.poll() is None:
                p.kill()
        self.assertEqual(procwatch.watch(pids, on_exit), 0)            # fired once per process
        self.assertEqual(calls, [1])

    @unittest.skipUnless(os.name == 'nt' or hasattr(os, 'pidfd_open'), 'no exit notification here')
    def test_other_process_under_the_pid_counts_as_ended(self):
        self.assertTrue(procwatch.wait_exit(os.getpid(), (proc_ctime(os.getpid()) or 0) - 3600))

    def test_unwatchable_is_not_retried_and_does_not_fire(self):
        seen = []
        n = procwatch.watch([(4321, None)], lambda: seen.append('fired'), waiter=lambda pid, ct: None)
        self.assertEqual(n, 1)
        while procwatch._WATCHED:
            threading.Event().wait(0.01)
        self.assertEqual(procwatch.watch([(4321, None)], lambda: seen.append('fired'), waiter=lambda p, c: None), 0)
        self.assertEqual(seen, [])

    def test_instance_pids_from_handles(self):
        recs = [{'handle': {'pid': 10, 'supervisor_pid': 10, 'supervisor_ctime': 5.0, 'child_pid': 11,
                            'child_ctime': 6.0}},
                {'handle': {'pid': 20, 'ctime': 7.0}},
                {'handle': {'pid': 30, 'dry_run': True}},
                {'handle': {}}]
        self.assertEqual(procwatch.instance_pids(recs), [(10, 5.0), (11, 6.0), (20, 7.0)])


if __name__ == '__main__':
    unittest.main()
