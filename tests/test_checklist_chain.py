"""R8586 (the user, R8573-2, authorized R8581): handing in a checklist, every item of the nearest list along the
Quote chain must be copied or named on the `dropped:` line, else `ab done` / `ab wait` refuse it."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_board import fields as _fields, ab_past_gate as ab  # noqa: E402  (R11635: the gate is tested there)

from brickyard.board import Board  # noqa: E402
from brickyard.board_text import parse_checklist  # noqa: E402
from brickyard.thread_context import checklist_missing, nearest_checklist  # noqa: E402

OLD = ('R8524-1 | 设置里地址写死成固定地址\n'
       'R8524-2 | 左上角加 join 按钮，点了出申请 | after R8524-1\n'
       'dropped: none')


def C(board, checklist=None, dropped=None):
    """The result these tests hand in (R9789: a fields file); `checklist`: the item objects, None: no key."""
    return _fields(board, explain='要点', conclusion='计划', checklist=checklist, dropped=dropped)


def items_of(text):
    """The item objects of a list written in the `|` text form."""
    return parse_checklist(text)[0]


class ChecklistChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, title, refs=()):
        rid = Board(self.dir).post('request', 'scripts', 'user', title, instance='ui', discuss=True,
                                   refs=list(refs))['id']
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        return rid

    def test_r8524_to_r8531_left_out_items_are_refused(self):
        a = self.plan('R8524: plan the cooperate section')
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, *C(self.dir, items_of(OLD), []))
        self.assertEqual(rc, 0, out)
        q = Board(self.dir).post('request', 'scripts', 'user', 'a side question', instance='ui', refs=[a])['id']
        ab(self.dir, 'scripts', 's1', 'claim', q)
        self.assertEqual(ab(self.dir, 'scripts', 's1', 'done', q, *C(self.dir))[0], 0)   # no list of its own: passed
        b = self.plan('R8531: is one daemon too much?', refs=[q])
        items = Board(self.dir).fold()
        self.assertEqual(nearest_checklist(items[b], items), (a, OLD))
        own = [{'id': 'R9-1', 'what': '成员状态改走缓存'}]
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, *C(self.dir, own, []))    # what R8531 did
        self.assertNotEqual(rc, 0)
        self.assertIn(f'leaves out R8524-1, R8524-2 of {a}', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', b, '--on', 'user', *C(self.dir, own, []))
        self.assertNotEqual(rc, 0)
        self.assertIn('leaves out', out)
        fixed = ('R8524-2 | 左上角加 join 按钮，点了出申请\n'
                 'R9-1 | 成员状态改走缓存\n'
                 'dropped: R8524-1 已做完（R9）')
        self.assertEqual(checklist_missing(items[b], items, fixed), '')
        self.assertEqual(checklist_missing(items[b], items, 'none (都做完了：R8524-1、R8524-2)'), '')
        self.assertIn('R8524-2', checklist_missing(items[b], items, 'none (都做完了：R8524-1)'))
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, *C(self.dir, items_of(fixed),
                                                               [{'id': 'R8524-1', 'why': '已做完（R9）'}]))
        self.assertEqual(rc, 0, out)

    def test_no_earlier_list_nothing_to_check(self):
        a = self.plan('first plan')
        items = Board(self.dir).fold()
        self.assertEqual(nearest_checklist(items[a], items), (None, ''))
        self.assertEqual(checklist_missing(items[a], items, 'R9-1 | a\ndropped: none'), '')


if __name__ == '__main__':
    unittest.main()
