"""Budget gate, metered client and slots, with a scripted model (zero tokens)."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)

from brickyard.llm import Budget, BudgetExceeded, MeteredClient, Reply, Slots, Usage  # noqa: E402


class ScriptedModel:
    """Plays a fixed policy per workload by looking at the last user message."""
    model = 'scripted'
    max_output = 100

    def __init__(self, usd_per_call=0.001):
        self.usd = usd_per_call

    def estimate_usd(self, system, messages, tools, max_output):
        return self.usd

    def complete(self, system, messages, tools):
        last_user = next(m for m in reversed(messages) if m['role'] == 'user')['content']
        done_tools = [m['name'] for m in messages[messages.index(next(m for m in reversed(messages) if m['role'] == 'user')):]
                      if m['role'] == 'tool']
        calls = []
        if 'Task T1' in last_user and 'board_post' not in done_tools:
            calls = [{'id': 'a', 'name': 'board_post', 'args': {'to': 'scripts', 'kind': 'request', 'title': 'T1 fix',
                                                                'body': 'inform: female, main'}}]
        elif 'new request R1' in last_user and 'board_claim' not in done_tools:
            calls = [{'id': 'b', 'name': 'board_claim', 'args': {'id': 'R1'}},
                     {'id': 'c', 'name': 'do_task', 'args': {'task_id': 'T1', 'summary': 'x'}},
                     {'id': 'd', 'name': 'board_done', 'args': {'id': 'R1', 'result': 'T1 fixed'}},
                     {'id': 'e', 'name': 'board_post', 'args': {'to': 'main', 'kind': 'changed', 'title': 'T1 fixed',
                                                                'body': 'T1'}}]
        else:
            calls = [{'id': 'z', 'name': 'end_turn', 'args': {'note': ''}}]
        return Reply({'role': 'assistant', 'content': '', 'tool_calls': calls}, Usage(1000, 0, 50, self.usd))


# Another process (as a turn's worker is): reserves budget or takes a slot, says so, and exits on a line from stdin
# without giving it back.
HOLDER = """import os, sys
sys.path.insert(0, sys.argv[1])
from brickyard.llm import Budget, Slots
if sys.argv[2] == 'reserve':
    Budget(sys.argv[3], 1.0).check(0.9)
else:
    Slots('t', 1, root=sys.argv[3]).__enter__()
print('held', flush=True)
sys.stdin.readline()
os._exit(0)
"""


class CrossProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.script = os.path.join(self.tmp.name, 'holder.py')
        with open(self.script, 'w', encoding='utf-8') as fh:
            fh.write(HOLDER)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()                                     # R11189: no deadline
        self.tmp.cleanup()

    def holder(self, what, path):
        p = subprocess.Popen([sys.executable, self.script, SRC, what, path], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)   # an inherited stderr can be an invalid handle
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), 'held')
        return p

    def end(self, p):
        p.stdin.write('\n')
        p.stdin.flush()
        p.wait()                                         # R11189: no deadline

    def test_reservations_count_across_processes_until_the_holder_ends(self):
        ledger = os.path.join(self.tmp.name, 'l.jsonl')
        p = self.holder('reserve', ledger)
        b = Budget(ledger, 1.0)
        self.assertAlmostEqual(b.reserved(), 0.9)
        with self.assertRaises(BudgetExceeded):
            b.check(0.2)                                 # 0.9 in flight elsewhere + 0.2 > 1.0
        self.end(p)                                      # it never released: its entry no longer counts
        token = b.check(0.2)
        self.assertAlmostEqual(b.reserved(), 0.2)
        b.release(token)
        self.assertEqual(b.reserved(), 0)

    def test_two_budgets_on_one_ledger_share_reservations(self):
        ledger = os.path.join(self.tmp.name, 'l.jsonl')
        b1, b2 = Budget(ledger, 0.0025), Budget(ledger, 0.0025)
        token = b1.check(0.002)
        with self.assertRaises(BudgetExceeded):
            b2.check(0.001)
        b1.record('m', Usage(10, 0, 1, 0.001), token=token)   # recording ends the reservation
        self.assertEqual(b2.reserved(), 0)
        b2.check(0.001)

    def test_slots_cap_holders_across_processes(self):
        root = os.path.join(self.tmp.name, 'slots')
        p = self.holder('slot', root)
        got = threading.Event()

        def take():
            with Slots('t', 1, root=root):
                got.set()
        threading.Thread(target=take, daemon=True).start()
        self.assertFalse(got.wait(0.6))                  # the one slot is taken by the other process
        self.end(p)                                      # the OS frees it when the holder dies
        self.assertTrue(got.wait())                      # R11189: no deadline

    def test_slots_fall_back_to_this_process_when_the_root_is_unusable(self):
        blocker = os.path.join(self.tmp.name, 'a-file')
        with open(blocker, 'w') as fh:
            fh.write('x')
        s = Slots('t', 1, root=os.path.join(blocker, 'slots'))     # a path under a file can never be made
        with s:
            got = threading.Event()

            def take():
                with s:
                    got.set()
            threading.Thread(target=take, daemon=True).start()
            self.assertFalse(got.wait(0.3))              # the cap still holds inside this process
        self.assertTrue(got.wait())                      # R11189: no deadline

    def peak(self, slots, threads=8, hold=0.15):
        """Most holders at one time when `threads` threads each take `slots` once."""
        mu, now, top = threading.Lock(), [0], [0]

        def run():
            with slots:
                with mu:
                    now[0] += 1
                    top[0] = max(top[0], now[0])
                time.sleep(hold)
                with mu:
                    now[0] -= 1
        ts = [threading.Thread(target=run, daemon=True) for _ in range(threads)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()                                     # R11189: no deadline
        return top[0]

    def test_one_unusable_lock_file_does_not_raise_the_cap(self):
        root = os.path.join(self.tmp.name, 'slots')
        os.makedirs(os.path.join(root, 't.1.lock'))        # a directory where slot 1's lock file would be
        self.assertLessEqual(self.peak(Slots('t', 2, root=root)), 2)

    def test_a_lock_call_that_always_fails_falls_back_instead_of_waiting(self):
        import errno
        from brickyard import lock
        root = os.path.join(self.tmp.name, 'slots')

        def broken(*a):
            raise OSError(errno.EINVAL, 'no locks on this file system')
        target = (lock.msvcrt, 'locking') if os.name == 'nt' else (lock.fcntl, 'flock')
        with mock.patch.object(*target, broken):
            self.assertLessEqual(self.peak(Slots('t', 2, root=root)), 2)

    def test_strict_lock_still_reports_contention_as_busy(self):
        from brickyard.lock import FileLock, LockTimeout
        path = os.path.join(self.tmp.name, 'x.lock')
        with FileLock(path):
            with self.assertRaises(LockTimeout):
                FileLock(path, timeout=0, strict=True).__enter__()

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_a_root_others_can_write_is_not_used(self):
        root = os.path.join(self.tmp.name, 'slots')
        os.makedirs(root)
        os.chmod(root, 0o777)
        s = Slots('t', 1, root=root)
        with s:
            self.assertEqual(os.listdir(root), [])        # no lock file made there: the per-process cap only


class LlmTests(unittest.TestCase):
    def test_budget_refuses_before_overspending(self):
        with tempfile.TemporaryDirectory() as t:
            b = Budget(os.path.join(t, 'l.jsonl'), cap_usd=0.0025)
            mc = MeteredClient(ScriptedModel(0.001), b)
            msgs = [{'role': 'user', 'content': 'hello'}]
            mc.complete('', msgs, [])
            mc.complete('', msgs, [])
            with self.assertRaises(BudgetExceeded):
                mc.complete('', msgs, [])
            self.assertAlmostEqual(b.spent(), 0.002)


if __name__ == '__main__':
    unittest.main()
