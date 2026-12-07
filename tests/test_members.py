"""R8369: members of a shared board (brickyard.members) and the console's remote-request guard."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members  # noqa: E402
from test_ui import ServerBase  # noqa: E402

FWD = {'X-Forwarded-For': '203.0.113.9'}   # what a tunnel (Tailscale Funnel) adds


class MembersFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = self.tmp.name

    def test_add_check_revoke(self):
        tok = members.add(self.f, 'alice')
        self.assertTrue(tok.startswith(members.TOKEN_PREFIX))
        self.assertEqual(members.check(self.f, tok), 'alice')
        self.assertIsNone(members.check(self.f, tok + 'x'))
        self.assertIsNone(members.check(self.f, None))
        with open(members.members_path(self.f), encoding='utf-8') as fh:
            self.assertNotIn(tok, fh.read())          # only the hash is stored
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'alice')              # one active token per name
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'user')
        with self.assertRaises(members.MemberError):
            members.add(self.f, 'a b')
        self.assertTrue(members.revoke(self.f, 'alice'))
        self.assertIsNone(members.check(self.f, tok))
        self.assertFalse(members.revoke(self.f, 'alice'))
        tok2 = members.add(self.f, 'alice')
        self.assertEqual(members.check(self.f, tok2), 'alice')
        self.assertEqual([bool(m['revoked']) for m in members.listing(self.f)], [True, False])

    def test_cli(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(members.main(['--family-dir', self.f, 'add', 'bob']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'list']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'coordinator', 'public', 'https://h.example']), 0)
            self.assertEqual(members.main(['--family-dir', self.f, 'revoke', 'nobody']), 2)
        tok = out.getvalue().split()[0]
        self.assertEqual(members.check(self.f, tok), 'bob')
        self.assertIn('bob\tactive', out.getvalue())

    def test_bearer(self):
        self.assertEqual(members.bearer('Bearer abm_x'), 'abm_x')
        self.assertEqual(members.bearer('bearer  abm_x '), 'abm_x')
        self.assertIsNone(members.bearer('Basic abc'))
        self.assertIsNone(members.bearer(None))

    def test_coordinator_address(self):
        self.assertEqual(members.coordinator(self.f)['mode'], 'local')
        members.set_public(self.f, 'https://host.example.ts.net/')
        self.assertEqual(members.coordinator(self.f)['public_url'], 'https://host.example.ts.net')
        with self.assertRaises(members.MemberError):
            members.join(self.f, 'http://host.example', 'abm_t')     # a token never over plain http
        with self.assertRaises(members.MemberError):
            members.join(self.f, 'https://host.example', 'nope')
        members.join(self.f, 'https://host.example', 'abm_t')
        c = members.coordinator(self.f)
        self.assertEqual((c['mode'], c['url'], c['token']), ('remote', 'https://host.example', 'abm_t'))
        members.local(self.f)
        c = members.coordinator(self.f)
        self.assertEqual((c['mode'], c['public_url']), ('local', 'https://host.example.ts.net'))


class RemoteConsoleTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        self.auth = dict(FWD, Authorization='Bearer ' + self.tok)

    def test_owner_at_loopback_unchanged(self):
        self.assertEqual(self.c.get('/api/state')[0], 200)
        self.assertEqual(self.c.get('/api/settings')[0], 200)

    def test_remote_needs_a_member_token(self):
        self.assertEqual(self.c.get('/api/state', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers=dict(FWD, Authorization='Bearer abm_wrong'))[0], 401)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x'}, headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers={'Tailscale-Funnel-Request': '?1'})[0], 401)
        self.assertEqual(self.c.get('/', headers=FWD)[0], 200)        # the page itself is public code
        self.assertEqual(self.items(), {})

    def test_member_reads_and_posts_with_attribution(self):
        code, st, _ = self.c.get('/api/state', headers=self.auth)
        self.assertEqual(code, 200)
        self.assertEqual((st['member'], st['family_dir']), ('alice', None))
        self.assertEqual([f['name'] for f in st['families']], ['fam'])
        self.assertIsNone(st['families'][0]['dir'])
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts from alice', 'trigger': {'member': 'bob'}},
                                   headers=self.auth)
        self.assertEqual(code, 200, res)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertEqual(ev['trigger']['member'], 'alice')
        # R8649: the card drawer row names the member; the page draws it as "by alice"
        code, card, _ = self.c.get('/api/card?id=' + res['id'])
        self.assertEqual((code, card.get('member')), (200, 'alice'))

    def _member_state(self, etag=None):
        import urllib.error
        import urllib.request
        h = dict(self.auth, **({'If-None-Match': etag} if etag else {}))
        req = urllib.request.Request(self.c.base + '/api/state', headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.headers.get('ETag'), r.read().decode('utf-8')
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers.get('ETag'), None

    def test_member_state_is_cut_from_owner_cache(self):
        # R8540: a member's poll on an unchanged board neither rebuilds the state nor returns a body
        from brickyard.board import Board
        sib = os.path.join(os.path.dirname(self.fdir), 'otherfam')
        Board(os.path.join(sib, '_board')).post('request', 'x', 'user', 'a sibling task')
        self.assertIn('otherfam', [f['name'] for f in self.c.get('/api/state')[1]['families']])   # owner sees it
        builds = []
        real = self.srv.families.state
        self.srv.families.state = lambda app: (builds.append(1), real(app))[1]
        code, tag, raw = self._member_state()          # no etag: rebuilt once, like the owner's forced refresh
        self.assertEqual((code, len(builds)), (200, 1))
        st = json.loads(raw)
        self.assertEqual(next(iter(st)), 'now')
        self.assertEqual((st['member'], st['family_dir']), ('alice', None))
        self.assertEqual([f['name'] for f in st['families']], ['fam'])
        for p in (self.fdir, sib, json.dumps(self.fdir)[1:-1]):
            self.assertNotIn(p, raw)
        for _ in range(3):
            self.assertEqual(self._member_state(tag)[:2], (304, tag))
        self.assertEqual(len(builds), 1)                # served from the owner's cache: no rebuild
        owner_tag = self.srv.families.home.state_cache[3]
        self.assertNotEqual(owner_tag, tag)             # the member's own ETag, not the owner's
        self.assertEqual(self._member_state(owner_tag)[0], 200)
        self.assertEqual(len(builds), 1)

    def test_owner_cannot_forge_member(self):
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts x', 'trigger': {'member': 'bob', 'how': 'enter'}})
        self.assertEqual(code, 200)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertNotIn('member', ev.get('trigger') or {})
        self.assertNotIn('member', self.c.get('/api/card?id=' + res['id'])[1])   # R8649: no "by" on the owner's card

    def test_member_cannot_administer(self):
        for path in ('/api/settings', '/api/sessions', '/api/attach?instance=x'):
            self.assertEqual(self.c.get(path, headers=self.auth)[0], 403, path)
        for path in ('/api/policy', '/api/account', '/api/terminate', '/api/family', '/api/rewind', '/api/stop'):
            self.assertEqual(self.c.post(path, {}, headers=self.auth)[0], 403, path)

    def test_revoked_token_is_refused(self):
        members.revoke(self.fdir, 'alice')
        self.assertEqual(self.c.get('/api/state', headers=self.auth)[0], 401)


class CooperateTest(ServerBase):
    """R8635-1: enable -> apply -> approve -> claim -> use the token; reject, wrong code, limits, owner-only."""
    runtime = False
    CRED = 'c' * 24

    def setUp(self):
        super().setUp()
        members._funnel_cache.clear()
        self.addCleanup(members._funnel_cache.clear)
        p = mock.patch.object(members, '_tailscale_exe', return_value=None)   # no tailscale on this machine
        p.start()
        self.addCleanup(p.stop)

    def coop(self, op, **kw):
        code, res, _ = self.c.post('/api/cooperate', dict(kw, op=op))
        self.assertEqual(code, 200, res)
        if op in ('enable', 'disable'):       # R9104-1: only a request; the daemon turns it (finish_switch)
            self.assertEqual((res['switching'], res['enabled']), (op, op == 'disable'), res)
            members.finish_switch(self.fdir, op, True, 'done')
            res = self.c.get('/api/cooperate')[1]
            self.assertEqual((res['switching'], res['last_switch']['ok']), (None, True), res)
        return res

    def test_switch_is_a_request_until_the_daemon_turns_it(self):
        """R9104-1: enable/disable only record the wish; a refusal keeps the switch where it was, with the reason;
        asking for the state it is in drops the pending request."""
        c, st, _ =self.c.post('/api/cooperate', {'op': 'enable'})
        self.assertEqual((st['enabled'], st['code'], st['switching']), (False, None, 'enable'))
        self.assertEqual(self.c.get('/api/state')[1]['cooperate']['switching'], 'enable')
        members.finish_switch(self.fdir, 'enable', False, 'no origin')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual((st['enabled'], st['switching'], st['last_switch']['message']), (False, None, 'no origin'))
        self.c.post('/api/cooperate', {'op': 'enable'})
        self.c.post('/api/cooperate', {'op': 'disable'})                  # back to off: the request is dropped
        self.assertIsNone(members.switch_pending(self.fdir))

    def apply(self, code, name, cred=None, headers=FWD):
        body = {'code': code, 'name': name}
        if cred is not None:
            body['credential'] = cred
        return self.c.post('/api/join/apply', body, headers=headers)

    def claim(self, cred, headers=FWD):
        return self.c.post('/api/join/claim', {'credential': cred}, headers=headers)

    def test_full_flow(self):
        st = self.coop('enable')
        code = st['code']
        self.assertTrue(st['enabled'])
        self.assertEqual(len(code), 8)
        self.assertEqual(st['public_url'], 'https://ftttank.taile0c8dd.ts.net')
        self.assertEqual(st['funnel']['state'], 'unknown')
        c, res, _ = self.apply(code.lower(), 'alice', self.CRED)   # a code is case-blind
        self.assertEqual(c, 200, res)
        self.assertEqual(res['family'], 'fam')
        rid = res['id']
        self.assertEqual(self.claim(self.CRED)[1]['state'], 'pending')
        self.assertEqual(self.claim('x' * 24)[1]['state'], 'unknown')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual([r['name'] for r in st['pending']], ['alice'])
        # R8635-2: the owner's /api/state carries the count for the ⚙ red dot
        self.assertEqual(self.c.get('/api/state')[1]['cooperate'], {'enabled': True, 'pending': 1, 'switching': None})
        self.coop('approve', id=rid)
        self.assertEqual(self.c.get('/api/state')[1]['cooperate']['pending'], 0)
        c, res, _ = self.claim(self.CRED)
        self.assertEqual((c, res['state'], res['name']), (200, 'approved', 'alice'))
        tok = res['token']
        self.assertNotIn('token', self.claim(self.CRED)[1])           # given once
        self.assertEqual(self.claim(self.CRED)[1]['state'], 'claimed')
        auth = dict(FWD, Authorization='Bearer ' + tok)
        c, mst, _ = self.c.get('/api/state', headers=auth)
        self.assertEqual(c, 200)
        self.assertNotIn('cooperate', mst)                                # R8635-2: not a member's business
        c, res, _ = self.c.post('/api/submit', {'text': '@scripts hi'}, headers=auth)
        self.assertEqual(c, 200, res)
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual([m['name'] for m in st['members']], ['alice'])
        raw = json.dumps(st)
        self.assertNotIn(tok, raw)
        self.assertNotIn('sha256', raw)
        self.assertNotIn(members._hash(self.CRED), raw)
        with open(members.cooperate_path(self.fdir), encoding='utf-8') as fh:
            disk = fh.read()
        self.assertNotIn(tok, disk)
        self.assertNotIn(self.CRED, disk)
        st = self.coop('revoke', name='alice')
        self.assertEqual(self.c.get('/api/state', headers=auth)[0], 401)

    def test_reject_wrong_code_and_off(self):
        code = self.coop('enable')['code']
        self.assertEqual(self.apply('ZZZZZZZZ', 'bob', self.CRED)[0], 403)
        c, res, _ = self.apply(code, 'bob')                              # server-made credential
        self.assertEqual(c, 200, res)
        cred = res['credential']
        self.assertEqual(self.apply(code, 'bob', 'd' * 24)[0], 409)      # name already waiting
        self.assertEqual(self.apply(code, 'user', 'd' * 24)[0], 400)
        self.assertEqual(self.apply(code, 'x' * 41, 'd' * 24)[0], 400)   # name too long
        self.assertEqual(self.apply(code, 'eve', 'short')[0], 400)
        self.coop('reject', id=res['id'])
        self.assertEqual(self.claim(cred)[1]['state'], 'rejected')
        self.assertEqual(self.c.get('/api/cooperate')[1]['pending'], [])
        new = self.coop('regen')['code']
        self.assertNotEqual(new, code)
        self.assertEqual(self.apply(code, 'carol', 'e' * 24)[0], 403)    # the old code is dead
        self.coop('disable')
        st = self.c.get('/api/cooperate')[1]
        self.assertEqual((st['enabled'], st['code']), (False, None))
        self.assertEqual(self.apply(new, 'carol', 'e' * 24)[0], 403)
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'regen'})[0], 400)

    def test_pending_limit(self):
        code = self.coop('enable')['code']
        for i in range(members.MAX_PENDING):
            self.assertEqual(self.apply(code, f'p{i}', f'{i:02d}' * 12)[0], 200)
        self.assertEqual(self.apply(code, 'late', 'z' * 24)[0], 429)

    def test_owner_endpoints_refuse_remote(self):
        tok = members.add(self.fdir, 'alice')
        for h in (FWD, dict(FWD, Authorization='Bearer ' + tok)):
            self.assertEqual(self.c.get('/api/cooperate', headers=h)[0], 403)
            self.assertEqual(self.c.post('/api/cooperate', {'op': 'enable'}, headers=h)[0], 403)
        self.assertFalse(members._coop(self.fdir)['enabled'])
        self.assertEqual(self.claim('q' * 24)[1]['state'], 'unknown')

    def test_funnel_status_parse(self):
        members._funnel_cache.clear()
        ran = mock.Mock(returncode=0, stdout='{"AllowFunnel": {"h.ts.net:443": true}}', stderr='')
        with mock.patch.object(members, '_tailscale_exe', return_value='tailscale'), \
                mock.patch('subprocess.run', return_value=ran):
            self.assertEqual(members.funnel_status(now=0)['state'], 'on')
            ran.stdout = '{}'
            self.assertEqual(members.funnel_status(now=100)['state'], 'off')
            ran.returncode = 1
            self.assertEqual(members.funnel_status(now=200)['state'], 'unknown')


class JoinTwoConsolesTest(ServerBase):
    """R8635-3: two consoles on this machine: the host (self.c, ServerBase) and an applicant's console (self.j),
    whose /api/joining forwards to the host's port instead of the public address."""
    runtime = False

    def setUp(self):
        super().setUp()
        import threading
        from test_ui import Client, make_family
        from brickyard.ui.server import make_server
        self.jtmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.jtmp.cleanup)
        self.jdir = make_family(self.jtmp.name)
        self.jsrv = make_server(self.jdir, port=0)
        threading.Thread(target=self.jsrv.serve_forever, daemon=True).start()
        self.addCleanup(self.jsrv.server_close)
        self.addCleanup(self.jsrv.shutdown)
        self.j = Client(self.jsrv)
        self.host = self.c.base
        p = mock.patch.object(members, '_tailscale_exe', return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def joining(self, **body):
        c, res, _ = self.j.post('/api/joining', body)
        return c, res

    def code(self):
        self.c.post('/api/cooperate', {'op': 'enable'})
        members.finish_switch(self.fdir, 'enable', True, 'done')      # R9104-1: what the daemon does
        return self.c.get('/api/cooperate')[1]['code']

    def test_apply_approve_open(self):
        code = self.code()
        c, res = self.joining(op='apply', code=code, name='bob', url=self.host)
        self.assertEqual((c, res['joining']['state']), (200, 'pending'), res)
        self.assertEqual(res['joining']['family'], 'fam')
        st = self.j.get('/api/state')[1]
        self.assertEqual(st['joining']['state'], 'pending')
        self.assertNotIn('credential', json.dumps(st['joining']))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'pending')
        self.assertEqual(self.joining(op='open')[0], 409)                 # no link before approval
        self.assertEqual(self.joining(op='apply', code=code, name='bob2', url=self.host)[0], 409)   # one at a time
        pend = self.c.get('/api/cooperate')[1]['pending']
        self.assertEqual([p['name'] for p in pend], ['bob'])
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id']})[0], 200)
        c, res = self.joining(op='check')
        self.assertEqual(res['joining']['state'], 'joined', res)
        co = members.coordinator(self.jdir)
        self.assertEqual((co['mode'], co['url']), ('remote', self.host))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'joined')   # asking again is harmless
        link = self.joining(op='open')[1]['link']
        self.assertTrue(link.startswith(self.host + '/?family=fam#token=abm_'), link)
        tok = link.split('#token=', 1)[1]
        # the link's token opens the host's board as bob, through the tunnel
        auth = dict(FWD, Authorization='Bearer ' + tok)
        c, st, _ = self.c.get('/api/state?family=fam', headers=auth)
        self.assertEqual((c, st['member']), (200, 'bob'))
        self.assertNotIn('joining', st)                                   # a member never sees the host's own
        self.assertEqual([m['name'] for m in self.c.get('/api/cooperate')[1]['members']], ['bob'])
        # leaving: back to local here; the host still lists bob until its owner revokes him
        self.assertEqual(self.joining(op='forget')[1]['joining']['state'], 'none')
        self.assertEqual(members.coordinator(self.jdir)['mode'], 'local')

    def test_rejected_and_bad_code(self):
        code = self.code()
        c, res = self.joining(op='apply', code='WRONG234', name='eve', url=self.host)
        self.assertEqual(c, 403)
        self.assertIn('wrong code', res['error'])
        self.assertEqual(self.j.get('/api/state')[1]['joining']['state'], 'none')
        self.assertEqual(self.joining(op='apply', code=code, name='user', url=self.host)[0], 400)   # reserved
        self.assertEqual(self.joining(op='apply', code=code, name='eve', url=self.host)[0], 200)
        rid = self.c.get('/api/cooperate')[1]['pending'][0]['id']
        self.c.post('/api/cooperate', {'op': 'reject', 'id': rid})
        res = self.joining(op='check')[1]['joining']
        self.assertEqual(res['state'], 'rejected')
        self.assertIn('turned the request down', res['error'])
        self.assertEqual(members.coordinator(self.jdir)['mode'], 'local')
        # a refused request may be dismissed and sent again
        self.assertEqual(self.joining(op='apply', code=code, name='eve', url=self.host)[0], 200)

    def test_host_offline_and_guards(self):
        c, res = self.joining(op='apply', code='ABCD2345', name='bob', url='http://127.0.0.1:9')
        self.assertEqual(c, 502)
        self.assertIn('cannot reach', res['error'])
        self.assertEqual(self.joining(op='apply', code='ABCD2345', name='bob', url='http://host.example')[0], 400)
        # remote callers may not use the applicant's endpoint, even with a member token
        tok = members.add(self.jdir, 'alice')
        for h in (FWD, dict(FWD, Authorization='Bearer ' + tok)):
            self.assertIn(self.j.post('/api/joining', {'op': 'check'}, headers=h)[0], (401, 403))
        # a host that goes offline while pending: the request stays pending, with the error to show
        members._save_joining(self.jdir, {'url': 'http://127.0.0.1:9', 'name': 'bob', 'credential': 'x' * 24,
                                          'state': 'pending'})
        res = self.joining(op='check')[1]['joining']
        self.assertEqual(res['state'], 'pending')
        self.assertIn('cannot reach', res['error'])


if __name__ == '__main__':
    unittest.main()
