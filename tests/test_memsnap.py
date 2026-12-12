"""R1172: the daemon's periodic git snapshot of <root>/*/memory/** (brickyard.memsnap). Temp dirs only."""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'src'))

from brickyard import memsnap  # noqa: E402
from brickyard.daemon.core import Tick  # noqa: E402
from brickyard.daemon.policy import load_policy  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402

NOW = 1_800_000_000.0


def git(root, *args):
    return subprocess.run(['git', '-C', root] + list(args), stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding='utf-8').stdout


def write(path, text='x'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, 'projects')
        for p in ('C--Downloads', 'D--game'):
            write(os.path.join(self.root, p, 'memory', 'MEMORY.md'), f'- {p}\n')
            write(os.path.join(self.root, p, 'abc-session.jsonl'), '{"transcript": 1}\n')
            write(os.path.join(self.root, p, 'abc-session', 'subagents', 'x.jsonl'), '{}\n')
        write(os.path.join(self.root, 'C--Downloads', 'memory', 'sub', 'deep.md'), 'deep\n')
        write(os.path.join(self.root, 'loose.txt'), 'top-level file\n')

    def tracked(self):
        return sorted(git(self.root, 'ls-files').splitlines())


class TestSnapshot(Base):
    def test_first_run_inits_and_commits_only_memory(self):
        res = memsnap.snapshot(self.root, NOW)
        self.assertEqual(res['status'], 'committed')
        self.assertTrue(res['created'])
        self.assertEqual(self.tracked(), ['.gitignore', 'C--Downloads/memory/MEMORY.md',
                                          'C--Downloads/memory/sub/deep.md', 'D--game/memory/MEMORY.md'])
        self.assertTrue(git(self.root, 'log', '-1', '--format=%s').startswith('memory snapshot '))
        self.assertEqual(git(self.root, 'remote').strip(), '')

    def test_unchanged_then_change_commits_again(self):
        memsnap.snapshot(self.root, NOW)
        self.assertEqual(memsnap.snapshot(self.root, NOW + 60)['status'], 'unchanged')
        write(os.path.join(self.root, 'D--game', 'memory', 'new.md'), 'n\n')
        write(os.path.join(self.root, 'D--game', 'other-session.jsonl'), '{}\n')
        res = memsnap.snapshot(self.root, NOW + 120)
        self.assertEqual((res['status'], res['n']), ('committed', 1))
        self.assertIn('D--game/memory/new.md', self.tracked())
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '2')

    def test_deleted_memory_file_is_committed_as_deletion(self):
        memsnap.snapshot(self.root, NOW)
        os.remove(os.path.join(self.root, 'D--game', 'memory', 'MEMORY.md'))
        self.assertEqual(memsnap.snapshot(self.root, NOW + 60)['status'], 'committed')
        self.assertNotIn('D--game/memory/MEMORY.md', self.tracked())

    def test_non_memory_staged_path_refuses_and_resets(self):
        # someone replaced the ignore rules: transcripts would be staged
        os.makedirs(self.root, exist_ok=True)
        write(os.path.join(self.root, '.gitignore'), '# nothing ignored\n')
        res = memsnap.snapshot(self.root, NOW)
        self.assertEqual(res['status'], 'refused')
        self.assertIn('C--Downloads/abc-session.jsonl', res['bad'])
        self.assertEqual(git(self.root, 'diff', '--cached', '--name-only').strip(), '')
        self.assertEqual(git(self.root, 'rev-parse', '--verify', '-q', 'HEAD').strip(), '')
        # with a HEAD too
        write(os.path.join(self.root, '.gitignore'), memsnap.GITIGNORE)
        self.assertEqual(memsnap.snapshot(self.root, NOW)['status'], 'committed')
        write(os.path.join(self.root, '.gitignore'), memsnap.GITIGNORE + '!/*/*.jsonl\n')
        self.assertEqual(memsnap.snapshot(self.root, NOW + 60)['status'], 'refused')
        self.assertEqual(git(self.root, 'diff', '--cached', '--name-only').strip(), '')
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '1')

    def test_never_uses_an_enclosing_repo(self):
        subprocess.run(['git', 'init', '-q', self.tmp], check=True, capture_output=True)
        res = memsnap.snapshot(self.root, NOW)        # inits its own repo at root
        self.assertEqual(res['status'], 'committed')
        self.assertTrue(os.path.isdir(os.path.join(self.root, '.git')))
        self.assertEqual(git(self.tmp, 'rev-parse', '--verify', '-q', 'HEAD').strip(), '')

    def test_missing_root(self):
        self.assertEqual(memsnap.snapshot(os.path.join(self.tmp, 'nope'), NOW)['status'], 'missing')


class TestTickSnapshot(Base):
    def tick(self, reg, pol, rt=None, now=NOW, dry=False):
        t = Tick.__new__(Tick)
        t.reg, t.now, t.dry, t.pol = reg, now, dry, pol
        t.rt = rt or types.SimpleNamespace()
        return t

    def test_period_and_logging(self):
        fdir = os.path.join(self.tmp, 'fam')
        os.makedirs(fdir)
        reg = Registry(fdir)
        pol = {'memory_snapshot_root': self.root, 'memory_snapshot_every': 3600.0}
        self.tick(reg, pol).memory_snapshot()
        self.assertEqual(reg.data['memory_snapshot_t'], NOW)
        acts = [a for a in reg.actions() if a['action'].startswith('memory_snapshot')]
        self.assertEqual([(a['action'], a['status']) for a in acts], [('memory_snapshot', 'committed')])
        write(os.path.join(self.root, 'D--game', 'memory', 'n.md'))
        self.tick(reg, pol, now=NOW + 600).memory_snapshot()          # inside the period: nothing
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '1')
        self.tick(reg, pol, now=NOW + 3600).memory_snapshot()
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '2')
        self.tick(reg, pol, now=NOW + 7200).memory_snapshot()         # unchanged: not logged
        self.assertEqual(len([a for a in reg.actions() if a['action'] == 'memory_snapshot']), 2)

    def test_unchanged_memory_runs_no_git(self):
        # R14207 (R14145-2): the period is only how often at most; with no memory file changed (stat fingerprint)
        # the snapshot is not even attempted
        fdir = os.path.join(self.tmp, 'fam')
        os.makedirs(fdir)
        reg = Registry(fdir)
        pol = {'memory_snapshot_root': self.root, 'memory_snapshot_every': 3600.0}
        self.tick(reg, pol).memory_snapshot()
        self.assertTrue(reg.data['memory_snapshot_fp'])
        orig = memsnap.snapshot
        memsnap.snapshot = lambda root, now=None: self.fail('git ran for unchanged memory')
        try:
            self.tick(reg, pol, now=NOW + 3600).memory_snapshot()
        finally:
            memsnap.snapshot = orig
        write(os.path.join(self.root, 'D--game', 'memory', 'new.md'))
        self.tick(reg, pol, now=NOW + 7200).memory_snapshot()
        self.assertEqual(git(self.root, 'rev-list', '--count', 'HEAD').strip(), '2')

    def test_root_resolution(self):
        fdir = os.path.join(self.tmp, 'fam')
        os.makedirs(fdir)
        reg = Registry(fdir)
        rt = types.SimpleNamespace(memory_snapshot_root=lambda: self.root)
        self.assertEqual(os.environ.get('AB_MEMORY_SNAPSHOT'), '0')   # conftest: adapter default off in tests
        self.assertEqual(self.tick(reg, {'memory_snapshot_root': None}, rt).memory_snapshot_root(), '')
        self.assertEqual(self.tick(reg, {'memory_snapshot_root': ''}, rt).memory_snapshot_root(), '')
        self.assertEqual(self.tick(reg, {'memory_snapshot_root': False}, rt).memory_snapshot_root(), '')
        os.environ['AB_MEMORY_SNAPSHOT'] = '1'
        try:
            self.assertEqual(self.tick(reg, {'memory_snapshot_root': None}, rt).memory_snapshot_root(), self.root)
        finally:
            os.environ['AB_MEMORY_SNAPSHOT'] = '0'
        self.tick(reg, {'memory_snapshot_root': self.root}, dry=True).memory_snapshot()   # dry run: nothing
        self.assertFalse(os.path.isdir(os.path.join(self.root, '.git')))

    def test_git_error_is_logged_not_raised(self):
        fdir = os.path.join(self.tmp, 'fam')
        os.makedirs(fdir)
        reg = Registry(fdir)
        orig = memsnap.snapshot
        memsnap.snapshot = lambda root, now=None: (_ for _ in ()).throw(memsnap.SnapshotError('boom'))
        try:
            self.tick(reg, {'memory_snapshot_root': self.root}).memory_snapshot()
        finally:
            memsnap.snapshot = orig
        self.assertEqual([a['action'] for a in reg.actions()], ['memory_snapshot_error'])

    def test_policy_defaults(self):
        fdir = os.path.join(self.tmp, 'fam')
        os.makedirs(fdir)
        pol = load_policy(fdir)
        self.assertIsNone(pol['memory_snapshot_root'])
        self.assertEqual(pol['memory_snapshot_every'], 3600.0)


class TestClaudeAdapterRoot(unittest.TestCase):
    def test_default_root(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'adapters', 'claude_code'))
        import runtime_claude
        rt = runtime_claude.ClaudeRuntime.__new__(runtime_claude.ClaudeRuntime)
        self.assertEqual(rt.memory_snapshot_root(),
                         os.path.join(os.path.expanduser('~'), '.claude', 'projects'))


if __name__ == '__main__':
    unittest.main()
