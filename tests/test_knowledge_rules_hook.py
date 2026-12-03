"""R531: the knowledge writing rules show up on the first edit of an entry. R1252: they are the action rules
topic `knowledge` (src/brickyard/actionrules/knowledge/RULE.md), given by action_rules_hook.py. Zero tokens."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, ADAPTER)

import action_rules_hook as h  # noqa: E402
from brickyard import actionrules as ar  # noqa: E402
from brickyard import knowledge as kn  # noqa: E402

HEAD = '[brickyard] You just changed a knowledge entry.'


class KnowledgeRulesHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan = os.path.join(self.tmp.name, 'fam')
        os.makedirs(os.path.join(self.plan, 'knowledge'))
        self.state = os.path.join(self.tmp.name, 'state')
        self.env = {'AB_PLAN_DIR': self.plan, 'AB_INSTANCE': 'i1', 'AB_PLAN_LINT': 'ab plan lint'}

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, path, tool='Edit', env=None, cwd=None):
        """-> the hook output when this call is given the knowledge rules, else None (another topic's rules,
        e.g. `plan` for task_plan.md, are not what this file checks)."""
        out = h.decide({'tool_name': tool, 'tool_input': {'file_path': path}, 'cwd': cwd,
                        'hook_event_name': 'PostToolUse'}, self.env if env is None else env, self.state)
        if out and out['hookSpecificOutput']['additionalContext'].startswith(HEAD):
            return out
        return None

    def test_first_knowledge_edit_gets_the_rules_once(self):
        p = os.path.join(self.plan, 'knowledge', 'a.md')
        out = self.call(p)
        hso = out['hookSpecificOutput']
        self.assertEqual(hso['hookEventName'], 'PostToolUse')
        for s in ('Updating = rewriting', 'ab plan knowledge stamp', '`ab plan lint "', 'shown once'):
            self.assertIn(s, hso['additionalContext'])
        # the hook gives exactly what `ab plan knowledge rules` prints, after one sentence saying why
        plan = self.plan.replace('\\', '/')
        self.assertEqual(hso['additionalContext'],
                         HEAD + ' Check that edit against these rules and fix it before you commit (shown once):\n'
                         + kn.write_rules(plan, 'ab plan lint'))
        self.assertIsNone(self.call(p))                                      # same instance: not again
        self.assertIsNone(self.call(os.path.join(self.plan, 'knowledge', 'b.md'), tool='Write'))
        self.assertIsNotNone(self.call(p, tool='Write', env=dict(self.env, AB_INSTANCE='i2')))

    def test_other_files_and_tools_pass_silently(self):
        self.assertIsNone(self.call(os.path.join(self.plan, 'task_plan.md')))
        self.assertIsNone(self.call(os.path.join(self.plan, 'knowledge', 'a.txt')))
        self.assertIsNone(self.call(os.path.join(self.tmp.name, 'knowledge', 'a.md')))    # not this plan's
        self.assertIsNone(self.call(os.path.join(self.plan, 'knowledge', 'a.md'), tool='Read'))
        self.assertIsNone(self.call(os.path.join(self.plan, 'knowledge', 'a.md'), env={'AB_INSTANCE': 'i1'}))
        self.assertIsNotNone(self.call(os.path.join(self.plan, 'knowledge', 'a.md')))     # none of them used it up

    def test_family_dir_and_relative_path(self):
        env = {'AB_FAMILY_DIR': self.plan, 'AB_INSTANCE': 'i3'}
        self.assertIsNotNone(self.call(os.path.join('fam', 'knowledge', 'a.md'), env=env, cwd=self.tmp.name))

    def test_the_text_has_every_value_filled_in(self):
        # the folder holds the fixed text; the plan dir, the commands and lint's limits are filled in when given
        for lint in ('ab plan lint', None):
            t = ar.text('knowledge', '/plan', lint)
            self.assertEqual(t, kn.write_rules('/plan', lint))
            for left in ('{plan}', '{knowledge-cmd}', '{lint-then}', '{entries-max}', '{entry-kb}'):
                self.assertNotIn(left, t)
            self.assertIn(f'at most {kn.FILE_ENTRIES_MAX} entries per file', t)
            self.assertIn(f'At most {kn.FILE_BUDGET // 1024}KB per entry', t)
            self.assertIn('{name: checkout}', t)                 # braces of the text itself are left alone
            self.assertEqual('`ab plan lint "/plan"` until clean, then ' in t, bool(lint))
        # the start brief says its words in the step on recording knowledge, not in the topics line
        self.assertIn(ar.RULES['knowledge']['brief'], kn.write_pointer(self.plan, 'ab plan lint'))
        self.assertNotIn('`knowledge` (', ar.pointer())

    def test_as_a_hook(self):
        env = dict(os.environ, AB_PLAN_DIR=self.plan, AB_INSTANCE='')
        env.pop('AB_FAMILY_DIR', None)
        data = {'tool_name': 'Edit', 'tool_input': {'file_path': os.path.join(self.plan, 'knowledge', 'a.md')}}
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'action_rules_hook.py')], capture_output=True,
                           input=json.dumps(data).encode(), env=env)
        self.assertEqual(r.returncode, 0)
        self.assertIn('Updating = rewriting', json.loads(r.stdout)['hookSpecificOutput']['additionalContext'])


if __name__ == '__main__':
    unittest.main()
