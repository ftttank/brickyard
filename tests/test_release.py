"""R8698-2: processes brickyard starts on its own run the [release] copy named in the machine config.

R9157 (merged = live, FollowTest; was test_release_follow.py): the run copy is a local clone of the dev repo and
follows its master after each train; restart waits naming a dev sha are met only once the run copy has it. Real git
on temp repos."""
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

from brickyard import launcher, release  # noqa: E402
from brickyard.daemon import console, loaded, mergequeue, selfrestart, watchdog  # noqa: E402

CORE = 'src/brickyard/core.py'


def _copy(tmp_path, gui=True):
    root = tmp_path / 'stable'
    scripts = root / '.venv' / 'Scripts'
    scripts.mkdir(parents=True)
    (scripts / 'python.exe').write_text('')
    if gui:
        (scripts / 'pythonw.exe').write_text('')
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'[release]\npath = "{root.as_posix()}"\npython = "{(scripts / "python.exe").as_posix()}"\n'
                   '[user]\nlanguage = "item"\n', encoding='utf-8')
    return root, scripts, cfg


def test_no_release_section_keeps_this_checkout(tmp_path, monkeypatch):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[user]\nlanguage = "item"\n', encoding='utf-8')
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    rec = {'argv': [sys.executable, '-m', 'brickyard.daemon', 'run'], 'pythonpath': release.SRC_DIR}
    assert release.target() is None
    assert release.retarget(rec) is rec
    assert release.python() == sys.executable and release.src_dir() == release.SRC_DIR


def test_off_and_missing_python_mean_no_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', 'off')
    assert release.target() is None
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert release.target()['src'] == os.path.normpath(str(root / 'src'))
    (scripts / 'python.exe').unlink()
    assert release.target() is None          # a half-removed copy never takes over


def test_retarget_keeps_window_kind_and_other_fields(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    d = {'argv': ['C:/py/python.exe', '-m', 'brickyard.daemon', '--family-dir', 'F', 'run'], 'pythonpath': 'dev/src',
         'cwd': 'C:/x', 'log': 'L'}
    r = release.retarget(d)
    assert r['argv'] == [os.path.normpath(str(scripts / 'python.exe')), '-m', 'brickyard.daemon', '--family-dir', 'F', 'run']
    assert r['pythonpath'] == os.path.normpath(str(root / 'src')) and r['cwd'] == 'C:/x' and r['log'] == 'L'
    assert d['argv'][0] == 'C:/py/python.exe'                       # the record itself is not changed
    c = release.retarget({'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui', '--port', '8765']})
    assert c['argv'][0] == os.path.normpath(str(scripts / 'pythonw.exe'))
    dev = tmp_path / 'dev' / 'src'
    (dev / 'brickyard').mkdir(parents=True)
    (dev / 'brickyard' / '__init__.py').write_text('')
    m = release.retarget(dict(d, cwd=str(dev)))   # `-m` would import the dev copy from its cwd
    assert m['cwd'] == os.path.normpath(str(root / 'src'))
    other = {'argv': ['C:/py/python.exe', 'tool.py']}
    assert release.retarget(other) is other                          # only `-m brickyard…` starts are moved


def test_starts_and_restarts_use_the_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    fdir = tmp_path / 'fam'
    fdir.mkdir()
    seen = []

    def spawn(argv, log, cwd=None, env=None):
        seen.append((argv[0], env['PYTHONPATH'].split(os.pathsep)[0]))
        return 999999, 'test'

    rec = {'argv': ['C:/py/python.exe', '-m', 'brickyard.daemon', 'run'], 'pythonpath': 'dev/src', 'pid': 1}
    watchdog.start_daemon(str(fdir), rec, spawn=spawn, wait_s=0)
    watchdog.start_console(str(fdir), {'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui']}, spawn=spawn, wait_s=0)
    monkeypatch.setattr(selfrestart.detach, 'spawn', spawn)
    argv, env, _cwd = launcher.module_command('brickyard.daemon', ['run'])   # R10306-4: every child a launcher starts
    seen.append((argv[0], env['PYTHONPATH'].split(os.pathsep)[0]))
    assert selfrestart.SRC_DIR not in env['PYTHONPATH'].split(os.pathsep)
    console._spawn({'argv': ['C:/py/pythonw.exe', '-m', 'brickyard.ui'], 'pythonpath': 'dev/src'}, str(fdir))
    src = os.path.normpath(str(root / 'src'))
    py, pyw = os.path.normpath(str(scripts / 'python.exe')), os.path.normpath(str(scripts / 'pythonw.exe'))
    assert seen == [(py, src), (pyw, src), (py, src), (pyw, src)]


def test_watchdog_task_runs_the_run_copy(tmp_path, monkeypatch):
    root, scripts, cfg = _copy(tmp_path)
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    exe, args = watchdog.task_command()
    if os.name == 'nt':
        assert exe == os.path.normpath(str(scripts / 'pythonw.exe'))
    assert os.path.normpath(str(root / 'src')) in args and selfrestart.SRC_DIR not in args


def test_daemon_launcher_starts_its_child_on_the_run_copy(tmp_path, monkeypatch):
    """R10306-4 (was R8698-2's hand-over to the run copy): a `run` started from any checkout is a launcher whose
    child runs the run copy; without one, this checkout."""
    from brickyard.daemon import cli
    root, scripts, cfg = _copy(tmp_path)
    fdir = tmp_path / 'fam'
    (fdir / '_runtime').mkdir(parents=True)
    seen = []

    def call(argv, env, cwd):
        seen.append((argv[0], env['PYTHONPATH'].split(os.pathsep)[0], env[launcher.ENV]))
        return 0
    monkeypatch.setenv('AB_RELEASE', 'off')
    assert cli.launch(str(fdir), ['run'], call=call) == 0
    monkeypatch.setenv('AB_RELEASE', str(cfg))
    assert cli.launch(str(fdir), ['run'], call=call) == 0
    assert seen[0][1] == selfrestart.SRC_DIR and seen[0][2] == str(os.getpid())
    assert seen[1][:2] == (os.path.normpath(str(scripts / 'python.exe')), os.path.normpath(str(root / 'src')))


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

    def test_detached_run_copy_is_reported_not_skipped(self):
        """R18489: a run copy on a detached HEAD whose branch still tracks master is a problem the user is told
        about (release.why.detached), not silently skipped; one that tracks nothing of the repo stays None."""
        before = self.head(self.stable)
        commit(self.dev, CORE, 'v = 1\n')
        git('-C', self.stable, 'checkout', '-q', '--detach')
        out = self.follow()
        self.assertEqual((out['status'], out['old'], out['branch']), ('detached', before, 'master'))
        self.assertIn(out['status'], release.PROBLEMS)
        self.assertIn('main', out['output'])
        self.assertEqual(self.head(self.stable), before)
        self.assertIsNone(self.follow(base='develop'))
        git('-C', self.stable, 'branch', '--unset-upstream', 'main')
        self.assertIsNone(self.follow())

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
        rec = {'started_t': start, 'ctime': start, 'modules': ['core.py'], 'head': self.head(self.stable)}
        b = commit(self.dev, CORE, 'v = 2\n')                               # merged into dev, run copy not moved
        dev = [self.dev]                                                    # where the card's commit was made
        self.assertFalse(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg, repos=dev))
        self.assertIsNone(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg))      # no repo has both: can't tell
        self.assertIsNone(loaded.commit_loaded('abcdef1234567', rec, repo=self.stable, pkg=pkg, repos=dev))   # unknown
        self.assertEqual(self.follow()['status'], 'moved')
        self.assertFalse(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg, repos=dev))   # loaded file changed
        self.assertTrue(loaded.commit_loaded(b, dict(rec, head=self.head(self.stable)), repo=self.stable, pkg=pkg))

    def test_rebased_card_is_judged_by_the_commit_it_landed_as(self):
        """R12137: the card's wait names its branch commit; the merge queue rebased it onto master, so the run copy
        never gets that sha. Its merge record's `landed` (the commit on master) decides, by plain ancestry: no trial
        merge of the old sha, which said 'not loaded' forever once master changed the same lines again (R11190)."""
        pkg = os.path.join(self.stable, 'src', 'brickyard')
        git('-C', self.dev, 'checkout', '-q', '-b', 'card')
        branch = commit(self.dev, 'src/brickyard/feature.py', 'x = 1\n')
        git('-C', self.dev, 'checkout', '-q', 'master')
        commit(self.dev, CORE, 'v = 3\n')                                  # master moved on meanwhile
        git('-C', self.dev, 'cherry-pick', branch)                    # the rebase: a new sha on master
        landed = self.head(self.dev)
        commit(self.dev, 'src/brickyard/feature.py', 'x = 2\n')       # then master changed the same line again
        self.assertEqual(self.follow()['status'], 'moved')
        start = time.time()
        rec = {'started_t': start, 'ctime': start, 'modules': ['core.py', 'feature.py'], 'head': self.head(self.stable)}
        card = {'waiting': {'commit': branch[:7]},
                'merge': {'repo': self.dev, 'state': 'merged', 'landed': landed, 'shas': [branch]}}
        self.assertTrue(loaded.card_loaded(card, rec, repo=self.stable, pkg=pkg))
        old = dict(rec, head=git('-C', self.stable, 'rev-parse', 'HEAD~3'))  # started before the merge
        self.assertFalse(loaded.card_loaded(card, old, repo=self.stable, pkg=pkg))
        # still awaiting its merge: not loaded; merged with no landed commit on record: can't tell (never guessed)
        pending = dict(card, merge={'repo': self.dev, 'state': 'pending', 'shas': [branch]})
        self.assertFalse(loaded.card_loaded(pending, rec, repo=self.stable, pkg=pkg))
        nolanded = dict(card, merge={'repo': self.dev, 'state': 'merged', 'shas': [branch]})
        self.assertIsNone(loaded.card_loaded(nolanded, rec, repo=self.stable, pkg=pkg))
        # ... unless the wait was pointed at the commit on master by hand (R12132)
        self.assertTrue(loaded.card_loaded(dict(nolanded, waiting={'commit': landed}), rec, repo=self.stable, pkg=pkg))
        dropped = dict(card, merge={'repo': self.dev, 'state': 'dropped', 'shas': [branch]})
        self.assertFalse(loaded.card_loaded(dropped, rec, repo=self.stable, pkg=pkg))


if __name__ == '__main__':
    unittest.main()
