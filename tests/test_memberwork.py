"""R9163 (R9045-1): a member's runner claims, heartbeats, posts and hands in cards over the host console's API."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members, memberwork  # noqa: E402
from brickyard.board_base import Worker  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from test_ui import ServerBase  # noqa: E402

FWD = {'X-Forwarded-For': '203.0.113.9'}
API = memberwork.API_VERSION
SHA = 'a' * 40


class MemberRunnerApiTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        self.bob = dict(FWD, Authorization='Bearer ' + members.add(self.fdir, 'bob'))
        self.auth = dict(FWD, Authorization='Bearer ' + self.tok)
        # R16747: their executors' tokens, what call() sends for self.auth / self.bob (the console's calls)
        self.box = {}
        for name, device in (('alice', self.auth), ('bob', self.bob)):
            self.box[device['Authorization']] = self.machine(name, 'box')[1]
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744: bob's code is not taken (the default)

    def machine(self, name, device):
        """-> (id, headers) of a new executor of member `name`'s."""
        got = members.add_machine(self.fdir, name, device)
        return got['id'], dict(FWD, Authorization='Bearer ' + got['token'])

    def on(self, inst, name='alice', device='box'):
        """-> the board's name of instance `inst` of that executor."""
        mid = next(r['id'] for r in members.listing(self.fdir) if (r['name'], r['device']) == (name, device))
        return f'm.{name}.{mid}-{inst}'

    def call(self, path, body=None, auth=None):
        auth = auth or self.auth
        return self.c.post(path, dict({'api': API}, **(body or {})),
                           headers=auth if path in memberwork.MEMBER_CALLS else
                           self.box.get(auth['Authorization'], auth))[:2]

    def test_allow_changes_is_the_hosts_to_give_not_the_pages(self):
        """R16744 (R16155-1): `modify: true` sent straight to the API by a member whose code is not taken authorizes
        nothing (new task, empty Quote, answer, a card their runner splits off); with the switch on it does."""
        def submit(auth, **kw):
            code, res = self.c.post('/api/submit', dict({'text': 'do it', 'to': 'scripts', 'modify': True}, **kw),
                                    headers=auth)[:2]
            self.assertEqual(code, 200, res)
            return res['id']
        mine, bobs = submit(self.auth), submit(self.bob)
        self.assertIs(self.items()[mine]['modify'], True)
        self.assertIs(self.items()[bobs]['modify'], False)
        unstated = self.c.post('/api/submit', {'text': 'x', 'to': 'scripts'}, headers=self.bob)[1]['id']
        self.assertIs(self.items()[unstated]['modify'], False)                # R8894's default does not apply
        self.assertIs(self.call('/api/member/claim', {'id': bobs, 'instance': 'r'}, self.bob)[0] == 200, True)
        code, sub = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': 'part',
                                                   'parent': bobs}, self.bob)
        self.assertEqual(code, 200, sub)
        self.assertIs(self.items()[sub['id']]['modify'], False)
        code, q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'may I?', 'parent': bobs},
                            self.bob)
        for auth in (self.bob, None):            # neither bob's tick nor the owner's authorizes while it is off
            code, res = self.c.post('/api/answer', {'id': q['id'], 'text': 'yes', 'modify': True},
                                    **({'headers': auth} if auth else {}))[:2]
            self.assertEqual(code, 200, res)
            self.assertIs(self.items()[bobs]['modify'], False)
            q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'really, may I?',
                                               'parent': bobs}, self.bob)[1]
        code, res = self.call('/api/member/done', {'id': bobs, 'instance': 'r', 'conclusion': 'c', 'basis': 'none (t)',
                                                   'result': 'x', 'branch': f'ab/{bobs}', 'commit': SHA}, self.bob)
        self.assertEqual(code, 403, res)
        self.assertIn('may contribute code', res['error'])

    def test_a_member_authorizes_only_their_own_cards(self):
        """R16744: alice may contribute code; her answer with Allow changes still gives the owner's card nothing."""
        own = self.board.post('request', 'scripts', 'user', 'the owner\'s', modify=False)['id']
        self.board.claim(own, 'scripts', 'w1')
        q = self.board.post('request', 'user', 'scripts', 'may I?', parent=own, instance='w1')['id']
        code, res = self.c.post('/api/answer', {'id': q, 'text': 'yes', 'modify': True}, headers=self.auth)[:2]
        self.assertEqual(code, 200, res)
        self.assertIs(self.items()[own]['modify'], False)
        self.assertFalse(self.items()[q].get('allow'))

    def test_switches_are_turned_at_this_computer_only(self):
        """R16744 (R16611-10): the owner's page sets them; a member over the shared address cannot."""
        body = {'op': 'set', 'name': 'bob', 'key': 'host_runs', 'value': True}
        self.assertEqual(self.c.post('/api/cooperate', body, headers=self.bob)[0], 403)
        self.assertFalse(members.settings(self.fdir, 'bob')['host_runs'])
        code, res = self.c.post('/api/cooperate', body)[:2]
        self.assertEqual(code, 200, res)
        rows = {m['name']: m['settings'] for m in res['members']}
        self.assertEqual(rows, {'alice': {'host_runs': False, 'can_code': True},
                                'bob': {'host_runs': True, 'can_code': False}})
        # a card bob posts now is this computer's to run: his runner neither sees it ready nor may claim it
        cid = self.c.post('/api/submit', {'text': 'run it', 'to': 'scripts'}, headers=self.bob)[1]['id']
        self.assertTrue(self.items()[cid]['host_run'])
        self.assertEqual(self.call('/api/member/cards', {}, self.bob)[1]['ready'], [])
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r'}, self.bob)[0], 409)

    def owner_card(self, title='a task for alice'):
        return self.board.post('request', 'scripts', 'user', title)['id']

    def assign(self, cid, member='alice'):
        code, res = self.c.post('/api/assign', {'id': cid, 'member': member})[:2]
        self.assertEqual(code, 200, res)

    def test_unheld_watch_tells_the_owner_when_the_board_was_last_used(self):
        """R15248 (R14993-C): the owner's unheld watch carries last_used (the console's picker sorts by it without
        reading board.jsonl); a member's does not, and a held watch stays {stamp, hold_s}."""
        self.board.post('request', 'scripts', 'user', 'used now')
        t = self.board.fold()[max(self.board.fold(), key=lambda i: int(i[1:]))]['t']
        got = memberwork.held_watch(self.fdir, members.OWNER, {'api': API})
        self.assertEqual((got['last_used'], got['stamp']), (t, memberwork.watch_stamp(self.fdir)))
        code, res = self.call('/api/member/watch')
        self.assertEqual(code, 200, res)
        self.assertNotIn('last_used', res)
        held = memberwork.held_watch(self.fdir, members.OWNER, {'api': API, 'since': 'x', 'hold_s': 1})
        self.assertEqual(sorted(held), ['hold_s', 'stamp'])

    def test_knowledge_delivery_conflict_goes_to_a_knowledge_card(self):
        """R12075: knowledge a member pushed that conflicts with the card/<id> the host already had: the card is
        handed in all the same, the merge undone, and one knowledge-only card names the member's branch."""
        import subprocess
        from brickyard.daemon import knowtrees

        def git(*a):
            p = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], capture_output=True,
                               text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout.strip()
        kr = os.path.join(self.fdir, '.brickyard')
        git('init', '-q', '-b', 'master', kr)
        os.makedirs(os.path.join(kr, 'knowledge'))
        for text in ('base\n', 'member\n'):
            with open(os.path.join(kr, 'knowledge', 'a.md'), 'w', encoding='utf-8') as fh:
                fh.write(text)
            git('-C', kr, 'add', '-A')
            git('-C', kr, 'commit', '-qm', text.strip())
        cid = self.owner_card()
        member_sha = git('-C', kr, 'rev-parse', 'HEAD')
        git('-C', kr, 'update-ref', knowtrees.member_ref('m-alice', cid), member_sha)
        git('-C', kr, 'reset', '-q', '--hard', 'HEAD~1')
        h = knowtrees.ensure(self.fdir, cid)                     # the host worked the card before
        with open(os.path.join(h, 'knowledge', 'a.md'), 'w', encoding='utf-8') as fh:
            fh.write('host\n')
        self.assign(cid)
        self.call('/api/member/claim', {'id': cid, 'instance': 'run1'})
        body = {'id': cid, 'instance': 'run1', 'conclusion': 'did it', 'basis': 'none (test)', 'result': 'x'}
        bad = self.call('/api/member/done', dict(body, knowledge_delivery={'branch': f'ab/{cid}', 'commit': SHA}))
        self.assertEqual(bad[0], 400, bad)                       # not what was pushed
        code, res = self.call('/api/member/done', dict(body, knowledge_delivery={'branch': f'ab/{cid}',
                                                                                 'commit': member_sha}))
        self.assertEqual((code, res.get('knowledge_delivery')), (200, 'conflict'), res)
        self.assertEqual(self.items()[cid]['state'], 'done')
        posted = [i for i in self.items().values() if i['title'].startswith(f'[knowledge] 成员交卡 {cid}')]
        self.assertEqual(len(posted), 1)
        self.assertIn(knowtrees.member_ref('m-alice', cid), posted[0]['body'])

    def test_claim_heartbeat_done_with_branch_and_commit(self):
        cid = self.owner_card()
        self.assertEqual(self.call('/api/member/cards')[1]['ready'], [])     # not assigned yet
        self.assign(cid)
        code, res = self.call('/api/member/cards')
        self.assertEqual([r['id'] for r in res['ready']], [cid])
        code, res = self.call('/api/member/claim', {'id': cid, 'instance': 'run1'})
        self.assertEqual(code, 200, res)
        it = self.items()[cid]
        self.assertEqual((it['state'], it['instance'], it['member'], it['lease_s']),
                         ('claimed', self.on('run1'), 'alice', memberwork.MEMBER_LEASE_S))
        code, res = self.call('/api/member/heartbeat', {'instance': 'run1'})
        self.assertEqual([r['id'] for r in res['held']], [cid])
        self.assertIn(self.on('run1'), self.board.alive())
        bad = self.call('/api/member/done', {'id': cid, 'instance': 'run1', 'conclusion': 'done',
                                             'basis': 'none (test)', 'result': 'x', 'branch': f'ab/{cid}0', 'commit': SHA})
        self.assertEqual(bad[0], 400, bad)          # another card's branch
        bad = self.call('/api/member/done', {'id': cid, 'instance': 'run1', 'conclusion': 'done',
                                             'basis': 'none (test)', 'result': 'x', 'branch': f'ab/{cid}', 'commit': SHA})
        self.assertEqual(bad[0], 400, bad)          # R9045-2: its workload has no code repo here
        self.assertIn('no code repo', bad[1]['error'])
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        repo = os.path.join(self.tmp.name, 'repo').replace('\\', '/')
        write_policy(self.fdir, dict(read_policy_raw(self.fdir), worktrees={'scripts': {'repo': repo}}))
        code, res = self.call('/api/member/done', {
            'id': cid, 'instance': 'run1', 'conclusion': 'did it', 'basis': 'none (test)', 'result': 'all fine',
            'changes': 'one file', 'knowledge': 'none', 'branch': f'ab/{cid}', 'commit': SHA.upper(),
            'timing': {'push_s': 2, 'agent_s': -1, 'pull_s': 'x', 'claim_wait_s': 999, 'other': 1}})
        self.assertEqual(code, 200, res)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        # R10241-4: a bad measurement is dropped, never refuses; the claim wait is the host's own
        self.assertEqual(list(it['timing']), ['claim_wait_s', 'push_s'])
        self.assertEqual(it['timing']['push_s'], 2.0)
        self.assertLess(it['timing']['claim_wait_s'], 999)
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': SHA})
        m = it['merge']                              # R9045-2: delivered, awaiting merge; the merge queue fetches it
        self.assertEqual((m['state'], m['repo'], m['base'], m['branch'], m['shas']),
                         ('pending', repo, 'master', f'ab/{cid}', [SHA]))
        self.assertEqual(it['fields']['conclusion'], 'did it')     # R9109-3: no text copy on the item
        self.assertIn('changes: one file', it['result'])

    def test_only_own_or_assigned_cards(self):
        cid = self.owner_card()
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r'})[0], 403)
        self.assign(cid, 'bob')
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r'})[0], 403)
        self.assertEqual(self.c.post('/api/assign', {'id': cid, 'member': 'carol'})[0], 404)
        self.assertEqual(self.c.post('/api/assign', {'id': cid, 'member': 'alice'}, headers=self.auth)[0], 403)

    def test_member_post_is_assigned_to_them_and_daemon_skips_it(self):
        code, res = self.c.post('/api/submit', {'text': '@scripts from alice'}, headers=self.auth)[:2]
        self.assertEqual(code, 200, res)
        mine = res['id']
        self.assertEqual(self.items()[mine]['assignee'], 'alice')
        other = self.owner_card('the owner\'s own')
        self.assertIsNone(self.items()[other]['assignee'])
        tick(self.fdir, FakeRuntime())
        items = self.items()
        self.assertEqual(items[mine]['state'], 'open')            # the owner's daemon leaves it to alice
        self.assertEqual(items[other]['state'], 'claimed')
        code, res = self.call('/api/member/claim', {'id': mine, 'instance': 'r'})
        self.assertEqual(code, 200, res)

    def test_runner_post_and_question(self):
        cid = self.owner_card()
        self.assign(cid)
        self.call('/api/member/claim', {'id': cid, 'instance': 'r'})
        code, res = self.call('/api/member/post', {'instance': 'r', 'kind': 'request', 'to': 'scripts',
                                                   'title': 'a part', 'parent': cid})
        self.assertEqual(code, 200, res)
        child = self.items()[res['id']]
        self.assertEqual((child['assignee'], child['from'], child['poster'], child['parent']),
                         ('alice', 'scripts', self.on('r'), cid))
        code, res = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?',
                                                   'options': [{'key': 'A', 'label': 'a'}, {'key': 'B'}],
                                                   'recommend': 'A'})
        self.assertEqual(code, 200, res)
        q = self.items()[res['id']]
        self.assertEqual((q['to'], q['assignee'], [o['key'] for o in q['options']]), ('user', None, ['A', 'B']))
        self.assertEqual(self.call('/api/member/post', {'instance': 'other', 'to': 'user', 'title': 'x'})[0], 409)

    def test_post_parent_is_one_of_the_members_own_cards(self):
        """R16636 (R16088-1): a member's card, whose result goes to its parent, hangs only under a card assigned to
        that member or posted by their instances: never under the owner's or another member's."""
        cid = self.claimed()
        owners, bobs = self.owner_card('the owner\'s own'), self.owner_card('bob\'s')
        self.assign(bobs, 'bob')
        # in alice's scope (seen, noted), but the owner's: posted by the owner under her card
        under = self.board.post('request', 'scripts', 'user', 'the owner\'s part', parent=cid)['id']
        # alice's runner claimed it once; the owner took it back
        back = self.claimed('r2', 'taken back')
        self.assertEqual(self.call('/api/member/release', {'id': back, 'instance': 'r2'})[0], 200)
        self.assign(back, None)
        n = len(self.items())
        for parent in (owners, bobs, under, back):
            for who in ({'instance': 'r'}, {'from': 'scripts'}):      # an instance, and the executor itself
                for to in ('scripts', 'user'):
                    code, res = self.call('/api/member/post', dict(who, to=to, title='part', parent=parent))
                    self.assertEqual(code, 403, (parent, who, to, res))
                    self.assertIn(parent, res['error'])
        code, res = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': 'x', 'parent': 'R999'})
        self.assertEqual(code, 404, res)
        self.assertEqual(len(self.items()), n)                        # nothing was posted
        # her own: a part she posted (a part of that part), her question to the user
        part = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': 'a', 'parent': cid})[1]['id']
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'b?', 'parent': cid})[1]['id']
        for parent in (part, q):
            code, res = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': f'under {parent}',
                                                       'parent': parent})
            self.assertEqual(code, 200, res)
            self.assertEqual(self.items()[res['id']]['parent'], parent)
        # the owner's own post is not limited
        res = memberwork.post(self.fdir, members.OWNER, {'to': 'scripts', 'from': 'scripts', 'title': 'c',
                                                         'parent': bobs})
        self.assertEqual(self.items()[res['id']]['parent'], bobs)

    def test_heartbeat_timeout_returns_card_to_that_member(self):
        cid = self.owner_card()
        self.assign(cid)
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r', 'lease_s': 60})[0], 200)
        import time
        later = time.time() + 120
        with mock.patch('brickyard.board._clock', lambda: later):
            it = self.board.fold(now=later)[cid]
            self.assertEqual((it['state'], it['assignee'], it['expired_from']), ('open', 'alice', 'scripts'))
            code, res = self.call('/api/member/cards')
            self.assertEqual([r['id'] for r in res['ready']], [cid])
            code, res = self.call('/api/member/claim', {'id': cid, 'instance': 'r2'})
            self.assertEqual(code, 200, res)
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r3', 'lease_s': 5})[0], 400)

    def test_cooperate_off_refuses_claim(self):
        cid = self.owner_card()
        self.assign(cid)
        members.disable(self.fdir)
        code, res = self.call('/api/member/claim', {'id': cid, 'instance': 'r'})
        self.assertEqual(code, 403, res)
        self.assertIn('cooperate is off', res['error'])
        self.assertEqual(self.items()[cid]['state'], 'open')

    def test_version_check(self):
        code, res = self.call('/api/member/version', {'api': 99})
        self.assertEqual((code, res['api']), (200, API))
        code, res = self.call('/api/member/cards', {'api': API + 1})
        self.assertEqual(code, 409)
        self.assertIn(f'speaks api {API}', res['error'])
        self.assertEqual(self.c.post('/api/member/cards', {}, headers=self.auth)[0], 409)   # no api at all

    def test_owner_and_strangers_cannot_use_runner_calls(self):
        self.assertEqual(self.c.post('/api/member/cards', {'api': API}, headers={'Authorization': None})[0], 401)
        self.assertEqual(self.c.post('/api/member/cards', {'api': API}, headers=FWD)[0], 401)    # no token
        members.revoke(self.fdir, 'alice')
        self.assertEqual(self.call('/api/member/cards')[0], 401)

    def test_unassign_gives_it_back_to_the_daemon(self):
        cid = self.owner_card()
        self.assign(cid)
        self.assign(cid, None)
        self.assertIsNone(self.items()[cid]['assignee'])
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r'})[0], 403)

    # ------------------------------------------------ R14518: api 3, the rest of the `ab` protocol
    def claimed(self, inst='r', title='a task for alice', body=''):
        cid = self.board.post('request', 'scripts', 'user', title, body)['id']
        self.assign(cid)
        code, res = self.call('/api/member/claim', {'id': cid, 'instance': inst})
        self.assertEqual(code, 200, res)
        return cid

    FIELDS = {'conclusion': 'part one done', 'explain': 'the rest is split off',
              'basis': [{'fact': 'none (test)', 'from': 'none'}], 'knowledge': 'none'}

    def test_items_scope_whitelist_and_cursor(self):
        mine = self.claimed(body='see C:\\Users\\owner\\secret\\plan.md')
        code, res = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': 'part', 'parent': mine})
        child = res['id']
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?'})[1]['id']
        owners = self.owner_card('the owner\'s own')
        bobs = self.owner_card('bob\'s')
        self.assign(bobs, 'bob')
        self.board.note(mine, 'look at /home/owner/x.txt', 'user')
        code, res = self.call('/api/member/items')
        self.assertEqual(code, 200, res)
        got = {r['id']: r for r in res['items']}
        self.assertEqual(set(got), {mine, child, q})            # not the owner's card, not bob's
        row = got[mine]
        for k in ('poster', 'model', 'effort', 'trigger', 'fields', 'runs'):
            self.assertNotIn(k, row)                            # the whitelist (ITEM_KEYS)
        self.assertEqual((row['state'], row['instance'], row['assignee']), ('claimed', self.on('r'), 'alice'))
        self.assertNotIn('C:\\Users', row['body'])
        self.assertEqual(row['notes'][-1]['text'], 'look at <host path>')
        seq = res['seq']
        self.assertEqual(self.call('/api/member/items', {'since': seq})[1]['items'], [])
        self.board.note(owners, 'not alice\'s')
        self.board.cancel(child, 'user', 'not needed')
        code, res = self.call('/api/member/items', {'since': seq})
        # the cancel, and its result noted on the parent (a child result)
        self.assertEqual([(r['id'], r['state']) for r in res['items']], [(child, 'cancelled'), (mine, 'claimed')])
        self.assertEqual(res['items'][1]['child_results'][-1]['child'], child)
        self.assertEqual(self.call('/api/member/items', {'since': 'x'})[0], 400)
        self.assertEqual(self.call('/api/member/items', {'since': 0}, auth=self.bob)[1]['items'][0]['id'], bobs)

    def test_items_hold_wakes_on_a_note(self):
        import threading
        mine = self.claimed()
        seq = memberwork.items_view(self.fdir, 'alice', {})['seq']
        naps = []

        def nap(_):                        # the first nap: the user notes on alice's card (no poke token moves)
            if not naps:
                self.board.note(mine, 'one more thing', 'user')
            naps.append(1)
        t = [0.0]
        res = memberwork.held_items(self.fdir, 'alice', {'api': API, 'since': seq, 'hold_s': 10},
                                    threading.Lock(), clock=lambda: t[0], nap=nap)
        self.assertEqual(([r['id'] for r in res['items']], res['hold_s']), ([mine], 10))
        res = memberwork.held_items(self.fdir, 'alice', {'api': API, 'since': res['seq'], 'hold_s': 1},
                                    threading.Lock(), clock=lambda: t.__setitem__(0, t[0] + 0.6) or t[0],
                                    nap=lambda _: None)
        self.assertEqual((res['items'], res['hold_s']), ([], 1))      # ran out

    def test_items_hold_ends_for_new_code_without_a_git_process_per_look(self):
        """R18251: asked with `code`, the hold also ends when the branch members clone moved; the looks in between
        read the ref file only."""
        import threading
        tip, t, heads = ['a' * 40], [0.0], []

        def head(fdir, family=None):
            heads.append(1)
            return tip[0]

        def nap(s):
            t[0] += s
            if t[0] == 5.0:
                tip[0] = 'b' * 40

        def ask(**kw):
            return memberwork.held_items(self.fdir, 'alice', dict({'api': API, 'since': 10 ** 9}, **kw),
                                         threading.Lock(), clock=lambda: t[0], nap=nap)
        with mock.patch.object(memberwork, 'code_head', head), \
                mock.patch.object(memberwork, 'code_tip', lambda *a: lambda: tip[0]):
            res = ask(hold_s=25, code='a' * 40)
            self.assertEqual((t[0], res['host'], res['items'], len(heads)), (5.0, {'code': 'b' * 40}, [], 2))
            self.assertEqual(ask(hold_s=25, code='b' * 40)['host'], {'code': 'b' * 40})
            self.assertEqual((t[0], len(heads)), (30.0, 3))             # nothing new: held to its end, one git call
            self.assertNotIn('host', ask())                             # an executor that sends no code
            with self.assertRaises(memberwork.MemberApiError):
                ask(code=5)

    def test_a_held_look_frees_what_a_revoked_machine_held(self):
        """R18251: the executors no longer ask /api/member/cards, so their held items call does it (R16747)."""
        import threading
        from brickyard.board_base import Worker
        asked = []
        with mock.patch.object(memberwork, 'free_gone', lambda f, m, b, i: asked.append(m.machine) or []):
            for who, body in ((Worker('alice', 'm1'), {'hold_s': 0.01}), (Worker('alice', 'm1'), {}),
                              ('alice', {'hold_s': 0.01})):
                memberwork.held_items(self.fdir, who, dict(body, api=API, since=10 ** 9), threading.Lock())
        self.assertEqual(asked, ['m1'])

    def test_wait_settled_by_the_host(self):
        cid = self.claimed()
        child = self.call('/api/member/post', {'instance': 'r', 'to': 'scripts', 'title': 'part',
                                               'parent': cid})[1]['id']
        bad = self.call('/api/member/wait', {'id': cid, 'instance': 'r', 'on': ['restart:daemon']})
        self.assertEqual(bad[0], 400, bad)                      # restart: not on the member API yet (R14600)
        bad = self.call('/api/member/wait', {'id': cid, 'instance': 'r', 'on': ['user']})
        self.assertEqual(bad[0], 400, bad)                      # no question asked in this claim
        self.assertEqual(self.call('/api/member/wait', {'id': cid, 'instance': 'r2', 'on': ['children']})[0], 409)
        self.assertEqual(self.call('/api/member/wait', {'id': cid, 'instance': 'r', 'on': ['children']},
                                   auth=self.bob)[0], 409)      # bob's instance does not hold it
        code, res = self.call('/api/member/wait', {'id': cid, 'instance': 'r', 'on': 'children',
                                                   'fields': self.FIELDS})
        self.assertEqual(code, 200, res)
        self.assertEqual((res['state'], res['pending']), ('claimed', [f'child:{child} (open)']))
        it = self.items()[cid]
        self.assertEqual((it['waiting']['on'], it['waiting']['resume']), (['children'], True))   # R601
        seq = memberwork.items_view(self.fdir, 'alice', {})['seq']
        self.call('/api/member/claim', {'id': child, 'instance': 'r2'})
        self.call('/api/member/done', {'id': child, 'instance': 'r2', 'fields': self.FIELDS})
        got = {r['id']: r for r in self.call('/api/member/items', {'since': seq})[1]['items']}
        self.assertEqual(got[cid]['state'], 'open')             # the host settled it: back for a fresh instance
        self.assertEqual(self.call('/api/member/cards')[1]['ready'][0]['id'], cid)

    def test_restart_wait_hands_in_and_executor_meets_it(self):
        """R14600: a member's restart:daemon wait carries its branch (delivery + pending merge, so the train takes it
        while the card waits); the host's own restart waits skip it; the member's executor meets it through
        resolve_restart once the code it runs has the commit the branch landed as (judged in the host's repo)."""
        import subprocess
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy

        def git(*a):
            p = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], capture_output=True,
                               text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout.strip()
        repo = os.path.join(self.tmp.name, 'repo').replace('\\', '/')
        git('init', '-q', '-b', 'master', repo)
        for n in ('old', 'landed'):
            git('-C', repo, 'commit', '-q', '--allow-empty', '-m', n)
        landed = git('-C', repo, 'rev-parse', 'HEAD')
        old = git('-C', repo, 'rev-parse', 'HEAD~1')
        write_policy(self.fdir, dict(read_policy_raw(self.fdir), worktrees={'scripts': {'repo': repo}}))
        cid = self.claimed()
        body = {'id': cid, 'instance': 'r', 'on': ['restart:daemon'], 'fields': self.FIELDS}
        bad = self.call('/api/member/wait', body)
        self.assertEqual(bad[0], 400, bad)                      # nothing handed in: no change to load
        self.assertIn('delivery', bad[1]['error'])
        code, res = self.call('/api/member/wait', dict(body, delivery={'branch': f'ab/{cid}', 'commit': SHA}))
        self.assertEqual((code, res.get('pending')), (200, ['restart:daemon']), res)
        it = self.items()[cid]
        self.assertEqual((it['delivery'], it['merge']['state'], it['waiting']['commit']),
                         ({'member': 'alice', 'branch': f'ab/{cid}', 'commit': SHA}, 'pending', SHA))
        from brickyard.daemon.core import Tick
        from brickyard.daemon.policy import load_policy
        cands = Tick.delivery_candidates(mock.Mock(reg=mock.Mock(data={}), items=self.items(), family_dir=self.fdir,
                                                   pol=load_policy(self.fdir), member_barred=lambda m: False))
        self.assertEqual([i['item'] for _, i in cands], [cid])  # the train takes it while the card waits
        self.assertEqual(self.board.resolve_restarts('daemon', 1e12, loaded=lambda it: True), 0)   # not the host's
        self.assertEqual(self.call('/api/member/resolve_restart', {'id': cid, 'head': landed}, auth=self.bob)[0],
                         403)                                   # not bob's card
        code, res = self.call('/api/member/resolve_restart', {'id': cid, 'head': landed})
        self.assertEqual((code, res['met']), (200, False), res)     # its branch has not landed
        self.board.mark_merge(cid, 'merged', landed=landed)
        row = {r['id']: r for r in self.call('/api/member/items')[1]['items']}[cid]
        self.assertEqual(row['merge'], {'state': 'merged', 'landed': landed, 'branch': f'ab/{cid}'})   # no repo path
        code, res = self.call('/api/member/resolve_restart', {'id': cid, 'head': old})
        self.assertEqual((code, res['met']), (200, False), res)     # an executor on older code
        code, res = self.call('/api/member/resolve_restart', {'id': cid, 'head': landed})
        self.assertEqual((code, res['met'], res['state']), (200, True, 'done'), res)
        self.assertEqual(self.call('/api/member/resolve_restart', {'id': cid, 'head': landed})[0], 409)

    def test_hand_over_between_own_instances(self):
        a, b = self.claimed('r1', 'one'), self.claimed('r1', 'two')
        code, res = self.call('/api/member/hand_over', {'from_instance': 'r1', 'to_instance': 'r2', 'ids': [a, 'R99']})
        self.assertEqual(code, 200, res)
        self.assertEqual((res['moved'], list(res['skipped'])), ([a], ['R99']))
        items = self.items()
        self.assertEqual((items[a]['instance'], items[a]['member'], items[b]['instance']),
                         (self.on('r2'), 'alice', self.on('r1')))
        self.assertIn(self.on('r2'), self.board.alive())
        res = self.call('/api/member/hand_over', {'from_instance': 'r1', 'to_instance': 'r2'})[1]
        self.assertEqual(res['moved'], [b])
        res = self.call('/api/member/hand_over', {'from_instance': 'r2', 'to_instance': 'x'}, auth=self.bob)[1]
        self.assertEqual(res['moved'], [])                      # bob's m.bob.r2 holds nothing of alice's
        self.assertEqual(self.items()[a]['instance'], self.on('r2'))
        self.assertEqual(self.call('/api/member/hand_over', {'from_instance': 'r2', 'to_instance': 'm.bob.x'})[0],
                         400)                                   # an instance name, never another member's id
        self.assertEqual(self.call('/api/member/hand_over', {'from_instance': 'r2', 'to_instance': 'r2'})[0], 400)

    def test_note_and_read_only_in_scope(self):
        cid = self.claimed()
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?'})[1]['id']
        code, res = self.call('/api/member/note', {'id': cid, 'instance': 'r', 'text': 'half way'})
        self.assertEqual(code, 200, res)
        n = self.items()[cid]['notes'][-1]
        self.assertEqual((n['text'], n['from']), ('half way', 'scripts'))
        self.board.done(q, 'user', 'A', force=True)            # the user's answer
        code, res = self.call('/api/member/read', {'id': q, 'instance': 'r'})
        self.assertEqual(code, 200, res)
        self.assertIn('scripts', self.items()[q]['readers'])
        other = self.owner_card('the owner\'s own')
        self.assertEqual(self.call('/api/member/note', {'id': other, 'instance': 'r', 'text': 'x'})[0], 403)
        self.assertEqual(self.call('/api/member/read', {'id': other, 'instance': 'r'})[0], 403)
        self.assertEqual(self.call('/api/member/note', {'id': cid, 'instance': 'r', 'text': 'x'}, auth=self.bob)[0],
                         403)
        self.assertEqual(self.call('/api/member/note', {'id': cid, 'instance': 'r', 'text': ' '})[0], 400)

    def test_cause_and_guard_for_own_instances_only(self):
        """R14520: `ab cause` on a held card, and what the member's file-write hooks read of the board."""
        cid = self.claimed()
        code, res = self.call('/api/member/guard', {'instance': 'r'})
        self.assertEqual(code, 200, res)
        self.assertEqual((res['instance'], res['unauthorized'], [(h['id'], h['cause']) for h in res['held']]),
                         (self.on('r'), [], [(cid, False)]))
        self.assertEqual(self.call('/api/member/guard', {'instance': 'r'}, auth=self.bob)[1]['held'], [])
        self.assertEqual(self.call('/api/member/cause', {'id': cid, 'instance': 'r',
                                                         'cause': {'not_a_fix': 'x'}}, auth=self.bob)[0], 409)
        self.assertEqual(self.call('/api/member/cause', {'id': cid, 'instance': 'r', 'cause': 'x'})[0], 400)
        code, res = self.call('/api/member/cause', {'id': cid, 'instance': 'r', 'cause': {'not_a_fix': 'new'}})
        self.assertEqual(code, 200, res)
        self.assertTrue(self.call('/api/member/guard', {'instance': 'r'})[1]['held'][0]['cause'])

    # ------------------------------------------------ R14595: what the executor's RemoteBoard calls
    def test_items_carry_the_raw_events_of_the_scope(self):
        mine = self.claimed()
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?'})[1]['id']
        owners = self.owner_card('the owner\'s own')
        seq = memberwork.items_view(self.fdir, 'alice', {})['seq']
        self.board.done(q, 'user', 'A, see C:\\Users\\owner\\x.txt', force=True)
        self.board.note(mine, 'one more thing', 'user')
        self.board.note(owners, 'not alice\'s', 'user')
        res = self.call('/api/member/items', {'since': seq})[1]
        evs = res['events']
        self.assertEqual([(e['op'], e['id']) for e in evs], [('done', q), ('note', mine)])
        self.assertEqual(evs[0]['result'], 'A, see <host path>')
        self.assertEqual(evs[1]['by'], 'user')
        self.assertTrue(all(set(e) <= set(memberwork.EVENT_KEYS) for e in evs))
        self.assertEqual(self.call('/api/member/items', {'since': res['seq']})[1]['events'], [])

    def test_deliver_hands_an_answer_to_an_own_instance(self):
        cid = self.claimed()
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?',
                                           'parent': cid})[1]['id']
        self.board.done(q, 'user', 'A', force=True)
        code, res = self.call('/api/member/deliver', {'id': q, 'to': 'instance:r', 'via': 'wake'})
        self.assertEqual((code, res.get('handed')), (200, True), res)
        self.assertEqual(self.items()[q]['delivered_to']['to'], 'instance:' + self.on('r'))
        res = self.call('/api/member/deliver', {'id': q, 'to': 'instance:r2', 'via': 'wake'})[1]
        self.assertFalse(res['handed'])                             # r has it: nobody else delivers it
        self.assertTrue(self.call('/api/member/deliver', {'id': q, 'to': None, 'via': 'instance:r'})[1]['handed'])
        self.assertIsNone((self.items()[q].get('delivered_to') or {}).get('to'))
        self.assertEqual(self.call('/api/member/deliver', {'id': q, 'to': 'instance:r', 'via': 'wake'},
                                   auth=self.bob)[0], 403)      # not bob's question
        other = self.owner_card('the owner\'s own')
        self.assertEqual(self.call('/api/member/deliver', {'id': q, 'to': other, 'via': 'x'})[0], 403)
        self.assertEqual(self.call('/api/member/deliver', {'id': q, 'to': 'instance:m.bob.x', 'via': 'x'})[0], 400)

    def test_proc_wait_is_the_members_executors_to_meet(self):
        cid = self.claimed()
        code, res = self.call('/api/member/wait', {'instance': 'r', 'idle': True, 'on': ['proc:4242'],
                                                   'note': 'finish after the job'})
        self.assertEqual((code, res.get('id')), (200, cid), res)
        self.assertEqual(self.items()[cid]['waiting']['on'], ['proc:4242'])
        self.assertEqual(self.board.proc_gates(), {})          # the host's kept_procs leaves it alone
        self.assertEqual(self.board.proc_gates(Worker('alice', self.on('r').split('.')[2][:12])), {4242: [cid]})
        self.assertIsNone(self.call('/api/member/wait', {'instance': 'r', 'idle': True, 'on': ['proc:1']})[1][
            'id'])                                              # it waits already: nothing else to put on it
        self.assertEqual(self.call('/api/member/resolve_proc', {'pid': 4242}, auth=self.bob)[1]['ids'], [])
        code, res = self.call('/api/member/resolve_proc', {'pid': 4242, 'note': 'ran 3 min, log C:\\Users\\a\\l'})
        self.assertEqual((code, res['ids']), (200, [cid]), res)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'open')                   # a proc: wait resumes
        self.assertIn('<host path>', it['notes'][-2]['text'] + it['notes'][-1]['text'])
        self.assertEqual(self.call('/api/member/resolve_proc', {'pid': 'x'})[0], 400)

    def test_executor_posts_and_notes_without_an_instance(self):
        cid = self.claimed()
        code, res = self.call('/api/member/post', {'kind': 'notice', 'to': 'scripts', 'from': 'scripts',
                                                   'type': 'handoff', 'title': 'hand-off', 'body': '{}'})
        self.assertEqual(code, 200, res)
        self.assertTrue(res['seq'] and res['ts'], res)
        it = self.items()[res['id']]
        self.assertEqual((it['poster'], it['from'], it.get('type')), (self.on('executor'), 'scripts', 'handoff'))
        res = self.call('/api/member/post', {'kind': 'request', 'to': 'user', 'from': 'user', 'title': 'keep it?',
                                             'options': [{'key': 'A', 'label': 'keep'}], 'recommend': 'A'})[1]
        self.assertEqual(self.items()[res['id']]['from'], 'daemon')   # never posted as the user
        self.assertEqual(self.call('/api/member/post', {'to': 'user', 'title': 'x', 'type': 'plan-question'})[0],
                         400)
        code, res = self.call('/api/member/note', {'id': cid, 'text': 'stopped: cancelled'})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.items()[cid]['notes'][-1]['text'], 'stopped: cancelled')

    def test_host_counts_a_live_member_instance_as_its_askers(self):
        """R14595: an answer to a question a live member instance asked is that member's executor's to hand over;
        the host's orphan_replies leaves it, and takes it once the instance's heartbeats stopped."""
        import time
        cid = self.claimed()
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?',
                                           'parent': cid})[1]['id']
        self.call('/api/member/wait', {'id': cid, 'instance': 'r', 'on': ['user']})
        rt = FakeRuntime()
        tick(self.fdir, rt)                                       # orphan_replies starts counting answers here
        self.board.done(q, 'user', 'A', force=True)
        self.assertEqual(memberwork.live_instances(self.board.alive(), time.time()), {self.on('r')})
        tick(self.fdir, rt)
        self.assertEqual(self.items()[cid]['state'], 'claimed')   # left to alice's executor
        later = time.time() + memberwork.MEMBER_LEASE_S + 60
        self.assertEqual(memberwork.live_instances(self.board.alive(), later), set())
        self.board.retire_alive(later)                            # its heartbeats stopped
        tick(self.fdir, rt)
        self.assertEqual(self.items()[cid]['state'], 'open')      # the host hands the answer back to the card

    def test_heartbeat_renews_many_instances(self):
        a, b = self.claimed('r1', 'one'), self.claimed('r2', 'two')
        code, res = self.call('/api/member/heartbeat', {'instances': ['r1', 'r2', 'r1']})
        self.assertEqual(code, 200, res)
        self.assertEqual((res['instances'], sorted(r['id'] for r in res['held'])),
                         ([self.on('r1'), self.on('r2')], sorted([a, b])))
        self.assertNotIn('instance', res)
        self.assertEqual(self.call('/api/member/heartbeat', {'instance': 'r1'})[1]['instance'], self.on('r1'))
        self.assertEqual(self.call('/api/member/heartbeat', {'instances': []})[0], 400)
        self.assertEqual(self.call('/api/member/heartbeat', {'instances': ['m.bob.r1']})[0], 400)
        self.assertEqual(self.call('/api/member/heartbeat', {'instances': ['r1']}, auth=self.bob)[1]['held'], [])


    # ------------------------------------------------ R16747: an executor's own token
    def raw(self, path, body=None, auth=None):
        """A call with exactly the token given (call() sends the executor's for a device's)."""
        return self.c.post(path, dict({'api': API}, **(body or {})), headers=auth or self.auth)[:2]

    def test_an_executors_token_opens_nothing_of_the_console(self):
        cid = self.claimed()
        q = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'A or B?'})[1]['id']
        n, box = self.board.last_seq(), self.box[self.auth['Authorization']]
        for path, body in (('/api/submit', {'text': '@scripts x'}), ('/api/quote', {'id': cid, 'text': 'x'}),
                           ('/api/answer', {'id': q, 'text': 'A'}), ('/api/read', {'id': cid}),
                           ('/api/member/call', {'method': 'fold'}), ('/api/member/view', {'what': 'state'}),
                           ('/api/member/watch', {}), ('/api/member/machine', {'device': 'two'})):
            code, res = self.raw(path, body, box)
            self.assertEqual(code, 403, (path, res))
        for path in ('/api/state', '/api/tasks', f'/api/card?id={cid}'):
            self.assertEqual(self.c.get(path, headers=box)[0], 403, path)
        self.assertEqual(self.board.last_seq(), n)

    def test_a_devices_token_does_no_executors_work(self):
        """It is told so in the words an executor from before machine tokens updates itself on."""
        from brickyard.memberhome import API_REFUSED_RE
        cid = self.claimed()
        mine = self.owner_card()
        self.assign(mine)
        n = self.board.last_seq()
        for path in sorted(memberwork.EXECUTOR_CALLS - memberwork.MEMBER_CALLS):
            code, res = self.raw(path, {'id': mine if path.endswith('claim') else cid, 'instance': 'r', 'text': 'x',
                                        'to': 'user', 'title': 'x'})
            self.assertEqual(code, 409, (path, res))
            self.assertGreater(int(API_REFUSED_RE.search(res['error']).group(1)), API, path)
        self.assertEqual(self.raw('/api/member/call', {'method': 'fold'})[0], 403)
        self.assertEqual(self.board.last_seq(), n)
        self.assertEqual(self.raw('/api/member/watch')[0], 200)            # her console goes on
        self.assertEqual(self.c.get('/api/state', headers=self.auth)[0], 200)

    def test_an_old_executor_at_work_finishes_its_card_and_takes_no_other(self):
        """The host got the new code while an executor with the device's token had an instance at work."""
        cid, more = self.owner_card(), self.owner_card('next')
        self.assign(cid)
        self.assign(more)
        memberwork.claim(self.fdir, 'alice', cid, 'old')                   # as the host took it before
        self.assertEqual(self.items()[cid]['instance'], 'm.alice.old')
        for path, body in (('items', {}), ('heartbeat', {'instances': ['old']}),
                           ('note', {'id': cid, 'instance': 'old', 'text': 'half way'})):
            self.assertEqual(self.raw('/api/member/' + path, body)[0], 200, path)
        self.assertEqual(self.raw('/api/member/claim', {'id': more, 'instance': 'old2'})[0], 409)
        mid = self.on('r').split('.')[2][:12]
        self.assertEqual(self.raw('/api/member/heartbeat', {'instances': [mid + '-r']})[0], 400)
        self.assertEqual(self.raw('/api/member/done', {'id': cid, 'instance': 'old', 'fields': self.FIELDS})[0], 200)
        os.remove(os.path.join(self.board.root, 'alive', 'm.alice.old'))     # it is idle now
        self.assertEqual(self.raw('/api/member/items')[0], 409)
        self.assertEqual(self.raw('/api/member/heartbeat', {'instances': ['old']})[0], 409)     # not begun again

    def test_an_executor_reaches_only_its_members_cards(self):
        bobs = self.owner_card('bob\'s')
        self.assign(bobs, 'bob')
        for path, body in (('claim', {'instance': 'r'}), ('show', {}), ('note', {'instance': 'r', 'text': 'x'}),
                           ('read', {'instance': 'r'})):
            code, res = self.call('/api/member/' + path, dict(body, id=bobs))
            self.assertEqual(code, 403, (path, res))
        self.assertEqual(self.call('/api/member/claim', {'id': bobs, 'instance': 'r'}, self.bob)[0], 200)
        self.assertEqual(self.call('/api/member/done', {'id': bobs, 'instance': 'r', 'fields': self.FIELDS})[0], 409)
        self.assertEqual(self.items()[bobs]['instance'], self.on('r', 'bob'))

    def test_two_executors_of_one_member_leave_each_others_cards_alone(self):
        """The same instance name on both: each acts for its own only, and meets only its own machine's waits."""
        two = self.machine('alice', 'two')[1]
        a = self.claimed('r')
        b = self.owner_card('second')
        self.assign(b)
        self.assertEqual(self.raw('/api/member/claim', {'id': a, 'instance': 'r'}, two)[0], 409)     # taken
        self.assertEqual(self.raw('/api/member/claim', {'id': b, 'instance': 'r'}, two)[0], 200)
        self.assertEqual([self.items()[i]['instance'] for i in (a, b)], [self.on('r'), self.on('r', device='two')])
        self.assertEqual([r['id'] for r in self.raw('/api/member/heartbeat', {'instances': ['r']}, two)[1]['held']], [b])
        self.assertEqual([r['id'] for r in self.raw('/api/member/cards', {}, two)[1]['held']], [b])
        for path, body in (('release', {}), ('done', {'fields': self.FIELDS}),
                           ('wait', {'on': ['proc:7'], 'fields': self.FIELDS})):
            self.assertEqual(self.raw('/api/member/' + path, dict(body, id=a, instance='r'), two)[0], 409, path)
        self.assertEqual(self.raw('/api/member/hand_over', {'from_instance': 'r', 'to_instance': 's', 'ids': [a]},
                                  two)[1]['moved'], [])
        self.assertEqual(self.call('/api/member/wait', {'id': a, 'instance': 'r', 'on': ['proc:7'],
                                                        'fields': self.FIELDS})[0], 200)
        self.assertEqual(self.raw('/api/member/resolve_proc', {'pid': 7}, two)[1]['ids'], [])
        self.assertEqual(self.items()[a]['state'], 'claimed')
        self.assertEqual(self.call('/api/member/resolve_proc', {'pid': 7})[1]['ids'], [a])
        # the card is open again: it goes on where its commits are, as long as that executor is there
        code, res = self.raw('/api/member/claim', {'id': a, 'instance': 'r'}, two)
        self.assertEqual(code, 409, res)
        self.assertIn('another executor of yours', res['error'])
        with open(members.seen_path(self.fdir), 'w', encoding='utf-8') as fh:
            fh.write('{}')                                                 # no word from it for long
        self.assertEqual(self.raw('/api/member/claim', {'id': a, 'instance': 'r'}, two)[0], 200)

    def test_a_revoked_executors_cards_go_to_the_members_other_one(self):
        """Its token ends, the other's and the device's do not; what it held, and a wait only it could meet, are open
        again when the other asks for work; a wait the host settles goes on."""
        mid, two = self.machine('alice', 'two')
        held, proc, asks = [self.owner_card(t) for t in ('held', 'proc', 'asks')]
        for i, cid in enumerate((held, proc, asks)):
            self.assign(cid)
            self.assertEqual(self.raw('/api/member/claim', {'id': cid, 'instance': f'r{i}'}, two)[0], 200)
        later = self.owner_card('later')
        for i, cid, on in ((1, proc, 'proc:7'), (2, asks, f'after:{later}')):
            code, res = self.raw('/api/member/wait', {'id': cid, 'instance': f'r{i}', 'on': [on],
                                                      'fields': self.FIELDS}, two)
            self.assertEqual(code, 200, res)
        self.assertEqual(self.call('/api/member/cards')[1]['ready'], [])
        code, res = self.c.post('/api/cooperate', {'op': 'revoke', 'id': mid})[:2]
        self.assertEqual(code, 200, res)
        self.assertEqual(self.raw('/api/member/items', {}, two)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers=self.auth)[0], 200)
        self.assertEqual([r['id'] for r in self.call('/api/member/cards')[1]['ready']], [held, proc])
        items = self.items()
        self.assertEqual([items[i]['state'] for i in (held, proc, asks)], ['open', 'open', 'claimed'])
        self.assertIn('已被作废', items[held]['notes'][-1]['text'])
        self.assertEqual(self.call('/api/member/claim', {'id': held, 'instance': 'r'})[0], 200)

    def test_a_device_gets_tokens_for_its_members_executors_only(self):
        code, res = self.raw('/api/member/machine', {'device': 'Box', 'member': 'bob', 'role': 'owner'})
        self.assertEqual((code, res['member'], res['device']), (200, 'alice', 'Box-2'), res)      # 'box' is in use
        who = members.identify(self.fdir, res['token'])
        self.assertEqual((who['person'], who['role'], who['id']), ('alice', 'executor', res['id']))
        self.assertEqual(self.raw('/api/member/cards', {}, dict(FWD, Authorization='Bearer ' + res['token']))[1][
            'machine'], res['id'])
        self.assertEqual(self.raw('/api/member/machine', {'device': ''})[0], 400)
        own = {'Authorization': 'Bearer ' + members.owner_token(self.fdir)}
        self.assertEqual(self.raw('/api/member/machine', {'device': 'x'}, own)[0], 403)
        for k in range(members.MACHINES_MAX - 2):
            self.machine('alice', f'm{k}')
        self.assertEqual(self.raw('/api/member/machine', {'device': 'x'})[0], 409)

    def test_member_card_only_runs_on_their_runner(self):
        """R9168: nothing on the owner's machine takes a member's card (no instance started for it, no claim, no
        inbox entry, no taking it back); the console shows it waiting for that member's runner."""
        from brickyard.board import Conflict
        from brickyard.daemon.registry import Registry
        from brickyard.inbox import compute
        code, res = self.c.post('/api/submit', {'text': '@scripts from alice'}, headers=self.auth)[:2]
        self.assertEqual(code, 200, res)
        mine = res['id']
        tick(self.fdir, FakeRuntime())
        self.assertEqual(self.items()[mine]['state'], 'open')
        self.assertEqual(Registry(self.fdir).active(), [])        # no instance started for alice's card
        with self.assertRaises(Conflict):
            self.board.claim(mine, 'scripts', 'scripts-1')        # an owner's worker by hand
        self.assertNotIn(mine, compute(self.board, 'scripts', 'scripts-1', advance=False)[1]['open_ids'])
        code, res = self.c.post('/api/assign', {'id': mine, 'member': None})[:2]
        self.assertEqual(code, 409, res)                          # no owner takeover (R9104)
        card = next(t for t in self.c.get('/api/tasks')[1]['tasks'] if t['id'] == mine)
        self.assertEqual(card['assignee'], 'alice')
        self.assertEqual(card['queue']['why'][0], "waiting for alice's runner")
        self.assertEqual(self.call('/api/member/claim', {'id': mine, 'instance': 'r'})[0], 200)

    def test_owner_sees_whose_executor_is_offline(self):
        """R14501 (R14469-1): the owner's console says when a member's executor has never reached the board or has
        stopped reaching it (queue line red, Cooperate member row); their own console's watch does not count."""
        import json
        import time
        cid = self.owner_card()
        self.assign(cid)

        def queue():
            return next(t for t in self.c.get('/api/tasks')[1]['tasks'] if t['id'] == cid)['queue']
        self.assertEqual(self.call('/api/member/watch')[0], 200)          # alice's console, not her executor
        q = queue()
        self.assertEqual(q['executor'], 'never')
        self.assertIn("alice's executor has never reached this board", q['stuck'])
        self.assertEqual(members.cooperate_status(self.fdir)['members'][0]['executor']['state'], 'never')
        self.assertEqual(self.call('/api/member/items')[0], 200)          # her executor's tick
        q = queue()
        self.assertEqual((q['executor'], q['stuck']), ('online', None))
        ex = {m['name']: m['executor'] for m in members.cooperate_status(self.fdir)['members']}
        self.assertEqual((ex['alice']['state'], ex['bob']['state']), ('online', 'never'))
        with open(members.seen_path(self.fdir), 'w', encoding='utf-8') as fh:   # last call 2 h ago
            json.dump({'seen': {'alice': time.time() - 7200}}, fh)
        q = queue()
        self.assertEqual(q['executor'], 'offline')
        self.assertIn("alice's executor is offline (no contact for 2 h)", q['stuck'])


if __name__ == '__main__':
    unittest.main()
