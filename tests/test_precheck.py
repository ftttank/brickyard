"""R2222: `ab precheck` picks the guard tests, the tests for changed files and node --check, and fails on failure."""
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from brickyard import precheck


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True)


FLOWS = '''import pytest
class BoardTests:
    @pytest.mark.always
    def test_flow(self): pass
    def test_edge(self): pass
@pytest.mark.always
def test_fault(): pass
'''
FLOW_IDS = ['tests/test_board.py::BoardTests::test_flow', 'tests/test_board.py::test_fault']


class PrecheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.w('src/brickyard/daemon/core.py', 'x = 1\n')
        self.w('src/brickyard/ui/static/app.js', 'var a = 1;\n')
        self.w('src/brickyard/eta.py', 'y = 1\n')
        self.w('tests/test_eta.py', 'def test_ok():\n    assert True\n')
        self.w('tests/test_daemon.py', 'from brickyard.daemon.core import tick\n')
        self.w('tests/test_other.py', 'from brickyard.daemon import core, policy\n')
        self.w('tests/test_render.py', "APP = 'app.js'\n")
        self.w('tests/test_board.py', FLOWS)
        self.w('tests/fake_agent.py', '\n')
        self.w('tests/test_uses_fake.py', 'import fake_agent\n')
        git(self.repo, 'init', '-q', '-b', 'master')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'base')
        git(self.repo, 'switch', '-q', '-c', 'work')

    def tearDown(self):
        self.tmp.cleanup()

    def w(self, rel, text):
        p = os.path.join(self.repo, *rel.split('/'))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(text)

    def test_what_is_marked_always_is_picked_whatever_changed(self):
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual((pl['files'], pl['tests'], pl['js']), ([], [], []))
        self.assertEqual(pl['always'], FLOW_IDS)
        self.w('tests/test_board.py', FLOWS + '# changed\n')
        pl = precheck.plan(self.repo, 'master')                      # the whole file runs: not named twice
        self.assertEqual((pl['always'], pl['tests']), ([], ['tests/test_board.py']))

    def test_changed_module_maps_to_importing_tests(self):
        self.w('src/brickyard/daemon/core.py', 'x = 2\n')            # uncommitted counts
        self.w('src/brickyard/eta.py', 'y = 2\n')
        git(self.repo, 'add', 'src/brickyard/eta.py')
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual(pl['tests'], ['tests/test_daemon.py', 'tests/test_eta.py', 'tests/test_other.py'])

    def test_gate_runs_once_per_state_and_refuses_on_failure(self):
        # R240: `ab done` runs the precheck itself; a pass on the same HEAD + worktree state is not run again.
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}
        self.assertIsNone(precheck.gate(env))                               # nothing changed: nothing to run
        self.w('src/brickyard/eta.py', 'y = 2\n')
        with mock.patch.object(precheck, 'node_check', return_value=([('a.js', 'SyntaxError')], '')):
            why = precheck.gate(env)
        self.assertIn('not done: precheck failed', why)
        self.assertIn('FAILED a.js', why)
        self.assertFalse(precheck.passed_already(self.repo))
        with mock.patch.object(precheck, 'node_check', return_value=([], '')) as nc:
            self.assertIsNone(precheck.gate(env))
            self.assertIsNone(precheck.gate(env))                           # same state: cached pass
            self.assertEqual(nc.call_count, 1)
            self.w('src/brickyard/eta.py', 'y = 333\n')
            self.assertIsNone(precheck.gate(env))                           # changed again: runs again
            self.assertEqual(nc.call_count, 2)
        self.assertIsNone(precheck.gate(dict(env, PYTEST_CURRENT_TEST='x')))   # never recurses into a test run
        self.assertIsNone(precheck.gate({}))                                # no worktree: interactive use

    def test_privacy_scan_refuses_at_done(self):
        # R13151-2: a forbidden word in a commit is refused by the precheck, not after a full-suite round (R13113),
        # also when the tests already passed on this content (a commit message is not in the fingerprint)
        from brickyard.daemon import mergequeue
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master', 'AB_FAMILY_DIR': self.repo}
        self.w('src/brickyard/eta.py', 'y = 2\n')
        self.assertIn('commit privacy scan', '\n'.join(precheck.check(self.repo, 'master', list_only=True)[1]))
        clean = mock.patch.object(mergequeue, 'unpushed_scan', return_value=([], '', ''))
        dirty = mock.patch.object(mergequeue, 'unpushed_scan', return_value=(['abc1234 message: bad word'], '', ''))
        with mock.patch.object(precheck, 'node_check', return_value=([], '')):
            with dirty:
                why = precheck.gate(env) or ''
            self.assertIn('FAILED commit privacy: abc1234', why)
            self.assertIn('rewrite those commits', why)                  # R17658: gate keeps only FAILED lines
            with clean:
                self.assertIsNone(precheck.gate(env))                        # recorded as a pass on this content
            with dirty:
                why = precheck.gate(env) or ''                               # same content, reworded commit
            self.assertIn('FAILED commit privacy: abc1234', why)
            self.assertIn('rewrite those commits', why)                  # R17658: gate keeps only FAILED lines
        with mock.patch.object(mergequeue, 'unpushed_scan', return_value=([], '', 'master has no remote branch')):
            self.assertEqual(precheck.privacy_scan(self.repo, 'master', env),
                             ([], 'skipped (master has no remote branch)'))
        self.assertEqual(precheck.privacy_scan(self.repo, 'master', {})[0], [])   # no plan folder: nothing

    def test_what_passed_on_this_state_is_recorded_by_content(self):
        # R9588, R10301: tests/conftest.py records a passing run against the content (a tree id), so the commit after it
        # changes nothing and an edit does; the merge train leaves out what passed (mergequeue.one_round).
        # R11071: each edit changes the file's size. git compares mtimes in whole seconds, so a same-size rewrite in
        # the second of the last index write looked unchanged to the first fingerprint() calls (stale tree), not later
        self.w('src/brickyard/eta.py', 'y = 22\n')
        self.w('tests/test_new.py', 'def test_x():\n    pass\n')                         # untracked counts
        self.assertFalse(precheck.record_run(self.repo, 'stale', ['tests/test_eta.py'], []))   # changed mid-run
        fp = precheck.fingerprint(self.repo)
        _, st_before = precheck._git(self.repo, 'status', '--porcelain')
        self.assertTrue(precheck.record_run(self.repo, fp, ['tests/test_eta.py'], []))
        self.assertTrue(precheck.record_run(self.repo, fp, [], [FLOW_IDS[0]]))     # a second run adds up
        self.assertEqual(precheck._git(self.repo, 'status', '--porcelain')[1], st_before)   # real index untouched
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'work')
        self.assertEqual(precheck.fingerprint(self.repo), fp)
        self.assertEqual(precheck.passed_on_this_state(self.repo), ({'tests/test_eta.py'}, {FLOW_IDS[0]}))
        self.w('src/brickyard/eta.py', 'y = 333\n')                                      # edited after the commit
        self.assertEqual(precheck.passed_on_this_state(self.repo), (set(), set()))
        leftovers = [f for f in os.listdir(os.path.join(self.repo, '.git')) if f.startswith('ab-fp-index')]
        self.assertEqual(leftovers, [])


if __name__ == '__main__':
    unittest.main()
