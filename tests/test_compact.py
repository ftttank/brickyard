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
from brickyard.inbox import compute, set_cursor  # noqa: E402
from test_board import Clock, ab  # noqa: E402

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

    def test_fold_seq_cursor_and_inbox_unchanged(self):
        b = self.b
        before = norm(b.fold())
        inbox_before = compute(b, 'w', 'i9', advance=False)
        res = b.compact(KEEP)
        self.assertEqual(res['items'], 4)                 # old, parent, kid, cancelled
        self.assertLess(len(b.events()), len(self.original))
        after = b.fold()
        for k in (self.old, self.par, self.kid, self.gone):
            self.assertEqual(after[k]['snap_seq'], before[k]['updated'])
            self.assertTrue(after[k]['archived'])
        after = norm({k: {f: v for f, v in it.items() if f not in ('snap_seq', 'archived')}
                      for k, it in after.items()})
        self.assertEqual(before, after)
        self.assertEqual(compute(b, 'w', 'i9', advance=False), inbox_before)
        # seq continues where it was; the cursor still points at the same event
        self.assertEqual(b.last_seq(), self.original[-1]['seq'])
        nxt = b.post('request', 'w', 'user', 'after compaction')
        self.assertEqual(nxt['seq'], self.original[-1]['seq'] + 1)
        self.assertEqual(nxt['id'], f'R{nxt["seq"]}')

    def test_cli_compact_runs_without_a_daemon(self):
        """R133: `ab compact` folds now (family daemon stopped), same result as the daemon's compaction."""
        before = norm(self.b.fold())
        rc, out = ab(self.dir, 'w', 'i0', 'compact', '--after', '7d', now=self.clock.t)
        self.assertEqual(rc, 0, out)
        self.assertIn('folded 0 item(s)', out)        # default board_compact_keep 600 keeps user tasks
        rc, out = ab(self.dir, 'w', 'i0', 'compact', '--after', '7d', '--keep', '0', now=self.clock.t)
        self.assertEqual(rc, 0, out)
        self.assertIn('folded 4 item(s)', out)
        self.assertLess(len(self.b.events()), len(self.original))
        after = norm({k: {f: v for f, v in it.items() if f not in ('snap_seq', 'archived')}
                      for k, it in self.b.fold().items()})
        self.assertEqual(before, after)
        rc, out = ab(self.dir, 'w', 'i0', 'compact', '--after', '7d', '--keep', '0', now=self.clock.t)
        self.assertEqual(rc, 0, out)
        self.assertIn('folded 0 item(s)', out)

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

    def test_late_event_on_compacted_item_and_second_compaction(self):
        b, c = self.b, self.clock
        b.compact(KEEP)
        b.note(self.old, 'backfilled fact', by='w', instance='i2')
        b.read(self.old, 'user')
        it = b.fold()[self.old]
        self.assertEqual([n['text'] for n in it['notes']], ['backfilled fact'])
        self.assertIn('user', it['readers'])
        # a recent event keeps it in board.jsonl; once old again it folds in, without duplicates in the archive
        self.assertEqual(b.compact(KEEP)['events'], 0)
        c.t += 10 * DAY
        before = norm(b.fold())
        self.assertGreater(b.compact(KEEP)['events'], 0)
        after = b.fold()
        self.assertEqual([n['text'] for n in after[self.old]['notes']], ['backfilled fact'])
        self.assertEqual(norm({k: {f: v for f, v in x.items() if f not in ('snap_seq', 'archived')}
                               for k, x in after.items()}),
                         {k: {f: v for f, v in x.items() if f not in ('snap_seq', 'archived')}
                          for k, x in before.items()})
        seqs = []
        for f in os.listdir(b.archdir):
            with open(os.path.join(b.archdir, f), encoding='utf-8') as fh:
                seqs += [json.loads(x)['seq'] for x in fh if x.strip()]
        self.assertEqual(len(seqs), len(set(seqs)))

    def test_everything_old_keeps_the_last_event_and_seq(self):
        b, c = self.b, self.clock
        for i in (self.live, self.dep_open, self.tail):
            b.cancel(i, 'x', 'done with it')
        c.t += 30 * DAY
        top = b.last_seq()
        b.compact(KEEP)
        evs = b.events()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[-1]['seq'], top)
        items = b.fold()
        self.assertEqual(items[self.tail]['state'], 'cancelled')    # the kept last event is not applied twice
        self.assertEqual(b.post('request', 'w', 'user', 'x')['seq'], top + 1)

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

    def test_cli_show_and_claim_after_compaction(self):
        self.b.compact(KEEP)
        now = str(self.clock.t)
        code, out = ab(self.dir, 'w', 'i4', 'show', self.old, now=now)
        self.assertEqual(code, 0, out)
        self.assertIn('did it', out)
        self.assertIn('state: done', out)
        code, out = ab(self.dir, 'w', 'i4', 'claim', self.dep_open, now=now)   # its `after` is compacted
        self.assertEqual(code, 0, out)

    def test_keep_n_keeps_the_most_recently_finished(self):
        """R1060: keep_n most recently finished items stay whatever their age; keep_s stays a floor."""
        b = self.b
        # finish order: old, kid, parent, cancelled (20 days ago), then recent (now); keep 3 -> recent, cancelled,
        # parent stay; old and kid fold
        res = b.compact(DAY, keep_n=3)
        self.assertEqual(res['items'], 2)
        after = b.fold()
        self.assertIn('snap_seq', after[self.old])
        self.assertIn('snap_seq', after[self.kid])
        for k in (self.par, self.gone, self.recent):
            self.assertNotIn('snap_seq', after[k])
        # the floor still holds: a large keep_s folds nothing even with keep_n small
        self.assertEqual(b.compact(30 * DAY, keep_n=1)['items'], 0)
        # keep_n larger than all finished items: nothing folds
        self.assertEqual(b.compact(DAY, keep_n=100)['items'], 0)

    def test_keep_n_folds_what_the_console_does_not_show(self):
        """R83: within keep_n, a finished item that hangs on no user task still on the board folds at keep_s;
        sub-items of a kept task, of live work, or naming a kept task in their text stay."""
        b, c = self.b, self.clock
        c.t -= 5 * DAY                       # finished 15 days before "now": past the floor
        notice = b.post('request', 'w', 'reconcile', 'knowledge: 3 stale entries')['id']
        b.claim(notice, 'w', 'i1')
        b.done(notice, 'i1', 'restamped')
        # refs a card no longer on the board: a ref or parent reaching a user task notes its result there (R5906),
        # which would make that task recent again
        orphan = b.post('request', 'w', 'w', 'about a gone task', refs=['R9999'], instance='i1')['id']
        b.claim(orphan, 'w', 'i1')
        b.done(orphan, 'i1', 'ok')
        named = b.post('request', 'w', 'daemon', f'about {self.par}: merged')['id']
        b.claim(named, 'w', 'i1')
        b.done(named, 'i1', 'ok')
        under_live = b.post('request', 'w', 'w', 'part of live', parent=self.live, instance='i3')['id']
        b.claim(under_live, 'w', 'i3')
        b.done(under_live, 'i3', 'ok')
        c.t += 5 * DAY
        # keep 7: recent, under_live, named, orphan, notice, cancelled, parent; old and kid fall outside anyway
        b.compact(DAY, keep_n=7)
        after = b.fold()
        for k in (notice, orphan, self.old, self.kid):
            self.assertIn('snap_seq', after[k], k)
        for k in (named, under_live, self.par, self.gone, self.recent):
            self.assertNotIn('snap_seq', after[k], k)
        self.assertEqual(after[notice]['state'], 'done')     # folded, not lost

    def test_daemon_policy_default(self):
        from brickyard.daemon.policy import load_policy
        pol = load_policy(self.tmp.name)
        self.assertEqual(pol['board_compact_after'], DAY)
        self.assertEqual(pol['board_compact_keep'], 600)
        self.assertEqual(load_policy(self.tmp.name, {'board_compact_after': None})['board_compact_after'], 0.0)
        self.assertEqual(load_policy(self.tmp.name, {'board_compact_keep': None})['board_compact_keep'], 0)

    def test_tick_step_skips_an_unchanged_board(self):
        # R14207 (R14145-2): board_compact_every is only how often at most; no board write since the last
        # compaction -> nothing to fold, Board.compact is not called
        import types
        from brickyard.daemon.core import Tick
        calls = []
        t = Tick.__new__(Tick)
        t.reg = types.SimpleNamespace(data={})
        t.dry, t.now, t.pol, t.events = False, 100000.0, {'board_compact_after': KEEP}, []
        seq = {'n': 5}
        t.board = types.SimpleNamespace(last_seq=lambda evs: seq['n'],
                                        compact=lambda *a, **k: calls.append(a) or {'events': 0})
        t.compact_board()
        self.assertEqual((len(calls), t.reg.data['board_compact_seq']), (1, 5))
        t.now += 7 * 3600
        t.compact_board()                       # period over, board unchanged: skipped
        self.assertEqual(len(calls), 1)
        seq['n'] = 6
        t.compact_board()
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
