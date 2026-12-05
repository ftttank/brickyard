"""R8252 (the user, R8216 A): "was the user's answer taken" is one test, board_text.answer_taken, with the
question's `delivered_to` as the record that counts. The board's children/child: gates (unread_answer), the
daemon (acted_on / orphan_replies) and the console's "to follow up" mark must agree on it. Each test is one of
the cards that hung while each place kept its own copy: R2860, I4962, R7525/R7559, R8166/R8169."""
import os
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import AUTO, Board, answer_taken, deps_done  # noqa: E402
from test_board import Clock  # noqa: E402
from test_ui import make_family  # noqa: E402

V = '怎么验证: 控制台 Tasks 里看'


class AnswerTakenStories(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)
        self.clock = Clock()
        self.b = Board(os.path.join(self.fdir, '_board'), clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        self.clock.t += 5

    def task(self):
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick()
        return rid

    def answer(self, q, text='A: go with A'):
        self.tick()
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', text)
        self.tick()

    def verdicts(self, q):
        """-> (facts, daemon, console): answer_taken facts only (what the gates use), the daemon's acted_on and
        the console's 'not awaiting follow-up'."""
        from brickyard.daemon.core import Tick
        from brickyard.ui import views
        snap = views.Snapshot(self.fdir, now=self.clock.t)
        ended = {}
        for e in snap.events:
            if e['op'] in ('done', 'cancel') and e.get('id'):
                ended[e['id']] = max(ended.get(e['id'], 0), e['t'])
        it = snap.items[q]
        facts = answer_taken(snap.items, it)
        daemon = Tick.acted_on(types.SimpleNamespace(items=snap.items), it, it['from'], ended[q], ended)
        console = not views.awaiting_followup(snap, it)
        return facts, daemon, console

    def gate_holds(self, rid, q):
        w = self.b.fold()[rid].get('waiting') or {}
        return any(str(p).startswith(f'user:{q} ') for p in w.get('pending') or [])

    def test_r2860_resumed_on_the_answer_then_acted_on(self):
        """R2860: the card resumed on the answer (after:<q> --resume), its new instance acted on it but the
        question was never marked read, so a later children wait hung on 'answered, not acted on'."""
        rid = self.task()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid, instance='i1')['id']
        self.b.wait(rid, 'i1', [f'after:{q}'], 'asked\n' + V, resume=True)
        self.answer(q)
        items = self.b.fold()
        self.assertEqual(items[q]['delivered_to']['to'], rid)
        self.assertEqual(items[rid]['state'], 'open')
        self.assertEqual(self.verdicts(q), (False, False, False))
        self.b.claim(rid, 'w', 'i2')
        c = self.b.post('request', 'other', 'w', 'do A', parent=rid)['id']
        self.b.wait(rid, 'i2', ['children'], 'A handed on\n' + V)    # acting on it, no ab read
        self.assertEqual(self.verdicts(q), (True, True, True))
        self.assertEqual(self.b.fold()[rid]['waiting']['pending'], [f'child:{c} (open)'])

    def test_i4962_sibling_result_naming_the_question_is_not_taking_it(self):
        """I4962 (game-family R46/R60/R58): a sibling child's result said 'R60 is for the parent'; the daemon took
        that as handled, the parent hung. Nobody holds the answer and the parent's gate waits on it, so no
        place may count it taken until the parent's workload acts."""
        rid = self.task()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid, instance='i1')['id']
        c = self.b.post('request', 'w', 'w', 'part 2', parent=rid, instance='i1')['id']
        self.b.wait(rid, 'i1', ['children'], 'split and asked\n' + V)
        self.answer(q)
        self.b.claim(c, 'w', 'i3')
        self.b.done(c, 'i3', f'part 2 done; {q} is for the parent')
        self.tick()
        self.assertTrue(self.gate_holds(rid, q))
        self.assertEqual(self.verdicts(q), (False, False, False))
        self.b.read(q, 'w', instance='i4')
        self.b.settle()                                               # the daemon settles every tick
        self.assertEqual(self.verdicts(q), (True, True, True))
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_r7525_cancelled_question_releases_after_and_waits_for_the_asker(self):
        """R7525/R7559 (expert-family R4411, R4389): cards --after a cancelled question never started. A
        cancelled question frees its --after cards; a parent waiting on it as a child still waits until its
        workload took the cancel (the reason may hold what to do), and every place agrees on that."""
        rid = self.task()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid, instance='i1')['id']
        nxt = self.b.post('request', 'w', 'w', 'act on it', after=[q], instance='i1')['id']
        self.b.wait(rid, 'i1', [f'child:{q}'], 'asked\n' + V)
        self.assertFalse(deps_done(self.b.fold()[nxt], self.b.fold()))
        self.tick()
        self.b.cancel(q, 'ui', 'not needed any more')
        self.tick()
        items = self.b.fold()
        self.assertTrue(deps_done(items[nxt], items))
        self.assertFalse(answer_taken(items, items[q]))
        self.assertTrue(self.gate_holds(rid, q))
        self.b.read(q, 'w', instance='i2')
        self.b.settle()
        items = self.b.fold()
        self.assertTrue(answer_taken(items, items[q]))
        self.assertEqual(items[rid]['state'], 'done')

    def test_r8166_answer_handed_to_an_after_child(self):
        """R8166/R8169 (expert-family R5675 on R5682/R5688): the answer went to a child queued `after` the
        question; the child closed, nothing marked the question read, the parent's children wait hung two
        days. Closing the card that holds the answer is taking it."""
        rid = self.task()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid, instance='i1')['id']
        nxt = self.b.post('request', 'w', 'w', f'act on the answer to {q}', after=[q], parent=rid,
                          instance='i1')['id']
        self.b.wait(rid, 'i1', ['children'], 'split and asked\n' + V)
        self.answer(q)
        items = self.b.fold()
        self.assertEqual(items[q]['delivered_to']['to'], nxt)
        self.assertEqual(self.verdicts(q), (False, False, False))
        self.assertTrue(self.gate_holds(rid, q))
        self.b.claim(nxt, 'w', 'i2')
        self.b.done(nxt, 'i2', 'did A')
        self.tick()
        self.assertEqual(self.verdicts(q), (True, True, True))
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_r8166_holder_closed_without_a_read_still_counts(self):
        """The R8166 cards closed before R8169 wrote no read: the holder being closed after the hand-over is
        itself the record (no `ab read` needed by hand for old cards)."""
        rid = self.task()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid, instance='i1')['id']
        nxt = self.b.post('request', 'w', 'w', f'act on the answer to {q}', after=[q], parent=rid,
                          instance='i1')['id']
        self.b.wait(rid, 'i1', ['children'], 'split and asked\n' + V)
        self.answer(q)
        self.b.claim(nxt, 'w', 'i2')
        self.b.done(nxt, AUTO, 'closed by the board', force=True)    # AUTO: ack_answers writes no read
        self.tick()
        items = self.b.fold()
        self.assertNotIn('w', items[q].get('readers') or [])
        self.assertEqual(self.verdicts(q), (True, True, True))
        self.assertEqual(items[rid]['state'], 'done')


if __name__ == '__main__':
    unittest.main()
