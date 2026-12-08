"""R12158 (R12148-2): brickyard.causegate, the gate that refuses a card's first code edit until its cause is on record
(`ab cause`, Board.record_cause), and what the card then shows. Zero tokens, temp dirs only.

Run: python -m pytest tests/test_causegate.py   (from the repo root)
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))
sys.path.insert(0, SRC)

import hook_entry  # noqa: E402

from brickyard import causegate  # noqa: E402
from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.itemview import item_lines  # noqa: E402
from polfile import write_policy  # noqa: E402

INST = 'inst-1'
FIX = {'wrong': 'merge check guesses by content', 'first': 'the merge queue, when it lands the branch',
       'lost': 'the landed sha is never kept', 'delete': 'the content guess', 'repro': 'test_x fails: 1 failed'}


class CauseGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.fam = os.path.join(root, 'plans', 'fam')
        self.repo = os.path.join(root, 'proj')
        for d in (os.path.join(self.repo, 'src'), os.path.join(self.fam, 'knowledge')):
            os.makedirs(d)
        write_policy(self.fam, {'worktrees': {'w': {'repo': self.repo.replace('\\', '/')}}})
        self.b = Board(os.path.join(self.fam, '_board'))
        self.b.ensure()
        self.guard = {'board': self.b.root, 'instance': INST, 'family_dir': self.fam, 'plan_dir': self.fam}

    def item(self, modify=True, inst=INST):
        i = self.b.post('request', 'w', 'user', 't', '', modify=modify)['id']
        self.b.claim(i, 'w', inst)
        return i

    def edit(self, path, tool='Edit', guard=None):
        return hook_entry.dispatch({'hook_event_name': 'PreToolUse', 'tool_name': tool,
                                    'tool_input': {'file_path': path}}, {}, guard or self.guard)

    def code(self):
        return os.path.join(self.repo, 'src', 'a.py')

    def reason(self, out):
        hso = (out or {}).get('hookSpecificOutput') or {}
        return hso.get('permissionDecisionReason') if hso.get('permissionDecision') == 'deny' else None

    def test_first_code_edit_waits_for_the_cause(self):
        i = self.item()
        for tool in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
            why = self.reason(self.edit(self.code(), tool))
            self.assertIsNotNone(why, tool)
            for part in (i, f'ab cause {i} --wrong', '--repro', '--not-a-fix', 'before the code changes'):
                self.assertIn(part, why)
        wt = os.path.join(self.tmp.name, 'proj-wt-abcd1234', 'x.py')     # an instance worktree of the Code repo
        self.assertIsNotNone(self.reason(self.edit(wt)))
        for ok in (os.path.join(self.fam, 'knowledge', 'k.md'), os.path.join(self.fam, '_scratch', 'r.json'),
                   os.path.join(self.tmp.name, 'elsewhere.md')):
            self.assertIsNone(self.reason(self.edit(ok)), ok)          # not code: never gated
        self.b.record_cause(i, FIX, 'w', INST)
        self.assertIsNone(self.reason(self.edit(self.code())))
        self.assertIsNone(self.reason(self.edit(wt)))

    def test_not_a_fix_opens_it_and_shows_word_for_word(self):
        i = self.item()
        self.b.record_cause(i, {'not_a_fix': '  new console\n button the user asked for '}, 'w', INST)
        self.assertIsNone(self.reason(self.edit(self.code())))
        it = self.b.fold()[i]
        self.assertEqual(it['cause']['not_a_fix'], 'new console button the user asked for')
        self.assertIn('不是修错。理由：new console button the user asked for', it['notes'][-1]['text'])
        self.assertTrue(it['cause']['t'])                                # when it was written stays on the card
        self.assertIn(f'cause: recorded in note {it["cause"]["seq"]} (not a fix)', item_lines(it))

    def test_fix_form_needs_all_five_fields_and_not_both_forms(self):
        i = self.item()
        with self.assertRaises(BoardError) as e:
            self.b.record_cause(i, dict(FIX, repro=' '), 'w', INST)
        self.assertIn('--repro', str(e.exception))
        with self.assertRaises(BoardError):
            self.b.record_cause(i, dict(FIX, not_a_fix='both'), 'w', INST)
        with self.assertRaises(BoardError):
            self.b.record_cause(i, {}, 'w', INST)
        self.assertIsNone(self.b.fold()[i].get('cause'))
        self.b.record_cause(i, FIX, 'w', INST)
        text = self.b.fold()[i]['notes'][-1]['text']
        for _, label in causegate.FIX_KEYS:
            self.assertIn(label, text)

    def test_only_the_holder_records_it(self):
        i = self.item(inst='other')
        with self.assertRaises(Conflict):
            self.b.record_cause(i, FIX, 'w', INST)
        open_ = self.b.post('request', 'w', 'user', 'u', '', modify=True)['id']
        with self.assertRaises(Conflict):
            self.b.record_cause(open_, FIX, 'w', INST)

    def test_what_is_not_gated(self):
        self.assertIsNone(self.reason(self.edit(self.code())))          # holds no card
        i = self.item(modify=False)                                     # the modify guard's case, not this one
        self.assertNotIn('cause gate', self.reason(self.edit(self.code())) or '')
        j = self.item(inst='parked')
        self.b.wait(j, 'parked', ['user'], 'asked')
        self.assertEqual(causegate.refusal(self.code(), self.b.root, 'parked', self.fam, self.fam), '')
        self.assertIsNone(self.reason(self.edit(self.code(), tool='Bash')))
        self.assertIsNone(self.reason(self.edit(self.code(), tool='Read')))
        self.assertIsNone(causegate.decide({'tool_name': 'Edit', 'tool_input': {'file_path': self.code()}}, None))
        self.assertTrue(i)

    def plan_child(self, cause):
        """R12148-3: a Plan card hands in a checklist item carrying `cause`; an authorized card Quotes it and posts
        the item as a child card, which INST holds. -> (plan item id, child id)."""
        from brickyard.board_text import make_fields
        p = self.b.post('request', 'w', 'user', 'plan', 'plan it', modify=False, discuss=True)['id']
        self.b.claim(p, 'w', 'planner')
        f = make_fields('plan', 'why', 'b', '')
        f['checklist'] = [{'id': f'{p}-1', 'what': 'fix the merge check', 'after': [], 'cause': cause}]
        self.b.done(p, 'planner', 'plan', extra={'fields': f})
        a = self.b.post('request', 'w', 'user', 'go', f'Authorized.\n\nQuoting {p} (plan): …', refs=[p],
                        modify=True)['id']
        self.b.claim(a, 'w', 'splitter')
        c = self.b.post('request', 'w', 'w', f'{p}-1 fix it', f'{p}-1 | fix the merge check', parent=a,
                        modify=True)['id']
        self.b.claim(c, 'w', INST)
        return f'{p}-1', c

    def test_card_inherits_the_plan_items_cause_and_runs_its_repro_first(self):
        iid, c = self.plan_child(FIX)
        items = self.b.fold()
        self.assertEqual(causegate.planned_cause(items[c], items), (iid, FIX))
        brief = '\n'.join(item_lines(items[c], items))
        self.assertIn(f'planned cause (plan item {iid}', brief)
        self.assertIn(FIX['repro'], brief)
        why = self.reason(self.edit(self.code()))
        for part in (iid, FIX['wrong'], f'ab cause {c} --confirm', '--not-reproduced', 'do not make the plan'):
            self.assertIn(part, why)
        with self.assertRaises(BoardError) as e:       # the plan's cause is not re-typed or skipped silently
            self.b.record_cause(c, FIX, 'w', INST)
        self.assertIn('--confirm', str(e.exception))
        with self.assertRaises(BoardError):
            self.b.record_cause(c, {'not_a_fix': 'skip it'}, 'w', INST)
        with self.assertRaises(BoardError):
            self.b.record_cause(c, {'confirm': 'out', 'wrong': 'x'}, 'w', INST)
        self.b.record_cause(c, {'confirm': '1 failed: test_x'}, 'w', INST)
        it = self.b.fold()[c]
        self.assertEqual(it['cause']['plan'], iid)
        self.assertEqual(it['cause']['wrong'], FIX['wrong'])
        self.assertIn('仍然失败', it['notes'][-1]['text'])
        self.assertIn('1 failed: test_x', it['notes'][-1]['text'])
        self.assertIsNone(self.reason(self.edit(self.code())))

    def test_a_repro_that_no_longer_fails_sends_the_card_back_to_find_the_cause(self):
        iid, c = self.plan_child(FIX)
        new = dict(FIX, wrong='the base commit is read from the wrong ref')
        self.b.record_cause(c, dict(new, not_reproduced='test_x passes now'), 'w', INST)
        it = self.b.fold()[c]
        self.assertEqual((it['cause']['wrong'], it['cause']['not_reproduced']), (new['wrong'], 'test_x passes now'))
        self.assertIn('不照原计划改', it['notes'][-1]['text'])
        self.assertIn('did not reproduce', '\n'.join(item_lines(it)))

    def test_a_not_a_fix_plan_item_is_only_named(self):
        iid, c = self.plan_child({'not_a_fix': 'a new button'})
        why = self.reason(self.edit(self.code()))
        self.assertIn('not a fix: "a new button"', why)
        with self.assertRaises(BoardError):
            self.b.record_cause(c, {'confirm': 'x'}, 'w', INST)
        self.b.record_cause(c, {'not_a_fix': 'a new button'}, 'w', INST)
        self.assertIsNone(self.reason(self.edit(self.code())))

    def test_checklist_item_needs_a_cause_of_one_form(self):
        from brickyard import result_schema
        from brickyard.board_text import checklist_text
        base = {'conclusion': 'c', 'explain': 'e', 'basis': [{'fact': 'f', 'from': 'R1'}], 'knowledge': 'none'}
        item = {'id': 'R5-1', 'what': 'w'}
        self.assertIn(('checklist[0].cause', 'is missing'),
                      result_schema.validate(dict(base, checklist=[item])))
        bad = result_schema.validate(dict(base, checklist=[dict(item, cause={'wrong': 'x'})]))
        self.assertEqual(bad[0][0], 'checklist[0].cause')
        self.assertIn('repro', bad[0][1])
        self.assertNotIn('--', bad[0][1])
        self.assertEqual(result_schema.validate(dict(base, checklist=[dict(item, cause=FIX)])), [])
        self.assertEqual(result_schema.validate(dict(base, checklist=[dict(item, cause={'not_a_fix': 'n'})])), [])
        t = checklist_text({'checklist': [dict(item, cause=FIX)], 'dropped': []})
        self.assertIn('原因：错的是哪个判断：' + FIX['wrong'], t)

    def test_ab_cause_command(self):
        i = self.item()
        env = dict(os.environ, PYTHONPATH=SRC)
        env.pop('AB_CONFIG', None)

        def ab(*args):
            r = subprocess.run([sys.executable, '-m', 'brickyard', '--board', self.b.root, '--as', 'w', '--instance',
                                INST, 'cause', i] + list(args), capture_output=True, text=True, encoding='utf-8',
                               env=env, stdin=subprocess.DEVNULL)
            return r.returncode, r.stdout + r.stderr
        code, out = ab('--wrong', 'x')
        self.assertNotEqual(code, 0)
        self.assertIn('--first', out)
        code, out = ab(*[x for k, v in FIX.items() for x in (f'--{k}', v)])
        self.assertEqual(code, 0, out)
        self.assertIn('cause recorded', out)
        self.assertEqual(self.b.fold()[i]['cause']['wrong'], FIX['wrong'])


if __name__ == '__main__':
    unittest.main()
