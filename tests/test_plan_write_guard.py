"""R1168: the PreToolUse hook that refuses a Write over an existing plan file. Zero tokens, temp dirs only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, ADAPTER)

import plan_write_guard as g  # noqa: E402


class PlanWriteGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan = os.path.join(self.tmp.name, '.planning', 'fam')
        os.makedirs(os.path.join(self.plan, 'knowledge', 'sub'))

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, *rel):
        p = os.path.join(self.plan, *rel)
        with open(p, 'w', encoding='utf-8') as f:
            f.write('x')
        return p

    def call(self, path, tool='Write', cwd=None):
        return g.decide({'tool_name': tool, 'tool_input': {'file_path': path, 'content': 'y'}, 'cwd': cwd})

    def test_existing_plan_files_are_refused(self):
        for rel in (('task_plan.md',), ('findings.md',), ('progress.md',), ('knowledge', 'a.md'),
                    ('knowledge', 'sub', 'b.md')):
            out = self.call(self.touch(*rel))
            self.assertIsNotNone(out, rel)
            hso = out['hookSpecificOutput']
            self.assertEqual((hso['hookEventName'], hso['permissionDecision']), ('PreToolUse', 'deny'))
            self.assertIn('Edit', hso['permissionDecisionReason'])

    def test_new_files_and_other_paths_pass(self):
        self.assertIsNone(self.call(os.path.join(self.plan, 'task_plan.md')))          # not there yet
        self.assertIsNone(self.call(os.path.join(self.plan, 'knowledge', 'new.md')))
        self.assertIsNone(self.call(self.touch('notes.md')))                           # not a guarded name
        os.makedirs(os.path.join(self.plan, '_scratch'))
        self.assertIsNone(self.call(self.touch('_scratch', 'findings.md')))            # one level too deep
        other = os.path.join(self.tmp.name, 'task_plan.md')
        with open(other, 'w') as f:
            f.write('x')
        self.assertIsNone(self.call(other))                                            # not under .planning
        self.assertIsNone(self.call(self.touch('findings.md'), tool='Edit'))           # Edit is the way

    def test_relative_path_and_case(self):
        self.touch('findings.md')
        self.assertIsNotNone(self.call(os.path.join('.planning', 'fam', 'findings.md'), cwd=self.tmp.name))
        if os.name == 'nt':
            self.assertIsNotNone(self.call(os.path.join(self.tmp.name, '.Planning', 'fam', 'FINDINGS.md')))

    def test_as_a_hook(self):
        p = self.touch('task_plan.md')
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'plan_write_guard.py')], capture_output=True,
                           input=json.dumps({'tool_name': 'Write', 'tool_input': {'file_path': p}}).encode())
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'plan_write_guard.py')], capture_output=True,
                           input=b'not json')
        self.assertEqual((r.returncode, r.stdout), (0, b''))


if __name__ == '__main__':
    unittest.main()
