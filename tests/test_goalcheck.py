"""control/goalcheck (R13580, R13319): the plan's Goal / Direction lines against the work: which lines a change
may overturn (the hand-in check is in test_gittrack), which read as state, which name code that is gone; and
`ab plan lint` reporting them."""
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import plan  # noqa: E402
from brickyard.control import goalcheck  # noqa: E402

PLAN = ('# P\n<!-- plan-format: ab/v1 -->\n\n## Goal\n<!-- 一句话 -->\n做一个评论文的专家。\n'
        '统一流程：逐字主张 → 双人取严 → 脚本把关（尚未实现，正在做）。\n\n## Direction\n'
        '- 判定靠 `merge_two` 取严（R1）\n- 只手动触发（R26）\n\n## Workloads\n| a |\n')


class GoalCheckTests(unittest.TestCase):
    def test_plan_lines_are_the_goal_and_direction_content(self):
        got = goalcheck.plan_lines(PLAN)
        self.assertEqual([(s, n) for s, n, _ in got], [('goal', 6), ('goal', 7), ('direction', 10),
                                                        ('direction', 11)])

    def test_terms_are_short_chinese_runs(self):
        t = goalcheck.terms('统一流程：逐字主张 → 双人取严 → 注入错误考题量召回，这是一句很长很长的话不算名字')
        self.assertIn('双人取严', t)
        self.assertIn('注入错误考题量召回', t)
        self.assertNotIn('这是一句很长很长的话不算名字', t)

    def test_line_hits(self):
        line = '- 判定靠 `merge_two` 取严；双人取严（R1）'
        defs = [('m.py', '-', 'def merge_two(a, b):')]
        self.assertEqual(goalcheck.line_hits(line, defs, ''), ['merge_two'])
        kept = [('m.py', '-', 'x = merge_two(a, b)'), ('m.py', '+', 'x = merge_two(a, c)')]   # edited, kept
        self.assertEqual(goalcheck.line_hits(line, kept, ''), [])
        self.assertEqual(goalcheck.line_hits(line, kept, '取代了双人取严'), ['双人取严'])
        self.assertEqual(goalcheck.line_hits(line, [('RUNBOOK.md', '-', '第四步 双人取严')], ''), ['双人取严'])

    def test_state_lines(self):
        self.assertEqual(goalcheck.state_lines(PLAN), [('goal', 7, ['尚未实现', '正在做'])])

    def test_stale_names(self):
        calls = []

        def git(args, cwd):
            calls.append(args[-4])
            return (1 if args[-4] == 'merge_two' else 0), ''
        self.assertEqual(goalcheck.stale_names(PLAN, {'r': '/r'}, git), [('direction', 10, ['merge_two'])])
        self.assertEqual(goalcheck.stale_names(PLAN, {}, git), [])

    def test_lint_reports_goal_content(self):
        """R13383's repro: lint said 0 problems while the Goal still read as state."""
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'task_plan.md'), 'w', encoding='utf-8') as fh:
                fh.write(PLAN)
            buf = io.StringIO()
            with mock.patch.object(plan.kn, 'repos', return_value={}), redirect_stdout(buf):
                rc = plan.lint_main([d])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn('task_plan.md:7 (## Goal) reads as state (尚未实现, 正在做)', out)
        self.assertIn('task_plan.md Goal / Direction: 1 problem(s)', out)


if __name__ == '__main__':
    unittest.main()
