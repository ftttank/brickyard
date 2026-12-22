"""Claude Code adapter: brief, child environment and command wiring (no Claude needed)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'claude_code'))


class R423BriefTests(unittest.TestCase):
    def test_brief_has_the_ways_of_calling_and_env_has_pythonpath(self):
        import runtime_claude as rc
        rt = rc.ClaudeRuntime(dry_run=True, git_bash=False)
        steps = rt.setup_steps('w', 'C:/p/.planning/fam', 'C:/p')
        rule = steps[0]
        for s in ('git -C', 'python -m pytest', 'with Edit', 'C:/p/.planning/fam/_scratch', 'python -c'):
            self.assertIn(s, rule)
        # R18434 (R18389-4): build output and caches stay in the worktree or _scratch, not beside the worktree
        self.assertIn('build output and caches (cargo `--target-dir`', rule)
        self.assertIn('inside your own worktree or `C:/p/.planning/fam/_scratch`, never beside the worktree', rule)
        src = os.path.join(rc.REPO, 'src')
        e = rt.child_env({'PYTHONPATH': 'X'})
        self.assertEqual(e['PYTHONPATH'].split(os.pathsep), [src, 'X'])
        e = rt.child_env({'PYTHONPATH': src})
        self.assertEqual(e['PYTHONPATH'], src)


class R429CacheTtlTests(unittest.TestCase):
    KEY = 'CLAUDE_CODE_MESSAGES_PROMPT_CACHE_TTL'

    def test_conversation_cache_ttl_defaults_to_5m_and_the_environment_overrides_it(self):
        from unittest import mock
        import runtime_claude as rc
        rt = rc.ClaudeRuntime(dry_run=True, git_bash=False)
        clean = {k: v for k, v in os.environ.items() if k not in (self.KEY, 'FORCE_PROMPT_CACHING_5M')}
        with mock.patch.dict(os.environ, clean, clear=True):
            e = rt.child_env({})
            self.assertEqual(e[self.KEY], '5m')
            self.assertNotIn('FORCE_PROMPT_CACHING_5M', e)   # that one would move the shared prefix to 5m too
            self.assertEqual(rt.child_env({self.KEY: '1h'})[self.KEY], '1h')
        with mock.patch.dict(os.environ, {self.KEY: '1h'}):   # set in the daemon's environment
            self.assertEqual(rt.child_env({})[self.KEY], '1h')


class R3181RulesPointerTests(unittest.TestCase):
    def test_headless_brief_points_at_no_rules_file(self):   # R111: the brief is complete for headless
        import runtime_claude as rc
        from brickyard.daemon import briefs
        cmds = rc.ClaudeRuntime(dry_run=True, git_bash=False).tool_cmds()
        text = '\n'.join(briefs.headless_rules({'require_approval': []}, cmds, '/b', 'w', '/p'))
        self.assertNotIn('rules_', text)
        self.assertNotIn('Coordination rules', text)
        # R1305: no rules file at all (rules_interactive.md went the way of rules_claude.md), and nothing names one
        self.assertEqual([fn for fn in os.listdir(rc.HERE) if fn.startswith('rules') and fn.endswith('.md')], [])
        self.assertIsNone(cmds['rules'])
        self.assertNotIn('AB_RULES', rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({}))


class R727ArchiveCmdTests(unittest.TestCase):
    def test_default_archiver_is_the_core_command(self):   # R1519: `ab plan archive`, nothing under ~/.claude
        import runtime_claude as rc
        rt = rc.ClaudeRuntime(dry_run=True, git_bash=False)
        cmd = rt.plan_archive_cmd()
        self.assertEqual(cmd[0], 'python')
        self.assertEqual(cmd[1], rc.ABX)
        self.assertEqual(cmd[2:], ['ab', 'plan', 'archive', '{plan_dir}'])
        self.assertTrue(rt.tool_cmds()['lint'].endswith('abx.py" ab plan lint') or
                        rt.tool_cmds()['lint'].endswith('abx.py ab plan lint'))
        self.assertNotIn('.claude', rt.tool_cmds()['lint'])
        res = rc.ClaudeCode(mode='resident', dry_run=True, git_bash=False)
        self.assertEqual(res.plan_archive_cmd(), cmd)


class R18795StartReadyTests(unittest.TestCase):
    def test_start_ready_follows_the_exe_on_disk(self):
        """R18795: the daemon lifts a start pause once start_ready says the CLI is there (its own, or a newer one)."""
        import tempfile
        from unittest import mock
        import runtime_claude as rc
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, 'claude.exe')
            open(exe, 'w').close()
            rt = rc.ClaudeRuntime(exe=exe, git_bash=False)
            with mock.patch.object(rc, 'find_exe', return_value=None):
                self.assertTrue(rt.start_ready())
                os.remove(exe)                       # the desktop app's update deleted the old version's folder
                self.assertFalse(rt.start_ready())
            newer = os.path.join(d, 'claude-new.exe')
            open(newer, 'w').close()
            with mock.patch.object(rc, 'find_exe', return_value=newer):
                self.assertTrue(rt.start_ready())


if __name__ == '__main__':
    unittest.main()
