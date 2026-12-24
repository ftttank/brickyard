"""R2222: `ab precheck` picks the guard tests, the tests for changed files and node --check, and fails on failure."""
import glob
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
        """R13868-6: the merge train's full round is plan()['test_files']; a test file in a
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

    def test_a_rule_brings_the_tests_of_that_rule(self):
        """R19460: every rule's file is RULE.md, so that name alone picked the tests of all rules. R2551: the tests that
        compare the start brief or go over every rule do not name the rule and are picked all the same."""
        every = {'tests/test_action_rules.py', 'tests/test_briefs.py', 'tests/test_handoff.py',
                 'tests/test_promptscan.py', 'tests/test_ui_power.py'}
        tests = dict.fromkeys(every | {'tests/test_daemon.py', 'tests/test_ask_dep_hint.py'}, '')
        tests.update({'tests/test_any.py': "X = 'RULE.md'\n", 'tests/test_path.py': "'skills/jit/commit/RULE.md'\n",
                      'tests/test_key.py': "'actionrules/jit/commit'\n", 'tests/test_near.py': "'jit/commit-late'\n",
                      'tests/test_text.py': "ar.RULES['commit']['body']\n", 'tests/test_git.py': "git('commit')\n"})

        def picked(key):
            return precheck.tests_for(f'prompts/brickyard/actionrules/{key}/RULE.md', tests) - every
        for key in ('jit/commit', 'jit/proc', 'principle/start-item'):
            self.assertLessEqual(every, precheck.tests_for(f'prompts/brickyard/actionrules/{key}/RULE.md', tests))
        self.assertEqual(picked('jit/commit'), {'tests/test_path.py', 'tests/test_key.py', 'tests/test_text.py'})
        self.assertEqual(picked('jit/proc'), set())
        self.assertEqual(picked('jit/ask'), {'tests/test_ask_dep_hint.py'})
        self.assertEqual(picked('principle/start-item'), {'tests/test_daemon.py'})
        self.assertEqual(precheck.tests_for('docs/RULE.md', tests),       # not a shared rule: by its name, as any file
                         {'tests/test_any.py', 'tests/test_path.py'})

    def test_the_listed_rule_tests_and_rules_exist(self):
        """R19460: a test file or rule renamed without RULE_TESTS would drop out of the merge train's round unseen."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        rules = os.path.join(root, *precheck.RULES_DIR.split('/'))
        for pat, files in precheck.RULE_TESTS:
            self.assertTrue(glob.glob(os.path.join(rules, *pat.split('/'))), pat)
            for f in files:
                self.assertTrue(os.path.isfile(os.path.join(root, f)), f)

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
        with mock.patch.object(precheck, 'node_check', return_value=([], '')):
            rc, out = precheck.check(self.repo, 'master')
            self.assertEqual(rc, 1, out)
            self.assertEqual([x.split(' was ')[0] for x in out if x.startswith('FAILED regenerate')],
                             ['FAILED regenerate: base.txt', 'FAILED regenerate: doc.md'])
            self.assertTrue(any('did not write broken.txt' in x for x in out), out)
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
            rc, out = precheck.check(self.repo, 'master')                  # now up to date
            self.assertEqual(rc, 0, out)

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
        self.assertIn('tests/test_promptscan.py::NotInTheProgram::'
                      'test_no_text_for_an_instance_is_written_in_the_program', precheck.plan(self.repo, 'master')['guards'])

    def test_picked_file_drops_its_guard(self):
        self.w('tests/test_board.py', 'class BoardTests: pass  # changed\n')
        self.assertEqual(precheck.plan(self.repo, 'master')['guards'], [])

    def test_bad_base_is_exit_2(self):
        self.assertIsNone(precheck.plan(self.repo, 'nope'))
        self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'nope']), 2)

    def test_exit_codes_and_no_test_is_run(self):
        """R19301 (R19282): the hand-in runs no tests, it only names the related ones; the train runs them once."""
        self.w('src/brickyard/eta.py', 'y = 2\n')
        self.w('tests/test_eta.py', 'def test_ok():\n    assert False\n')
        from brickyard.daemon import mergequeue
        with mock.patch.object(mergequeue, 'run_tests') as rt, \
                mock.patch.object(precheck, 'node_check', return_value=([], 'node not installed: skipped')):
            rc, out = precheck.check(self.repo, 'master')
            self.assertEqual((rc, out[-1]), (0, 'precheck: ok'))
            self.assertTrue(any('tests/test_eta.py' in x for x in out), out)
        rt.assert_not_called()
        with mock.patch.object(precheck, 'node_check', return_value=([('a.js', 'SyntaxError')], '')):
            self.assertEqual(precheck.main(['--repo', self.repo, '--base', 'master']), 1)

    def test_ab_precheck_after_global_options(self):
        with mock.patch('brickyard.daemon.mergequeue.run_tests') as rp:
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
        self.assertTrue(precheck.record_run(self.repo, fp, [], [precheck.GUARDS[0]]))     # a second run adds up
        self.assertEqual(precheck._git(self.repo, 'status', '--porcelain')[1], st_before)   # real index untouched
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '-A')
        git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'work')
        self.assertEqual(precheck.fingerprint(self.repo), fp)
        self.assertEqual(precheck.passed_on_this_state(self.repo), ({'tests/test_eta.py'}, {precheck.GUARDS[0]}))
        self.w('src/brickyard/eta.py', 'y = 333\n')                                      # edited after the commit
        self.assertEqual(precheck.passed_on_this_state(self.repo), (set(), set()))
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
