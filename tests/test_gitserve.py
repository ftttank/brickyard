"""R11547-1: the host's git service for members (brickyard.gitserve): the code and knowledge repositories as git
remotes under the console's address, member token in a header, a namespace per member, push only held cards."""
import http.client
import os
import select
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import gitserve, members, memberwork  # noqa: E402
from brickyard.ui.server import make_server  # noqa: E402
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
        self.tok = members.add(self.fdir, 'alice')
        self.bob = members.add(self.fdir, 'bob.b')
        members.enable(self.fdir)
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

    def held_card(self, member='alice'):
        cid = self.board.post('request', 'scripts', 'user', 'a task', 'do it')['id']
        self.board.assign(cid, member, 'ui')
        memberwork.claim(self.fdir, member, cid, 'pc')
        return cid

    def ls(self, url, env=None):
        return sorted(l.split('\t')[1] for l in git(self.tmp.name, 'ls-remote', url, env=env or self.env).splitlines())

    def test_member_sees_only_the_base_branch(self):
        self.assertEqual(self.ls(self.code), ['HEAD', 'refs/heads/master'])
        dst = os.path.join(self.tmp.name, 'clone')
        git(self.tmp.name, 'clone', '-q', self.code, dst, env=self.env)
        self.assertEqual(git(dst, 'rev-parse', 'HEAD'), self.master)
        self.assertEqual(git(dst, 'rev-parse', '--abbrev-ref', 'HEAD'), 'master')
        # the old history is not reachable from what the member sees: asking for it by sha is refused
        p = git(dst, 'fetch', 'origin', self.dev, env=self.env, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(self.dev, git(dst, 'rev-list', '--all'))
        # the base copy follows the host's master at each fetch
        new = commit_file(self.host, 'c.txt', 'c\n', 'more')
        git(dst, 'pull', '-q', '--ff-only', env=self.env)
        self.assertEqual(git(dst, 'rev-parse', 'HEAD'), new)

    def test_knowledge_repository_is_served_the_same_way(self):
        url = gitserve.remote_url(self.url, 'fam', 'knowledge')
        self.assertEqual(self.ls(url), ['HEAD', 'refs/heads/master'])
        dst = os.path.join(self.tmp.name, 'kclone')
        git(self.tmp.name, 'clone', '-q', url, dst, env=self.env)
        self.assertTrue(os.path.isfile(os.path.join(dst, 'knowledge', 'k.md')))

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

    def test_no_held_card_no_push(self):
        dst = os.path.join(self.tmp.name, 'clone')
        git(self.tmp.name, 'clone', '-q', self.code, dst, env=self.env)
        commit_file(dst, 'x.txt', 'x\n', 'x')
        p = git(dst, 'push', 'origin', 'HEAD:refs/heads/ab/R1', env=self.env, check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('holds no card', p.stderr)

    def test_refusals(self):
        # R12659: every check names its step and carries git's stderr / the HTTP body, so a failure in the full
        # run (where only the last 1000 characters of output are kept) says which step and why
        env = dict(self.env, GIT_CONFIG_COUNT='0')          # no token
        p = git(self.tmp.name, 'ls-remote', self.code, env=env, check=False)
        self.assertNotEqual(p.returncode, 0, f'no token: ls-remote succeeded: {p.stdout!r}')
        members.revoke(self.fdir, 'alice')
        p = git(self.tmp.name, 'ls-remote', self.code, env=self.env, check=False)
        self.assertNotEqual(p.returncode, 0, f'revoked token: ls-remote succeeded: {p.stdout!r}')

        def check(step, path, headers, want):
            req = urllib.request.Request(self.url + path, headers=headers)
            try:
                with urllib.request.urlopen(req) as r:    # R13206: no time limit (a loaded full run is slow)
                    code, body = r.status, r.read(300)
            except urllib.error.HTTPError as e:
                code, body = e.code, e.read(300)
                e.close()
            self.assertEqual(code, want, f'{step}: {body!r}')
        auth = {'Authorization': 'Bearer ' + self.bob, 'X-AB-Member': '1'}
        refs = '/git/fam/code/info/refs?service=git-upload-pack'
        check('the owner', refs, {'Authorization': auth['Authorization']}, 403)
        check('the dumb protocol', '/git/fam/code/info/refs', auth, 403)
        check('a dumb file path', '/git/fam/code/objects/info/packs', auth, 404)
        check('member bob', refs, auth, 200)
        members.disable(self.fdir)
        check('cooperate off', refs, auth, 403)

    def test_transfer_slots_are_per_server(self):
        """R13206: a console server counts only its own git transfers. Another server in the same process (the full
        run starts many) with all its slots taken does not make this one answer 503."""
        other = make_server(self.fdir, port=0)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        host, port = other.server_address[:2]
        auth = {'Authorization': 'Bearer ' + self.bob, 'X-AB-Member': '1'}
        conns = []
        try:
            # MAX_PROCS fetches on the other server that send their headers and never their body: each holds a slot
            for _ in range(gitserve.MAX_PROCS):
                c = http.client.HTTPConnection(host, port)
                c.putrequest('POST', '/git/fam/code/git-upload-pack')
                for k, v in dict(auth, **{'Content-Type': 'application/x-git-upload-pack-request',
                                          'Content-Length': '100'}).items():
                    c.putheader(k, v)
                c.endheaders()
                conns.append(c)
            # R13362: wait until the held fetches hold every slot, and only then ask for the 503. A request sent
            # before that can take the last slot first (the held fetches take theirs in server threads, later
            # under load): that held fetch is answered 503 and the slots never fill. A held fetch answered at all
            # fails the test here instead of waiting for a full server that never comes.
            while other.git_slots._value:
                for c in conns:
                    if select.select([c.sock], [], [], 0)[0]:
                        r = c.getresponse()
                        self.fail(f'a held fetch was answered {r.status}: {r.read(300)!r}')
                time.sleep(0.05)
            req = urllib.request.Request(
                f'http://{host}:{port}/git/fam/code/info/refs?service=git-upload-pack', headers=auth)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req).close()
            cm.exception.close()
            self.assertEqual(cm.exception.code, 503, 'the other server with every slot held')
            p = git(self.tmp.name, 'ls-remote', self.code, env=self.env, check=False)
            self.assertEqual(p.returncode, 0, f'this server while the other is full: {p.stderr[-500:]!r}')
        finally:
            for c in conns:     # the held fetches get their (bad) body: git answers an error and exits
                try:
                    c.send(b'0' * 100)
                except OSError:
                    pass
                c.close()
            # the held transfers end (their git children exit) before tearDown removes the repositories
            for _ in range(gitserve.MAX_PROCS):
                other.git_slots.acquire()
            other.shutdown()
            other.server_close()

    def test_namespace_names(self):
        self.assertEqual(gitserve.namespace('alice'), 'm-alice')
        self.assertEqual(gitserve.namespace('a.b_c'), 'm-a_2eb_5fc')
        self.assertNotEqual(gitserve.namespace('a.b'), gitserve.namespace('a_b'))


if __name__ == '__main__':
    unittest.main()
