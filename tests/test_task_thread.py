"""R654: a task card's rounds read as a conversation (views.task_thread): your notes start rounds, the
instance's notes / wait / result are messages, bookkeeping folds into one line, child results stay out."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board  # noqa: E402
from test_board import Clock  # noqa: E402

V = '怎么验证: 控制台 Tasks 里看'


class ThreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.b = Board(os.path.join(self.tmp.name, '_board'), clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def card(self, rid):
        from brickyard.ui import views
        return next(c for c in views.tasks(views.Snapshot(self.tmp.name, now=self.clock.t))['tasks'] if c['id'] == rid)

    def tick(self):
        self.clock.t += 5

    def test_rounds_messages_and_folded_bookkeeping(self):
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        self.tick(); self.b.claim(rid, 'w', 'i1')
        for _ in range(3):
            self.tick(); self.b.renew(rid, 'i1')
        self.tick(); self.b.note(rid, 'looked at it, starting', by='w', instance='i1')
        self.tick(); self.b.done(rid, 'i1', 'first answer\n' + V)
        self.tick(); self.b.read(rid, 'user')
        self.tick(); self.b.note(rid, 'not what I meant, do X', by='user', instance='ui')
        th = self.card(rid)['thread']
        whos = [(x['who'], x.get('kind'), x['round']) for x in th]
        self.assertEqual(whos[0][0], 'system')
        self.assertIn('lease renewed ×3', th[0]['text'])
        self.assertIn(('agent', 'note', 1), whos)
        self.assertIn(('agent', 'done', 1), whos)
        self.assertEqual(whos[-1], ('user', 'note', 2))
        done = next(x for x in th if x.get('kind') == 'done')
        self.assertTrue(done['text'].startswith('first answer'))
        # consecutive bookkeeping is one line, never two system entries in a row
        self.assertFalse(any(a['who'] == b['who'] == 'system' for a, b in zip(th, th[1:])))

    def test_member_timing_shows_after_the_result(self):
        # R10241-4: a member's done carries its segments; the thread and `ab show` name them
        from brickyard.itemview import item_lines
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        self.tick(); self.b.claim(rid, 'w', 'i1')
        self.tick(); self.b.done(rid, 'i1', 'answer\n' + V, extra={'timing': {'claim_wait_s': 5.0, 'agent_s': 412.5}})
        th = self.card(rid)['thread']
        i = next(n for n, x in enumerate(th) if x.get('kind') == 'done')
        self.assertIn('waited to be claimed 5 s · agent until its ab done 412.5 s', th[i + 1]['text'])
        self.assertIn('member timing: waited to be claimed 5 s · agent until its ab done 412.5 s',
                      item_lines(self.b.fold()[rid]))

    def test_board_resume_starts_a_round(self):
        # R1197: wait -> the board resumes it -> a fresh claim: each run is its own round, so earlier runs fold
        rid = self.b.post('request', 'w', 'user', 'big one')['id']
        self.b.claim(rid, 'w', 'i1')
        c1 = self.b.post('request', 'w', 'w', 'part 1', parent=rid)['id']
        self.tick(); self.b.wait(rid, 'i1', ['children'], 'split, back when done\n' + V, resume=True)
        self.b.claim(c1, 'w', 'o1')
        self.tick(); self.b.done(c1, 'o1', 'part 1 done\n' + V)
        self.tick(); self.b.claim(rid, 'w', 'i2')
        self.tick(); self.b.done(rid, 'i2', 'all done\n' + V)
        th = [x for x in self.card(rid)['thread'] if x['who'] != 'system']
        # R2917: the child sits in the thread where it was posted, before the wait that hands it on
        self.assertEqual([(x.get('kind') or x['who'], x['round']) for x in th],
                         [('child', 1), ('wait', 1), ('note', 2), ('done', 2)])
        self.assertEqual(th[0]['id'], c1)
        self.assertTrue(th[2].get('resumed'))
        self.assertIn('接着做', th[2]['text'])
        # R6606: the resume note does not copy the wait result; the done says it adds to 1 result shown above
        self.assertNotIn('split, back when done', th[2]['text'])
        self.assertEqual(th[3]['given'], 1)
        self.assertEqual(th[3]['text'], 'all done\n' + V)

    def test_settled_parent_does_not_repeat_child_results(self):
        rid = self.b.post('request', 'w', 'user', 'big one')['id']
        self.b.claim(rid, 'w', 'i1')
        c1 = self.b.post('request', 'w', 'w', 'part 1', parent=rid)['id']
        self.tick(); self.b.wait(rid, 'i1', ['children'], 'split into parts\n' + V)
        self.b.claim(c1, 'w', 'o1')
        self.tick(); self.b.done(c1, 'o1', 'part 1 done in abc\n' + V)
        card = self.card(rid)
        self.assertEqual(card['state'], 'done')
        texts = '\n'.join(str(x.get('text')) for x in card['thread'])
        self.assertNotIn('part 1 done in abc', texts)            # the child's row (card['children']) has it
        self.assertEqual([x['who'] for x in card['thread']].count('child'), 1)   # R2917: one timeline entry
        self.assertIn('part 1 done in abc', card['children'][0]['result'])
        self.assertFalse(card['children'][0]['asks_user'])       # R2282: an instance's part, labelled "result"
        wait = next(x for x in card['thread'] if x.get('kind') == 'wait')
        self.assertEqual(wait['on'], ['children'])
        self.assertTrue(wait['text'].startswith('split into parts'))
        self.assertIn('settled it once children', card['thread'][-1]['text'])
        self.assertFalse(any(x.get('kind') == 'item' and x.get('id') == c1 for x in card['thread']))

    def test_question_sits_in_the_thread(self):
        rid = self.b.post('request', 'w', 'user', 'pick one')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick()
        q = self.b.post('request', 'user', 'w', f'A or B for {rid}?', refs=[rid])['id']   # R2524: hosts only via links
        card = self.card(rid)
        self.assertIn(('question', q), [(x['who'], x.get('id')) for x in card['thread']])

    def order(self, rid):
        return [(x['who'], x.get('kind') or x.get('id')) for x in self.card(rid)['thread'] if x['who'] != 'system']

    def test_question_follows_the_reply_written_with_it(self):
        # R742: the instance posts its question, then its reply; the reply reads first, the question after it
        rid = self.b.post('request', 'w', 'user', 'raise the limit?')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick(); q = self.b.post('request', 'user', 'w', 'to how many?', parent=rid)['id']
        self.tick(); self.b.wait(rid, 'i1', ['children'], 'the limit saves no tokens\n' + V)
        self.assertEqual(self.order(rid), [('agent', 'wait'), ('question', q)])
        # answered: the settled done is bookkeeping, the question stays after the reply
        self.b.claim(q, 'user', 'ui')
        self.tick(); self.b.done(q, 'ui', 'A')
        self.assertEqual(self.order(rid), [('agent', 'wait'), ('question', q)])   # R2917: no 'child' copy of it
        # R2282: in the children list this row is a question to you; its result is your answer
        kid = next(c for c in self.card(rid)['children'] if c['id'] == q)
        self.assertTrue(kid['asks_user'])

    def test_reply_after_the_answer_stays_after_the_question(self):
        rid = self.b.post('request', 'w', 'user', 'pick one')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick(); self.b.note(rid, 'two ways to do it', by='w', instance='i1')
        self.tick(); q = self.b.post('request', 'user', 'w', f'A or B for {rid}?', refs=[rid])['id']   # R2524: hosts only via links
        self.b.claim(q, 'user', 'ui')
        self.tick(); self.b.done(q, 'ui', 'B')
        self.tick(); self.b.done(rid, 'i1', 'did B\n' + V)
        self.assertEqual(self.order(rid), [('agent', 'note'), ('question', q), ('agent', 'done')])

    def test_cancelled_question_stays_in_its_round(self):
        # R2177: a sub-item's question, cancelled seconds later, while the parent waits on children; the parent is
        # resumed and finishes: the question stays in round 1 (which folds), not after the final result
        rid = self.b.post('request', 'w', 'user', 'big one')['id']
        self.b.claim(rid, 'w', 'i1')
        c1 = self.b.post('request', 'w', 'w', 'part 1', parent=rid)['id']
        self.tick(); self.b.wait(rid, 'i1', ['children'], 'split, back when done\n' + V, resume=True)
        self.b.claim(c1, 'w', 'o1')
        self.tick(); q = self.b.post('request', 'user', 'w', 'drop it?', parent=c1)['id']
        self.tick(); self.b.cancel(q, 'w', reason='reposted')
        self.tick(); self.b.done(c1, 'o1', 'part 1 done\n' + V)
        self.tick(); self.b.claim(rid, 'w', 'i2')
        self.tick(); self.b.done(rid, 'i2', 'all done\n' + V)
        th = [x for x in self.card(rid)['thread'] if x['who'] != 'system']
        self.assertEqual([(x.get('kind') or x['who'], x['round']) for x in th],
                         [('child', 1), ('wait', 1), ('question', 1), ('note', 2), ('done', 2)])

    def test_answered_question_stays_in_its_round(self):
        # R2177: answered after the board resumed the task: still not after the next round's messages
        rid = self.b.post('request', 'w', 'user', 'big one')['id']
        self.b.claim(rid, 'w', 'i1')
        c1 = self.b.post('request', 'w', 'w', 'part 1', parent=rid)['id']
        self.tick(); self.b.wait(rid, 'i1', ['children'], 'split, back when done\n' + V, resume=True)
        self.b.claim(c1, 'w', 'o1')
        self.tick(); q = self.b.post('request', 'user', 'w', f'A or B for {c1}?', refs=[c1])['id']
        self.tick(); self.b.done(c1, 'o1', 'part 1 done\n' + V)
        self.tick(); self.b.claim(rid, 'w', 'i2')
        self.tick(); self.b.done(rid, 'i2', 'all done\n' + V)
        self.b.claim(q, 'user', 'ui')
        self.tick(); self.b.done(q, 'ui', 'A')
        th = [x for x in self.card(rid)['thread'] if x['who'] != 'system']
        self.assertEqual([(x.get('kind') or x['who'], x['round']) for x in th],
                         [('child', 1), ('wait', 1), ('question', 1), ('note', 2), ('done', 2)])

    def test_question_stays_before_your_next_note(self):
        rid = self.b.post('request', 'w', 'user', 'pick one')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick(); q = self.b.post('request', 'user', 'w', f'A or B for {rid}?', refs=[rid])['id']   # R2524: hosts only via links
        self.tick(); self.b.note(rid, 'just do A', by='user', instance='ui')
        self.tick(); self.b.note(rid, 'ok, doing A', by='w', instance='i1')
        self.assertEqual(self.order(rid), [('question', q), ('user', 'note'), ('agent', 'note')])

    def test_cross_family_result_is_a_message(self):
        # R4121: another family's card posts its result back as `note --child fam:Rnn`; it is not in children,
        # so the thread shows it as a message (a local child's result note stays out: its row has it)
        rid = self.b.post('request', 'w', 'user', 'ask the experts')['id']
        self.b.claim(rid, 'w', 'i1')
        c1 = self.b.post('request', 'w', 'w', 'part 1', parent=rid)['id']
        self.tick(); self.b.done(rid, 'i1', 'asked expert-family R370\n' + V, force=True)
        self.tick(); self.b.note(rid, 'R370 answer: use X', by='expert-family', child='expert-family:R370')
        self.tick(); self.b.note(rid, 'local part result', by='w', child=c1)
        th = self.card(rid)['thread']
        xr = [x for x in th if x.get('kind') == 'xresult']
        self.assertEqual([(x['family'], x['id'], x['text']) for x in xr], [('expert-family', 'R370', 'R370 answer: use X')])
        self.assertNotIn('local part result', '\n'.join(str(x.get('text')) for x in th))

    def test_recheck_conclusion_sits_where_it_arrived(self):
        # R4121: the recheck card (R3464) is flagged and placed at its done time, after later messages
        rid = self.b.post('request', 'w', 'user', 'speed it up')['id']
        self.b.claim(rid, 'w', 'i1')
        self.tick()
        self.b.wait(rid, 'i1', ['merges:1'], 'faster\n复查: 耗时 | 现在 3s | 预期 1s | 何时 1 次合并\n' + V,
                    deadline_s=86400)
        self.tick(); new = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)[0][1]
        self.tick(); self.b.note(rid, 'later remark', by='user', instance='ui')
        self.b.claim(new, 'w', 'o1')
        self.tick(); self.b.done(new, 'o1', '达到：1s\n' + V)
        card = self.card(rid)
        kid = next(c for c in card['children'] if c['id'] == new)
        self.assertTrue(kid['recheck'])
        self.assertIn('达到', kid['result'])
        order = [(x['who'], x.get('kind') or x.get('id')) for x in card['thread'] if x['who'] != 'system']
        self.assertEqual(order[-2:], [('user', 'note'), ('child', new)])


if __name__ == '__main__':
    unittest.main()
