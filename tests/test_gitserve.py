"""R11547-1: the host's git service for members (brickyard.gitserve): the code and knowledge repositories as git
remotes under the console's address, member token in a header, a namespace per member, push only held cards."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import gitserve, members, memberwork  # noqa: E402
from brickyard.board_base import Worker  # noqa: E402
from test_ui import ServerBase  # noqa: E402


def git(cwd, *args, env=None, check=True):
    p = subprocess.run(['git', *args], cwd=cwd, capture_output=True, text=True, env=env)
    if check and p.returncode:
        raise AssertionError(f'git {args}: {p.stderr}')
    return p if not check else p.stdout.strip()


def commit_file(cwd, rel, text, msg):
    p = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(text)
    git(cwd, 'add', rel)
    git(cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)
    return git(cwd, 'rev-parse', 'HEAD')


class GitServeTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.device = members.add(self.fdir, 'alice')
        got = members.add_machine(self.fdir, 'alice', 'box')       # R16747: the executor's own token
        self.tok, self.mid = got['token'], got['id']
        self.bob = members.add(self.fdir, 'bob.b')
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744: bob's code is not taken (the default)
        root = self.tmp.name
        # the owner's code repository: master, an instance branch, an old history on refs/dev/master
        self.host = os.path.join(root, 'host-repo')
        git(root, 'init', '-q', '-b', 'master', self.host)
        self.master = commit_file(self.host, 'a.txt', 'a\n', 'init')
        git(self.host, 'checkout', '-q', '-b', 'scripts/abc12345')
        commit_file(self.host, 'b.txt', 'b\n', 'instance work')
        git(self.host, 'checkout', '-q', '--orphan', 'dev')
        self.dev = commit_file(self.host, 'secret.txt', 'old\n', 'old history')
        git(self.host, 'update-ref', 'refs/dev/master', self.dev)
        git(self.host, 'checkout', '-q', 'master')
        git(self.host, 'branch', '-q', '-D', 'dev')
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        write_policy(self.fdir, dict(read_policy_raw(self.fdir), worktrees={'scripts': {'repo': self.host}}))
        # the family's knowledge repository (<plan folder>/.brickyard), a card branch beside its master
        self.krepo = os.path.join(self.fdir, '.brickyard')
        git(root, 'init', '-q', '-b', 'master', self.krepo)
        commit_file(self.krepo, 'knowledge/k.md', 'k\n', 'k')
        git(self.krepo, 'branch', 'card/R1')
        self.url = self.c.base
        self.env = gitserve.auth_env(self.url, self.tok)
        self.code = gitserve.remote_url(self.url, 'fam', 'code')

    def tearDown(self):
        # R13789: the server's handler threads are daemon threads (server_close does not join them). A client that
        # has its answer (test_refusals reads 300 bytes and closes) can still have the transfer's git http-backend
        # child running in host-repo; on Windows removing the temp folder then fails (WinError 32 on .git). Each
        # transfer holds a slot until its child has exited: take them all before removing the repositories.
        for _ in range(gitserve.MAX_PROCS):
            self.srv.git_slots.acquire()
        super().tearDown()

    def held_card(self):
        cid = self.board.post('request', 'scripts', 'user', 'a task', 'do it')['id']
        self.board.assign(cid, 'alice', 'ui')
        memberwork.claim(self.fdir, Worker('alice', self.mid), cid, 'pc')
        return cid

    def ls(self, url, env=None):
        return sorted(l.split('\t')[1] for l in git(self.tmp.name, 'ls-remote', url, env=env or self.env).splitlines())


    def test_push_only_a_held_card_into_the_members_own_place(self):
        cid = self.held_card()
        other = self.board.post('request', 'scripts', 'user', 'not held', '')['id']
        dst = os.path.join(self.tmp.name, 'clone')
        git(self.tmp.name, 'clone', '-q', self.code, dst, env=self.env)
        sha = commit_file(dst, 'x.txt', 'x\n', f'{cid}: x')
        # R13105: every check names its step and carries git's stderr: the full run keeps only the end of the
        # output, so a failure there has to say by itself which step failed and why
        p = git(dst, 'push', 'origin', f'HEAD:refs/heads/ab/{cid}', env=self.env, check=False)
        self.assertEqual(p.returncode, 0, f'push of the held card: {p.stderr[-500:]!r}')
        self.assertEqual(git(self.host, 'rev-parse', f'refs/namespaces/m-alice/refs/heads/ab/{cid}'), sha,
                         'the pushed card branch is in the member\'s namespace')
        self.assertEqual(git(self.host, 'branch', '--list', 'ab/*'), '',
                         'the card branch is not among the host\'s own branches')
        self.assertEqual(git(self.host, 'rev-parse', 'master'), self.master, 'host master after the push')
        for ref in ('refs/heads/master', f'refs/heads/ab/{other}', 'refs/tags/v1'):
            p = git(dst, 'push', 'origin', f'HEAD:{ref}', env=self.env, check=False)
            self.assertNotEqual(p.returncode, 0, f'push to {ref} succeeded: {p.stderr[-500:]!r}')
            self.assertIn('you may push only refs/heads/ab/<id>', p.stderr,
                          f'push to {ref}: refused for another reason: {p.stderr[-500:]!r}')
        p = git(dst, 'push', 'origin', f':refs/heads/ab/{cid}', env=self.env, check=False)
        self.assertNotEqual(p.returncode, 0, f'deleting the card branch succeeded: {p.stderr[-500:]!r}')
        self.assertEqual(git(self.host, 'rev-parse', 'master'), self.master, 'host master after the refusals')
        refs = self.ls(self.code)
        self.assertIn(f'refs/heads/ab/{cid}', refs, f'alice\'s refs after the refusals: {refs}')
        # another member sees none of it
        refs = self.ls(self.code, gitserve.auth_env(self.url, self.bob))
        self.assertEqual(refs, ['HEAD', 'refs/heads/master'], 'bob sees only the base branch')

    def test_code_is_refused_and_knowledge_taken_without_the_switch(self):
        """R16744 (R16155-1): a member who may not contribute code: no code push, their knowledge push as before."""
        cid = self.board.post('request', 'scripts', 'user', 'a task', 'do it')['id']
        self.board.assign(cid, 'bob.b', 'ui')
        env = gitserve.auth_env(self.url, members.add(self.fdir, 'bob.b', device='box', role='executor'))
        bid = next(r['id'] for r in members.listing(self.fdir) if (r['name'], r['role']) == ('bob.b', 'executor'))
        memberwork.claim(self.fdir, Worker('bob.b', bid), cid, 'pc')
        for which in ('code', 'knowledge'):
            dst = os.path.join(self.tmp.name, 'bob-' + which)
            git(self.tmp.name, 'clone', '-q', gitserve.remote_url(self.url, 'fam', which), dst, env=env)
            commit_file(dst, 'b.md', 'b\n', f'{cid}: b')
            p = git(dst, 'push', 'origin', f'HEAD:refs/heads/ab/{cid}', env=env, check=False)
            self.assertEqual(p.returncode == 0, which == 'knowledge', f'{which}: {p.stderr[-500:]!r}')


if __name__ == '__main__':
    unittest.main()
