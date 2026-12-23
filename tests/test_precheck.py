"""R2222: `ab precheck` picks the guard tests, the tests for changed files and node --check, and fails on failure."""
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from brickyard import precheck
from brickyard.cli import main as ab_main
from test_board import fields  # noqa: E402


def git(repo, *args):
    subprocess.run(['git', '-C', repo, *args], check=True, capture_output=True)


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
        self.w('tests/test_board.py', 'class BoardTests: pass\n')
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

    def test_nothing_changed_runs_only_the_guards(self):
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual((pl['files'], pl['tests'], pl['js']), ([], [], []))
        self.assertEqual(pl['guards'], [precheck.GUARDS[0]])        # only test_board.py exists here

    def test_changed_module_maps_to_importing_tests(self):
        self.w('src/brickyard/daemon/core.py', 'x = 2\n')            # uncommitted counts
        self.w('src/brickyard/eta.py', 'y = 2\n')
        git(self.repo, 'add', 'src/brickyard/eta.py')
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual(pl['tests'], ['tests/test_daemon.py', 'tests/test_eta.py', 'tests/test_other.py'])

    def test_split_part_maps_to_the_facades_tests(self):   # R3058: tests import ui.views, not ui.views_tasks
        tests = {'tests/test_ui.py': 'from brickyard.ui import router, views\n',
                 'tests/test_other.py': 'import os\n'}
        self.assertEqual(precheck.tests_for('src/brickyard/ui/views_tasks.py', tests), {'tests/test_ui.py'})
        self.assertEqual(precheck.tests_for('src/brickyard/ui/views.py', tests), {'tests/test_ui.py'})
        tests['tests/test_daemon.py'] = 'from brickyard.daemon.core import Tick\n'      # R11632: core_*.py mixins
        self.assertEqual(precheck.tests_for('src/brickyard/daemon/core_merges.py', tests), {'tests/test_daemon.py'})

    def test_js_names_and_helpers(self):
        self.w('src/brickyard/ui/static/app.js', 'var a = 2;\n')
        self.w('tests/fake_agent.py', '# changed\n')
        self.w('tests/test_new.py', 'def test_x():\n    pass\n')       # untracked counts
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual(pl['js'], ['src/brickyard/ui/static/app.js'])
        self.assertEqual(pl['tests'], ['tests/test_new.py', 'tests/test_render.py', 'tests/test_uses_fake.py'])

    def test_test_files_in_subdirectories_count(self):
        """R13868-6: the merge queue's rest after the quick stage is plan()['test_files']; a test file in a
        subdirectory of tests/ was left out of it (only the top level was listed), so it never ran there."""
        self.w('tests/sub/test_deep.py', 'from brickyard.eta import y\n')
        self.w('tests/__pycache__/junk.py', '\n')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', 'tests/sub')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'deep')
        git(self.repo, 'branch', '-f', 'master', 'HEAD')               # base, not a change
        pl = precheck.plan(self.repo, 'master')
        self.assertIn('tests/sub/test_deep.py', pl['test_files'])
        self.assertNotIn('tests/__pycache__/junk.py', pl['test_files'])
        self.w('src/brickyard/eta.py', 'y = 2\n')
        self.assertEqual(precheck.plan(self.repo, 'master')['tests'], ['tests/sub/test_deep.py', 'tests/test_eta.py'])

    def test_a_text_file_is_taken_as_its_program_file(self):
        tests = {'tests/test_eta.py': '', 'tests/test_promptscan.py': '', 'tests/test_z.py': 'from brickyard import eta\n',
                 'tests/test_y.py': ''}
        self.assertEqual(precheck.tests_for('prompts/brickyard/eta.prompts.md', tests), set(tests) - {'tests/test_y.py'})

    def test_rule_md_brings_the_brief_tests(self):
        # R2551: a skill's RULE.md (start-* or any trigger) runs the start-brief tests, not just files naming RULE.md.
        for t in ('test_briefs.py', 'test_action_rules.py', 'test_handoff.py', 'test_mentions.py'):
            self.w('tests/' + t, "X = 'RULE.md'\n" if t == 'test_mentions.py' else '\n')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'tests')
        git(self.repo, 'branch', '-f', 'master', 'HEAD')               # the test files are base, not changes
        self.w('prompts/brickyard/actionrules/proc/RULE.md', '---\ntrigger: proc\n---\nchanged\n')
        want = ['tests/test_action_rules.py', 'tests/test_briefs.py', 'tests/test_handoff.py',
                'tests/test_mentions.py']
        self.assertEqual(precheck.plan(self.repo, 'master')['tests'], want)
        with mock.patch.object(precheck, 'run_pytest', return_value=(1, 'FAILED tests/test_briefs.py::x\n'
                                                                        '1 failed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            why = precheck.gate({'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'})
        self.assertIn('FAILED tests/test_briefs.py::x', why)
        self.assertTrue(set(want) <= set(rp.call_args[0][1]))
        self.w('docs/RULE.md', 'not a skill\n')                       # a RULE.md elsewhere: name mapping only
        os.remove(os.path.join(self.repo, 'prompts', 'brickyard', 'actionrules', 'proc', 'RULE.md'))
        self.assertEqual(precheck.plan(self.repo, 'master')['tests'], ['tests/test_mentions.py'])

    def test_tests_the_merge_queue_saw_fail_are_picked(self):
        """R9754-3: the fixer of a `[merge] … 测试没过` card gets those tests in `ab done`'s precheck, by file."""
        self.assertEqual(precheck.merge_failed(self.repo), [])
        self.w('src/brickyard/eta.py', 'y = 2\n')
        self.assertTrue(precheck.record_merge_failed(self.repo, ['tests/test_other.py::T::test_a',
                                                                 'tests/test_eta.py::test_ok', 'tests/gone.py::x']))
        self.assertEqual(len(precheck.merge_failed(self.repo)), 3)
        pl = precheck.plan(self.repo, 'master')
        self.assertEqual(pl['failed'], ['tests/test_other.py'])          # test_eta.py is picked anyway; gone.py is gone
        self.assertEqual(pl['tests'], ['tests/test_eta.py', 'tests/test_other.py'])
        self.assertIn('tests/test_other.py', precheck.check(self.repo, 'master', list_only=True)[1][-3])

    def test_stale_regenerated_files_are_written_and_refused(self):
        """R11634: a file `[tool.brickyard.regenerate]` declares that is out of date with the code fails the
        precheck at once (not the merge queue's full suite, R10878), rewritten in the worktree for a commit."""
        self.w('pyproject.toml', '[tool.brickyard.regenerate]\n"base.txt" = ["{python}", "gen.py"]\n'
                                 '"doc.md" = { cmd = ["{python}", "doc.py"], keep = true }\n'
                                 '"broken.txt" = ["{python}", "-c", "0"]\n')
        self.w('src.txt', 'v1\n')
        self.w('gen.py', "open('base.txt', 'w').write('made from ' + open('src.txt').read())\n")
        # keep: rewrites the generated part of a hand-written file in place (it fails if the file was deleted)
        self.w('doc.py', "t = open('doc.md').read().split('--')[0]\n"
                         "open('doc.md', 'w').write(t + '--' + open('src.txt').read())\n")
        self.w('base.txt', 'made from v1\n')
        self.w('doc.md', 'by hand\n--v1\n')
        self.w('broken.txt', 'kept\n')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'gen')
        self.w('src.txt', 'v2\n')
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            rc, out = precheck.check(self.repo, 'master')
            self.assertEqual(rc, 1, out)
            self.assertEqual([x.split(' was ')[0] for x in out if x.startswith('FAILED regenerate')],
                             ['FAILED regenerate: base.txt', 'FAILED regenerate: doc.md'])
            self.assertTrue(any('did not write broken.txt' in x for x in out), out)
            rp.assert_not_called()                                         # refused before the tests
            with open(os.path.join(self.repo, 'base.txt')) as fh:
                self.assertEqual(fh.read(), 'made from v2\n')
            with open(os.path.join(self.repo, 'doc.md')) as fh:
                self.assertEqual(fh.read(), 'by hand\n--v2\n')
            with open(os.path.join(self.repo, 'broken.txt')) as fh:
                self.assertEqual(fh.read(), 'kept\n')                      # a generator that failed: put back
            self.w('src.txt', 'v3\n')
            why = precheck.gate({'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}) or ''
            self.assertIn('not done: precheck failed', why)
            self.assertIn('FAILED regenerate: doc.md', why)
            rc, out = precheck.check(self.repo, 'master')                  # now up to date: the tests run
            self.assertEqual(rc, 0, out)
            rp.assert_called()

    def test_this_repo_regenerates_the_settings_table_in_place(self):
        from brickyard.daemon import mergequeue
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertIn('docs/daemon.md', mergequeue.regen_config(root))
        self.assertEqual(mergequeue.regen_keep(root), {'docs/daemon.md'})   # a hand-written file: never deleted

    def test_a_program_change_brings_the_scan_for_text_in_the_program(self):
        """R19032-2: it scans every program file and names none, so nothing picked it for the changed one; three
        branches passed the related tests and failed the full suite on it (R18524, R18835, R18858)."""
        self.w('tests/test_promptscan.py', 'class NotInTheProgram: pass\n')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'scan')
        git(self.repo, 'branch', '-f', 'master', 'HEAD')               # base, not a change
        self.w('src/brickyard/eta.py', 'y = 2\n')
        targets, whole = precheck.pytest_targets(precheck.plan(self.repo, 'master'))
        self.assertFalse(whole)
        self.assertIn('tests/test_promptscan.py::NotInTheProgram::'
                      'test_no_text_for_an_instance_is_written_in_the_program', targets)

    def test_picked_file_drops_its_guard(self):
        self.w('tests/test_board.py', 'class BoardTests: pass  # changed\n')
        self.assertEqual(precheck.plan(self.repo, 'master')['guards'], [])

    def test_bad_base_is_exit_2(self):
        self.assertIsNone(precheck.plan(self.repo, 'nope'))
        self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'nope']), 2)

    def test_failure_is_exit_1_and_pass_is_0(self):
        self.w('src/brickyard/eta.py', 'y = 2\n')
        with mock.patch.object(precheck, 'run_pytest', return_value=(1, 'FAILED tests/test_eta.py::x\n1 failed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'master']), 1)
            self.assertIn('tests/test_eta.py', rp.call_args[0][1])
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '2 passed')), \
                mock.patch.object(precheck, 'node_check', return_value=([('a.js', 'SyntaxError')], '')):
            self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'master']), 1)
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '2 passed')), \
                mock.patch.object(precheck, 'node_check', return_value=([], 'node not installed: skipped')):
            self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'master']), 0)

    def test_tests_run_to_the_end_and_an_unfinished_run_is_refused(self):
        # R15465-2: no limit on the whole run (R8424 let a cut-off run with no failure seen through); a run that did
        # not finish (the per-test limit stopped a hanging test, R15510) is refused, never let through
        from brickyard.daemon import mergequeue
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}
        self.w('src/brickyard/eta.py', 'y = 2\n')
        with mock.patch.object(mergequeue, 'run_tests', return_value=(0, '1 passed')) as rt:
            precheck.run_pytest(self.repo, ['tests/test_eta.py'])
        self.assertIsNone(rt.call_args.kwargs['timeout'])
        for cut in ('....s..x.  [ 40%]\n[test limit] tests/test_eta.py::test_ok ran over 120s; stopped',
                    '....s..x.  [ 40%]\n[merge queue] test run timed out after 600s'):
            with mock.patch.object(precheck, 'run_pytest', return_value=(124 if 'timed out' in cut else 1, cut)), \
                    mock.patch.object(precheck, 'node_check', return_value=([], '')):
                rc, out = precheck.check(self.repo, 'master')
                self.assertEqual((rc, out[-1]), (1, 'precheck: FAILED'), cut)
                self.assertIn('not done: precheck failed', precheck.gate(env) or '')
                self.assertFalse(precheck.passed_already(self.repo))

    def test_a_selection_of_half_the_test_files_runs_all_of_them(self):
        # R15465-2: the train's QUICK_SHARE rule: picking half the test files or more (a core module) runs every test
        # file, so a pass is recorded for the whole suite (tests/conftest.py) and the train skips it
        self.w('src/brickyard/daemon/core.py', 'x = 2\n')       # test_daemon + test_other: 2 of 7 files
        targets, whole = precheck.pytest_targets(precheck.plan(self.repo, 'master'))
        self.assertFalse(whole)
        self.assertEqual(targets, [precheck.GUARDS[0], 'tests/test_daemon.py', 'tests/test_other.py'])
        self.w('tests/test_eta.py', 'def test_ok():\n    assert 1\n')
        self.w('tests/fake_agent.py', '# changed\n')           # + test_eta, test_uses_fake: 4 of 7 (with the helper)
        pl = precheck.plan(self.repo, 'master')
        targets, whole = precheck.pytest_targets(pl)
        self.assertTrue(whole)
        self.assertEqual(targets, [t for t in pl['test_files'] if '/test_' in t])     # no helper as a target
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '9 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            rc, out = precheck.check(self.repo, 'master')
        self.assertEqual(rc, 0, out)
        self.assertEqual(rp.call_args[0][1], targets)
        self.assertTrue(any('whole suite: 4 of 7' in x for x in out), out)

    def test_ab_precheck_after_global_options(self):
        with mock.patch.object(precheck, 'run_pytest') as rp:
            rc = ab_main(['--board', os.path.join(self.repo, 'nob'), '--as', 'x', 'precheck', '--repo', self.repo,
                          '--list'])
        self.assertEqual(rc, 0)
        rp.assert_not_called()
        self.assertFalse(os.path.exists(os.path.join(self.repo, 'nob')))

    def test_gate_runs_once_per_state_and_refuses_on_failure(self):
        # R240: `ab done` runs the precheck itself; a pass on the same HEAD + worktree state is not run again.
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}
        self.assertIsNone(precheck.gate(env))                               # nothing changed: nothing to run
        self.w('src/brickyard/eta.py', 'y = 2\n')
        with mock.patch.object(precheck, 'run_pytest', return_value=(1, 'FAILED tests/test_eta.py::x\n1 failed')), \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            why = precheck.gate(env)
        self.assertIn('not done: precheck failed', why)
        self.assertIn('FAILED tests/test_eta.py::x', why)
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            self.assertIsNone(precheck.gate(env))
            self.assertIsNone(precheck.gate(env))                           # same state: cached pass
            self.assertEqual(rp.call_count, 1)
            self.w('src/brickyard/eta.py', 'y = 3\n')
            self.assertIsNone(precheck.gate(env))                           # changed again: runs again
            self.assertEqual(rp.call_count, 2)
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
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')), \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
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

    def test_gate_skips_tests_the_instance_just_passed_on_this_state(self):
        # R9588: tests/conftest.py records a passing run against HEAD + uncommitted state; the gate then does not
        # run those tests again, unless the code changed after the run or the run did not cover every target.
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}
        # R11071: each edit changes the file's size. git compares mtimes in whole seconds, so a same-size rewrite in
        # the second of the last index write looked unchanged to the first fingerprint() calls (stale tree), not later
        self.w('src/brickyard/eta.py', 'y = 22\n')
        targets = precheck.plan(self.repo, 'master')
        targets = targets['guards'] + targets['tests']
        self.assertFalse(precheck.covered_already(self.repo, targets))
        self.assertFalse(precheck.record_run(self.repo, 'stale', ['tests/test_eta.py'], []))   # changed mid-run
        fp = precheck.fingerprint(self.repo)
        self.assertTrue(precheck.record_run(self.repo, fp, ['tests/test_eta.py'], []))
        self.assertFalse(precheck.covered_already(self.repo, targets))                    # the guard not yet
        self.assertTrue(precheck.record_run(self.repo, fp, [], [precheck.GUARDS[0]]))     # a second run adds up
        self.assertTrue(precheck.covered_already(self.repo, targets))
        self.assertTrue(precheck.covered_already(self.repo, targets + ['tests/conftest.py']))   # a helper: no tests
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            self.assertIsNone(precheck.gate(env))
            rp.assert_not_called()
            self.w('src/brickyard/eta.py', 'y = 333\n')                                  # edited after the run
            self.assertFalse(precheck.covered_already(self.repo, targets))
            self.assertIsNone(precheck.gate(env))
            self.assertEqual(rp.call_count, 1)
        self.w('src/brickyard/eta.py', 'y = 4444\n')                                     # a state not yet passed
        fp = precheck.fingerprint(self.repo)
        self.assertTrue(precheck.record_run(self.repo, fp, ['tests/test_eta.py'], [precheck.GUARDS[0]]))
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([('a.js', 'SyntaxError')], '')):
            self.assertIn('not done', precheck.gate(env))                                # node --check still runs
            rp.assert_not_called()

    def test_tests_run_before_the_commit_still_count_after_it(self):
        # R10301: workers test, then `git commit`, then `ab done`; the fingerprint is the content (a tree id), so the
        # commit alone does not make the precheck run the same tests again; an edit after the commit does.
        env = {'AB_WORKTREE': self.repo, 'AB_WORKTREE_BASE': 'master'}
        self.w('src/brickyard/eta.py', 'y = 22\n')        # R11071: a new size each edit (see the test above)
        self.w('tests/test_new.py', 'def test_x():\n    pass\n')                         # untracked counts
        pl = precheck.plan(self.repo, 'master')
        targets = pl['guards'] + pl['tests']
        fp = precheck.fingerprint(self.repo)
        _, st_before = precheck._git(self.repo, 'status', '--porcelain')
        self.assertTrue(precheck.record_run(self.repo, fp, pl['tests'], pl['guards']))
        self.assertEqual(precheck._git(self.repo, 'status', '--porcelain')[1], st_before)   # real index untouched
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'work')
        self.assertEqual(precheck.fingerprint(self.repo), fp)
        with mock.patch.object(precheck, 'run_pytest', return_value=(0, '1 passed')) as rp, \
                mock.patch.object(precheck, 'node_check', return_value=([], '')):
            self.assertIsNone(precheck.gate(env))
            rp.assert_not_called()
            self.assertTrue(precheck.passed_already(self.repo))
            self.w('src/brickyard/eta.py', 'y = 333\n')                                  # edited after the commit
            self.assertFalse(precheck.covered_already(self.repo, targets))
            self.assertIsNone(precheck.gate(env))
            self.assertEqual(rp.call_count, 1)
        leftovers = [f for f in os.listdir(os.path.join(self.repo, '.git')) if f.startswith('ab-fp-index')]
        self.assertEqual(leftovers, [])

    def test_fingerprint_sees_an_edit_made_in_the_same_tick_as_the_index(self):
        # R11113: a same-size edit with the mtime the index recorded, made in the index's own tick, is "racily clean";
        # git rehashes it only while the index copy keeps the real index's mtime (copyfile made it look newer)
        p = os.path.join(self.repo, 'src', 'brickyard', 'eta.py')
        idx = os.path.join(self.repo, '.git', 'index')
        st = os.stat(p)
        self.w('src/brickyard/eta.py', 'y = 2\n')                                       # same size as 'y = 1'
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.utime(idx, ns=(st.st_atime_ns, st.st_mtime_ns))
        _, blob = precheck._git(self.repo, 'hash-object', 'src/brickyard/eta.py')
        _, ls = precheck._git(self.repo, 'ls-tree', '-r', precheck.fingerprint(self.repo), 'src/brickyard/eta.py')
        self.assertIn(blob.strip(), ls)

    def test_done_refuses_when_the_gate_fails_and_claim_prints_the_item(self):
        import contextlib
        import io
        board = os.path.join(self.repo, 'fam', '_board')
        base = ['--board', board, '--as', 'w', '--instance', 'i1']
        with contextlib.redirect_stdout(io.StringIO()):
            ab_main(base + ['init'])
            ab_main(base + ['post', '--to', 'w', '--title', 'do it', '--body', 'the body text'])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ab_main(base + ['claim', 'R1']), 0)
        self.assertIn('claimed R1', out.getvalue())
        self.assertIn('the body text', out.getvalue())
        err = io.StringIO()
        with mock.patch('brickyard.cli._precheck_gate', return_value='not done: precheck failed in x'), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertNotEqual(ab_main(base + ['done', 'R1', *fields(board, explain='r')]), 0)
        self.assertIn('precheck failed', err.getvalue())
        with mock.patch('brickyard.cli._precheck_gate', return_value=None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ab_main(base + ['done', 'R1', *fields(board, explain='r')]), 0)

    def test_guards_exist_in_this_repo(self):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for g in precheck.GUARDS:
            f, cls, name = g.split('::')
            with open(os.path.join(repo, f), encoding='utf-8') as fh:
                src = fh.read()
            self.assertIn(f'class {cls}', src)
            self.assertIn(f'def {name}(', src)


if __name__ == '__main__':
    unittest.main()
