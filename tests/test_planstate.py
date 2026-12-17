"""Board R369 / R1129: reconcile's generated board-state block, in dashboard.md (not task_plan.md)."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.control import planstate  # noqa: E402
from brickyard.control.planstate import END, TEXT, render_block, strip, strip_plan  # noqa: E402
from brickyard.control.spec import load_spec  # noqa: E402
from test_control import SPEC, T0, Family  # noqa: E402

START, POINTER = TEXT('start'), TEXT('pointer')
PLAN = """# Plan

## Goal
Do it.

## Current Phase
Phase 3, building.

## Next Step
1. the next thing
"""


def _id(r):
    return r['id'] if isinstance(r, dict) else r


class PlanStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name, spec=PLAN + '\n' + SPEC.split('\n', 2)[2])
        self.plan = os.path.join(self.f.dir, 'task_plan.md')
        with open(self.plan, encoding='utf-8') as fh:     # Family writes in text mode (CRLF on Windows)
            txt = fh.read()
        with open(self.plan, 'w', encoding='utf-8', newline='') as fh:
            fh.write(txt)
        b = self.f.at(T0)
        self.a = _id(b.post('request', 'scripts', 'user', 'claimed one'))
        self.w = _id(b.post('request', 'scripts', 'user', 'waiting one'))
        self.r = _id(b.post('request', 'scripts', 'user', 'ready one'))
        self.k = _id(b.post('request', 'scripts', 'scripts', 'blocked one', after=[self.r]))
        self.q = _id(b.post('request', 'user', 'scripts', 'a question'))
        b.claim(self.a, 'scripts', 'fam/scripts#1')
        b.claim(self.w, 'scripts', 'fam/scripts#2')
        b.wait(self.w, 'fam/scripts#2', ['restart:daemon'], 'merged; verify X', commit='abc1234def9')

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        with open(self.plan, encoding='utf-8', newline='') as fh:
            return fh.read()

    def block(self, text):
        return text[text.index(START):text.index(END) + len(END)]

    def dash(self):
        with open(os.path.join(self.f.dir, 'dashboard.md'), encoding='utf-8') as fh:
            return fh.read()

    def write(self, txt):
        with open(self.plan, 'w', encoding='utf-8', newline='') as fh:
            fh.write(txt)

    def test_content_lists_each_state(self):
        self.f.run(T0 + 60)
        blk = self.block(self.dash())
        self.assertIn(f'In progress (1):\n  - {self.a} [fam/scripts#1] since', blk)
        self.assertIn(f'Waiting (1):\n  - {self.w} on restart:daemon, commit abc1234def [scripts]', blk)
        self.assertIn(f'Ready, unclaimed (1):\n  - {self.r} -> scripts — ready one', blk)
        self.assertIn(f'Blocked by --after (1):\n  - {self.k} after {self.r} (open) — blocked one', blk)
        self.assertIn('Open questions to the user: 1', blk)
        self.assertNotIn('a question', blk)

    def test_plan_without_block_is_never_written(self):
        """R1129: task_plan.md is the git-tracked spec; reconcile no longer inserts anything into it."""
        before = self.read()
        m = os.stat(self.plan).st_mtime_ns
        os.utime(self.plan, ns=(m - 10 ** 9, m - 10 ** 9))
        m = os.stat(self.plan).st_mtime_ns
        self.f.run(T0 + 60)
        self.f.at(T0 + 100).claim(self.r, 'scripts', 'fam/scripts#3')
        self.f.run(T0 + 120)
        self.assertEqual(self.read(), before)
        self.assertEqual(os.stat(self.plan).st_mtime_ns, m)
        self.assertNotIn(START, self.read())
        dash = self.dash()                                     # the block follows the board in dashboard.md
        self.assertEqual(dash.count(START), 1)
        self.assertIn('Ready, unclaimed: none', dash)
        self.assertIn(f'{self.r} [fam/scripts#3]', dash)
        self.assertTrue(dash.index('## Board state') < dash.index(START) < dash.index('## Workloads'))
        self.assertEqual([w['name'] for w in load_spec(self.f.dir)['workloads']], ['scripts', 'bot', 'writer', 'user'])

    def test_leftover_block_is_replaced_by_pointer_once(self):
        old = self.read().replace('Phase 3, building.\n',
                                  f'Phase 3, building.\n\n{render_block({})}\n')
        self.write(old)
        self.f.run(T0 + 60)
        after = self.read()
        self.assertNotIn(START, after)
        self.assertNotIn(END, after)
        self.assertEqual(after, old.replace(render_block({}), POINTER))   # nothing else touched
        m = os.stat(self.plan).st_mtime_ns
        os.utime(self.plan, ns=(m - 10 ** 9, m - 10 ** 9))
        m = os.stat(self.plan).st_mtime_ns
        self.f.run(T0 + 300)
        self.assertEqual(os.stat(self.plan).st_mtime_ns, m)       # migrated: never written again
        self.assertEqual(after.count(POINTER), 1)

    def test_concurrent_edit_is_kept(self):
        self.write(self.read().replace('Phase 3, building.\n', f'Phase 3, building.\n{render_block({})}\n'))
        hits = []

        def human_edit():
            if not hits:
                hits.append(1)
                self.write(self.read().replace('Phase 3, building.', 'Phase 4, edited mid-tick.'))
        self.assertEqual(strip_plan(self.plan, _before_replace=human_edit), 'written')
        after = self.read()
        self.assertIn('Phase 4, edited mid-tick.', after)
        self.assertIn(POINTER, after)
        self.assertNotIn(START, after)
        self.assertEqual(hits, [1])

    def test_policy_off_crlf_malformed_missing(self):
        os.remove(self.plan)
        self.assertEqual(strip_plan(self.plan), 'missing')
        self.write(f'# P\r\n\r\n## Current Phase\r\n{render_block({})}\r\nx\r\n')
        self.assertEqual(strip_plan(self.plan), 'written')
        self.assertEqual(self.read(), f'# P\r\n\r\n## Current Phase\r\n{POINTER}\r\nx\r\n')
        self.assertEqual(strip_plan(self.plan), 'unchanged')
        self.write(f'# P\n{START}\nhalf a block, no end\n')
        self.assertEqual(strip_plan(self.plan), 'malformed')
        self.assertIsNone(strip(f'x {END}'))
        old = f'{PLAN}\n{render_block({})}\n'
        self.write(old)
        self.f.run(T0 + 60, plan_state=0)
        self.assertEqual(self.read(), old)

    def test_titles_cannot_close_the_block(self):
        it = {'R1': {'id': 'R1', 'seq': 1, 'kind': 'request', 'state': 'open', 'to': 'w', 'after': [],
                     'title': 'evil --> <!-- /board-state -->'}}
        blk = render_block(it)
        self.assertEqual(blk.count(END), 1)
        self.assertTrue(blk.endswith(END))
        self.assertGreater(planstate.LIST_MAX, 0)


if __name__ == '__main__':
    unittest.main()
