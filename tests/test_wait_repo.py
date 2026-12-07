"""R9163: the lost-commit check of `restart:*` waits (Tick.wait_commits) looks dev shas up in the family's Code repo,
not in the run copy the daemon runs from: a mirror-built run copy ('Sync with upstream <sha>') never has them, so
every such wait was released back to open as 'commit lost'."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from brickyard.daemon import loaded  # noqa: E402
from polfile import write_policy  # noqa: E402


def g(repo, *args):
    return subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True, text=True).stdout.strip()


def put(repo, name, text, msg):
    os.makedirs(os.path.dirname(os.path.join(repo, name)) or repo, exist_ok=True)
    with open(os.path.join(repo, name), 'w', encoding='utf-8') as fh:
        fh.write(text)
    g(repo, 'add', '-A')
    g(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '-q', '-m', msg)
    return g(repo, 'rev-parse', 'HEAD')


def norm(p):
    return os.path.normcase(os.path.abspath(p)) if p else p


class WaitRepoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.dev, self.run_copy, self.plan = (os.path.join(t, n) for n in ('dev', 'stable', 'plan'))
        os.makedirs(self.plan)
        for r in (self.dev, self.run_copy):
            subprocess.run(['git', 'init', '-q', '-b', 'master', r], check=True)
        write_policy(self.plan, {'worktrees': {'fam': {'repo': self.dev, 'base': 'master'}}})
        self.a = put(self.dev, 'src/brickyard/core.py', 'v = 1\n', 'R1: first')

    def tearDown(self):
        self.tmp.cleanup()

    def test_mirror_built_run_copy_looks_up_in_the_dev_repo(self):
        put(self.run_copy, 'src/brickyard/core.py', 'v = 1\n', f'Sync with upstream {self.a[:7]}')
        pkg = os.path.join(self.run_copy, 'src', 'brickyard')
        self.assertEqual(norm(loaded.wait_repo(self.plan, start=pkg)), norm(self.dev))
        # its dev repo not found: can't tell, so nothing is checked (never released as lost)
        self.assertIsNone(loaded.wait_repo(os.path.join(self.tmp.name, 'nofam'), start=pkg))

    def test_run_copy_cloned_from_dev_and_dev_itself(self):
        subprocess.run(['git', 'clone', '-q', self.dev, os.path.join(self.tmp.name, 'clone')], check=True)
        clone = os.path.join(self.tmp.name, 'clone')
        self.assertEqual(norm(loaded.wait_repo(self.plan, start=os.path.join(clone, 'src', 'brickyard'))),
                         norm(self.dev))
        self.assertEqual(norm(loaded.wait_repo(self.plan, start=os.path.join(self.dev, 'src', 'brickyard'))),
                         norm(self.dev))
        # no Code repo has its HEAD and it is not a mirror build: the repo it runs from, as before
        own = os.path.join(self.tmp.name, 'own')
        subprocess.run(['git', 'init', '-q', '-b', 'master', own], check=True)
        put(own, 'src/brickyard/core.py', 'v = 9\n', 'other')
        self.assertEqual(norm(loaded.wait_repo(self.plan, start=os.path.join(own, 'src', 'brickyard'))), norm(own))


if __name__ == '__main__':
    unittest.main()
