"""Unowned-request alerts and the hand-off liveness guard (bug reports 2026-11-18)."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))

from brickyard.board import Board  # noqa: E402
from brickyard.control.reconcile import reconcile  # noqa: E402
from brickyard.handoff import write_handoff  # noqa: E402

SPEC = """# fam
## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| fam | long | ai | running | 1 | | top |
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fam = os.path.join(self.tmp.name, '.planning', 'fam')
        os.makedirs(self.fam)
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC)
        self.board = Board(os.path.join(self.fam, '_board'))
        self.board.ensure()

    def tearDown(self):
        self.tmp.cleanup()


class UnownedTests(Base):
    def kinds(self, now=None):
        doc = reconcile(self.fam, now=now, write=False)[0]
        props = doc.get('proposals', [])
        props = props.values() if isinstance(props, dict) else props
        return [p['kind'] + ':' + str(p['subject']) for p in props]

    def test_request_to_unknown_workload_is_flagged_at_once(self):
        rid = self.board.post('request', 'elsewhere', 'fam', 'please do X')['id']
        self.assertIn(f'unowned:{rid}', self.kinds())

    def test_cancelled_item_to_old_name_is_no_workload_row(self):
        # R2024 / R1859: a cancelled item to a retired name must not leave a "(not in spec)" row
        live = self.board.post('request', 'live-one', 'fam', 'x')['id']
        gone = self.board.post('request', 'old-one', 'fam', 'y')['id']
        self.board.cancel(gone, 'fam', 'moved')
        names = [w['name'] for w in reconcile(self.fam, write=False)[1]['workloads']]
        self.assertIn('live-one', names)
        self.assertNotIn('old-one', names)
        self.assertTrue(live)

    def test_dead_instance_status_of_old_name_is_no_workload_row(self):
        # R715: after a rename, _status/<old name>/ holds only dead instances; no "(not in spec)" row
        from brickyard.control.status import write_status
        t = self.board.post('request', 'fam', 'user', 'q')['t']
        write_status(self.fam, 'old-name', 'o-1', state='running', note='daemon: active', now=t - 10 * 86400)
        write_status(self.fam, 'old-name', 'o-2', state='ending', note='daemon: ending', now=t - 86400)
        write_status(self.fam, 'new-live', 'n-1', state='running', note='daemon: active', now=t)
        names = [w['name'] for w in reconcile(self.fam, now=t + 1, write=False)[1]['workloads']]
        self.assertNotIn('old-name', names)
        self.assertIn('new-live', names)

    def test_merely_queued_request_is_not_flagged(self):
        # R465: no idle instance of the workload (queued behind a full cap, the daemon down …) is not abnormal
        ev = self.board.post('request', 'fam', 'user', 'question')
        self.assertNotIn(f'unowned:{ev["id"]}', self.kinds(now=ev['t'] + 4 * 3600))

    def _status(self, inst, state, since, note='daemon: active'):
        from brickyard.control.status import write_status
        write_status(self.fam, 'fam', inst, state=state, note=note, now=since)

    def test_idle_free_daemon_instance_not_claiming_is_flagged(self):
        ev = self.board.post('request', 'fam', 'user', 'question')
        t = ev['t']
        self._status('d-1', 'idle', t)
        self.assertNotIn(f'unowned:{ev["id"]}', self.kinds(now=t + 60))
        self._status('d-1', 'idle', t + 1000)   # still idle; the report keeps state_since
        self.assertIn(f'unowned:{ev["id"]}', self.kinds(now=t + 1000))

    def test_busy_or_non_daemon_instance_is_not_flagged(self):
        ev = self.board.post('request', 'fam', 'user', 'question')
        t = ev['t']
        self._status('d-1', 'running', t)
        self._status('me', 'idle', t, note='interactive')
        self._status('d-1', 'running', t + 1000)
        self._status('me', 'idle', t + 1000, note='interactive')
        self.assertNotIn(f'unowned:{ev["id"]}', self.kinds(now=t + 1000))


class HandoffGuardTests(Base):
    def test_write_handoff_drops_liveness(self):
        self.board.touch('sess-1')
        self.assertTrue(os.path.exists(os.path.join(self.board.root, 'alive', 'sess-1')))
        write_handoff(self.board, 'fam', 'sess-1', doing='x', next_step='y', plan_dir=self.fam)
        self.assertFalse(os.path.exists(os.path.join(self.board.root, 'alive', 'sess-1')))


if __name__ == '__main__':
    unittest.main()
