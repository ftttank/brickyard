"""One git worktree per instance (board R261). Real git on a temp repo; FakeRuntime, no agent process.

Run: python -m pytest tests/test_worktrees.py   (from the repo root)
"""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))

from test_daemon import Base  # noqa: E402

from brickyard import handoff  # noqa: E402
from brickyard.daemon import worktrees  # noqa: E402


def git(*args, cwd=None):
    return subprocess.run(['git'] + list(args), cwd=cwd, check=True, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL).stdout.strip()


_TEMPLATE = {}


def make_repo(path):
    """A repo on master with one commit (a.txt). R9591: made once per test process and copied after that: each
    git process costs 0.2-1 s on a loaded Windows machine and the 6 calls of a fresh init were the biggest part of
    many tests' setUp. The copy has no absolute path in it (a plain repo, no remote, no worktree)."""
    import shutil
    import tempfile
    tpl = _TEMPLATE.get('repo')
    if not tpl or not os.path.isdir(tpl):
        import atexit
        root = tempfile.mkdtemp(prefix='by-repo-template-')
        atexit.register(shutil.rmtree, root, ignore_errors=True)
        tpl = _TEMPLATE['repo'] = _init_repo(os.path.join(root, 'repo'))
    if os.path.lexists(path):
        raise FileExistsError(path)
    shutil.copytree(tpl, path)
    return path


def _init_repo(path):
    os.makedirs(path)
    git('init', '-q', '-b', 'master', cwd=path)
    git('config', 'user.email', 't@example.invalid', cwd=path)
    git('config', 'user.name', 't', cwd=path)
    git('config', 'core.hooksPath', '/dev/null-hooks', cwd=path)
    with open(os.path.join(path, 'a.txt'), 'w') as fh:
        fh.write('a\n')
    git('add', 'a.txt', cwd=path)
    git('commit', '-q', '-m', 'init', cwd=path)
    return path


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.cfg = worktrees.config({}, {'worktrees': {'w': {'repo': self.repo}}}, 'w')
        self.info = worktrees.create(self.cfg, 'abcdef12-3456', 'w')

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

    def test_dirty_is_kept(self):
        with open(os.path.join(self.info['path'], 'a.txt'), 'a') as fh:
            fh.write('wip\n')
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertIn('uncommitted', msg)
        self.assertTrue(os.path.isdir(self.info['path']))

    def test_unmerged_is_kept(self):
        with open(os.path.join(self.info['path'], 'b.txt'), 'w') as fh:
            fh.write('b\n')
        git('-C', self.info['path'], 'add', 'b.txt')
        git('-C', self.info['path'], 'commit', '-q', '-m', 'R1: b')
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertIn('not merged', msg)
        git('-C', self.repo, 'merge', '-q', '--ff-only', 'w/abcdef12')   # merged now: removable
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)


class DaemonWorktreeTest(Base):
    backlog = ('scripts',)     # R7216: an instance starts only with a ready item

    def setUp(self):
        super().setUp()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, worktrees={'scripts': {'repo': self.repo}}, repos={'scripts': [self.repo]})

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        super().tearDown()

    def inst(self, i):
        return self.reg().data['instances'][i]

    def finish_item(self, a):
        """The instance hands in the item it was started with (R7216: the daemon claimed it for it), so it holds
        no claim when it is stopped."""
        for i in self.board.fold().values():
            if i['state'] == 'claimed' and i.get('instance') == a:
                self.board.done(i['id'], a, result='done')

    def test_clean_merged_worktree_is_removed_at_stop(self):
        self.tick()
        a = self.rt.started()[0]['instance']
        wt = self.inst(a)['worktree']
        self.finish_item(a)
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        for _ in range(3):
            self.tick()
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertFalse(os.path.exists(wt['path']))


class UnauthorizedTest(Base):
    """R3556 / R3578: an item the user did not authorize (`modify: no`) starts without a worktree; once granted,
    a new instance with one goes on with it."""
    rows = ('| scripts | long | ai | running | 2 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 10.0,
              'scale_by_backlog': True}

    def setUp(self):
        super().setUp()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, worktrees={'scripts': {'repo': self.repo}}, repos={'scripts': [self.repo]})

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        super().tearDown()

    def inst(self, i):
        return self.reg().data['instances'][i]

    def unauthorized(self):
        x = self.board.post('request', 'scripts', 'user', 'look at X', modify=False)['id']
        self.tick()
        (s,) = self.rt.started()
        return x, s

    def test_unauthorized_item_starts_without_a_worktree(self):
        x, s = self.unauthorized()
        a = s['instance']
        self.assertEqual(self.board.fold()[x]['instance'], a)
        self.assertEqual(s['env'].get('AB_MODIFY'), 'no')
        self.assertNotIn('AB_WORKTREE', s['env'])
        self.assertNotIn('Your own git worktree', s['brief'])
        self.assertIn('modify: no', s['brief'])
        rec = self.inst(a)
        self.assertNotIn('worktree', rec)           # so merge_candidate passes it by
        self.assertEqual(rec['unauthorized'], x)

    def test_grant_hands_the_item_to_a_successor_with_a_worktree(self):
        x, s = self.unauthorized()
        a = s['instance']
        self.rt.finish(a)
        self.tick()
        self.assertEqual(self.inst(a)['state'], 'active')     # holds X, idle
        self.board.grant(x, 'ui')
        self.tick()
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertEqual(len(self.rt.started()), 2)
        s2 = self.rt.started()[1]
        b = s2['instance']
        self.assertIn('AB_WORKTREE', s2['env'])
        self.assertNotIn('AB_MODIFY', s2['env'])
        self.assertIn('worktree', self.inst(b))
        self.assertNotIn('unauthorized', self.inst(b))
        ho = handoff.latest_handoff(self.board, 'scripts')
        self.assertIn(x, [e['id'] for e in ho['released']])
        self.assertTrue(any(f'the user authorized {x}' in t for t in ho['threads']))


if __name__ == '__main__':
    unittest.main()
