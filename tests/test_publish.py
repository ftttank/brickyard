"""R1464: `ab publish` pushes only a Repos-to-change repo with a cloud remote, for a user's item, never forced,
privacy-scanned by the push thread's push_guard (R11624); diverged history is refused."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from brickyard import publish as pub  # noqa: E402
from polfile import write_policy  # noqa: E402

ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
           GIT_COMMITTER_EMAIL='t@example.com')


def g(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, encoding='utf-8', env=ENV)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def commit(repo, name, text, msg):
    with open(os.path.join(repo, name), 'w', encoding='utf-8') as fh:
        fh.write(text)
    g(repo, 'add', name)
    g(repo, 'commit', '-q', '-m', msg)
    return g(repo, 'rev-parse', 'HEAD')


ITEMS = {'R1': {'from': 'user', 'state': 'claimed', 'instance': 'i1', 'by': 'fam'},
         'R2': {'from': 'fam', 'state': 'claimed', 'instance': 'i1', 'by': 'fam', 'parent': 'R1'},
         'R3': {'from': 'daemon', 'state': 'claimed', 'instance': 'i1', 'by': 'fam'},
         'R4': {'from': 'user', 'state': 'claimed', 'instance': 'other', 'by': 'fam'}}


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.bare = os.path.join(t, 'remote.git')
        self.repo = os.path.join(t, 'proj')
        self.plan = os.path.join(t, 'plan')
        os.makedirs(self.plan)
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.bare], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'master', self.repo], check=True)
        g(self.repo, 'config', 'user.email', 'me@example.com')
        write_policy(self.plan, {'worktrees': {'fam': {'repo': self.repo, 'base': 'master'}}})
        cloud = mock.patch.object(pub, 'CLOUD_URL', re.compile(r'.'))   # the bare repo stands in for GitHub
        cloud.start()
        self.addCleanup(cloud.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def run_pub(self, item='R1', **kw):
        kw.setdefault('home', 'C:/Users/somebody')
        return pub.publish(self.plan, ITEMS, 'fam', 'i1', 'proj', item, **kw)

    def pushed_remote(self):
        """The remote's main holds local master's first commit (shared history, as origin does since R11310)."""
        tip = commit(self.repo, 'a.txt', 'one\n', 'c1')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        return tip

    def test_privacy_hit_stops_the_push(self):
        """R11624: the push thread's scan: home path forms, git user.email, push_guard.json's forbidden words."""
        old = self.pushed_remote()
        commit(self.repo, 'cfg.json', '{"dir": "C:\\\\Users\\\\somebody\\\\x"}\n', 'leaky')
        with self.assertRaisesRegex(pub.Refused, 'privacy scan'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'cfg.json', 'mail me@example.com\n', 'leaky 2')
        with self.assertRaisesRegex(pub.Refused, 'cfg.json'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'a.txt', 'see /c/Users/somebody/notes\n', 'c2')
        with self.assertRaisesRegex(pub.Refused, 'privacy scan'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'a.txt', 'the Secretfamily plan\n', 'c3')
        self.run_pub(dry_run=True)                    # no push_guard.json: the word is fine
        with open(os.path.join(self.plan, 'push_guard.json'), 'w', encoding='utf-8') as fh:
            fh.write('{"forbid": ["secretfamily"]}')
        with self.assertRaisesRegex(pub.Refused, 'secretfamily'):
            self.run_pub()
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), old)

    def test_never_forced(self):
        commit(self.repo, 'a.txt', 'one\n', 'c1')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        calls = []
        real = pub.git

        def spy(repo, *args, **kw):
            calls.append(args)
            return real(repo, *args, **kw)
        commit(self.repo, 'a.txt', 'two\n', 'c2')
        pub.publish(self.plan, ITEMS, 'fam', 'i1', 'proj', 'R1', run=spy, home='C:/Users/somebody')
        pushes = [c for c in calls if c[0] == 'push']
        self.assertEqual(len(pushes), 1)
        self.assertFalse(any(a.startswith(('-f', '--force', '+')) or ':+' in a for a in pushes[0]))


if __name__ == '__main__':
    unittest.main()
