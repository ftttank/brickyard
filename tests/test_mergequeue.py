"""Merge queue (board R373): the daemon rebases, tests and ff-merges instance branches. Real git on temp repos;
the "full suite" is a tiny script that fails when the worktree has a file named FAIL.

Run: python -m pytest tests/test_mergequeue.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest

import pytest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_daemon import Base  # noqa: E402
from test_worktrees import git, make_repo  # noqa: E402

from brickyard.daemon import mergequeue, worktrees  # noqa: E402

FAKE_SUITE = '''import os, sys
if os.path.exists('FAIL'):
    print('FAILED tests/test_x.py::test_y - AssertionError: boom')
    print('1 failed, 2 passed in 0.10s')
    sys.exit(1)
print('3 passed in 0.10s')
'''


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)


def commit(cwd, name, text, msg=None):
    write(os.path.join(cwd, name), text)
    git('-C', cwd, 'add', name)
    git('-C', cwd, 'commit', '-q', '-m', msg or f'edit {name}')
    return head_sha(cwd)


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return fh.read().strip()
    except OSError:
        return ''


def head_sha(cwd):
    """`git rev-parse HEAD` read from the files a commit just wrote (R15513: one git process less per commit, each
    0.2-1 s on a loaded machine): HEAD -> its branch's loose ref, in the common dir for a worktree. Anything else
    (detached HEAD, a packed ref) asks git."""
    gitdir = os.path.join(cwd, '.git')
    if os.path.isfile(gitdir):
        line = _read(gitdir)
        gitdir = os.path.join(cwd, line[len('gitdir:'):].strip()) if line.startswith('gitdir:') else ''
    head = _read(os.path.join(gitdir, 'HEAD')) if gitdir else ''
    if head.startswith('ref: refs/heads/'):
        common = _read(os.path.join(gitdir, 'commondir'))
        ref = head[len('ref: '):]
        sha = _read(os.path.join(gitdir, common, ref) if common else os.path.join(gitdir, ref))
        if len(sha) == 40 and all(c in '0123456789abcdef' for c in sha):
            return sha
    return git('-C', cwd, 'rev-parse', 'HEAD')


def suite_cmd(tmp):
    p = os.path.join(tmp, 'fake_suite.py')
    write(p, FAKE_SUITE)
    return [sys.executable, p]


def _forms(p):
    """The ways git may have written path `p` into its files: as given, with / and with \\\\ (config escaping)."""
    return [p, p.replace('\\', '/'), p.replace('\\', '\\\\')]


def _relocate(x, src, dst):
    if isinstance(x, str):
        for a, b in zip(_forms(src), _forms(dst)):
            x = x.replace(a, b)
        return x
    if isinstance(x, dict):
        return {k: _relocate(v, src, dst) for k, v in x.items()}
    if isinstance(x, list):
        return [_relocate(v, src, dst) for v in x]
    return x


class Template:
    """R9591: a test class's starting repos (repo, worktrees, bare remote, clone) made once per test process by
    `build(root)` and copied into each test's own temp dir. Every git process costs 0.2-1 s on a loaded Windows
    machine, and setUp's git calls were a third of this file's run time. git keeps absolute paths in a few small
    files (a worktree's `.git` file, `.git/worktrees/*/gitdir`, a remote's url in `.git/config`): the copy has
    them rewritten to its own place (what `git worktree repair` does for a moved worktree) and `build`'s returned
    state likewise. A path of the template left in a copy fails the test instead of acting on the template."""

    def __init__(self, build):
        self.build = build
        self.root = self.state = None

    def copy(self, dst):
        import shutil
        if self.root is None or not os.path.isdir(self.root):
            import atexit
            self.root = tempfile.mkdtemp(prefix='by-mq-template-')
            atexit.register(shutil.rmtree, self.root, ignore_errors=True)
            self.state = self.build(self.root)
        for name in os.listdir(self.root):
            s = os.path.join(self.root, name)
            (shutil.copytree if os.path.isdir(s) else shutil.copy2)(s, os.path.join(dst, name))
        src_b = [f.encode('utf-8') for f in _forms(self.root)]
        dst_b = [f.encode('utf-8') for f in _forms(dst)]
        for d, dirs, files in os.walk(dst):
            dirs[:] = [x for x in dirs if x not in ('objects', 'hooks', 'logs', 'rr-cache')]
            for f in files:
                if f not in ('.git', 'config', 'gitdir'):
                    continue
                p = os.path.join(d, f)
                with open(p, 'rb') as fh:
                    data = fh.read()
                new = data
                for a, b in zip(src_b, dst_b):
                    new = new.replace(a, b)
                if new != data:
                    with open(p, 'r+b') as fh:      # not 'wb': Windows refuses to recreate a hidden file (.git)
                        fh.write(new)
                        fh.truncate()
                if any(a in new for a in src_b):
                    raise AssertionError(f'{p} still names the template {self.root}')
        return _relocate(self.state, self.root, dst)


def _one_worktree(root):
    repo = make_repo(os.path.join(root, 'repo'))
    cfg = worktrees.config({}, {'worktrees': {'w': {'repo': repo}}}, 'w')
    return {'repo': repo, 'info': dict(worktrees.create(cfg, 'abcdef12-3456', 'w'), test=suite_cmd(root))}


ONE_WORKTREE = Template(_one_worktree)


class MergeBranchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = ONE_WORKTREE.copy(self.tmp.name)
        self.repo, self.info = s['repo'], s['info']
        self.wt = self.info['path']

    def tearDown(self):
        self.tmp.cleanup()      # R15513: repo and worktrees are all inside it, no `worktree prune` first

    def master(self):
        return git('-C', self.repo, 'rev-parse', 'master')

    def test_dirty_worktree_is_left_alone(self):
        commit(self.wt, 'b.txt', 'b\n')
        write(os.path.join(self.wt, 'wip.txt'), 'wip\n')
        self.assertEqual(mergequeue.merge_branch(self.info)['status'], 'dirty')

    def test_success_after_base_moved_old_sha_counts_by_content(self):
        old = commit(self.wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merged', res)
        new = self.master()
        self.assertNotEqual(new, old)
        self.assertEqual(res['commit'], new)
        self.assertNotIn('rewrites', res)                    # R11095-4b: no old -> new record
        self.assertIs(worktrees.content_in(self.repo, 'master', old[:10]), True)
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'b.txt')))
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'c.txt')))

    def test_conflict_aborts_and_names_files(self):
        commit(self.repo, 'a.txt', 'master side\n')
        tip = commit(self.wt, 'a.txt', 'branch side\n')
        before = self.master()
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'conflict', res)
        self.assertEqual(res['files'], ['a.txt'])
        self.assertEqual(self.master(), before)
        self.assertEqual(git('-C', self.wt, 'rev-parse', 'HEAD'), tip)          # rebase aborted, branch as it was
        self.assertEqual(git('-C', self.wt, 'status', '--porcelain'), '')
        title, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.info, res)
        self.assertIn('a.txt', title)
        self.assertNotIn('cherry-pick', body)       # R16438: the repair's branch has the commits

    def test_failing_suite_does_not_merge(self):
        commit(self.wt, 'FAIL', 'x\n')
        before = self.master()
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'tests_failed', res)
        self.assertEqual(res['failed_names'], ['tests/test_x.py::test_y'])
        self.assertEqual(self.master(), before)
        title, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.info, res)
        self.assertIn('tests/test_x.py::test_y', title)
        self.assertIn('boom', body)

    def test_main_checkout_off_base_is_refused(self):
        commit(self.wt, 'b.txt', 'b\n')
        git('-C', self.repo, 'checkout', '-q', '-b', 'other')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merge_failed', res)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), git('-C', self.repo, 'rev-parse', 'other'))

    def test_a_landing_that_fails_half_way_is_taken_back_and_the_next_one_lands(self):
        """R21439: git changes the files before it finds the branch held; what the user changed or staged in the main
        checkout stays as it was, also when git refuses because of it."""
        for name in ('mine.txt', 'staged.txt', 'back.txt', 'gone.txt'):
            commit(self.repo, name, 'x\n')
        git('-C', self.wt, 'reset', '-q', '--hard', 'master')
        write(os.path.join(self.repo, 'mine.txt'), 'mine\n')
        for name in ('staged.txt', 'back.txt', 'new.txt'):
            write(os.path.join(self.repo, name), 'mine\n')
            git('-C', self.repo, 'add', name)
        write(os.path.join(self.repo, 'back.txt'), 'x\n')       # staged, then changed back in the folder only
        git('-C', self.repo, 'rm', '-q', 'gone.txt')

        def state():
            return git('-C', self.repo, 'status', '--porcelain'), git('-C', self.repo, 'write-tree'), [
                _read(os.path.join(self.repo, n)) for n in ('a.txt', 'mine.txt', 'staged.txt', 'back.txt', 'new.txt')]
        before, base = state(), self.master()
        commit(self.wt, 'b.txt', 'b\n')
        commit(self.wt, 'a.txt', 'two\n')
        lock = os.path.join(self.repo, '.git', 'refs', 'heads', 'master.lock')
        write(lock, '')
        res = mergequeue.merge_branch(self.info)
        os.remove(lock)
        self.assertEqual((res['status'], self.master()), ('merge_failed', base), res)
        self.assertNotIn('taken back', res['output'])
        self.assertEqual(state(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'b.txt')))
        commit(self.wt, 'a.txt', 'three\n')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merged', res)
        self.assertEqual(_read(os.path.join(self.repo, 'a.txt')), 'three')
        after = state()
        self.assertEqual((after[0], after[2][1:]), (before[0], before[2][1:]))
        commit(self.wt, 'staged.txt', 'theirs\n')
        self.assertEqual(mergequeue.merge_branch(self.info)['status'], 'merge_failed')
        self.assertEqual(state(), after)

    def test_plan_branch_lands_by_update_ref_and_master_stays(self):
        """R16244 (R16179-1): a branch whose base is a plan's branch lands there, checked out nowhere (update-ref);
        master, what is live, does not move; base moved on while the suite ran: requeued, no ref moved."""
        from brickyard import plans
        before = self.master()
        self.assertEqual(plans.ensure_branch(self.repo, 'R9', 'master', run=worktrees.git), 'plan/R9')
        self.assertEqual(plans.ensure_branch(self.repo, 'R9', 'master', run=worktrees.git), 'plan/R9')   # kept
        live = commit(self.repo, 'c.txt', 'c\n')           # master moves on: the plan branch stays where it began
        git('-C', self.wt, 'reset', '-q', '--hard', 'plan/R9')
        info = dict(self.info, base='plan/R9', plan='R9')
        tip = commit(self.wt, 'b.txt', 'b\n')
        res = mergequeue.merge_branch(info)
        self.assertEqual(res['status'], 'merged', res)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'plan/R9'), tip)
        self.assertEqual(git('-C', self.repo, 'merge-base', 'plan/R9', 'master'), before)
        self.assertEqual(self.master(), live)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'b.txt')))   # not live
        self.assertEqual(git('-C', self.repo, 'symbolic-ref', '--short', 'HEAD'), 'master')
        # forward only: a tip that does not build on the plan branch is refused
        self.assertIn('not a fast-forward', mergequeue._ff(worktrees.git, self.repo, 'plan/R9', before))
        self.assertIn('not in', mergequeue._ff(worktrees.git, self.repo, 'plan/R404', tip))

    def test_content_in_is_the_one_merged_rule(self):
        """R11095-4: merged = merging it into base would change nothing, under whatever sha it landed."""
        tip0 = commit(self.wt, 'b.txt', 'b\n')
        self.assertIs(worktrees.content_in(self.repo, 'master', tip0), False)   # not on base yet
        self.assertFalse(mergequeue.card_merged(self.repo, 'master', [tip0]))
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', self.wt, 'rebase', '-q', 'master')
        new = git('-C', self.wt, 'rev-parse', 'HEAD')
        self.assertIs(worktrees.content_in(self.repo, 'master', tip0), False)   # rebased, but base has not got it
        git('-C', self.repo, 'merge', '--ff-only', '-q', new)
        self.assertIs(worktrees.content_in(self.repo, 'master', tip0), True)    # the pre-rebase sha counts
        self.assertTrue(mergequeue.card_merged(self.repo, 'master', [tip0, new]))
        self.assertIsNone(worktrees.content_in(self.repo, 'master', 'deadbeef' * 5))   # unknown: can't tell
        self.assertFalse(mergequeue.card_merged(self.repo, 'master', [new, 'deadbeef' * 5]))
        self.assertFalse(mergequeue.card_merged(self.repo, 'master', []))

    def test_release_drops_uncommitted_changes_only_when_told(self):
        tip = commit(self.wt, 'b.txt', 'b\n')
        git('-C', self.repo, 'merge', '--ff-only', '-q', tip)
        write(os.path.join(self.wt, 'b.txt'), 'left by a crashed instance\n')
        ok, msg = worktrees.release(self.info)
        self.assertFalse(ok, msg)                                              # kept: nobody said its card merged
        write(os.path.join(self.wt, 'new.txt'), 'untracked too\n')
        pdir = os.path.join(self.tmp.name, 'patches')
        old = os.path.join(pdir, 'old.patch')
        write(old, 'x')
        os.utime(old, (1, 1))                                                  # past PATCH_KEEP_DAYS: pruned
        ok, msg = worktrees.release(self.info, dirty_ok=True, patch_dir=pdir)
        self.assertTrue(ok, msg)
        self.assertIn('uncommitted', msg)
        self.assertFalse(os.path.exists(self.wt))
        # R12436: the dropped changes are kept as a patch that brings them back
        self.assertFalse(os.path.exists(old))
        patch = [os.path.join(pdir, f) for f in os.listdir(pdir)]
        self.assertEqual(len(patch), 1)
        self.assertIn(os.path.basename(patch[0]), msg)
        git('-C', self.repo, 'apply', '--index', patch[0])
        with open(os.path.join(self.repo, 'new.txt'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'untracked too\n')
        with open(os.path.join(self.repo, 'b.txt'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'left by a crashed instance\n')

GEN = '''import hashlib, sys
a = open('skill_a.txt', encoding='utf-8').read()
b = open('skill_b.txt', encoding='utf-8').read()
with open('base.txt', 'w', encoding='utf-8', newline='\\n') as fh:
    fh.write('A: ' + a + 'B: ' + b + 'sha: ' + hashlib.sha256((a + b).encode()).hexdigest() + '\\n')
sys.exit(1)      # like tests/test_briefs.py::Baseline: writes the file and fails that run
'''
REGEN_TOML = '[tool.brickyard.regenerate]\n"base.txt" = ["{python}", "gen.py"]\n'


class RegenerateTest(unittest.TestCase):
    """R7221: two branches each change one skill text and commit the regenerated baseline; the second's rebase
    conflicts only in the baseline: the queue writes it again from the merged code and lands both."""

    @staticmethod
    def _build(root):
        repo = make_repo(os.path.join(root, 'repo'))
        write(os.path.join(repo, 'pyproject.toml'), REGEN_TOML)
        write(os.path.join(repo, 'gen.py'), GEN)
        write(os.path.join(repo, 'skill_a.txt'), 'skill a\n')
        write(os.path.join(repo, 'skill_b.txt'), 'skill b\n')
        RegenerateTest.gen(None, repo)
        git('-C', repo, 'add', '-A')
        git('-C', repo, 'commit', '-q', '-m', 'init skills')
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': repo}}}, 'w')
        return {'repo': repo, 'infos': [dict(worktrees.create(cfg, f'abcdef1{k}-3456', 'w'), test=suite_cmd(root))
                                        for k in range(2)]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = REGEN_TEMPLATE.copy(self.tmp.name)
        self.repo, self.infos = s['repo'], s['infos']

    def tearDown(self):
        self.tmp.cleanup()      # R15513: repo and worktrees are all inside it, no `worktree prune` first

    def gen(self, cwd):
        import subprocess
        subprocess.run([sys.executable, 'gen.py'], cwd=cwd, capture_output=True)
        with open(os.path.join(cwd, 'base.txt'), encoding='utf-8') as fh:
            return fh.read()

    def change(self, cwd, skill, text, extra=None):
        write(os.path.join(cwd, skill), text)
        self.gen(cwd)
        for name, t in (extra or {}).items():
            write(os.path.join(cwd, name), t)
        git('-C', cwd, 'add', '-A')
        git('-C', cwd, 'commit', '-q', '-m', f'R1: change {skill}')

    def master_base(self):
        return git('-C', self.repo, 'show', 'master:base.txt') + '\n'

    def test_two_skill_edits_both_land(self):
        a, b = self.infos
        self.change(a['path'], 'skill_a.txt', 'skill a, reworded\n')
        self.change(b['path'], 'skill_b.txt', 'skill b, reworded\n')
        res = mergequeue.merge_train([a, b])
        self.assertEqual([r['status'] for r in res], ['merged', 'merged'], res)
        self.assertEqual(res[1]['regenerated'], ['base.txt'])
        self.assertEqual(git('-C', self.repo, 'show', 'master:skill_a.txt'), 'skill a, reworded')
        self.assertEqual(git('-C', self.repo, 'show', 'master:skill_b.txt'), 'skill b, reworded')
        self.assertEqual(self.master_base(), self.gen(self.repo))     # made from the merged code
        self.assertIn('A: skill a, reworded\nB: skill b, reworded\n', self.master_base())

REGEN_TEMPLATE = Template(RegenerateTest._build)


class Suite:
    """A fake `tests` function: fails while the worktree has FAIL; FLAKY fails only on the first full run.
    Records every (cmd, cwd) it ran."""

    def __init__(self):
        self.calls = []
        self.flaked = False

    def __call__(self, cmd, cwd, timeout=None):
        self.calls.append((cmd, cwd))
        rerun = '::' in str(cmd[-1])           # only failed tests; a round's own list ends with a file
        fails = [n for f, n in (('FAIL', 'tests/test_x.py::test_y'), ('FAIL2', 'tests/test_x.py::test_z'))
                 if os.path.exists(os.path.join(cwd, f)) and (not rerun or n in cmd)]
        # R14830: NEWFAIL = a branch added test_new, failing; where it is absent pytest reports it not found
        new = 'tests/test_x.py::test_new'
        if rerun and new in cmd and not os.path.exists(os.path.join(cwd, 'NEWFAIL')):
            return 4, (f'no tests ran in 0.1s\nERROR: not found: {os.path.join(cwd, "tests", "test_x.py")}'
                       f'::test_new\n(no match in any of [<Module test_x.py>])\n')
        if os.path.exists(os.path.join(cwd, 'NEWFAIL')) and (not rerun or new in cmd):
            fails.append(new)
        if fails:
            return 1, ''.join(f'FAILED {n} - boom\n' for n in fails) + f'{len(fails)} failed, 1 passed in 0.1s\n'
        if os.path.exists(os.path.join(cwd, 'FLAKY')) and not self.flaked and not rerun:
            self.flaked = True
            return 1, 'FAILED tests/test_f.py::test_net - timeout\n1 failed, 2 passed in 0.1s\n'
        return 0, ('1 passed in 0.1s\n' if rerun else '3 passed in 0.1s\n')

    def full_runs(self):
        return [c for c in self.calls if not any('::' in str(x) for x in c[0])]


class MergeTrainTest(unittest.TestCase):
    """R532: several ready branches land with one full-suite run; failures are bisected (not rerun, R11189)."""

    @staticmethod
    def _build(root):
        repo = make_repo(os.path.join(root, 'repo'))
        infos = []
        for n, short in enumerate(['aaaa1111-0', 'bbbb2222-0', 'cccc3333-0']):
            cfg = worktrees.config({}, {'worktrees': {f'w{n}': {'repo': repo}}}, f'w{n}')
            infos.append(dict(worktrees.create(cfg, short, f'w{n}'), test=['pytest', '-q']))
        return {'repo': repo, 'infos': infos}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = TRAIN_TEMPLATE.copy(self.tmp.name)
        self.repo, self.infos = s['repo'], s['infos']
        self.suite = Suite()

    def tearDown(self):
        self.tmp.cleanup()      # R15513: repo and worktrees are all inside it, no `worktree prune` first

    def train(self, k=3):
        return mergequeue.merge_train(self.infos[:k], tests=self.suite)

    def test_all_pass_one_suite_run(self):
        tips = [commit(i['path'], f'f{n}.txt', f'{n}\n') for n, i in enumerate(self.infos)]
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['merged'] * 3, res)
        self.assertEqual(len(self.suite.calls), 1)
        self.assertEqual(self.suite.calls[0][1], self.infos[2]['path'])          # on the top of the stack
        master = git('-C', self.repo, 'rev-parse', 'master')
        self.assertEqual(res[2]['commit'], master)
        self.assertEqual(res[0]['commit'], tips[0])                              # first one: base had not moved
        for n in range(3):
            self.assertTrue(os.path.exists(os.path.join(self.repo, f'f{n}.txt')))
        self.assertEqual((res[0]['train'], res[0]['suite_runs']), (3, 1))
        for r in res:                                                            # R3127: the train's phases
            self.assertEqual(sorted(r['secs']), ['ff', 'probe', 'quick', 'rebase', 'suite'])
            self.assertTrue(all(isinstance(v, float) and v >= 0 for v in r['secs'].values()), r['secs'])
        self.assertGreater(res[0]['secs']['rebase'], 0)

    def test_bad_branch_goes_back_the_ones_before_it_land_the_ones_after_wait(self):
        """R19301 (R19287, R532's way): one round; the bisection runs only the failed test (R2219); the branch before the
        bad one lands now, the one after it is put back for the next train, no second round here."""
        tips = [commit(self.infos[0]['path'], 'f0.txt', '0\n'), commit(self.infos[1]['path'], 'FAIL', 'x\n'),
                commit(self.infos[2]['path'], 'f2.txt', '2\n')]
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['merged', 'tests_failed', 'requeued'], res)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), res[0]['commit'])
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'f0.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'f2.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'FAIL')))
        self.assertEqual(res[1]['failed_names'], ['tests/test_x.py::test_y'])
        self.assertEqual(res[1]['stacked_on'], [self.infos[0]['branch']])
        self.assertIn(self.infos[1]['branch'], res[2]['output'])
        self.assertEqual(len(self.suite.full_runs()), 1, self.suite.calls)
        probes = [c for c in self.suite.calls if c not in self.suite.full_runs()]
        self.assertTrue(all(c[0][-1] == 'tests/test_x.py::test_y' for c in probes), probes)
        # base, then the bisection's two steps, each once (R11189: no reruns)
        self.assertEqual((res[0]['suite_runs'], res[0]['probe_runs'], len(probes)), (1, 3, 3))
        for n in (1, 2):      # not merged: back on their own commits, nothing of the stack left in them
            self.assertEqual((git('-C', self.infos[n]['path'], 'rev-parse', 'HEAD'), res[n]['tip']), (tips[n], tips[n]))
        self.assertEqual(self.train()[2]['status'], 'requeued')      # the bad one is still in this train: core leaves it
        self.assertEqual(mergequeue.merge_train(self.infos[2:], tests=self.suite)[0]['status'], 'merged')

    def test_a_failure_without_a_test_name_sends_the_branches_one_by_one(self):
        """R19301: nothing to bisect with: base only collects (no test runs there), no branch is blamed in a train of
        two, each goes alone next (`solo`); alone it is handed back. Base that cannot collect is base_broken."""
        broken = []

        def tests(cmd, cwd, timeout=None):
            self.suite.calls.append((cmd, cwd))
            return (0, '3 tests collected') if '--collect-only' in cmd and not broken else (4, 'ImportError: conftest')
        for n in (0, 1):
            commit(self.infos[n]['path'], f'f{n}.txt', 'x\n')
        res = mergequeue.merge_train(self.infos[:2], tests=tests)
        self.assertEqual([(r['status'], r.get('solo')) for r in res], [('requeued', True)] * 2, res)
        self.assertEqual([c[1] for c in self.suite.calls], [self.infos[1]['path'], mergequeue.base_path(self.repo)])
        res = mergequeue.merge_train(self.infos[:1], tests=tests)
        self.assertEqual((res[0]['status'], res[0]['failed_names']), ('tests_failed', []), res)
        broken.append(1)
        res = mergequeue.merge_train(self.infos[:2], tests=tests)
        self.assertEqual([r['status'] for r in res], ['base_broken'] * 2, res)

    def test_failure_on_base_too_blames_no_branch(self):
        """R8890: the failed tests fail on base alone as well: no branch is handed back (each is base_broken and
        stays as it was), nothing lands, no bisection; the check ran in a throw-away checkout of base."""
        commit(self.repo, 'FAIL', 'x\n', msg='breaks the suite on master')
        before = git('-C', self.repo, 'rev-parse', 'master')
        tips = [commit(i['path'], f'f{n}.txt', f'{n}\n') for n, i in enumerate(self.infos)]
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['base_broken'] * 3, res)
        self.assertEqual(res[0]['failed_names'], ['tests/test_x.py::test_y'])
        self.assertEqual(res[0]['base_sha'], before)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), before)
        self.assertEqual([git('-C', i['path'], 'rev-parse', 'HEAD') for i in self.infos], tips)
        base = mergequeue.base_path(self.repo)
        self.assertEqual([c[1] for c in self.suite.calls], [self.infos[2]['path'], base])     # run, base (R11189)
        self.assertFalse(os.path.exists(base))
        self.assertNotIn('basecheck', git('-C', self.repo, 'worktree', 'list'))
        title, body = mergequeue.base_item_text(self.infos[0], res[0], self.infos[0]['branch'])
        self.assertIn('master 本身', title)
        self.assertIn('tests/test_x.py::test_y', body)

    def with_tests(self, k):
        """Five test files on master and the first `k` worktrees moved onto it (the related tests are picked from them)."""
        os.makedirs(os.path.join(self.repo, 'tests'), exist_ok=True)
        for t in 'xabcd':
            mark = 'import pytest\n\n\n@pytest.mark.always\n' if t == 'd' else ''
            commit(self.repo, f'tests/test_{t}.py', f'{mark}def test_{t}():\n    pass\n')
        for i in self.infos[:k]:
            git('-C', i['path'], 'reset', '-q', '--hard', 'master')

    CORE = '[tool.brickyard.merge]\ncore = ["src/core.py"]\nlight = ["a.json"]\n'

    def light_repo(self, k=1):
        commit(self.repo, 'pyproject.toml', self.CORE)
        commit(self.repo, 'tests/test_commit_privacy.py', 'def test_p():\n    pass\n')
        commit(self.repo, 'src/core.py', 'x = 1\n')
        commit(self.repo, 'gone.py', 'x = 1\n')
        self.with_tests(k)

    def test_a_small_change_runs_only_its_related_tests_once(self):
        """R19301: under half the test files, nothing core: the one round is the related tests (those marked `always` and
        privacy too), also
        when they fail: the failed names are kept in the worktree and the card says which round it was."""
        from brickyard import precheck
        self.light_repo()
        p = self.infos[0]['path']
        commit(p, 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        tip = commit(p, 'FAIL.md', 'words\n')
        related = ['pytest', '-q', '--durations=0', 'tests/test_d.py::test_d', 'tests/test_a.py',
                   'tests/test_commit_privacy.py']
        git('-C', p, 'mv', 'FAIL.md', 'FAIL')
        with mock.patch.object(mergequeue, 'full_reason', return_value=None):
            git('-C', p, 'commit', '-q', '-m', 'fail')
            res = self.train(1)
        self.assertEqual((res[0]['status'], res[0]['part']), ('tests_failed', 'related'), res)
        self.assertEqual([c[0] for c in self.suite.calls if c[1] == p], [related])
        self.assertEqual((res[0]['suite_runs'], res[0]['quick_runs']), (0, 1))
        self.assertEqual(precheck.merge_failed(p), ['tests/test_x.py::test_y'])
        title, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.infos[0], res[0])
        self.assertIn('相关测试没过', title)
        self.assertIn('不要跑全量', body)
        git('-C', p, 'reset', '-q', '--hard', tip)
        precheck.record_merge_failed(p, ['tests/test_b.py::test_b'])     # what failed last time runs too
        self.suite.calls.clear()
        res = self.train(1)
        self.assertEqual((res[0]['status'], res[0]['suite_runs'], res[0]['quick_runs'], res[0]['full']),
                         ('merged', 0, 1, None), res)
        self.assertEqual([c[0] for c in self.suite.calls], [related[:5] + ['tests/test_b.py', related[5]]])

    def test_a_large_or_core_change_runs_the_full_suite_instead(self):
        """R19301: the full suite in place of the related tests, not after them; what passed on exactly this content is
        left out (R13200), but never the privacy test, and nothing once the content moved on."""
        from brickyard import precheck
        self.light_repo()
        p = self.infos[0]['path']
        commit(p, 'src/core.py', 'x = 2\n')
        ran = ['tests/test_a.py', 'tests/test_b.py', 'tests/test_commit_privacy.py']
        self.assertTrue(precheck.record_run(p, precheck.fingerprint(p), ran, []))
        res = mergequeue.one_round(self.infos, [0], self.suite, 60, mergequeue.selection(self.infos, [0]), True)
        self.assertTrue(res['ok'])
        self.assertEqual([c[0][3:] for c in self.suite.calls],
                         [[f'tests/test_{x}.py' for x in ('c', 'commit_privacy', 'd', 'x')]])
        self.suite.calls.clear()
        commit(p, 'src/core.py', 'x = 33\n')
        res = self.train(1)
        self.assertEqual((res[0]['status'], res[0]['full'], res[0]['suite_runs'], res[0]['quick_runs']),
                         ('merged', 'core src/core.py', 1, 0), res)
        self.assertEqual([c[0] for c in self.suite.calls], [['pytest', '-q', '--durations=0']])

    def test_what_waits_for_the_full_suite(self):
        """R19224: core, settings, deleted, untested or half the test files wait; judged over the whole stack."""
        self.light_repo(2)
        p = self.infos[0]['path']

        def why(*stack):
            return mergequeue.full_reason(self.infos[stack[-1]], mergequeue.selection(self.infos, list(stack)))

        def after(rel, text='x = 2\n'):
            tip = head_sha(p)
            commit(p, rel, text)
            got = why(0)
            git('-C', p, 'reset', '-q', '--hard', tip)
            return got
        self.assertIsNone(why(0))
        commit(p, 'tests/test_a.py', 'def test_a():\n    pass  # core a.json\n')
        self.assertIsNone(why(0))
        self.assertIsNone(after('a.json', '{}\n'))                       # declared as data
        self.assertIsNone(after('notes.md', 'words\n'))                  # text without a test
        self.assertEqual(after('src/core.py'), 'core src/core.py')
        self.assertEqual(after('b.json', '{}\n'), 'settings b.json')
        self.assertEqual(after('pyproject.toml', self.CORE + '\n'), 'settings pyproject.toml')
        self.assertEqual(after('tests/conftest.py'), 'settings tests/conftest.py')
        self.assertEqual(after('src/new.py'), 'no test for src/new.py')
        git('-C', p, 'rm', '-q', 'gone.py')
        git('-C', p, 'commit', '-q', '-m', 'rm')
        self.assertEqual(why(0), 'deleted gone.py')
        git('-C', p, 'reset', '-q', '--hard', 'HEAD~1')
        for t in 'bcd':
            commit(p, f'tests/test_{t}.py', f'def test_{t}():\n    pass  # changed\n')
        self.assertEqual(why(0), '4 of 6 test files')
        q = self.infos[1]['path']                                        # stacked: the lower branch's core file counts
        git('-C', p, 'reset', '-q', '--hard', 'HEAD~3')
        commit(p, 'src/core.py', 'x = 3\n')
        git('-C', q, 'reset', '-q', '--hard', head_sha(p))
        commit(q, 'notes.md', 'words\n')
        self.assertEqual(why(0, 1), 'core src/core.py')

    def test_this_repos_core_files_exist_and_wait_for_the_full_suite(self):
        """R19220: a core file renamed or moved must be renamed in pyproject.toml too, or its next change would land
        without the full suite; a module beside them and the model list (adapter.json) do not wait."""
        root = os.path.dirname(HERE)
        info = {'path': root, 'base': 'master', 'test': ['pytest', '-q']}

        def why(f):
            return mergequeue.full_reason(info, {'gone': [], 'files_changed': [f], 'untested': [], 'big': False,
                                                 'files': ['tests/test_a.py'], 'test_files': ['tests/test_a.py'] * 9})
        core = mergequeue.merge_config(root)['core']
        self.assertTrue(core)
        self.assertEqual([f for f in core if not os.path.isfile(os.path.join(root, f))], [])
        self.assertEqual([why(f) for f in core], ['core ' + f for f in core])
        for f in ('src/brickyard/daemon/core_cloud.py', 'adapters/claude_code/adapter.json'):
            self.assertIsNone(why(f), f)

    def during_suite(self, fn):
        """The suite runs `fn` once, at its first full run (a commit straight on base while the train tests)."""
        inner = self.suite

        def tests(cmd, cwd, timeout=None):
            if not inner.calls:
                fn()
            return inner(cmd, cwd, timeout)
        return tests

    def test_code_committed_during_suite_requeues(self):
        """R9555: a new commit on base during the suite -> the stack is put back and `requeued` (next round tests
        it on that base), not a merge_failed item."""
        tip = commit(self.infos[0]['path'], 'f0.txt', '0\n')
        res = mergequeue.merge_train(self.infos[:1], tests=self.during_suite(
            lambda: commit(self.repo, 'c.txt', 'c\n')))
        self.assertEqual(res[0]['status'], 'requeued', res)
        self.assertIn('moved on', res[0]['output'])
        self.assertEqual(git('-C', self.infos[0]['path'], 'rev-parse', 'HEAD'), tip)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'f0.txt')))

    def test_ff_waits_for_the_push_thread_holding_the_base_lock(self):
        """The push thread holds the base lock when the suite ends: the train's ff waits for it, then lands; a
        taker while the train holds the lock waits (times out here)."""
        import threading
        from brickyard.lock import FileLock, LockTimeout, base_lock, base_lock_path
        commit(self.infos[0]['path'], 'f0.txt', '0\n')
        held, done = threading.Event(), []

        def holder():
            with base_lock(self.repo):
                held.set()
                import time
                time.sleep(0.5)
                done.append(True)

        t = threading.Thread(target=holder)
        res = mergequeue.merge_train(self.infos[:1], tests=self.during_suite(lambda: (t.start(), held.wait())))
        t.join()                    # R11189: no deadline
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual(done, [True])
        with base_lock(self.repo):          # the other side: a holder makes a second taker wait
            with self.assertRaises(LockTimeout):
                with FileLock(base_lock_path(self.repo), timeout=0.2):
                    pass

TRAIN_TEMPLATE = Template(MergeTrainTest._build)


class SyncTest(unittest.TestCase):
    """R9012: with sync (Cooperate on) the train fetches and joins the remote into base first, pushes base after.
    A bare repo stands in for GitHub; `other` is a second person's clone pushing to it."""

    @staticmethod
    def _build(t):
        repo = make_repo(os.path.join(t, 'repo'))
        remote = os.path.join(t, 'remote.git')
        git('init', '-q', '--bare', '-b', 'master', remote)
        git('-C', repo, 'remote', 'add', 'origin', remote)
        git('-C', repo, 'push', '-q', 'origin', 'master')        # no tracking config: origin is the fallback
        other = os.path.join(t, 'other')
        git('clone', '-q', remote, other)
        git('-C', other, 'config', 'user.email', 'o@example.invalid')
        git('-C', other, 'config', 'user.name', 'o')
        git('-C', other, 'config', 'core.hooksPath', '/dev/null-hooks')
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': repo}}}, 'w')
        return {'repo': repo, 'remote': remote, 'other': other,
                'info': dict(worktrees.create(cfg, 'abcdef12-3456', 'w'), test=suite_cmd(t))}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        s = SYNC_TEMPLATE.copy(self.tmp.name)
        self.repo, self.remote, self.other, self.info = s['repo'], s['remote'], s['other'], s['info']
        self.wt = self.info['path']

    def tearDown(self):
        self.tmp.cleanup()      # R15513: repo and worktrees are all inside it, no `worktree prune` first

    def theirs(self, name, text):
        commit(self.other, name, text, msg=f'other: {name}')
        git('-C', self.other, 'push', '-q', 'origin', 'master')

    def remote_tip(self):
        return git('-C', self.remote, 'rev-parse', 'master')

    def train(self, sync=True):
        return mergequeue.merge_train([self.info], sync=sync)[0]

    def pusher(self, now=1000.0):
        """R10653: the push thread's pass, run inline with a clock the test moves."""
        from brickyard.daemon import cloudsync
        self.clock = [now]
        p = cloudsync.Pusher(clock=lambda: self.clock[0])
        p.fams[self.tmp.name] = {'repos': [(self.repo, 'master')], 'on': True, 'state': {}, 'events': []}
        return p

    def step(self, p, at=None):
        if at is not None:
            self.clock[0] = at
        p.step(self.tmp.name)
        return p.state(self.tmp.name)[self.repo], p.events(self.tmp.name)

    def master(self):
        return git('-C', self.repo, 'rev-parse', 'master')

    def test_pusher_pulls_a_newer_cloud_and_pushes_several_landings_at_once(self):
        """R10653: cloud only newer -> base fast-forwarded (no train); base newer -> one push of the tip as it is."""
        p = self.pusher()
        self.theirs('c.txt', 'c\n')
        st, ev = self.step(p)
        self.assertEqual((st['status'], [e['status'] for e in ev]), ('same', ['pulled']), ev)
        self.assertEqual(self.master(), self.remote_tip())
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'c.txt')))        # their change, in the checkout
        changes = p.changes
        commit(self.repo, 'd.txt', 'd\n')
        commit(self.wt, 'b.txt', 'b\n')
        self.assertEqual(self.train()['status'], 'merged')
        st, ev = self.step(p, at=1010.0)          # woken (fetch not due): two landings, one push
        self.assertEqual([e.get('push') for e in ev], ['pushed'], ev)
        self.assertEqual(self.remote_tip(), self.master())
        self.assertEqual(st['status'], 'same')
        self.assertEqual(self.step(p, at=1020.0)[1], [])                   # nothing to do: no event, no push
        self.assertGreater(changes, 0)

    def test_diverged_is_left_to_the_train_which_joins_it(self):
        """R10653: both moved -> the pusher only reports it; the train joins the last fetch by a merge commit."""
        p = self.pusher()
        own = commit(self.repo, 'd.txt', 'd\n', msg='a direct commit on master')
        self.theirs('c.txt', 'c\n')
        n0 = p.changes
        st, ev = self.step(p)
        self.assertEqual((st['status'], [e['status'] for e in ev]), ('diverged', ['diverged']), ev)
        self.assertEqual(p.changes, n0 + 1)                                      # the daemon's loop wakes
        self.assertEqual(self.master(), own)                                     # no merge commit made here
        self.assertEqual(self.step(p, at=1010.0)[1], [])                         # said once per remote tip
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual((res['status'], res['sync']['status']), ('merged', 'joined'), res)
        git('-C', self.repo, 'merge-base', '--is-ancestor', own, 'master')     # its sha kept: no rebase of base
        st, ev = self.step(p, at=1020.0)
        self.assertEqual([e.get('push') for e in ev], ['pushed'], ev)
        self.assertEqual(self.remote_tip(), self.master())

    def test_conflicting_join_is_aborted_and_nothing_lands(self):
        """R9104-1: a join conflict stops the whole train."""
        own = commit(self.repo, 'a.txt', 'ours\n')
        self.theirs('a.txt', 'theirs\n')
        self.step(self.pusher())
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual(res['status'], 'requeued', res)
        self.assertEqual((res['sync']['status'], res['sync']['files']), ('conflict', ['a.txt']), res)
        self.assertEqual(self.master(), own)                                     # base untouched
        self.assertEqual(git('-C', self.repo, 'status', '--porcelain'), '')    # no merge left half done

    def test_join_train_failing_suite_leaves_base(self):
        """What comes back from the cloud lands only when the suite passes on the join."""
        own = commit(self.repo, 'd.txt', 'd\n')
        self.theirs('FAIL', 'x\n')
        self.step(self.pusher())
        res = mergequeue.join_train({'repo': self.repo, 'base': 'master', 'branch': 'cloud', 'test': ['x']},
                                    tests=Suite())
        self.assertEqual((res['status'], res['sync']['status']), ('tests_failed', 'join_tests_failed'), res)
        self.assertEqual(self.master(), own)

    def test_push_scan_blocks_new_commits_with_a_forbidden_word_and_pushes_clean_ones(self):
        """R11349: only the commits the remote lacks are scanned (content, path, message, author: words only); a hit pushes nothing
        (push = blocked, hits name commit, file and word); a clean range is pushed as before."""
        git('-C', self.repo, 'pull', '-q', 'origin', 'master')
        commit(self.repo, 'old.txt', 'SecretFam was here\n')
        git('-C', self.repo, 'push', '-q', 'origin', 'master')          # already public: not judged again
        guard = {'forbid': ['secretfam'], 'allow': ['legacy.py'], 'pats': ['C:/Users/someone']}
        p = self.pusher()
        p.fams[self.tmp.name]['guard'] = guard
        self.step(p)
        commit(self.repo, 'ok.txt', 'clean\n')
        commit(self.repo, 'legacy.py', 'secretfam = 1\n')                # an allowed file
        st, ev = self.step(p, at=1010.0)
        self.assertEqual([e.get('push') for e in ev], ['pushed'], ev)
        self.assertEqual(self.remote_tip(), self.master())
        before = self.remote_tip()
        commit(self.repo, 'a.txt', 'path C:/Users/someone/x\n')
        commit(self.repo, 'dir/SECRETFAM.md', 'x\n', msg='add notes for secretFam')
        st, ev = self.step(p, at=1020.0)
        self.assertEqual([e.get('push') for e in ev], ['blocked'], ev)
        hits = ev[0]['hits']
        self.assertEqual(self.remote_tip(), before)                      # nothing went up
        self.assertTrue(any('a.txt: C:/Users/someone' in h for h in hits), hits)
        self.assertTrue(any('路径: secretfam' in h and 'SECRETFAM.md' in h for h in hits), hits)
        self.assertTrue(any('提交说明: secretfam' in h for h in hits), hits)
        self.assertEqual(st['push'], 'blocked')
        self.assertEqual(self.step(p, at=1030.0)[1], [])                 # back-off: not scanned every pass
        git('-C', self.repo, 'reset', '-q', '--hard', before)            # the user rewrites the unpushed commits
        commit(self.repo, 'a.txt', 'clean now\n')
        st, ev = self.step(p, at=1040.0)                                 # base moved: scanned again at once
        self.assertEqual([e.get('push') for e in ev], ['pushed'], ev)
        self.assertEqual(self.remote_tip(), self.master())

    def test_cooperate_enable_and_disable_refuse_a_push_the_scan_stops(self):
        """R11349: the switch pushes too: the same scan, the reason in the switch's message."""
        guard = {'forbid': ['secretfam'], 'pats': []}
        commit(self.repo, 'n.txt', 'secretfam\n')
        res = mergequeue.cooperate_enable(worktrees.git, [(self.repo, 'master')], guard=guard)
        self.assertFalse(res['ok'], res)
        self.assertIn('n.txt: secretfam', res['message'])
        res = mergequeue.cooperate_disable(worktrees.git, [(self.repo, 'master')], guard=guard)[-1]
        self.assertFalse(res['ok'], res)
        self.assertIn('隐私扫描', res['message'])
        self.assertNotEqual(self.remote_tip(), self.master())

    def test_unpushed_scan_judges_a_branch_before_it_lands(self):
        """R12974: the push scan as a test (tests/test_commit_privacy.py): a branch worktree's commits the remote
        lacks are scanned with the plan folder's push_guard.json; a clean one passes, one with a word is named, a
        base with no remote branch is skipped, and the train's suite gets the folder through run_tests' env."""
        plan = os.path.join(self.tmp.name, 'plan')
        write(os.path.join(plan, 'push_guard.json'), '{"forbid": ["secretfam"]}')
        git('-C', self.repo, 'fetch', '-q', 'origin')
        commit(self.wt, 'ok.txt', 'clean\n')
        self.assertEqual(mergequeue.unpushed_scan(worktrees.git, self.wt, plan, 'master'), ([], '', ''))
        commit(self.wt, 'note.txt', 'written by SecretFam\n')
        hits, err, skip = mergequeue.unpushed_scan(worktrees.git, self.wt, plan, 'master')
        self.assertEqual((err, skip), ('', ''))
        self.assertTrue(len(hits) == 1 and 'note.txt: secretfam' in hits[0], hits)
        hits, err, skip = mergequeue.unpushed_scan(worktrees.git, self.wt, plan, 'nosuch')
        self.assertEqual(skip, 'refs/remotes/origin/nosuch not fetched')
        git('-C', self.repo, 'remote', 'remove', 'origin')
        self.assertEqual(mergequeue.unpushed_scan(worktrees.git, self.wt, plan, 'master')[2],
                         'master has no remote branch')
        rc, out = mergequeue.run_tests(
            [sys.executable, '-c', f'import os; print(os.environ["{mergequeue.GUARD_DIR_ENV}"])'], self.tmp.name,
            60, env=mergequeue.guard_env(plan, 'master'))
        self.assertEqual((rc, out.strip()), (0, os.path.abspath(plan)))

    def test_push_guard_file(self):
        """R11349: push_guard.json in the plan folder; none -> empty lists; unreadable -> an error (no push)."""
        self.assertEqual(mergequeue.push_guard(self.tmp.name), {'forbid': [], 'allow': []})
        write(os.path.join(self.tmp.name, 'push_guard.json'), '{"forbid": ["a", ""], "allow": ["f.py"]}')
        self.assertEqual(mergequeue.push_guard(self.tmp.name), {'forbid': ['a'], 'allow': ['f.py']})
        write(os.path.join(self.tmp.name, 'push_guard.json'), '{bad')
        g = mergequeue.push_guard(self.tmp.name)
        self.assertIn('error', g)
        commit(self.repo, 'n.txt', 'x\n')
        s = mergequeue.relate(worktrees.git, {'repo': self.repo, 'base': 'master'})
        out = mergequeue.sync_out(worktrees.git, {'repo': self.repo, 'base': 'master', 'guard': g}, s)
        self.assertEqual(out['push'], 'failed', out)
        self.assertNotEqual(self.remote_tip(), self.master())

    # ---- R9104-1: the switch itself (real bare remote)
    def repos(self):
        return [(self.repo, 'master')]

    def test_enable_overwrites_the_cloud_and_keeps_its_old_tip(self):
        self.theirs('c.txt', 'c\n')
        self.theirs('e.txt', 'e\n')
        old = self.remote_tip()
        own = commit(self.repo, 'd.txt', 'd\n')
        res = mergequeue.cooperate_enable(worktrees.git, self.repos(), stamp='T1')
        self.assertTrue(res['ok'], res)
        self.assertEqual((res['repos'][0]['how'], res['overwritten']), ('overwritten', 2))
        self.assertIn('覆盖了 2 个提交', res['message'])
        self.assertEqual(self.remote_tip(), own)
        self.assertEqual(git('-C', self.repo, 'rev-parse', mergequeue.OVERWRITTEN_REF + 'T1'), old)

SYNC_TEMPLATE = Template(SyncTest._build)


class DaemonMergeQueueTest(Base):
    policy = dict(Base.policy, merge_queue=True)

    def setUp(self):
        super().setUp()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, worktrees={'scripts': {'repo': self.repo, 'test': suite_cmd(self.tmp.name)}},
                          repos={'scripts': [self.repo]})
        self._runner = mergequeue.RUNNER
        mergequeue.RUNNER = mergequeue.SyncRunner()

    def tearDown(self):
        mergequeue.RUNNER = self._runner
        super().tearDown()      # R15513: repo and worktrees are all inside self.tmp, no `worktree prune` first

    def inst(self, i):
        return self.reg().data['instances'][i]

    def started(self):
        """R7216: an instance starts only with an item the daemon claimed for it; it is closed at once, so the
        instance holds what each test gives it (as when it started empty-handed)."""
        first = self.board.post('request', 'scripts', 'user', 'set-up item')['id']
        self.tick()
        a = self.rt.started()[-1]['instance']                              # the newest (R9157: more than one)
        self.assertEqual(self.board.fold()[first].get('instance'), a)
        self.board.done(first, a, 'set up')
        return a, self.inst(a)['worktree']['path']

    def acts(self, n=2):
        out = []
        for _ in range(n):
            out += self.tick()
        return out

    @pytest.mark.always
    def test_commit_only_branch_is_merged_by_the_daemon(self):
        a, wt = self.started()
        self.assertIn('Do not merge', self.rt.started()[0]['brief'])
        tip = commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        acts = self.tick()
        self.assertIn('merge_start', self.kinds(acts))
        self.assertTrue(self.inst(a).get('merging'))                       # no turn for it while merging
        acts = self.tick()
        self.assertIn('merged', self.kinds(acts))
        secs = [e for e in acts if e['action'] == 'merged'][0]['secs']      # R3127: where the time went
        self.assertEqual(sorted(secs), ['ff', 'poll', 'probe', 'quick', 'rebase', 'suite', 'total', 'wait'])
        self.assertEqual(secs['wait'], 0.0)                                 # ready and started in one tick
        # R5396: total is by Tick.wall (fake now + the tick's real run time), so a loaded machine adds a few tenths
        self.assertTrue(60.0 <= secs['total'] < 70.0, secs)
        self.assertNotIn('merging', self.inst(a))
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), tip)
        self.assertEqual(self.inst(a)['merge']['status'], 'merged')
        self.assertNotIn('merge_start', self.kinds(self.acts(2)))          # nothing left to land

    def test_code_run_here_for_a_member_lands_only_while_the_switch_is_on(self):
        """R16744: a card this computer works for alice: its branch merges by itself with "may contribute code" on,
        and stays out of the train once the owner turned it off."""
        from brickyard import members
        members.add(self.fam, 'alice')
        for key in members.SETTINGS:
            members.set_setting(self.fam, 'alice', key, True)
        for on, name in ((True, 'b.txt'), (False, 'c.txt')):
            cid = self.board.post('request', 'scripts', 'user', 'hers', assignee='alice', modify=True,
                                  trigger={'member': 'alice'})['id']
            self.tick()
            a = self.board.fold()[cid]['instance']
            commit(self.inst(a)['worktree']['path'], name, 'x\n')
            self.board.done(cid, a, 'made')
            members.set_setting(self.fam, 'alice', 'can_code', on)
            self.rt.finish(a)
            acts = self.acts(3)
            self.assertEqual('merged' in self.kinds(acts), on, acts)
            self.assertEqual(name in git('-C', self.repo, 'ls-tree', '--name-only', 'master').split(), on)

    @pytest.mark.always
    def test_cooperate_on_pushes_after_the_merge_and_a_join_conflict_asks_once(self):
        """R9012: Cooperate on = the train pulls/pushes (merge_sync logged); off = nothing goes to the remote.
        A join conflict posts ONE request to the user, not one per round."""
        from brickyard import members
        remote = os.path.join(self.tmp.name, 'remote.git')
        git('init', '-q', '--bare', '-b', 'master', remote)
        git('-C', self.repo, 'remote', 'add', 'origin', remote)
        git('-C', self.repo, 'push', '-q', 'origin', 'master')
        a, wt = self.started()
        commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        members.cooperate_op(self.fam, 'enable')
        # R9104-1: tick 1 turns the switch (the merge lock), tick 2 the train, 3 applies it and wakes the push
        # thread (R10653), 4 logs its push
        acts = self.acts(4)
        sw = [e for e in acts if e['action'] == 'cooperate_switch']
        self.assertTrue(sw and sw[0]['ok'], sw)
        self.assertTrue(members.cooperate_brief(self.fam)['enabled'])
        self.assertIn('merged', self.kinds(acts))
        sync = [e for e in acts if e['action'] == 'merge_sync']
        self.assertEqual(sync[0]['status'], 'same', sync)
        pushed = [e for e in acts if e['action'] == 'cloud_sync' and e.get('push') == 'pushed']
        self.assertEqual(len(pushed), 1, [e for e in acts if e['action'] == 'cloud_sync'])
        self.assertEqual(git('-C', remote, 'rev-parse', 'master'), git('-C', self.repo, 'rev-parse', 'master'))
        from brickyard.daemon.core import Tick
        conflict = {'status': 'conflict', 'push': 'skipped', 'remote': 'origin', 'ref': 'refs/heads/master',
                    'files': ['a.txt'], 'remote_sha': 'f' * 40}
        for _ in range(2):
            t = Tick(self.fam, self.rt, now=self.now)
            t.refresh_board()
            t.merge_sync_done(conflict)
            t.save()
        asks = [it for it in self.board.fold().values() if '与 GitHub 上的 master 冲突' in (it.get('title') or '')]
        self.assertEqual(len(asks), 1, asks)
        self.assertIn('a.txt', asks[0]['body'])

    def test_a_blocked_push_asks_the_user_once_per_set_of_hits(self):
        """R11349: push = blocked -> ONE [push] request per repo and hits; the same hits again: none; a push that
        went through forgets it, so the next block asks again."""
        from brickyard.daemon.core import Tick
        blocked = {'status': 'ahead', 'push': 'blocked', 'remote': 'origin', 'ref': 'refs/heads/main',
                   'repo': self.repo, 'hits': ['abc1234 notes.md: secretfam | secretfam here']}

        def feed(*events):
            for e in events:
                t = Tick(self.fam, self.rt, now=self.now)
                t.refresh_board()
                t.merge_sync_done(e, kind='cloud_sync')
                t.save()
            return [it for it in self.board.fold().values() if (it.get('title') or '').startswith('[push]')]
        asks = feed(blocked, dict(blocked, fails=2))
        self.assertEqual(len(asks), 1, asks)
        self.assertEqual(asks[0]['to'], 'user')
        self.assertIn('notes.md: secretfam', asks[0]['body'])
        self.assertIn('origin/main', asks[0]['title'])
        asks = feed(dict(blocked, push='pushed'), blocked)
        self.assertEqual(len(asks), 2, asks)

    @pytest.mark.always
    def test_merged_is_live_the_run_copy_follows_master_inside_the_train(self):
        """R9157: a train that lands the run copy's source branch fast-forwards the run copy (local clone, no
        remote); a run copy with local changes is not moved and the user gets ONE notice."""
        from unittest import mock
        stable = os.path.join(self.tmp.name, 'stable')
        git('clone', '-q', '-b', 'master', self.repo, stable)
        git('-C', stable, 'branch', '-m', 'master', 'main')
        git('-C', stable, 'branch', '-u', 'origin/master', 'main')
        cfg = os.path.join(self.tmp.name, 'config.toml')
        write(cfg, f'[release]\npath = "{stable.replace(os.sep, "/")}"\npython = "{sys.executable.replace(os.sep, "/")}"\n'
                   'remote = "https://example.com/ignored.git"\nbranch = "ignored"\n')
        with mock.patch.dict(os.environ, {'AB_RELEASE': cfg}):
            a, wt = self.started()
            commit(wt, 'b.txt', 'b\n')
            self.rt.finish(a)
            acts = self.acts(2)
            self.assertIn('merged', self.kinds(acts))
            fol = [e for e in acts if e['action'] == 'release_follow']
            self.assertEqual(fol[0]['status'], 'moved', fol)
            self.assertIsNone(fol[0].get('pip'))                             # no pyproject.toml change: no reinstall
            self.assertEqual(git('-C', stable, 'rev-parse', 'HEAD'), git('-C', self.repo, 'rev-parse', 'master'))
            write(os.path.join(stable, 'b.txt'), 'local edit\n')
            for n in range(2):
                b, wt = self.started()
                commit(wt, f'c{n}.txt', 'c\n')
                self.rt.finish(b)
                acts = self.acts(2)
                self.assertIn('merged', self.kinds(acts))
                fol = [e for e in acts if e['action'] == 'release_follow']
                self.assertEqual(fol[0]['status'], 'dirty', fol)
            self.assertNotEqual(git('-C', stable, 'rev-parse', 'HEAD'), git('-C', self.repo, 'rev-parse', 'master'))
        notes = [it for it in self.board.fold().values() if '运行版没跟上' in (it.get('title') or '')]
        self.assertEqual(len(notes), 1, notes)
        self.assertIn('未提交的改动', notes[0]['body'])

    # ---- R9045-2: a member's card branch, pushed to a real bare remote and handed in over memberwork
    @staticmethod
    def _member_build(root):
        """The repo pushed to a bare remote, and alice's clone of it."""
        repo = make_repo(os.path.join(root, 'repo'))
        remote = os.path.join(root, 'remote.git')
        git('init', '-q', '--bare', '-b', 'master', remote)
        git('-C', repo, 'remote', 'add', 'origin', remote)
        git('-C', repo, 'push', '-q', 'origin', 'master')
        clone = os.path.join(root, 'alice')
        git('clone', '-q', remote, clone)
        for k, v in (('user.email', 'a@example.invalid'), ('user.name', 'a'), ('core.hooksPath', '/dev/null-hooks')):
            git('-C', clone, 'config', k, v)
        return {'repo': repo, 'remote': remote, 'clone': clone}

    def member_setup(self):
        from brickyard import members
        # R15513: the template's repo, remote and clone in its place (moved aside: Windows refuses to delete git's
        # read-only objects; self.tmp's cleanup does)
        os.rename(self.repo, self.repo + '-unused')
        s = MEMBER_TEMPLATE.copy(self.tmp.name)
        self.assertEqual(os.path.normcase(s['repo']), os.path.normcase(self.repo))
        self.remote, self.clone = s['remote'], s['clone']
        members.add(self.fam, 'alice')
        members.set_setting(self.fam, 'alice', 'can_code', True)      # R16744
        members.cooperate_op(self.fam, 'enable')
        self.acts(2)
        self.assertTrue(members.cooperate_brief(self.fam)['enabled'])

    def test_member_branch_is_not_taken_once_the_owner_turned_code_off(self):
        """R16744 (R16155-1): handed in while "may contribute code" was on, turned off before the train: the branch
        does not land and the card says why instead of waiting for a merge."""
        from brickyard import members
        self.member_setup()
        master = git('-C', self.repo, 'rev-parse', 'master')
        cid = self.member_card('m.txt', 'from alice\n')
        members.set_setting(self.fam, 'alice', 'can_code', False)
        acts = self.acts(3)
        self.assertNotIn('merge_start', self.kinds(acts))
        self.assertIn('merge_barred', self.kinds(acts))
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), master)
        it = self.board.fold()[cid]
        self.assertEqual((it['state'], it['merge']['state']), ('done', 'dropped'))
        self.assertIn('可贡献代码', it['merge']['reason'])

    def member_card(self, name, text, push=True, sha=None, onto='origin/master', **kw):
        """alice's runner: claim, commit on ab/<id> in her clone, push it, hand the card in. -> card id."""
        from brickyard import memberwork
        cid = self.board.post('request', 'scripts', 'user', f'alice: {name}', assignee='alice', **kw)['id']
        memberwork.claim(self.fam, 'alice', cid, 'r1')
        git('-C', self.clone, 'fetch', '-q', 'origin')
        git('-C', self.clone, 'checkout', '-q', '-B', f'ab/{cid}', onto)
        tip = commit(self.clone, name, text, msg=f'{cid}: {name}')
        if push == 'github':
            git('-C', self.clone, 'push', '-q', 'origin', f'ab/{cid}')
        elif push:
            self.push_to_host(f'ab/{cid}')
        memberwork.done(self.fam, 'alice', {'id': cid, 'instance': 'r1', 'conclusion': 'did it',
                                            'basis': 'none (test)', 'result': 'x', 'branch': f'ab/{cid}',
                                            'commit': sha or tip})
        return cid

    NS = 'refs/namespaces/m-alice/refs/heads/'

    def push_to_host(self, branch, src='HEAD', force=False):
        """R11648-1: where the host's git service (gitserve) puts alice's push of `branch`: her namespace in the
        host repository (the service itself is tested in test_gitserve)."""
        git('-C', self.clone, 'push', '-q', *(['-f'] if force else []), self.repo, f'{src}:{self.NS}{branch}')

    def remote_branches(self):
        """-> alice's branches on the host (her namespace), as refs/heads/..."""
        out = git('-C', self.repo, 'for-each-ref', '--format=%(refname)', self.NS)
        return out.replace('refs/namespaces/m-alice/', '')

    @pytest.mark.always
    def test_member_branch_is_fetched_merged_pushed_and_deleted(self):
        self.member_setup()
        commit(self.clone, 'stray.txt', 'x\n')                     # pushed but never handed in: not taken
        self.push_to_host('ab/R999999')
        git('-C', self.clone, 'push', '-q', 'origin', 'HEAD:refs/heads/ab/R999998')    # GitHub is no way in
        cid = self.member_card('m.txt', 'from alice\n')
        it = self.board.fold()[cid]
        self.assertEqual(it['merge']['state'], 'pending')            # delivered, awaiting merge
        acts = self.acts(2)
        merged = [e for e in acts if e['action'] == 'merged']
        self.assertEqual([e['instance'] for e in merged], [f'member:{cid}'], acts)
        self.assertTrue(merged[0]['branch_deleted'], merged)
        self.assertEqual(git('-C', self.repo, 'show', 'master:m.txt'), 'from alice')
        self.assertEqual(git('-C', self.remote, 'rev-parse', 'master'), git('-C', self.repo, 'rev-parse', 'master'))
        heads = self.remote_branches()
        self.assertNotIn(f'refs/heads/ab/{cid}', heads)
        self.assertIn('refs/heads/ab/R999999', heads)                # left alone in her namespace
        local = git('-C', self.repo, 'for-each-ref', '--format=%(refname)', 'refs/heads/', 'refs/brickyard/')
        self.assertNotIn('R99999', local)                            # never taken
        self.assertNotIn(f'ab/{cid}', local)                         # its worktree, branch and ref are gone
        self.assertFalse(os.path.isdir(mergequeue.delivery_path(self.repo, cid)))
        m = self.board.fold()[cid]['merge']
        self.assertEqual((m['state'], m['landed']), ('merged', git('-C', self.repo, 'rev-parse', 'master')))  # R12135
        self.assertNotIn('merge_start', self.kinds(self.acts(4)))   # nothing left to land

    def test_member_branch_with_another_commit_is_turned_back(self):
        self.member_setup()
        cid = self.member_card('m.txt', 'from alice\n', sha='b' * 40)
        acts = self.acts(2)
        self.assertNotIn('merged', self.kinds(acts))
        it = self.board.fold()[cid]
        self.assertEqual((it['state'], it.get('assignee'), it['merge']['state']), ('open', 'alice', 'dropped'), it)
        self.assertIn('不是交卡时写的', ''.join(n.get('text') or '' for n in it.get('notes') or []) +
                      (it['merge'].get('reason') or ''))
        self.assertIn(f'refs/heads/ab/{cid}', self.remote_branches())    # hers stays
        self.assertNotIn('merge_start', self.kinds(self.acts(4)))        # not tried again until handed in again
        cid = self.member_card('g.txt', 'to github\n', push='github')    # R11648-1: an old runner's push to GitHub
        self.acts(4)
        it = self.board.fold()[cid]
        self.assertEqual((it['state'], it['merge']['state']), ('open', 'dropped'), it)
        self.assertIn('主机上没有你推的分支', it['merge'].get('reason') or '')

    def test_instance_still_working_is_not_merged(self):
        a, wt = self.started()
        ev = self.board.post('request', 'scripts', 'user', 'do it')
        self.board.claim(ev['id'], 'scripts', a)
        commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        self.assertNotIn('merge_start', self.kinds(self.acts(2)))
        self.board.wait(ev['id'], a, ['user'], 'asked')                   # waiting: its work is handed on
        self.assertIn('merge_start', self.kinds(self.acts(1)))

    def cancelled_mid_turn(self):
        """R3292: a is working on a user task (turn in flight, a commit on its branch) when the user cancels it."""
        a, wt = self.started()
        ev = self.board.post('request', 'scripts', 'user', 'do it')
        self.board.claim(ev['id'], 'scripts', a)
        commit(wt, 'b.txt', 'b\n')
        self.board.cancel(ev['id'], 'console', reason='cancelled in the console')
        acts = self.tick()
        return a, wt, ev['id'], acts

    def ask_of(self, a):
        q = self.inst(a)['cancelled']['ask']
        return q, self.board.fold()[q]

    def test_cancel_stops_the_turn_and_holds_the_branch(self):
        a, wt, item, acts = self.cancelled_mid_turn()
        self.assertIn('cancel_stop', self.kinds(acts))
        self.assertIn({'op': 'stop', 'instance': a}, self.rt.calls)          # the turn in flight is ended
        rec = self.inst(a)
        self.assertEqual(rec['state'], 'stopped')
        self.assertFalse(rec['turn']['running'])
        self.assertEqual(rec['cancelled']['items'], [item])
        self.assertTrue(rec['cancelled']['hold'])
        self.assertNotIn('merge_start', self.kinds(self.acts(3)))            # half-done commits never land
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'init')
        self.assertTrue(os.path.isdir(wt))
        q, it = self.ask_of(a)
        self.assertEqual((it['to'], it['state']), ('user', 'open'))
        self.assertIn(wt, it['title'])
        self.assertEqual([o['key'] for o in it['options']], ['discard', 'merge'])

    def patches(self):
        d = os.path.join(self.fam, '_runtime', 'patches')
        return [os.path.join(d, f) for f in os.listdir(d)] if os.path.isdir(d) else []

    def test_cancel_with_only_uncommitted_changes_drops_it(self):
        """R12436 (user's pick in R12459): cancelled mid-work, nothing committed: the worktree goes at once (its
        changes saved as a patch), no discard/merge question."""
        a, wt = self.started()
        ev = self.board.post('request', 'scripts', 'user', 'posted by mistake')
        self.board.claim(ev['id'], 'scripts', a)
        write(os.path.join(wt, 'b.txt'), 'half done\n')
        self.board.cancel(ev['id'], 'console', reason='cancelled in the console')
        self.assertIn('cancel_stop', self.kinds(self.tick()))
        rec = self.inst(a)
        self.assertFalse(os.path.exists(wt))
        self.assertIs(rec['worktree_released'], True)
        self.assertFalse(rec['cancelled']['hold'])
        self.assertNotIn('ask', rec['cancelled'])
        self.assertEqual(git('-C', self.repo, 'branch', '--list', rec['worktree']['branch']), '')
        self.assertEqual(len(self.patches()), 1)

    def test_conflict_posts_one_item(self):
        a, wt = self.started()
        commit(self.repo, 'a.txt', 'master side\n')
        commit(wt, 'a.txt', 'branch side\n')
        self.rt.finish(a)
        acts = self.acts(4)
        self.assertEqual(self.kinds(acts).count('merge_failed'), 1)
        items = [i for i in self.board.fold().values() if i['title'].startswith('[merge]')]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['to'], 'scripts')
        self.assertIn('a.txt', items[0]['title'])
        self.assertEqual(self.inst(a)['merge']['status'], 'conflict')
        commit(wt, 'd.txt', 'd\n')                                          # a new commit: tried again
        # R7216: a fresh instance took the [merge] item and, with it, this worktree (R769); it hands the item in
        fixer = items[0]['id']
        holder = self.board.fold()[fixer].get('instance')
        if holder:
            self.board.done(fixer, holder, 'resolved')
            self.rt.finish(holder)
        self.assertIn('merge_start', self.kinds(self.acts(1)))

    def test_broken_base_posts_one_item_and_branch_waits(self):
        """R8890: master fails the suite by itself: one [merge] item for master (not one per branch, not again
        while it is open), the branch stays queued untouched and lands by itself once master is fixed."""
        commit(self.repo, 'FAIL', 'x\n', msg='breaks the suite on master')
        a, wt = self.started()
        tip = commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        acts = self.acts(4)
        self.assertIn('merge_base_broken', self.kinds(acts))
        self.assertNotIn('merge_failed', self.kinds(acts))
        m = self.inst(a)['merge']
        self.assertEqual(m['status'], 'base_broken')
        items = [i for i in self.board.fold().values() if i['title'].startswith('[merge]')]
        self.assertEqual(len(items), 1)
        self.assertIn('master 本身', items[0]['title'])
        self.assertEqual(m['item'], items[0]['id'])
        self.assertEqual(git('-C', wt, 'rev-parse', 'HEAD'), tip)
        self.assertNotIn('merge_start', self.kinds(self.acts(3)))          # waits while master is as it was
        # the fix lands on master (here by hand): the branch is tried again and lands, no new item
        git('-C', self.repo, 'rm', '-q', 'FAIL')
        git('-C', self.repo, 'commit', '-q', '-m', 'fix master')
        holder = self.board.fold()[items[0]['id']].get('instance')
        if holder:
            self.rt.finish(holder)
        self.assertIn('merged', self.kinds(self.acts(4)))
        self.assertEqual(len([i for i in self.board.fold().values() if i['title'].startswith('[merge]')]), 1)
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'b.txt')))

    @pytest.mark.always
    def test_failed_merge_is_fixed_in_its_own_worktree(self):
        """R769 (merge queue / bors style): the instance that takes the [merge] item gets the failed branch's
        worktree, rebases and resolves there, and the queue lands that one branch: no worktree left behind."""
        import subprocess
        self.write_policy(**self.policy,
                          worktrees={'scripts': {'repo': self.repo, 'test': suite_cmd(self.tmp.name)}},
                          repos={'scripts': [self.repo]})
        a, wt = self.started()
        commit(self.repo, 'a.txt', 'master side\n')
        commit(wt, 'a.txt', 'branch side\n')
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        self.acts(4)
        self.assertEqual(self.inst(a)['state'], 'stopped')
        self.assertEqual(self.inst(a)['merge']['status'], 'conflict')
        item = self.inst(a)['merge']['item']
        self.write_spec('| scripts | long | ai | running | 1 | | |')
        self.acts(1)
        s = self.rt.started()[-1]
        b = s['instance']
        self.assertNotEqual(b, a)
        self.assertEqual(self.inst(b)['worktree']['path'], wt)
        self.assertEqual(self.inst(b)['worktree_from'], a)
        self.assertEqual(self.inst(a)['worktree_to'], b)
        self.assertEqual(self.board.fold()[item]['instance'], b)               # pre-claimed for it
        self.assertIn('rebase --continue', s['brief'])
        self.assertEqual(s['env']['GIT_EDITOR'], 'true')
        self.assertEqual(git('-C', self.repo, 'config', 'rerere.enabled'), 'true')
        self.assertNotEqual(subprocess.run(['git', '-C', wt, 'rebase', 'master'], capture_output=True).returncode, 0)
        write(os.path.join(wt, 'a.txt'), 'master side\nbranch side\n')
        git('-C', wt, 'add', 'a.txt')
        git('-C', wt, '-c', 'core.editor=true', 'rebase', '--continue')
        self.board.done(item, b, 'fixed in place')
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(b, context_pct=20.0)
        self.acts(4)
        self.assertEqual(self.inst(b)['merge']['status'], 'merged')
        self.assertFalse(os.path.exists(wt))
        self.assertIs(self.inst(b)['worktree_released'], True)
        with open(os.path.join(self.repo, 'a.txt'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'master side\nbranch side\n')

    def die(self, inst):
        """Its process is killed mid-turn: no result, and the runtime sees nothing of it running."""
        dead = self.__dict__.setdefault('dead', set())
        dead.add(inst)
        self.rt.health = lambda h: ({'ok': False, 'process': False, 'error': 'resident process gone'}
                                    if h['instance'] in dead else {'ok': True, 'process': True})
        self.rt.turns[inst].update(running=False, tele={'ended': True, 'ok': False,
                                                        'error': 'resident process gone before turn 1 ended'})

    @pytest.mark.always
    def test_a_dead_workers_card_goes_back_and_the_next_one_finishes_it(self):
        """R20016 (R20015=A): the whole way without the user: killed mid-work, back in the queue, a new instance in
        the same worktree with the commit and the uncommitted change, landed once. The third death waits."""
        cid = self.board.post('request', 'scripts', 'user', 'the task')['id']
        self.tick()
        a = self.rt.started()[-1]['instance']
        wt = self.inst(a)['worktree']['path']
        commit(wt, 'half.txt', 'half\n')
        write(os.path.join(wt, 'loose.txt'), 'loose\n')
        self.die(a)
        acts = self.acts(4)
        self.assertIn('stale_given_back', self.kinds(acts))
        self.assertNotIn('merge_start', self.kinds(acts))                  # half-done work never lands by itself
        b = self.board.fold()[cid]['instance']
        self.assertNotEqual(b, a)
        self.assertEqual(self.inst(b)['worktree']['path'], wt)
        self.assertEqual(self.inst(a)['worktree_to'], b)
        self.assertTrue(os.path.isfile(os.path.join(wt, 'loose.txt')))
        self.assertIn(wt.replace('\\', '/'), self.board.fold()[cid]['notes'][-1]['text'])
        self.assertEqual([i['title'] for i in self.board.fold().values() if i['to'] == 'user'], [])
        self.assertNotIn(f'stale:{cid}', self.reg().data['held'])

        self.die(b)
        self.acts(4)
        c = self.board.fold()[cid]['instance']
        self.assertNotIn(c, (a, b))
        self.assertEqual(self.inst(c)['worktree']['path'], wt)
        self.die(c)
        self.acts(4)
        self.assertEqual(self.board.fold()[cid]['instance'], c)            # two came back by themselves: the user now
        held = {k: v['reason'] for k, v in self.reg().data['held'].items() if k.startswith(f'stale:{cid}')}   # stale:R1#3
        self.assertIn('already lost 2', ''.join(held.values()))
        from brickyard.control.reconcile import decide
        decide(self.fam, next(iter(held)), 'approve', by='user', now=self.now)
        self.acts(3)
        d = self.board.fold()[cid]['instance']
        self.assertNotIn(d, (a, b, c))
        self.assertEqual(self.inst(d)['worktree']['path'], wt)
        git('-C', wt, 'add', 'loose.txt')
        git('-C', wt, 'commit', '-q', '-m', 'the rest')
        self.board.done(cid, d, 'made')
        self.rt.finish(d)
        self.assertIn('merged', self.kinds(self.acts(4)))
        files = git('-C', self.repo, 'ls-tree', '--name-only', 'master').split()
        self.assertTrue({'half.txt', 'loose.txt'} <= set(files), files)

    def test_a_worker_not_confirmed_dead_keeps_its_card_for_the_user(self):
        """R20016: the runtime cannot say, or still sees a process of it: the card is held as before (R13913)."""
        for n, now_says in enumerate(({'ok': None, 'process': True}, None)):
            cid = self.board.post('request', 'scripts', 'user', f'task {n}')['id']
            self.tick()
            a = self.board.fold()[cid]['instance']
            self.die(a)
            real, seen = self.rt.health, []

            def health(h, says=now_says, real=real, seen=seen):
                seen.append(1)
                if len(seen) == 1:
                    return real(h)               # as its turn ends: gone
                if says is None:
                    raise OSError('no answer')
                return says
            self.rt.health = health
            self.acts(2)
            self.assertEqual(self.board.fold()[cid]['instance'], a)
            self.assertIn(f'stale:{cid}', self.reg().data['held'])
            self.board.cancel(cid, 'user')

    def lose_merge(self, a, tip0):
        """The daemon restarted itself while a's merge thread ran: `merging` left behind, its process gone."""
        reg = self.reg()
        reg.data['instances'][a]['merging'] = {'pid': None, 't': self.now, 'branch': 'b', 'tip0': tip0}
        reg.save()

    def test_merge_lost_in_a_restart_after_landing_is_finished(self):
        """R532 / R561: merged while the daemon restarted; merge_done never ran. R11095-4: judged by content."""
        a, wt = self.started()
        tip0 = commit(wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', wt, 'rebase', '-q', 'master')                            # what the lost thread had done
        new = git('-C', wt, 'rev-parse', 'HEAD')
        git('-C', self.repo, 'merge', '--ff-only', '-q', new)
        commit(self.repo, 'd.txt', 'd\n')                                  # R12135: master moved on since
        self.rt.finish(a)
        self.lose_merge(a, tip0)
        acts = self.tick()
        self.assertIn('merge_recovered', self.kinds(acts))
        self.assertNotIn('merge_lost', self.kinds(acts))
        self.assertEqual(self.inst(a)['merge']['status'], 'merged')
        self.assertEqual(self.inst(a)['merge']['commit'], new)             # its own commit, not master's tip
        self.assertNotIn('merge_start', self.kinds(self.acts(2)))

MEMBER_TEMPLATE = Template(DaemonMergeQueueTest._member_build)


if __name__ == '__main__':
    unittest.main()
