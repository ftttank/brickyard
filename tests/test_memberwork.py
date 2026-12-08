"""R9163 (R9045-1): a member's runner claims, heartbeats, posts and hands in cards over the host console's API."""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members, memberwork  # noqa: E402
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
        members.add(self.fdir, 'bob')
        self.auth = dict(FWD, Authorization='Bearer ' + self.tok)
        members.enable(self.fdir)

    def call(self, path, body=None, auth=None):
        return self.c.post(path, dict({'api': API}, **(body or {})), headers=auth or self.auth)[:2]

    def owner_card(self, title='a task for alice'):
        return self.board.post('request', 'scripts', 'user', title)['id']

    def assign(self, cid, member='alice'):
        code, res = self.c.post('/api/assign', {'id': cid, 'member': member})[:2]
        self.assertEqual(code, 200, res)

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
                         ('claimed', 'm.alice.run1', 'alice', memberwork.MEMBER_LEASE_S))
        code, res = self.call('/api/member/heartbeat', {'instance': 'run1'})
        self.assertEqual([r['id'] for r in res['held']], [cid])
        self.assertIn('m.alice.run1', self.board.alive())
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
                         ('alice', 'scripts', 'm.alice.r', cid))
        code, res = self.call('/api/member/post', {'instance': 'r', 'to': 'user', 'title': 'which way?',
                                                   'options': [{'key': 'A', 'label': 'a'}, {'key': 'B'}],
                                                   'recommend': 'A'})
        self.assertEqual(code, 200, res)
        q = self.items()[res['id']]
        self.assertEqual((q['to'], q['assignee'], [o['key'] for o in q['options']]), ('user', None, ['A', 'B']))
        self.assertEqual(self.call('/api/member/post', {'instance': 'other', 'to': 'user', 'title': 'x'})[0], 409)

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
        self.assertEqual(self.c.post('/api/member/cards', {'api': API})[0], 403)                 # loopback owner
        self.assertEqual(self.c.post('/api/member/cards', {'api': API}, headers=FWD)[0], 401)    # no token
        members.revoke(self.fdir, 'alice')
        self.assertEqual(self.call('/api/member/cards')[0], 401)

    def test_unassign_gives_it_back_to_the_daemon(self):
        cid = self.owner_card()
        self.assign(cid)
        self.assign(cid, None)
        self.assertIsNone(self.items()[cid]['assignee'])
        self.assertEqual(self.call('/api/member/claim', {'id': cid, 'instance': 'r'})[0], 403)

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


if __name__ == '__main__':
    unittest.main()
