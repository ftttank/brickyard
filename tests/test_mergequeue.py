"""Merge queue (board R373): the daemon rebases, tests and ff-merges instance branches. Real git on temp repos;
the "full suite" is a tiny script that fails when the worktree has a file named FAIL.

Run: python -m pytest tests/test_mergequeue.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest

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
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)


def commit(cwd, name, text, msg=None):
    write(os.path.join(cwd, name), text)
    git('-C', cwd, 'add', name)
    git('-C', cwd, 'commit', '-q', '-m', msg or f'edit {name}')
    return git('-C', cwd, 'rev-parse', 'HEAD')


def suite_cmd(tmp):
    p = os.path.join(tmp, 'fake_suite.py')
    write(p, FAKE_SUITE)
    return [sys.executable, p]


class MergeBranchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': self.repo}}}, 'w')
        self.info = dict(worktrees.create(cfg, 'abcdef12-3456', 'w'), test=suite_cmd(self.tmp.name))
        self.wt = self.info['path']

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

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
        self.assertEqual(res['rewrites'], {})
        self.assertEqual(res['tests']['passed'], 3)

    def test_success_after_base_moved_records_rewrites(self):
        old = commit(self.wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        res = mergequeue.merge_branch(self.info)
        self.assertEqual(res['status'], 'merged', res)
        new = self.master()
        self.assertNotEqual(new, old)
        self.assertEqual(res['commit'], new)
        self.assertEqual(res['rewrites'][old], new)
        self.assertEqual(mergequeue.map_commits(old[:10], res['rewrites']), new)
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
        self.assertIn('cherry-pick', body)

    def test_conflict_item_says_fix_in_place(self):
        """R769: the fix is a rebase in the failed branch's own worktree; cherry-pick only as the fallback."""
        commit(self.repo, 'a.txt', 'master side\n')
        commit(self.wt, 'a.txt', 'branch side\n')
        res = mergequeue.merge_branch(self.info)
        _, body = mergequeue.item_text({'id': 'i1', 'name': 'fam/w#1'}, self.info, res)
        self.assertIn(f'git -C {self.wt} rebase master', body)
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
        self.assertIn('ab wait --on user', body)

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

    def test_planned_rewrites_are_handed_over_before_the_merge(self):
        """R579: the old -> new shas reach disk before the ff, so a restart between ff and merge_done loses none."""
        old = commit(self.wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        before, seen = self.master(), []
        res = mergequeue.merge_train([self.info], planned=lambda rw: seen.append((dict(rw), self.master())))[0]
        self.assertEqual(res['status'], 'merged', res)
        self.assertEqual(seen, [({old: res['commit']}, before)])               # called once, master not moved yet

    def test_landed_finds_the_rebased_commits(self):
        tip0 = commit(self.wt, 'b.txt', 'b\n')
        self.assertEqual(mergequeue.landed(self.repo, 'master', tip0), {})     # not on base yet
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', self.wt, 'rebase', '-q', 'master')
        new = git('-C', self.wt, 'rev-parse', 'HEAD')
        self.assertEqual(mergequeue.landed(self.repo, 'master', tip0), {})     # rebased, but base has not got it
        git('-C', self.repo, 'merge', '--ff-only', '-q', new)
        self.assertEqual(mergequeue.landed(self.repo, 'master', tip0), {tip0: new})

    def test_twin_of_a_conflict_fixed_cherry_pick_and_by_item(self):
        """R465's case: the waited-for commit conflicted and was redone in another branch with the conflict fixed
        (another sha and another patch)."""
        x = commit(self.wt, 'a.txt', 'branch side\n', msg='R465: change a')
        commit(self.repo, 'a.txt', 'master side\n')
        import subprocess
        self.assertNotEqual(subprocess.run(['git', '-C', self.repo, 'cherry-pick', x], capture_output=True).returncode, 0)
        write(os.path.join(self.repo, 'a.txt'), 'master side\nbranch side\n')
        git('-C', self.repo, 'add', 'a.txt')
        git('-C', self.repo, '-c', 'core.editor=true', 'cherry-pick', '--continue')
        y = self.master()
        self.assertTrue(git('-C', self.repo, 'cherry', 'master', x).startswith('+'))   # patch-id would miss it
        self.assertEqual(mergequeue.twins(self.repo, 'master', [x[:7]]), {x: y})
        self.assertEqual(mergequeue.twins(self.repo, 'master', [y, 'deadbee']), {})      # on base / unknown
        self.assertEqual(mergequeue.by_item(self.repo, 'master', 'R465', 0), y)
        self.assertIsNone(mergequeue.by_item(self.repo, 'master', 'R46', 0))
        self.assertIsNone(mergequeue.by_item(self.repo, 'master', 'R465', 4e9))         # only after the wait

    def test_content_redone_elsewhere_counts_as_landed(self):
        tip = commit(self.wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', self.repo, 'cherry-pick', tip)                          # the same change, another sha
        self.assertEqual(mergequeue.precheck(self.info)[0], 'nothing')
        ok, msg = worktrees.release(self.info)
        self.assertTrue(ok, msg)
        self.assertIn('already in', msg)
        self.assertFalse(os.path.exists(self.wt))


GEN = '''import hashlib, sys
a = open('skill_a.txt', encoding='utf-8').read()
b = open('skill_b.txt', encoding='utf-8').read()
with open('base.txt', 'w', encoding='utf-8', newline='\\n') as fh:
    fh.write('A: ' + a + 'B: ' + b + 'sha: ' + hashlib.sha256((a + b).encode()).hexdigest() + '\\n')
sys.exit(1)      # like tests/test_brief_baseline.py: writes the file and fails that run
'''
REGEN_TOML = '[tool.brickyard.regenerate]\n"base.txt" = ["{python}", "gen.py"]\n'


class RegenerateTest(unittest.TestCase):
    """R7221: two branches each change one skill text and commit the regenerated baseline; the second's rebase
    conflicts only in the baseline: the queue writes it again from the merged code and lands both."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        write(os.path.join(self.repo, 'pyproject.toml'), REGEN_TOML)
        write(os.path.join(self.repo, 'gen.py'), GEN)
        write(os.path.join(self.repo, 'skill_a.txt'), 'skill a\n')
        write(os.path.join(self.repo, 'skill_b.txt'), 'skill b\n')
        self.gen(self.repo)
        git('-C', self.repo, 'add', '-A')
        git('-C', self.repo, 'commit', '-q', '-m', 'init skills')
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': self.repo}}}, 'w')
        self.infos = [dict(worktrees.create(cfg, f'abcdef1{k}-3456', 'w'), test=suite_cmd(self.tmp.name))
                      for k in range(2)]

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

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
        self.assertEqual(mergequeue.regen_config(self.tmp.name), {})          # no pyproject.toml

    def test_this_repo_regenerates_the_brief_baseline(self):
        root = os.path.dirname(HERE)
        regen = mergequeue.regen_config(root)
        cmd = regen['tests/data/brief_baseline.txt']
        self.assertEqual(cmd[0], sys.executable)
        self.assertTrue(os.path.isfile(os.path.join(root, cmd[-1])))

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
        if fails:
            return 1, ''.join(f'FAILED {n} - boom\n' for n in fails) + f'{len(fails)} failed, 1 passed in 0.1s\n'
        if os.path.exists(os.path.join(cwd, 'FLAKY')) and not self.flaked and not rerun:
            self.flaked = True
            return 1, 'FAILED tests/test_f.py::test_net - timeout\n1 failed, 2 passed in 0.1s\n'
        return 0, ('1 passed in 0.1s\n' if rerun else '3 passed in 0.1s\n')

    def full_runs(self):
        return [c for c in self.calls if not any('::' in str(x) for x in c[0])]


class MergeTrainTest(unittest.TestCase):
    """R532: several ready branches land with one full-suite run; failures are rerun, then bisected."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = make_repo(os.path.join(self.tmp.name, 'repo'))
        self.infos = []
        for n, short in enumerate(['aaaa1111-0', 'bbbb2222-0', 'cccc3333-0']):
            cfg = worktrees.config({}, {'worktrees': {f'w{n}': {'repo': self.repo}}}, f'w{n}')
            self.infos.append(dict(worktrees.create(cfg, short, f'w{n}'), test=['pytest', '-q']))
        self.suite = Suite()

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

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
        self.assertEqual(res[2]['rewrites'][tips[2]], master)
        self.assertEqual((res[0]['train'], res[0]['suite_runs']), (3, 1))
        for r in res:                                                            # R3127: the train's phases
            self.assertEqual(sorted(r['secs']), ['ff', 'rebase', 'suite'])
            self.assertTrue(all(isinstance(v, float) and v >= 0 for v in r['secs'].values()), r['secs'])
        self.assertGreater(res[0]['secs']['rebase'], 0)

    def test_runner_counts_finished_trains(self):
        """R3127: a finished train advances Runner.ended (the run loop's wake-up token) and its results carry
        when it ended; a train whose work is done is handed out even while its thread is still returning."""
        r = mergequeue.Runner()
        self.assertEqual(r.ended, 0)
        r.start('fam', ['i1', 'i2'], [{'branch': 'a'}, {'branch': 'b'}],
                fn=lambda infos: [{'status': 'nothing'} for _ in infos])
        r.jobs['fam']['thread'].join(5)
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

    def test_flaky_failure_is_rerun_and_merged(self):
        commit(self.infos[0]['path'], 'FLAKY', 'x\n')
        res = self.train(1)
        self.assertEqual(res[0]['status'], 'merged', res)
        self.assertEqual(res[0]['flaky'], ['tests/test_f.py::test_net'])
        self.assertEqual(self.suite.calls[1][0], ['pytest', '-q', 'tests/test_f.py::test_net'])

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
        self.assertEqual((res[0]['suite_runs'], res[0]['probe_runs']), (2, len(probes) - 1))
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
        self.assertEqual([c[1] for c in self.suite.calls], [self.infos[2]['path']] * 2 + [base])   # run, rerun, base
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
        self.assertEqual(sum(1 for c in self.suite.calls if c[1] == base), 1)      # test_y is known bad: asked once

    def test_conflict_inside_train_is_requeued(self):
        commit(self.infos[0]['path'], 'a.txt', 'zero\n')
        commit(self.infos[1]['path'], 'a.txt', 'one\n')
        res = self.train(2)
        self.assertEqual([r['status'] for r in res], ['merged', 'requeued'], res)
        self.assertEqual(len(self.suite.calls), 1)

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


class SyncTest(unittest.TestCase):
    """R9012: with sync (Cooperate on) the train fetches and joins the remote into base first, pushes base after.
    A bare repo stands in for GitHub; `other` is a second person's clone pushing to it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.repo = make_repo(os.path.join(t, 'repo'))
        self.remote = os.path.join(t, 'remote.git')
        git('init', '-q', '--bare', '-b', 'master', self.remote)
        git('-C', self.repo, 'remote', 'add', 'origin', self.remote)
        git('-C', self.repo, 'push', '-q', 'origin', 'master')        # no tracking config: origin is the fallback
        self.other = os.path.join(t, 'other')
        git('clone', '-q', self.remote, self.other)
        git('-C', self.other, 'config', 'user.email', 'o@example.invalid')
        git('-C', self.other, 'config', 'user.name', 'o')
        git('-C', self.other, 'config', 'core.hooksPath', '/dev/null-hooks')
        cfg = worktrees.config({}, {'worktrees': {'w': {'repo': self.repo}}}, 'w')
        self.info = dict(worktrees.create(cfg, 'abcdef12-3456', 'w'), test=suite_cmd(t))
        self.wt = self.info['path']

    def tearDown(self):
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        self.tmp.cleanup()

    def theirs(self, name, text):
        commit(self.other, name, text, msg=f'other: {name}')
        git('-C', self.other, 'push', '-q', 'origin', 'master')

    def remote_tip(self):
        return git('-C', self.remote, 'rev-parse', 'master')

    def train(self, sync=True):
        return mergequeue.merge_train([self.info], sync=sync)[0]

    def test_pulls_then_pushes(self):
        self.theirs('c.txt', 'c\n')
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual(res['status'], 'merged', res)
        s = res['sync']
        self.assertEqual((s['status'], s['push'], s['remote'], s['ref']), ('pulled', 'pushed', 'origin', 'refs/heads/master'), s)
        master = git('-C', self.repo, 'rev-parse', 'master')
        self.assertEqual(self.remote_tip(), master)
        self.assertTrue(os.path.exists(os.path.join(self.repo, 'c.txt')))        # their change, in the checkout
        self.assertEqual(git('-C', self.repo, 'show', 'master:b.txt'), 'b')

    def test_diverged_base_is_joined_by_a_merge_commit(self):
        own = commit(self.repo, 'd.txt', 'd\n', msg='a direct commit on master')      # e.g. a knowledge commit
        self.theirs('c.txt', 'c\n')
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual((res['status'], res['sync']['status'], res['sync']['push']), ('merged', 'joined', 'pushed'), res)
        self.assertEqual(self.remote_tip(), git('-C', self.repo, 'rev-parse', 'master'))
        git('-C', self.repo, 'merge-base', '--is-ancestor', own, 'master')           # its sha kept: no rebase of base

    def test_conflicting_join_is_aborted_merges_locally_and_does_not_push(self):
        commit(self.repo, 'a.txt', 'ours\n')
        self.theirs('a.txt', 'theirs\n')
        before = self.remote_tip()
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual(res['status'], 'merged', res)
        s = res['sync']
        self.assertEqual((s['status'], s['files'], s['push']), ('conflict', ['a.txt'], 'skipped'), s)
        self.assertEqual(self.remote_tip(), before)
        self.assertEqual(git('-C', self.repo, 'status', '--porcelain'), '')         # no merge left half done
        self.assertEqual(git('-C', self.repo, 'show', 'master:a.txt'), 'ours')

    def test_push_after_a_train_that_lands_nothing(self):
        commit(self.repo, 'd.txt', 'd\n')
        res = self.train()
        self.assertEqual((res['status'], res['sync']['status'], res['sync']['push']), ('nothing', 'ahead', 'pushed'), res)
        self.assertEqual(self.remote_tip(), git('-C', self.repo, 'rev-parse', 'master'))

    def test_off_means_no_fetch_no_push(self):
        self.theirs('c.txt', 'c\n')
        before = self.remote_tip()
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train(sync=False)
        self.assertEqual(res['status'], 'merged', res)
        self.assertNotIn('sync', res)
        self.assertEqual(self.remote_tip(), before)
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'c.txt')))

    def test_unreachable_remote_and_no_remote(self):
        git('-C', self.repo, 'remote', 'set-url', 'origin', os.path.join(self.tmp.name, 'gone.git'))
        commit(self.wt, 'b.txt', 'b\n')
        res = self.train()
        self.assertEqual((res['status'], res['sync']['status'], res['sync']['push']), ('merged', 'fetch_failed', 'skipped'), res)
        git('-C', self.repo, 'remote', 'remove', 'origin')
        self.assertEqual(mergequeue.sync_in(worktrees.git, self.info), {'status': 'no_upstream'})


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
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        super().tearDown()

    def inst(self, i):
        return self.reg().data['instances'][i]

    def started(self):
        """R7216: an instance starts only with an item the daemon claimed for it; it is closed at once, so the
        instance holds what each test gives it (as when it started empty-handed)."""
        first = self.board.post('request', 'scripts', 'user', 'set-up item')['id']
        self.tick()
        a = self.rt.started()[0]['instance']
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
        self.assertEqual(sorted(secs), ['ff', 'poll', 'rebase', 'suite', 'total', 'wait'])
        self.assertEqual(secs['wait'], 0.0)                                 # ready and started in one tick
        # R5396: total is by Tick.wall (fake now + the tick's real run time), so a loaded machine adds a few tenths
        self.assertTrue(60.0 <= secs['total'] < 70.0, secs)
        self.assertNotIn('merging', self.inst(a))
        self.assertEqual(git('-C', self.repo, 'rev-parse', 'master'), tip)
        self.assertEqual(self.inst(a)['merge']['status'], 'merged')
        self.assertNotIn('merge_start', self.kinds(self.acts(2)))          # nothing left to land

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
        acts = self.acts(2)
        self.assertIn('merged', self.kinds(acts))
        sync = [e for e in acts if e['action'] == 'merge_sync']
        self.assertEqual((sync[0]['status'], sync[0]['push']), ('same', 'pushed'), sync)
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
        """R532 / R561: merged while the daemon restarted; merge_done never ran, no rewrites, stuck waits."""
        a, wt = self.started()
        tip0 = commit(wt, 'b.txt', 'b\n')
        commit(self.repo, 'c.txt', 'c\n')
        git('-C', wt, 'rebase', '-q', 'master')                            # what the lost thread had done
        new = git('-C', wt, 'rev-parse', 'HEAD')
        git('-C', self.repo, 'merge', '--ff-only', '-q', new)
        self.rt.finish(a)
        self.lose_merge(a, tip0)
        acts = self.tick()
        self.assertIn('merge_recovered', self.kinds(acts))
        self.assertNotIn('merge_lost', self.kinds(acts))
        self.assertEqual(self.inst(a)['merge']['status'], 'merged')
        self.assertEqual(mergequeue.load_rewrites(self.fam)[tip0], new)
        self.assertEqual(mergequeue.map_commits(tip0[:7], mergequeue.load_rewrites(self.fam)), new)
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

    def test_wait_on_a_commit_redone_in_another_branch_is_matched(self):
        """R465: the waited-for commit conflicted and landed only as another branch's conflict-fixed copy."""
        import subprocess
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        x = commit(wt, 'a.txt', 'branch side\n', msg='change a')
        self.waiting_item(a, x[:7])
        commit(self.repo, 'a.txt', 'master side\n')
        subprocess.run(['git', '-C', self.repo, 'cherry-pick', x], capture_output=True)
        write(os.path.join(self.repo, 'a.txt'), 'master side\nbranch side\n')
        git('-C', self.repo, 'add', 'a.txt')
        git('-C', self.repo, '-c', 'core.editor=true', 'cherry-pick', '--continue')
        y = git('-C', self.repo, 'rev-parse', 'master')
        t = self.tick_obj()
        t.wait_commits()
        self.assertIn('wait_commit_superseded', self.kinds(t.actions))
        self.assertEqual(mergequeue.map_commits(x[:7], mergequeue.load_rewrites(self.fam)), y)
        self.assertEqual(mergequeue.load_wait_state(self.fam).get('missing') or {}, {})

    def test_wait_matched_by_item_id_else_shown_missing(self):
        import time
        from brickyard.ui.views import Snapshot, _waiting
        from brickyard.ui.views import wait_short
        a, wt = self.started()
        self.now = time.time() - 100
        z = commit(wt, 'z.txt', 'z\n')[:7]      # still on its branch (not merged): shown missing, not released
        r1 = self.waiting_item(a, '1234567')     # never landed as such
        par = self.board.post('request', 'scripts', 'user', 'parent')['id']
        self.board.claim(par, 'scripts', a)
        r2 = self.board.post('request', 'scripts', 'scripts', f'do {z}', parent=par)['id']
        self.board.claim(r2, 'scripts', a)
        self.board.wait(r2, a, ['restart:daemon'], 'merged', commit=z)
        self.board.wait(par, a, ['children'], 'all done')
        y = commit(self.repo, 'd.txt', 'd\n', msg=f'{r1}: redone after a conflict')
        self.tick_obj().wait_commits()
        self.assertEqual(mergequeue.map_commits('1234567', mergequeue.load_rewrites(self.fam)), y)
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
        self.assertEqual(_waiting(snap, self.board.fold()[r1])['missing'], [])
        self.assertEqual(_waiting(snap, self.board.fold()[r2])['merge'], 'missing')
        self.assertEqual(_waiting(snap, self.board.fold()[r1])['merge'], 'merged')     # redone: its copy is on master

    def test_wait_on_a_dropped_commit_is_released_to_open(self):
        """R1963: the waited-for commit was dropped (`rebase --skip` in a conflict fix): on no branch, never on
        master. After the grace the wait is released back to open with a note, never settled to done."""
        import time
        a, wt = self.started()
        self.now = time.time() - 100
        x = commit(wt, 's.txt', 's\n')
        git('-C', wt, 'reset', '--hard', '-q', 'HEAD~1')       # the branch no longer holds it
        r = self.waiting_item(a, x[:7])
        self.tick_obj().wait_commits()
        self.assertEqual(self.board.fold()[r]['state'], 'claimed')     # grace
        self.now += 3600
        t = self.tick_obj()
        t.wait_commits()
        self.assertIn('wait_commit_lost_released', self.kinds(t.actions))
        it = self.board.fold()[r]
        self.assertEqual(it['state'], 'open')
        self.assertFalse(it.get('waiting'))
        self.assertTrue(any('rebase --skip' in (e.get('text') or '') for e in self.board.events()
                            if e.get('id') == r and e.get('op') == 'note'))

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

    def test_rewritten_sha_meets_restart_wait(self):
        rw = {'a' * 40: 'b' * 40}
        mergequeue.add_rewrites(self.fam, rw)
        self.assertEqual(mergequeue.map_commits('aaaaaaaaaa', mergequeue.load_rewrites(self.fam)), 'b' * 40)


if __name__ == '__main__':
    unittest.main()
