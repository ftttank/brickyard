"""Rewind by the program (board R2051, R2054): a git revert of a task's recorded commits, without a checkout;
clean -> a branch the merge queue lands; conflict -> a warning naming the lines. Real git on temp repos.

Run: python -m pytest tests/test_rewind.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_daemon import Base  # noqa: E402
from test_mergequeue import commit, suite_cmd  # noqa: E402
from test_worktrees import git, make_repo  # noqa: E402

from brickyard import rewind  # noqa: E402
from brickyard.daemon import mergequeue  # noqa: E402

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

    @pytest.mark.always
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


if __name__ == '__main__':
    unittest.main()
