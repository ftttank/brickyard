"""gittrack (board R188): `ab claim` records repo HEADs, `ab done` auto-commits leftovers and records the task's
commits; Rewind names them; the commit-msg hook wants a task id in agent commits. Temp git repos only."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, 'src')
sys.path.insert(0, SRC)

from brickyard import gittrack  # noqa: E402
from brickyard.board import Board  # noqa: E402

sys.path.insert(0, HERE)
from test_board import fields  # noqa: E402

HOOK = os.path.join(ROOT, '.githooks', 'commit-msg')
CLEAN_ENV = ('AB_REPOS', 'AB_DAEMON', 'AB_INSTANCE', 'AB_WORKLOAD', 'AB_BOARD', 'AB_CONFIG', 'AB_GIT', 'AB_PLAN_DIR',
             'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')


def run(args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True, encoding='utf-8')


@unittest.skipUnless(shutil.which('git'), 'git not installed')
class GitTrackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, 'repo')
        self.board = os.path.join(self.tmp.name, '_board')
        os.makedirs(self.repo)
        self.env = {k: v for k, v in os.environ.items() if k not in CLEAN_ENV}
        self.env['PYTHONPATH'] = SRC
        for args in (['init', '-q'], ['config', 'user.name', 't'], ['config', 'user.email', 't@example.invalid'],
                     ['config', 'commit.gpgsign', 'false'], ['config', 'core.hooksPath', os.devnull]):
            self.git(*args)
        self.write('a.txt', 'one\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'init')
        Board(self.board).ensure()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        r = run(['git', '-C', self.repo] + list(args), env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def write(self, name, text):
        with open(os.path.join(self.repo, name), 'w', encoding='utf-8') as fh:
            fh.write(text)

    def ab(self, *args, repos=True):
        env = dict(self.env)
        if repos:
            env['AB_REPOS'] = self.repo
        r = run([sys.executable, '-m', 'brickyard', '--board', self.board, '--as', 'w', '--instance', 'i1']
                + list(args), cwd=self.tmp.name, env=env)
        return r.returncode, (r.stdout + r.stderr).strip()

    def item(self, iid):
        return Board(self.board).fold()[iid]

    def test_claim_and_done_record_the_task_commits(self):
        rid = Board(self.board).post('request', 'w', 'user', 'fix it')['id']
        other = Board(self.board).post('request', 'w', 'user', 'other')['id']
        base = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.ab('claim', rid)[0], 0)
        self.assertEqual(list(self.item(rid)['git_base'].values()), [base])
        self.write('a.txt', 'two\n')
        self.git('commit', '-qam', f'{rid}: first part')
        self.write('b.txt', 'x\n')
        self.git('add', 'b.txt')
        self.git('commit', '-qm', f'{other}: not mine')     # another task's commit in the same range
        self.write('c.txt', 'left over\n')                  # never committed by the instance
        code, out = self.ab('done', rid, *fields(self.board), '--qa')
        self.assertEqual(code, 0, out)
        self.assertIn('2 commits recorded', out)
        subs = [s for _, s in next(iter(self.item(rid)['commits'].values()))]
        self.assertEqual(subs[0], f'{rid}: first part')
        self.assertTrue(subs[1].startswith(f'{rid}: (auto)'))
        self.assertEqual(self.git('status', '--porcelain'), '')
        code, out = self.ab('show', rid)
        self.assertIn(f'{rid}: first part', out)

    def test_wait_records_the_task_commits(self):
        """R2708: a task delivered by `ab wait --on merges:1` is settled to done by the board; its commits must
        still be recorded, else Rewind finds none."""
        rid = Board(self.board).post('request', 'w', 'user', 'fix it')['id']
        self.assertEqual(self.ab('claim', rid)[0], 0)
        self.write('a.txt', 'two\n')
        self.git('commit', '-qam', f'{rid}: the fix')
        code, out = self.ab('wait', rid, '--on', 'merges:1', '--deadline', '2d', *fields(self.board))
        self.assertEqual(code, 0, out)
        it = self.item(rid)
        self.assertEqual(it['state'], 'done')
        self.assertEqual([s for _, s in next(iter(it['commits'].values()))], [f'{rid}: the fix'])

    def test_done_asks_once_when_the_change_may_overturn_the_goal(self):
        """R13580 (R13319): a card whose commits remove a function the plan's Direction names, or whose result
        names a flow the Goal describes in prose, is refused once with those lines; sent again it goes through."""
        fam = os.path.join(self.tmp.name, 'fam')        # the code repo sits outside the plan dir
        self.board = os.path.join(fam, '_board')
        Board(self.board).ensure()
        with open(os.path.join(fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# P\n\n## Goal\n评论文走逐字主张 → 双人取严 → 脚本把关。\n\n## Direction\n'
                     '- 合并靠 `merge_two` 取严（R1）\n')
        self.write('m.py', 'def merge_two(a, b):\n    return max(a, b)\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'base')
        rid = Board(self.board).post('request', 'w', 'user', 'one judge')['id']
        self.assertEqual(self.ab('claim', rid)[0], 0)
        self.write('m.py', 'def judge(a):\n    return a\n')
        self.git('commit', '-qam', f'{rid}: one judge')
        args = fields(self.board, explain='一个 AI 任务取代了双人取严')
        code, out = self.ab('done', rid, *args, '--qa')
        self.assertNotEqual(code, 0)
        self.assertIn('task_plan.md:4 (Goal) touches 双人取严', out)
        self.assertIn('task_plan.md:7 (Direction) touches merge_two', out)
        code, out = self.ab('done', rid, *args, '--qa')
        self.assertEqual(code, 0, out)
        rid2 = Board(self.board).post('request', 'w', 'user', 'other')['id']      # touches no goal line
        self.assertEqual(self.ab('claim', rid2)[0], 0)
        self.write('a.txt', 'three\n')
        self.git('commit', '-qam', f'{rid2}: other')
        code, out = self.ab('done', rid2, *fields(self.board), '--qa')
        self.assertEqual(code, 0, out)

    def test_no_autocommit_and_no_repos(self):
        rid = Board(self.board).post('request', 'w', 'user', 'a')['id']
        self.ab('claim', rid)
        self.write('c.txt', 'mine? no\n')
        code, out = self.ab('done', rid, *fields(self.board), '--qa', '--no-autocommit')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.item(rid)['commits'], {})
        self.assertIn('c.txt', self.git('status', '--porcelain'))
        rid2 = Board(self.board).post('request', 'w', 'user', 'b')['id']
        self.ab('claim', rid2, repos=False)                 # no AB_REPOS: nothing tracked, nothing committed
        code, out = self.ab('done', rid2, *fields(self.board), '--qa', repos=False)
        self.assertEqual(code, 0, out)
        self.assertNotIn('git_base', self.item(rid2))
        self.assertNotIn('commits', self.item(rid2))
        self.assertIn('c.txt', self.git('status', '--porcelain'))

    def test_shared_repo_leftovers_not_swept(self):
        mine = Board(self.board).post('request', 'w', 'user', 'mine')['id']
        theirs = Board(self.board).post('request', 'w', 'user', 'theirs')['id']
        self.ab('claim', mine)
        env = dict(self.env, AB_REPOS=self.repo)
        r = run([sys.executable, '-m', 'brickyard', '--board', self.board, '--as', 'w', '--instance', 'i2',
                 'claim', theirs], cwd=self.tmp.name, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write('a.txt', 'mine\n')
        self.git('commit', '-qam', f'{mine}: done properly')
        self.write('wip.txt', "i2's work in progress\n")
        code, out = self.ab('done', mine, *fields(self.board), '--qa')
        self.assertEqual(code, 0, out)
        self.assertIn('another instance works in this repo', out)
        self.assertIn('wip.txt', self.git('status', '--porcelain'))
        subs = [s for _, s in next(iter(self.item(mine)['commits'].values()))]
        self.assertEqual(subs, [f'{mine}: done properly'])

    def test_rebased_base_falls_back_to_id_in_subject(self):
        rid = Board(self.board).post('request', 'w', 'user', 'a')['id']
        self.ab('claim', rid)
        self.write('a.txt', 'three\n')
        self.git('commit', '-qam', f'{rid}: change')
        self.git('checkout', '-q', '--orphan', 'fresh')     # base is no longer an ancestor of HEAD
        self.git('commit', '-qm', f'{rid}: redone on a new root')
        cs = gittrack.task_commits(self.repo, self.item(rid)['git_base'][self.repo], rid)
        self.assertEqual([s for _, s in cs], [f'{rid}: redone on a new root'])

    def test_git_errors_never_fail_claim(self):
        rid = Board(self.board).post('request', 'w', 'user', 'a')['id']
        env_repo = os.path.join(self.tmp.name, 'empty')
        os.makedirs(env_repo)
        init = run(['git', 'init', '-q', env_repo], env=self.env)   # a repo without any commit
        self.assertEqual(init.returncode, 0, init.stderr)
        r = run([sys.executable, '-m', 'brickyard', '--board', self.board, '--as', 'w', '--instance', 'i1',
                 'claim', rid], cwd=self.tmp.name, env=dict(self.env, AB_REPOS=env_repo))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('git_error', self.item(rid), r.stdout + r.stderr)    # R13020: say what the claim saw

    def test_git_that_fails_to_run_is_a_git_error_not_silence(self):
        """R13020: git timing out (or failing other than 'not a git repository') while finding a tracked repo's
        root is recorded as git_error, not taken for 'no repo here'."""
        with mock.patch.object(gittrack.subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 60)):
            out = gittrack.at_claim({'AB_REPOS': self.repo})
        self.assertIn('git_error', out)

    def test_a_folder_outside_any_repo_is_quietly_not_tracked(self):
        outside = tempfile.mkdtemp()
        try:
            if gittrack.toplevel(outside) is not None:
                self.skipTest('the temp folder sits inside a git repo here')
            self.assertEqual(gittrack.at_claim({'AB_REPOS': outside}), {})
        finally:
            os.rmdir(outside)

    @unittest.skipUnless(shutil.which('sh'), 'sh not on PATH')
    def test_commit_msg_hook(self):
        msg = os.path.join(self.tmp.name, 'MSG')

        def hook(subject, agent=True):
            with open(msg, 'w', encoding='utf-8') as fh:
                fh.write(f'# comment\n{subject}\n\nbody\n')
            env = dict(self.env)
            if agent:
                env['AB_INSTANCE'] = 'i1'
            return run(['sh', HOOK, msg], env=env).returncode

        self.assertEqual(hook('R12: fix'), 0)
        self.assertEqual(hook('fix the parser (I7)'), 0)
        self.assertEqual(hook('Merge branch x'), 0)
        self.assertNotEqual(hook('fix the parser'), 0)
        self.assertNotEqual(hook('R12x: no'), 0)
        self.assertEqual(hook('fix the parser', agent=False), 0)     # people are not checked


if __name__ == '__main__':
    unittest.main()
