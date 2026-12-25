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
from brickyard.board import Conflict  # noqa: E402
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

    def test_create(self):
        self.assertTrue(os.path.isdir(self.info['path']))
        self.assertTrue(self.info['path'].endswith('repo-wt-abcdef12'))
        self.assertEqual(self.info['branch'], 'w/abcdef12')
        self.assertEqual(git('-C', self.info['path'], 'branch', '--show-current'), 'w/abcdef12')
        with self.assertRaises(RuntimeError):            # same name again: git refuses
            worktrees.create(self.cfg, 'abcdef12-9999', 'w')

    def killed_add(self, args, timeout=60, **kw):
        """`git worktree add` killed at its timeout: the folder and the branch are there, locked by git."""
        rc, out = worktrees.git(args, timeout=timeout, **kw)
        if args[2:4] == ['worktree', 'add']:
            self.assertGreater(timeout, 60)
            path = next(a for a in args if 'repo-wt-' in a)
            git('-C', self.repo, 'worktree', 'lock', '--reason', worktrees.INITIALIZING, path)
            return 1, 'timed out'
        return rc, out

    def test_a_killed_add_takes_back_what_it_made(self):
        """R19654-4: 14 half-made worktrees stayed locked after `worktree add` ran out of time."""
        with self.assertRaises(RuntimeError):
            worktrees.create(self.cfg, 'abcdef99-3456', 'w', run=self.killed_add)
        self.assertFalse(os.path.exists(self.info['path'].replace('abcdef12', 'abcdef99')))
        self.assertNotIn('abcdef99', git('-C', self.repo, 'worktree', 'list'))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'w/abcdef99'), '')

    def test_a_refused_add_leaves_what_was_there(self):
        with self.assertRaises(RuntimeError):
            worktrees.create(self.cfg, 'abcdef12-9999', 'w')
        self.assertTrue(os.path.isfile(os.path.join(self.info['path'], 'a.txt')))
        self.assertNotEqual(git('-C', self.repo, 'branch', '--list', 'w/abcdef12'), '')
        git('-C', self.repo, 'branch', 'w/abcdef77')         # the branch was there, the folder not
        with self.assertRaises(RuntimeError):
            worktrees.create(self.cfg, 'abcdef77-9999', 'w')
        self.assertNotEqual(git('-C', self.repo, 'branch', '--list', 'w/abcdef77'), '')

    def test_empty_own_folder_goes_and_only_that(self):
        self.assertFalse(worktrees.drop_empty_dir(self.cfg))             # the repo's parent: never
        own = os.path.join(self.tmp.name, 'own-wt')
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': self.repo, 'dir': own}}}, 'w')
        info = worktrees.create(cfg, 'abcdef55-3456', 'w')
        self.assertFalse(worktrees.drop_empty_dir(cfg))                  # a worktree in it
        self.assertTrue(worktrees.release(info)[0])
        self.assertTrue(worktrees.drop_empty_dir(cfg))
        self.assertFalse(os.path.exists(own))
        self.assertTrue(os.path.isdir(worktrees.create(cfg, 'abcdef56-3456', 'w')['path']))     # made again

    def test_clean_and_merged_is_removed(self):
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(self.info['path']))
        self.assertNotIn('w/abcdef12', git('-C', self.repo, 'branch', '--list'))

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

    def test_empty_shell_is_dropped(self):
        """R5430: only the empty folder is left (git's own record gone): release used to fail at `git status`."""
        git('-C', self.repo, 'worktree', 'remove', self.info['path'])
        os.makedirs(self.info['path'])
        self.assertTrue(worktrees.is_shell(self.info['path']))
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(self.info['path']))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', self.info['branch']), '')

    def half_removed(self):
        """R8520: git deleted the worktree's .git file and its record, then stopped among the files."""
        git('-C', self.repo, 'worktree', 'remove', self.info['path'])
        os.makedirs(os.path.join(self.info['path'], 'sub'))
        for name in ('a.txt', 'sub/b.txt'):
            with open(os.path.join(self.info['path'], name), 'w') as fh:
                fh.write('x\n')
        os.chmod(os.path.join(self.info['path'], 'a.txt'), 0o444)   # read-only, as game files can be

    def test_half_removed_folder_is_dropped(self):
        """R8527: a non-empty folder without .git that git no longer lists, branch merged: deleted with its files."""
        self.assertFalse(worktrees.is_shell(self.info['path']))   # a live worktree is no shell
        self.half_removed()
        self.assertTrue(worktrees.is_shell(self.info['path']))
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)
        self.assertFalse(os.path.exists(self.info['path']))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', self.info['branch']), '')

    def test_half_removed_folder_kept_when_branch_unmerged_or_gone(self):
        with open(os.path.join(self.info['path'], 'b.txt'), 'w') as fh:
            fh.write('b\n')
        git('-C', self.info['path'], 'add', 'b.txt')
        git('-C', self.info['path'], 'commit', '-q', '-m', 'b')
        self.half_removed()
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertIn('not merged', msg)
        self.assertTrue(os.path.isfile(os.path.join(self.info['path'], 'sub', 'b.txt')))
        git('-C', self.repo, 'branch', '-D', self.info['branch'])
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertIn('is gone', msg)
        self.assertFalse(worktrees.retryable(msg))
        self.assertTrue(os.path.isdir(self.info['path']))
        os.chmod(os.path.join(self.info['path'], 'a.txt'), 0o666)

    def test_leftover_delete_failure_is_retryable(self):
        from unittest import mock
        self.half_removed()
        with mock.patch.object(worktrees, '_rm_tree', side_effect=PermissionError('in use')):
            ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertTrue(worktrees.retryable(msg), msg)
        os.chmod(os.path.join(self.info['path'], 'a.txt'), 0o666)

    def test_empty_shell_with_unmerged_branch_is_kept(self):
        with open(os.path.join(self.info['path'], 'b.txt'), 'w') as fh:
            fh.write('b\n')
        git('-C', self.info['path'], 'add', 'b.txt')
        git('-C', self.info['path'], 'commit', '-q', '-m', 'b')
        git('-C', self.repo, 'worktree', 'remove', self.info['path'])
        os.makedirs(self.info['path'])
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok)
        self.assertIn('not merged', msg)
        self.assertFalse(worktrees.retryable(msg))
        self.assertTrue(os.path.isdir(self.info['path']))
        self.assertTrue(git('-C', self.repo, 'branch', '--list', self.info['branch']))

    def test_discard_of_a_shell_deletes_folder_and_branch(self):
        """R18386-3: Cleanup on a folder git no longer lists (empty, or files left by a half-done remove, the
        branch with commits the user chose to drop): the folder and the branch go, no `worktree remove`."""
        for leftover in (False, True):
            with self.subTest(leftover=leftover):
                if leftover:
                    self.info = worktrees.create(self.cfg, 'abcdef13-3456', 'w')
                with open(os.path.join(self.info['path'], 'b.txt'), 'w') as fh:
                    fh.write('b\n')
                git('-C', self.info['path'], 'add', 'b.txt')
                git('-C', self.info['path'], 'commit', '-q', '-m', 'b')
                if leftover:
                    self.half_removed()
                else:
                    git('-C', self.repo, 'worktree', 'remove', self.info['path'])
                    os.makedirs(self.info['path'])
                ok, msg = worktrees.discard(self.info)
                self.assertTrue(ok, msg)
                self.assertFalse(os.path.exists(self.info['path']))
                self.assertEqual(git('-C', self.repo, 'branch', '--list', self.info['branch']), '')

    def test_tools_and_brief(self):
        t = worktrees.tools(self.info)
        self.assertIn(f'Bash(git -C {self.info["path"]} commit *)', t)
        self.assertIn(f'Bash(git -C {self.info["path"]} rebase master)', t)
        self.assertFalse(any('push' in x or 'worktree' in x for x in t))
        # R2608: reset only as `reset [-q] --hard <rev>` and only in its own worktree
        self.assertEqual([x for x in t if 'reset' in x],
                         [f'Bash(git -C {self.info["path"]} reset --hard *)',
                          f'Bash(git -C {self.info["path"]} reset -q --hard *)'])
        self.assertIn(self.info['path'], worktrees.brief_note(self.info))

    def test_adapter_adds_dir_and_rights(self):
        import runtime_claude as rc
        cli = rc.ClaudeRuntime()
        env = dict(worktrees.env(self.info), AB_FAMILY_DIR=self.tmp.name)
        args = cli.build_args('s1', self.tmp.name + '/elsewhere', env, True)
        self.assertIn(self.info['path'], args)
        self.assertIn(f'Bash(git -C {self.info["path"]} commit *)', args)

    def test_adapter_builtin_rules(self):
        """R730: plan repo git, own daemon status, progress.md deny and the worktree's source repo come from
        the env, not from each family's policy.json."""
        import runtime_claude as rc
        cli = rc.ClaudeRuntime()
        plan = os.path.join(self.tmp.name, 'plans', 'fam')
        env = dict(worktrees.env(self.info), AB_FAMILY_DIR=plan, AB_PLAN_DIR=plan, AB_WORKLOAD='fam')
        args = cli.build_args('s1', self.tmp.name + '/elsewhere', env, True)
        p, r = rc._posix(plan), rc._posix(self.info['repo'])
        for t in (f'Bash(git -C {p} commit *)', f'Bash(git -C {p} status*)',
                  f'Bash(python -m brickyard.daemon --family-dir {p} status --json)',
                  f'Bash(git -C {r} show*)', f'Bash(git -C {r} commit *)',
                  f'Bash(git -C {r} merge --ff-only {self.info["branch"].split("/")[0]}/*)',
                  'Edit(**/plans/fam/progress.md)'):
            self.assertIn(t, args)
        self.assertIn(r, args)   # the source repo is an extra dir
        i = args.index('--disallowedTools')
        self.assertIn('Edit(**/plans/fam/progress.md)', args[i:])
        self.assertFalse(any('push' in x for x in args if x.startswith('Bash(')))
        self.assertFalse(any('reset' in x and self.info['path'] not in x for x in args if x.startswith('Bash(')))

    def test_builtin_rules_allow_own_knowledge(self):
        """R4408: each instance may write knowledge/ of its own plan and family folders only (an explicit allow,
        so auto mode's classifier is not asked), in Claude Code's absolute-path rule form."""
        import runtime_claude as rc
        self.assertEqual(rc._rule_abs('C:\\Users\\x\\plans\\fam'), '//c/Users/x/plans/fam')
        plan = os.path.join(self.tmp.name, 'plans', 'fam')
        fam = os.path.join(self.tmp.name, 'fams', 'fam')
        allow, deny = rc.builtin_rules({'AB_PLAN_DIR': plan, 'AB_FAMILY_DIR': fam})
        mine = [t for t in allow if t.startswith('Edit(')]
        self.assertEqual(mine, [f'Edit({rc._rule_abs(plan)}/knowledge/**)', f'Edit({rc._rule_abs(fam)}/knowledge/**)'])
        self.assertTrue(all(t.startswith('Edit(//') for t in mine))
        self.assertFalse(any('knowledge' in t for t in deny))
        # an unauthorized item keeps them (only git rules are filtered)
        kept = rc.unauthorized_rules(allow, {'AB_PLAN_DIR': plan, 'AB_FAMILY_DIR': fam})
        self.assertEqual([t for t in kept if t.startswith('Edit(')], mine)

    def test_named_like_matches_only_what_create_makes(self):
        # R12496: the orphan sweep removes only folders/branches named as create() names them, same id in both
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': '/c/code/brickyard'}}}, 'w')
        d = cfg['dir']
        self.assertTrue(worktrees.named_like(cfg, 'w', os.path.join(d, 'brickyard-wt-0123abcd'), 'w/0123abcd'))
        self.assertFalse(worktrees.named_like(cfg, 'w', os.path.join(d, 'brickyard-wt-0123abcd'), 'w/99999999'))
        self.assertFalse(worktrees.named_like(cfg, 'w', os.path.join(d, 'brickyard-wt-0123abcd'), 'x/0123abcd'))
        self.assertFalse(worktrees.named_like(cfg, 'w', os.path.join(d, 'brickyard-wt-main'), 'w/main'))
        self.assertFalse(worktrees.named_like(cfg, 'w', os.path.join(d, 'sub', 'brickyard-wt-0123abcd'),
                                              'w/0123abcd'))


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

    def test_stray_key_gets_one_notice(self):
        """R7391: a worktrees key that names no workload (the repo name instead) gives no worktree; the daemon
        says so once to the user instead of nothing, and not again while the keys stay the same."""
        self.assertEqual(worktrees.stray_keys({'worktrees': {'repo': {'repo': 'x'}, 'scripts': {'repo': 'y'}}},
                                              ['scripts']), ['repo'])
        self.write_policy(**self.policy, worktrees={'game': {'repo': self.repo}})
        self.tick()
        self.tick()
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and 'name no workload' in i['title']]
        self.assertEqual(len(notes), 1)
        self.assertIn('game', notes[0]['title'])
        (s1,) = self.rt.started()
        self.assertIsNone(self.inst(s1['instance']).get('worktree'))

    def test_start_rotate_stop(self):
        self.tick()
        (s1,) = self.rt.started()
        a = s1['instance']
        wt = self.inst(a)['worktree']
        self.assertTrue(os.path.isdir(wt['path']))
        self.assertEqual(s1['env']['AB_WORKTREE'], wt['path'])
        self.assertEqual(s1['env']['AB_REPOS'], wt['path'])          # tracked instead of the main checkout
        self.assertIn('Your own git worktree', s1['brief'])
        # rotation: the successor takes over the same worktree (uncommitted work and all)
        with open(os.path.join(wt['path'], 'wip.txt'), 'w') as fh:
            fh.write('wip\n')
        self.hold(a)              # R5253: one task per instance; holding an item it stays to be rotated
        self.rt.finish(a, context_pct=16.0, context_tokens=160000)
        self.tick()
        self.now += 1
        handoff.write_handoff(self.board, 'scripts', a, 'wip', 'go on')
        self.rt.finish(a, context_pct=16.1, context_tokens=161000)
        self.tick()
        s2 = self.rt.started()[1]
        b = s2['instance']
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertEqual(self.inst(b)['worktree'], wt)
        self.assertEqual(s2['env']['AB_WORKTREE'], wt['path'])
        self.assertTrue(os.path.isdir(wt['path']))                    # not removed at the rotation
        # paused while dirty: kept, and the user is told
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(b, context_pct=20.0)
        for _ in range(3):
            self.tick()
        self.assertIn(self.inst(b)['state'], ('stopped',))
        self.assertTrue(os.path.isdir(wt['path']))
        self.assertIs(self.inst(b)['worktree_released'], False)
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and i['to'] == 'user'
                 and 'kept worktree' in i['title']]
        self.assertEqual(len(notes), 1)

    def test_failed_remove_is_tried_again_and_the_empty_folder_dropped(self):
        """R5430: Windows stopped `git worktree remove` half-way (folder in use): git dropped the files and its
        record, the empty folder stayed. No notice at once; a later tick removes the folder and the branch."""
        from unittest import mock
        real = worktrees.git

        def flaky(args, cwd=None, timeout=60):
            if 'worktree' in args and 'remove' in args:
                real(args, cwd, timeout)
                os.makedirs(args[-1])
                return 1, "error: failed to delete '...': Permission denied"
            return real(args, cwd, timeout)

        self.tick()
        a = self.rt.started()[0]['instance']
        wt = self.inst(a)['worktree']
        self.finish_item(a)
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        with mock.patch.object(worktrees, 'git', flaky):
            for _ in range(2):
                self.tick(advance=1)
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertIs(self.inst(a)['worktree_released'], False)
        self.assertTrue(worktrees.is_shell(wt['path']))
        self.assertEqual(self.inst(a)['release_retry']['n'], 0)
        self.assertFalse([i for i in self.board.fold().values() if i['kind'] == 'notice' and i['to'] == 'user'
                          and 'kept worktree' in i['title']])
        self.tick()
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertNotIn('release_retry', self.inst(a))
        self.assertFalse(os.path.exists(wt['path']))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', wt['branch']), '')

    def test_failed_remove_gives_up_with_a_notice(self):
        from unittest import mock
        from brickyard.daemon import core
        real = worktrees.git

        def stuck(args, cwd=None, timeout=60):
            if 'worktree' in args and 'remove' in args:
                return 1, 'error: Permission denied'
            return real(args, cwd, timeout)

        self.tick()
        a = self.rt.started()[0]['instance']
        self.finish_item(a)
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        with mock.patch.object(worktrees, 'git', stuck):
            for _ in range(3 + 2 * core.RELEASE_RETRIES):
                self.tick()
        rec = self.inst(a)
        self.assertIs(rec['worktree_released'], False)
        self.assertEqual(rec['release_retry']['n'], 5)
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and i['to'] == 'user'
                 and 'kept worktree' in i['title']]
        self.assertEqual(len(notes), 1)
        self.assertIn('keeps trying', notes[0]['body'])
        # R18386-2 (was R8527's one more round): not given up on; once it is half-removed (files, no .git: R8520's
        # game-family case) the next long try drops it, with no second notice
        wt = rec['worktree']
        git('-C', self.repo, 'worktree', 'remove', wt['path'])
        os.makedirs(wt['path'])
        with open(os.path.join(wt['path'], 'left.txt'), 'w') as fh:
            fh.write('x\n')
        self.tick(advance=core.RELEASE_RETRY_LONG_SECS)
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertFalse(os.path.exists(wt['path']))

    def test_in_use_shell_is_tried_until_it_goes(self):
        """R18386-2: an empty shell held open for longer than RELEASE_RETRIES tries (a cloud-run control process,
        a user's terminal) is not given up on: once the holder lets go a later try removes it."""
        from unittest import mock
        from brickyard.daemon import core
        real_rmdir = os.rmdir
        held = {'on': True}

        def rmdir(path, *a, **k):
            if held['on']:
                raise PermissionError(32, 'The process cannot access the file because it is being used')
            return real_rmdir(path, *a, **k)

        real = worktrees.git

        def flaky(args, cwd=None, timeout=60):
            if 'worktree' in args and 'remove' in args:
                real(args, cwd, timeout)
                os.makedirs(args[-1])
                return 1, "error: failed to delete '...': Permission denied"
            return real(args, cwd, timeout)

        self.tick()
        a = self.rt.started()[0]['instance']
        wt = self.inst(a)['worktree']
        self.finish_item(a)
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        with mock.patch.object(worktrees, 'git', flaky), mock.patch.object(worktrees.os, 'rmdir', rmdir):
            for _ in range(3 + 2 * core.RELEASE_RETRIES):
                self.tick()
        rec = self.inst(a)
        self.assertIs(rec['worktree_released'], False)
        self.assertGreaterEqual(rec['release_retry']['n'], core.RELEASE_RETRIES)
        self.assertTrue(worktrees.is_shell(wt['path']))
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and i['to'] == 'user'
                 and 'kept worktree' in i['title']]
        self.assertEqual(len(notes), 1)                     # told once, at the 5th try
        held['on'] = False
        self.tick(advance=core.RELEASE_RETRY_LONG_SECS)
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertFalse(os.path.exists(wt['path']))

    def test_worktree_kept_while_its_kept_process_runs(self):
        """R18386-2: an instance's `ab proc add --keep` process may run from its worktree (namo's cloud-run
        control process): the worktree is not touched while it is registered, and goes once it is forgotten."""
        from brickyard import procs
        from brickyard.daemon import core
        self.tick()
        a = self.rt.started()[0]['instance']
        wt = self.inst(a)['worktree']
        self.finish_item(a)
        procs.add_proc(self.fam, 'scripts', a, os.getpid(), 'cloud run', keep=True, now=self.now)
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        for _ in range(4):
            self.tick(advance=3600)
        rec = self.inst(a)
        self.assertEqual(rec['state'], 'stopped')
        self.assertIs(rec['worktree_released'], False)
        self.assertTrue(rec['release_retry']['held'])
        self.assertTrue(os.path.exists(os.path.join(wt['path'], '.git')))
        self.assertFalse([i for i in self.board.fold().values() if i['kind'] == 'notice' and i['to'] == 'user'
                          and 'kept worktree' in i['title']])
        procs.remove_proc(self.fam, 'scripts', a, os.getpid())
        self.tick(advance=core.RELEASE_RETRY_LONG_SECS)
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertFalse(os.path.exists(wt['path']))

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

    def test_no_worktree_no_start(self):
        self.write_policy(**self.policy, worktrees={'scripts': {'repo': os.path.join(self.tmp.name, 'nope')}})
        acts = self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertTrue(any(x['action'] == 'failed' and 'worktree' in x.get('reason', '') for x in acts))

    def test_lost_claim_gives_the_new_worktree_back(self):
        """R7216: the worktree is made before the claim; when every claim loses its race no instance starts and
        the new (clean) worktree is removed again, not left behind."""
        from unittest import mock
        with mock.patch('brickyard.daemon.core.Tick.preclaim', return_value=None):
            acts = self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertIn('no_item', [x['action'] for x in acts])
        listed = git('-C', self.repo, 'worktree', 'list', '--porcelain')
        self.assertEqual(listed.count('worktree '), 1)      # only the main checkout

    def test_without_config_nothing_changes(self):
        self.write_policy(**self.policy)
        self.tick()
        s1 = self.rt.started()[0]
        self.assertNotIn('AB_WORKTREE', s1['env'])
        self.assertNotIn('worktree', self.inst(s1['instance']))


class PlanBranchTest(Base):
    """R16244 (R16179-1, policy plan_branches): a plan's cards start from the plan's branch plan/<plan card> and
    their worktrees land there; a card under no plan starts from base as before."""
    rows = ('| scripts | long | ai | running | 3 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 10.0, 'scale_by_backlog': True}

    def setUp(self):
        super().setUp()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        super().tearDown()

    def post_plan(self):
        r1 = self.board.post('request', 'elsewhere', 'user', 'plan it', modify=False)['id']   # a Plan round
        r2 = self.board.post('request', 'elsewhere', 'user', 'Authorized: make it', refs=[r1], modify=True)['id']
        part = self.board.post('request', 'scripts', 'brickyard', 'part 1', parent=r2, modify=True)['id']
        lone = self.board.post('request', 'scripts', 'user', 'a card under no plan', modify=True)['id']
        return r2, part, lone

    def started(self):
        items = self.board.fold()
        return {next(i for i in items.values() if i.get('instance') == s['instance'])['id']: s
                for s in self.rt.started()}

    def test_a_part_starts_on_its_plans_branch(self):
        self.write_policy(**self.policy, plan_branches=True, worktrees={'scripts': {'repo': self.repo}})
        r2, part, lone = self.post_plan()
        self.tick()
        got = self.started()
        self.assertEqual(sorted(got), sorted([part, lone]))
        reg = self.reg().data['instances']
        wp, wl = reg[got[part]['instance']]['worktree'], reg[got[lone]['instance']]['worktree']
        self.assertEqual((wp['base'], wp['plan']), (f'plan/{r2}', r2))
        self.assertEqual(got[part]['env']['AB_WORKTREE_BASE'], f'plan/{r2}')
        self.assertEqual(git('-C', wp['path'], 'rev-parse', 'HEAD'), git('-C', self.repo, 'rev-parse', f'plan/{r2}'))
        self.assertEqual(wl['base'], 'master')
        self.assertEqual(wl.get('plan'), None)

    def test_off_every_card_starts_from_base(self):
        self.write_policy(**self.policy, plan_branches=False, worktrees={'scripts': {'repo': self.repo}})
        r2, part, lone = self.post_plan()
        self.tick()
        reg = self.reg().data['instances']
        self.assertEqual({reg[s['instance']]['worktree']['base'] for s in self.rt.started()}, {'master'})
        self.assertEqual(git('-C', self.repo, 'branch', '--list', f'plan/{r2}'), '')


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
        self.assertIn("Your item's `modify:` line is `no`", s['brief'])
        rec = self.inst(a)
        self.assertNotIn('worktree', rec)           # so merge_candidate passes it by
        self.assertEqual(rec['unauthorized'], x)

    def test_a_review_gets_a_worktree(self):   # R16901: `modify: prompts` is worked like an authorized card
        self.board.post('request', 'scripts', 'reconcile', 'knowledge: x', modify='prompts')
        self.tick()
        (s,) = self.rt.started()
        self.assertIn('AB_WORKTREE', s['env'])
        self.assertIn("Your item's `modify:` line is `prompts`", s['brief'])

    def test_stated_or_authorized_items_get_a_worktree(self):
        for m in (None, True):
            self.board.post('request', 'scripts', 'user', f'task {m}', modify=m)
        self.tick()
        started = self.rt.started()
        self.assertEqual(len(started), 2)
        for s in started:
            self.assertIn('AB_WORKTREE', s['env'])
            self.assertNotIn('AB_MODIFY', s['env'])
            self.assertIn('Your own git worktree', s['brief'])
            self.assertNotIn('unauthorized', self.inst(s['instance']))
        # R8894: a card posted with none stated is written modify True (what no value meant), so both say yes
        yes = [s for s in started if 'modify: yes' in s['brief']]
        self.assertEqual(len(yes), 2)
        self.assertIn("Your item's `modify:` line is `yes`", yes[0]['brief'])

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

    def test_stopped_instance_cannot_take_the_item_back_from_its_successor(self):   # R5693 (yhmud R666)
        x, s = self.unauthorized()
        a = s['instance']           # its turn still runs: the daemon stops it with a grace window
        self.board.grant(x, 'ui')
        self.tick()
        (s2,) = [c for c in self.rt.started() if c['instance'] != a]
        b = s2['instance']
        self.assertIn('AB_WORKTREE', s2['env'])
        self.assertEqual(self.board.fold()[x]['state'], 'open')         # released for the successor
        # in the grace window the old instance claims the item again: refused
        with self.assertRaises(Conflict):
            self.board.claim(x, 'scripts', a)
        self.assertNotEqual(self.board.fold()[x].get('instance'), a)
        # the successor with the worktree takes it (or has it already)
        if self.board.fold()[x].get('instance') != b:
            self.board.claim(x, 'scripts', b)
        self.assertEqual(self.board.fold()[x]['instance'], b)
        with self.assertRaises(Conflict):
            self.board.renew(x, a)

    def test_successor_of_an_ungranted_instance_has_no_worktree(self):
        x, s = self.unauthorized()
        a = s['instance']
        self.rt.finish(a, context_pct=16.0, context_tokens=160000)
        self.tick()
        self.now += 1
        handoff.write_handoff(self.board, 'scripts', a, 'reading X', 'go on')
        self.rt.finish(a, context_pct=16.1, context_tokens=161000)
        self.tick()
        # (a second, warm instance may start beside it: it has no item, so it has a worktree)
        (s2,) = [c for c in self.rt.started() if self.inst(c['instance']).get('predecessor') == a]
        b = s2['instance']
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertNotIn('worktree', self.inst(b))
        self.assertEqual(self.inst(b)['unauthorized'], x)
        self.assertEqual(s2['env'].get('AB_MODIFY'), 'no')
        self.assertNotIn('Your own git worktree', s2['brief'])

    def test_granted_answer_to_a_parked_item_starts_one_with_a_worktree(self):
        x, s = self.unauthorized()
        a = s['instance']
        q = self.board.post('request', 'user', 'scripts', f'about {x}: change it?', instance=a)['id']
        self.board.wait(x, a, ['user'], 'asked\n怎么验证: x')
        self.rt.finish(a)
        self.tick()
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.board.grant(x, 'ui', via=q)
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'authorized')
        self.tick()
        self.tick()
        it = self.board.fold()[x]
        self.assertEqual(it['state'], 'claimed')
        b = it['instance']
        self.assertNotEqual(b, a)
        self.assertIn('worktree', self.inst(b))
        self.assertNotIn('unauthorized', self.inst(b))


if __name__ == '__main__':
    unittest.main()
