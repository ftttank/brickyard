"""R6513 (yhmud R1026): a question asked twice for the same card is refused once (R988 / R997). (The `ab done` gate
on a pick that granted nothing went with R7096 A: a pick no longer authorizes, Allow changes does.)"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from brickyard import cli  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.board_text import similar_question  # noqa: E402

OPTS = [{'key': 'A', 'label': 'change it', 'desc': ''}, {'key': 'B', 'label': 'leave it', 'desc': ''}]
T1 = '庚寅轻功固定激发蛇行狸翻：现在改脚本吗'          # yhmud R988
T2 = '庚寅轻功固定激发蛇行狸翻：点 A 就去改脚本'        # yhmud R997, 22 s later, same parent


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class Gates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bdir = os.path.join(self.tmp.name, '_board')
        run_cli('--board', self.bdir, '--as', 'fam', 'init')
        self.b = Board(self.bdir)
        self.card = self.b.post('request', 'fam', 'user', 'fix the dodge skill', modify=False)['id']
        self.b.claim(self.card, 'fam', 'i1')

    def tearDown(self):
        self.tmp.cleanup()

    def ab(self, inst, *argv):
        return run_cli('--board', self.bdir, '--as', 'fam', '--instance', inst, *argv)

    def ask(self, title, inst='i1', **kw):
        kw.setdefault('refs', [self.card])
        return self.b.post('request', 'user', 'fam', title, instance=inst, options=OPTS, **kw)['id']

    def answer(self, q, option=None, text=''):
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', f'{option}: x' if option else text, extra={'picked': option} if option else None)

    # -- the same question twice --------------------------------------------------------------------------------
    def test_same_question_for_the_same_card_is_refused_once(self):
        q1 = self.ask(T1, parent=self.card, refs=[])
        argv = ('post', '--to', 'user', '--title', T2, '--parent', self.card, '--option', 'A|change it')
        rc, out, err = self.ab('i2', *argv)
        self.assertNotEqual(rc, 0)
        self.assertEqual(out.strip(), '')
        self.assertIn(q1, err)
        self.assertIn('still open', err)
        rc, out, _ = self.ab('i2', *argv)              # sent again: posted (they may only read alike)
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip())

    def test_picked_answer_still_stands_a_typed_one_is_asked_again(self):
        q1 = self.ask(T1)
        self.answer(q1, 'A')
        items = self.b.fold()
        self.assertEqual(similar_question(items, {'title': T2, 'refs': [self.card]}, self.b.clock())['id'], q1)
        q2 = self.ask('另一件事：要不要把日志文字也改了')
        self.answer(q2, text='为什么要改日志？')             # typed: asking it again with options is the rule
        items = self.b.fold()
        self.assertIsNone(similar_question(items, {'title': '另一件事：要不要把日志文字也改掉', 'refs': [self.card]},
                                           self.b.clock()))

    def test_not_similar_named_other_card_or_old(self):
        q1 = self.ask(T1)
        items = self.b.fold()
        now = self.b.clock()
        self.assertIsNone(similar_question(items, {'title': '精气低就撤：要不要改', 'refs': [self.card]}, now))
        self.assertIsNone(similar_question(items, {'title': T2, 'refs': [self.card, q1]}, now))   # a re-ask of q1
        other = self.b.post('request', 'fam', 'user', 'another card', modify=False)['id']
        self.assertIsNone(similar_question(items, {'title': T2, 'refs': [other]}, now))
        self.assertIsNone(similar_question(items, {'title': T2}, now))                           # no card
        self.assertIsNone(similar_question(items, {'title': T2, 'refs': [self.card]}, now + 3600))


if __name__ == '__main__':
    unittest.main()
