"""R9163 (R9045-1): a member's runner claims, heartbeats, posts and hands in cards over the host console's API."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members, memberwork  # noqa: E402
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

    def test_a_member_authorizes_only_their_own_cards(self):
        """R16744: alice may contribute code; her answer with Allow changes still gives the owner's card nothing."""
        own = self.board.post('request', 'scripts', 'user', 'the owner\'s', modify=False)['id']
        self.board.claim(own, 'scripts', 'w1')
        q = self.board.post('request', 'user', 'scripts', 'may I?', parent=own, instance='w1')['id']
        code, res = self.c.post('/api/answer', {'id': q, 'text': 'yes', 'modify': True}, headers=self.auth)[:2]
        self.assertEqual(code, 200, res)
        self.assertIs(self.items()[own]['modify'], False)
        self.assertFalse(self.items()[q].get('allow'))

    def owner_card(self, title='a task for alice'):
        return self.board.post('request', 'scripts', 'user', title)['id']

    def assign(self, cid, member='alice'):
        code, res = self.c.post('/api/assign', {'id': cid, 'member': member})[:2]
        self.assertEqual(code, 200, res)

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

    # ------------------------------------------------ R14518: api 3, the rest of the `ab` protocol
    def claimed(self, inst='r', title='a task for alice', body=''):
        cid = self.board.post('request', 'scripts', 'user', title, body)['id']
        self.assign(cid)
        code, res = self.call('/api/member/claim', {'id': cid, 'instance': inst})
        self.assertEqual(code, 200, res)
        return cid

    FIELDS = {'conclusion': 'part one done', 'explain': 'the rest is split off',
              'basis': [{'fact': 'none (test)', 'from': 'none'}], 'knowledge': 'none'}

    # ------------------------------------------------ R16747: an executor's own token
    def raw(self, path, body=None, auth=None):
        """A call with exactly the token given (call() sends the executor's for a device's)."""
        return self.c.post(path, dict({'api': API}, **(body or {})), headers=auth or self.auth)[:2]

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


if __name__ == '__main__':
    unittest.main()
