"""R1024c: ended instance records -> instances_history.jsonl, action log rolled by day. Nothing deleted."""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))

from brickyard.control.common import read_jsonl  # noqa: E402
from brickyard.daemon.core import Tick  # noqa: E402
from brickyard.daemon.policy import load_policy  # noqa: E402
from brickyard.daemon.registry import DAY_S, Registry, action, day_of  # noqa: E402
from brickyard.ui import procs, views  # noqa: E402
from polfile import write_policy  # noqa: E402

NOW = 1_800_000_000.0   # a fixed day; everything is relative to it
WEEK = 7 * DAY_S        # an archive age for these tests (policy board_compact_after, shared by R1024c)


def rec(i, state='stopped', ended_days=10, **kw):
    r = {'id': i, 'workload': 'w', 'name': f'fam/w#{i}', 'state': state, 'started_t': NOW - ended_days * DAY_S - 60,
         'stopped_t': None if state not in ('stopped', 'failed') else NOW - ended_days * DAY_S,
         'turn': {'n': 1, 'running': False}}
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.fdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.fdir, True)

    def reg(self, *recs):
        reg = Registry(self.fdir)
        for r in recs:
            reg.instances[r['id']] = r
        reg.save()
        return Registry(self.fdir)


class TestArchiveInstances(Base):
    def test_moves_only_old_ended_unpinned(self):
        reg = self.reg(
            rec('old'),                                              # moves
            rec('recent', ended_days=2),                             # too recent
            rec('live', state='active', ended_days=0, predecessor='pred'),
            rec('pred'),                                             # a live one points at it
            rec('claims'),                                           # still holds a claim (keep=)
            rec('wt', worktree={'path': 'x'}),                       # worktree not landed/removed yet
            rec('wtdone', worktree={'path': 'y'}, worktree_released=True),   # moves
            rec('merging', merging={'pid': 1}),
            rec('failed', state='failed'))                           # moves
        reg.data['denial_scan'] = {'old': 3, 'live': 1}
        moved = reg.archive_instances(NOW, WEEK, keep={'claims'})
        self.assertEqual(sorted(moved), ['failed', 'old', 'wtdone'])
        self.assertEqual(sorted(reg.instances), ['claims', 'live', 'merging', 'pred', 'recent', 'wt'])
        self.assertEqual(reg.data['denial_scan'], {'live': 1})
        reg.save()
        hist = read_jsonl(os.path.join(self.fdir, '_runtime', 'instances_history.jsonl'))
        self.assertEqual(sorted(h['id'] for h in hist), ['failed', 'old', 'wtdone'])
        # nothing lost: hot + history = everything
        again = Registry(self.fdir)
        self.assertEqual(sorted(set(again.instances) | set(again.history())),
                         ['claims', 'failed', 'live', 'merging', 'old', 'pred', 'recent', 'wt', 'wtdone'])
        self.assertEqual(again.lookup('old')['name'], 'fam/w#old')
        self.assertEqual(again.lookup('live')['state'], 'active')
        self.assertIsNone(again.lookup('nope'))

    def test_zero_days_or_dry_run_moves_nothing(self):
        reg = self.reg(rec('old'))
        self.assertEqual(reg.archive_instances(NOW, 0), [])
        self.assertEqual(Registry(self.fdir, dry_run=True).archive_instances(NOW, WEEK), [])
        self.assertIn('old', reg.instances)

    def test_repeated_line_after_crash_reads_once(self):
        reg = self.reg(rec('old'))
        reg.archive_instances(NOW, WEEK)          # appended but "crashed" before save: still in instances.json
        reg2 = Registry(self.fdir)
        self.assertIn('old', reg2.instances)
        reg2.archive_instances(NOW, WEEK)
        reg2.save()
        self.assertEqual(len(read_jsonl(reg2.history_path)), 2)
        self.assertEqual(list(Registry(self.fdir).history()), ['old'])


class TestRollActions(Base):
    def test_rolls_old_days_keeps_recent_and_order(self):
        reg = Registry(self.fdir)
        ts = [NOW - 9 * DAY_S, NOW - 9 * DAY_S + 5, NOW - 8 * DAY_S, NOW - DAY_S, NOW]
        for k, t in enumerate(ts):
            reg.log(action(t, 'x', instance='i1', turn=k))
        moved = reg.roll_actions(NOW, WEEK)
        self.assertEqual(moved, 3)
        hot = reg.actions()
        self.assertEqual([e['turn'] for e in hot], [3, 4])
        self.assertEqual(reg.rolled_days(), [day_of(ts[0]) + '.jsonl', day_of(ts[2]) + '.jsonl'])
        self.assertEqual([e['turn'] for e in reg.actions(since_t=ts[0])], [0, 1, 2, 3, 4])
        self.assertEqual([e['turn'] for e in reg.actions(since_t=ts[2])], [2, 3, 4])
        self.assertEqual([e['turn'] for e in reg.actions(since_t=NOW - 60)], [3, 4])   # hot covers it
        self.assertEqual(reg.roll_actions(NOW, WEEK), 0)                                   # idempotent
        reg.log(action(NOW + 1, 'y'))                                                   # appends still work
        self.assertEqual(reg.actions()[-1]['action'], 'y')

    def test_untimed_and_torn_lines_stay_hot(self):
        reg = Registry(self.fdir)
        os.makedirs(reg.dir, exist_ok=True)
        with open(reg.log_path, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'action': 'no_t'}) + '\n' + json.dumps({'t': NOW - 30 * DAY_S, 'action': 'old'})
                     + '\n{"torn')
        self.assertEqual(reg.roll_actions(NOW, WEEK), 1)
        with open(reg.log_path, encoding='utf-8') as fh:
            self.assertEqual(fh.read(), json.dumps({'action': 'no_t'}) + '\n{"torn\n')


class TestTickArchive(Base):
    def tick(self, reg, items=None, keep_s=7 * DAY_S, now=NOW, seq=1):
        t = Tick.__new__(Tick)
        t.reg, t.now, t.dry, t.items = reg, now, False, items or {}
        t.pol = {'board_compact_after': keep_s}
        t.board, t.events = types.SimpleNamespace(last_seq=lambda evs: seq), []
        return t

    def test_next_day_skipped_while_nothing_changed(self):
        # R14207 (R14145-2): the day is only how often at most; no board write and no new instance -> no run
        reg = self.reg(rec('old'))
        self.tick(reg).archive()
        self.assertEqual(reg.data['archive_mark'], [1, 0])
        reg.instances['old2'] = rec('old2')
        reg.data['archive_mark'] = [1, len(reg.instances)]
        self.tick(reg, now=NOW + DAY_S).archive()           # unchanged since the last run: not moved
        self.assertIn('old2', reg.instances)
        self.tick(reg, now=NOW + DAY_S, seq=2).archive()    # the board moved: it runs
        self.assertNotIn('old2', reg.instances)

    def test_once_a_day_keeps_claim_holders(self):
        reg = self.reg(rec('old'), rec('holder'))
        reg.log(action(NOW - 20 * DAY_S, 'ancient'))
        items = {'R1': {'id': 'R1', 'state': 'claimed', 'instance': 'holder'}}
        self.tick(reg, items).archive()
        self.assertEqual(sorted(reg.instances), ['holder'])
        self.assertEqual(reg.data['archive_day'], day_of(NOW))
        acts = reg.actions()
        self.assertEqual([a['action'] for a in acts], ['archive'])
        self.assertEqual((acts[0]['instances'], acts[0]['action_lines']), (1, 1))
        reg.instances['old2'] = rec('old2')
        self.tick(reg, items).archive()          # same day: not again
        self.assertIn('old2', reg.instances)

    def test_off(self):
        reg = self.reg(rec('old'))
        self.tick(reg, keep_s=0.0).archive()
        self.assertIn('old', reg.instances)

    def test_policy_shared_with_board_compaction(self):
        self.assertEqual(load_policy(self.fdir)['board_compact_after'], DAY_S)   # R1060 floor
        write_policy(self.fdir, {'board_compact_after': '3d'})
        self.assertEqual(load_policy(self.fdir)['board_compact_after'], 3 * DAY_S)


class TestRetireMarks(Base):
    """R333: alive/ and _status/ marks of long-silent, unregistered, claim-less instances move to _old/."""

    def test_moves_old_unregistered_keeps_the_rest(self):
        from brickyard.board import Board
        from brickyard.control.status import read_statuses, write_status
        board = Board(os.path.join(self.fdir, '_board'), clock=lambda: NOW)
        old = NOW - 2 * DAY_S
        for inst, t in (('gone', old), ('stopped', old), ('inreg', old), ('holder', old), ('fresh', NOW - 60)):
            os.makedirs(os.path.join(board.root, 'alive'), exist_ok=True)
            with open(os.path.join(board.root, 'alive', inst), 'w', encoding='utf-8') as fh:
                fh.write(repr(t))
            write_status(self.fdir, 'w', inst, now=t)
        procs_file = os.path.join(self.fdir, '_status', 'w', 'gone.procs.json')
        with open(procs_file, 'w', encoding='utf-8') as fh:
            fh.write('[]')
        # a stopped record still in the registry (archive() keeps them a week) does not protect its marks
        reg = self.reg(rec('inreg', state='active'), rec('stopped'))
        t = Tick.__new__(Tick)
        t.reg, t.now, t.dry, t.board, t.family_dir = reg, NOW, False, board, self.fdir
        t.items = {'R1': {'id': 'R1', 'state': 'claimed', 'instance': 'holder'}}
        t.retire_marks()
        self.assertEqual(sorted(board.alive()), ['fresh', 'holder', 'inreg'])
        self.assertEqual(sorted(s['instance'] for s in read_statuses(self.fdir)), ['fresh', 'holder', 'inreg'])
        self.assertTrue(os.path.exists(os.path.join(board.root, 'alive', '_old', 'gone')))   # moved, not deleted
        self.assertTrue(os.path.exists(os.path.join(self.fdir, '_status', 'w', '_old', 'gone.json')))
        self.assertTrue(os.path.exists(procs_file))
        self.assertEqual(reg.data['marks_retired_day'], day_of(NOW))
        self.assertEqual([(a['action'], a['alive'], a['statuses']) for a in reg.actions()], [('retire_marks', 2, 2)])
        self.assertTrue(os.path.exists(os.path.join(board.root, 'alive', '_old', 'stopped')))
        reg.instances.pop('inreg')
        t.retire_marks()                          # same day: not again
        self.assertIn('inreg', board.alive())

    def test_console_retires_when_daemon_is_off(self):
        """R402: the console's home family may have no daemon; the console retires its marks itself."""
        from brickyard.board import Board
        from brickyard.ui.server import App
        board = Board(os.path.join(self.fdir, '_board'), clock=lambda: NOW)
        os.makedirs(os.path.join(board.root, 'alive'), exist_ok=True)
        for inst, t in (('gone', NOW - 2 * DAY_S), ('live', NOW - 2 * DAY_S), ('fresh', NOW - 60)):
            with open(os.path.join(board.root, 'alive', inst), 'w', encoding='utf-8') as fh:
                fh.write(repr(t))
        reg = self.reg(rec('live', state='active'))
        app = App(self.fdir, now=NOW)
        snap = types.SimpleNamespace(now=NOW, reg=reg, items={})
        app.retire_marks(snap)                    # pinned clock without marks_sync (other tests): untouched
        self.assertIn('gone', board.alive())
        app.marks_sync = True
        app.retire_marks(snap)
        self.assertEqual(sorted(board.alive()), ['fresh', 'live'])
        self.assertTrue(os.path.exists(os.path.join(board.root, 'alive', '_old', 'gone')))
        with open(os.path.join(board.root, 'alive', 'gone2'), 'w', encoding='utf-8') as fh:
            fh.write(repr(NOW - 2 * DAY_S))
        app.retire_marks(snap)                    # same day: not again
        self.assertIn('gone2', board.alive())


class TestReaders(Base):
    def test_console_finds_archived(self):
        reg = self.reg(rec('old', successor='new', turn={'n': 2, 'running': False}), rec('new'))
        reg.log(action(NOW - 10 * DAY_S - 60, 'send', instance='old', turn=2, kind='wake'))
        reg.archive_instances(NOW, WEEK)
        reg.save()
        reg.roll_actions(NOW, WEEK)
        snap = types.SimpleNamespace(reg=Registry(self.fdir, dry_run=True), fdir=self.fdir, now=NOW,
                                     view={'policy': {}}, status_by={})
        self.assertEqual(views._InstNames(snap.reg).get('old'), 'fam/w#old')
        self.assertIsNone(views._InstNames(snap.reg).get('zzz'))
        self.assertEqual(snap.reg.instances, {})
        v = views.attach_view(snap, 'old')
        self.assertEqual(v['name'], 'fam/w#old')
        self.assertEqual(v['turns'][1]['kind'], 'wake')
        o = procs.owner_state(snap, 'old', None)
        self.assertTrue(o['ended'])
        self.assertIn('fam/w#new', o['why'])


if __name__ == '__main__':
    unittest.main()
