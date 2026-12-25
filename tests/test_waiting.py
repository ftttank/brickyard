"""Done means live (board R300): `ab wait` keeps an item in Active until what it waits on is met, child items
copy their result onto the parent. (The R300 how-to-verify line was dropped by R903.)"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import AUTO, Board, BoardError, Conflict, card_waits  # noqa: E402
from test_board import Clock, ab, fields  # noqa: E402

# R2735: a recheck card is posted only when the result has a recheck line, so V carries one
V = '怎么验证: 控制台 Tasks 里 R1 卡片显示 waiting\n复查: 看板日志里数 R1 显示 waiting 的次数 | 现在 0 | 预期 ≥1 | 何时 3 次合并'
RV = V.split('复查: ', 1)[1]     # R9109-3: through `ab wait` the recheck is its own field (--recheck)


class WaitingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        self.clock = Clock()
        self.b = Board(self.dir, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def user_item(self):
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        self.b.claim(rid, 'w', 'i1')
        return rid

    def test_restart_wait_stays_live_without_lease_then_settles(self):
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['restart:daemon'], 'merged d85e183\n' + V, commit='d85e183')
        self.clock.t += 10 * 86400                   # far past any lease: still claimed, still waiting
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], ['restart:daemon'])
        self.assertEqual(self.b.resolve_restarts('daemon', self.clock.t - 20 * 86400), 0)   # started before the wait
        self.assertEqual(self.b.resolve_restarts('console', self.clock.t), 0)               # a different process
        self.assertEqual(self.b.resolve_restarts('daemon', self.clock.t), 1)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertTrue(it['result'].endswith(V))
        self.assertIn('restart:daemon', it['result'])

    def test_children_keep_parent_live_and_backfill(self):
        rid = self.user_item()
        c1 = self.b.post('request', 'other', 'w', 'half 1', parent=rid)['id']
        c2 = self.b.post('request', 'other', 'w', 'half 2', parent=rid)['id']
        self.assertEqual(self.b.fold()[rid]['children'], [c1, c2])
        with self.assertRaises(Conflict):
            self.b.done(rid, 'i1', 'all done\n' + V)
        self.b.wait(rid, 'i1', ['children'], 'both halves in\n' + V)
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'half 1 in abc')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], [f'child:{c2} (open)'])
        self.assertIn('half 1 in abc', it['child_results'][0]['text'])
        self.b.claim(c2, 'other', 'o2')
        self.b.done(c2, 'o2', 'half 2 in def')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIn('half 1 in abc', it['result'])
        self.assertIn('half 2 in def', it['result'])

    def test_settled_parent_folds_read_children_and_is_read_when_all_are(self):
        # R412: cse R128 settled with 14 child results pasted (113KB) the user had read, then sat in Needs you
        rid = self.user_item()
        kids = [self.b.post('request', 'other', 'w', f'part {n}', parent=rid)['id'] for n in (1, 2, 3)]
        self.b.wait(rid, 'i1', ['children'], 'all parts in')
        for n, k in enumerate(kids, 1):
            self.b.claim(k, 'other', f'o{n}')
            self.b.done(k, f'o{n}', f'long result {n} ' + 'x' * 500)
            self.b.read(k, 'user', instance='ui')   # part 3 settles the parent before the user reads it
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIn(f'{kids[0]} 已读: part 1', it['result'])
        self.assertIn(f'{kids[1]} 已读: part 2', it['result'])
        self.assertEqual(it['result'].count('x' * 500), 1)     # only the unread last one is written out
        self.assertIn('user', it['readers'])                    # the user read part 3 -> the parent is read too

    def test_settled_parent_is_read_per_person(self):
        # R10192: a member reading every child marks the settled parent read for that member only
        rid = self.user_item()
        kids = [self.b.post('request', 'other', 'w', f'part {n}', parent=rid)['id'] for n in (1, 2)]
        self.b.wait(rid, 'i1', ['children'], 'all parts in')
        for n, k in enumerate(kids, 1):
            self.b.claim(k, 'other', f'o{n}')
            self.b.done(k, f'o{n}', f'result {n}')
        self.b.read(kids[0], 'member:alice', instance='ui')
        self.assertEqual(self.b.fold()[rid]['readers'], [])
        self.b.read(kids[1], 'member:alice', instance='ui')
        self.assertEqual(self.b.fold()[rid]['readers'], ['member:alice'])
        for k in kids:
            self.b.read(k, 'user', instance='ui')
        self.assertEqual(self.b.fold()[rid]['readers'], ['member:alice', 'user'])
        # a late note on it: unread for both again
        self.b.note(rid, 'one more thing', by='other')
        self.assertEqual(self.b.fold()[rid]['readers'], [])

    def test_settled_parent_read_at_settle_when_children_were_read(self):
        rid = self.user_item()
        c1 = self.b.post('request', 'other', 'w', 'part 1', parent=rid)['id']
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'done one')
        self.b.read(c1, 'user', instance='ui')
        self.b.wait(rid, 'i1', ['children'], 'in')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIn('user', it['readers'])

    def test_settled_parent_with_own_wait_stays_unread(self):
        rid = self.user_item()
        c1 = self.b.post('request', 'other', 'w', 'part 1', parent=rid)['id']
        self.b.wait(rid, 'i1', ['children', 'restart:daemon'], 'merged, restarted')
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'done one')
        self.b.read(c1, 'user', instance='ui')
        self.b.resolve_restarts('daemon', self.clock.t)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertNotIn('user', it['readers'])

    def test_settled_parent_expands_only_unread_children(self):
        rid = self.user_item()
        c1 = self.b.post('request', 'other', 'w', 'part 1', parent=rid)['id']
        c2 = self.b.post('request', 'other', 'w', 'part 2', parent=rid)['id']
        self.b.wait(rid, 'i1', ['children'], 'both in')
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'seen result one')
        self.b.read(c1, 'user', instance='ui')
        self.b.claim(c2, 'other', 'o2')
        self.b.done(c2, 'o2', 'fresh result two')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertNotIn('user', it['readers'])
        self.assertNotIn('seen result one', it['result'])
        self.assertIn(f'{c1} 已读: part 1', it['result'])
        self.assertIn('fresh result two', it['result'])

    def test_answered_question_child_does_not_settle_parent(self):
        # R886: R719 asked R724 (A/B/C) as a child and waited on children; the answer settled R719 and A was lost
        rid = self.user_item()
        q = self.b.post('request', 'user', 'w', 'raise the cap to? A=6/B=10', parent=rid)['id']
        self.b.wait(rid, 'i1', ['children'], 'cap question out\n' + V)
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', 'A')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], [f'user:{q} (answered, not acted on)'])
        self.b.done(rid, 'i2', 'cap set to 6\n' + V)               # an instance acts on A and finishes it
        self.assertEqual(self.b.fold()[rid]['result'], 'cap set to 6\n' + V)

    def test_resume_after_question_counts_answer_read(self):
        # R2988: R2860 resumed on after:R2868, acted on the answer, waited on children without --ref/read:
        # R2868 stayed 'answered, not acted on' and the parent hung after its last child merged
        rid = self.user_item()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid)['id']
        self.b.wait(rid, 'i1', [f'after:{q}'], 'go on with the pick', resume=True)
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', 'A')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'open')
        self.assertEqual(it['resumed_answers'], [q])
        self.b.claim(rid, 'w', 'i2')
        c = self.b.post('request', 'other', 'w', 'do A', parent=rid)['id']
        self.b.wait(rid, 'i2', ['children'], 'A handed on\n' + V)      # no --ref q, no ab read
        it = self.b.fold()[rid]
        self.assertIn('w', self.b.fold()[q]['readers'])
        self.assertEqual(it['waiting']['pending'], [f'child:{c} (open)'])
        self.b.claim(c, 'other', 'o1')
        self.b.done(c, 'o1', 'A done')
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_board_events_do_not_ack_answers(self):
        rid = self.user_item()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid)['id']
        self.b.wait(rid, 'i1', [f'after:{q}'], 'go on', resume=True)
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', 'A')
        self.b.note(rid, 'daemon line', instance=AUTO)               # the board's own note is not acting on it
        self.assertNotIn('w', self.b.fold()[q]['readers'])
        self.b.claim(rid, 'w', 'i2')
        self.b.note(rid, 'working on A', by='w', instance='i2')     # its holder acting on it
        self.assertIn('w', self.b.fold()[q]['readers'])

    def test_unacted_answer_named_on_gate_text(self):
        rid = self.user_item()
        q = self.b.post('request', 'user', 'w', 'A or B?', parent=rid)['id']
        self.b.wait(rid, 'i1', ['children'], 'asked\n' + V)
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', 'A')
        items = self.b.fold()
        g = card_waits(items, items[rid])[0]
        self.assertIn(f'your answer to {q} not acted on yet', g['text'])

    def test_question_child_read_lets_parent_settle(self):
        rid = self.user_item()
        q = self.b.post('request', 'user', 'w', 'ok to go on?', parent=rid)['id']
        self.b.wait(rid, 'i1', [f'child:{q}'], 'asked\n' + V)
        self.b.claim(q, 'user', 'ui')
        self.b.done(q, 'ui', 'ok')
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')
        self.b.read(q, 'w', 'i2')                                   # the answer needs nothing more
        self.b.settle()
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_waiting_item_done_by_another_instance(self):
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['user'], 'needs your ok\n' + V)
        self.b.done(rid, 'i2', 'you approved; live\n' + V)       # the first claimant is gone
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_cli_done_and_wait_need_no_verify_line(self):
        # R903: the R300 '怎么验证:' last-line rule is gone; a plain result is accepted on user items and children
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        agent = self.b.post('request', 'w', 'peer', 'internal')['id']
        child = self.b.post('request', 'w', 'peer', 'part', parent=rid)['id']
        for i in (rid, agent, child):
            self.assertEqual(ab(self.dir, 'w', 'i1', 'claim', i)[0], 0)
        self.assertEqual(ab(self.dir, 'w', 'i1', 'done', agent, *fields(self.dir, explain='ok'))[0], 0)
        code, out = ab(self.dir, 'w', 'i1', 'done', child, *fields(self.dir, explain='part done'))
        self.assertEqual(code, 0, out)
        code, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'restart:console,restart:daemon',
                       *fields(self.dir, explain='merged abc'), '--commit', 'abc')
        self.assertEqual(code, 0, out)
        self.assertIn('restart:console, restart:daemon', out)
        code, out = ab(self.dir, 'w', 'i1', 'show', rid)
        self.assertIn('waiting: on restart:console, restart:daemon', out)
        self.assertIn('child result:', out)
        self.assertEqual(ab(self.dir, 'w', 'i1', 'note', rid, '--text', 'live since restart at 10:00')[0], 0)
        self.assertEqual(ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'bogus', *fields(self.dir, explain=V))[0], 4)
        q = self.b.post('request', 'w', 'user', 'why?')['id']
        ab(self.dir, 'w', 'i1', 'claim', q)
        self.assertEqual(ab(self.dir, 'w', 'i1', 'done', q, *fields(self.dir, explain='because'), '--qa')[0], 0)

    def test_card_shows_where_it_is_stuck(self):
        from brickyard.ui import views
        from brickyard.daemon.cli import mark_live
        fdir = self.tmp.name                         # the board is <family>/_board
        rid = self.user_item()
        child = self.b.post('request', 'other', 'w', 'the policy half', parent=rid)['id']
        from brickyard.daemon.loaded import current_head
        sha = current_head()[:12]         # R13678: 7 chars can be ambiguous (a tree with the same prefix); R12137: a commit the restarted process has (an unknown one: can't tell)
        self.b.wait(rid, 'i1', ['children', 'restart:console'], 'merged abc\n' + V, commit=sha)
        card = next(c for c in views.tasks(views.Snapshot(fdir, now=self.clock.t))['tasks'] if c['id'] == rid)
        self.assertIsNone(card['claim'])
        self.assertEqual(card['waiting']['commit'], sha)
        texts = [p['text'] for p in card['waiting']['pending']]
        self.assertTrue(any(t.startswith(f'handed on: {child}') or child in t for t in texts), texts)
        self.assertIn('restart of the console (merged code is loaded only then)', texts)
        self.assertEqual(card['children'][0]['id'], child)
        mark_live(fdir, 'console', started_t=self.clock.t + 1)
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')      # the child is still open
        self.b.claim(child, 'other', 'o1')
        self.b.done(child, 'o1', 'policy.py changed in def5678')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        card = next(c for c in views.tasks(views.Snapshot(fdir, now=self.clock.t))['tasks'] if c['id'] == rid)
        self.assertIn(card['id'], [c['id'] for c in views.tasks(views.Snapshot(fdir))['tasks']])
        self.assertTrue(card['unread'])
        self.assertTrue(any('done (settled by the board)' == e['text'] for e in card['timeline']))

    def test_daemon_tick_meets_restart_wait_posted_after_the_restart(self):
        """The restart came first (the daemon proposes it as soon as code changes), the wait after: still met,
        because the running process is not older than its code."""
        import json
        from types import SimpleNamespace
        from brickyard.daemon import console, selfrestart
        from brickyard.daemon.core import Tick
        fdir = self.tmp.name
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['restart:console', 'restart:daemon'], 'merged\n' + V)
        for mod in (console, selfrestart):
            os.makedirs(os.path.dirname(mod.record_path(fdir)), exist_ok=True)
            with open(mod.record_path(fdir), 'w', encoding='utf-8') as fh:
                json.dump({'pid': os.getpid(), 'started_t': self.clock.t - 100}, fh)
        logged = []
        stale = {'daemon': lambda r: None, 'console': lambda r: True}       # console still runs old code
        t = SimpleNamespace(dry=False, family_dir=fdir, board=self.b, now=self.clock.t, restart_code_newer=stale,
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.restart_waits(t)
        it = self.b.fold()[rid]
        self.assertEqual(it['waiting']['pending'], ['restart:console'])
        t.restart_code_newer = {'daemon': lambda r: None, 'console': lambda r: False}
        Tick.restart_waits(t)
        self.assertEqual(self.b.fold()[rid]['state'], 'done')
        self.assertEqual([w for w, _ in logged], ['restart_waits_met', 'restart_waits_met'])

    def test_merges_gate_closes_the_card_and_posts_a_recheck_card_once_n_merges_land(self):
        """R2388 (was R2271): `--on merges:<n>` alone closes the card at once (the code is delivered); the gate
        lives on as its recheck, counted by the daemon with zero agent cost, and once n branches have merged
        since the wait a new card goes to a fresh worker. The closed card stays closed."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:3'], 'before/after stats\n' + V, deadline_s=86400)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIsNone(it['waiting'])
        self.assertTrue(it['result'].startswith('before/after stats\n' + V))
        self.assertIn('merges:3', it['result'])
        self.assertEqual((it['recheck']['on'], it['recheck']['deadline_s'], it['recheck']['fired']),
                         (['merges:3'], 86400, None))
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 2), [])      # not enough yet
        fired = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 3)                    # n reached: a new card
        self.assertEqual([(a, w) for a, _, w in fired], [(rid, 'met')])
        items = self.b.fold()
        new = items[fired[0][1]]
        self.assertEqual((new['state'], new['to'], new['from'], new['refs']), ('open', 'w', 'daemon', [rid]))
        self.assertIn(rid, new['title'])
        self.assertIn('before/after stats', new['body'])
        self.assertIs(new['modify'], items[rid].get('modify') is not False)   # R8894: as the card it checks
        self.assertEqual(items[rid]['state'], 'done')
        self.assertEqual(items[rid]['recheck']['fired']['card'], new['id'])
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 9), [])      # once only

    def test_recheck_cancel_withdraws_it_with_a_note_and_posts_no_card(self):
        """R4612 (user, R4678 A): `ab recheck cancel` marks a pending recheck over (why 'cancelled'), notes the
        reason and who on the card, and the daemon then neither posts a recheck card nor lists it as a monitor."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:3'], 'stats\n' + V, deadline_s=86400)
        with self.assertRaises(Exception):
            self.b.cancel_recheck(rid, '  ', 'w', 'i2')                  # a reason is required
        self.b.cancel_recheck(rid, '它数的事件已不再产生', 'w', 'i2')
        it = self.b.fold()[rid]
        f = it['recheck']['fired']
        self.assertEqual((f['why'], f['card'], f['by'], f['instance']), ('cancelled', None, 'w', 'i2'))
        self.assertTrue(any('复查已撤' in n['text'] and '它数的事件已不再产生' in n['text'] and 'i2' in n['text']
                            for n in it['notes']))
        self.assertEqual(self.b.fire_rechecks(self.clock.t + 10 ** 6, lambda t, i=None: 9), [])
        self.assertEqual(card_waits(self.b.fold(), self.b.fold()[rid]), [])
        with self.assertRaises(Conflict):
            self.b.cancel_recheck(rid, 'again', 'w', 'i2')               # already over
        with self.assertRaises(Exception):
            self.b.cancel_recheck(self.user_item(), 'none', 'w', 'i2')   # no recheck at all

    def test_recheck_conclusion_goes_back_to_the_card_and_makes_it_unread(self):
        """R3464: the recheck card is a child of the closed card; when a worker concludes it, the conclusion is
        noted on the original card, which stays done but is unread for the user again (R3386)."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:1'], 'stats\n复查: 次数 | 现在 3 | 预期 0 | 何时 1 次合并\n' + V,
                    deadline_s=86400)
        self.b.read(rid, 'user')
        new = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)[0][1]
        items = self.b.fold()
        self.assertEqual(items[new]['parent'], rid)
        self.assertIn(new, items[rid]['children'])
        self.assertIn('user', items[rid]['readers'])          # posting the recheck card alone changes nothing
        self.b.claim(new, 'w', 'i9')
        self.b.done(new, 'i9', '达到：现在 0')
        items = self.b.fold()
        self.assertEqual(items[rid]['state'], 'done')
        self.assertTrue(any(r['child'] == new and '达到' in r['text'] for r in items[rid]['child_results']))
        self.assertNotIn('user', items[rid]['readers'])

    def test_recheck_of_a_sub_card_reaches_the_users_card(self):
        """R4296 (user, R4298 A): the checked card is a worker's sub-card the console does not list; the
        recheck's conclusion is also noted on the user's own card up the parent chain, unread again. A plain
        grandchild finishing does not reach past its parent."""
        rid = self.user_item()
        sub = self.b.post('request', 'w', 'w', 'part', parent=rid)['id']
        plain = self.b.post('request', 'w', 'w', 'other part', parent=sub)['id']
        self.b.claim(sub, 'w', 'i2')
        self.b.claim(plain, 'w', 'i3')
        self.b.done(plain, 'i3', 'ok')
        self.assertEqual(self.b.fold()[rid]['notes'], [])
        self.b.wait(rid, 'i1', ['children'], 'all\n' + V)
        self.clock.t += 10
        self.b.wait(sub, 'i2', ['merges:1'], 'stats\n复查: 次数 | 现在 3 | 预期 0 | 何时 1 次合并\n' + V,
                    deadline_s=86400)
        items = self.b.fold()
        self.assertEqual(items[rid]['state'], 'done')
        self.b.read(rid, 'user')
        new = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)[0][1]
        self.b.claim(new, 'w', 'i9')
        self.b.done(new, 'i9', '没达到：现在 2')
        items = self.b.fold()
        self.assertTrue(any(new in n['text'] and '没达到' in n['text'] for n in items[rid]['notes']))
        self.assertNotIn('user', items[rid]['readers'])
        self.assertTrue(any(r['child'] == new for r in items[sub]['child_results']))

    def test_cancelled_child_reaches_its_parent(self):
        """R5923 (a): a child cancelled on this board notes `<id> cancelled: <reason>` on its parent as a child
        result, like a done one; a live parent is not passed (its holder carries it on)."""
        rid = self.user_item()
        sub = self.b.post('request', 'w', 'w', 'part', parent=rid)['id']
        kid = self.b.post('request', 'w', 'w', 'sub part', parent=sub)['id']
        self.b.cancel(kid, 'i1', 'not needed any more')
        items = self.b.fold()
        r, = items[sub]['child_results']
        self.assertEqual((r['child'], r['text']), (kid, f'{kid} cancelled: not needed any more'))
        self.assertEqual(items[rid]['notes'], [])
        self.b.cancel(sub, 'i1', 'dropped')
        r, = self.b.fold()[rid]['child_results']
        self.assertEqual(r['text'], f'{sub} cancelled: dropped')

    def test_merges_wait_without_recheck_line_closes_without_a_recheck(self):
        """R2735: `merges:1` is also the plain "lands on merge" wait (R2555/R2630/R2683 had no recheck line,
        R2551 wrote "复查：不设"): the card closes, no recheck is kept, no card is ever posted."""
        for note in ('merged abc\n怎么验证: 看控制台', 'done\n复查：不设', 'done\n- recheck: none', 'done\n复查: 无（纯重构）'):
            rid = self.user_item()
            self.clock.t += 10
            self.b.wait(rid, 'i1', ['merges:1'], note, deadline_s=86400)
            it = self.b.fold()[rid]
            self.assertEqual(it['state'], 'done', note)
            self.assertIsNone(it.get('recheck'), note)
            self.assertIn('不设复查', it['result'])
        self.assertEqual(self.b.fire_rechecks(self.clock.t + 10 ** 6, lambda t, i=None: 9), [])

    def test_legacy_recheck_without_recheck_line_is_marked_fired_without_a_card(self):
        """R2735: a card closed before this rule with a recheck but no recheck line: marked fired, no card."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:1'], 'x\n' + V, deadline_s=86400)
        rec = self.b.fold()[rid]['recheck']
        self.b.append({'op': 'done', 'id': rid, 'instance': 'auto', 'result': 'merged, nothing to count',
                       'settled': True, 'recheck': rec})        # the old shape: recheck kept, no recheck line
        n = len(self.b.fold())
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1), [])
        items = self.b.fold()
        self.assertEqual(len(items), n)                          # no new card
        self.assertEqual((items[rid]['recheck']['fired']['why'], items[rid]['recheck']['fired']['card']),
                         ('no_line', None))

    def test_has_recheck_line(self):
        from brickyard.board import has_recheck_line
        for yes in ('复查: 数 X | 现在 1 | 预期 0 | 何时 3 次合并', '**复查**：数 restart 次数', '- recheck: count Y',
                    'a\n  Recheck : count Z'):
            self.assertTrue(has_recheck_line(yes), yes)
        for no in (None, '', '怎么验证: x', '复查：不设', 'recheck: none', 'recheck: N/A', '复查:', '复查: 无',
                   '（卡已关闭。复查 merges:1 由 daemon 接着数）', 'no recheck: needed'):
            self.assertFalse(has_recheck_line(no), no)

    def test_recheck_gate_next_to_a_restart_closes_the_card_when_the_restart_is_met(self):
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['restart:daemon', 'merges:3'], 'x\n' + V, commit='abc1234', deadline_s=86400)
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['waiting']['on'], it['waiting']['pending'], it['waiting']['recheck']['on']),
                         ('claimed', ['restart:daemon'], ['restart:daemon'], ['merges:3']))
        self.assertEqual(self.b.resolve_restarts('daemon', self.clock.t, loaded=lambda c: True), 1)
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['recheck']['on']), ('done', ['merges:3']))

    def test_a_card_with_a_recheck_waits_for_its_live_parts(self):
        """R17724: the close is refused while a child is live: the wait says which child, not 'nothing pending'."""
        rid = self.user_item()
        c = self.b.post('request', 'w', 'w', 'part', parent=rid)['id']
        self.b.wait(rid, 'i1', ['merges:3'], 'x\n' + V, deadline_s=86400)
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['waiting']['pending']), ('claimed', [f'child:{c} (open)']))
        self.b.claim(c, 'w', 'i2')
        self.b.done(c, 'i2', 'part made')
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['recheck']['on']), ('done', ['merges:3']))

    def test_wait_cli_says_the_recheck_starts_after_the_restart(self):
        rid = self.user_item()
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'restart:daemon,merges:3', '--commit', 'abc1234',
                     *fields(self.dir, explain='x', recheck=RV), '--deadline', '3d')
        self.assertEqual(rc, 0, out)
        self.assertIn(f'{rid} waits on restart:daemon; once met it closes as done, and its recheck (merges:3)', out)
        self.assertNotIn('goes back to open', out)

    def test_recheck_gate_closes_a_child_and_its_parent_comes_back(self):
        """R2388: the cards this was made for (R2321 waiting on its child R2323, parked on a count gate)."""
        rid = self.user_item()
        c = self.b.post('request', 'w', 'w', 'part', parent=rid)['id']
        self.b.wait(rid, 'i1', ['children'], '汇总', resume=True)
        self.b.claim(c, 'w', 'i2')
        self.b._owner_op('wait', c, 'i2', {'note': 'code in', 'on': ['count:board:1'], 'count_pattern': 'x',
                                           'deadline_s': 3600, 'resume': True})    # parked before R2388
        self.assertEqual(self.b.fold()[c]['state'], 'claimed')
        self.b.settle()                                                            # the daemon's tick does this
        items = self.b.fold()
        self.assertEqual((items[c]['state'], items[rid]['state']), ('done', 'open'))
        self.assertTrue(any(r['child'] == c for r in items[rid]['child_results']))

    def test_merges_gate_rejects_zero_and_counts_only_after_the_wait(self):
        from brickyard.board import BoardError
        rid = self.user_item()
        with self.assertRaises(BoardError):
            self.b.wait(rid, 'i1', ['merges:0'], 'x\n' + V)
        base = self.clock.t
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:1'], 'x\n' + V, deadline_s=86400)
        seen = []
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: seen.append(t) or 0), [])   # baseline: the wait's t
        self.assertEqual(seen, [base + 10])

    def test_daemon_gate_tick_counts_merged_actions_since_the_wait(self):
        from types import SimpleNamespace
        from brickyard.daemon.core import Tick
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['merges:2'], 'stats\n' + V, deadline_s=86400)
        log = [{'t': wt - 5, 'action': 'merged'},            # before the wait: does not count
               {'t': wt + 1, 'action': 'merged'},
               {'t': wt + 2, 'action': 'start'},             # not a merge
               {'t': wt + 3, 'action': 'merged'}]
        logged = []
        reg = SimpleNamespace(instances={}, actions=lambda since_t=None: [a for a in log if since_t is None or a['t'] >= since_t])
        t = SimpleNamespace(dry=False, board=self.b, reg=reg, now=wt + 4, pol={},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.gate_waits(t)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        new = it['recheck']['fired']['card']
        self.assertEqual(logged, [('recheck_fired', {'item': rid, 'card': new, 'why': 'met'})])
        Tick.gate_waits(t)
        self.assertEqual(len(logged), 1)                     # fired once

    def test_merges_gate_waits_for_the_cards_own_branch_before_counting(self):
        """R2577 (R2570): R2555 waited merges:1; another branch merged first and fired the recheck while
        R2555's own commit was not on master yet. Another branch's merge must not meet this card's merges:1;
        the count starts at the card's own 'merged' record (which counts as the first)."""
        from types import SimpleNamespace
        from brickyard.board import merges_after
        from brickyard.daemon.core import Tick
        from brickyard.ui.views import gate_progress
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['merges:1'], 'stats\n' + V, deadline_s=86400)
        self.assertEqual(self.b.fold()[rid]['recheck']['instance'], 'i1')
        insts = {'i1': {'worktree': {'branch': 'brickyard/own'}}}
        log = [{'t': wt + 1, 'action': 'merged', 'instance': 'i9', 'branch': 'brickyard/other'}]
        logged = []
        reg = SimpleNamespace(instances=insts, actions=lambda since_t=None: list(log))
        t = SimpleNamespace(dry=False, board=self.b, reg=reg, now=wt + 2, pol={},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.gate_waits(t)
        self.assertEqual(logged, [])                          # someone else's merge: not met
        it = self.b.fold()[rid]
        snap = SimpleNamespace(actions=lambda: list(log), reg=reg)
        p = gate_progress(snap, it, 'merges:1')
        self.assertEqual(p['done'], 0)
        self.assertIn('brickyard/own', p['text'])            # the console says which branch it waits for
        log.append({'t': wt + 3, 'action': 'merged', 'instance': 'i1', 'branch': 'brickyard/own'})
        self.assertEqual(gate_progress(snap, it, 'merges:1')['text'], 'merged 1/1')
        Tick.gate_waits(t)
        self.assertEqual([w for w, _ in logged], ['recheck_fired'])
        # merges:2 = own merge + one more; a released worktree (nothing to land) or unknown instance: count all
        log.append({'t': wt + 4, 'action': 'merged', 'instance': 'i8'})
        self.assertEqual(merges_after(log, wt, 'i1', insts), (2, None))
        self.assertEqual(merges_after(log, wt, 'i2', {'i2': {'worktree': {'branch': 'b'}, 'worktree_released': True}}),
                         (3, None))
        self.assertEqual(merges_after(log, wt, None, insts), (3, None))
        self.assertEqual(merges_after(log, wt, 'i2', {'i2': {'worktree': {'branch': 'b'}}}), (0, 'b'))

    def test_monitors_waits_for_names_the_cards_own_branch(self):
        """R2575: Monitors' first column says the merges: gate waits for the card's own branch to merge."""
        from types import SimpleNamespace
        from brickyard.ui import views
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['merges:2'], 'stats\n' + V, deadline_s=86400)
        s = views.Snapshot(self.tmp.name, now=self.clock.t)
        s._actions = [{'t': wt + 1, 'action': 'merged', 'instance': 'i9'}]
        s.reg = SimpleNamespace(instances={'i1': {'worktree': {'branch': 'brickyard/own'}}}, data={})
        row = next(r for r in views.monitors(s) if r['card'] and r['card']['id'] == rid)
        self.assertEqual(row['waits_for'], 'its branch brickyard/own to merge, then 1 more merges')
        s._actions.append({'t': wt + 2, 'action': 'merged', 'instance': 'i1'})
        row = next(r for r in views.monitors(s) if r['card'] and r['card']['id'] == rid)
        self.assertEqual(row['waits_for'], '2 more merges')
        self.assertEqual(views.waits_for('merges:1', 'b'), 'its branch b to merge')

    # ---------------------------------------------------------------- R2323: count:<source>:<n> gates
    def test_count_gate_validation(self):
        from brickyard.board import BoardError
        rid = self.user_item()
        for on, pat, dl in ((['count:board:3'], None, 3600),            # no pattern
                            (['count:board:3'], '(', 3600),             # not a regex
                            (['count:board:3'], 'x' * 400, 3600),       # too long
                            (['count:board:3'], 'ok', None),            # no deadline
                            (['merges:2'], 'ok', 3600),                 # pattern without a count gate
                            (['count:board:1', 'count:actions:1'], 'ok', 3600),
                            (['count:board:1', 'user'], 'ok', 3600),    # R2388: a recheck is not for a card
                            (['merges:2', 'children'], None, 3600),     # that still waits on others
                            (['merges:2', 'after:R1'], None, 3600),
                            (['count:git:3'], 'ok', 3600),              # unknown source
                            (['count:board:0'], 'ok', 3600)):
            with self.assertRaises(BoardError, msg=(on, pat, dl)):
                self.b.wait(rid, 'i1', on, 'x\n' + V, deadline_s=dl, count_pattern=pat)
        self.assertIsNone(self.b.fold()[rid]['waiting'])

    def test_count_gate_posts_a_recheck_card_once_n_matching_records_after_the_wait(self):
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['count:board:2'], '数一下\n' + V, deadline_s=86400, count_pattern=r'R\d+ 已复查')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')          # R2388: closed at once, the count runs on apart from it
        w = it['recheck']
        self.assertEqual(w['count_pattern'], r'R\d+ 已复查')
        now, seen = self.clock.t, []
        self.assertEqual(self.b.fire_rechecks(now, lambda t, i=None: 0,
                                              lambda s, p, t, c=None: seen.append((s, p, t, c)) or 1), [])
        self.assertEqual(seen, [('board', r'R\d+ 已复查', w['t'], rid)])     # R9295: told which card waits
        self.assertEqual(self.b.fire_rechecks(now, lambda t, i=None: 0), [])     # no counter given: count gates untouched
        asked = []
        fig = {'window_s': 60, 'before': 5, 'after': 1, 'before_by': {'a': 5}, 'after_by': {'a': 1}}
        fired = self.b.fire_rechecks(now, lambda t, i=None: 0, lambda s, p, t, c=None: 2,
                                     measure=lambda r, c: asked.append((r['count_pattern'], c)) or
                                     {'text': '- 改前：合计 5\n- 改后：合计 1', 'figures': fig})
        self.assertEqual([(a, why) for a, _, why in fired], [(rid, 'met')])
        self.assertEqual(asked, [(r'R\d+ 已复查', rid)])
        items = self.b.fold()
        self.assertEqual(items[rid]['state'], 'done')
        body = items[fired[0][1]]['body']
        self.assertIn('count:board:2 已够数', body)
        # R12171: the card carries the daemon's before/after figures; its worker judges, it does not count again
        self.assertIn('- 改前：合计 5\n- 改后：合计 1', body)
        self.assertIn('不要再手数', body)
        fev = [e for e in self.b.events() if e.get('op') == 'recheck_fired']
        self.assertEqual(fev[-1]['figures'], fig)

    def test_recheck_card_without_figures_asks_for_both_counts_by_hand(self):
        # R12171: a merges:-only recheck has no regex for the daemon to count by
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['merges:1'], 'x\n' + V, deadline_s=3600)
        fired = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1, measure=lambda r, c: None)
        body = self.b.fold()[fired[0][1]]['body']
        self.assertIn('daemon 没数出改前改后的数', body)
        self.assertIn('所有族', body)
        # R19145: older records move out of the live files; a 'before' count over those alone is too low
        self.assertIn('_board/archive/*.jsonl', body)
        self.assertIn('_runtime/actions/*.jsonl', body)
        self.assertNotIn('figures', [e for e in self.b.events() if e.get('op') == 'recheck_fired'][-1])

    def test_recheck_card_whose_branch_never_landed_says_why_there_are_no_figures(self):
        # R17530: what to do when nothing can be measured is said once, by the body itself
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['merges:1'], 'x\n' + V, deadline_s=3600)
        fired = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1,
                                     measure=lambda r, c: {'text': '还没合进主分支', 'figures': None})
        body = self.b.fold()[fired[0][1]]['body']
        self.assertIn('还没合进主分支\n在本卡结果里写明三者之一', body)
        self.assertEqual(body.count('量不出来'), 1)

    def test_count_gate_waits_for_the_cards_own_branch_before_counting(self):
        """R10675 (R10671): R10652's count:actions:1 was met by records the old code wrote while its branch sat in
        the merge queue. Like merges: (R2577), a count: gate counts nothing until the card's own branch merged,
        then only records after that 'merged' record."""
        from types import SimpleNamespace
        from brickyard.daemon.core import Tick
        from brickyard.ui import views
        from brickyard.ui.views import gate_progress
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['count:actions:1'], 'stats\n' + V, deadline_s=86400, count_pattern='kill')
        insts = {'i1': {'worktree': {'branch': 'brickyard/own'}}}
        log = [{'t': wt + 1, 'action': 'kill'}]                 # old code, before the change landed
        logged = []
        reg = SimpleNamespace(instances=insts, actions=lambda since_t=None: list(log))
        t = SimpleNamespace(dry=False, board=self.b, reg=reg, now=wt + 2, pol={},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.gate_waits(t)
        self.assertEqual(logged, [])                          # not counted: own branch not merged
        it = self.b.fold()[rid]
        snap = SimpleNamespace(actions=lambda: list(log), reg=reg)
        p = gate_progress(snap, it, 'count:actions:1')
        self.assertEqual(p['done'], 0)
        self.assertIn('waiting for own branch brickyard/own to merge', p['text'])
        s = views.Snapshot(self.tmp.name, now=self.clock.t)
        s._actions, s.reg = log, SimpleNamespace(instances=insts, data={})
        row = next(r for r in views.monitors(s) if r['card'] and r['card']['id'] == rid)
        self.assertEqual(row['waits_for'], 'its branch brickyard/own to merge, then matching records')
        log.append({'t': wt + 3, 'action': 'merged', 'instance': 'i1', 'branch': 'brickyard/own'})
        self.assertIn('0/1', gate_progress(snap, it, 'count:actions:1')['text'])   # the old record still not counted
        Tick.gate_waits(t)
        self.assertEqual(logged, [])
        log.append({'t': wt + 4, 'action': 'kill'})
        self.assertIn('1/1', gate_progress(snap, it, 'count:actions:1')['text'])
        Tick.gate_waits(t)
        self.assertEqual([w for w, _ in logged], ['recheck_fired'])

    def test_a_plans_card_counts_only_once_the_plan_is_in_base(self):
        """R16994 (R16669): R16669's branch merged into plan/R15715 at 21:40, the plan went into master at 23:19;
        the old code's records in between met its count:actions:15."""
        from types import SimpleNamespace
        from brickyard.daemon.core import Tick
        from brickyard.ui.views import gate_progress
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['count:actions:1'], 'stats\n' + V, deadline_s=86400, count_pattern='kill')
        insts = {'i1': {'worktree': {'branch': 'w/own', 'base': 'plan/R7'}, 'worktree_released': True}}
        log = [{'t': wt + 1, 'action': 'merged', 'instance': 'i1', 'branch': 'w/own', 'commit': 'a'},
               {'t': wt + 2, 'action': 'kill'},                                         # old code still runs
               {'t': wt + 2, 'action': 'plan_landed', 'plan': 'R8', 'commit': 'x'}]     # another plan
        logged = []
        reg = SimpleNamespace(instances=insts, actions=lambda since_t=None: list(log))
        t = SimpleNamespace(dry=False, board=self.b, reg=reg, now=wt + 9, pol={},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.gate_waits(t)
        self.assertEqual(logged, [])
        it = self.b.fold()[rid]

        def text():
            return gate_progress(SimpleNamespace(actions=lambda: list(log), reg=reg), it, 'count:actions:1')['text']
        self.assertIn('waiting for own branch plan/R7 to merge', text())
        log.append({'t': wt + 4, 'action': 'plan_landed', 'plan': 'R7', 'commit': 'b'})
        Tick.gate_waits(t)
        self.assertEqual(logged, [])                            # landed: the old record is still not counted
        self.assertIn('0/1', text())
        log.append({'t': wt + 5, 'action': 'kill'})
        Tick.gate_waits(t)
        self.assertEqual([w for w, _ in logged], ['recheck_fired'])

    def test_where_a_plans_card_starts_counting(self):
        from brickyard.board import merges_after, own_merge_start
        insts = {'i1': {'worktree': {'branch': 'w/1', 'base': 'plan/R7'}, 'worktree_released': True},
                 'i2': {'worktree': {'branch': 'w/2', 'base': 'master'}, 'worktree_released': True}}
        own = [{'t': 11, 'action': 'merged', 'instance': 'i1', 'commit': 'a'},
               {'t': 12, 'action': 'merged', 'instance': 'i2', 'commit': 'b'}]
        self.assertEqual(own_merge_start(own, 10, 'i1', insts), (10, 'plan/R7'))
        self.assertEqual(merges_after(own, 10, 'i1', insts), (0, 'plan/R7'))
        self.assertEqual(own_merge_start(own, 10, 'i2', insts), (12, None))       # no plan: as before
        self.assertEqual(merges_after(own, 10, 'i2', insts), (1, None))
        # the plan's own train; a later second landing of the plan does not move the start
        train = own + [{'t': 20, 'action': 'merged', 'instance': 'plan:R7|r', 'plan': 'R7', 'commit': 'c'},
                       {'t': 21, 'action': 'plan_landed', 'plan': 'R7', 'commit': 'c'},
                       {'t': 30, 'action': 'plan_landed', 'plan': 'R7', 'commit': 'd'}]
        self.assertEqual(own_merge_start(train, 10, 'i1', insts), (20, None))
        self.assertEqual(merges_after(train, 10, 'i1', insts), (1, None))
        # landed by its repair card's branch: that merge is the moment, and counts as the first
        fix = own + [{'t': 18, 'action': 'merge_failed', 'plan': 'R7'},
                     {'t': 20, 'action': 'merged', 'instance': 'i9', 'commit': 'c'},
                     {'t': 25, 'action': 'plan_landed', 'plan': 'R7', 'commit': 'c'}]
        self.assertEqual(own_merge_start(fix, 10, 'i1', insts), (20, None))
        self.assertEqual(merges_after(fix, 10, 'i1', insts), (1, None))
        # nothing of its own to land (a plan card's closing round): held while a part sits in the plan's branch
        part = {'R8': {'merge': {'state': 'merged', 'base': 'plan/R7'}}}
        live = {'R8': {'merge': {'state': 'merged', 'base': 'master', 'plan': 'R7'}}}
        self.assertEqual(own_merge_start(own, 15, 'i1', insts, part), (15, 'plan/R7'))
        self.assertEqual(own_merge_start(train, 15, 'i1', insts, live), (20, None))
        self.assertEqual(own_merge_start(own, 15, 'i1', insts, live), (15, None))

    def test_count_since_matches_only_newer_records_of_the_source(self):
        from brickyard.board import count_since
        board = [{'t': 5, 'title': 'R1 已复查'}, {'t': 15, 'result': 'R2 已复查'}, {'t': 16, 'body': 'nope'},
                 {'t': 17, 'text': 'R3 已复查'}]
        self.assertEqual(count_since('board', board, r'已复查', 10), 2)
        acts = [{'t': 11, 'action': 'daemon_restart'}, {'t': 12, 'action': 'merged'}, {'t': 9, 'action': 'daemon_restart'}]
        self.assertEqual(count_since('actions', acts, r'"action": "daemon_restart"', 10), 1)

    def test_count_since_board_sees_op_and_wait_conditions(self):
        # R2376: "how many cards parked on a count: gate" must be countable by a count: gate itself
        from brickyard.board import count_since
        board = [{'t': 11, 'op': 'wait', 'on': ['count:board:1'], 'note': 'x'},
                 {'t': 12, 'op': 'wait', 'on': ['merges:3']},
                 {'t': 13, 'op': 'post', 'body': 'mentions count:board:1 in prose'}]
        self.assertEqual(count_since('board', board, r'(?m)^on=.*\bcount:', 10), 1)
        self.assertEqual(count_since('board', board, r'(?m)^op=wait$', 10), 2)

    def test_count_since_skips_echoes_of_the_waiting_cards_own_result(self):
        # R9295: R6642's count:board:3 was met by its own done, the 'R6642 done:' note to its parent and one real
        # review card, because its result quoted the title text the regex looks for
        from brickyard.board import count_since
        res = ('2. 复查卡：没过期的候选单独列一节，标题后加“N unused entries to archive or keep”。同一条只列一次。\n'
               '复查: 标题带“unused entries to archive or keep”的复查卡数量')
        pat = r'unused entr(y|ies) to archive or keep'
        board = [{'t': 11, 'op': 'wait', 'id': 'R1', 'result': res},
                 {'t': 12, 'op': 'done', 'id': 'R1', 'result': res},
                 {'t': 12, 'op': 'note', 'id': 'R0', 'text': 'R1 done: ' + res},
                 {'t': 13, 'op': 'post', 'id': 'R5', 'from': 'daemon', 'title': '[merge] conflict',
                  'body': '本方：\n> ' + res.replace('\n', '\n> ')},
                 {'t': 14, 'op': 'post', 'id': 'R6', 'from': 'reconcile',
                  'title': 'knowledge: 7 stale entries to review; 2 unused entries to archive or keep (part 1/5)'},
                 {'t': 15, 'op': 'post', 'id': 'R7', 'parent': 'R1', 'title': '复查 R1', 'body': res},
                 {'t': 16, 'op': 'wait', 'id': 'R7', 'result': '真正的只有 R6（标题写着“2 unused entries to archive or keep”）'},
                 {'t': 17, 'op': 'post', 'id': 'R8', 'title': 'unused entries to archive or keep'}]
        self.assertEqual(count_since('board', board, pat, 10), 8)              # no card given: every match counts
        self.assertEqual(count_since('board', board, pat, 10, 'R1'), 2)        # R6 and the bare title R8
        self.assertEqual(count_since('actions', [{'t': 11, 'id': 'R1', 'x': 'unused entries to archive or keep'}],
                                     pat, 10, 'R1'), 1)                        # only the board has card echoes

    def test_daemon_gate_tick_counts_actions_and_logs_errors(self):
        from types import SimpleNamespace
        from brickyard.daemon.core import Tick
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['count:actions:2'], 'stats\n' + V, deadline_s=3600, count_pattern='daemon_restart')
        log = [{'t': wt - 5, 'action': 'daemon_restart'}, {'t': wt + 1, 'action': 'daemon_restart'},
               {'t': wt + 2, 'action': 'merged'}]
        logged = []
        reg = SimpleNamespace(instances={}, actions=lambda since_t=None: list(log))
        t = SimpleNamespace(dry=False, board=self.b, reg=reg, now=wt + 5, pol={},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.gate_waits(t)
        self.assertIsNone(self.b.fold()[rid]['recheck']['fired'])      # 1 of 2
        self.assertEqual(logged, [])
        log.append({'t': wt + 3, 'action': 'daemon_restart'})
        Tick.gate_waits(t)
        new = self.b.fold()[rid]['recheck']['fired']['card']           # 2 of 2: a card for a fresh worker
        self.assertEqual(self.b.fold()[new]['state'], 'open')
        self.assertEqual(logged, [('recheck_fired', {'item': rid, 'card': new, 'why': 'met'})])
        reg.actions = lambda since_t=None: 1 / 0                        # a read error: logged, counts 0
        rid2 = self.user_item()
        self.b.wait(rid2, 'i1', ['count:actions:1'], 'x\n' + V, deadline_s=3600, count_pattern='x')
        Tick.gate_waits(t)
        self.assertIsNone(self.b.fold()[rid2]['recheck']['fired'])
        self.assertEqual(logged[-1][0], 'count_gate_error')

    def test_count_wait_cli_takes_count_pattern(self):
        rid = self.b.post('request', 'w', 'user', 'fix')['id']
        rc, out = ab(self.dir, 'w', 'i1', 'claim', rid)
        self.assertEqual(rc, 0, out)
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'count:board:3', *fields(self.dir, explain='x'))
        self.assertNotEqual(rc, 0, out)                                # no pattern: refused on the spot
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'count:board:3', '--count-pattern', 'a:b,c',
                     *fields(self.dir, explain='x', recheck=RV), '--deadline', '3d')      # R9109-3: the field
        self.assertEqual(rc, 0, out)
        self.assertIn('closed: done', out)                             # R2388: says the card is closed
        w = self.b.fold()[rid]['recheck']
        self.assertEqual((w['on'], w['count_pattern'], w['deadline_s']), (['count:board:3'], 'a:b,c', 3 * 86400))
        rc, out = ab(self.dir, 'w', 'i1', 'show', rid)
        self.assertIn('recheck: count:board:3', out)

    # ---------------------------------------------------------------- R2885: wait deadlines
    def test_wait_deadline_cli_stores_seconds(self):
        """`ab wait --deadline 90m` parses the duration and writes deadline_s onto the wait record."""
        rid = self.b.post('request', 'w', 'user', 'fix')['id']
        rc, out = ab(self.dir, 'w', 'i1', 'claim', rid)
        self.assertEqual(rc, 0, out)
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'merges:3', *fields(self.dir, explain='x', recheck=RV), '--deadline', '90m')
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.fold()[rid]['recheck']['deadline_s'], 5400)

    # ---------------------------------------------------------------- R212: --resume
    def test_resume_wait_releases_to_open_with_next_step(self):
        """R184: a re-measure after a restart must not be settled done by the restart; it goes back to open."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['restart:console'], '复测耗时', commit='abc1234', resume=True)
        self.assertTrue(self.b.fold()[rid]['waiting']['resume'])
        self.assertEqual(self.b.resolve_restarts('console', self.clock.t, loaded=lambda c: True), 1)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'open')
        self.assertIsNone(it['waiting'])
        self.assertIsNone(it['result'])
        # R6606: the note no longer copies the wait result; the card keeps it once as `given`
        self.assertTrue(any('restart:console 已满足' in n['text'] and '复测耗时' not in n['text'] for n in it['notes']))
        self.assertEqual([g['text'] for g in it['given']], ['复测耗时'])
        self.b.claim(rid, 'w', 'i2')                       # a fresh instance picks it up
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')

    def test_given_result_composed_once(self):
        """R6606/R6617: after a resume the done result holds only what is new; the board's result is the wait
        result the user already read, then the new part, each once. --rewrite replaces it; the brief shows it."""
        from brickyard.itemview import item_lines
        from brickyard.thread_context import result_text
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['restart:console'], '结论：不是这样', commit='abc1234', resume=True)
        self.b.resolve_restarts('console', self.clock.t + 1, loaded=lambda c: True)
        self.b.claim(rid, 'w', 'i2')
        items = self.b.fold()
        self.assertEqual(result_text(items[rid]), '结论：不是这样')
        self.assertIn('given 1: 结论：不是这样', '\n'.join(item_lines(items[rid], items)))
        self.b.done(rid, 'i2', '新增：复测结果')
        it = self.b.fold()[rid]
        self.assertEqual(it['result'], '结论：不是这样\n\n新增：复测结果')
        self.assertEqual(it['result_added'], '新增：复测结果')
        rid2 = self.user_item()
        self.b.wait(rid2, 'i1', ['restart:console'], '旧结论', commit='abc1234', resume=True)
        self.b.resolve_restarts('console', self.clock.t + 2, loaded=lambda c: True)
        self.b.claim(rid2, 'w', 'i3')
        rc, out = ab(self.dir, 'w', 'i3', 'done', rid2, '--rewrite', *fields(self.dir, explain='新结论（整段重写）'))
        self.assertEqual(rc, 0, out)
        res = self.b.fold()[rid2]['result']                      # R9789: the fields' text, the given one gone
        self.assertTrue(res.startswith('结论\n\n新结论（整段重写）'), res)
        self.assertNotIn('旧结论', res)

    def test_resume_restart_needs_commit(self):
        from brickyard.board import BoardError
        rid = self.user_item()
        with self.assertRaises(BoardError):
            self.b.wait(rid, 'i1', ['restart:daemon'], 'x', resume=True)
        self.b.wait(rid, 'i1', ['user'], 'x', resume=True)    # other gates need no commit

    def test_resume_on_merges_refused(self):
        """R8198 (R8181: R1489's `merges:1 --resume` was closed at once as a recheck, the step lost): a step after
        the merge goes with `ab done --after-merge`; the refusal says so."""
        from brickyard.board import BoardError
        rid = self.user_item()
        with self.assertRaisesRegex(BoardError, '--after-merge'):
            self.b.wait(rid, 'i1', ['merges:1'], 'x', resume=True, deadline_s=86400)

    def test_resume_children_already_met_is_refused_card_stays_with_caller(self):
        # R8286: this used to release the card to open at once; the daemon pre-claimed it for a fresh instance
        # while the caller, told "met already", went on too: two workers on one card
        rid = self.user_item()
        c = self.b.post('request', 'other', 'w', 'part', parent=rid)['id']
        self.b.claim(c, 'other', 'o1')
        self.b.done(c, 'o1', 'part in')
        with self.assertRaises(BoardError) as cm:
            self.b.wait(rid, 'i1', ['children'], '汇总', resume=True)
        self.assertIn('R8286', str(cm.exception))
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['instance'], it['waiting']), ('claimed', 'i1', None))
        self.b.done(rid, 'i1', '汇总写好了')                     # the caller goes on and finishes it itself
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_wait_on_questions_answered_before_the_wait_is_refused(self):
        """R8286 (R8211): the user answered the questions while the instance was still writing its wait; the
        plain `ab wait --on after:<q>…` was released at once (note 8243) and run by two instances."""
        rid = self.user_item()
        qs = [self.b.post('request', 'user', 'w', f'approve {n}?', parent=rid)['id'] for n in (1, 2)]
        for q in qs:
            self.b.claim(q, 'user', 'ui')
            self.b.done(q, 'ui', 'A')
        n = len(self.b.events())
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', ','.join(f'after:{q}' for q in qs),
                     *fields(self.dir, explain='两条候选等批准'))
        self.assertNotEqual(rc, 0, out)
        self.assertIn(f'ab show {qs[0]}', out)
        self.assertEqual(len(self.b.events()), n)               # nothing written: no wait, no release
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['instance']), ('claimed', 'i1'))
        # not yet answered -> the same wait parks as before
        q3 = self.b.post('request', 'user', 'w', 'approve 3?', parent=rid)['id']
        self.b.wait(rid, 'i1', [f'after:{q3}'], 'q3 out')
        self.assertEqual(self.b.fold()[rid]['waiting']['pending'], [f'after:{q3} (open)'])

    def test_met_wait_that_settles_done_is_not_refused(self):
        rid = self.user_item()
        c = self.b.post('request', 'other', 'w', 'part', parent=rid)['id']
        self.b.claim(c, 'other', 'o1')
        self.b.done(c, 'o1', 'part in')
        self.b.wait(rid, 'i1', ['children'], 'all in')           # no resume, no answer: settles done as before
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_dependency_wait_always_resumes(self):
        """R601 (was R251): a children / child: / after: wait is never settled done by the board. cse R219 /
        R222 waited on a prerequisite and were settled unrun; a split parent settled with no final answer."""
        for flags in ((), ('--resume',), ('--settle',)):          # --settle is accepted and ignored
            rid = self.user_item()
            c = self.b.post('request', 'w', 'w', 'freeze tag', parent=rid)['id']
            rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'children', *flags, *fields(self.dir, explain='run Test A'))
            self.assertEqual(rc, 0, out)
            self.assertIn('R601', out)
            self.assertTrue(self.b.fold()[rid]['waiting']['resume'])
            self.b.claim(c, 'w', 'i2')
            self.b.done(c, 'i2', 'tagged')
            it = self.b.fold()[rid]
            self.assertEqual(it['state'], 'open')                # back for a fresh instance, not done
            self.assertTrue(any('最终结论' in n['text'] for n in it['notes']))   # R6606: no copy of the wait result
            self.assertIn('run Test A', it['given'][-1]['text'])     # R9789: the fields' text
        for on in ('child:{}', 'after:{}'):
            rid = self.user_item()
            c = self.b.post('request', 'w', 'w', 'part', parent=rid)['id']
            rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', on.format(c), *fields(self.dir, explain='x'))
            self.assertEqual(rc, 0, out)
            self.assertTrue(self.b.fold()[rid]['waiting']['resume'])

    def test_dependency_wait_with_restart_needs_commit(self):
        rid = self.user_item()
        self.b.post('request', 'w', 'w', 'part', parent=rid)
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'children,restart:daemon', *fields(self.dir, explain='x'))
        self.assertEqual(rc, 4, out)
        self.assertIn('--commit', out)
        self.assertIsNone(self.b.fold()[rid]['waiting'])

    def test_user_wait_without_a_card_is_refused(self):
        """R14066-1 (cse R1853): `ab wait --on user` on a card that posted no question / refused-step card to the
        user in this claim was taken; nothing shows it in Needs you, nothing answers or releases it, so the card
        sat claimed for good. It is refused and the caller told to post the card and wait on that card."""
        rid = self.user_item()
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'user', *fields(self.dir, explain='x'))
        self.assertEqual(rc, 4, out)
        self.assertIn('--on after:<', out)
        self.assertIn('--type unblock', out)
        self.assertIsNone(self.b.fold()[rid]['waiting'])
        self.b.post('request', 'user', 'w', 'about something else: A or B?')     # not asked for rid
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'user', *fields(self.dir, explain='x'))
        self.assertEqual(rc, 4, out)
        self.assertIsNone(self.b.fold()[rid]['waiting'])

    def test_other_waits_keep_their_default(self):
        rid = self.user_item()
        self.b.post('request', 'user', 'w', 'A or B?', refs=[rid], instance='i1')   # R14066-1: a card to wait on
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'user', *fields(self.dir, explain='x'))
        self.assertEqual(rc, 0, out)                             # restart: / user keep their default
        self.assertFalse(self.b.fold()[rid]['waiting']['resume'])

    def test_wait_without_resume_still_settles_done(self):
        rid = self.user_item()
        self.b.wait(rid, 'i1', ['restart:daemon'], 'x\n' + V)
        self.assertFalse(self.b.fold()[rid]['waiting']['resume'])
        self.clock.t += 5
        self.b.resolve_restarts('daemon', self.clock.t)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIsNone(it.get('recheck'))

    def test_merges_wait_needs_deadline(self):
        """R2353: R2183/R2323 wrote "N merges or N days" with no --deadline and hung for days when merges were
        rare: a merges: wait without --deadline is refused (CLI too); other waits keep having none."""
        from brickyard.board import BoardError
        rid = self.user_item()
        with self.assertRaises(BoardError):
            self.b.wait(rid, 'i1', ['merges:3'], 'x\n' + V)
        with self.assertRaises(BoardError):
            self.b.wait(rid, 'i1', ['restart:daemon', 'merges:3'], 'x\n' + V)
        rc, out = ab(self.dir, 'w', 'i1', 'wait', rid, '--on', 'merges:3', *fields(self.dir, explain='x'))
        self.assertEqual(rc, 4, out)
        self.assertIn('--deadline', out)
        self.assertIsNone(self.b.fold()[rid]['waiting'])
        self.b.wait(rid, 'i1', ['restart:daemon'], 'x\n' + V)
        self.assertIsNone(self.b.fold()[rid]['waiting']['deadline_s'])

    def test_expired_wait_released_back_to_open(self):
        """A wait with an explicit deadline, still unmet past the deadline, is released to open with a
        note; before the deadline it is left waiting."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['restart:daemon'], 'stats\n' + V, deadline_s=86400)
        self.assertEqual(self.b.resolve_expired_waits(wt + 100), 0)      # before the deadline: still waiting
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')
        self.assertEqual(self.b.resolve_expired_waits(wt + 86401), 1)    # past it, unmet: released
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'open')
        self.assertIsNone(it['waiting'])
        self.assertTrue(any('到期放出' in n['text'] and 'restart:daemon' in n['text'] for n in it['notes']))

    def _stale_fold(self, stale):
        """The board read by resolve_expired_waits before someone else changed the card: its first fold
        returns `stale`, every later one (the append's own check) the real board."""
        real, calls = self.b.fold, []

        def fold(*a, **k):
            calls.append(1)
            return stale if len(calls) == 1 else real(*a, **k)
        self.b.fold = fold

    def test_expired_wait_not_released_once_resumed_elsewhere(self):
        """R13890 (R13868-3): the card was resumed and re-claimed after the expiry pass read the board; the
        pass must not put it back to open under its new holder."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['restart:daemon'], 'stats\n' + V, deadline_s=86400)
        stale = self.b.fold()
        self.b.append({'op': 'release', 'id': rid, 'instance': AUTO, 'drop_wait': True})
        self.b.claim(rid, 'w', 'i2')
        self._stale_fold(stale)
        self.assertEqual(self.b.resolve_expired_waits(wt + 86401), 0)
        del self.b.fold
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], it['instance']), ('claimed', 'i2'))
        self.assertFalse(any('到期放出' in n['text'] for n in it['notes']))

    def test_expired_wait_not_released_once_rewaited(self):
        """R13890: resumed and parked again in a new wait (its own deadline not reached): the old wait's
        expiry does not release the new one."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['restart:daemon'], 'stats\n' + V, deadline_s=86400)
        stale = self.b.fold()
        self.b.append({'op': 'release', 'id': rid, 'instance': AUTO, 'drop_wait': True})
        self.b.claim(rid, 'w', 'i2')
        self.clock.t += 100
        self.b.wait(rid, 'i2', ['restart:daemon'], 'stats\n' + V, deadline_s=86400)
        self._stale_fold(stale)
        self.assertEqual(self.b.resolve_expired_waits(wt + 86401), 0)
        del self.b.fold
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertIsNotNone(it['waiting'])

    def test_expired_recheck_posts_its_card_anyway(self):
        """R2388: a recheck whose data never adds up fires at its deadline: the new card says what is unmet,
        and the fresh worker concludes from what was counted. The closed card is not reopened."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['merges:6'], 'stats\n' + V, deadline_s=86400)
        self.assertEqual(self.b.resolve_expired_waits(wt + 86401), 0)    # nothing parked: the card is closed
        self.assertEqual(self.b.fire_rechecks(wt + 100, lambda t, i=None: 0), [])
        fired = self.b.fire_rechecks(wt + 86401, lambda t, i=None: 0)
        self.assertEqual([(a, why) for a, _, why in fired], [(rid, 'expired')])
        items = self.b.fold()
        self.assertEqual(items[rid]['state'], 'done')
        self.assertIn('到期', items[fired[0][1]]['body'])
        self.assertIn('merges:6', items[fired[0][1]]['body'])

    def test_expired_count_recheck_that_never_saw_its_event_closes_without_a_card(self):
        """R12172 (R12085): a count: recheck whose event never happened once by its deadline has nothing to judge:
        the daemon closes it with a note, no worker is woken. Seen at least once: the card is posted as before."""
        def close(n):
            rid = self.user_item()
            self.clock.t += 10
            self.b.wait(rid, 'i1', ['count:actions:2'], 'x\n' + V, deadline_s=86400, count_pattern='watchdog')
            return rid, self.b.fire_rechecks(self.clock.t + 86401, lambda t, i=None: 0,
                                             lambda s, p, t, c=None: n)
        rid, fired = close(0)
        self.assertEqual(fired, [(rid, None, 'no_event')])
        it = self.b.fold()[rid]
        self.assertEqual((it['recheck']['fired']['why'], it['recheck']['fired']['card'], it['children']),
                         ('no_event', None, []))
        self.assertTrue(any('一次也没出现' in n['text'] and 'count:actions:2' in n['text'] for n in it['notes']))
        self.assertEqual(self.b.fire_rechecks(self.clock.t + 10 ** 6, lambda t, i=None: 0,
                                              lambda s, p, t, c=None: 0), [])          # once only
        rid, fired = close(1)
        self.assertEqual([(a, why) for a, _, why in fired], [(rid, 'expired')])
        self.assertIsNotNone(fired[0][1])

    def test_recheck_card_asks_the_user_when_the_target_is_missed(self):
        """R16481: every recheck card, first or later, says a missed target goes to the user as a question card
        before any fix. R12172 (R12126): a second one (the fix card a recheck card posted has its own recheck) also
        names its round and the earlier recheck card, and has the question say: new cause, or same approach."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:1'], 'stats\n复查: 次数 | 现在 3 | 预期 0 | 何时 1 次合并\n' + V,
                    deadline_s=86400)
        first = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)[0][1]
        ask = '没达到时，不论第几次，都先问用户'
        self.assertNotIn('次复查（', self.b.fold()[first]['body'])
        self.assertIn(ask, self.b.fold()[first]['body'])
        self.assertIn('ab post --to user --kind request', self.b.fold()[first]['body'])
        fix = self.b.post('request', 'w', 'w', 'fix', parent=first)['id']
        self.b.claim(fix, 'w', 'i3')
        self.clock.t += 10
        self.b.wait(fix, 'i3', ['merges:1'], 'fixed\n复查: 次数 | 现在 2 | 预期 0 | 何时 1 次合并\n' + V,
                    deadline_s=86400)
        (_, second, _), = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)
        body = self.b.fold()[second]['body']
        self.assertIn(f'第 2 次复查（前面的复查卡：{first}）', body)
        self.assertIn('同一个做法又漏了新的例子', body)
        self.assertIn(ask, body)
        self.assertNotIn('才发修复卡', body)

    def test_policy_default_deadline_only_for_merges_gate(self):
        """The policy default deadline falls back only to merges gates; a `user` wait keeps never-lapsing."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['user'], 'needs ok\n' + V)
        self.assertEqual(self.b.resolve_expired_waits(wt + 10 ** 6, default_deadline_s=3600), 0)
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')

    def test_policy_default_deadline_fires_an_old_merges_recheck(self):
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b._owner_op('wait', rid, 'i1', {'note': 'stats\n' + V, 'on': ['merges:6']})   # pre-R2353: none
        self.b.settle()
        self.assertEqual(self.b.fire_rechecks(wt + 1800, lambda t, i=None: 0, default_deadline_s=3600), [])
        fired = self.b.fire_rechecks(wt + 3601, lambda t, i=None: 0, default_deadline_s=3600)
        self.assertEqual([(c, why) for c, _, why in fired], [(rid, 'expired')])

    def test_policy_wait_deadline_default_parsed(self):
        from brickyard.daemon.policy import load_policy
        from polfile import write_policy
        self.assertIsNone(load_policy(self.tmp.name)['wait_deadline_default'])
        write_policy(self.tmp.name, {'wait_deadline_default': '24h'})
        self.assertEqual(load_policy(self.tmp.name)['wait_deadline_default'], 86400)

    def test_daemon_deadline_tick_releases_expired(self):
        from types import SimpleNamespace
        from brickyard.daemon.core import Tick
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['restart:daemon'], 'stats\n' + V, deadline_s=3600)
        logged = []
        t = SimpleNamespace(dry=False, board=self.b, now=wt + 3601, pol={'wait_deadline_default': None},
                            log=lambda what, **kw: logged.append((what, kw)))
        Tick.deadline_waits(t)
        self.assertEqual(self.b.fold()[rid]['state'], 'open')
        self.assertEqual(logged, [('wait_deadlines_released', {'n': 1})])

    # ---------------------------------------------------------------- R331: by commit, not by wait time
    def _repo(self, name='repo'):
        """A git repo with commits A then B; -> (repo, shaA, shaB)."""
        import subprocess
        repo = os.path.join(self.tmp.name, name)
        os.makedirs(repo)
        def g(*args):
            return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t'] + list(args),
                                  capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL).stdout.strip()
        g('init', '-q')
        shas = []
        for f in ('a', 'b'):
            with open(os.path.join(repo, f), 'w') as fh:
                fh.write(f)
            g('add', f)
            g('commit', '-q', '-m', f'{f} {name}')
            shas.append(g('rev-parse', 'HEAD'))
        return repo, shas[0], shas[1]

    def test_commit_loaded_by_recorded_head(self):
        from brickyard.daemon.loaded import commit_loaded
        repo, a, b = self._repo()
        rec = {'head': a, 'started_t': 1}
        self.assertTrue(commit_loaded(a[:7], rec, repo=repo))
        self.assertFalse(commit_loaded(b[:7], rec, repo=repo))
        self.assertFalse(commit_loaded(f'{a[:7]}, {b[:7]}', rec, repo=repo))       # every named sha must be in
        self.assertIsNone(commit_loaded('deadbee', rec, repo=repo))               # unknown: can't tell
        self.assertIsNone(commit_loaded('', rec, repo=repo))

    def test_commit_loaded_when_it_touched_no_loaded_file(self):
        """R2134: a commit merged after the console started that changed only files it does not load (app.js,
        read per request) counts as loaded; one that changed a loaded module does not."""
        from brickyard.daemon.loaded import commit_loaded
        repo, a, b = self._repo()                            # b adds file 'b'
        self.assertTrue(commit_loaded(b[:7], {'head': a, 'modules': ['a']}, repo=repo, pkg=repo))
        self.assertFalse(commit_loaded(b[:7], {'head': a, 'modules': ['a', 'b']}, repo=repo, pkg=repo))
        self.assertFalse(commit_loaded(b[:7], {'head': a}, repo=repo, pkg=repo))   # no module list: as before
        sub = os.path.join(repo, 'pkg')                       # modules are relative to the package dir
        self.assertTrue(commit_loaded(b[:7], {'head': a, 'modules': ['b']}, repo=repo, pkg=sub))   # pkg/b != b

    def test_rebased_card_is_loaded_by_its_landed_commit(self):
        """R12137: the merge queue's rebase gives the waited sha a new one; the card's merge record names it
        (`landed`) and plain ancestry decides. The old sha alone is never loaded (no trial merge by content)."""
        import subprocess
        from brickyard.daemon.loaded import card_loaded, commit_loaded
        repo, a, b = self._repo()
        g = lambda *x: subprocess.run(['git', '-C', repo] + list(x), capture_output=True, text=True,
                                      check=True).stdout.strip()
        g('checkout', '-q', '-b', 'side', a)
        with open(os.path.join(repo, 'c'), 'w') as fh:
            fh.write('c')
        g('add', 'c')
        g('commit', '-q', '-m', 'c')
        old = g('rev-parse', 'HEAD')
        g('rebase', '-q', b)                                  # what the train does: old is now on no branch
        new = g('rev-parse', 'HEAD')
        self.assertNotEqual(old, new)
        self.assertFalse(commit_loaded(old[:7], {'head': new}, repo=repo))
        card = {'waiting': {'commit': old[:7]}, 'merge': {'repo': repo, 'state': 'merged', 'landed': new}}
        self.assertTrue(card_loaded(card, {'head': new}, repo=repo))
        self.assertFalse(card_loaded(card, {'head': b}, repo=repo))

    def test_restart_wait_of_a_waiting_card_meets_by_landed_and_releases_when_dropped(self):
        """R12137: a card waiting on a restart with its branch recorded gets its merge record marked (with the
        commit it landed as); the wait is met by that; can't tell keeps it waiting (no time fallback); a
        dropped branch releases it back to open."""
        repo, a, b = self._repo()
        from brickyard.daemon.loaded import card_loaded
        rid = self.user_item()
        merge = {'repo': repo, 'base': 'master', 'branch': 'wl/x', 'shas': ['c' * 40]}
        self.b.wait(rid, 'i1', ['restart:daemon'], 'done\n' + V, commit='c' * 7, extra={'merge': merge})
        started = self.clock.t + 100                          # started after the wait: time alone would meet it
        on_b = lambda it: card_loaded(it, {'head': b}, repo)
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=on_b), 0)    # pending: not loaded
        self.b.mark_merge(rid, 'merged')                      # merged, no landed commit on record
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=on_b), 0)    # can't tell: waits
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')
        r2 = self.user_item()
        self.b.wait(r2, 'i1', ['restart:daemon'], 'done\n' + V, commit='c' * 7, extra={'merge': dict(merge)})
        self.b.mark_merge(r2, 'merged', landed=b)
        self.assertEqual(self.b.fold()[r2]['merge']['landed'], b)
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=lambda it: card_loaded(it, {'head': a},
                                                                                                   repo)), 0)
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=on_b), 1)
        self.assertEqual(self.b.fold()[r2]['state'], 'done')
        r3 = self.user_item()
        self.b.wait(r3, 'i1', ['restart:daemon'], 'done\n' + V, commit='c' * 7, extra={'merge': dict(merge)})
        self.b.drop_merge(r3, 'given up', 'daemon', 'auto')
        self.assertEqual(self.b.release_dropped_waits(), [r3])
        it = self.b.fold()[r3]
        self.assertEqual(it['state'], 'open')
        self.assertIn('已放弃合并', it['notes'][-1]['text'])

    def test_restart_wait_of_a_card_landed_in_another_repo_meets_by_a_start_after_the_wait(self):
        """R19678: the card's commit landed in a repo the daemon does not run, so no restart
        ever made it an ancestor and the wait hung for days. Landed + started after the wait meets it."""
        from brickyard.daemon.loaded import card_loaded
        repo, a, b = self._repo()
        other, x, y = self._repo('expert')
        rid = self.user_item()
        merge = {'repo': other, 'base': 'master', 'branch': 'wl/x', 'shas': [y]}
        self.b.wait(rid, 'i1', ['restart:daemon'], 'done\n' + V, commit=y[:7], extra={'merge': merge})
        t = self.b.fold()[rid]['waiting']['t']

        def met(start):
            return self.b.resolve_restarts('daemon', start, loaded=lambda it: card_loaded(
                it, {'head': b, 'ctime': start}, repo))
        self.assertEqual(met(t + 60), 0)                      # its branch has not landed yet
        self.b.mark_merge(rid, 'merged', landed=y)
        it = self.b.fold()[rid]
        self.assertIs(card_loaded(it, {'head': b, 'ctime': t - 60}, repo), False)
        self.assertIsNone(card_loaded(it, {'head': b}, repo))                       # start not known
        self.assertEqual(met(t - 60), 0)                      # started before the wait
        self.assertEqual(met(t + 60), 1)
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_what_counts_as_another_repo(self):
        """R19678: only a repo that shares no commit with the process and holds no copy of its package; brickyard's
        own code stays judged by ancestry, and a sha nobody has stays "can't tell"."""
        import subprocess
        from brickyard.daemon.loaded import card_loaded, other_repo_landed
        repo, a, b = self._repo()
        other, x, y = self._repo('expert')
        rec = {'head': a, 'ctime': 200}

        def card(state='merged', commit=None, commits=None, **merge):
            return {'waiting': {'commit': commit, 't': 100}, 'commits': commits or {},
                    'merge': dict(merge, state=state) if merge else None}
        self.assertIs(card_loaded(card(repo=repo, landed=b), rec, repo), False)     # the process's own repo, older code
        self.assertIsNone(card_loaded(card(repo=other, landed='c' * 40), rec, repo))         # a sha it does not have
        self.assertIsNone(card_loaded(card(repo=other + '-gone', landed=y), rec, repo))      # no such repo
        self.assertIs(card_loaded(card(repo=other, commit='c' * 7), rec, repo), True)        # merged, no landed sha
        own = {other: [y]}                                    # no merge record: on the branch checked out there?
        self.assertIs(card_loaded(card(commit=y[:9], commits=own), rec, repo), True)
        self.assertIs(card_loaded(card(commit=f'{y[:9]} {a[:9]}', commits=own), rec, repo), True)
        self.assertIs(card_loaded(card(commit=f'{y[:9]} {b[:9]}', commits=own), rec, repo), False)    # b not loaded
        g = lambda *z: subprocess.run(['git', '-C', other, '-c', 'user.name=t', '-c', 'user.email=t@t', *z],
                                      capture_output=True, text=True, check=True)
        g('checkout', '-q', x)
        self.assertIs(card_loaded(card(commit=y[:9], commits=own), rec, repo), False)        # not landed there yet
        os.makedirs(os.path.join(other, 'src', 'brickyard'))  # a mirror of the process's code: never by time
        open(os.path.join(other, 'src', 'brickyard', '__init__.py'), 'w').close()
        g('add', '.')
        g('commit', '-q', '-m', 'package')
        self.assertIsNone(other_repo_landed(card(repo=other, landed=y), rec, repo))
        self.assertIsNone(card_loaded(card(repo=other, landed=y), rec, repo))

    def test_head_at_reads_the_branch_reflog(self):
        from brickyard.daemon.loaded import commit_loaded, head_at
        a, b = 'a' * 40, 'b' * 40
        def run(args):
            if 'symbolic-ref' in args:
                return 0, 'refs/heads/master'
            if 'reflog' in args:
                self.assertEqual(args[-1], 'refs/heads/master')
                return 0, f'{b} master@{{2000}}\n{a} master@{{1000}}'
            if 'merge-base' in args:
                return (0 if args[-2] == 'a' * 7 or args[-1] == b else 1), ''
            if 'merge-tree' in args:
                return 1, ''                                 # merging it would change something
            return 0, '/repo'
        self.assertEqual(head_at(1500, '/repo', run), a)
        self.assertEqual(head_at(2500, '/repo', run), b)
        self.assertIsNone(head_at(500, '/repo', run))
        # the R300 case: merged (2000) before the process started (2100), wait posted later -> loaded
        self.assertTrue(commit_loaded('bbbbbbb', {'ctime': 2100}, repo='/repo', run=run))
        self.assertFalse(commit_loaded('bbbbbbb', {'ctime': 1500}, repo='/repo', run=run))

    def test_restart_before_wait_settles_by_commit(self):
        """R300 got stuck: both processes restarted after f3934e7 was merged, the wait came after that."""
        repo, a, b = self._repo()
        rid = self.user_item()
        started = self.clock.t - 100                        # the restart came first
        self.b.wait(rid, 'i1', ['restart:daemon'], 'merged b\n' + V, commit=b[:7])
        from brickyard.daemon.loaded import card_loaded
        old = {'head': a}
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=lambda it: card_loaded(it, old, repo)), 0)
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')                 # b not loaded: still waits
        new = {'head': b}
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=lambda it: card_loaded(it, new, repo)), 1)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertTrue(it['result'].endswith(V))
        # no commit / can't tell: the old rule (posted before the start)
        r2 = self.user_item()
        self.b.wait(r2, 'i1', ['restart:daemon'], 'x\n' + V)
        self.assertEqual(self.b.resolve_restarts('daemon', started, loaded=lambda c: None), 0)

    def test_check_now_at_wait_time(self):
        """`ab wait` checks the running processes at once: the console already runs the commit -> settled."""
        import json
        from brickyard.daemon import console, selfrestart
        from brickyard.daemon.loaded import check_now
        repo, a, b = self._repo()
        fdir = self.tmp.name
        rid = self.user_item()
        for mod, head in ((console, b), (selfrestart, a)):
            os.makedirs(os.path.dirname(mod.record_path(fdir)), exist_ok=True)
            with open(mod.record_path(fdir), 'w', encoding='utf-8') as fh:
                json.dump({'pid': os.getpid(), 'started_t': self.clock.t - 100, 'head': head}, fh)
        self.b.wait(rid, 'i1', ['restart:console', 'restart:daemon'], 'merged b\n' + V, commit=b[:7])
        self.assertEqual(check_now(fdir, board=self.b, alive=lambda r: True, repo=repo), {'console': 1})
        it = self.b.fold()[rid]
        self.assertEqual(it['waiting']['pending'], ['restart:daemon'])            # the daemon runs a, not b

    def test_tick_meets_wait_by_commit_even_when_disk_is_newer(self):
        """Another merge after the restart makes the disk newer than the process; the wait's own commit is
        loaded anyway, so it is met (the mtime rule alone would keep it stuck)."""
        import json
        from types import SimpleNamespace
        from brickyard.daemon import console, selfrestart
        from brickyard.daemon.core import Tick
        fdir = self.tmp.name
        rid = self.user_item()
        for mod in (console, selfrestart):
            os.makedirs(os.path.dirname(mod.record_path(fdir)), exist_ok=True)
            with open(mod.record_path(fdir), 'w', encoding='utf-8') as fh:
                json.dump({'pid': os.getpid(), 'started_t': self.clock.t - 100}, fh)
        self.b.wait(rid, 'i1', ['restart:console', 'restart:daemon'], 'merged\n' + V, commit='f3934e7')
        newer = {'daemon': lambda r: 1.0, 'console': lambda r: True}
        t = SimpleNamespace(dry=False, family_dir=fdir, board=self.b, now=self.clock.t, restart_code_newer=newer,
                            card_loaded=lambda it, rec: it['waiting']['commit'] == 'f3934e7',
                            log=lambda what, **kw: None)
        orig = console.is_running
        console.is_running = lambda r: True
        try:
            Tick.restart_waits(t)
        finally:
            console.is_running = orig
        self.assertEqual(self.b.fold()[rid]['state'], 'done')

    def test_plan_verdict_does_not_carry_over_to_a_wait_changed_before_apply(self):
        """R14002: the head thread plans while the card waits on commit X (loaded); before the tick applies it,
        the card is re-pointed at commit Y (not loaded). The plan's verdict was about X: Y keeps waiting."""
        import json
        from types import SimpleNamespace
        from brickyard.daemon import headclock, selfrestart
        fdir = self.tmp.name
        rid = self.user_item()
        os.makedirs(os.path.dirname(selfrestart.record_path(fdir)), exist_ok=True)
        with open(selfrestart.record_path(fdir), 'w', encoding='utf-8') as fh:
            json.dump({'pid': os.getpid(), 'started_t': self.clock.t - 100}, fh)
        self.b.wait(rid, 'i1', ['restart:daemon'], 'x\n' + V, commit='aaaaaaa')
        t = SimpleNamespace(dry=False, family_dir=fdir, board=self.b, now=self.clock.t,
                            restart_code_newer={'daemon': lambda r: 1.0, 'console': lambda r: True},
                            card_loaded=lambda it, rec: it['waiting']['commit'] == 'aaaaaaa',
                            log=lambda what, **kw: None)
        plan = headclock.plan_restart_waits(t)
        self.clock.t += 5
        self.b.wait(rid, 'i1', ['restart:daemon'], 'y\n' + V, commit='bbbbbbb')
        headclock.apply_restart_waits(t, plan)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], ['restart:daemon'])
        # the next plan sees Y and judges it on its own
        headclock.apply_restart_waits(t, headclock.plan_restart_waits(t))
        self.assertEqual(self.b.fold()[rid]['waiting']['pending'], ['restart:daemon'])
        t.card_loaded = lambda it, rec: True
        headclock.apply_restart_waits(t, headclock.plan_restart_waits(t))
        self.assertEqual(self.b.fold()[rid]['state'], 'done')


class MonitorsViewTests(unittest.TestCase):
    """R2889: the console Monitors group — one read-only row per machine-decidable wait gate the daemon
    watches for a parked card, plus kept processes; and the same progress on the card's waiting line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        self.clock = Clock()
        self.b = Board(self.dir, clock=self.clock)
        self.fdir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _claim_wait(self, title, on, note='n\n' + V, commit=None, deadline_s=None):
        rid = self.b.post('request', 'w', 'user', title)['id']
        self.b.claim(rid, 'w', 'i1')
        self.clock.t += 10
        self.b.wait(rid, 'i1', on, note, commit=commit, deadline_s=deadline_s)
        return rid

    def _snap(self, merged_after=None):
        from brickyard.ui import views
        s = views.Snapshot(self.fdir, now=self.clock.t)
        if merged_after is not None:
            s._actions = [{'t': t, 'action': 'merged'} for t in merged_after]
        s.reg.data['last_tick'] = self.clock.t - 5
        return s

    def test_monitors_one_row_per_machine_gate_with_progress(self):
        from brickyard.ui import views
        rmerge = self._claim_wait('stats', ['merges:6'], deadline_s=86400)
        self.assertEqual(self.b.fold()[rmerge]['state'], 'done')     # R2388: closed; the row is its recheck
        mt = self.b.fold()[rmerge]['recheck']['t']
        rkids = self.b.post('request', 'w', 'user', 'two halves')['id']
        c1 = self.b.post('request', 'other', 'w', 'half1', parent=rkids)['id']
        self.b.post('request', 'other', 'w', 'half2', parent=rkids)
        self.b.claim(rkids, 'w', 'i1')
        self.clock.t += 5
        self.b.wait(rkids, 'i1', ['children'], 'n\n' + V)
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'done1')
        rrestart = self._claim_wait('loaded', ['restart:daemon'], commit='abc1234')
        ruser = self._claim_wait('ask', ['user'])
        s = self._snap(merged_after=[mt + 1])            # one branch merged after the merges wait
        rows = views.monitors(s)
        cards = {r['card']['id'] for r in rows if r['card']}
        self.assertNotIn(ruser, cards)                    # a `user` gate is not machine-decidable: no row
        merge = next(r for r in rows if r['on'] == 'merges:6')
        self.assertEqual((merge['done'], merge['total']), (1, 6))
        self.assertIn('1/6', merge['progress'])
        self.assertEqual(merge['deadline']['at'], mt + 86400)
        self.assertIn('recheck card is posted', merge['deadline']['action'])
        self.assertTrue(merge['recheck'])
        self.assertEqual(merge['card']['id'], rmerge)
        self.assertEqual(merge['last_check'], s.reg.data['last_tick'])
        kids = next(r for r in rows if r['on'] == 'children')
        self.assertEqual((kids['done'], kids['total']), (1, 2))
        restart = next(r for r in rows if r['on'] == 'restart:daemon')
        self.assertEqual(restart['card']['id'], rrestart)
        self.assertIsNone(restart['deadline'])            # not a merges gate, no explicit deadline

    def test_monitor_row_gone_after_gate_released(self):
        from brickyard.ui import views
        rid = self._claim_wait('stats', ['merges:1'], deadline_s=86400)
        mt = self.b.fold()[rid]['recheck']['t']
        s = self._snap(merged_after=[mt + 1])
        self.assertTrue(any(r['card'] and r['card']['id'] == rid for r in views.monitors(s)))
        self.assertEqual(len(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 1)), 1)   # met: the recheck card is posted
        self.assertEqual(self.b.fold()[rid]['state'], 'done')
        self.assertFalse(any(r['card'] and r['card']['id'] == rid for r in views.monitors(self._snap())))

    def test_a_recheck_to_come_is_no_wait_of_the_card(self):
        """R17724: the card waits for the restart alone; its recheck shows (Monitors) once it is closed."""
        from brickyard.ui import views
        rid = self._claim_wait('stats', ['restart:daemon', 'merges:6'], commit='abc1234', deadline_s=86400)
        mt = self.b.fold()[rid]['waiting']['t']
        s = self._snap(merged_after=[mt + 1, mt + 2])
        card = next(c for c in views.tasks(s)['tasks'] if c['id'] == rid)
        self.assertEqual([p['on'] for p in card['waiting']['pending']], ['restart:daemon'])
        self.assertEqual(card['waiting']['deadline_at'], mt + 86400)
        self.assertEqual([r['on'] for r in views.monitors(s) if r['card'] and r['card']['id'] == rid], ['restart:daemon'])
        self.assertTrue(views.wait_short(s, self.b.fold()[rid]).startswith('restart daemon'))
        self.b.resolve_restarts('daemon', self.clock.t, loaded=lambda c: True)
        s = self._snap(merged_after=[mt + 1, mt + 2])
        row = next(r for r in views.monitors(s) if r['card'] and r['card']['id'] == rid)
        self.assertEqual((row['on'], row['recheck'], row['done'], row['total']), ('merges:6', True, 2, 6))

    def test_wait_deadline_backfilled_holds_for_the_recheck_too(self):
        """R2353: a wait parked with no deadline takes one later, counted from its start; its recheck goes by it."""
        rid = self.b.post('request', 'w', 'user', 'stats')['id']
        self.b.claim(rid, 'w', 'i1')
        self.clock.t += 10
        self.b._owner_op('wait', rid, 'i1', {'note': 'n\n' + V, 'on': ['restart:daemon', 'merges:30']})
        mt = self.b.fold()[rid]['waiting']['t']
        self.clock.t += 100
        rc, out = ab(self.dir, 'w', 'i9', 'wait-deadline', rid, '3d')
        self.assertEqual(rc, 0, out)
        w = self.b.fold()[rid]['waiting']
        self.assertEqual((w['deadline_s'], w['recheck']['deadline_s'], w['recheck']['t']), (3 * 86400, 3 * 86400, mt))
        self.assertEqual(self.b.resolve_expired_waits(mt + 3 * 86400 + 1), 1)   # the backfilled deadline acts
        self.assertEqual(self.b.fold()[rid]['state'], 'open')
        rc, out = ab(self.dir, 'w', 'i9', 'wait-deadline', rid, '3d')     # no longer waiting: refused
        self.assertNotEqual(rc, 0, out)

    def test_an_old_recheck_without_deadline_says_so_in_monitors(self):
        from brickyard.ui import views
        rid = self.b.post('request', 'w', 'user', 'stats')['id']
        self.b.claim(rid, 'w', 'i1')
        self.b._owner_op('wait', rid, 'i1', {'note': 'n\n' + V, 'on': ['merges:30']})   # a pre-R2353 record
        self.b.settle()
        row = next(r for r in views.monitors(self._snap()) if r['card'] and r['card']['id'] == rid)
        self.assertTrue(row['no_deadline'])

    def test_closed_card_recheck_shows_in_monitors_with_progress(self):
        """R2388: the card is done (not in In progress); its count shows as a Monitors row until it fires."""
        from brickyard.ui import views
        rid = self.b.post('request', 'w', 'user', 'recheck')['id']
        self.b.claim(rid, 'w', 'i1')
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['count:actions:4'], 'n\n' + V, deadline_s=86400, count_pattern='daemon_restart')
        wt = self.b.fold()[rid]['recheck']['t']
        s = self._snap()
        s._actions = [{'t': wt + 1, 'action': 'daemon_restart'}, {'t': wt - 1, 'action': 'daemon_restart'}]
        row = next(r for r in views.monitors(s) if r['card'] and r['card']['id'] == rid)
        self.assertTrue(row['recheck'])
        self.assertEqual((row['done'], row['total'], row['deadline']['at']), (1, 4, wt + 86400))
        card = next(c for c in views.tasks(s)['tasks'] if c['id'] == rid)
        self.assertEqual((card['state'], card['waiting']), ('done', None))

    def test_kept_process_only_in_workload_not_monitors(self):
        """R3379: a kept process is listed once, in its workload's long-running block, not as a Monitors row."""
        from brickyard.ui import views
        from brickyard.procs import add_proc
        add_proc(self.fdir, 'w', 'i1', os.getpid(), 'guard', keep=True, on_exit='user', now=self.clock.t)
        snap = self._snap()
        self.assertFalse([r for r in views.monitors(snap) if r['kind'] == 'kept' or r.get('label') == 'guard'])
        own = snap.procs()
        self.assertEqual([(p['label'], p['on_exit']) for p in own['kept']['w']], [('guard', 'user')])

    def test_monitors_one_waits_for_phrase_and_not_started_after_rows(self):
        """R2541: every row says what it waits for in one phrasing; a card posted with --after whose
        dependency is unfinished is a Monitors row (status 'not started'), the same as a paused after: gate."""
        from brickyard.ui import views
        dep = self.b.post('request', 'w', 'user', 'first')['id']
        later = self.b.post('request', 'w', 'user', 'second', after=[dep])['id']
        rrestart = self._claim_wait('loaded', ['restart:daemon'], commit='abc1234')
        rows = views.monitors(self._snap())
        row = next(r for r in rows if r['card'] and r['card']['id'] == later)
        self.assertEqual((row['on'], row['waits_for'], row['status']), (f'after:{dep}', f'{dep} to finish', 'not started'))
        self.assertIn(dep, row['progress'])
        paused = next(r for r in rows if r['card'] and r['card']['id'] == rrestart)
        self.assertEqual((paused['waits_for'], paused['status']), ('daemon restart', 'paused'))
        self.assertEqual(views.waits_for('children'), 'all its sub-cards to finish')
        self.assertEqual(views.waits_for('merges:3'), '3 more merges')
        self.b.claim(dep, 'w', 'i1')
        self.b.done(dep, 'i1', 'ok')
        # R2665: dependency done -> no after: row; the card is ready and unclaimed, which is a row of its own
        row, = [r for r in views.monitors(self._snap()) if r['card'] and r['card']['id'] == later]
        self.assertEqual((row['kind'], row['waits_for'], row['status']),
                         ('ready', 'a session to claim it', 'ready, unclaimed · → w'))
        self.assertIn('qline', row)


class ResidualWorktreesViewTests(unittest.TestCase):
    """R2928: the console lists long-residual instance worktrees the daemon kept but could not auto-remove,
    read-only, so an interactive session can clean them up (R2918 found 17). Source is pure files
    (reg.instances); only ones kept, on disk, and ended > 24h ago, not taken over, appear."""
    DAY = 86400

    def setUp(self):
        from test_board import Clock
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = self.tmp.name
        self.clock = Clock()
        self.clock.t = 10 * self.DAY
        Board(os.path.join(self.fdir, '_board'), clock=self.clock)   # a board dir so Snapshot can reconcile

    def tearDown(self):
        self.tmp.cleanup()

    def _wt(self, name='brickyard-wt-aaaa0001'):
        path = os.path.join(self.tmp.name, name)
        os.makedirs(path, exist_ok=True)
        return {'path': path.replace('\\', '/'), 'branch': 'w/' + name[-8:], 'base': 'master',
                'repo': self.tmp.name.replace('\\', '/')}

    def _rec(self, iid, wt, **over):
        rec = {'id': iid, 'workload': 'w', 'state': 'stopped', 'worktree': wt, 'worktree_released': False,
               'stopped_t': self.clock.t - 2 * self.DAY, 'started_t': self.clock.t - 3 * self.DAY, 'job': None}
        rec.update(over)
        return rec

    def _rows(self, recs, run=None):
        from brickyard.ui import views
        s = views.Snapshot(self.fdir, now=self.clock.t)
        s.reg.data['instances'] = {r['id']: r for r in recs}
        if run is None:
            run = lambda args, timeout=None: (0, '+ 1111111 kept it\n- 2222222 landed')
        return views.residual_worktrees(s, run=run)

    def test_lists_kept_old_worktree_with_unmerged_count(self):
        rows = self._rows([self._rec('i1', self._wt())])
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r['instance'], 'i1')
        self.assertEqual(r['branch'], 'w/aaaa0001')
        self.assertEqual(r['unmerged'], 1)          # one '+' line from git cherry
        self.assertEqual(r['name'], 'brickyard-wt-aaaa0001')
        self.assertTrue(r['stopped_t'])             # R1236: the timestamp; the page counts the age

    def test_git_cherry_failure_is_best_effort(self):
        def boom(args, timeout=None):
            raise OSError('git missing')
        rows = self._rows([self._rec('i1', self._wt())], run=boom)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]['unmerged'])      # failure -> None, never breaks the view

    def test_excludes_active_released_recent_handedoff_and_gone(self):
        # active instance (still using its worktree)
        active = self._rec('i2', self._wt('brickyard-wt-bbbb0002'), state='active')
        # already removed (worktree_released True)
        released = self._rec('i3', self._wt('brickyard-wt-cccc0003'), worktree_released=True)
        # queue may still land it (worktree_released None)
        pending = self._rec('i4', self._wt('brickyard-wt-dddd0004'), worktree_released=None)
        # a successor took it over
        handed = self._rec('i5', self._wt('brickyard-wt-eeee0005'), worktree_to='i9')
        # recently ended (< 24h): give the daemon time
        recent = self._rec('i6', self._wt('brickyard-wt-ffff0006'), stopped_t=self.clock.t - 600)
        # kept + old but its directory is gone (cleaned up by hand)
        gone = self._rec('i7', {'path': os.path.join(self.tmp.name, 'nope').replace('\\', '/'),
                                'branch': 'w/gone', 'base': 'master', 'repo': self.tmp.name})
        rows = self._rows([active, released, pending, handed, recent, gone])
        self.assertEqual(rows, [])


if __name__ == '__main__':
    unittest.main()
