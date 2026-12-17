"""Console UX (board R73-R75): answer options, Active-until-read with read / quote / rewind, and console
restarts the daemon carries out after the user approves them.

Run: python -m pytest tests/test_console_ux.py   (from the repo root)
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from realprocs import end_recorded  # noqa: E402
from test_ui import ServerBase, make_family  # noqa: E402

from brickyard import cli  # noqa: E402
from brickyard.board import Board, BoardError, bundled_options, option_answer, parse_option, picked_option  # noqa: E402
from brickyard.daemon import console, tick  # noqa: E402
from brickyard.daemon.core import Tick  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.procs import proc_ctime  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui import views  # noqa: E402
from polfile import write_policy  # noqa: E402


# ====================================================================== R75 options
class OptionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = Board(os.path.join(self.tmp.name, '_board'))
        self.b.ensure()

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_option(self):
        self.assertEqual(parse_option('A|Default to top|recommended'), {'key': 'A', 'label': 'Default to top',
                                                                         'desc': 'recommended'})
        self.assertEqual(parse_option('B'), {'key': 'B', 'label': 'B', 'desc': ''})
        self.assertEqual(parse_option('C|x|a|b')['desc'], 'a|b')
        with self.assertRaises(BoardError):
            parse_option('|label')

    def test_post_and_fold(self):
        ev = self.b.post('request', 'user', 'w', 'pick one', options=[parse_option('A|one'), parse_option('B|two|d')],
                         recommend='B')
        it = self.b.fold()[ev['id']]
        self.assertEqual([o['key'] for o in it['options']], ['A', 'B'])
        self.assertEqual(it['recommend'], 'B')
        plain = self.b.post('request', 'user', 'w', 'free text')
        self.assertNotIn('options', plain)                       # no options -> nothing extra in the log
        self.assertEqual(self.b.fold()[plain['id']]['options'], [])
        with self.assertRaises(BoardError):
            self.b.post('request', 'user', 'w', 'x', options=[parse_option('A'), parse_option('A')])
        with self.assertRaises(BoardError):
            self.b.post('request', 'user', 'w', 'x', options=[parse_option('A')], recommend='Z')

    def test_answer_text_and_pick(self):
        it = {'id': 'R1', 'options': [parse_option('A|one'), parse_option('B|two')]}
        self.assertEqual(option_answer(it, 'B'), 'B: two')
        self.assertEqual(option_answer(it, 'A', '  but later '), 'A: one\nbut later')
        with self.assertRaises(BoardError):
            option_answer(it, 'C')
        self.assertEqual(picked_option(dict(it, result='B: two')), 'B')
        self.assertEqual(picked_option(dict(it, result='A')), 'A')
        self.assertIsNone(picked_option(dict(it, result='Banana')))

    def test_bundled_options_are_the_ones_naming_another_option_plus_more(self):
        # R5556: the wordings are those of cards on the brickyard board (the option that bundled, then the rest)
        def found(*specs):
            return [k for k, _ in bundled_options([parse_option(s) for s in specs])]
        a = 'A|按上面做|最稳'
        for b in ('B|A 全部，加上 R5421 说的两个交接缺口', 'B|不做 deployment|同 A，另外发一张卡装上提交守卫',
                  'B|A 再加上隔一段时间复查', 'B|同 A，并且每次撤销再给你发一条通知', 'B|A 全做，再加可选的 --watch',
                  'B|在 A 的基础上，只有结论是“没达到”时才推回原卡', 'B|A 之外，建新族时自动发一张 Clarify 卡',
                  'B|A + 架构示意动画', 'B|改表述，同时加程序检查|A 的全部改动，再加上：ab done 时退回一次',
                  'B|same as A, plus the tests', 'B|A and also the docs', 'B|the docs on top of A'):
            self.assertEqual(found(a, b), ['B'], b)
        self.assertEqual(found(a, 'B|two', 'C|A 和 B 都做'), ['C'])
        self.assertEqual(found(a, 'B|two', 'C|both A and B'), ['C'])
        self.assertEqual(bundled_options([parse_option(a), parse_option('B|A  全部， 加上 x')]), [('B', 'A 全部')])
        # another way told by its difference from A, a pointer to an option of another card, a comparison, the
        # option's own key, a word that only starts with a key: alternatives, not bundles
        for b in ('B|和 A 一样，但 review 写好后直接发到 GitHub', 'B|有选项的按 A，没选项的问题去掉问号提示',
                  'B|只补漏|就是 R3843 的 A：改动最小', 'B|先手工试几张|再决定要不要做 A。最省，但容易漏',
                  'B|比 A 慢，但不用改代码', 'B|B 全部，加上测试', 'B|A quick fix plus tests', 'B|Add a test + docs'):
            self.assertEqual(found(a, b), [], b)
        self.assertEqual(found('A|只有一个选项，A 全部'), [])
        self.assertEqual(bundled_options(None), [])


    def test_cli_option_flags(self):
        args = ['--board', self.b.root, '--as', 'w', '--instance', 'i1', 'post', '--to', 'user',
                '--title', 'which?', '--option', 'A|one|first', '--option', 'B|two', '--recommend', 'A',
                '--needs-changes']
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = cli.main(args)
        self.assertEqual(rc, 0)
        rid = out.getvalue().strip()
        it = self.b.fold()[rid]
        self.assertEqual((it['options'][0]['desc'], it['recommend']), ('first', 'A'))
        self.assertIs(it.get('needs_changes'), True)   # R14079
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(['--board', self.b.root, 'show', rid])
        self.assertIn('option A: one (recommended) - first', out.getvalue())


class OptionsServerTest(ServerBase):
    def test_pick_an_option(self):
        q = self.board.post('request', 'user', 'female', 'merchant or mine?', instance='f1', wait=True,
                            options=[parse_option('A|merchant|deadline'), parse_option('B|mine')], recommend='A')
        wq = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'question'][0]
        self.assertEqual(([o['key'] for o in wq['options']], wq['recommend']), (['A', 'B'], 'A'))
        self.assertEqual(self.c.post('/api/answer', {'id': q['id'], 'option': 'Z'})[0], 400)
        code, res, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'B', 'text': 'merchant can wait'})
        self.assertEqual(code, 200)
        self.assertEqual(self.items()[q['id']]['result'], 'B: mine\nmerchant can wait')

    def test_restart_request_gets_default_options(self):
        self.board.post('request', 'user', 'scripts', 'restart the console please', type=console.TYPE, instance='s1')
        wq = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'question'][0]
        self.assertEqual([o['key'] for o in wq['options']], ['approve', 'reject'])
        self.assertEqual(wq['recommend'], 'approve')

    def test_enter_submits_and_ime_guard_in_page(self):
        js = self.c.get('/app.js')[1]
        self.assertIn('isComposing', js)
        self.assertIn('keyCode !== 229', js)
        self.assertNotIn('ctrlKey', js)                 # Ctrl+Enter is gone everywhere
        html = self.c.get('/')[1]
        self.assertIn('Shift+Enter', html)

    def test_poll_holds_column_only_while_composing(self):   # R1431: a redraw dropped the IME's uncommitted pinyin
        js = self.c.get('/app.js')[1]
        self.assertIn("compositionstart", js)
        self.assertIn("if (!force && composingIn($('#' + k))) continue;", js)
        # R1220: the holds for a focused field, a selection and a held button are gone (the redraw patches nodes)
        for gone in ('holdRender', 'typingIn', 'selectingIn', 'pointerDown'):
            self.assertNotIn(gone, js)

    def test_redraw_patches_nodes(self):   # R1209/R1220: a redraw ate text selections and drawer clicks
        js = self.c.get('/app.js')[1]
        self.assertIn("Idiomorph.morph(el, html, { ...MORPH, ignoreActiveValue: field })", js)
        # R6533: a focused button (just clicked: Expand/Collapse, Show steps) still gets its new text
        self.assertIn("/^(INPUT|TEXTAREA|SELECT)$/.test(f.tagName)", js)
        self.assertIn("morph(el, html);", js)                            # the three columns (rerender)
        self.assertIn("morph(log, v.turns.map(", js)                     # the attach log, polled every 2s
        self.assertIn("morph(body, `<details class=\"skillcard\"${fold(`skill-${p.label}`, true)}>", js)   # a Playbook's page (R4893; its page: view went in R8245)
        # R8918: a <details> the user opened stays open because the redraw draws it open (FOLD), not by a patch rule
        self.assertNotIn("name === 'open' && how === 'remove'", js)
        self.assertNotRegex(js, r"\$\('#(tasks|waiting|sessions)'\)\.innerHTML")
        code, lib, ctype = self.c.get('/idiomorph.js')                   # vendored, served by the console itself
        self.assertEqual((code, ctype.split(';')[0]), (200, 'text/javascript'))
        self.assertIn('var Idiomorph', lib)
        html = self.c.get('/')[1]
        self.assertLess(html.index('/idiomorph.js'), html.index('/app.js'))
        self.assertIn("S.openAudit.has(key) ? ' open' : ''", js)         # audit box stays open across redraws
        self.assertIn("S.openMsgs.add(m.dataset.x)", js)                 # an unfolded brief stays unfolded

    def test_finished_read_cards_fold_in_page(self):   # R904: ticking Done rendered every card in full and lagged
        js = self.c.get('/app.js')[1]
        self.assertIn("FOLDED_BUCKETS = ['done']", js)
        self.assertIn('data-expand=', js)
        self.assertIn('if (d.expand)', js)
        self.assertIn('.card.task.folded', self.c.get('/app.css')[1])
        # R5379/R5407: every card has the toggle and starts folded in every column; unfolded ones live in S.openCards
        # (R13079: the card drawer draws the same card always expanded)
        self.assertIn('const opened = drawer || S.openCards.has(t.id);', js)
        # R13170: .map(taskCard) passed the list index as `drawer`: every card but the first lost its toggle
        self.assertNotIn('.map(taskCard)', js)
        self.assertIn('drawer = drawer === true;', js)
        self.assertNotIn('closedCards', js)
        self.assertIn('cards: [...S.openCards]', js)                      # kept across the console's reload
        self.assertIn('S.openCards.delete(d.read)', js)                   # R5939: Mark read folds it into Done
        # R15720: a Done card comes folded only (lite); expanding it fetches the full card once per updated_seq
        self.assertIn('if (t.lite) {', js)
        self.assertIn("api('/api/card?id=' + encodeURIComponent(t.id))", js)
        self.assertIn('if (f && f.seq === t.updated_seq) return f;', js)
        # R15720: a button is done when its reply is in; the columns follow with a conditional read, not awaited
        act = js[js.index('async function act('):js.index('// R2717: a record of what sent')]
        self.assertIn('    pullState();', act)
        self.assertNotIn('refresh(', act)


# ====================================================================== R73 read / quote / rewind
class FollowUpTest(ServerBase):
    def finish(self, text='@scripts tidy the mirror bot', result='done: commit abc123 (R?)'):
        r = self.c.post('/api/submit', {'text': text})[1]
        tid = r['id']
        self.board.claim(tid, r['to'], 's1')
        self.board.done(tid, 's1', result)
        return tid

    def card(self, tid):
        return next(c for c in self.c.get('/api/tasks')[1]['tasks'] if c['id'] == tid)

    def test_done_stays_active_until_read(self):
        tid = self.finish()
        tasks = self.c.get('/api/tasks')[1]
        self.assertEqual((tasks['live'], tasks['unread']), (1, 1))
        self.assertTrue(self.card(tid)['unread'])
        code, _, _ = self.c.post('/api/read', {'id': tid})
        self.assertEqual(code, 200)
        tasks = self.c.get('/api/tasks')[1]
        self.assertEqual((tasks['live'], tasks['unread']), (0, 0))
        # R15720: read, it sits in Done folded only (lite); its full card is /api/card's, as the page fetches on expand
        done = self.card(tid)
        self.assertEqual((done['bucket'], done['lite'], done['unread']), ('done', True, False))
        self.assertNotIn('thread', done)
        self.assertTrue(self.c.get(f'/api/card?id={tid}')[1]['task']['read'])
        self.assertTrue(self.c.post('/api/read', {'id': tid})[1]['already'])   # idempotent
        self.assertIn('user', self.items()[tid]['readers'])

    def test_disjoint_buckets(self):
        # R596 / R611: disjoint tabs instead of Active / All, finer than open / unread / done
        def submit(text):
            return self.c.post('/api/submit', {'text': text})[1]['id']
        done_id = self.finish()
        queued = submit('@scripts not picked up yet')
        working = submit('@scripts being worked on')
        self.board.claim(working, 'scripts', 's2')
        waiting = submit('@scripts merged, needs a restart')
        self.board.claim(waiting, 'scripts', 's3')
        self.board.wait(waiting, 's3', ['restart:console'], 'final result')
        asks = submit('@scripts has a question for you')
        self.board.claim(asks, 'scripts', 's4')
        self.board.post('request', 'user', 'scripts', f'which way for {asks}?', refs=[asks], instance='s4')
        cancelled = submit('@scripts never mind')
        self.c.post('/api/cancel', {'id': cancelled})
        # R2063: an unread result sits in needs_you with the question; the question comes first
        # R2086: queued / working / waiting are one in_progress bucket; the card's stage tells them apart
        expect = {done_id: 'needs_you', queued: 'in_progress', working: 'in_progress', waiting: 'in_progress',
                  asks: 'needs_you', cancelled: 'needs_you'}
        self.assertEqual({t: self.card(t)['bucket'] for t in expect}, expect)
        self.assertEqual([self.card(t)['stage'] for t in (queued, working, waiting)], ['queued', 'working', 'waiting'])
        cards = self.c.get('/api/tasks')[1]['tasks']
        self.assertEqual([t['id'] for t in cards if t['bucket'] == 'in_progress'], [working, waiting, queued])
        order = [t['id'] for t in cards if t['bucket'] == 'needs_you']
        self.assertEqual(order[0], asks)
        self.assertEqual(set(order), {asks, done_id, cancelled})
        self.c.post('/api/read', {'id': done_id})
        self.c.post('/api/read', {'id': cancelled})
        # R2064: a read cancelled card folds into Done; no Cancelled bucket
        self.assertEqual((self.card(done_id)['bucket'], self.card(cancelled)['bucket']), ('done', 'done'))
        self.assertEqual(self.c.get('/api/tasks')[1]['counts'],
                         {'in_progress': 3, 'needs_you': 1, 'done': 2})
        old = self.c.get('/api/tasks?page=cancelled')   # an older console's page name still answers, as Done
        self.assertEqual((old[0], old[1]['page'], len(old[1]['tasks'])), (200, 'done', 2))
        html = self.c.get('/')[1]
        js = self.c.get('/app.js')[1]
        self.assertIn('id="task-filter" class="msel"', html)        # R635: a multi-select, its boxes built from TASK_BUCKETS
        self.assertIn('S.filter.includes(t.bucket)', js)            # shows the union of the picked buckets
        for v in views.BUCKETS:
            self.assertIn(f'{v}: [', js)     # the page knows every bucket the server sends
        # R2085: Needs you between Waiting and Done, in the server's order and in the page's
        self.assertEqual(views.BUCKETS, ('in_progress', 'needs_you', 'done'))
        self.assertIn("working: 'in_progress'", js)   # R2086: a saved queued / working / waiting filter maps over
        self.assertIn("badge('queued', 'open')", js)  # the stage badge on an In progress card
        block = js[js.index('const TASK_BUCKETS = {'):]
        block = block[:block.index('\n};')]
        self.assertEqual([block.index(f'{v}: [') for v in views.BUCKETS],
                         sorted(block.index(f'{v}: [') for v in views.BUCKETS))
        self.assertIn("S.filter = want.length ? want : ['needs_you']", js)   # the default pick is unchanged
        self.assertIn("unread: 'needs_you'", js)   # R2063: a saved 'unread' filter maps to the merged bucket
        self.assertNotIn('value="all"', html)
        self.assertNotIn('value="open"', html)
        self.assertNotIn('data-all=', js)          # R2084: no All / Only needs you shortcut buttons in the menu
        self.assertNotIn('Only needs you', js)

    def test_answered_user_wait_moves_from_needs_you_to_in_progress(self):
        """R2492: a card in `ab wait --on user` sits in Needs you only while its question to you is still open.
        Once you answer it, acting on the answer is the agent's turn, so the card moves to In progress (its
        claimed+waiting stage) instead of being pinned in Needs you forever by the stale bare `user` pending."""
        tid = self.c.post('/api/submit', {'text': '@scripts split this up'})[1]['id']
        self.board.claim(tid, 'scripts', 's1')
        q = self.board.post('request', 'user', 'scripts', f'how to split {tid}?',
                            options=[parse_option('A|one'), parse_option('B|two')], refs=[tid], instance='s1')['id']
        self.board.wait(tid, 's1', ['user'], 'asked how to split; final result')
        c = self.card(tid)
        self.assertEqual((c['open_questions'], c['bucket']), (1, 'needs_you'))     # question still open -> your turn
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: one')                                         # you answer it
        c = self.card(tid)
        self.assertEqual((c['open_questions'], c['bucket'], c['stage']), (0, 'in_progress', 'waiting'))
        self.assertEqual(self.items()[tid]['state'], 'claimed')   # board still holds it waiting; not auto-settled

    def test_done_is_paged(self):
        # R1036: /api/tasks no longer sends every finished card; live ones always, Done one page at a time
        done = []
        for i in range(5):
            tid = self.finish(f'@scripts job {i}')
            self.c.post('/api/read', {'id': tid})
            done.append(tid)
        live = self.c.post('/api/submit', {'text': '@scripts still queued'})[1]['id']
        snap = views.Snapshot(self.fdir)
        first = views.tasks(snap, limit=2)
        self.assertEqual([c['id'] for c in first['tasks']], [live, done[4], done[3]])   # live first, newest done
        self.assertEqual((first['live'], first['total'], first['counts']['done']), (1, 6, 5))
        self.assertEqual(first['more'], {'done': 3})
        page = views.tasks(snap, page='done', offset=2, limit=2)
        self.assertEqual([c['id'] for c in page['tasks']], [done[2], done[1]])
        self.assertEqual(page['more'], 1)
        self.assertEqual(page['tasks'][0]['bucket'], 'done')
        self.assertIn('timeline', page['tasks'][0])                   # a full card, same as the first page's
        # over HTTP: the default page, the next page, a bad page name
        code, body, _ = self.c.get('/api/tasks')
        self.assertEqual((code, body['limit'], body['more']['done']), (200, views.DONE_PAGE, 0))
        self.assertEqual(len(body['tasks']), 6)
        code, body, _ = self.c.get('/api/tasks?page=done&offset=4&limit=2')
        self.assertEqual((code, [c['id'] for c in body['tasks']], body['more']), (200, [done[0]], 0))
        self.assertEqual(self.c.get('/api/tasks?page=working')[0], 400)
        self.assertEqual(self.c.get('/api/tasks?page=done&offset=x')[0], 400)
        js = self.c.get('/app.js')[1]
        self.assertIn('data-more=', js)
        self.assertIn('/api/tasks?page=', js)

    def test_cancelled_also_waits_for_read_and_open_cannot_be_read(self):
        tid = self.c.post('/api/submit', {'text': '@scripts x'})[1]['id']
        self.assertEqual(self.c.post('/api/read', {'id': tid})[0], 400)      # still open
        self.c.post('/api/cancel', {'id': tid})
        self.assertTrue(self.card(tid)['unread'])
        self.assertEqual(self.c.post('/api/read', {'id': tid})[0], 200)
        q = self.board.post('request', 'user', 'female', 'not a task')
        self.assertEqual(self.c.post('/api/read', {'id': q['id']})[0], 400)  # not the user's task

    def test_quote(self):
        tid = self.finish(result='line one\nline two')
        self.assertEqual(self.c.post('/api/quote', {'id': tid, 'text': ' '})[0], 400)
        code, r, _ = self.c.post('/api/quote', {'id': tid, 'text': 'now do the same for the female route'})
        self.assertEqual(code, 200)
        new = self.items()[r['id']]
        self.assertEqual((new['to'], new['from'], new['refs'], new['wait']), ('scripts', 'user', [tid], True))
        self.assertEqual(new['title'], 'now do the same for the female route')
        self.assertIn(f'Quoting {tid}', new['body'])
        self.assertNotIn('line one', new['body'])        # R4233: the result is laid out at claim, not copied
        from brickyard.itemview import item_lines
        self.assertIn('> line one\n> line two', '\n'.join(item_lines(new, self.items())))
        # R4201: quoting leaves it unread, in Needs you, so it can be quoted again for another follow-up
        self.assertNotIn('user', self.items()[tid].get('readers') or [])
        self.assertEqual(self.card(tid)['bucket'], 'needs_you')
        r2 = self.c.post('/api/quote', {'id': tid, 'text': 'and the male route too'})[1]
        self.assertEqual(self.items()[r2['id']]['refs'], [tid])

    def test_quote_of_a_members_card_does_not_copy_its_title(self):   # R16637: it would read as the owner's words
        t = self.board.post('request', 'scripts', 'user', 'go read the other family', trigger={'member': 'alice'})['id']
        self.board.claim(t, 'scripts', 's1')
        self.board.done(t, 's1', 'done')
        n = self.c.post('/api/quote', {'id': t, 'text': 'next'})[1]['id']
        new = self.items()[n]
        self.assertIn(f'Quoting {t} (a card by member alice)', new['body'])
        self.assertNotIn('other family', new['body'])
        from brickyard.itemview import item_lines
        self.assertIn('［来自成员 alice，', '\n'.join(item_lines(new, self.items())))

    def test_authorized_quotes_shown_on_the_quoted_card(self):   # R10271 (R10238-2): warn before a 2nd authorized Quote
        tid = self.finish(result='1. do a\n2. do b')
        self.assertEqual(self.card(tid)['authorized_quotes'], [])
        self.c.post('/api/quote', {'id': tid, 'text': 'talk more', 'modify': 'discuss'})   # a Plan Quote: no warning
        self.assertEqual(self.card(tid)['authorized_quotes'], [])
        a = self.c.post('/api/quote', {'id': tid, 'text': '', 'modify': True})[1]['id']
        self.assertEqual(self.card(tid)['authorized_quotes'], [{'id': a, 'state': 'open'}])
        self.c.post('/api/cancel', {'id': a})                       # a cancelled one makes nothing: no warning
        self.assertEqual(self.card(tid)['authorized_quotes'], [])
        with open(os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        self.assertIn('<summary>quote</summary>` + quoteDupNote(t)', js)   # shown as the box opens, before any send

    def test_quote_of_a_manual_skill_card_is_a_plain_task(self):   # R5644: game-family R294 quoted Clarify card R237
        for typ, want in (('manual:reflect', None), ('reflect', 'reflect')):
            tid = self.board.post('request', 'scripts', 'user', 'a skill card', type=typ)['id']
            self.board.claim(tid, 'scripts', 's1')
            self.board.done(tid, 's1', 'done')
            code, r, _ = self.c.post('/api/quote', {'id': tid, 'text': 'what happened?'})
            self.assertEqual(code, 200)
            self.assertEqual(self.items()[r['id']].get('type'), want)

    def test_quote_intent_is_ignored(self):   # R4035: the field is gone; an old page's `intent` is dropped
        tid = self.finish(result='done')
        code, r, _ = self.c.post('/api/quote', {'id': tid, 'text': 'explain why', 'intent': 'ask'})
        self.assertEqual(code, 200)
        self.assertNotIn('intent', self.items()[r['id']])
        with open(os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        # R3576: the page's dropdown became the Allow changes switch; the Quote box sends its own boolean
        self.assertNotIn('select.intent', js)
        self.assertIn("const body = { text, modify, images, model, effort, trigger };", js)   # R4221: + effort; R14492: both boxes
        self.assertIn("act('/api/quote', Object.assign({ id: box.dataset.qid }, body)", js)
        self.assertIn("const modify = modifyValue($('select.modify', box).value);", js)

    def test_quote_carries_the_thread(self):   # R4233/R4282: every earlier round in full, laid out at claim
        from brickyard.itemview import item_lines
        t1 = self.finish(result='## Summary\nfirst answer. Then a long story.\n' + 'y' * 2000)
        t2 = self.c.post('/api/quote', {'id': t1, 'text': 'second ask\nwith detail'})[1]['id']
        self.assertEqual(self.c.post('/api/cancel', {'id': t2})[0], 200)      # cancelled: no result of its own
        t3 = self.c.post('/api/quote', {'id': t2, 'text': 'third ask'})[1]['id']
        self.c.post('/api/cancel', {'id': t3})
        t4 = self.c.post('/api/quote', {'id': t3, 'text': 'fourth'})[1]['id']
        items = self.items()
        body = items[t4]['body']
        self.assertEqual(body.count('Quoting R'), 1)                          # the body: own words + the link only
        self.assertNotIn('second ask', body)
        self.assertNotIn('yyyy', body)
        text = '\n'.join(item_lines(items[t4], items))
        thread = text.split('=== Thread so far', 1)[1]
        self.assertLess(thread.index(t1), thread.index(t2))                   # oldest first
        self.assertLess(thread.index(t2), thread.index(t3))
        self.assertIn('> second ask\n> with detail', thread)                 # the full ask, not just the title
        self.assertIn('Then a long story', thread)                          # the full result, two rounds back
        self.assertIn('y' * 2000, thread)
        self.assertEqual(text.count('y' * 2000), 1)
        self.assertIn(f'ref {t3} (cancelled): ', text)
        self.assertIn('asked + result: under "Thread so far" below', text)

    def test_thread_follows_the_quote_chain(self):   # R7936 (R7891/R7895/R7915)
        from brickyard.thread_context import quoted_ref, thread_lines, tokens
        self.assertEqual(tokens('中文ab'), 3)
        items = {
            'R1': {'id': 'R1', 'state': 'done', 'title': 'old ask', 'body': 'old ask ' + 'a' * 4000,
                   'result': 'R1 conclusion\n\nR1 long details', 'conclusion': 'R1 conclusion',
                   'basis': 'takes hours (measured once)'},
            'R2': {'id': 'R2', 'state': 'done', 'title': 'mid', 'body': 'mid\n\nQuoting R1 (old ask): …',
                   'refs': ['R9', 'R1'], 'result': 'R2 conclusion\n\nR2 details', 'conclusion': 'R2 conclusion'},
            'R3': {'id': 'R3', 'state': 'claimed', 'title': 'parent', 'body': 'parent ask', 'refs': ['R2'],
                   'children': ['R4', 'R5']},
            'R4': {'id': 'R4', 'state': 'done', 'title': 'sib', 'body': 'sib', 'result': 'sibling found X',
                   'parent': 'R3'},
            'R5': {'id': 'R5', 'state': 'claimed', 'title': 'me', 'body': 'me', 'parent': 'R3', 'refs': ['R2']},
            'R9': {'id': 'R9', 'state': 'done', 'title': 'side ref', 'body': 'side', 'result': 'side result'},
        }
        self.assertEqual(quoted_ref(items['R2']), 'R1')                     # the quoted one, not the first ref
        lines, ids = thread_lines(items['R5'], items)
        self.assertEqual(ids, {'R1', 'R2', 'R3'})          # the chain + the parent; no sibling, no side ref
        text = '\n'.join(lines)
        self.assertIn('R2 details', text)                                   # the quoted round: in full
        self.assertIn('> R1 conclusion\n> 依据：takes hours (measured once)', text)   # older: conclusion + basis
        self.assertNotIn('R1 long details', text)
        self.assertIn('(not finished', text)                                # the parent, still open: its ask
        self.assertNotIn('sibling found X', text)
        self.assertNotIn('side result', text)
        self.assertLess(text.index('R1 conclusion'), text.index('R2 details'))   # oldest first
        lines, ids = thread_lines(items['R5'], items, budget=600)
        text = '\n'.join(lines)
        self.assertEqual(ids, {'R1', 'R2', 'R3'})                           # over budget: nothing folded...
        self.assertIn('`ab show R1` for all of it', text)                   # ...the long ask is cut
        self.assertIn('依据：takes hours', text)                             # the basis never
        self.assertEqual(thread_lines(items['R9'], items), ([], set()))
        self.assertNotIn('Making the plan', '\n'.join(thread_lines(items['R5'], items)[0]))   # not authorized

    def test_thread_tells_the_making_round_to_split_the_plan(self):   # R8385 (the user, R8347)
        from brickyard.thread_context import thread_lines
        items = {
            'R1': {'id': 'R1', 'state': 'done', 'title': 'plan it', 'body': 'plan it', 'modify': False,
                   'discuss': True, 'result': 'ok\n\n1. change a\n2. change b (after item 1)'},
            'R2': {'id': 'R2', 'state': 'claimed', 'title': 'go', 'body': 'go\n\nQuoting R1 (plan it): …',
                   'refs': ['R1'], 'modify': True},
            'R3': {'id': 'R3', 'state': 'claimed', 'title': 'more', 'body': 'more\n\nQuoting R1 (plan it): …',
                   'refs': ['R1'], 'modify': False, 'discuss': True},
            'R4': {'id': 'R4', 'state': 'claimed', 'title': 'part', 'body': 'part', 'parent': 'R2', 'modify': True},
        }
        text = '\n'.join(thread_lines(items['R2'], items)[0])
        self.assertIn('--- ref R1 (done, ? -> ?, Plan)', text)          # the Plan round is marked
        self.assertIn('Making the plan (R8385)', text)                   # authorized + Quotes an unauthorized round
        self.assertIn('--parent <id>', text)
        self.assertNotIn('Making the plan', '\n'.join(thread_lines(items['R3'], items)[0]))   # another Plan round
        self.assertNotIn('Making the plan', '\n'.join(thread_lines(items['R4'], items)[0]))   # a posted part
        self.assertNotIn('latest checklist', text)                       # an old card: no checklist field
        self.assertIn("If R1's result ends in numbered items", text)     # ...so the split note reads its end

    def test_one_authorization_is_split_into_several_plans(self):   # R16673 (R16623-2, the user's R16623)
        from brickyard import plans
        from brickyard.thread_context import thread_lines
        frame = [{'id': 'R1-1', 'kind': 'limit', 'what': '分两个 plan 依次上线：先 a 后 b', 'decided': ['分开上线 (R1)']},
                 {'id': 'R1-2', 'kind': 'acceptance', 'what': 'a 好了', 'decided': ['要 a (R1)']},
                 {'id': 'R1-3', 'kind': 'todo', 'what': '做 a', 'under': 'R1-2'}]
        base = {'state': 'claimed', 'refs': ['R1'], 'modify': True, 'body': 'go', 'seq': 2}
        items = {'R1': {'id': 'R1', 'state': 'done', 'title': 'plan', 'body': 'plan', 'modify': False, 'discuss': True,
                        'result': 'x', 'fields': {'conclusion': 'c', 'checklist': frame}},
                 'R2': dict(base, id='R2', **{'from': 'user'}),
                 'R3': dict(base, id='R3', body='only R1-3', seq=3, **{'from': 'fam'}),
                 'R4': dict(base, id='R4', parent='R2', **{'from': 'fam'})}
        text = '\n'.join(thread_lines(items['R2'], items)[0])          # the round the user authorized: both ways
        for want in ('--parent <id>', 'Except when the limits', 'ab post --to <workload> --ref R1 ', 'no `--parent`',
                     '--after <the plan card before it>', 'never ask the user for another',
                     'ab wait <id> --on after:<plan card>,after:<plan card>'):
            self.assertIn(want, text)
        self.assertNotIn('One of several plans', text)
        self.assertNotIn('another part is `unverified`', text)
        self.assertIn('already split into (R16623): R3 (claimed). ', text)   # back from its wait: not posted twice
        self.assertNotIn('already split into', '\n'.join(thread_lines(
            items['R2'], {k: v for k, v in items.items() if k != 'R3'})[0]))
        text = '\n'.join(thread_lines(items['R3'], items)[0])          # a plan card it posted: its own to-dos only
        self.assertIn('One of several plans (R16623)', text)
        self.assertIn('only the to-dos this card\'s body names', text)
        self.assertIn('--parent <id>', text)
        self.assertIn('another part is `unverified`', text)
        self.assertNotIn('Except when the limits', text)               # never split again
        self.assertNotIn('One of several plans', '\n'.join(thread_lines(items['R4'], items)[0]))
        self.assertEqual([plans.plan_of(items, i) for i in ('R2', 'R3', 'R4')], ['R2', 'R3', 'R2'])

    def test_thread_carries_the_latest_checklist_on_the_quote_chain(self):   # R8587 (the user, R8573-3)
        """The R8524 -> R8531 -> R8540 case (R8565): a Plan card's checklist two rounds back, behind a side
        question that handed none, reaches the authorized card whole; the split note reads it."""
        from brickyard.thread_context import thread_lines
        plan = ('R8524-1 | 设置里内置固定公网地址\n'
                'R8524-2 | 左上角加 join 按钮，点了出申请 | after R8524-1\n'
                'dropped: none')
        items = {
            'R8524': {'id': 'R8524', 'state': 'done', 'title': 'plan', 'body': 'plan', 'modify': False,
                      'discuss': True, 'result': 'plan text', 'conclusion': '计划', 'basis': 'b1',
                      'checklist': plan},
            'R8531': {'id': 'R8531', 'state': 'done', 'title': 'side', 'body': 'side\n\nQuoting R8524 (plan): …',
                      'refs': ['R8524'], 'modify': False, 'discuss': True, 'result': 'side answer\n\n1. fix cache',
                      'conclusion': '不多余', 'basis': 'b2', 'checklist': 'none (只是回答)'},
            'R8540': {'id': 'R8540', 'state': 'claimed', 'title': 'go', 'body': 'go\n\nQuoting R8531 (side): …',
                      'refs': ['R8531'], 'modify': True},
        }
        text = '\n'.join(thread_lines(items['R8540'], items)[0])
        self.assertIn("The latest checklist on the Quote chain (R8587): R8524's", text)
        self.assertIn(plan, text)                                          # whole, not just R8524's conclusion
        self.assertIn("to the checklist above (R8524's)", text)            # the split note reads it...
        self.assertNotIn("If R8531's result ends in numbered items", text)  # ...not the quoted result's end
        self.assertLess(text.index('--- ref R8531'), text.index('latest checklist'))   # after the rounds
        text = '\n'.join(thread_lines(items['R8540'], items, budget=300)[0])
        self.assertIn(plan, text)                                          # over budget: never cut
        newer = plan.replace('dropped: none', 'R8531-1 | 状态接口改走缓存\ndropped: none')
        items['R8531'] = dict(items['R8531'], state='claimed', waiting={'note': 'x', 'checklist': newer})
        text = '\n'.join(thread_lines(items['R8540'], items)[0])
        self.assertIn("(R8587): R8531's", text)                            # the nearest list wins (a parked round too)
        self.assertIn('R8531-1 | 状态接口改走缓存', text)

    def test_thread_leaves_out_a_playbook_cards_rules(self):   # R6275 (#2): its result and the topic stay
        from brickyard.thread_context import thread_lines
        rules = 'Each round: 1. Start from the Goal. ' * 50
        items = {'R1': {'id': 'R1', 'state': 'done', 'type': 'manual:clarify', 'title': 'clarify',
                        'body': rules + '\n\nTopic: where it starts (typed by the user when starting it): 精简上下文',
                        'result': 'Clarify ended: dedup only.'},
                 'R2': {'id': 'R2', 'state': 'done', 'type': 'clarify-qa', 'title': 'Q&A', 'body': 'Round 5 ask',
                        'result': 'End', 'refs': ['R1']},     # R7936: the thread walks refs, not a ref's parent
                 'R3': {'id': 'R3', 'state': 'claimed', 'title': 'dedup', 'body': 'do it', 'refs': ['R2']}}
        text = '\n'.join(thread_lines(items['R3'], items)[0])
        self.assertNotIn('Each round', text)
        for want in ('the clarify Playbook card: its rules are not repeated here, `ab show R1`', '精简上下文',
                     'Clarify ended: dedup only.', 'Round 5 ask'):
            self.assertIn(want, text)

    def test_quoted_result_shown_once_to_the_instance(self):   # R580: the ref line does not repeat the quote
        from brickyard.itemview import item_lines
        tid = self.finish(result='the one and only result text')
        t2 = self.c.post('/api/quote', {'id': tid, 'text': 'go on'})[1]['id']
        items = self.items()
        text = '\n'.join(item_lines(items[t2], items))
        self.assertEqual(text.count('the one and only result text'), 1)
        self.assertIn(f'ref {tid} (done): ', text)
        self.assertIn('asked + result: under "Thread so far" below', text)
        other = self.board.post('request', 'scripts', 'user', 'plain ref', refs=[tid])   # any ref: same thread
        items = self.items()
        text = '\n'.join(item_lines(items[other['id']], items))
        self.assertEqual(text.count('the one and only result text'), 1)
        old = self.board.post('request', 'scripts', 'user', 'old quote',   # a body quoted before R4233: not twice
                              f'old quote\n\nQuoting {tid} (x), its result:\n> the one and only result text',
                              refs=[tid])
        items = self.items()
        text = '\n'.join(item_lines(items[old['id']], items))
        self.assertEqual(text.count('the one and only result text'), 1)
        self.assertIn("quoted in full in this card's body above", text)

    def test_quote_card_shows_rounds_as_bubbles(self):   # R1764: live from the board, oldest first, full text
        long = 'x' * 3000                                  # the body copy keeps one line per earlier round; the card does not cut
        t1 = self.finish(result='first answer ' + long)
        t2 = self.c.post('/api/quote', {'id': t1, 'text': 'second ask'})[1]['id']
        self.board.claim(t2, 'scripts', 's1')
        self.board.done(t2, 's1', 'second answer')
        t3 = self.c.post('/api/quote', {'id': t2, 'text': 'third ask'})[1]['id']
        c3 = self.card(t3)
        self.assertEqual([r['id'] for r in c3['quoted']], [t1, t2])
        self.assertEqual(c3['quoted'][0]['asked'], 'tidy the mirror bot')
        self.assertTrue(c3['quoted'][0]['result'].endswith(long))
        self.assertEqual((c3['quoted'][1]['asked'], c3['quoted'][1]['result']), ('second ask', 'second answer'))
        self.assertEqual(c3['own_text'], 'third ask')
        self.assertIn('Quoting', c3['text'])                       # body kept intact for the instance (not drawn, R232)
        self.assertEqual(self.card(t1)['quoted'], [])              # not a Quote: no bubbles, full text as before
        self.assertIsNone(self.card(t1)['own_text'])
        self.assertIn('function quotedHtml', self.c.get('/app.js')[1])

    def test_quote_round_limit(self):   # R1154: the card goes back 6 rounds (all folded); the brief carries the same 5 earlier ones
        from brickyard.ui import views
        self.assertEqual(views.QUOTE_ROUNDS, 6)

    def test_quote_waiting_task(self):   # R771: a task waiting to go live (ab wait) can be quoted too
        open_tid = self.c.post('/api/submit', {'text': '@scripts y'})[1]['id']
        self.assertEqual(self.c.post('/api/quote', {'id': open_tid, 'text': 'more'})[0], 400)   # still running
        r = self.c.post('/api/submit', {'text': '@scripts fix the bot'})[1]
        tid = r['id']
        self.board.claim(tid, r['to'], 's1')
        self.board.wait(tid, 's1', ['restart:daemon'], 'fixed in abc123\n怎么验证: bot replies')
        code, r2, _ = self.c.post('/api/quote', {'id': tid, 'text': 'also log it'})
        self.assertEqual(code, 200)
        new = self.items()[r2['id']]
        self.assertEqual((new['to'], new['refs']), ('scripts', [tid]))
        self.assertIn('not live yet: waiting on restart:daemon', new['body'])
        from brickyard.itemview import item_lines
        self.assertIn('> fixed in abc123', '\n'.join(item_lines(new, self.items())))
        self.assertEqual(self.items()[tid]['state'], 'claimed')               # the wait is left alone

    def test_quote_with_images(self):   # R2855: a Quote can carry images too, like a New task (R2820)
        import base64
        png = 'data:image/png;base64,' + base64.b64encode(b'quote-image-bytes').decode()
        tid = self.finish(result='done')
        code, r, _ = self.c.post('/api/quote', {'id': tid, 'text': 'match this mockup',
                                                'images': [{'name': 'mock.png', 'data': png}]})
        self.assertEqual(code, 200)
        att = os.path.join(self.fdir, '_runtime', 'attachments')   # R15289
        files = sorted(os.listdir(att))
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].endswith('.png'))
        body = self.items()[r['id']]['body']
        self.assertIn('Attached images', body)
        self.assertIn(files[0], body)
        self.assertIn(f'Quoting {tid}', body)                     # image block sits alongside the quoted result
        # a bad image is rejected before any board write
        before = len(self.items())
        self.assertEqual(self.c.post('/api/quote', {'id': tid, 'text': 'x',
                                                    'images': [{'data': 'data:image/tiff;base64,AAAA'}]})[0], 400)
        self.assertEqual(len(self.items()), before)
        js = self.c.get('/app.js')[1]
        self.assertIn('data-addimg', js)                          # the box (Quote and New task alike, R14492) has a 📎 button
        self.assertIn('addBoxImages', js)
        self.assertIn('const images = (boxImages[key] || [])', js)   # and sends them on the /api/quote call

    def test_rewind(self):
        """R2051/R2054: the program reverts, no agent: nothing recorded to revert -> refused, no new item.
        The git side (clean / conflict / merge queue): test_rewind.py."""
        open_tid = self.c.post('/api/submit', {'text': '@scripts y'})[1]['id']
        self.assertEqual(self.c.post('/api/rewind', {'id': open_tid})[0], 400)  # not done
        tid = self.finish()
        before = len(self.items())
        code, r, _ = self.c.post('/api/rewind', {'id': tid})
        self.assertEqual(code, 400, r)
        self.assertIn('没有找到', str(r))
        self.assertEqual(len(self.items()), before)                            # no task for an agent
        js = self.c.get('/app.js')[1]
        self.assertIn('data-rwread', js)                                        # the warning is marked read
        self.assertNotIn('Rewind: optional feedback', js)                       # R2054: no feedback box

    def start(self, text='@scripts tidy the mirror bot'):
        r = self.c.post('/api/submit', {'text': text})[1]
        self.board.claim(r['id'], r['to'], 's1')
        return r['id']

    def test_task_done_only_with_its_followups(self):   # R1987: the user deals with the task card only
        from brickyard.board import Conflict
        tid = self.start()
        fid = self.board.post('request', 'female', 'scripts', 'fix the bot config', f'From {tid}: x', instance='s1')['id']
        noise = self.board.post('request', 'female', 'scripts', 'later', 'x', after=[tid], instance='s1')['id']
        hand = self.board.post('notice', 'scripts', 'scripts', 'hand-off', f'next: claim {tid}', instance='s1')['id']
        with self.assertRaises(Conflict) as cm:
            self.board.done(tid, 's1', 'answered')
        self.assertIn(f'--on after:{fid}', str(cm.exception))
        self.assertNotIn(noise, str(cm.exception))                # waits for the task: not a follow-up
        self.assertNotIn(hand, str(cm.exception))                 # R2038: a hand-off notice is never a follow-up
        self.board.wait(tid, 's1', [f'after:{fid}'], 'answered; fix in ' + fid)
        pg = self.card(tid)['progress']
        self.assertEqual((pg['done'], pg['total'], [s['id'] for s in pg['live']]), (0, 1, [fid]))
        # R2537: every sub-item carries a status badge so done/working/queued shows at a glance
        self.assertEqual(pg['items'], [{'id': fid, 'to': 'female', 'status': 'queued'}])
        self.board.claim(fid, 'female', 'f1')
        self.board.done(fid, 'f1', 'fixed')
        self.assertEqual(self.items()[tid]['state'], 'done')
        self.assertEqual(self.card(tid)['progress'],
                         {'done': 1, 'total': 1, 'items': [{'id': fid, 'to': 'female', 'status': 'done'}], 'live': []})
        self.assertIn('t.progress', self.c.get('/app.js')[1])

    def test_subitem_question_shows_on_task(self):
        tid = self.start()
        cid = self.board.post('request', 'female', 'scripts', 'part 2', 'do it', parent=tid, instance='s1')['id']
        self.board.claim(cid, 'female', 'f1')
        self.board.post('request', 'user', 'female', 'spend $5?', f'for {cid}', refs=[cid], instance='f1', wait=True)
        c = self.card(tid)
        self.assertEqual((c['open_questions'], c['bucket']), (1, 'needs_you'))

    def test_subitem_status_badges(self):   # R2537: each sub-item's completion shows at a glance
        tid = self.start()
        working = self.board.post('request', 'female', 'scripts', 'part A', 'do it', parent=tid, instance='s1')['id']
        needs = self.board.post('request', 'female', 'scripts', 'part B', 'do it', parent=tid, instance='s1')['id']
        donec = self.board.post('request', 'female', 'scripts', 'part C', 'do it', parent=tid, instance='s1')['id']
        self.board.claim(working, 'female', 'f1')
        self.board.claim(needs, 'female', 'f2')
        self.board.post('request', 'user', 'female', 'spend $5?', f'for {needs}', refs=[needs], instance='f2')
        self.board.wait(needs, 'f2', ['user'], 'waiting for your call')
        self.board.claim(donec, 'female', 'f3')
        self.board.done(donec, 'f3', 'done')
        by_id = {s['id']: s['status'] for s in self.card(tid)['progress']['items']}
        self.assertEqual(by_id, {working: 'working', needs: 'needs_you', donec: 'done'})
        kids = {s['id']: s['status'] for s in self.card(tid)['children']}
        self.assertEqual(kids, {working: 'working', needs: 'needs_you', donec: 'done'})

    def test_question_shows_only_on_the_task_it_refs(self):   # R2146: R2137 showed on R2128 and R2132
        old = self.finish()
        tid = self.start('@scripts next step')
        q = self.board.post('request', 'user', 'scripts', 'which plan?', f'see also {old} plan B', refs=[tid],
                            instance='s1')['id']
        self.assertEqual(self.card(tid)['open_questions'], 1)
        self.assertEqual(self.card(old)['open_questions'], 0)
        # R9064: a question a task card hosts is answered there, not listed again in the Alerts block
        ws = [w['id'] for w in views.waiting(views.Snapshot(self.fdir))['items'] if w.get('type') == 'question']
        self.assertNotIn(q, ws)

    def test_question_without_links_hangs_on_no_task(self):   # R1130: R826 cited 14 old tasks; R4497: no held_by
        olds = [self.finish(), self.finish()]
        for o in olds:
            self.c.post('/api/read', {'id': o})
        tid = self.start('@scripts reflect')
        q = self.board.post('request', 'user', 'scripts', 'which principles?',
                            f'evidence: {olds[0]}, {olds[1]}', instance='s1')['id']
        self.assertEqual([self.card(o)['open_questions'] for o in olds + [tid]], [0, 0, 0])
        ws = [w['id'] for w in views.waiting(views.Snapshot(self.fdir))['items'] if w.get('type') == 'question']
        self.assertIn(q, ws)                                  # it stays in Waiting on you

    def test_followup_question_hangs_on_the_task_of_the_question_it_refs(self):   # R4463: R4438 -> R4411 -> R4408
        old = self.finish()
        self.c.post('/api/read', {'id': old})
        tid = self.start()
        q1 = self.board.post('request', 'user', 'scripts', 'fix it?', f'like {old}', refs=[tid], instance='s1')['id']
        self.board.claim(q1, 'user', 'user')
        self.board.done(q1, 'user', 'why?')
        self.board.post('request', 'user', 'scripts', 'fix it, again?', f'like {old}', refs=[q1], instance='s1')
        self.assertEqual(self.card(tid)['open_questions'], 1)
        self.assertEqual(self.card(old)['open_questions'], 0)

    def test_question_under_agent_card_skips_tasks_its_parent_names(self):   # R2524: R2515 under Reflect R2512
        olds = [self.finish(), self.finish()]
        for o in olds:
            self.c.post('/api/read', {'id': o})
        par = self.board.post('request', 'scripts', 'scripts', 'Reflect',
                              f'principles from {olds[0]} and {olds[1]}', instance='s1')['id']
        q = self.board.post('request', 'user', 'scripts', 'which skills?', f'see {olds[0]}', parent=par,
                            instance='s1')['id']
        self.assertEqual([self.card(o)['open_questions'] for o in olds], [0, 0])
        self.assertEqual(self.c.get('/api/tasks')[1]['counts']['needs_you'], 0)
        ws = [w['id'] for w in views.waiting(views.Snapshot(self.fdir))['items'] if w.get('type') == 'question']
        self.assertIn(q, ws)                                  # it stays in Waiting on you

    def test_question_body_not_clipped(self):   # R2524: R2515's 2700-char body lost its last half
        tid = self.start()
        body = ('x' * 99 + '\n') * 20 + 'END'
        self.board.post('request', 'user', 'scripts', 'long?', body, refs=[tid], instance='s1')
        self.assertEqual(self.card(tid)['questions'][0]['body'], body)

    def test_goal_drift_question_hangs_on_no_task(self):   # R108: R104 reopened the 5 example tasks it listed
        old = self.finish()
        self.board.post('request', 'user', 'scripts', 'scripts：最近的工作不在 Goal Ledger 里，Goal 要改吗？',
                        f'最近几个：\n- {old} x', instance='reconcile', type='goal-drift')
        self.assertEqual(self.card(old)['open_questions'], 0)

    def test_rewind_takes_the_subtree(self):
        tid = self.start()
        cid = self.board.post('request', 'female', 'scripts', 'part 2', 'do it', parent=tid, instance='s1')['id']
        gid = self.board.post('request', 'mirror', 'female', 'part 2b', 'more', parent=cid, instance='f1')['id']
        self.board.claim(cid, 'female', 'f1')
        self.board.claim(gid, 'mirror', 'm1')
        self.board.done(gid, 'm1', 'ok', extra={'commits': {'repo': [['1111111111aa', 'grandchild change']]}})
        self.board.done(cid, 'f1', 'ok', extra={'commits': {'repo': [['2222222222bb', 'child change']]}})
        self.board.done(tid, 's1', 'all done', extra={'commits': {'repo': [['3333333333cc', 'own change']]}})
        code, r, _ = self.c.post('/api/rewind', {'id': tid})
        self.assertEqual(code, 400, r)           # 'repo' is no git repo: each item's commits are named as not undone
        for s in (tid, cid, gid):
            self.assertIn(f'{s}: 找不到 repo', str(r))


# ====================================================================== R74 console restarts
class ConsoleTickTest(unittest.TestCase):
    def setUp(self):   # the ask-first flow (auto_restart off; the automatic one: test_autorestart.py)
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 0, 'auto_restart': False})
        self.board = Board(os.path.join(self.fdir, '_board'))
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_tick(self, newer=False):
        t = Tick(self.fdir, FakeRuntime())
        t.console_restart = lambda fdir: (self.calls.append(fdir) or (True, 'console restarted: test'))
        t.console_code_newer = lambda rec: newer
        acts = t.run()
        return [a for a in acts if a['action'].startswith('console_restart')]

    def answer(self, rid, text):
        self.board.claim(rid, 'user', 'ui', lease_s=600)
        self.board.done(rid, 'ui', text)

    def test_approve_restarts_and_tells_the_asker(self):
        rid = self.board.post('request', 'user', 'scripts', 'restart?', type=console.TYPE, instance='s1')['id']
        self.assertEqual(self.run_tick(), [])                     # unanswered: nothing
        self.answer(rid, 'approve: Restart the console')
        acts = self.run_tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual((acts[0]['id'], acts[0]['ok']), (rid, True))
        notes = [i for i in self.board.fold().values() if i['kind'] == 'notice' and rid in i['refs']]
        self.assertEqual([(n['to'], n['from']) for n in notes], [('scripts', 'daemon')])
        self.assertEqual(self.run_tick(), [])                     # acted on once
        self.assertEqual(len(self.calls), 1)

    def test_reject_and_cancel_do_nothing(self):
        a = self.board.post('request', 'user', 'scripts', 'restart?', type=console.TYPE)['id']
        b = self.board.post('request', 'user', 'scripts', 'restart?', type=console.TYPE)['id']
        self.answer(a, 'reject: Not now')
        self.board.cancel(b, 'ui', 'nah')
        acts = self.run_tick()
        self.assertEqual(self.calls, [])
        self.assertEqual([x['id'] for x in acts], [a])
        self.assertIn('not restarted', acts[0]['reason'])
        self.assertEqual(set(Registry(self.fdir).data['console_restarts']), {a, b})

    def test_proposes_once_when_code_is_newer(self):
        console.write_record(self.fdir, ['--port', '0'], '127.0.0.1', 1234, 'http://127.0.0.1:1234/')
        self.assertEqual(self.run_tick(newer=False), [])
        acts = self.run_tick(newer=True)
        self.assertEqual([a['action'] for a in acts], ['console_restart_proposed'])
        reqs = [i for i in self.board.fold().values() if i.get('type') == console.TYPE]
        self.assertEqual(len(reqs), 1)
        r = reqs[0]
        self.assertEqual((r['to'], r['from'], r['recommend']), ('user', 'daemon', 'approve'))
        self.assertEqual(self.run_tick(newer=True), [])           # still open: not asked twice
        self.answer(r['id'], 'reject: Not now')
        self.assertEqual([a['action'] for a in self.run_tick(newer=True)], ['console_restart'])
        self.assertEqual(self.run_tick(newer=True), [])           # rejected: not re-asked for this console
        self.assertEqual(self.calls, [])

    def test_policy_can_turn_proposals_off(self):
        write_policy(self.fdir, {'max_total': 0, 'propose_console_restart': False, 'auto_restart': False})
        console.write_record(self.fdir, [], '127.0.0.1', 1, None)
        try:
            self.assertEqual(self.run_tick(newer=True), [])
        except Exception as e:
            self.fail(f'policy with propose_console_restart failed: {e!r}')

    def test_record_and_code_newer(self):
        rec = console.write_record(self.fdir, ['--port', '0'], '127.0.0.1', 1, None)
        self.assertIn('daemon/console.py', rec['modules'])         # what it loaded (R397)
        rec.pop('modules')                                         # a console from before R397: the whole tree
        self.assertEqual(console.read_record(self.fdir)['pid'], os.getpid())
        self.assertTrue(console.is_running(rec))
        self.assertEqual(rec['argv'][-2:], ['--family-dir', os.path.abspath(self.fdir)])
        d = os.path.join(self.tmp.name, 'ui')
        os.makedirs(d)
        f = os.path.join(d, 'x.py')
        open(f, 'w').close()
        os.utime(f, (rec['started_t'] - 100, rec['started_t'] - 100))
        self.assertFalse(console.code_newer(dict(rec, ctime=None), d))
        os.utime(f, (rec['started_t'] + 100, rec['started_t'] + 100))
        self.assertTrue(console.code_newer(dict(rec, ctime=None), d))
        os.utime(f, (rec['started_t'] - 100, rec['started_t'] - 100))
        js = os.path.join(d, 'app.js')                     # static files are read per request: no restart (R282)
        open(js, 'w').close()
        os.utime(js, (rec['started_t'] + 100, rec['started_t'] + 100))
        self.assertFalse(console.code_newer(dict(rec, ctime=None), d))
        self.assertFalse(console.is_running(dict(rec, ctime=(proc_ctime(os.getpid()) or 0) - 1000)))   # reused pid

    def test_restart_request_and_modules_read_when_asked(self):
        # R14211: no thread looks every second / 30 seconds: the console reads console.restart when rung and
        # adds lazily imported modules when sys.modules grew (after a request, when rung)
        import types
        from unittest import mock
        from brickyard.control.common import atomic_write
        rec = console.write_record(self.fdir, ['--port', '0'], '127.0.0.1', 1, None)
        self.assertFalse(console.restart_asked(self.fdir, rec))
        atomic_write(console.request_path(self.fdir), json.dumps({'pid': rec['pid'] + 1}))
        self.assertFalse(console.restart_asked(self.fdir, rec))                # another console's request
        atomic_write(console.request_path(self.fdir), json.dumps({'pid': rec['pid']}))
        self.assertTrue(console.restart_asked(self.fdir, rec))
        self.assertFalse(os.path.exists(console.request_path(self.fdir)))      # taken once
        keep = console.modules_keeper(self.fdir, rec)
        with mock.patch('brickyard.daemon.loaded.refresh_modules') as refresh:
            keep()
            refresh.assert_not_called()                                        # nothing imported since
            with mock.patch.dict(sys.modules, {'brickyard_r14211_lazy': types.ModuleType('x')}):
                keep()
            refresh.assert_called_once()


class ConsoleRestartLiveTest(unittest.TestCase):
    """The real thing: a real console process is stopped and started again from its record."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name)
        self.recs = []

    def tearDown(self):
        end_recorded(self.recs)
        # Windows frees a killed process's files (console.log) a moment after TerminateProcess,
        # longer under the full suite's load: retry the delete (R6658)
        while True:                                         # R11189: no deadline
            try:
                self.tmp.cleanup()
                return
            except PermissionError:
                time.sleep(0.2)

    def wait_record(self, not_pid=None):
        while True:                                         # R11189: no deadline
            rec = console.read_record(self.fdir)
            if rec and rec['pid'] != not_pid:
                return rec
            time.sleep(0.2)

    def log(self):
        try:
            with open(console.log_path(self.fdir), encoding='utf-8', errors='replace') as fh:
                return fh.read()[-2000:]
        except OSError:
            return '(no log)'

    def test_restart_a_real_console(self):
        env = dict(os.environ, PYTHONPATH=console.SRC_DIR)
        # the record's pid is checked against p.pid: a Windows venv python.exe is a launcher whose child is
        # the real interpreter (another pid); brickyard needs no venv package, so start the real one
        real_py = getattr(sys, '_base_executable', None) or sys.executable
        p = subprocess.Popen([real_py, '-m', 'brickyard.ui', '--family-dir', self.fdir, '--port', '0',
                              '--no-attach'], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        rec = self.wait_record()
        self.recs += [rec, rec['launcher']]                          # children first: then the launcher
        self.assertEqual(rec['launcher']['pid'], p.pid)              # R10306-4: the console proper is its child
        ok, msg = console.restart(self.fdir, wait_s=float('inf'))   # R11189: no deadline on the real restart
        self.assertTrue(ok, msg + '\n' + self.log())
        new = console.read_record(self.fdir)
        self.recs.insert(0, new)
        self.assertNotEqual(new['pid'], rec['pid'])
        self.assertIn(f'now pid {new["pid"]}', msg)
        self.assertEqual(new['launcher']['pid'], p.pid)              # restarted by the same launcher
        self.assertIsNone(p.poll())
        self.assertTrue(console.is_running(new))

    def test_restart_asked_right_after_the_record_is_heard(self):
        """R15096: the daemon asks the moment console.json appears (daemon/console.restart: request file, then one
        ring). Before the fix the record was written before the wake port opened, so that one ring went nowhere
        and the console never looked: test_restart_a_real_console hung on it (R15062)."""
        import threading
        from unittest import mock
        from brickyard import launcher, wakeup
        from brickyard.ui import __main__ as uimain
        from brickyard.ui import server as uiserver
        real_write, real_make = console.write_record, uiserver.make_server
        stopped = threading.Event()

        def write_then_ask(fdir, *a, **kw):            # what the daemon does as soon as it reads the record
            rec = real_write(fdir, *a, **kw)
            console.atomic_write(console.request_path(fdir), json.dumps({'pid': rec['pid']}) + '\n')
            wakeup.ring_console(console.runtime_dir(fdir))
            return rec

        def make(*a, **kw):
            srv = real_make(*a, **kw)
            srv.shutdown = stopped.set
            srv.serve_forever = stopped.wait             # R11189: no deadline; before R15096 this waited forever
            return srv
        with mock.patch.object(launcher, 'child_of', return_value=os.getpid()), \
                mock.patch.object(console, 'write_record', write_then_ask), \
                mock.patch.object(uiserver, 'make_server', make), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = uimain.main(['--family-dir', self.fdir, '--port', '0', '--no-attach'])
        self.assertEqual(code, launcher.RESTART)
        self.assertFalse(os.path.exists(console.request_path(self.fdir)))   # taken by this console

    def test_no_record(self):
        ok, msg = console.restart(self.fdir)
        self.assertFalse(ok)
        self.assertIn('no console record', msg)


# ====================================================================== R85 turn history
class TurnHistoryTest(ServerBase):
    def test_history_cost_steps_and_stopped_instances(self):
        inst = self.start_scripts()
        self.c.post('/api/attach', {'instance': inst, 'text': 'status?'})
        self.rt.finish(inst, cost_usd=0.4, result='all good',
                       steps=[{'kind': 'tool', 'tool': 'Bash', 'text': 'ab inbox'}, {'kind': 'text', 'text': 'checked'}])
        v = self.c.get('/api/attach?instance=' + inst)[1]
        last = v['turns'][-1]
        self.assertEqual((last['kind'], last['reply'], last['cost_usd']), ('attach', 'all good', 0.4))
        self.assertTrue(v['steps'])
        code, st, _ = self.c.get(f'/api/steps?instance={inst}&n={last["n"]}')
        self.assertEqual(code, 200)
        self.assertEqual([s['kind'] for s in st['steps']], ['tool', 'text'])
        self.assertEqual(self.c.get(f'/api/steps?instance={inst}&n=x')[0], 400)
        self.assertEqual(self.c.get('/api/steps?instance=ghost&n=1')[0], 404)
        # the sessions column offers History; a stopped instance stays listed, read-only
        sess = self.c.get('/api/sessions')[1]
        i = next(x for w in sess['workloads'] for x in w['instances'] if x['id'] == inst)
        self.assertTrue(i['history'])
        # R5607: model/effort go to the page; no model picked on its card = the account default, flagged
        self.assertTrue(i['model_default'])
        self.assertIn('effort', i)
        reg = Registry(self.fdir)
        reg.instances[inst].update(model='claude-opus-5-5', effort='high')
        reg.save()
        # R5606: the daemon's own `daemon: <state>` note is not shown; one the instance wrote itself is
        from brickyard.control.status import write_status
        write_status(self.fdir, 'scripts', inst, note='daemon: active')
        i = next(x for w in self.c.get('/api/sessions')[1]['workloads'] for x in w['instances'] if x['id'] == inst)
        self.assertEqual((i['model'], i['model_default'], i['effort'], i['note']),
                         ('claude-opus-5-5', False, 'high', None))
        write_status(self.fdir, 'scripts', inst, note='looking at R12')
        i = next(x for w in self.c.get('/api/sessions')[1]['workloads'] for x in w['instances'] if x['id'] == inst)
        self.assertEqual(i['note'], 'looking at R12')
        reg = Registry(self.fdir)
        reg.instances[inst].update(state='stopped', stopped_t=time.time())
        reg.save()
        # R266: a normal exit leaves the sessions column at once (the list is what still runs) ...
        sess = self.c.get('/api/sessions')[1]
        self.assertNotIn(inst, [x['id'] for w in sess['workloads'] for x in w['instances']])
        # ... a failed one stays (it needs a look)
        reg = Registry(self.fdir)
        reg.instances[inst].update(state='failed')
        reg.save()
        sess = self.c.get('/api/sessions')[1]
        self.assertIn(inst, [x['id'] for w in sess['workloads'] for x in w['instances']])
        reg = Registry(self.fdir)
        reg.instances[inst].update(state='stopped')
        reg.save()
        targets = self.c.get('/api/state')[1]['attach']['instances']
        t = next(x for x in targets if x['id'] == inst)
        self.assertEqual((t['state'], t['can_send']), ('stopped', False))
        v = self.c.get('/api/attach?instance=' + inst)[1]
        self.assertFalse(v['can_send'])
        self.assertEqual(v['turns'][-1]['reply'], 'all good')

    def test_resident_runtime_reads_saved_turn_files(self):
        from brickyard.resident import ResidentRuntime

        class Proto:
            log_name = 'x'

            def parse(self, line):
                return [json.loads(line)] if line.strip() else []

            def steps(self, ev):
                return [{'kind': 'text', 'text': ev['say']}] if 'say' in ev else []

        d = os.path.join(self.tmp.name, 'logs', 'inst-1')
        os.makedirs(d)
        with open(os.path.join(d, 'turn-1.prompt.md'), 'w', encoding='utf-8') as fh:
            fh.write('wake: R1')
        with open(os.path.join(d, 'turn-1.result.json'), 'w', encoding='utf-8') as fh:
            json.dump({'ended': True, 'ok': True, 'result': 'done R1', 'cost_usd': 0.2, 'started_t': 10, 'ended_t': 70}, fh)
        with open(os.path.join(d, 'turn-1.jsonl'), 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'say': 'looking'}) + '\n' + json.dumps({'other': 1}) + '\n')
        with open(os.path.join(d, 'turn-2.prompt.md'), 'w', encoding='utf-8') as fh:
            fh.write('wake: R2')    # in flight: no result yet
        rt = ResidentRuntime(protocol=Proto(), protocol_spec='x:Proto', log_dir=os.path.join(self.tmp.name, 'logs'))
        ts = rt.turn_history({'instance': 'inst-1'})
        self.assertEqual([(t['n'], t['prompt'], t['result'], t['ended']) for t in ts],
                         [(1, 'wake: R1', 'done R1', True), (2, 'wake: R2', None, False)])
        self.assertEqual(rt.turn_steps({'instance': 'inst-1'}, 1), [{'kind': 'text', 'text': 'looking'}])
        self.assertEqual(rt.turn_steps({'instance': 'inst-1'}, 2), [])
        self.assertIsNone(rt.turn_history({'instance': 'nobody'}))

    def test_claude_event_steps(self):
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))
        import runtime_claude as rc
        ev = {'type': 'assistant', 'message': {'content': [
            {'type': 'thinking', 'thinking': 'hmm'}, {'type': 'text', 'text': ' Checking the board. '},
            {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'ab inbox', 'description': 'x'}}]}}
        self.assertEqual(rc.event_steps(ev), [{'kind': 'text', 'text': 'Checking the board.'},
                                              {'kind': 'tool', 'tool': 'Bash', 'text': 'ab inbox'}])
        res = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'content': [{'type': 'text', 'text': 'R1 open'}],
                                                         'is_error': False}]}}
        self.assertEqual(rc.event_steps(res), [{'kind': 'tool_result', 'text': 'R1 open', 'error': False}])
        self.assertEqual(rc.event_steps({'type': 'system', 'subtype': 'init'}), [])


class NoWindowTest(unittest.TestCase):
    """R88: background processes must never use DETACHED_PROCESS (it voids CREATE_NO_WINDOW, so whatever they
    start later opens a visible console window)."""

    def test_flags(self):
        from brickyard import winproc
        if os.name == 'nt':
            f = winproc.background_kw(breakaway=True)['creationflags']
            self.assertFalse(f & 0x00000008)
            self.assertTrue(f & winproc.NO_WINDOW and f & winproc.NEW_PROCESS_GROUP and f & winproc.BREAKAWAY_FROM_JOB)
            self.assertEqual(winproc.quiet_kw(), {'creationflags': winproc.NO_WINDOW})
        else:
            self.assertEqual(winproc.background_kw(), {'start_new_session': True})
            self.assertEqual(winproc.quiet_kw(), {})

    def test_claude_gets_the_inner_git_bash(self):
        """R96: Git's bin\\bash.exe launcher, started without a console, opens a visible console for its inner
        bash on every Bash call; the adapter points Claude Code at usr\\bin\\bash.exe instead."""
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))
        import runtime_claude as rc
        with tempfile.TemporaryDirectory() as root:
            inner = os.path.join(root, 'Git', 'usr', 'bin', 'bash.exe')
            os.makedirs(os.path.dirname(inner))
            os.makedirs(os.path.join(root, 'Git', 'bin'))
            open(inner, 'w').close()
            self.assertEqual(rc.quiet_git_bash(os.path.join(root, 'Git', 'bin', 'bash.exe')), inner)
            self.assertEqual(rc.quiet_git_bash(inner), inner)
            if os.name == 'nt':
                e = rc.ClaudeRuntime(dry_run=True, git_bash=inner).child_env({})
                self.assertEqual((e['CLAUDE_CODE_GIT_BASH_PATH'], e['MSYSTEM']), (inner, 'MINGW64'))
                e = rc.ClaudeRuntime(dry_run=True, git_bash=inner).child_env({'CLAUDE_CODE_GIT_BASH_PATH': 'X'})
                self.assertEqual(e['CLAUDE_CODE_GIT_BASH_PATH'], 'X')                 # an explicit env wins
                e = rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({})
                self.assertEqual(e.get('CLAUDE_CODE_GIT_BASH_PATH'), os.environ.get('CLAUDE_CODE_GIT_BASH_PATH'))

    def test_no_detached_process_anywhere(self):
        repo = os.path.dirname(HERE)
        bad = []
        for top in ('src', 'adapters'):
            for d, _, files in os.walk(os.path.join(repo, top)):
                for f in files:
                    if not f.endswith('.py') or f == 'winproc.py':
                        continue
                    with open(os.path.join(d, f), encoding='utf-8') as fh:
                        for n, line in enumerate(fh, 1):
                            code = line.split('#', 1)[0]
                            if 'DETACHED_PROCESS' in code or '0x00000008' in code:
                                bad.append(f'{f}:{n}: {line.strip()}')
        self.assertEqual(bad, [])

    def test_every_subprocess_call_hides_its_window(self):
        """R4705: console and daemon run under pythonw (no console), so a subprocess started without
        CREATE_NO_WINDOW pops up its own console window for a moment. Every subprocess.run/Popen/... in
        src/ and adapters/ must pass creationflags= or a **spread (quiet_kw()/background_kw())."""
        import ast
        repo = os.path.dirname(HERE)
        names = {'run', 'Popen', 'call', 'check_call', 'check_output'}
        bad = []
        for top in ('src', 'adapters'):
            for d, _, files in os.walk(os.path.join(repo, top)):
                for f in files:
                    if not f.endswith('.py'):
                        continue
                    path = os.path.join(d, f)
                    with open(path, encoding='utf-8') as fh:
                        tree = ast.parse(fh.read(), path)
                    for node in ast.walk(tree):
                        fn = getattr(node, 'func', None)
                        if not (isinstance(node, ast.Call) and isinstance(fn, ast.Attribute)
                                and fn.attr in names and isinstance(fn.value, ast.Name)
                                and fn.value.id == 'subprocess'):
                            continue
                        if not any(k.arg in (None, 'creationflags') for k in node.keywords):
                            bad.append(f'{os.path.relpath(path, repo)}:{node.lineno}')
        self.assertEqual(bad, [])


if __name__ == '__main__':
    unittest.main()
