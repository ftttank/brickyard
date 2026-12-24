"""Merge queue (board R373): the daemon rebases, tests and ff-merges instance branches. Real git on temp repos;
the "full suite" is a tiny script that fails when the worktree has a file named FAIL.

Run: python -m pytest tests/test_mergequeue.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest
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

    def test_nothing_to_merge(self):
        self.assertEqual(mergequeue.merge_branch(self.info)['status'], 'nothing')

    def test_dirty_worktree_is_left_alone(self):
        commit(self.wt, 'b.txt', 'b\n')
        write(os.path.join(self.wt, 'wip.txt'), 'wip\n')
        self.assertEqual(mergequeue.merge_branch(self.info)['status'], 'dirty')

    def test_success_fast_forward(self):
        tip = commit(self.wt, 'b.txt', 'b\n')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merged', res)
        self.assertEqual(self.master(), tip)                 # base had not moved: same sha, nothing rewritten
        self.assertEqual(res['tests']['passed'], 3)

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

    def test_conflict_item_says_fix_in_place(self):
        """R769, R16438: the fix is a rebase in the worktree it is given, which has the failed commits."""
        commit(self.repo, 'a.txt', 'master side\n')
        commit(self.wt, 'a.txt', 'branch side\n')
        res = mergequeue.merge_branch(self.info)
        _, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.info, res)
        self.assertIn('git -C <wt> rebase master', body)
        self.assertIn('rebase --continue', body)

    def test_conflict_item_names_both_sides(self):
        """R1151: the item lists what landed first and what the branch wanted (commits + their items), and asks
        the taker to judge the kind of conflict before resolving; contradicting goals go to the user."""
        commit(self.repo, 'b.txt', 'unrelated\n', msg='R7: other file')
        theirs = commit(self.repo, 'a.txt', 'master side\n', msg='R5: make a say master')
        ours = commit(self.wt, 'a.txt', 'branch side\n', msg='R6: make a say branch')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'conflict', res)
        self.assertEqual([c['sha'] for c in res['theirs']], [theirs])      # R7 did not touch a.txt
        self.assertEqual(res['theirs'][0]['item'], 'R5')
        self.assertEqual([c['sha'] for c in res['ours']], [ours])
        items = {'R5': {'title': 'a 要说 master', 'result': '改成了 master'}, 'R6': {'title': 'a 要说 branch'}}
        _, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.info, res, items=items)
        self.assertIn(theirs[:10], body)
        self.assertIn('R5「a 要说 master」 结果：改成了 master', body)
        self.assertIn('R6「a 要说 branch」（还没有结果）', body)
        self.assertNotIn('R7:', body)
        self.assertIn('先判断是哪一种冲突', body)
        self.assertIn('ab wait <本卡> --on after:<问题卡>', body)      # R14066-1: wait on the card, not bare user
        self.assertNotIn('--on user', body)

    def test_rerere_replays_a_resolution_seen_before(self):
        """R769: a conflict resolved once (rerere on in the repo) no longer stops the queue's rebase."""
        import subprocess
        commit(self.repo, 'a.txt', 'master side\n')
        tip0 = commit(self.wt, 'a.txt', 'branch side\n')
        self.assertTrue(worktrees.enable_rerere(self.repo))
        self.assertNotEqual(subprocess.run(['git', '-C', self.wt, 'rebase', 'master'],
                                           capture_output=True).returncode, 0)
        write(os.path.join(self.wt, 'a.txt'), 'master side\nbranch side\n')
        git('-C', self.wt, 'add', 'a.txt')
        git('-C', self.wt, '-c', 'core.editor=true', 'rebase', '--continue')
        git('-C', self.wt, 'reset', '-q', '--hard', tip0)                 # back on the conflicting commit
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merged', res)
        with open(os.path.join(self.repo, 'a.txt'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'master side\nbranch side\n')

    def test_unknown_conflict_still_aborts_with_rerere(self):
        commit(self.repo, 'a.txt', 'master side\n')
        tip = commit(self.wt, 'a.txt', 'branch side\n')
        worktrees.enable_rerere(self.repo)
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'conflict', res)
        self.assertEqual(git('-C', self.wt, 'rev-parse', 'HEAD'), tip)
        self.assertEqual(git('-C', self.wt, 'status', '--porcelain'), '')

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

    def test_plan_branch_lands_by_update_ref_and_master_stays(self):
        """R16244 (R16179-1): a branch whose base is a plan's branch lands there, checked out nowhere (update-ref);
        master, what is live, does not move; base moved on while the suite ran: requeued, no ref moved."""
        from brickyard import plans
        before = self.master()
        self.assertEqual(plans.ensure_branch(self.repo, 'R9', 'master', run=worktrees.git), 'plan/R9')
        self.assertEqual(plans.ensure_branch(self.repo, 'R9', 'master', run=worktrees.git), 'plan/R9')   # kept
        live = commit(self.repo, 'c.txt', 'c\n')           # master moves on: the plan branch stays where it began
        git('-C', self.wt, 'reset', '-q', '--hard', 'plan/R9')
        info = dict(self.info, base='plan/R9', plan='R9', root='master')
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

    def test_card_merged_when_its_later_commit_rewrote_its_earlier_one(self):
        """R11914: a card's first commit, whose line its own second commit changed again, conflicts with base on
        its own after the card landed rebased; the card still counts merged."""
        one = commit(self.wt, 'b.txt', 'one\n')
        two = commit(self.wt, 'b.txt', 'two\n')
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', self.wt, 'rebase', '-q', 'master')
        git('-C', self.repo, 'merge', '--ff-only', '-q', git('-C', self.wt, 'rev-parse', 'HEAD'))
        self.assertIs(worktrees.content_in(self.repo, 'master', one), False)
        self.assertTrue(mergequeue.card_merged(self.repo, 'master', [one, two]))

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

    def test_content_redone_elsewhere_counts_as_landed(self):
        tip = commit(self.wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', self.repo, 'cherry-pick', tip)                          # the same change, another sha
        self.assertEqual(mergequeue.precheck(self.info)[0], 'nothing')
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)
        self.assertIn('content in', msg)
        self.assertFalse(os.path.exists(self.wt))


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

    def test_config_read_from_pyproject(self):
        regen = mergequeue.regen_config(self.repo)
        self.assertEqual(regen, {'base.txt': [sys.executable, 'gen.py']})
        self.assertEqual(mergequeue.regen_keep(self.repo), set())
        self.assertEqual(mergequeue.regen_config(self.tmp.name), {})          # no pyproject.toml

    def test_this_repo_regenerates_the_brief_baseline(self):
        root = os.path.dirname(HERE)
        regen = mergequeue.regen_config(root)
        cmd = regen['tests/data/brief_baseline.txt']
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[-1], 'tests/test_briefs.py::Baseline')       # R11636: a class of the briefs tests
        self.assertTrue(os.path.isfile(os.path.join(root, cmd[-1].split('::')[0])))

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

    def test_one_landed_before_the_other_rebases_alone(self):
        a, b = self.infos
        self.change(a['path'], 'skill_a.txt', 'skill a, reworded\n')
        self.assertEqual(mergequeue.merge_branch(a)['status'], 'merged')
        self.change(b['path'], 'skill_b.txt', 'skill b, reworded\n')
        res = mergequeue.merge_branch(b)
        self.assertEqual(res['status'], 'merged', res)
        self.assertIn('A: skill a, reworded\nB: skill b, reworded\n', self.master_base())

    def test_another_file_in_conflict_still_goes_back(self):
        a, b = self.infos
        self.change(a['path'], 'skill_a.txt', 'skill a, reworded\n', extra={'a.txt': 'from a\n'})
        self.assertEqual(mergequeue.merge_branch(a)['status'], 'merged')
        self.change(b['path'], 'skill_b.txt', 'skill b, reworded\n', extra={'a.txt': 'from b\n'})
        tip = git('-C', b['path'], 'rev-parse', 'HEAD')
        res = mergequeue.merge_branch(b)
        self.assertEqual(res['status'], 'conflict', res)
        self.assertEqual(sorted(res['files']), ['a.txt', 'base.txt'])
        self.assertEqual(git('-C', b['path'], 'rev-parse', 'HEAD'), tip)
        self.assertEqual(git('-C', b['path'], 'status', '--porcelain'), '')

    def test_generator_that_writes_nothing_goes_back(self):
        a, b = self.infos
        self.change(a['path'], 'skill_a.txt', 'skill a, reworded\n')
        self.assertEqual(mergequeue.merge_branch(a)['status'], 'merged')
        self.change(b['path'], 'skill_b.txt', 'skill b, reworded\n',
                    extra={'pyproject.toml': '[tool.brickyard.regenerate]\n"base.txt" = ["{python}", "-c", "0"]\n'})
        res = mergequeue.merge_branch(b)
        self.assertEqual(res['status'], 'conflict', res)
        self.assertIn('did not write base.txt', res['output'])


REGEN_TEMPLATE = Template(RegenerateTest._build)


class Suite:
    """A fake `tests` function: fails while the worktree has FAIL; FLAKY fails only on the first full run.
    Records every (cmd, cwd) it ran."""

    def __init__(self):
        self.calls = []
        self.flaked = False

    def __call__(self, cmd, cwd, timeout=None):
        self.calls.append((cmd, cwd))
        rerun = any('::' in str(c) for c in cmd)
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
            self.assertEqual(sorted(r['secs']), ['ff', 'quick', 'rebase', 'suite'])     # R13200: quick apart
            self.assertTrue(all(isinstance(v, float) and v >= 0 for v in r['secs'].values()), r['secs'])
        self.assertGreater(res[0]['secs']['rebase'], 0)

    def test_runner_counts_finished_trains(self):
        """R3127: a finished train advances Runner.ended (the run loop's wake-up token) and its results carry
        when it ended; a train whose work is done is handed out even while its thread is still returning."""
        r = mergequeue.Runner()
        self.assertEqual(r.ended, 0)
        r.start('fam', ['i1', 'i2'], [{'branch': 'a'}, {'branch': 'b'}],
                fn=lambda infos: [{'status': 'nothing'} for _ in infos])
        r.jobs['fam']['thread'].join()          # R11189: no deadline
        self.assertEqual(r.ended, 1)
        res = r.poll('fam')
        self.assertEqual([i for i, _ in res], ['i1', 'i2'])
        self.assertTrue(all(x['ended_t'] for _, x in res))
        self.assertIsNone(r.poll('fam'))

        class Alive:
            @staticmethod
            def is_alive():
                return True
        r.jobs['fam'] = {'insts': ['i1'], 'result': [{'status': 'nothing'}], 'thread': Alive(), 'end': None}
        self.assertIsNone(r.poll('fam'))                                         # still working
        r.jobs['fam']['end'] = 5.0
        self.assertEqual(r.poll('fam')[0][1]['ended_t'], 5.0)

    def test_failure_once_is_a_failure_no_rerun(self):
        """R11189: a test failing the full run is not rerun (the tests hold no time limits, a failure is not load):
        the next run is the base probe, then the branch is handed back."""
        commit(self.infos[0]['path'], 'FLAKY', 'x\n')
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'tests_failed', res)
        self.assertEqual(res[0]['failed_names'], ['tests/test_f.py::test_net'])
        on_branch = [c for c in self.suite.calls if c[1] == self.infos[0]['path']]
        self.assertEqual(on_branch, [(['pytest', '-q', '--durations=0'], self.infos[0]['path'])])     # the full run only
        self.assertNotIn('flaky', res[0])

    def test_failure_bisected_by_failed_tests_rest_land_at_once(self):
        """R2219: the bisection runs only the failed tests; the branch after the bad one lands in the same
        train after one more full run without the bad one."""
        tips = [commit(self.infos[0]['path'], 'f0.txt', '0\n'), commit(self.infos[1]['path'], 'FAIL', 'x\n'),
                commit(self.infos[2]['path'], 'f2.txt', '2\n')]
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['merged', 'tests_failed', 'merged'], res)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), res[2]['commit'])
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'f2.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'FAIL')))
        self.assertEqual(res[1]['failed_names'], ['tests/test_x.py::test_y'])
        self.assertEqual(res[1]['stacked_on'], [self.infos[0]['branch']])
        # full runs: the train, then the stack without the bad branch; the rest only the failed test
        self.assertEqual(len(self.suite.full_runs()), 2, self.suite.calls)
        probes = [c for c in self.suite.calls if c not in self.suite.full_runs()]
        self.assertTrue(probes and all(c[0][-1] == 'tests/test_x.py::test_y' for c in probes), probes)
        # probe runs: base, then the bisection's two steps, each once (R11189: no reruns)
        self.assertEqual((res[0]['suite_runs'], res[0]['probe_runs']), (2, 3))
        self.assertEqual(len(probes), 3, probes)
        # not merged: back on its own commits, nothing of the stack left in it
        self.assertEqual(git('-C', self.infos[1]['path'], 'rev-parse', 'HEAD'), tips[1])
        self.assertEqual(res[1]['tip'], tips[1])

    def test_first_branch_failing_the_rest_still_lands(self):
        commit(self.infos[0]['path'], 'FAIL', 'x\n')
        commit(self.infos[1]['path'], 'f1.txt', '1\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['tests_failed', 'merged'], res)
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'f1.txt')))
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'FAIL')))

    def test_branch_conflicting_with_the_bad_one_is_retried_at_once(self):
        """R2219: a branch that clashed with a branch that then failed the suite lands in the same train."""
        commit(self.infos[0]['path'], 'f0.txt', '0\n')
        commit(self.infos[1]['path'], 'a.txt', 'one\n')
        commit(self.infos[1]['path'], 'FAIL', 'x\n')
        commit(self.infos[2]['path'], 'a.txt', 'two\n')
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['merged', 'tests_failed', 'merged'], res)
        with open(os.path.join(self.repo, 'a.txt'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'two\n')

    def test_all_failing_lands_nothing(self):
        before = git('-C', self.repo, 'rev-parse', 'master')
        tips = [commit(i['path'], 'FAIL', f'{n}\n') for n, i in enumerate(self.infos[:2])]
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['tests_failed', 'tests_failed'], res)
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), before)
        self.assertEqual([git('-C', i['path'], 'rev-parse', 'HEAD') for i in self.infos[:2]], tips)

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

    def test_branch_failure_passing_on_base_is_bisected(self):
        """R8890: the base check passes: the branch is handed back as before (tests_failed), the rest land."""
        commit(self.infos[0]['path'], 'f0.txt', '0\n')
        commit(self.infos[1]['path'], 'FAIL', 'x\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['merged', 'tests_failed'], res)
        self.assertIn(mergequeue.base_path(self.repo), [c[1] for c in self.suite.calls])

    def test_new_test_failing_on_branch_is_not_base_broken(self):
        """R14830: a branch adds a test that fails; on base it does not exist (pytest: `ERROR: not found`, nothing
        ran): that is not base failing it, so the branch is bisected and handed back, the rest land."""
        commit(self.infos[0]['path'], 'f0.txt', '0\n')
        commit(self.infos[1]['path'], 'NEWFAIL', 'x\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['merged', 'tests_failed'], res)
        self.assertEqual(res[1]['failed_names'], ['tests/test_x.py::test_new'])

    def test_not_found_on_base_alongside_a_base_failure(self):
        """R14830: base fails test_y, the branch also fails its new test_new (absent on base): asked together,
        pytest runs nothing; test_y is still found to fail on base, test_new is the branch's own."""
        commit(self.repo, 'FAIL', 'x\n', msg='breaks the suite on master')
        commit(self.infos[0]['path'], 'NEWFAIL', 'x\n')
        commit(self.infos[1]['path'], 'f1.txt', '1\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['tests_failed', 'base_broken'], res)
        self.assertEqual(res[0]['failed_names'], ['tests/test_x.py::test_new'])
        self.assertEqual(res[1]['failed_names'], ['tests/test_x.py::test_y'])

    def test_not_found_reads_pytest_output(self):
        """R14830/R14835: a node id pytest reports `not found` (absolute path), and every test of a file it reports
        `file or directory not found` (a test file the branch adds); a test still there is not listed."""
        base = os.path.join(self.repo, 'x-basecheck')
        out = ('no tests ran in 2.60s\nERROR: not found: ' + os.path.join(base, 'tests', 'test_b.py') +
               '::C::test_a\n(no match in any of [<Module test_b.py>])\n\n'
               'ERROR: file or directory not found: tests/test_gone.py\n')
        names = ['tests/test_b.py::C::test_a', 'tests/test_b.py::C::test_kept', 'tests/test_gone.py::test_q']
        self.assertEqual(mergequeue.not_found(out, base, names), [names[0], names[2]])

    def test_base_and_branch_both_broken(self):
        """R8890: base fails test_y, a branch also fails test_z: that branch is bisected and handed back for
        test_z only; the others wait as base_broken (base still fails test_y), nothing lands."""
        commit(self.repo, 'FAIL', 'x\n', msg='breaks the suite on master')
        commit(self.infos[0]['path'], 'f0.txt', '0\n')
        commit(self.infos[1]['path'], 'FAIL2', 'x\n')
        commit(self.infos[2]['path'], 'f2.txt', '2\n')
        res = self.train()
        self.assertEqual([r['status'] for r in res], ['base_broken', 'tests_failed', 'base_broken'], res)
        self.assertEqual(res[1]['failed_names'], ['tests/test_x.py::test_z'])
        self.assertEqual(res[0]['failed_names'], ['tests/test_x.py::test_y'])
        base = mergequeue.base_path(self.repo)
        # test_y is known bad: asked in one probe, run once (R11189)
        self.assertEqual(sum(1 for c in self.suite.calls if c[1] == base), 1)

    def with_tests(self, k):
        """Five test files on master and the first `k` worktrees moved onto it (the quick stage picks from them)."""
        os.makedirs(os.path.join(self.repo, 'tests'), exist_ok=True)
        for t in 'xabcd':
            commit(self.repo, f'tests/test_{t}.py', f'def test_{t}():\n    pass\n')
        for i in self.infos[:k]:
            git('-C', i['path'], 'reset', '-q', '--hard', 'master')

    def test_quick_stage_failure_skips_the_full_suite(self):
        """R9754-3: the stack's changed test file fails in the quick stage: handed back without a full run, the
        failed tests recorded in its worktree for the fixer's precheck; the item says not to run the full suite."""
        from brickyard import precheck
        self.with_tests(1)
        commit(self.infos[0]['path'], 'tests/test_x.py', 'def test_x():\n    pass  # changed\n')
        commit(self.infos[0]['path'], 'FAIL', 'x\n')
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'tests_failed', res)
        self.assertTrue(res[0]['quick'])
        cmds = [c[0] for c in self.suite.calls if c[1] == self.infos[0]['path']]
        self.assertEqual(cmds, [['pytest', '-q', '--durations=0', 'tests/test_x.py']])     # R11189: not rerun
        self.assertNotIn(['pytest', '-q', '--durations=0'], [c[0] for c in self.suite.calls])              # no full suite anywhere
        self.assertEqual((res[0]['suite_runs'], res[0]['quick_runs']), (0, 1))
        self.assertEqual(precheck.merge_failed(self.infos[0]['path']), ['tests/test_x.py::test_y'])
        title, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.infos[0], res[0])
        self.assertIn('快速轮测试没过', title)
        self.assertIn('失败在快速轮里', body)
        self.assertIn('不要跑全量', body)
        self.assertNotIn('已记在这个工作树里', body)       # R17595: not so on a plan's repair card (its tree is gone)

    def test_quick_stage_passing_then_only_the_rest(self):
        """R13200: the quick stage passes: only the test files it did not run follow, not the whole suite."""
        self.with_tests(2)
        commit(self.infos[0]['path'], 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        commit(self.infos[1]['path'], 'f1.txt', '1\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['merged', 'merged'], res)
        rest = ['tests/test_b.py', 'tests/test_c.py', 'tests/test_d.py', 'tests/test_x.py']
        self.assertEqual([c[0] for c in self.suite.calls], [['pytest', '-q', '--durations=0', 'tests/test_a.py'],
                                                            ['pytest', '-q', '--durations=0'] + rest])
        self.assertEqual((res[0]['suite_runs'], res[0]['quick_runs']), (1, 1))
        self.assertEqual(res[0]['tests']['passed'], 6)          # both runs counted (3 + 3 in the fake suite)

    def test_rest_failure_says_so(self):
        """R13200 + R13183-1: the quick stage passes, the rest fails: the card says the failure is in the rest."""
        self.with_tests(1)
        commit(self.infos[0]['path'], 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        commit(self.infos[0]['path'], 'FAIL', 'x\n')

        def tests(cmd, cwd, timeout=None):        # the quick stage (test_a) passes; FAIL fails test_x's file only
            if 'tests/test_a.py' in cmd:
                self.suite.calls.append((cmd, cwd))
                return 0, '1 passed in 0.1s\n'
            return self.suite(cmd, cwd, timeout)
        res = mergequeue.merge_train(self.infos[:1], tests=tests)
        self.assertEqual(res[0]['status'], 'tests_failed', res)
        self.assertEqual((res[0]['part'], res[0]['quick']), ('rest', False))
        title, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.infos[0], res[0])
        self.assertIn('剩余全量测试没过', title)
        self.assertIn('失败在剩余全量里', body)

    def test_what_passed_on_the_same_content_is_not_run_again(self):
        """R13200: a single-card train on an unmoved base tests the content its precheck passed on: neither the
        quick stage nor the rest runs those again; the commit privacy test always runs."""
        from brickyard import precheck
        commit(self.repo, 'tests/test_commit_privacy.py', 'def test_p():\n    pass\n')
        self.with_tests(1)
        p = self.infos[0]['path']
        commit(p, 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        self.assertTrue(precheck.record_run(p, precheck.fingerprint(p), ['tests/test_a.py', 'tests/test_b.py',
                                                                         'tests/test_commit_privacy.py'], []))
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual([c[0] for c in self.suite.calls],          # no quick run: test_a passed on this content
                         [['pytest', '-q', '--durations=0', 'tests/test_c.py', 'tests/test_commit_privacy.py',
                           'tests/test_d.py', 'tests/test_x.py']])
        self.assertEqual((res[0]['suite_runs'], res[0]['quick_runs']), (1, 1))

    CORE = '[tool.brickyard.merge]\ncore = ["src/core.py"]\nlight = ["a.json"]\n'

    def light_repo(self, k=1):
        commit(self.repo, 'pyproject.toml', self.CORE)
        commit(self.repo, 'tests/test_commit_privacy.py', 'def test_p():\n    pass\n')
        commit(self.repo, 'src/core.py', 'x = 1\n')
        commit(self.repo, 'gone.py', 'x = 1\n')
        self.with_tests(k)

    def test_a_small_change_lands_on_the_quick_stage(self):
        """R19224: under half the test files, nothing core: no suite before landing; the privacy test always runs, and
        the result says the full suite is owed on base (actions.jsonl brickyard/d7b2a48d waited 324.9 s for it)."""
        self.light_repo()
        old = head_sha(self.repo)
        commit(self.infos[0]['path'], 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual([c[0] for c in self.suite.calls],
                         [['pytest', '-q', '--durations=0', 'tests/test_a.py', 'tests/test_commit_privacy.py']])
        self.assertEqual((res[0]['suite_runs'], res[0]['full']), (0, None))
        self.assertEqual(res[0]['landed'], {'repo': self.infos[0]['repo'], 'base': 'master', 'from': old,
                                            'light': True})

    def test_what_waits_for_the_full_suite(self):
        """R19224: core, settings, deleted, untested or half the test files wait; judged over the whole stack."""
        self.light_repo(2)
        p = self.infos[0]['path']

        def why(*stack):
            return mergequeue.full_before(self.infos[stack[-1]], mergequeue.selection(self.infos, list(stack)))

        def after(rel, text='x = 2\n'):
            tip = head_sha(p)
            commit(p, rel, text)
            got = why(0)
            git('-C', p, 'reset', '-q', '--hard', tip)
            return got
        self.assertEqual(why(0), 'no tests picked')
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
            return mergequeue.full_before(info, {'gone': [], 'files_changed': [f], 'untested': [], 'big': False,
                                                 'files': ['tests/test_a.py'], 'test_files': ['tests/test_a.py'] * 9})
        core = mergequeue.merge_config(root)['core']
        self.assertTrue(core)
        self.assertEqual([f for f in core if not os.path.isfile(os.path.join(root, f))], [])
        self.assertEqual([why(f) for f in core], ['core ' + f for f in core])
        for f in ('src/brickyard/daemon/core_cloud.py', 'adapters/claude_code/adapter.json'):
            self.assertIsNone(why(f), f)

    def test_a_card_into_a_plans_branch_never_waits_for_the_full_suite(self):
        """R19224: a plan's branch is not live: a core change and one of half the test files land in it on their quick
        stage; the plan into base waits once, and what passed on the same content is not run again there."""
        from brickyard import precheck
        self.light_repo()
        git('-C', self.repo, 'branch', 'plan/R1', 'master')
        info = dict(self.infos[0], base='plan/R1')
        p = info['path']
        commit(p, 'src/core.py', 'x = 2\n')
        for t in 'abcd':
            commit(p, f'tests/test_{t}.py', f'def test_{t}():\n    pass  # changed\n')
        res = mergequeue.merge_train([info], tests=self.suite)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual([c[0] for c in self.suite.calls], [['pytest', '-q', '--durations=0'] + [
            f'tests/test_{t}.py' for t in ('a', 'b', 'c', 'd', 'commit_privacy')]])
        self.assertNotIn('landed', res[0])
        precheck.record_run(p, precheck.fingerprint(p), [f'tests/test_{t}.py' for t in 'abcd'], [])
        self.suite.calls.clear()
        other = os.path.join(self.tmp.name, 'plan-tree')
        git('-C', self.repo, 'worktree', 'add', '-q', other, 'plan/R1')
        res = mergequeue.merge_train([dict(info, branch='plan/R1', base='master', path=other)], tests=self.suite)
        self.assertEqual((res[0]['status'], res[0]['full']), ('merged', 'core src/core.py'), res)
        self.assertEqual([c[0] for c in self.suite.calls],
                         [['pytest', '-q', '--durations=0', 'tests/test_commit_privacy.py', 'tests/test_x.py']])
        self.assertFalse(res[0]['landed']['light'])

    def test_after_suite_runs_what_did_not_pass_on_base_in_parts(self):
        """R19224: after landing: every test file not passed on this content, in parts; a failure names its tests."""
        from brickyard import precheck
        self.light_repo()
        precheck.record_run(self.repo, precheck.fingerprint(self.repo), ['tests/test_a.py'], [])
        info = {'repo': self.repo, 'base': 'master', 'sha': head_sha(self.repo), 'test': ['pytest', '-q']}
        with mock.patch.object(mergequeue, 'AFTER_GAP', 0), mock.patch.object(mergequeue, 'AFTER_PARTS', 2):
            r = mergequeue.after_suite(info, tests=self.suite)
            self.assertEqual((r['status'], r['ran'], r['base_sha']), ('ok', 5, info['sha']), r)
            ran = [c[0][2:] for c in self.suite.calls]
            self.assertEqual((len(ran), sorted(sum(ran, []))), (2, sorted(
                f'tests/test_{t}.py' for t in ('b', 'c', 'd', 'x', 'commit_privacy'))))
            r = mergequeue.after_suite(dict(info, sha=commit(self.repo, 'FAIL', 'x\n')), tests=self.suite)
        self.assertEqual((r['status'], r['failed_names']), ('failed', ['tests/test_x.py::test_y']), r)
        self.assertFalse(os.path.exists(self.repo + '-aftercheck'))

    def test_after_runner_does_not_hold_the_process_and_wakes_a_tick(self):
        """R19224: a daemon thread (a restart does not wait for the after-landing suite); its end changes what wakes a
        tick, and a failing part's output is kept beside the train's files."""
        fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(mergequeue.runtime_dir(fam))
        commit(self.repo, 'FAIL', 'x\n')
        self.with_tests(1)
        info = {'repo': self.repo, 'base': 'master', 'sha': head_sha(self.repo), 'test': ['pytest', '-q']}
        runner = mergequeue.AfterRunner()
        with mock.patch.object(mergequeue, 'AFTER', runner), mock.patch.object(mergequeue, 'AFTER_GAP', 0):
            before = mergequeue.ended()
            runner.start(fam, ['k'], [info], lambda i: [mergequeue.after_suite(i[0], tests=self.suite)])
            thread = runner.jobs[fam]['thread']
            self.assertTrue(thread.daemon)
            thread.join()
            self.assertEqual(mergequeue.ended(), before + 1)
            (key, r), = runner.poll(fam)
        self.assertEqual((key, r['status']), ('k', 'failed'), r)
        self.assertTrue(os.path.isfile(r['output_file']))
        self.assertIsNone(mergequeue.read_train(fam))                    # not shown as a running train

    def test_a_changed_content_runs_everything_again(self):
        """R13200: a record of another content (the code moved on) skips nothing."""
        from brickyard import precheck
        self.with_tests(1)
        p = self.infos[0]['path']
        self.assertTrue(precheck.record_run(p, precheck.fingerprint(p), ['tests/test_a.py', 'tests/test_b.py'], []))
        commit(p, 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual([c[0] for c in self.suite.calls],
                         [['pytest', '-q', '--durations=0', 'tests/test_a.py'],
                          ['pytest', '-q', '--durations=0', 'tests/test_b.py', 'tests/test_c.py', 'tests/test_d.py',
                           'tests/test_x.py']])

    def test_failure_text_keeps_the_failure_not_the_timing_table(self):
        """R13183-1 (board.jsonl:4128): the card got the output's last 3000 characters, pytest's timing table and
        a cut FAILED line; now the FAILURES section and the short summary, the table left out."""
        fail = ('______ test_push ______\n    def test_push():\n>       assert rc == 0, out\n'
                'E       AssertionError: 503 busy\n')
        out = ('..F..\n' + '=' * 20 + ' FAILURES ' + '=' * 20 + '\n' + fail
               + '=' * 20 + ' slowest durations ' + '=' * 20 + '\n'
               + ''.join(f'{i}.00s call     tests/test_t.py::test_{i}\n' for i in range(400))
               + '=' * 10 + ' short test summary info ' + '=' * 10 + '\n'
               + 'FAILED tests/test_gitserve.py::GitServeTest::test_push - AssertionError: 5...\n'
               + '1 failed, 4 passed in 9.0s\n')
        self.assertNotIn('AssertionError: 503 busy', out[-mergequeue.OUTPUT_TAIL:])      # what the old tail lost
        text = mergequeue.failure_text(out)
        self.assertIn('AssertionError: 503 busy', text)
        self.assertIn('FAILED tests/test_gitserve.py', text)
        self.assertIn('1 failed, 4 passed', text)
        self.assertNotIn('call     tests/test_t.py', text)
        self.assertIn('boom', mergequeue.failure_text('no pytest here\nboom\n'))
        big = mergequeue.failure_text('=== FAILURES ===\n' + 'x' * 20000, limit=1000)
        self.assertLess(len(big), 1100)
        self.assertIn('中间略', big)

    def test_quick_targets_add_last_failures_and_skip_a_big_selection(self):
        from brickyard import precheck
        self.with_tests(2)
        commit(self.infos[1]['path'], 'tests/test_a.py', 'def test_a():\n    pass  # changed\n')
        precheck.record_merge_failed(self.infos[0]['path'], ['tests/test_b.py::test_b'])
        self.assertEqual(mergequeue.quick_targets(self.infos, [0, 1]), ['tests/test_a.py', 'tests/test_b.py'])
        commit(self.infos[1]['path'], 'tests/test_c.py', 'def test_c():\n    pass  # changed\n')
        commit(self.infos[1]['path'], 'tests/test_d.py', 'def test_d():\n    pass  # changed\n')
        self.assertEqual(mergequeue.quick_targets(self.infos, [1]), [])                  # 3 of 5 files: just the suite
        self.assertEqual(mergequeue.quick_targets(self.infos, [2]), [])                  # nothing picked

    def test_a_big_selection_the_precheck_passed_whole_is_not_run_again(self):
        """R15465-2: no quick stage for a big selection, but the instance's precheck ran every test file on this
        content (precheck.pytest_targets): the suite runs only the commit privacy test, not the whole suite again."""
        from brickyard import precheck
        commit(self.repo, 'tests/test_commit_privacy.py', 'def test_p():\n    pass\n')
        self.with_tests(1)
        p = self.infos[0]['path']
        for t in 'abc':
            commit(p, f'tests/test_{t}.py', f'def test_{t}():\n    pass  # changed\n')
        self.assertEqual(mergequeue.quick_targets(self.infos, [0]), [])                   # 3 of 6: no quick stage
        every = ['tests/test_' + t + '.py' for t in ('a', 'b', 'c', 'commit_privacy', 'd', 'x')]
        self.assertTrue(precheck.record_run(p, precheck.fingerprint(p), every, []))
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual([c[0] for c in self.suite.calls],
                         [['pytest', '-q', '--durations=0', 'tests/test_commit_privacy.py']])
        self.assertEqual((res[0]['suite_runs'], res[0]['quick_runs']), (1, 0))

    def during_suite(self, fn):
        """The suite runs `fn` once, at its first full run (a commit straight on base while the train tests)."""
        inner = self.suite

        def tests(cmd, cwd, timeout=None):
            if not inner.calls:
                fn()
            return inner(cmd, cwd, timeout)
        return tests

    def refuse_ff(self):
        def run(args, **kw):
            if 'merge' in args and '--ff-only' in args:
                return 1, 'refused (test)'
            return worktrees.git(args, **kw)
        return run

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

    def test_knowledge_commit_command_takes_the_knowledge_repos_lock(self):
        """`ab plan knowledge commit`: commits the named files in the knowledge repository (R11095-1, its own git);
        while its base lock is held it commits nothing and says to run it again. A plan folder takes no lock."""
        from unittest import mock
        from brickyard import plan, knowledge
        from brickyard.lock import base_lock
        kh = os.path.join(self.tmp.name, 'plan', '.brickyard')
        os.makedirs(os.path.join(kh, 'knowledge'))
        git('init', '-q', '-b', 'master', kh)
        write(os.path.join(kh, 'knowledge', 'k.md'), 'k\n')
        git('-C', kh, 'add', 'knowledge/k.md')
        with mock.patch.object(knowledge, 'home', return_value=kh):
            with base_lock(kh):
                self.assertEqual(plan.knowledge_commit('/plan', ['knowledge/k.md'], 'R1: k', timeout=0.2), 1)
            self.assertEqual(plan.knowledge_commit('/plan', [os.path.join(kh, 'knowledge', 'k.md')], 'R1: k'), 0)
            self.assertEqual(plan.knowledge_commit('/plan', ['../x.txt'], 'R1: k'), 2)
        self.assertEqual(git('-C', kh, 'log', '-1', '--format=%s'), 'R1: k')
        self.assertEqual(git('-C', kh, 'show', '--name-only', '--format=', 'master'), 'knowledge/k.md')
        self.assertEqual(str(type(knowledge.commit_lock(self.tmp.name)).__name__), 'nullcontext')

    def test_conflict_inside_train_is_requeued(self):
        commit(self.infos[0]['path'], 'a.txt', 'zero\n')
        commit(self.infos[1]['path'], 'a.txt', 'one\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['merged', 'requeued'], res)
        self.assertEqual(len(self.suite.calls), 1)

    def test_durations_recorded_for_reflect(self):
        # R11500: the full suite runs with pytest's --durations=0; a passing run's timings are kept per test file
        self.assertEqual(mergequeue.with_durations(['py', '-m', 'pytest', '-q']), ['py', '-m', 'pytest', '-q', '--durations=0'])
        self.assertEqual(mergequeue.with_durations('pytest -q --durations=5'), 'pytest -q --durations=5')
        self.assertEqual(mergequeue.with_durations('make test'), 'make test')
        out = ('============ slowest durations ============\n'
               '3.10s call     tests/test_b.py::test_slow\n'
               '0.50s setup    tests/test_a.py::T::test_x\n'
               '1.00s call     tests/test_a.py::T::test_x\n'
               '0.40s call     tests/test_a.py::test_y\n'
               '(12 durations < 0.005s hidden.  Use -vv to show these durations.)\n'
               '5 passed in 4.10s\n')
        d = mergequeue.durations(out)
        self.assertEqual(d['files'], [['tests/test_b.py', 3.1, 1], ['tests/test_a.py', 1.9, 2]])
        self.assertEqual(d['tests'][:2], [['tests/test_b.py::test_slow', 3.1], ['tests/test_a.py::T::test_x', 1.5]])
        self.assertIsNone(mergequeue.durations('3 passed in 0.10s'))
        with tempfile.TemporaryDirectory() as td:
            mergequeue.save_durations(d, 'wt')          # no train in this thread: nothing written
            mergequeue._STAGE.rec = {'path': os.path.join(td, mergequeue.TRAIN_FILE)}
            try:
                mergequeue.save_durations(d, 'wt')
            finally:
                mergequeue._STAGE.rec = None
            import json
            with open(os.path.join(td, mergequeue.DURATIONS_FILE), encoding='utf-8') as fh:
                self.assertEqual(json.load(fh)['files'][0], ['tests/test_b.py', 3.1, 1])

    def test_rerun_cmd_and_low_priority(self):
        self.assertEqual(mergequeue.rerun_cmd(['py', '-m', 'pytest'], ['a.py::t']), ['py', '-m', 'pytest', 'a.py::t'])
        s = mergequeue.rerun_cmd('pytest -q', ['a.py::t[1]', 'b.py::u'])
        self.assertTrue(s.startswith('pytest -q ') and 'a.py::t[1]' in s and s.endswith('b.py::u'), s)
        # R2221: reruns run serially, whatever parallelism the full run had
        par = mergequeue.default_test_cmd(xdist=True)
        self.assertEqual(par[-4:], ['-n', 'auto', '--dist', 'loadgroup'])
        self.assertEqual(mergequeue.rerun_cmd(par, ['a.py::t']), mergequeue.default_test_cmd(xdist=False) + ['a.py::t'])
        self.assertEqual(mergequeue.serial_cmd(['py', '-n4', '--dist=load', '-q']), ['py', '-q'])
        self.assertTrue(mergequeue.rerun_cmd('pytest -q -n auto', ['a.py::t']).startswith('pytest -q -n auto -n 0 '))
        self.assertEqual(mergequeue.rerun_cmd('pytest -q --name x', ['a']), 'pytest -q --name x a')
        self.assertNotIn('-n', mergequeue.default_test_cmd(xdist=False))
        from brickyard import winproc
        if os.name == 'nt':
            self.assertTrue(winproc.quiet_kw(low_priority=True)['creationflags'] & winproc.BELOW_NORMAL_PRIORITY)
            self.assertFalse(winproc.quiet_kw()['creationflags'] & winproc.BELOW_NORMAL_PRIORITY)
        else:
            self.assertIn('preexec_fn', winproc.quiet_kw(low_priority=True))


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

    def test_train_does_not_go_online(self):
        """R10653: the train neither fetches nor pushes; it lands on the last fetch's view (the clone's: same)."""
        seen = git('-C', self.repo, 'rev-parse', 'refs/remotes/origin/master')
        self.theirs('c.txt', 'c\n')
        before = self.remote_tip()
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual((res['status'], res['sync']['status'], res['sync']['remote_sha']), ('merged', 'same', seen), res)
        self.assertNotIn('push', res['sync'])
        self.assertEqual(self.remote_tip(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'c.txt')))

    def test_train_adds_the_days_changelog_section(self):
        """R13301: Cooperate on, the train lands one `changelog:` commit a day on top of the stack; without sync none."""
        from brickyard import publish as pub
        commit(self.repo, 'CHANGELOG.md', f'# C\n{pub.changelog_mark()}\n\n### 2000-01-01 (old)\n- x\n')
        tip = commit(self.wt, 'b.txt', 'b\n', msg='R5: b says b')
        res = self.train()
        self.assertEqual(res['status'], 'merged', res)
        self.assertTrue(git('-C', self.repo, 'log', '-1', '--format=%s', 'master').startswith(pub.CHANGELOG_SUBJECT))
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master^'), res['commit'])
        self.assertNotEqual(res['commit'], tip)           # rebased onto the CHANGELOG commit
        self.assertIn('- b says b (`', pub.git(self.repo, 'show', 'master:CHANGELOG.md')[1])     # utf-8 (the arrow)
        self.assertEqual(git('-C', self.repo, 'status', '--porcelain'), '')
        commit(self.wt, 'c.txt', 'c\n', msg='R6: c')
        res = self.train()
        self.assertEqual(self.master(), res['commit'])    # the same day: no second section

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

    def test_knowledge_repo_syncs_with_cooperate_off_and_merges_both_sides_itself(self):
        """R11095-1: a knowledge repository is synced whatever the switch says; both moved -> a merge commit made by
        the push thread (no suite, no train), then pushed; a conflict is aborted and tried again only after a move."""
        from brickyard.daemon import cloudsync
        self.clock = [1000.0]
        p = cloudsync.InlinePusher(clock=lambda: self.clock[0])
        p.update(self.tmp.name, [(self.repo, 'master')], False, knowledge=[(self.repo, 'master')])
        own = commit(self.repo, 'd.md', 'd\n', msg='knowledge: d')
        self.theirs('c.md', 'c\n')
        st, ev = self.step(p, at=1400.0)                                         # fetch due again
        self.assertEqual([(e['status'], e.get('push'), e.get('knowledge')) for e in ev],
                         [('joined', None, True), ('ahead', 'pushed', True)], ev)
        self.assertEqual(self.remote_tip(), self.master())
        git('-C', self.repo, 'merge-base', '--is-ancestor', own, 'master')
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'c.md')))
        mine = commit(self.repo, 'a.txt', 'ours\n')
        git('-C', self.other, 'pull', '-q', '--ff-only')
        self.theirs('a.txt', 'theirs\n')
        st, ev = self.step(p, at=1800.0)
        self.assertEqual([(e['status'], e.get('files')) for e in ev], [('conflict', ['a.txt'])], ev)
        self.assertEqual(self.master(), mine)
        self.assertEqual(git('-C', self.repo, 'status', '--porcelain'), '')
        self.assertEqual(self.step(p, at=1810.0)[1], [])                         # same pair: not tried again
        p.update(self.tmp.name, [], False)                                       # no knowledge repo, switch off
        self.assertIsNone(p.step(self.tmp.name))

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

    def test_join_train_without_branches_tests_then_lands(self):
        """R10653: diverged with no branch: the join is made beside the repo, the suite runs on it, then base ff."""
        own = commit(self.repo, 'd.txt', 'd\n')
        self.theirs('c.txt', 'c\n')
        self.step(self.pusher())
        info = {'repo': self.repo, 'base': 'master', 'branch': 'cloud', 'test': ['x']}
        suite = Suite()
        res = mergequeue.join_train(info, tests=suite)
        self.assertEqual((res['status'], res['sync']['status']), ('merged', 'joined'), res)
        self.assertEqual(len(suite.full_runs()), 1)
        self.assertEqual(self.master(), res['commit'])
        git('-C', self.repo, 'merge-base', '--is-ancestor', own, 'master')
        self.assertFalse(os.path.exists(self.repo + '-cloudjoin'))
        self.assertEqual(mergequeue.join_train(info, tests=suite)['status'], 'nothing')   # settled: no second run

    def test_join_train_failing_suite_leaves_base(self):
        own = commit(self.repo, 'd.txt', 'd\n')
        self.theirs('FAIL', 'x\n')
        self.step(self.pusher())
        res = mergequeue.join_train({'repo': self.repo, 'base': 'master', 'branch': 'cloud', 'test': ['x']},
                                    tests=Suite())
        self.assertEqual((res['status'], res['sync']['status']), ('tests_failed', 'join_tests_failed'), res)
        self.assertEqual(res['sync']['failed_names'], ['tests/test_x.py::test_y'])
        self.assertEqual(self.master(), own)

    def test_off_means_no_fetch_no_push(self):
        self.theirs('c.txt', 'c\n')
        before = self.remote_tip()
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train(sync=False)
        self.assertEqual(res['status'], 'merged', res)
        self.assertNotIn('sync', res)
        p = self.pusher()
        p.fams[self.tmp.name]['on'] = False
        self.assertIsNone(p.step(self.tmp.name))
        self.assertEqual(self.remote_tip(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'c.txt')))

    def test_failed_push_backs_off_and_a_rejected_one_fetches_first(self):
        """R10653: a failed push is retried after 1, 2, 4 ... minutes (at most 30); offline the train lands locally."""
        from brickyard.daemon import cloudsync
        self.assertEqual([cloudsync.backoff(n) for n in (1, 2, 3, 6, 7, 20)], [60, 120, 240, 1800, 1800, 1800])
        p = self.pusher()
        self.step(p)                                                            # one good fetch
        git('-C', self.repo, 'remote', 'set-url', '--push', 'origin', os.path.join(self.tmp.name, 'gone.git'))
        commit(self.wt, 'b.txt', 'b\n')
        self.assertEqual(self.train()['status'], 'merged')
        st, ev = self.step(p, at=1001.0)
        self.assertEqual((ev[0]['push'], st['fails'], st['next_push']), ('failed', 1, 1061.0), ev)
        self.assertEqual(self.step(p, at=1030.0)[1], [])                        # not before its time
        st, ev = self.step(p, at=1061.0)
        self.assertEqual((ev[0]['push'], st['fails'], st['next_push']), ('failed', 2, 1181.0), ev)
        git('-C', self.repo, 'remote', 'set-url', '--push', 'origin', self.remote)
        self.theirs('c.txt', 'c\n')                                             # someone pushed meanwhile
        st, ev = self.step(p, at=1181.0)
        self.assertEqual((ev[0]['push'], st['next_pull']), ('rejected', 1181.0), ev)
        st, ev = self.step(p, at=1182.0)                                        # fetched: both moved, for the train
        self.assertEqual(st['status'], 'diverged', ev)

    def test_no_remote_holds_the_train_until_it_is_back(self):
        """R9104-1: no_upstream: base not moved, the branch requeued; origin back, it lands."""
        base0 = self.master()
        commit(self.wt, 'b.txt', 'b\n')
        git('-C', self.repo, 'remote', 'remove', 'origin')
        self.assertEqual(mergequeue.sync_in(worktrees.git, self.info), {'status': 'no_upstream'})
        self.assertEqual(self.train()['status'], 'requeued')
        self.assertEqual(self.master(), base0)
        git('-C', self.repo, 'remote', 'add', 'origin', self.remote)
        self.assertEqual(self.train()['status'], 'merged')

    # ---- R9104-1: the switch itself (real bare remote)
    def repos(self):
        return [(self.repo, 'master')]

    def test_enable_refused_without_repo_or_origin(self):
        res = mergequeue.cooperate_enable(worktrees.git, [])
        self.assertFalse(res['ok'])
        self.assertIn('没有代码仓库', res['message'])
        git('-C', self.repo, 'remote', 'remove', 'origin')
        res = mergequeue.cooperate_enable(worktrees.git, self.repos())
        self.assertFalse(res['ok'])
        self.assertIn(self.repo, res['message'])
        self.assertIn('gh repo create', res['message'])

    def test_enable_when_the_cloud_is_behind_is_a_plain_push(self):
        own = commit(self.repo, 'd.txt', 'd\n')
        res = mergequeue.cooperate_enable(worktrees.git, self.repos())
        self.assertTrue(res['ok'], res)
        self.assertEqual((res['repos'][0]['how'], res['overwritten']), ('pushed', 0))
        self.assertEqual(self.remote_tip(), own)
        self.assertEqual(git('-C', self.repo, 'for-each-ref', mergequeue.OVERWRITTEN_REF), '')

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

    def test_enable_refused_when_the_push_fails(self):
        git('-C', self.repo, 'remote', 'set-url', 'origin', os.path.join(self.tmp.name, 'gone.git'))
        res = mergequeue.cooperate_enable(worktrees.git, self.repos())
        self.assertFalse(res['ok'])
        self.assertIn('没开启', res['message'])

    def test_disable_lands_cards_pushes_unpushed_and_ends_in_step(self):
        own = commit(self.repo, 'd.txt', 'd\n')            # a direct commit not pushed yet
        self.theirs('c.txt', 'c\n')
        commit(self.wt, 'b.txt', 'b\n')                    # a delivered card
        out = mergequeue.cooperate_disable(worktrees.git, self.repos(), [self.info],
                                           lambda infos: mergequeue.merge_train(infos, sync=True))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]['status'], 'merged', out[0])
        self.assertTrue(out[1]['ok'], out[1])
        master = git('-C', self.repo, 'rev-parse', 'master')
        self.assertEqual(self.remote_tip(), master)
        git('-C', self.repo, 'merge-base', '--is-ancestor', own, 'master')          # nothing local lost
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'c.txt')))

    def test_disable_refused_offline(self):
        commit(self.repo, 'd.txt', 'd\n')
        git('-C', self.repo, 'remote', 'set-url', 'origin', os.path.join(self.tmp.name, 'gone.git'))
        out = mergequeue.cooperate_disable(worktrees.git, self.repos())
        self.assertFalse(out[-1]['ok'])
        self.assertIn('没关闭', out[-1]['message'])


SYNC_TEMPLATE = Template(SyncTest._build)


class MergeSecsClockTest(unittest.TestCase):
    """R3342: poll/total by the real clock (Tick.wall), not the tick's start: a 26 s tick made poll 0 and total short."""

    def test_poll_and_total_use_wall_time(self):
        from types import SimpleNamespace
        from brickyard.daemon import core
        me = SimpleNamespace(now=1000.0, wall=lambda: 1026.0)
        secs = core.Tick.merge_secs(me, {'turn': {'ended_t': 900.0}}, {'t': 950.0},
                                    {'ended_t': 1010.0, 'secs': {'suite': 55.0}})
        self.assertEqual(secs, {'suite': 55.0, 'wait': 50.0, 'poll': 16.0, 'total': 76.0})

    def test_slowest_names_the_biggest_steps(self):
        from brickyard.daemon import core
        self.assertEqual(core.slowest({'merges': 0.2, 'reconcile_end': 31.04, 'observe': 1.5, 'x': 0.01}, 2),
                         'reconcile_end 31.0s, observe 1.5s')
        # R16336: a step with long parts is followed by them
        self.assertEqual(core.slowest({'gate_waits': 3.0, 'board': 1.0}, parts={'gate_waits': 'settle 2.1s'}),
                         'gate_waits 3.0s [settle 2.1s], board 1.0s')

    def test_a_long_step_names_its_parts(self):
        """R16336: parts of PART_SHOW s go to the slow-tick line, a step of PART_LOG s logs all its parts."""
        from types import SimpleNamespace
        from brickyard.daemon import core_lib
        clock, logged = [100.0], []

        def spend(s):
            clock[0] += s
            return s
        me = SimpleNamespace(part_text={}, log=lambda what, **kw: logged.append((what, kw)))
        with mock.patch.object(core_lib, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            parts = core_lib.Parts()
            settle = parts.wrap('settle', spend)
            self.assertEqual(settle(1.5), 1.5)
            settle(0.6)                                        # the same part adds up
            with self.assertRaises(ValueError), parts.part('families'):
                spend(0.2)
                raise ValueError                               # a part that fails is timed too
            core_lib.note_parts(me, 'gate_waits', parts)
            short = core_lib.Parts()
            short.wrap('settle', spend)(0.3)
            core_lib.note_parts(me, 'orphan_replies', short)   # short: neither shown nor logged
            board = SimpleNamespace(spent={'calls': 4, 'queue': 1.0})
            asked = core_lib.Parts(board)                      # R16669: what its board service calls cost since
            board.spent = {'calls': 7, 'queue': 1.0, 'parse': 0.25}
            asked.wrap('settle', spend)(1.0)
            core_lib.note_parts(me, 'orphan_replies', asked)
        self.assertEqual(logged.pop()[1]['svc'], {'calls': 3, 'parse': 0.25})
        self.assertEqual(me.part_text, {'gate_waits': 'settle 2.1s', 'orphan_replies': 'settle 1.0s'})
        self.assertEqual(logged, [('gate_waits_parts', {'reason': '2.3s: settle 2.1s, families 0.2s',
                                                        'parts': {'settle': 2.1, 'families': 0.2}})])


class TestQueueTest(unittest.TestCase):
    """R15512: one pytest run on the machine at a time (mergequeue.test_turn in run_tests): the train's suite and
    every precheck wait for the run before them; a run's own children and a non-pytest command do not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from brickyard.lock import TEST_LOCK_ENV
        env = mock.patch.dict(os.environ, {'BRICKYARD_TEST_LOCK_FILE': os.path.join(self.tmp.name, 't.lock')})
        env.start()
        self.addCleanup(env.stop)
        for k in ('PYTEST_CURRENT_TEST', TEST_LOCK_ENV):    # as the daemon and `ab done` run it, not in a test
            os.environ.pop(k, None)
        # 'pytest' in the command makes it a test run; it prints whether its children see the turn as held
        self.cmd = [sys.executable, '-c', 'import os; print("held", os.environ.get("BRICKYARD_TEST_LOCK"))  # pytest']

    def test_a_run_waits_for_the_one_holding_the_turn(self):
        import io
        import threading
        from brickyard.lock import FileLock, test_lock_path
        said, res = threading.Event(), []

        class Err(io.StringIO):
            def write(self, s):
                if '[test queue]' in s:
                    said.set()
                return super().write(s)

        err = Err()
        with FileLock(test_lock_path(), timeout=1):          # another run (the train, a precheck) has the cores
            with mock.patch.object(sys, 'stderr', err):
                t = threading.Thread(target=lambda: res.append(mergequeue.run_tests(self.cmd, self.tmp.name, 60)))
                t.start()
                said.wait()                                  # R11189: no deadline
            self.assertTrue(t.is_alive())                    # blocked on the turn while it is held
            self.assertEqual(res, [])
        t.join()
        rc, out = res[0]
        self.assertEqual(rc, 0, out)
        self.assertIn('held 1', out)
        self.assertIn('[test queue] waited', out)
        self.assertIn('has the cores; this one starts when it ends', err.getvalue())

    def test_free_turn_inner_runs_and_other_commands_do_not_wait(self):
        from brickyard.lock import TEST_LOCK_ENV, FileLock, test_lock_path
        rc, out = mergequeue.run_tests(self.cmd, self.tmp.name, 60)          # free: taken at once, nothing said
        self.assertEqual((rc, '[test queue]' in out, 'held 1' in out), (0, False, True), out)
        with FileLock(test_lock_path(), timeout=1):
            rc, out = mergequeue.run_tests([sys.executable, '-c', 'print(1)'], self.tmp.name, 60)   # not pytest
            self.assertEqual((rc, out.strip()), (0, '1'))
            with mock.patch.dict(os.environ, {TEST_LOCK_ENV: '1'}):          # a child of the run holding it
                rc, out = mergequeue.run_tests(self.cmd, self.tmp.name, 60)
            self.assertEqual((rc, '[test queue]' in out), (0, False), out)
            with mock.patch.dict(os.environ, {'PYTEST_CURRENT_TEST': 'x'}):  # inside a pytest run
                rc, out = mergequeue.run_tests(self.cmd, self.tmp.name, 60)
            self.assertEqual((rc, '[test queue]' in out), (0, False), out)

    def test_train_goes_before_a_precheck_and_keeps_the_turn_between_stages(self):
        """R18874: a train waiting for the turn goes before a precheck that waits too (also one that came later),
        and its stages run one after another with no other run between them; after the train the turn is free."""
        import io
        import threading
        import time
        from brickyard.lock import FileLock, test_lock_path
        log =os.path.join(self.tmp.name, 'order.txt')

        def cmd(tag):       # 'pytest' in it: a test run; it writes its tag when it runs
            return [sys.executable, '-c', f'open({log!r}, "a").write({tag!r})  # pytest']

        intent = test_lock_path() + mergequeue.TRAIN_SUFFIX

        def train():
            with mergequeue.train_turn():
                mergequeue.run_tests(cmd('T'), self.tmp.name, 60)
                time.sleep(2 * mergequeue.YIELD_POLL)         # between stages: rebases, bisection
                mergequeue.run_tests(cmd('T'), self.tmp.name, 60)

        with mock.patch.object(sys, 'stderr', io.StringIO()):
            with FileLock(test_lock_path(), timeout=1):       # another run has the cores
                t = threading.Thread(target=train)
                t.start()
                while mergequeue._free(FileLock, intent):     # the train says it wants the turn
                    time.sleep(0.01)
                p = threading.Thread(target=lambda: mergequeue.run_tests(cmd('P'), self.tmp.name, 60))
                p.start()                                     # an instance's precheck, after the train
                time.sleep(2 * mergequeue.YIELD_POLL)
            t.join()
            p.join()
        with open(log) as fh:
            self.assertEqual(fh.read(), 'TTP')
        with FileLock(test_lock_path(), timeout=0), FileLock(intent, timeout=0):   # both let go
            pass

    def test_merge_train_runs_inside_the_train_turn(self):
        """R18874: merge_train and join_train hold train_turn (as_train) for their whole run."""
        seen = []
        mergequeue.as_train(lambda: seen.append(mergequeue._TRAIN.turn))()
        self.assertIsNotNone(seen[0])
        self.assertIsNone(getattr(mergequeue._TRAIN, 'turn', None))
        self.assertEqual(mergequeue.merge_train.__wrapped__.__name__, 'merge_train')
        self.assertEqual(mergequeue.join_train.__wrapped__.__name__, 'join_train')


class ReleaseNoticeTest(unittest.TestCase):
    """R18313: the user notice release_follow_done posts when the run copy did not take a train. Each status says
    its own fix: a pack that failed its check is fixed in prompts/, not by cleaning the run copy."""

    def notice(self, f):
        from types import SimpleNamespace
        from brickyard.daemon.core_merges import MergeSteps
        posted = []
        me = SimpleNamespace(log=lambda *a, **k: None, reg=SimpleNamespace(data={}), now=0, changed=False,
                             board=SimpleNamespace(post=lambda *a: posted.append(a) or {'id': 'R1'}))
        MergeSteps.release_follow_done(me, f)
        self.assertEqual(len(posted), 1, posted)
        return posted[0][4]

    def test_prompts_failed_notice_does_not_say_clean_the_run_copy(self):
        for f in ({'status': 'prompts_failed', 'path': '/run', 'branch': 'master', 'old': 'a' * 40, 'new': 'b' * 40,
                   'output': 'bad section x'},
                  {'status': 'prompts_failed', 'path': '/repo', 'branch': 'master', 'output': 'bad section x'}):
            body = self.notice(f)
            self.assertNotIn('git status', body)
            self.assertNotIn('git log', body)
            self.assertNotIn('程序和提示词都停在', body)
            self.assertIn('prompts/', body)
            self.assertIn('bad section x', body)

    def test_no_run_copy_notice_has_no_empty_version(self):
        """R18330: without a run copy follow_release passes no old/new; the body must not show '停在 ，' or '?'."""
        body = self.notice({'status': 'prompts_failed', 'path': '/repo', 'branch': 'master',
                            'output': 'bad section x'})
        self.assertNotIn('停在 ，', body)
        self.assertNotIn('?', body)
        self.assertNotIn('None', body)

    def test_dirty_notice_still_says_clean_the_run_copy(self):
        body = self.notice({'status': 'dirty', 'path': '/run', 'branch': 'master', 'old': 'a' * 40,
                            'new': 'b' * 40, 'output': ' M b.txt'})
        self.assertIn('git status', body)
        self.assertIn('自动快进', body)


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
        self.assertEqual(sorted(secs), ['ff', 'poll', 'quick', 'rebase', 'suite', 'total', 'wait'])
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

    def test_knowledge_repo_is_pushed_with_cooperate_off_and_a_conflict_goes_to_the_family_once(self):
        """R11095-1: <plan folder>/.brickyard with its own git and a remote is the knowledge home and is pushed by the
        push thread although Cooperate is off; a merge conflict with the cloud posts ONE [knowledge] item."""
        from brickyard import knowledge as kn
        from brickyard import members
        kr = os.path.join(self.fam, '.brickyard')
        make_repo(kr)
        remote = os.path.join(self.tmp.name, 'knowledge.git')
        git('init', '-q', '--bare', '-b', 'master', remote)
        git('-C', kr, 'remote', 'add', 'origin', remote)
        git('-C', kr, 'push', '-q', 'origin', 'master')        # set up once with its first push (an empty remote
        commit(kr, 'knowledge/b.md', 'b\n', msg='knowledge: b')  # has no branch to fetch); then a new entry
        self.assertEqual(os.path.normcase(kn.home(self.fam)), os.path.normcase(kr.replace('\\', '/')))
        self.assertFalse(members.cooperate_brief(self.fam)['enabled'])
        acts = self.acts(2)
        pushed = [e for e in acts if e['action'] == 'knowledge_sync' and e.get('push') == 'pushed']
        self.assertEqual(len(pushed), 1, [e for e in acts if e['action'] == 'knowledge_sync'])
        self.assertEqual(git('-C', remote, 'rev-parse', 'master'), git('-C', kr, 'rev-parse', 'master'))
        self.assertFalse([e for e in acts if e['action'] == 'cloud_sync'])     # the code repo: switch off
        from brickyard.daemon.core import Tick
        conflict = {'status': 'conflict', 'remote': 'origin', 'ref': 'refs/heads/master', 'files': ['knowledge/a.md'],
                    'sha': 'e' * 40, 'remote_sha': 'f' * 40, 'repo': kr, 'knowledge': True}
        for _ in range(2):
            t = Tick(self.fam, self.rt, now=self.now)
            t.refresh_board()
            t.wls = {}                      # run() sets it from reconcile before the merge step
            t.knowledge_sync_done(conflict)
            t.save()
        asks = [it for it in self.board.fold().values() if (it.get('title') or '').startswith('[knowledge]')]
        self.assertEqual(len(asks), 1, asks)
        self.assertIn('knowledge/a.md', asks[0]['body'])
        # R19048: merged in the card's own knowledge worktree; the main checkout's one writer is the daemon (R11131-1)
        self.assertIn('`git -C <那个文件夹> merge origin/master`', asks[0]['body'])
        self.assertNotIn(f'请在 {kr}', asks[0]['body'])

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

    def test_cooperate_switch_refusals_and_off(self):
        """R9104-1: no origin -> enable refused, cooperate.json stays off; a member's claimed card -> disable
        refused and named; then off: a full sync, local == remote, and the switch is off."""
        from brickyard import members
        members.cooperate_op(self.fam, 'enable')
        self.acts(2)
        st = members.cooperate_status(self.fam)
        self.assertEqual((st['enabled'], st['switching'], st['last_switch']['ok']), (False, None, False), st)
        self.assertIn('gh repo create', st['last_switch']['message'])
        self.assertEqual(st['last_switch']['missing'], [self.repo])      # R9095-1: the console links these to Code
        from brickyard.ui.views_settings import repo_origin
        self.assertEqual(repo_origin(self.repo), '')
        remote = os.path.join(self.tmp.name, 'remote.git')
        git('init', '-q', '--bare', '-b', 'master', remote)
        git('-C', self.repo, 'remote', 'add', 'origin', remote)
        self.assertEqual(repo_origin(self.repo), remote)
        members.cooperate_op(self.fam, 'enable')
        self.acts(2)
        self.assertTrue(members.cooperate_brief(self.fam)['enabled'])
        self.assertEqual(git('-C', remote, 'rev-parse', 'master'), git('-C', self.repo, 'rev-parse', 'master'))
        members.add(self.fam, 'alice')
        ev = self.board.post('request', 'alice', 'user', 'for alice')
        self.board.claim(ev['id'], 'alice', 'alice-runner')
        members.cooperate_op(self.fam, 'disable')
        self.acts(1)
        st = members.cooperate_status(self.fam)
        self.assertEqual((st['enabled'], st['switching']), (True, None), st)
        self.assertIn(ev['id'], st['last_switch']['message'])
        self.assertEqual(st['last_switch']['held'], [ev['id']])
        self.board.done(ev['id'], 'alice-runner', 'done')
        own = commit(self.repo, 'd.txt', 'd\n')
        members.cooperate_op(self.fam, 'disable')
        self.acts(2)
        st = members.cooperate_status(self.fam)
        self.assertEqual((st['enabled'], st['switching'], st['last_switch']['ok']), (False, None, True), st)
        self.assertEqual(git('-C', remote, 'rev-parse', 'master'), own)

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

    def test_member_branch_of_a_plans_card_lands_in_the_plans_branch(self):
        """R16255 (policy plan_branches): the hand-in's merge record names plan/<P>; the train lands it there, and
        neither master nor its remote moves. A member's card of no plan still lands in master."""
        self.member_setup()
        from brickyard.daemon.policy import read_policy_raw
        self.write_policy(**dict(read_policy_raw(self.fam), plan_branches=True))
        r1 = self.board.post('request', 'elsewhere', 'user', 'plan it', modify=False)['id']
        pid = self.board.post('request', 'elsewhere', 'user', 'make it', refs=[r1], modify=True)['id']
        master = git('-C', self.repo, 'rev-parse', 'master')
        cid = self.member_card('m.txt', 'from alice\n', parent=pid, modify=True)
        self.assertEqual(self.board.fold()[cid]['merge']['base'], f'plan/{pid}')
        acts = self.acts(4)
        self.assertEqual([e['instance'] for e in acts if e['action'] == 'merged'], [f'member:{cid}'], acts)
        self.assertEqual(git('-C', self.repo, 'show', f'plan/{pid}:m.txt'), 'from alice')
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), master)
        self.assertEqual(git('-C', self.remote, 'rev-parse', 'master'), master)
        m = self.board.fold()[cid]['merge']
        self.assertEqual((m['state'], m['landed']), ('merged', git('-C', self.repo, 'rev-parse', f'plan/{pid}')))
        lone = self.member_card('n.txt', 'no plan\n', modify=True)
        self.assertEqual(self.board.fold()[lone]['merge']['base'], 'master')
        self.acts(4)
        self.assertEqual(git('-C', self.repo, 'show', 'master:n.txt'), 'no plan')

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

    def test_member_branch_that_conflicts_goes_back_to_the_member(self):
        self.member_setup()
        start = git('-C', self.repo, 'rev-parse', 'master')
        a, wt = self.started()                     # the owner's worker changes the same file and lands first
        commit(wt, 'm.txt', 'owner\n')
        self.rt.finish(a)
        self.assertIn('merged', self.kinds(self.acts(2)))
        cid = self.member_card('m.txt', 'from alice\n', onto=start)    # her clone was cut before that
        acts = self.acts(4)                        # the next round: merge_cadence after the first
        self.assertNotIn('merged', self.kinds(acts))
        it = self.board.fold()[cid]
        self.assertEqual((it['state'], it.get('assignee')), ('open', 'alice'), it)
        self.assertIn('m.txt', it['merge'].get('reason') or '')
        self.assertIn(f'refs/heads/ab/{cid}', self.remote_branches())
        from brickyard import memberwork                  # she fixes it and hands it in again: it lands
        memberwork.claim(self.fam, 'alice', cid, 'r1')
        git('-C', self.clone, 'fetch', '-q', 'origin')
        git('-C', self.clone, 'reset', '-q', '--hard', 'origin/master')
        tip = commit(self.clone, 'm.txt', 'owner\nand alice\n', msg=f'{cid}: again')
        self.push_to_host(f'ab/{cid}', force=True)
        memberwork.done(self.fam, 'alice', {'id': cid, 'instance': 'r1', 'conclusion': 'again',
                                            'basis': 'none (test)', 'result': 'x', 'branch': f'ab/{cid}', 'commit': tip})
        self.assertIn('merged', self.kinds(self.acts(4)))
        self.assertEqual(self.board.fold()[cid]['merge']['state'], 'merged')
        self.assertEqual(git('-C', self.repo, 'show', 'master:m.txt'), 'owner\nand alice')

    def test_no_turn_is_sent_while_merging(self):
        a, wt = self.started()
        commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        self.tick()                                                         # merge started (result next tick)
        rec = self.reg().data['instances'][a]
        self.assertTrue(rec.get('merging'))
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        t.refresh_board()
        self.assertFalse(t.send(t.reg.instances[a], 'wake', 'hi'))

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

    def test_cancelled_branch_discard(self):
        a, wt, _, _ = self.cancelled_mid_turn()
        q, _ = self.ask_of(a)
        self.board.claim(q, 'user', 'console')
        self.board.done(q, 'console', 'discard: 丢弃这个分支')
        acts = self.acts(2)
        self.assertIn('cancelled_branch', self.kinds(acts))
        self.assertNotIn('merge_start', self.kinds(acts))
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', self.inst(a)['worktree']['branch']), '')
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'init')

    def test_cancelled_branch_merge_anyway(self):
        a, wt, _, _ = self.cancelled_mid_turn()
        q, _ = self.ask_of(a)
        self.board.claim(q, 'user', 'console')
        self.board.done(q, 'console', 'merge: 仍然合并')
        self.assertIn('merged', self.kinds(self.acts(3)))
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'edit b.txt')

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

    def stopped_half_done(self):
        """An instance is stopped (R7214: its card goes back to the queue) with uncommitted changes and no commit."""
        first = self.board.post('request', 'scripts', 'user', 'posted by mistake')['id']
        self.tick()
        a = self.rt.started()[-1]['instance']
        wt = self.inst(a)['worktree']['path']
        write(os.path.join(wt, 'b.txt'), 'half done\n')
        self.rt.finish(a)
        self.tick()                                                         # its turn ended (Stop waits for that)
        t = self.tick_obj()
        t.stop_paused(t.reg.instances[a], 'the user picked Stop')         # what Stop in a stuck check does
        t.save()
        self.acts(2)
        self.assertEqual(self.inst(a)['state'], 'stopped')
        b = self.board.fold()[first].get('instance')
        self.assertNotIn(b, (None, a))                                      # a fresh instance redoes the card
        self.assertTrue(os.path.isdir(wt))                                  # its card is not settled: kept
        return a, wt, first, b

    def test_stopped_then_cancelled_half_done_goes(self):
        """R12436 (R12459): Stop first, the card cancelled after: the half-done worktree goes, patch saved."""
        a, wt, first, b = self.stopped_half_done()
        self.assertEqual(self.patches(), [])
        self.board.cancel(first, 'console', reason='posted by mistake')
        acts = self.acts(3)
        self.assertFalse(os.path.exists(wt), (self.inst(a), acts))
        self.assertEqual(len(self.patches()), 1)

    def test_stopped_then_redone_and_merged_half_done_goes(self):
        """R12436: Stop, another instance redid the card and it merged: the old half-done worktree goes."""
        a, wt, first, b = self.stopped_half_done()
        wt_b = self.inst(b)['worktree']
        sha = commit(wt_b['path'], 'b.txt', 'redone\n', msg=f'{first}: redone')
        self.board.done(first, b, 'redone', extra={'merge': dict(wt_b, shas=[sha])})
        self.rt.finish(b)
        self.acts(3)
        self.assertEqual(self.board.fold()[first]['merge']['state'], 'merged')
        acts = self.acts(2)
        self.assertFalse(os.path.exists(wt), ([x for x in acts if x.get('instance') == a], self.inst(a)))
        self.assertEqual(len(self.patches()), 1)

    def test_own_cancel_does_not_stop_the_instance(self):
        a, wt = self.started()
        ev = self.board.post('request', 'scripts', 'user', 'do it')
        self.board.claim(ev['id'], 'scripts', a)
        self.board.cancel(ev['id'], a, reason='duplicate')
        self.assertNotIn('cancel_stop', self.kinds(self.tick()))
        self.assertNotEqual(self.inst(a)['state'], 'stopped')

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

    def test_full_suite_after_landing_is_shared_and_its_failure_posts_one_card(self):
        """R19224: light landings owe one full suite on base; landings during a run share the next one; failing, one
        card names the tests and the commits since the last pass; a later train that ran the suite settles it."""
        from brickyard.daemon.core import Tick
        old = commit(self.repo, 'pyproject.toml', '[tool.brickyard.merge]\ncore = []\n')
        t = Tick(self.fam, self.rt, now=self.now)
        t.refresh_board()
        t.wls = {'scripts': {}}         # run() sets it from reconcile before the merge step

        def landed(light=True, frm=old):
            t.after_landed([('i1', {'status': 'merged', 'landed': {'repo': self.repo, 'base': 'master', 'from': frm,
                                                                   'light': light}})])
        shas, answers = [], []

        def suite(info, **kw):
            shas.append(info['sha'])
            return dict(answers.pop(0), base_sha=info['sha'])
        bad = {'status': 'failed', 'failed_names': ['t.py::a'], 'output': 'boom', 'returncode': 1}
        runner = mergequeue.SyncRunner()
        with mock.patch.object(mergequeue, 'AFTER', runner), mock.patch.object(mergequeue, 'after_suite', suite):
            one = commit(self.repo, 'b.txt', 'b\n', msg='R1: first')
            answers += [{'status': 'ok'}, bad, bad]
            landed()
            t.after_suites()                                             # runs on `one`
            two = commit(self.repo, 'c.txt', 'c\n', msg='R2: second')
            landed()                                                     # two more during it: one run for both
            landed()
            t.after_suites()
            self.assertEqual(shas, [one, two])
            t.after_suites()
            self.assertEqual(t.reg.data['after_suite'], {})
            cards = [i for i in self.board.fold().values() if i['title'].startswith('[merge]')]
            self.assertEqual(len(cards), 1)
            self.assertIn('t.py::a', cards[0]['title'])
            self.assertIn('R2: second', cards[0]['body'])
            self.assertNotIn('R1: first', cards[0]['body'])              # passed with the run before
            self.assertEqual((cards[0]['to'], cards[0]['modify']), ('scripts', True))
            landed()                                                     # fails again, but a train's own full suite
            t.after_suites()                                             # passed on a later base meanwhile
            landed(light=False)
            t.after_suites()
            self.assertEqual((len(shas), t.reg.data['after_suite']), (3, {}))
        self.assertEqual(len([i for i in self.board.fold().values() if i['title'].startswith('[merge]')]), 1)

    def test_broken_base_item_is_reused_while_open(self):
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        t.refresh_board()
        info = {'repo': self.repo, 'base': 'master', 'branch': 'b1'}
        rec = {'id': 'i1', 'workload': 'scripts'}
        res = {'failed_names': ['t.py::a'], 'base_sha': 'abc', 'output': 'boom'}
        first = t.base_broken_item(rec, info, res)
        self.assertEqual(t.base_broken_item(rec, dict(info, branch='b2'), res), first)        # same cause: reused
        other = t.base_broken_item(rec, info, dict(res, failed_names=['t.py::b']))
        self.assertNotEqual(other, first)                                                    # another cause
        self.board.claim(other, 'scripts', 'x')
        self.board.done(other, 'x', 'fixed')
        t.refresh_board()
        self.assertNotIn(t.base_broken_item(rec, info, dict(res, failed_names=['t.py::b'])), (first, other))

    def test_broken_base_item_posted_this_tick_keeps_branch_queued(self):
        """R9565: merge_done posts the base item in the same tick that picks the next train, after the tick folded
        its items: the branch must still wait (it went straight into the next train, R9564)."""
        from brickyard.daemon.core import Tick
        a, wt = self.started()
        tip = commit(wt, 'b.txt', 'b\n')
        t = Tick(self.fam, self.rt, now=self.now)
        t.refresh_board()
        rec = t.reg.instances[a]
        info = dict(rec['worktree'], branch=rec['worktree']['branch'])
        item = t.base_broken_item(rec, info, {'failed_names': ['t.py::a'], 'output': 'boom'})
        self.assertNotIn(item, t.items)                                    # not folded yet: the case
        rec['merge'] = {'status': 'base_broken', 'tip': tip, 'item': item,
                        'base_sha': git('-C', self.repo, 'rev-parse', 'master')}
        self.assertIsNone(t.merge_candidate(rec))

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

    def test_failing_suite_posts_item_with_test_name(self):
        a, wt = self.started()
        commit(wt, 'FAIL', 'x\n')
        self.rt.finish(a)
        self.acts(3)
        items = [i for i in self.board.fold().values() if i['title'].startswith('[merge]')]
        self.assertEqual(len(items), 1)
        self.assertIn('tests/test_x.py::test_y', items[0]['title'])
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'init')

    def test_stopped_instance_worktree_removed_after_merge(self):
        a, wt = self.started()
        commit(wt, 'b.txt', 'b\n')
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.rt.finish(a, context_pct=20.0)
        self.acts(4)
        rec = self.inst(a)
        self.assertEqual(rec['state'], 'stopped')
        self.assertIs(rec['worktree_released'], True)
        self.assertFalse(os.path.exists(wt))
        self.assertFalse([i for i in self.board.fold().values() if 'kept worktree' in i['title']])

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

    def test_merge_lost_before_landing_is_tried_again(self):
        a, wt = self.started()
        tip0 = commit(wt, 'b.txt', 'b\n')
        self.rt.finish(a)
        self.lose_merge(a, tip0)
        acts = self.tick()
        self.assertEqual([k for k in self.kinds(acts) if k.startswith('merge')], ['merge_lost', 'merge_start'])
        self.assertIn('merged', self.kinds(self.tick()))
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), tip0)

    def tick_obj(self):
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        t.refresh_board()
        t.code_repo = self.repo
        return t

    def waiting_item(self, a, sha):
        rid = self.board.post('request', 'scripts', 'user', f'do {sha}')['id']
        self.board.claim(rid, 'scripts', a)
        self.board.wait(rid, a, ['restart:daemon'], 'merged\n怎么验证: x', commit=sha)
        return rid

    def test_wait_on_a_commit_redone_in_another_branch_is_not_guessed(self):
        """R12137 (was R465 / R11095-4b): the waited-for change landed only as another commit with the same
        content. Nothing on record says which commit that was, so it is not counted merged by its content: the
        wait stays unmerged (and later 'missing'), until someone points it at the commit on master."""
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        x = commit(wt, 'n.txt', 'new file\n', msg='change n')
        r = self.waiting_item(a, x[:7])
        commit(self.repo, 'm.txt', 'master side\n')
        commit(self.repo, 'n.txt', 'new file\n', msg='someone else made the same change')
        self.tick_obj().wait_commits()
        st = mergequeue.load_wait_state(self.fam)
        self.assertEqual((st['merged'], st.get('unmerged') or {}), ({}, {r: [x[:7]]}))

    def test_wait_not_on_master_shown_missing(self):
        import time
        from brickyard.ui.views import Snapshot, _waiting
        from brickyard.ui.views import wait_short
        a, wt = self.started()
        self.now = time.time() - 100
        z = commit(wt, 'z.txt', 'z\n')[:7]      # still on its branch (not merged): shown missing, not released
        par = self.board.post('request', 'scripts', 'user', 'parent')['id']
        self.board.claim(par, 'scripts', a)
        r2 = self.board.post('request', 'scripts', 'scripts', f'do {z}', parent=par)['id']
        self.board.claim(r2, 'scripts', a)
        self.board.wait(r2, a, ['restart:daemon'], 'merged', commit=z)
        self.board.wait(par, a, ['children'], 'all done')
        self.tick_obj().wait_commits()
        self.assertEqual(mergequeue.load_wait_state(self.fam).get('missing') or {}, {})   # r2: not yet (grace)
        self.now += 3600
        self.tick_obj().wait_commits()
        self.assertEqual(mergequeue.load_wait_state(self.fam)['missing'], {r2: [z]})
        self.assertEqual(self.board.fold()[r2]['state'], 'claimed')
        snap = Snapshot(self.fam, now=self.now)
        self.assertEqual(_waiting(snap, self.board.fold()[r2])['missing'], [z])
        # R1963: the parent waiting on children names the child stuck on a commit not on master
        pw = _waiting(snap, self.board.fold()[par])
        self.assertIn(f'{r2} waits on commit {z}', pw['pending'][0]['why'] or '')
        self.assertIn('its commit is not on master', wait_short(snap, self.board.fold()[par]))
        self.assertEqual(_waiting(snap, self.board.fold()[r2])['merge'], 'missing')

    def test_wait_of_a_dropped_branch_is_released_to_open(self):
        """R12137 (replaces R1963's "commit on no branch -> back to open"): a card waiting on a restart whose
        branch was given up (merge record 'dropped') is released back to open with a note at once, never settled
        to done; a commit on no branch alone (no merge record) is only listed, not released."""
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        x = commit(wt, 's.txt', 's\n')
        git('-C', wt, 'reset', '--hard', '-q', 'HEAD~1')       # the branch no longer holds it
        r = self.waiting_item(a, x[:7])
        self.now += 3600
        t = self.tick_obj()
        t.wait_commits()
        self.assertEqual(self.board.fold()[r]['state'], 'claimed')
        self.assertEqual(mergequeue.load_wait_state(self.fam)['missing'], {r: [x[:7]]})
        r2 = self.board.post('request', 'scripts', 'user', 'y')['id']
        self.board.claim(r2, 'scripts', a)
        self.board.wait(r2, a, ['restart:daemon'], 'merged\n怎么验证: x', commit=x[:7],
                        extra={'merge': {'repo': self.repo, 'base': 'master', 'branch': 'scripts/x', 'shas': [x]}})
        self.board.drop_merge(r2, 'repair cancelled', 'daemon', 'auto')
        t = self.tick_obj()
        t.wait_commits()
        self.assertIn('wait_dropped_released', self.kinds(t.actions))
        it = self.board.fold()[r2]
        self.assertEqual(it['state'], 'open')
        self.assertFalse(it.get('waiting'))
        self.assertTrue(any('已放弃合并' in (e.get('text') or '') for e in self.board.events()
                            if e.get('id') == r2 and e.get('op') == 'note'))

    def test_wait_on_a_commit_rebased_by_a_running_train_is_kept(self):
        """R9163: a merge train rebases the branch (the waited sha is then on no branch): while an unmerged branch
        holds its content (R11095-4b), it is not lost."""
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        r = self.board.post('request', 'scripts', 'user', 'x')['id']
        x = commit(wt, 's.txt', 's\n', msg=f'{r}: the change')
        git('-C', wt, 'commit', '--amend', '-q', '-m', f'{r}: the change (rebased)')   # x on no branch now
        self.board.claim(r, 'scripts', a)
        self.board.wait(r, a, ['restart:daemon'], 'merged', commit=x[:7])
        self.now += 3600
        t = self.tick_obj()
        t.wait_commits()
        self.assertNotIn('wait_dropped_released', self.kinds(t.actions))
        self.assertEqual(self.board.fold()[r]['state'], 'claimed')

    def test_rebased_card_is_kept_then_merged_by_its_landed_commit(self):
        """R9602 / R12137: a waiting card's branch was rebased (its old sha on no branch): kept while queued; once
        its merge record names the commit it landed as, the console counts it merged by that commit; a merged
        record with no landed commit and an old sha not on master is listed as unknown (cannot tell)."""
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        x = commit(wt, 's.txt', 's\n', msg='R9999: the change')
        git('-C', wt, 'commit', '--amend', '-q', '-m', 'R9999: the change (rebased)')
        r = self.board.post('request', 'scripts', 'user', 'x')['id']
        self.board.claim(r, 'scripts', a)
        merge = {'repo': self.repo, 'base': 'master', 'branch': 'scripts/x', 'shas': [x]}
        self.board.wait(r, a, ['restart:daemon'], 'merged\n怎么验证: x', commit=x[:10], extra={'merge': merge})
        r2 = self.board.post('request', 'scripts', 'user', 'old record')['id']
        self.board.claim(r2, 'scripts', a)
        self.board.wait(r2, a, ['restart:daemon'], 'merged\n怎么验证: x', commit=x[:10], extra={'merge': dict(merge)})
        self.now += 3600
        t = self.tick_obj()
        t.wait_commits()
        self.assertEqual(self.board.fold()[r]['state'], 'claimed')
        self.assertEqual(mergequeue.load_wait_state(self.fam)['unmerged'], {r: [x[:10]], r2: [x[:10]]})
        y = git('-C', wt, 'rev-parse', 'HEAD')
        git('-C', self.repo, 'merge', '--ff-only', '-q', y)
        self.board.mark_merge(r, 'merged', landed=y)
        self.board.mark_merge(r2, 'merged')
        t = self.tick_obj()
        t.wait_commits()
        st = mergequeue.load_wait_state(self.fam)
        self.assertEqual(st['merged'], {r: [y[:12]]})
        self.assertIn(r2, st['unknown'])
        self.assertIn('wait_commit_unknown', self.kinds(t.actions))
        from brickyard.ui.views import Snapshot, _waiting, wait_short
        snap = Snapshot(self.fam, now=self.now)
        w2 = _waiting(snap, self.board.fold()[r2])
        self.assertEqual(w2['merge'], 'unknown')
        self.assertIn('no landed commit', w2['unknown'])
        self.assertIn('cannot tell', wait_short(snap, self.board.fold()[r2]))

    def test_card_taken_up_again_after_its_wait_does_not_fail_the_plan(self):
        """R16997: a card released from its wait and claimed again keeps its merge record and waits on nothing
        (waiting None): it is left out, and the other waiting cards are still judged."""
        import time
        a, wt = self.started()
        self.now = time.time()
        x = commit(wt, 'q.txt', 'q\n')
        merge = {'repo': self.repo, 'base': 'master', 'branch': 'scripts/x', 'shas': [x]}
        again = self.board.post('request', 'scripts', 'user', 'taken up again')['id']
        self.board.claim(again, 'scripts', a)
        self.board.wait(again, a, ['restart:daemon'], 'merged\n怎么验证: x', commit=x[:9], extra={'merge': merge})
        self.board.append({'op': 'release', 'id': again, 'instance': 'auto', 'drop_wait': True})
        self.board.claim(again, 'scripts', a)
        it = self.board.fold()[again]
        self.assertEqual((it['state'], it['waiting'], bool(it.get('merge'))), ('claimed', None, True))
        r = self.waiting_item(a, x[:9])
        t = self.tick_obj()
        t.wait_commits()
        self.assertNotIn('wait_commits_error', self.kinds(t.actions))
        self.assertEqual(mergequeue.load_wait_state(self.fam)['unmerged'], {r: [x[:9]]})

    def test_wait_merge_status_queued_then_merged(self):
        """R747: the console tells a waiting item whose commit is on master from one still waiting for the merge."""
        import time
        from brickyard.ui.views import Snapshot, _waiting
        a, wt = self.started()
        self.now = time.time()
        x = commit(wt, 'q.txt', 'q\n')
        r = self.waiting_item(a, x[:9])
        self.tick_obj().wait_commits()
        self.assertEqual(mergequeue.load_wait_state(self.fam)['unmerged'], {r: [x[:9]]})
        self.assertEqual(_waiting(Snapshot(self.fam, now=self.now), self.board.fold()[r])['merge'], 'queued')
        git('-C', self.repo, 'merge', '--ff-only', '-q', x)
        self.tick_obj().wait_commits()
        st = mergequeue.load_wait_state(self.fam)
        self.assertEqual((st['merged'], st['unmerged']), ({r: [x[:9]]}, {}))
        self.assertEqual(_waiting(Snapshot(self.fam, now=self.now), self.board.fold()[r])['merge'], 'merged')


MEMBER_TEMPLATE = Template(DaemonMergeQueueTest._member_build)


if __name__ == '__main__':
    unittest.main()
