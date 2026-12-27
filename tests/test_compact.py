"""R1024: board compaction. Long-finished items fold into snapshot.json, their events move to archive/YYYY-MM.jsonl;
seqs, cursors, inbox and show stay the same, and nothing is deleted."""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard.board import Board  # noqa: E402
from brickyard.inbox import set_cursor  # noqa: E402
from test_board import Clock  # noqa: E402

DAY = 86400.0
KEEP = 7 * DAY
SKIP = ('children',)


def norm(items):
    return {k: {f: v for f, v in it.items() if f not in SKIP} | {'children': sorted(it['children'])}
            for k, it in items.items()}


class CompactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        self.clock = Clock(1_700_000_000.0)
        self.b = Board(self.dir, clock=self.clock)
        b, c = self.b, self.clock
        # old work, finished 20 days before "now"
        self.old = b.post('request', 'w', 'user', 'old one')['id']
        b.claim(self.old, 'w', 'i1')
        c.t += 60
        b.done(self.old, 'i1', 'did it')
        self.par = b.post('request', 'w', 'user', 'parent')['id']
        b.claim(self.par, 'w', 'i1')
        self.kid = b.post('request', 'w', 'w', 'child', parent=self.par, instance='i1')['id']
        b.claim(self.kid, 'w', 'i1')
        b.done(self.kid, 'i1', 'kid done')
        b.done(self.par, 'i1', 'parent done')
        self.gone = b.post('request', 'w', 'user', 'cancelled')['id']
        b.cancel(self.gone, 'i1', 'no longer needed')
        b.read(self.gone, 'w')
        # recent and live work
        c.t += 20 * DAY
        self.recent = b.post('request', 'w', 'user', 'recent')['id']
        b.claim(self.recent, 'w', 'i2')
        b.done(self.recent, 'i2', 'fresh')
        self.live = b.post('request', 'w', 'user', 'live', after=[self.old])['id']
        b.claim(self.live, 'w', 'i3')
        self.dep_open = b.post('request', 'w', 'user', 'waits on old', after=[self.old])['id']
        self.cursor = b.last_seq()
        self.tail = b.post('request', 'w', 'user', 'new since the cursor')['id']
        set_cursor(b, 'i9', self.cursor)
        self.original = b.events()

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_deleted_archive_plus_log_is_the_original(self):
        b = self.b
        b.compact(KEEP)
        arch = []
        for f in sorted(os.listdir(b.archdir)):
            with open(os.path.join(b.archdir, f), encoding='utf-8') as fh:
                arch += [json.loads(x) for x in fh if x.strip()]
        merged = {e['seq']: e for e in arch + b.events()}
        self.assertEqual([merged[k] for k in sorted(merged)], self.original)
        self.assertEqual([e['seq'] for e in b.archived_events(self.old)],
                         [e['seq'] for e in self.original if e.get('id') == self.old])

    def test_crash_after_snapshot_before_log_rewrite(self):
        """A reader (or a crash) that sees the new snapshot with the old board.jsonl folds the same items."""
        b = self.b
        before = norm(b.fold())
        saved = os.path.join(self.tmp.name, 'saved.jsonl')
        shutil.copy(b.log, saved)
        b.compact(KEEP)
        shutil.copy(saved, b.log)
        after = norm({k: {f: v for f, v in it.items() if f not in ('snap_seq', 'archived')}
                      for k, it in b.fold().items()})
        self.assertEqual(before, after)
        res = b.compact(KEEP)               # rerun: archive gets no duplicates
        self.assertGreater(res['events'], 0)
        arch = []
        for f in os.listdir(b.archdir):
            with open(os.path.join(b.archdir, f), encoding='utf-8') as fh:
                arch += [json.loads(x)['seq'] for x in fh if x.strip()]
        self.assertEqual(len(arch), len(set(arch)))


if __name__ == '__main__':
    unittest.main()
