"""R5289 (the user, R5281 A): standing coverage for board_text.host_tasks / answer_taken.

Every kind of record the console shows the user -- a question, a follow-up question, a notice, a report, another
family's result, a recheck card, the daemon's eta check card, a sub-card's result -- must show on at least one task
card or in Waiting on you. And the daemon (core Tick.acted_on, orphan_replies) and the console
(views_tasks.awaiting_followup) must agree on whether the user's answer was taken. A new kind of record that is
not wired into host_tasks fails here instead of quietly showing nowhere (seven patches before: R4463, R4183,
R4121, R4296, R4975, I4962, R2146/R2524)."""
import os
import re
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board, host_tasks  # noqa: E402
from test_board import Clock  # noqa: E402
from test_ui import make_family  # noqa: E402

V = '怎么验证: 控制台 Tasks 里看'


def _strings(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _strings(v)
    elif isinstance(x, str):
        yield x


class HostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)
        self.clock = Clock()
        self.b = Board(os.path.join(self.fdir, '_board'), clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        self.clock.t += 5

    def snap(self):
        from brickyard.ui import views
        return views.Snapshot(self.fdir, now=self.clock.t)

    def where(self, rid):
        """-> ('task', tid) for each task card showing rid (in any field of the card), ('waiting', None) when the
        Waiting on you column shows it."""
        from brickyard.ui import views
        snap = self.snap()
        pat = re.compile(rf'\b{rid}\b')
        out = []
        for c in views.tasks(snap)['tasks']:
            if c['id'] != rid and any(pat.search(s) for s in _strings(
                    [c['questions'], c['notes'], c['thread'], c['children'], c['progress']])):
                out.append(('task', c['id']))
        if any(x.get('id') == rid or x.get('card') == rid for x in views.waiting(snap)['items']):
            out.append(('waiting', None))
        return out

    def test_every_kind_of_record_shows_somewhere(self):
        b, tick = self.b, self.tick
        t = b.post('request', 'w', 'user', 'build it')['id']
        b.claim(t, 'w', 'i1'); tick()
        sub = b.post('request', 'w', 'w', 'part one', parent=t)['id']; tick()
        b.claim(sub, 'w', 'i2'); tick()
        recs = {}
        # a sub-card with a recheck: its recheck card's conclusion must reach the user's card
        b.wait(sub, 'i2', ['merges:1'], 'faster\n复查: 耗时 | 现在 3s | 预期 1s | 何时 1 次合并\n' + V, deadline_s=86400)
        tick()
        rc = b.fire_rechecks(self.clock.t, lambda tt, i=None: 1)[0][1]
        recs['recheck card'] = rc
        b.claim(rc, 'w', 'o1'); tick()
        b.done(rc, 'o1', '达到：1s\n' + V); tick()
        recs['question'] = q = b.post('request', 'user', 'w', 'A or B?', refs=[sub], instance='i2')['id']; tick()
        recs['follow-up question'] = b.post('request', 'user', 'w', 'and C?', refs=[q], instance='i2')['id']; tick()
        recs['notice'] = b.post('notice', 'user', 'w', 'FYI: started', parent=sub, instance='i2')['id']; tick()
        recs['report'] = b.post('report', 'user', 'w', 'halfway report', refs=[sub], instance='i2')['id']; tick()
        recs['orphan notice'] = b.post('notice', 'user', 'w', 'something unrelated', instance='i2')['id']; tick()
        recs['orphan question'] = b.post('request', 'user', 'w', 'a plan-wide doubt?', instance='i2')['id']; tick()
        recs['eta check card'] = chk = b.post('request', 'w', 'daemon', f'look at {sub} (slow)', 'is it stuck?',
                                              refs=[sub])['id']; tick()
        b.note(sub, 'other family: done X', by='fx', child='fx:R9')
        tick()
        kid = b.post('request', 'w', 'w', 'part two', parent=t)['id']; tick()
        b.claim(kid, 'w', 'i3'); tick()
        b.done(kid, 'i3', 'part two done\n' + V); tick()
        recs['sub-card result'] = kid
        for kind, rid in recs.items():
            with self.subTest(kind=kind, id=rid):
                self.assertTrue(self.where(rid), f'{kind} {rid} shows on no task card and not in Waiting on you')
        # another family's result posted onto the sub-card reaches the user's card (R4121 via host_tasks)
        card = next(c for c in __import__('brickyard.ui.views', fromlist=['x']).tasks(self.snap())['tasks']
                    if c['id'] == t)
        xr = [x for x in card['thread'] if x.get('kind') == 'xresult']
        self.assertEqual([(x['family'], x['id'], x.get('on')) for x in xr], [('fx', 'R9', sub)])
        # hosted ones hang on the user's task, the orphans only in Waiting
        for kind in ('question', 'follow-up question', 'notice', 'report', 'eta check card', 'recheck card'):
            self.assertIn(('task', t), self.where(recs[kind]), kind)
        for kind in ('orphan notice', 'orphan question'):
            self.assertEqual(self.where(recs[kind]), [('waiting', None)], kind)
        # the recheck card's conclusion is copied once onto the user's card (R4296), not shown twice
        self.assertEqual(sum('达到' in s for s in _strings(card['thread'])), 1)
        # the eta check is found by its ref, whatever its title (R4975)
        from brickyard.ui import views
        snap = self.snap()
        self.assertEqual(views.eta_check(snap, dict(snap.items[sub], claim_t=0))['id'], chk)

    def test_question_never_hangs_by_text_but_a_notice_does(self):
        # R2146/R2524: a question with no links stays out of the cards its text names; a notice falls back to them
        t = self.b.post('request', 'w', 'user', 'task')['id']
        q = self.b.post('request', 'user', 'w', f'about {t}?')['id']
        n = self.b.post('notice', 'user', 'w', f'done with {t}')['id']
        items = self.b.fold()
        self.assertEqual(host_tasks(items, items[q]), {})
        self.assertEqual(host_tasks(items, items[n]), {t: ['mention']})


class AnswerTakenTests(unittest.TestCase):
    """The daemon's acted_on and the console's awaiting_followup are one test (board_text.answer_taken)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)
        self.clock = Clock()
        self.b = Board(os.path.join(self.fdir, '_board'), clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        self.clock.t += 5

    def verdicts(self, q, patch=None):
        from brickyard.daemon.core import Tick
        from brickyard.ui import views
        snap = views.Snapshot(self.fdir, now=self.clock.t)
        if patch:
            patch(snap.items)
        ended = {}
        for e in snap.events:
            if e['op'] in ('done', 'cancel') and e.get('id'):
                ended[e['id']] = max(ended.get(e['id'], 0), e['t'])
        it = snap.items[q]
        daemon = Tick.acted_on(types.SimpleNamespace(items=snap.items), it, it['from'], ended[q], ended)
        console = not views.awaiting_followup(snap, it)
        return daemon, console

    def ask(self, task):
        q = self.b.post('request', 'user', 'w', 'A or B?', refs=[task], instance='i1')['id']; self.tick()
        self.b.claim(q, 'user', 'ui'); self.b.done(q, 'ui', 'A'); self.tick()
        return q

    def test_daemon_and_console_agree(self):
        b, tick = self.b, self.tick
        t = b.post('request', 'w', 'user', 'task')['id']
        b.claim(t, 'w', 'i1'); tick()
        cases = []
        q1 = self.ask(t)
        cases.append(('untouched', q1, None, False))
        q2 = self.ask(t)
        b.post('notice', 'user', 'w', f'did A for {q2}', instance='i1'); tick()
        cases.append(('asker posted naming it', q2, None, True))
        q3 = self.ask(t)
        b.read(q3, 'w'); tick()
        cases.append(('asker read it', q3, None, True))
        q4 = self.ask(t)
        sib = b.post('request', 'w', 'w', 'sibling', parent=t)['id']; tick()
        b.claim(sib, 'w', 'i2'); b.done(sib, 'i2', f'{q4} is for the parent\n' + V); tick()

        def waits(items):
            items[t] = dict(items[t], state='claimed',
                            waiting={'on': ['children'], 'pending': [f'user:{q4} (answered, not acted on)']})
        cases.append(('a card still waits on it (I4962)', q4, waits, False))
        cases.append(('a result names it, nobody waits', q4, None, True))
        t2 = b.post('request', 'w', 'user', 'task 2')['id']
        b.claim(t2, 'w', 'i1'); tick()
        q5 = self.ask(t2)
        b.done(t2, 'i1', 'finished\n' + V); tick()
        cases.append(('asker finished the linked task after (R1014)', q5, None, True))
        for name, q, patch, taken in cases:
            with self.subTest(name):
                d, c = self.verdicts(q, patch)
                self.assertEqual(d, c, f'daemon says {d}, console says {c}')
                self.assertEqual(d, taken)


if __name__ == '__main__':
    unittest.main()
