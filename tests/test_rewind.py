"""Rewind by the program (board R2051, R2054): a git revert of a task's recorded commits, without a checkout;
clean -> a branch the merge queue lands; conflict -> a warning naming the lines. Real git on temp repos.

Run: python -m pytest tests/test_rewind.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_daemon import Base  # noqa: E402
from test_mergequeue import commit, suite_cmd  # noqa: E402
from test_worktrees import git, make_repo  # noqa: E402

from brickyard import rewind  # noqa: E402
from brickyard.daemon import mergequeue, worktrees  # noqa: E402

LINES = ''.join(f'line {n}\n' for n in range(1, 11))


def edit(text, n, new):
    rows = text.splitlines(keepends=True)
    rows[n - 1] = new + '\n'
    return ''.join(rows)


def read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


class RewindGitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.fdir = os.path.join(self.tmp.name, 'fam')
        os.makedirs(self.fdir)
        self.pol = {'merge_queue': True, 'worktrees': {'w': {'repo': self.repo, 'test': suite_cmd(self.tmp.name)}}}
        commit(self.repo, 'f.txt', LINES, 'base file')

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

    def task(self, iid='R1', line=2):
        sha = commit(self.repo, 'f.txt', edit(read(os.path.join(self.repo, 'f.txt')), line, f'{iid} was here'),
                     f'{iid}: change line {line}')
        return {'id': iid, 'commits': {self.repo: [[sha, f'{iid}: change line {line}']]}}

    def master(self):
        return git('-C', self.repo, 'rev-parse', 'master')

    def test_clean_revert_goes_through_the_merge_queue(self):
        it = self.task()
        commit(self.repo, 'f.txt', edit(read(os.path.join(self.repo, 'f.txt')), 9, 'later work'), 'R2: later')
        before = self.master()
        e = rewind.start(self.fdir, 'R1', [it], self.pol)
        self.assertEqual(e['state'], 'queued', e)
        self.assertEqual(self.master(), before)                              # nothing landed by the console
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'rewind/R1'), e['tip'])
        self.assertEqual(rewind.status(self.fdir), {'R1': 'queued'})
        (key, info), = rewind.candidates(self.fdir, self.pol)
        res = mergequeue.merge_train([info])[0]
        self.assertEqual(res['status'], 'merged', res)
        e = rewind.finish(self.fdir, key, info, res)
        self.assertEqual(e['state'], 'merged')
        text = read(os.path.join(self.repo, 'f.txt'))
        self.assertIn('line 2\n', text)                                     # the task's change is gone
        self.assertIn('later work', text)                                   # the later task's change stays
        self.assertIn('R1: Revert "R1: change line 2"', git('-C', self.repo, 'log', '-1', '--format=%s'))
        self.assertFalse(os.path.isdir(info['path']))                       # worktree and branch cleaned up
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'rewind/R1'), '')
        (a,) = rewind.alerts(self.fdir)
        self.assertEqual((a['level'], a['rewind']), ('info', 'R1'))
        rewind.mark_read(self.fdir, 'R1')
        self.assertEqual(rewind.alerts(self.fdir), [])

    def test_conflict_changes_nothing_and_lists_the_lines(self):
        it = self.task()
        commit(self.repo, 'f.txt', edit(read(os.path.join(self.repo, 'f.txt')), 2, 'R2 rewrote it'), 'R2: same line')
        before = self.master()
        e = rewind.start(self.fdir, 'R1', [it], self.pol)
        self.assertEqual(e['state'], 'conflict', e)
        self.assertEqual(self.master(), before)
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'rewind/R1'), '')
        self.assertEqual([(c['file'], c['first'], c['last']) for c in e['conflicts']], [('f.txt', 2, 2)])
        self.assertIn('f.txt 第 2–2 行', e['message'])
        self.assertIn('R2: same line', e['message'])                         # who changed those lines since (blame)
        (a,) = rewind.alerts(self.fdir)
        self.assertEqual((a['level'], a['actions']), ('warn', ['rewind_read']))
        self.assertIn('开一张新卡', a['reason'])
        self.assertEqual(rewind.candidates(self.fdir, self.pol), [])

    def test_newest_first_and_subtree(self):
        a, b = self.task('R1', 2), self.task('R3', 5)                        # R3: a sub-item, landed after
        e = rewind.start(self.fdir, 'R1', [a, b], self.pol)
        self.assertEqual(e['state'], 'queued', e)
        self.assertEqual([c[2] for c in e['commits']], ['R3', 'R1'])
        self.assertEqual(read(os.path.join(self.repo, 'f.txt')).count('was here'), 2)   # base untouched
        tree = git('-C', self.repo, 'show', f'{e["tip"]}:f.txt')
        self.assertEqual(tree.strip(), LINES.strip())

    def test_worktree_sha_is_mapped_to_the_one_on_base(self):
        """R2032 gap: `ab done` records the instance worktree's sha; the merge queue rebases it."""
        cfg = worktrees.config(self.pol, {}, 'w')
        info = dict(worktrees.create(cfg, 'abcdef12-0', 'w'), test=suite_cmd(self.tmp.name))
        old = commit(info['path'], 'g.txt', 'g\n', 'R1: add g')
        commit(self.repo, 'h.txt', 'h\n', 'R9: elsewhere')                      # base moved: the rebase rewrites
        res = mergequeue.merge_branch(info)
        self.assertEqual(res['status'], 'merged', res)
        self.assertTrue(worktrees.release(info)[0])                           # the worktree is gone by now
        it = {'id': 'R1', 'commits': {info['path']: [[old, 'R1: add g']]}}
        e = rewind.start(self.fdir, 'R1', [it], self.pol)
        self.assertEqual(e['state'], 'queued', e)
        self.assertNotEqual(old, res['commit'])
        self.assertEqual(e['commits'][0][0], old)     # R11095-4b: its content is on base; reverting it undoes it
        self.assertNotIn('g.txt', git('-C', self.repo, 'ls-tree', '--name-only', e['tip']))

    def test_nothing_recorded_or_not_merge_queued(self):
        with self.assertRaises(ValueError):
            rewind.start(self.fdir, 'R1', [{'id': 'R1'}], self.pol)
        e = rewind.start(self.fdir, 'R1', [self.task()], dict(self.pol, merge_queue=False))
        self.assertEqual(e['state'], 'failed')

    def test_unrecorded_item_falls_back_to_its_id_in_subjects(self):
        """R2708: R2683 was delivered by `ab wait --on merges:1`, which recorded no commits: Rewind said none."""
        self.task('R1', 2)
        commit(self.repo, 'f.txt', edit(read(os.path.join(self.repo, 'f.txt')), 9, 'x'), 'R11: not R1')
        e = rewind.start(self.fdir, 'R1', [{'id': 'R1'}], self.pol)
        self.assertEqual(e['state'], 'queued', e)
        self.assertEqual([c[1] for c in e['commits']], ['R1: change line 2'])

    def test_blocks(self):
        text = 'a\n<<<<<<< ours\nx\ny\n=======\nz\n>>>>>>> theirs\nb\n<<<<<<< o\n||||||| base\nq\n=======\nw\n>>>>>>> t\nc\n'
        self.assertEqual([(f, l) for f, l, _ in rewind.blocks(text)], [(2, 3), (5, 4)])


class DaemonRewindTest(Base):
    policy = dict(Base.policy, merge_queue=True)

    def setUp(self):
        super().setUp()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, worktrees={'scripts': {'repo': self.repo, 'test': suite_cmd(self.tmp.name)}})
        self._runner = mergequeue.RUNNER
        mergequeue.RUNNER = mergequeue.SyncRunner()

    def tearDown(self):
        mergequeue.RUNNER = self._runner
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        super().tearDown()

    def test_daemon_lands_a_queued_rewind(self):
        sha = commit(self.repo, 'b.txt', 'b\n', 'R5: add b')
        pol = {'merge_queue': True, 'worktrees': {'scripts': {'repo': self.repo}}}
        e = rewind.start(self.fam, 'R5', [{'id': 'R5', 'commits': {self.repo: [[sha, 'R5: add b']]}}], pol)
        self.assertEqual(e['state'], 'queued', e)
        acts = self.tick() + self.tick()
        self.assertIn('merge_start', self.kinds(acts))
        self.assertEqual(rewind.load(self.fam)['R5']['state'], 'merged', rewind.load(self.fam)['R5'])
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'b.txt')))
        self.assertNotIn('merge_start', self.kinds(self.tick()))                 # nothing left to land

    def test_lost_train_is_recovered(self):
        sha = commit(self.repo, 'b.txt', 'b\n', 'R5: add b')
        pol = {'merge_queue': True, 'worktrees': {'scripts': {'repo': self.repo}}}
        rewind.start(self.fam, 'R5', [{'id': 'R5', 'commits': {self.repo: [[sha, 'R5: add b']]}}], pol)
        rewind.update(self.fam, 'R5', state='merging', pid=-1)                  # its process is gone
        rewind.recover(self.fam, set())
        self.assertEqual(rewind.load(self.fam)['R5']['state'], 'queued')


if __name__ == '__main__':
    unittest.main()
