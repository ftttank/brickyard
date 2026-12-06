"""R8198 (user, R8191): a card done on a worktree branch is "delivered, awaiting merge" until the merge queue
lands the branch; the daemon marks it merged (or failed) and posts its --after-merge step as a card under it.

Run: python -m pytest tests/test_merge_pending.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import gittrack  # noqa: E402
from brickyard.board import AUTO, Board, Conflict, awaiting_merge  # noqa: E402
from brickyard.ui.views_tasks import _sub_status, task_stage  # noqa: E402
from test_board import Clock, ab  # noqa: E402
from test_daemon import Base  # noqa: E402
import test_mergequeue  # noqa: E402
from test_mergequeue import commit, git  # noqa: E402

MERGE = {'repo': 'r', 'base': 'master', 'branch': 'brickyard/x', 'path': 'wt', 'shas': ['abc1234']}


class BoardMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = Board(os.path.join(self.tmp.name, '_board'), clock=Clock())

    def tearDown(self):
        self.tmp.cleanup()

    def done_on_branch(self, after=None):
        rid = self.b.post('request', 'w', 'user', 'rebuild the exe', modify=True)['id']
        self.b.claim(rid, 'w', 'i1')
        extra = {'merge': dict(MERGE)}
        if after:
            extra['after_merge'] = after
        self.b.done(rid, 'i1', 'changed the source', extra=extra)
        return rid

    def test_done_on_a_branch_awaits_merge_then_posts_the_step(self):
        rid = self.done_on_branch('build and replace modmanager.exe')
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], awaiting_merge(it)), ('done', 'pending'))
        new = self.b.mark_merge(rid, 'merged')
        items = self.b.fold()
        self.assertIsNone(awaiting_merge(items[rid]))
        self.assertEqual(items[rid]['merge']['followup'], new)
        card = items[new]
        self.assertEqual((card['parent'], card['to'], card['from'], card['state']), (rid, 'w', 'daemon', 'open'))
        self.assertIn('build and replace modmanager.exe', card['body'])
        self.assertTrue(card['modify'])                     # the step changes what the card was allowed to change
        with self.assertRaises(Conflict):                   # once only
            self.b.mark_merge(rid, 'merged')

    def test_failed_then_merged_and_no_step_no_card(self):
        rid = self.done_on_branch()
        self.b.mark_merge(rid, 'failed', fix='R99')
        it = self.b.fold()[rid]
        self.assertEqual((awaiting_merge(it), it['merge']['fix']), ('failed', 'R99'))
        n = len(self.b.fold())
        self.assertIsNone(self.b.mark_merge(rid, 'merged'))
        self.assertEqual(len(self.b.fold()), n)

    def test_children_wait_holds_until_the_child_is_merged(self):
        # R8973 (R8191, R8869): a child done on a branch is not finished for its parent's children/child: wait
        # until its branch is merged; a failed merge keeps holding until merged or dropped
        par = self.b.post('request', 'w', 'user', 'sum up', modify=True)['id']
        self.b.claim(par, 'w', 'p1')
        kid = self.b.post('request', 'w', 'w', 'change it', parent=par, modify=True)['id']
        self.b.wait(par, 'p1', ['children', f'child:{kid}'], 'waiting for the change')
        self.b.claim(kid, 'w', 'i1')
        self.b.done(kid, 'i1', 'changed', extra={'merge': dict(MERGE)})
        self.b.settle()
        it = self.b.fold()[par]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], [f'child:{kid} (awaiting merge)'] * 2)
        self.b.mark_merge(kid, 'failed', fix='R99')
        self.b.settle()
        it = self.b.fold()[par]
        self.assertEqual((it['state'], it['waiting']['pending']), ('claimed', [f'child:{kid} (merge failed)'] * 2))
        self.b.mark_merge(kid, 'merged')
        self.b.settle()
        self.assertEqual(self.b.fold()[par]['state'], 'done')

    def test_dropped_merge_releases_the_parent(self):
        par = self.b.post('request', 'w', 'user', 'sum up')['id']
        self.b.claim(par, 'w', 'p1')
        kid = self.b.post('request', 'w', 'w', 'change it', parent=par)['id']
        self.b.wait(par, 'p1', ['children'], 'waiting for the change')
        self.b.claim(kid, 'w', 'i1')
        self.b.done(kid, 'i1', 'changed', extra={'merge': dict(MERGE)})
        self.b.mark_merge(kid, 'failed', fix='R99')
        self.b.drop_merge(kid, 'redone elsewhere', 'w', 'i2')
        self.b.settle()
        self.assertEqual(self.b.fold()[par]['state'], 'done')

    def test_done_without_branch_is_live(self):
        rid = self.b.post('request', 'w', 'user', 'answer')['id']
        self.b.claim(rid, 'w', 'i1')
        self.b.done(rid, 'i1', 'answered')
        self.assertIsNone(awaiting_merge(self.b.fold()[rid]))
        with self.assertRaises(Conflict):
            self.b.mark_merge(rid, 'merged')

    def test_console_shows_it_in_progress(self):
        rid = self.done_on_branch()
        it = self.b.fold()[rid]
        c = {'state': 'done', 'unrouted': False, 'open_questions': 0, 'followups': [], 'waiting': None,
             'merge': awaiting_merge(it), 'unread': True, 'progress': None}
        self.assertEqual(task_stage(c), 'waiting')
        self.assertEqual(_sub_status(it), 'awaiting_merge')
        self.b.mark_merge(rid, 'merged')
        it = self.b.fold()[rid]
        self.assertEqual(task_stage(dict(c, merge=awaiting_merge(it))), 'needs_you')
        self.assertEqual(_sub_status(it), 'done')

    def test_merge_drop_clears_a_superseded_card(self):
        # R8746 (game-family R1691): merge failed, another card redid the change; `ab merge drop` is the way out
        rid = self.done_on_branch('rebuild the exe')
        self.b.mark_merge(rid, 'failed', fix='R99')
        other = self.b.post('request', 'w', 'user', 'redo it')['id']
        d = os.path.join(self.tmp.name, '_board')
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', '')
        self.assertNotEqual(rc, 0, out)
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'redone', '--by', 'R404')
        self.assertNotEqual(rc, 0, out)                       # no such superseding card
        n = len(self.b.fold())
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'redone without the stray edit', '--by', other)
        self.assertEqual(rc, 0, out)
        items = self.b.fold()
        it = items[rid]
        self.assertIsNone(awaiting_merge(it))
        self.assertEqual((it['merge']['state'], it['merge']['superseded_by'], it['merge']['fix']),
                         ('dropped', other, 'R99'))
        self.assertIn('redone without the stray edit', it['merge']['reason'])
        self.assertEqual(len(items), n)                        # no --after-merge card
        self.assertEqual(_sub_status(it), 'done')
        with self.assertRaises(Conflict):                      # once only; merged never follows
            self.b.mark_merge(rid, 'merged')
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'again')
        self.assertNotEqual(rc, 0, out)

    def test_after_merge_with_nothing_to_merge_is_refused(self):
        d = os.path.join(self.tmp.name, '_board')
        rid = self.b.post('request', 'w', 'user', 'x')['id']
        self.b.claim(rid, 'w', 'i1')
        rc, out = ab(d, 'w', 'i1', 'done', rid, '--result', 'ok', '--after-merge', 'publish it')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('--after-merge', out)
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')


class MergeRecordTest(unittest.TestCase):
    def test_only_commits_on_the_worktree_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt, plan = os.path.join(tmp, 'wt'), os.path.join(tmp, 'plan')
            env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': 'repo', 'AB_WORKTREE_BASE': 'master',
                   'AB_WORKTREE_BRANCH': 'ab/1'}
            self.assertIsNone(gittrack.merge_record({plan: [['p1', 'R1: knowledge']]}, env))
            m = gittrack.merge_record({plan: [['p1', 's']], wt: [['a1', 's'], ['a2', 's']]}, env)
            self.assertEqual(m, {'repo': 'repo', 'base': 'master', 'branch': 'ab/1', 'path': wt, 'shas': ['a1', 'a2']})
            self.assertIsNone(gittrack.merge_record({wt: [['a1', 's']]}, {}))


class DaemonMergeLandingTest(Base):
    """The merge queue's set-up (not its tests: they run in test_mergequeue); here only the landing marks."""
    _q = test_mergequeue.DaemonMergeQueueTest      # module attribute, so this file does not collect its tests
    policy, inst, started, acts = _q.policy, _q.inst, _q.started, _q.acts

    def setUp(self):
        Base.setUp(self)
        self.repo = test_mergequeue.make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, repos={'scripts': [self.repo]},
                          worktrees={'scripts': {'repo': self.repo,
                                                 'test': test_mergequeue.suite_cmd(self.tmp.name)}})
        self._runner = test_mergequeue.mergequeue.RUNNER
        test_mergequeue.mergequeue.RUNNER = test_mergequeue.mergequeue.SyncRunner()

    def tearDown(self):
        test_mergequeue.mergequeue.RUNNER = self._runner
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        Base.tearDown(self)

    def done_on_branch(self, a, wt, after=None):
        rid = self.board.post('request', 'scripts', 'user', 'change b', modify=True)['id']
        self.board.claim(rid, 'scripts', a)
        tip = commit(wt, 'b.txt', 'b\n', msg=f'{rid}: change b')
        w = self.inst(a)['worktree']
        env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': w['repo'], 'AB_WORKTREE_BASE': w['base'],
               'AB_WORKTREE_BRANCH': w['branch']}
        extra = {'merge': gittrack.merge_record({wt: [[tip, 'change b']]}, env)}
        if after:
            extra['after_merge'] = after
        self.board.done(rid, a, 'changed b', extra=extra)
        return rid

    def test_landing_marks_merged_and_posts_the_step(self):
        a, wt = self.started()
        rid = self.done_on_branch(a, wt, 'rebuild the exe')
        self.rt.finish(a)
        self.assertEqual(awaiting_merge(self.board.fold()[rid]), 'pending')
        acts = self.acts(3)
        self.assertIn('merged', self.kinds(acts))
        self.assertIn('merge_landed', self.kinds(acts))
        it = self.board.fold()[rid]
        self.assertEqual(it['merge']['state'], 'merged')
        card = self.board.fold()[it['merge']['followup']]
        self.assertEqual(card['parent'], rid)
        self.assertEqual(self.kinds(self.acts(2)).count('merge_landed'), 0)     # once

    def test_conflict_marks_failed_with_the_repair_item(self):
        a, wt = self.started()
        commit(self.repo, 'b.txt', 'master side\n')
        rid = self.done_on_branch(a, wt)
        self.rt.finish(a)
        self.acts(4)
        it = self.board.fold()[rid]
        self.assertEqual(awaiting_merge(it), 'failed')
        self.assertEqual(it['merge']['fix'], self.inst(a)['merge']['item'])
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'edit b.txt')

    def test_cancelled_repair_drops_the_merge(self):
        # R8746 B: the repair card of a failed merge was cancelled: nothing will land the branch
        a, wt = self.started()
        commit(self.repo, 'b.txt', 'master side\n')
        rid = self.done_on_branch(a, wt)
        self.rt.finish(a)
        self.acts(4)
        fix = self.board.fold()[rid]['merge']['fix']
        self.board.cancel(fix, AUTO, 'redone elsewhere')
        self.acts(1)
        it = self.board.fold()[rid]
        self.assertIsNone(awaiting_merge(it))
        self.assertEqual(it['merge']['state'], 'dropped')
        self.assertIn(fix, it['merge']['reason'])



if __name__ == '__main__':
    unittest.main()
