"""R1520: plan format ab/v1 checks (control/planschema.py) and their place in load_spec / the dashboard."""
import os
import sys
import tempfile
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')
sys.path.insert(0, SRC)

from brickyard.control import planschema  # noqa: E402
from brickyard.control.spec import load_spec  # noqa: E402

GOOD = """# Task Plan: x
<!-- plan-format: ab/v1 -->

## Goal
<!-- wording approved: R1 -->
Keep the thing running.

## Goal Ledger
| Item | Status | Evidence |
|------|--------|----------|
| A works | done | R12, abc123 |
| B works | partial | |
| C | not started | |

## Current Phase
Board state: in dashboard.md.

## Direction
<!-- user decisions only -->
- one rule (R5)

## Workloads
| Workload | Desired |
|---|---|
| w | running |

## Phases
### Phase 1: old
## Decisions Made
<!-- Retired (R1002) -->
| Decision | Rationale |
|---|---|
| old | kept as history |
"""


class CheckTests(unittest.TestCase):
    def test_good_plan_has_no_problems(self):
        self.assertEqual(planschema.check(GOOD), [])
        self.assertEqual(planschema.check(GOOD.replace('<!-- plan-format: ab/v1 -->\n', '')), [])

    def test_missing_and_duplicate_sections(self):
        text = GOOD + '\n## Goal\nagain\n'
        errs = ' | '.join(planschema.check(text))
        self.assertIn('`## Goal` appears 2 times', errs)
        self.assertTrue(all(e.startswith('plan format (ab/v1): ') for e in planschema.check(text)))
        self.assertIn('no `## Goal` section', ' | '.join(planschema.check(GOOD.replace('## Goal\n', '## Aim\n'))))

    def test_direction_is_optional(self):
        no_dir = GOOD.replace('## Direction\n<!-- user decisions only -->\n- one rule (R5)\n\n', '')
        self.assertNotIn('Direction', no_dir)
        self.assertEqual(planschema.check(no_dir), [])

    def test_goal_ledger_is_neither_required_nor_checked(self):
        """R445 (R449 = B): the Goal Ledger was dropped. A plan without one is fine; a leftover one is not read."""
        ledger = GOOD[GOOD.index('## Goal Ledger'):GOOD.index('## Current Phase')]
        self.assertEqual(planschema.check(GOOD.replace(ledger, '')), [])
        odd = GOOD.replace('| B works | partial | |', '| B works | done | |').replace(
            '| Item | Status | Evidence |', '| Item | State | Proof |')
        self.assertEqual(planschema.check(odd), [])

    def test_empty_goal_long_direction_retired_next_step(self):
        text = (GOOD.replace('Keep the thing running.\n', '')
                .replace('- one rule (R5)\n', ''.join(f'- rule {i}\n' for i in range(11)))
                + '\n## Next Step\ndo x\n')
        errs = ' | '.join(planschema.check(text))
        self.assertIn('`## Goal` is empty', errs)
        self.assertNotIn('Direction', errs)          # R13568: no line cap on `## Direction`
        self.assertIn('`## Next Step`: retired', errs)

    def test_headings_in_code_fence_are_ignored(self):
        text = GOOD + '\n```\n## Next Step\n## Goal\n```\n'
        self.assertEqual(planschema.check(text), [])

    def test_unknown_version_is_reported_once_and_not_checked(self):
        errs = planschema.check('<!-- plan-format: ab/v9 -->\n## Workloads\n')
        self.assertEqual(len(errs), 1)
        self.assertIn("'ab/v9'", errs[0])

    def test_never_raises_on_odd_input(self):
        for t in (None, '', '## Goal Ledger\n|', '## Goal Ledger\n| Item | Status | Evidence |\n| x |\n'):
            planschema.check(t)


class LoadSpecTests(unittest.TestCase):
    def write(self, d, text):
        with open(os.path.join(d, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(text)

    def test_daemon_managed_plan_gets_format_problems_in_spec_errors(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, GOOD + '\n## Next Step\nx\n')
            s = load_spec(d)
            self.assertEqual([w['name'] for w in s['workloads']], ['w'])
            self.assertEqual(len(s['errors']), 1)
            self.assertIn('Next Step', s['errors'][0])

    def test_plan_without_workloads_is_not_checked(self):
        with tempfile.TemporaryDirectory() as d:
            self.write(d, '# plan\n\n## Next Step\nx\n')
            self.assertEqual(load_spec(d)['errors'], [])

    def test_task_plan_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as d:
            text = GOOD + '\n## Next Step\nx\n'
            self.write(d, text)
            load_spec(d)
            with open(os.path.join(d, 'task_plan.md'), encoding='utf-8') as fh:
                self.assertEqual(fh.read(), text)


if __name__ == '__main__':
    unittest.main()
