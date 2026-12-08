"""R9157 (merged = live): the run copy is a local clone of the dev repo and follows its master after each train;
restart waits naming a dev sha are met only once the run copy has it. Real git on temp repos."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_mergequeue import commit, write  # noqa: E402
from test_worktrees import git  # noqa: E402

from brickyard import release  # noqa: E402
from brickyard.daemon import loaded, mergequeue  # noqa: E402

CORE = 'src/brickyard/core.py'


class FollowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.dev, self.stable = os.path.join(t, 'dev'), os.path.join(t, 'stable')
        git('init', '-q', '-b', 'master', self.dev)
        git('-C', self.dev, 'config', 'user.email', 'me@example.com')
        git('-C', self.dev, 'config', 'user.name', 'me')
        os.makedirs(os.path.join(self.dev, 'src', 'brickyard'))
        commit(self.dev, CORE, 'v = 0\n')
        git('clone', '-q', '-b', 'master', self.dev, self.stable)
        git('-C', self.stable, 'config', 'user.email', 'me@example.com')
        git('-C', self.stable, 'config', 'user.name', 'me')
        git('-C', self.stable, 'branch', '-m', 'master', 'main')
        git('-C', self.stable, 'branch', '-u', 'origin/master', 'main')
        self.cfg = os.path.join(t, 'config.toml')
        write(self.cfg, f'[release]\npath = "{self.stable.replace(os.sep, "/")}"\n'
                        f'python = "{sys.executable.replace(os.sep, "/")}"\n')
        self.pips = []

    def tearDown(self):
        self.tmp.cleanup()

    def follow(self, repo=None, base='master'):
        return release.follow(repo or self.dev, base, cfg_path=self.cfg,
                              pip=lambda py, path: (self.pips.append(path), (True, ''))[1])

    def head(self, repo):
        return git('-C', repo, 'rev-parse', 'HEAD')

    def test_follows_master_and_reinstalls_only_for_pyproject(self):
        self.assertEqual(self.follow()['status'], 'same')
        a = commit(self.dev, CORE, 'v = 1\n')
        out = self.follow()
        self.assertEqual((out['status'], out['files'], out['pip']), ('moved', 1, None))
        self.assertEqual(self.head(self.stable), a)
        self.assertEqual(self.pips, [])
        commit(self.dev, 'pyproject.toml', '[project]\nname = "x"\n')
        out = self.follow()
        self.assertEqual((out['status'], out['pip']), ('moved', 'ok'))
        self.assertEqual(self.pips, [os.path.normpath(self.stable)])
        self.assertEqual(self.head(self.stable), self.head(self.dev))

    def test_other_repo_or_branch_or_a_github_clone_is_left_alone(self):
        other = os.path.join(self.tmp.name, 'other')
        git('init', '-q', '-b', 'master', other)
        self.assertIsNone(self.follow(repo=other))
        self.assertIsNone(self.follow(base='develop'))
        git('-C', self.stable, 'remote', 'set-url', 'origin', 'https://example.com/x.git')
        self.assertIsNone(self.follow())                                    # not a local path: nothing follows

    def test_local_changes_or_own_commits_are_not_moved(self):
        before = self.head(self.stable)
        commit(self.dev, CORE, 'v = 1\n')
        write(os.path.join(self.stable, *CORE.split('/')), 'v = 9\n')
        out = self.follow()
        self.assertEqual(out['status'], 'dirty')
        self.assertIn(CORE, out['output'])
        self.assertEqual(self.head(self.stable), before)
        git('-C', self.stable, 'checkout', '-q', '--', CORE)
        commit(self.stable, 'mine.txt', 'own\n', 'own commit')
        out = self.follow()
        self.assertEqual(out['status'], 'diverged')
        self.assertIn('own commit', out['output'])
        self.assertIn(out['status'], release.PROBLEMS)

    def test_follow_release_only_after_a_merge(self):
        calls = []

        def fake(repo, base, run=None):
            calls.append((repo, base))
            return {'status': 'moved'}
        infos = [{'repo': self.dev, 'base': 'master'}]
        res = mergequeue.follow_release(infos, [{'status': 'tests_failed'}], follow=fake)
        self.assertEqual((calls, res[0].get('release')), ([], None))
        res = mergequeue.follow_release(infos, [{'status': 'merged'}], follow=fake)
        self.assertEqual(res[0]['release'], {'status': 'moved'})
        res = mergequeue.follow_release(infos, [{'status': 'merged'}], follow=lambda *a, **k: 1 / 0)
        self.assertEqual(res[0]['release']['status'], 'error')

    def test_restart_wait_is_met_only_once_the_run_copy_has_the_sha(self):
        pkg = os.path.join(self.stable, 'src', 'brickyard')
        start = time.time()
        rec = {'started_t': start, 'ctime': start, 'modules': ['core.py'], 'head': self.head(self.stable),
               'dev_repos': [self.dev]}
        b = commit(self.dev, CORE, 'v = 2\n')                               # merged into dev, run copy not moved
        self.assertFalse(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg))
        self.assertIsNone(loaded.commit_loaded(b, dict(rec, dev_repos=[]), repo=self.stable, pkg=pkg))   # can't tell
        self.assertIsNone(loaded.commit_loaded('abcdef1234567', rec, repo=self.stable, pkg=pkg))        # unknown
        self.assertEqual(self.follow()['status'], 'moved')
        self.assertFalse(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg))   # on disk, loaded file changed
        self.assertTrue(loaded.commit_loaded(b, dict(rec, head=self.head(self.stable)), repo=self.stable, pkg=pkg))

    def test_rebased_branch_sha_only_the_dev_repo_has_counts_by_content(self):
        """R11392: the card names its branch commit; the merge queue rebased it onto master, so the run copy never
        gets that sha. A process started on the merged head loaded it (by content, judged in the dev repo)."""
        pkg = os.path.join(self.stable, 'src', 'brickyard')
        git('-C', self.dev, 'checkout', '-q', '-b', 'card')
        branch = commit(self.dev, 'src/brickyard/feature.py', 'x = 1\n')
        git('-C', self.dev, 'checkout', '-q', 'master')
        commit(self.dev, CORE, 'v = 3\n')                                  # master moved on meanwhile
        git('-C', self.dev, 'cherry-pick', branch)                    # the rebase: a new sha on master
        self.assertEqual(self.follow()['status'], 'moved')
        start = time.time()
        rec = {'started_t': start, 'ctime': start, 'modules': ['core.py', 'feature.py'],
               'head': self.head(self.stable), 'dev_repos': [self.dev]}
        self.assertNotEqual(loaded._git(['-C', self.stable, 'cat-file', '-e', branch + '^{commit}'])[0], 0)
        self.assertTrue(loaded.commit_loaded(branch, rec, repo=self.stable, pkg=pkg))
        old = dict(rec, head=git('-C', self.stable, 'rev-parse', 'HEAD~2'))  # started before the merge
        self.assertFalse(loaded.commit_loaded(branch, old, repo=self.stable, pkg=pkg))


if __name__ == '__main__':
    unittest.main()
