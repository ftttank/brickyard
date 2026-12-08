"""R9589: hook_entry.py, the one entry for every Claude Code hook of a daemon instance: it dispatches by event
and tool to the guards / action rules / checkpoint and merges their answers the way separate hooks were
merged (a deny wins, contexts are joined). Each hook's own behaviour is tested in its own file
(test_plan_write_guard, test_modify_guard, test_action_rules, test_file_knowledge, test_handoff); here only
which part runs for which call, and the merge. Zero tokens, temp dirs only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, ADAPTER)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

import hook_entry  # noqa: E402

DENY = lambda r: {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',  # noqa: E731
                                         'permissionDecisionReason': r}}
CTX = lambda t: {'hookSpecificOutput': {'hookEventName': 'X', 'additionalContext': t}}  # noqa: E731
GUARD = {'board': 'B', 'instance': 'I', 'family_dir': 'F', 'plan_dir': 'P'}


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.pwg = self.mg = self.ar = None
        self.cp = ''
        rec = self.calls.append
        ps = [mock.patch('plan_write_guard.decide', lambda d, e: rec('pwg') or self.pwg),
              mock.patch('modify_guard.decide', lambda d, b, i, f, p: rec(('mg', b, i, f, p)) or self.mg),
              mock.patch('brickyard.causegate.decide', lambda d, g: rec('cg') or None),
              mock.patch('action_rules_hook.decide', lambda d, e: rec('ar') or self.ar),
              mock.patch('handoff_hook.checkpoint_text', lambda tp, ids, lim, env: rec(('cp', lim)) or self.cp)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def run_(self, event, tool, env=None, guard=GUARD):
        self.calls.clear()
        return hook_entry.dispatch({'hook_event_name': event, 'tool_name': tool, 'tool_input': {}}, env or {}, guard)

    def test_which_parts_run(self):
        self.run_('PreToolUse', 'Write')
        self.assertEqual(self.calls, ['pwg', ('mg', 'B', 'I', 'F', 'P'), 'cg', 'ar'])
        self.run_('PreToolUse', 'Edit')
        self.assertEqual(self.calls, [('mg', 'B', 'I', 'F', 'P'), 'cg', 'ar'])
        self.run_('PreToolUse', 'Edit', guard=None)            # no board: no modify guard
        self.assertEqual(self.calls, ['ar'])
        self.run_('PreToolUse', 'Bash')
        self.assertEqual(self.calls, ['ar'])
        self.run_('PostToolUse', 'Edit')
        self.assertEqual(self.calls, ['ar'])
        self.run_('PostToolUse', 'Grep', {'AB_ROTATE_TOKENS': '150000'})
        self.assertEqual(self.calls, ['ar', ('cp', 150000)])
        self.run_('Stop', 'Edit')
        self.assertEqual(self.calls, [])

    def test_merge(self):
        self.assertIsNone(self.run_('PreToolUse', 'Write'))
        self.pwg, self.mg, self.ar = DENY('plan'), DENY('modify'), CTX('rules')
        hso = self.run_('PreToolUse', 'Write')['hookSpecificOutput']
        self.assertEqual(hso, {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                               'permissionDecisionReason': 'plan\n\nmodify', 'additionalContext': 'rules'})
        self.ar, self.cp = CTX('rules'), 'checkpoint'
        hso = self.run_('PostToolUse', 'Read', {'AB_ROTATE_TOKENS': '1'})['hookSpecificOutput']
        self.assertEqual(hso, {'hookEventName': 'PostToolUse', 'additionalContext': 'rules\n\ncheckpoint'})

    def test_a_broken_part_does_not_silence_the_others(self):
        self.mg = DENY('modify')
        with mock.patch('plan_write_guard.decide', side_effect=RuntimeError('x')):
            hso = self.run_('PreToolUse', 'Write')['hookSpecificOutput']
        self.assertEqual((hso['permissionDecision'], hso['permissionDecisionReason']), ('deny', 'modify'))

    def test_guard_from_env(self):
        self.assertIsNone(hook_entry.guard_from_env({'AB_BOARD': 'B'}))
        self.assertEqual(hook_entry.guard_from_env({'AB_BOARD': 'B', 'AB_INSTANCE': 'I', 'AB_PLAN_DIR': 'P'}),
                         {'board': 'B', 'instance': 'I', 'family_dir': None, 'plan_dir': 'P'})


class CommandHookTests(unittest.TestCase):
    """The per_turn command hook, end to end: a Write over an existing plan file is refused."""

    def test_write_over_a_plan_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = os.path.join(tmp, '.planning', 'p')
            os.makedirs(plan)
            f = os.path.join(plan, 'findings.md')
            open(f, 'w').close()
            data = {'hook_event_name': 'PreToolUse', 'tool_name': 'Write', 'cwd': tmp,
                    'session_id': 's', 'tool_input': {'file_path': f, 'content': 'x'}}
            env = {k: v for k, v in os.environ.items() if not k.startswith('AB_')}
            env['TEMP'] = env['TMP'] = tmp
            r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'hook_entry.py')], input=json.dumps(data),
                               capture_output=True, text=True, encoding='utf-8', env=env)   # R11189: no deadline
            self.assertEqual(r.returncode, 0, r.stderr)
            hso = json.loads(r.stdout)['hookSpecificOutput']
            self.assertEqual(hso['permissionDecision'], 'deny')
            self.assertIn('findings.md', hso['permissionDecisionReason'])
            data['tool_input']['file_path'] = os.path.join(plan, 'new.md')
            r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'hook_entry.py')], input=json.dumps(data),
                               capture_output=True, text=True, encoding='utf-8', env=env)   # R11189: no deadline
            self.assertNotIn('deny', r.stdout)


if __name__ == '__main__':
    unittest.main()
