"""A member's machine (R9179, R14531 / R14574): the runner is retired into the daemon's executor (memberhome).

Here: the host side of a member's card worked on another machine (another folder here) -- claim over the API, the
card's ab/<id> worktree of the member's clone (memberhome.Repo), the remote `ab done` pushing only ab/<id> --, the
executor's self-update (memberhome.Home: host.code, api refusal, launcher, dependencies) and the `runner` shell."""
import json
import os
import subprocess
import sys
import time
import unittest

import pytest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import launcher, memberhome, members, remote  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from test_ui import ServerBase  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit_file(cwd, rel, text, msg):
    p = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(text)
    git(cwd, 'add', rel)
    git(cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)


def result(path, conclusion='did it', **more):
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(dict({'conclusion': conclusion, 'explain': 'the answer', 'basis': [{'fact': 'a fact', 'from': 'x.py:1'}],
                        'knowledge': 'none'}, **more), fh)


class MemberHostTest(ServerBase):
    """The host's side of a member's card: what an instance on the member's machine does with its AB_REMOTE file."""
    runtime = False

    def setUp(self):
        super().setUp()
        self.device = members.add(self.fdir, 'alice')
        got = members.add_machine(self.fdir, 'alice', 'box')       # R16747: the executor's own token
        self.tok, self.mid = got['token'], got['id']
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        # R9181: a hand-in with a branch needs the workload's code repo on the host (memberwork.merge_record)
        write_policy(self.fdir, dict(read_policy_raw(self.fdir),
                                     worktrees={'scripts': {'repo': os.path.join(self.tmp.name, 'host-repo')}}))
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time()
        reg.save()
        root = self.tmp.name
        self.origin = os.path.join(root, 'github.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', self.origin)
        seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', self.origin, seed)
        git(seed, 'checkout', '-q', '-b', 'master')
        commit_file(seed, '.brickyard/knowledge/k.md', 'knowledge\n', 'init')
        git(seed, 'push', '-q', 'origin', 'master')
        self.master0 = git(self.origin, 'rev-parse', 'master')
        self.home = os.path.join(root, 'member-machine', 'runner')
        self.hcfg = {'url': self.c.base, 'family': 'fam', 'token': self.tok}

    def card(self, title='a task for alice'):
        cid = self.board.post('request', 'scripts', 'user', title, 'do the thing')['id']
        code, res = self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[:2]
        self.assertEqual(code, 200, res)
        return cid

    def work(self, cid, act=None, repo=None, knowledge=None, hand_in=True):
        """One card the way an instance on the member's machine works it -> its AB_REMOTE settings."""
        inst = f'alice-pc-{cid}'
        remote.call(self.hcfg, '/api/member/claim', {'id': cid, 'instance': inst})
        repo = repo or memberhome.Repo(self.origin, self.home, env=memberhome.git_env(dict(self.hcfg)))
        repo.pull()
        wt = repo.worktree(cid)
        rcfg = dict(self.hcfg, instance=inst, clone=repo.path, worktree=wt, base=f'origin/{repo.base}')
        if knowledge:
            knowledge.pull()
            rcfg['knowledge'], rcfg['knowledge_base'] = knowledge.worktree(cid)
        if act:
            act(wt, cid, rcfg)
        if hand_in:
            path = os.path.join(self.tmp.name, f'{cid}-fields.json')
            result(path, f'{cid} done')
            remote.done(rcfg, cid, path)
        return rcfg

    @pytest.mark.always
    def test_code_card_pushes_its_branch_and_hands_in(self):
        cid = self.card()
        self.work(cid, lambda wt, c, r: commit_file(wt, 'src/x.py', 'x = 1\n', f'{c}: x'))
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        self.assertEqual(it['fields']['conclusion'], f'{cid} done')
        sha = git(self.origin, 'rev-parse', f'refs/heads/ab/{cid}')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertEqual(git(self.origin, 'rev-parse', 'master'), self.master0)     # master untouched
        self.assertEqual(it['instance'], f'm.alice.{self.mid}-alice-pc-{cid}')


class SelfUpdateTest(unittest.TestCase):
    """R14574 (R10306-1 / R10306-3 / R14214): the executor runs the clone's brickyard and restarts on new code the
    host names when no instance runs."""

    @classmethod
    def setUpClass(cls):       # one origin for the class: git is slow on Windows
        import tempfile
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.tmp.name
        cls.origin = os.path.join(root, 'github.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', cls.origin)
        cls.seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', cls.origin, cls.seed)
        git(cls.seed, 'checkout', '-q', '-b', 'master')
        os.makedirs(os.path.join(cls.seed, 'src', 'brickyard'))
        for rel, text in (('src/brickyard/memberhome.py', '# v1\n'),
                          ('pyproject.toml', '[project]\nname = "brickyard"\ndependencies = []\n')):
            with open(os.path.join(cls.seed, rel), 'w', encoding='utf-8') as fh:
                fh.write(text)
        git(cls.seed, 'add', '-A')
        git(cls.seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'v1')
        git(cls.seed, 'push', '-q', 'origin', 'master')
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        type(self).n += 1
        self.home = os.path.join(self.tmp.name, f'home{self.n}')
        self.cfg = memberhome.load_config(os.path.join(self.tmp.name, 'none.json'), {
            'url': 'http://127.0.0.1:9', 'family': 'fam', 'token': 'abm_x', 'repo': self.origin,
            'knowledge_repo': self.origin, 'home': self.home, 'poll_s': 0})     # poll_s: retired (R18251), still loads
        self.src = os.path.join(self.home, 'repo', 'src')
        self.out = []
        self.refuse = None        # a RemoteError the fake host raises
        self.calls = []
        mock.patch.object(memberhome, 'PKG_ROOT', self.src).start()
        self.addCleanup(mock.patch.stopall)

    def call(self, path, body):
        self.calls.append(path)
        if self.refuse:
            raise self.refuse
        return {'ready': [], 'held': [], 'member': 'alice', 'host': {}}

    @pytest.mark.always
    def test_supervise_starts_the_executor_on_the_clone_and_again_on_restart(self):
        calls = []

        def call(cmd, env, cwd):
            calls.append((cmd, env['PYTHONPATH'].split(os.pathsep)[0], env[launcher.ENV], cwd))
            return launcher.RESTART if len(calls) == 1 else 3
        argv = memberhome.executor_argv('cfg.json')
        self.assertEqual(memberhome.supervise(self.cfg, argv, call=call, out=self.out.append), 3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][-5:], ['-m', 'brickyard.daemon', 'executor', '--member', 'cfg.json'])
        self.assertEqual({c[1] for c in calls}, {self.src})
        self.assertEqual(calls[0][2:], (str(os.getpid()), self.home))     # R10306-4: the launcher's pid


class RunnerShellTest(unittest.TestCase):
    """R14574: `python -m brickyard.runner run` starts the executor's launcher on the same runner.json."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'runner.json')
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump({'url': 'http://h', 'family': 'fam', 'token': 'abm_x', 'home': self.tmp.name,
                       'heartbeat_s': 60, 'agent': ['x']}, fh)     # the runner's own keys still load


if __name__ == '__main__':
    unittest.main()
