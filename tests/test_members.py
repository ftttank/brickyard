"""R8369: members of a shared board (brickyard.members) and the console's remote-request guard."""
import json
import os
import shutil
import sys
import tempfile
import time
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
        self.assertEqual(self.c.get('/api/summary', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/summary?family=other', headers=self.auth)[0], 401)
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

    def test_member_picker_count_uses_cut_alerts(self):
        # R13527: the member's picker number = their Needs you + their cut Alerts count (questions only),
        # not the owner's (whose held actions / daemon alerts the member never sees)
        from brickyard.ui import memberview
        st = {'families': [{'name': 'fam', 'current': True, 'needs_you': 9, 'alerts': 5}],
              'tasks': {'counts': {'needs_you': 2}, 'tasks': []},
              'waiting': {'count': 5, 'items': [{'type': 'question', 'id': 'R1'},
                                                {'type': 'held', 'id': 'spawn:x'},
                                                {'type': 'alert', 'level': 'error', 'id': 'daemon-down'}]}}
        f = memberview.state(st, 'alice')['families'][0]
        self.assertEqual((f['needs_you'], f['alerts']), (3, 1))

    def test_summary_is_personal_and_skips_full_state(self):
        from brickyard.ui import views, views_tasks
        tid = self.c.post('/api/submit', {'text': '@scripts private task text'})[1]['id']
        self.board.claim(tid, 'scripts', 's1')
        self.board.done(tid, 's1', 'private result')
        self.assertEqual(self.c.post('/api/read', {'id': tid})[0], 200)
        alerts = {'count': 2, 'items': [{'type': 'question', 'id': 'R1'},
                                        {'type': 'held', 'id': 'private owner action'}]}
        with mock.patch.object(views, 'waiting', return_value=alerts):
            row = self.c.get('/api/state', headers=self.auth)[1]['families'][0]
            self.assertEqual(row['needs_you'], 2)  # unread for alice, plus the question only
            with mock.patch.object(self.srv.families.home, 'state', side_effect=AssertionError), \
                    mock.patch.object(views_tasks, '_task_card', side_effect=AssertionError):
                c, summary, _ = self.c.get('/api/summary', headers=self.auth)
                self.assertEqual((c, summary), (200, {'needs_you': 2, 'power': row['power']}))
                self.assertEqual(self.c.post('/api/read', {'id': tid}, headers=self.auth)[0], 200)
                self.assertEqual(self.c.get('/api/summary', headers=self.auth)[1]['needs_you'], 1)

    def test_member_state_has_model_pickers_only(self):
        # R10228: the Model / Effort pickers' lists reach the member; nothing else of sessions does
        from brickyard.ui import memberview
        st = {'sessions': {'daemon': {'models': ['m1', 'm2'], 'model': 'm1', 'efforts': {'*': ['low', 'high']},
                                      'effort_default': 'low', 'last_tick': 1, 'plan_limit': {'until': 2}},
                           'workloads': [{'name': 'w'}]}}
        self.assertEqual(memberview.state(st, 'alice')['sessions'],
                         {'daemon': {'models': ['m1', 'm2'], 'model': 'm1', 'efforts': {'*': ['low', 'high']},
                                     'effort_default': 'low'}})
        code, live, _ = self.c.get('/api/state', headers=self.auth)
        self.assertEqual(code, 200)
        self.assertLessEqual(set(live['sessions']), {'daemon'})
        self.assertLessEqual(set(live['sessions']['daemon']), set(memberview.PICKER_KEYS))

    def _member_state(self, etag=None):
        import urllib.error
        import urllib.request
        h = dict(self.auth, **({'If-None-Match': etag} if etag else {}))
        req = urllib.request.Request(self.c.base + '/api/state', headers=h)
        try:
            with urllib.request.urlopen(req) as r:          # R11189: no deadline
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

    def test_read_is_per_person(self):
        # R10192: a member's Mark read moves the card into their own Done only, never the owner's (or the reverse)
        def unread(headers=None):
            st = self.c.get('/api/state', headers=headers)[1]
            return {t['id']: t['unread'] for t in st['tasks']['tasks']}

        res = self.c.post('/api/submit', {'text': '@scripts check it'})[1]
        tid = res['id']
        self.board.claim(tid, 'scripts', 's1')
        self.board.done(tid, 's1', 'ok')
        self.assertTrue(unread()[tid])
        self.assertTrue(unread(self.auth)[tid])
        code, out, _ = self.c.post('/api/read', {'id': tid, 'trigger': {'member': 'bob'}}, headers=self.auth)
        self.assertEqual(code, 200, out)
        self.assertEqual(self.items()[tid]['readers'], ['member:alice'])   # the server names the member
        self.assertTrue(unread()[tid])                     # the owner's card is still unread
        self.assertFalse(unread(self.auth)[tid])           # the member's is in their Done
        code, page, _ = self.c.get('/api/tasks?page=done', headers=self.auth)
        self.assertEqual((code, [t['id'] for t in page['tasks']]), (200, [tid]))
        self.assertEqual(self.c.get('/api/tasks?page=done')[1]['tasks'], [])
        self.assertTrue(self.c.post('/api/read', {'id': tid}, headers=self.auth)[1]['already'])
        self.c.post('/api/read', {'id': tid})
        self.assertFalse(unread()[tid])
        # something new on it: unread again for everyone
        self.board.note(tid, 'a late child result', by='scripts')
        self.assertEqual(self.items()[tid]['readers'], [])
        self.assertTrue(unread()[tid])
        self.assertTrue(unread(self.auth)[tid])
        # a member who joins later does not get the older results as unread
        bob = dict(FWD, Authorization='Bearer ' + members.add(self.fdir, 'bob'))
        self.assertFalse(unread(bob)[tid])
        self.assertTrue(unread(self.auth)[tid])

    def test_mine_all_people(self):   # R10270 (R10238-3): whose thread each task is, for the Mine / All switch
        a = self.c.post('/api/submit', {'text': '@scripts owner task'})[1]['id']
        b = self.c.post('/api/submit', {'text': '@scripts alice task'}, headers=self.auth)[1]['id']
        self.board.claim(b, 'scripts', 's1', extra={'member': 'alice'})   # her runner
        self.board.done(b, 's1', 'done b')
        q = self.c.post('/api/quote', {'id': b, 'text': 'owner follows up'})[1]['id']   # the owner Quotes alice's card
        self.board.claim(a, 'scripts', 's2')
        self.board.done(a, 's2', 'done a')     # unread: Needs you for both
        ts = self.c.get('/api/tasks')[1]
        people = {t['id']: t['people'] for t in ts['tasks']}
        self.assertEqual(people, {a: [''], b: ['alice'], q: ['', 'alice']})
        bucket = {t['id']: t['bucket'] for t in ts['tasks']}
        self.assertEqual(bucket[a], 'needs_you')
        pc = ts['people_counts']
        mine_alice = sum(pc['alice'].values())
        self.assertEqual(mine_alice, len({b, q, a}))   # her two threads + the owner's Needs-you card
        self.assertEqual(sum(pc[''].values()), len({a, q}) + (bucket[b] == 'needs_you'))
        self.assertIn('people_counts', self.c.get('/api/state', headers=self.auth)[1]['tasks'])   # a member's page too
        with open(os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        self.assertIn("function sharedBoard(st) { return !!(st.member || (st.cooperate && st.cooperate.enabled)); }", js)
        self.assertIn("S.scope = store('scope') === 'mine' ? 'mine' : 'everyone';", js)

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
        self.assertEqual(self.c.get('/api/summary', headers=self.auth)[0], 401)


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


class FunnelSyncTest(unittest.TestCase):
    """R10169: Funnel is on while ANY family on this machine shares, off when none does; only the https:443
    handler proxying to the console's port is touched; nothing runs when it already matches."""

    def setUp(self):
        from brickyard.daemon import console
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.a, self.b = (os.path.join(self.root, n) for n in ('a', 'b'))
        for d in (self.a, self.b):
            os.makedirs(os.path.join(d, '_board'))
        console.write_record(self.a, [], '127.0.0.1', 8765)       # the one console, home family a (this process)
        self.status, self.calls = {}, []
        p = mock.patch.object(members, '_tailscale_exe', return_value='ts')
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'AB_FUNNEL_AUTO': ''})
        p.start()
        self.addCleanup(p.stop)

    def run_ts(self, args, timeout):
        self.calls.append(args[1:])
        if args[1:3] == ['funnel', 'status']:
            return 0, json.dumps(self.status)
        return 0, ''

    def served(self, target='http://127.0.0.1:8765', on=True):
        self.status = {'Web': {'h.ts.net:443': {'Handlers': {'/': {'Proxy': target}}}},
                       'AllowFunnel': {'h.ts.net:443': on}}

    def sync(self, fdir):
        return members.funnel_sync(fdir, run=self.run_ts)

    def test_any_family_sharing_turns_it_on(self):
        self.assertEqual(self.sync(self.b)['action'], 'none')     # nobody shares, Funnel off: nothing runs
        self.assertEqual(self.calls, [['funnel', 'status', '--json']])
        members.enable(self.b)                                      # b shares (a sibling: same console port)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok'], res['sharing']), ('on', True, ['b']))
        self.assertEqual(self.calls[-1], ['funnel', '--bg', '--yes', '8765'])
        with open(members.funnel_auto_path(self.b), encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['action'], 'on')
        self.assertTrue(os.path.isfile(os.path.join(self.a, '_runtime', 'funnel_auto.json')))  # console's home
        self.served()
        n = len(self.calls)
        self.assertEqual(self.sync(self.a)['action'], 'none')     # already on: only the status read
        self.assertEqual(len(self.calls), n + 1)

    def test_off_only_when_none_shares_and_only_our_port(self):
        members.enable(self.a)
        members.enable(self.b)
        self.served()
        members.disable(self.a)
        self.assertEqual(self.sync(self.a)['action'], 'none')     # b still shares: stays on
        members.disable(self.b)
        res = self.sync(self.b)
        self.assertEqual((res['action'], self.calls[-1]), ('off', ['funnel', '--yes', '--https=443', 'off']))
        self.served('http://127.0.0.1:3000')                       # 443 serves something else of the user's
        self.assertEqual(self.sync(self.b)['action'], 'none')     # left alone
        members.enable(self.b)
        res = self.sync(self.b)
        self.assertEqual((res['action'], res['ok']), ('skip', False))
        self.assertIn('443', res['message'])

    def test_stuck_on_tailnet_permission_keeps_the_link(self):
        members.enable(self.a)

        def run(args, timeout):
            if args[1:3] == ['funnel', 'status']:
                return 0, '{}'
            return None, 'Funnel is not enabled on your tailnet.\nTo enable, visit:\n\n  https://login.tailscale.com/f/funnel?node=abc\n'
        res = members.funnel_sync(self.a, run=run)
        self.assertEqual((res['action'], res['ok'], res['url']), ('on', False, 'https://login.tailscale.com/f/funnel?node=abc'))
        self.assertEqual(members.cooperate_status(self.a)['funnel_auto']['url'], res['url'])

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {'AB_FUNNEL_AUTO': 'off'}):
            members.enable(self.a)
            self.assertEqual(self.sync(self.a)['action'], 'skip')
        self.assertEqual(self.calls, [])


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

    def tearDown(self):
        """R14322: a request still pending on the host leaves the applicant's join watcher holding a claim call
        there, which re-reads the host's cooperate.json every JOIN_HOLD_LOOK_S; deleting the host's temp dir under
        it fails on Windows (WinError 32). Decide every pending request so the held call answers and the watcher
        ends, then wait for it (no deadline, R11189) before the host is torn down."""
        for req in self.c.get('/api/cooperate')[1].get('pending') or []:
            self.c.post('/api/cooperate', {'op': 'reject', 'id': req['id']})
        if (members._joining(self.jdir) or {}).get('url') == self.host:
            while members._watching(self.jdir):
                with members._WATCH:
                    members._WATCH.wait(0.1)
        super().tearDown()

    def joining(self, **body):
        c, res, _ = self.j.post('/api/joining', body)
        return c, res

    def code(self):
        self.c.post('/api/cooperate', {'op': 'enable'})
        members.finish_switch(self.fdir, 'enable', True, 'done')      # R9104-1: what the daemon does
        return self.c.get('/api/cooperate')[1]['code']

    def test_watcher_stores_the_decision_when_it_is_made(self):
        """R14214 (R14137 P4): after apply the applicant's console holds a claim call on the host; the owner's
        approval answers it at once and the token is stored with no page asking (no 15 s polling)."""
        code = self.code()
        self.assertEqual(self.joining(op='apply', code=code, name='bob', url=self.host)[0], 200)
        self.assertTrue(members._watching(self.jdir))
        pend = self.c.get('/api/cooperate')[1]['pending']
        time.sleep(0.5)                                   # the watcher's call is held on the host by now
        t0 = time.monotonic()
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id']})[0], 200)
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending', 20)
        self.assertEqual(members.joining_status(self.jdir)['state'], 'joined')
        self.assertLess(time.monotonic() - t0, members.JOIN_HOLD_LOOK_S)   # woken by the decision, not a look
        self.assertEqual(members.coordinator(self.jdir)['url'], self.host)
        for _ in range(100):
            if not members._watching(self.jdir):
                break
            time.sleep(0.05)
        self.assertFalse(members._watching(self.jdir))   # nothing pending: the watcher ended
        self.assertIsNone(members.watch_join(self.jdir))

    def test_held_claim_answers_on_the_decision(self):
        """R14214: /api/join/claim with hold_s waits while pending and echoes hold_s; without it, answers at once."""
        import threading
        code = self.code()
        cred = 'c' * 32
        c, res, _ = self.c.post('/api/join/apply', {'code': code, 'name': 'carol', 'credential': cred},
                                headers=FWD)
        self.assertEqual(c, 200, res)
        self.assertNotIn('hold_s', self.c.post('/api/join/claim', {'credential': cred}, headers=FWD)[1])
        got = {}
        th = threading.Thread(target=lambda: got.update(
            res=self.c.post('/api/join/claim', {'credential': cred, 'hold_s': 25}, headers=FWD)[1]))
        th.start()
        time.sleep(0.5)
        self.assertTrue(th.is_alive())
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'reject', 'id': res['id']})[0], 200)
        th.join(10)
        self.assertEqual((got['res']['state'], got['res']['hold_s']), ('rejected', 25))

    def test_apply_approve_open(self):
        code = self.code()
        c, res = self.joining(op='apply', code=code, name='bob', url=self.host)
        self.assertEqual((c, res['joining']['state']), (200, 'pending'), res)
        self.assertEqual(res['joining']['family'], 'fam')
        st = self.j.get('/api/state')[1]
        self.assertEqual(st['joining']['state'], 'pending')
        self.assertNotIn('credential', json.dumps(st['joining']))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'pending')
        self.assertEqual(self.joining(op='open')[0], 400)                 # R10564-6: no token link at all
        self.assertEqual(self.joining(op='apply', code=code, name='bob2', url=self.host)[0], 409)   # one at a time
        pend = self.c.get('/api/cooperate')[1]['pending']
        self.assertEqual([p['name'] for p in pend], ['bob'])
        self.assertEqual(self.c.post('/api/cooperate', {'op': 'approve', 'id': pend[0]['id']})[0], 200)
        c, res = self.joining(op='check')
        self.assertEqual(res['joining']['state'], 'joined', res)
        co = members.coordinator(self.jdir)
        self.assertEqual((co['mode'], co['url']), ('remote', self.host))
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'joined')   # asking again is harmless
        # R10564-1: the joined family's picker now lists the shared board right after it, under a key no local
        # family can have, labelled with the host's family name; no token in it
        st = self.j.get('/api/state')[1]
        mine = st['family']
        shared = [f for f in st['families'] if f.get('shared')]
        self.assertEqual([(f['name'], f['label'], f['dir'], f['current']) for f in shared],
                         [('shared:' + mine, 'fam · shared', None, False)])
        names = [f['name'] for f in st['families']]
        self.assertEqual(names.index('shared:' + mine), names.index(mine) + 1)
        self.assertEqual(shared[0]['shared']['name'], 'bob')
        self.assertNotIn('abm_', json.dumps(st['families']))
        self.assertEqual(members.shared_local('shared:' + mine), mine)
        from brickyard.ui import famadmin
        from brickyard.control.common import UsageError
        with self.assertRaises(UsageError):
            famadmin.check_name('shared:' + mine)
        self.assertEqual(self.joining(op='open')[0], 400)                 # R10564-6: no token link at all
        # R10564-7: the page has no button or link left for it; the approval toast points to the picker row
        self.assertFalse(hasattr(members, 'join_link'))
        js = self.j.get('/app.js')[1]
        for gone in ('join-open', 'Open shared board'):              # (#token= reading stays: CLI-made tokens)
            self.assertNotIn(gone, js)
        self.assertIn('· shared" in the family list', js)
        tok = members.coordinator(self.jdir)['token']
        self.assertTrue(tok.startswith('abm_'), tok)
        # the stored token opens the host's board as bob, through the tunnel
        auth = dict(FWD, Authorization='Bearer ' + tok)
        c, st, _ = self.c.get('/api/state?family=fam', headers=auth)
        self.assertEqual((c, st['member']), (200, 'bob'))
        self.assertNotIn('joining', st)                                   # a member never sees the host's own
        self.assertEqual([m['name'] for m in self.c.get('/api/cooperate')[1]['members']], ['bob'])
        # leaving: back to local here; the host still lists bob until its owner revokes him
        self.assertEqual(self.joining(op='forget')[1]['joining']['state'], 'none')
        self.assertEqual(members.coordinator(self.jdir)['mode'], 'local')
        self.assertFalse([f for f in self.j.get('/api/state')[1]['families'] if f.get('shared')])   # R10564-1

    def test_shared_summary_only_on_explicit_request(self):
        from brickyard.ui import sharedproxy
        q = '?family=shared:fam'
        self.assertEqual(self.j.get('/api/summary' + q)[0], 409)
        members.join(self.jdir, self.host, members.add(self.fdir, 'bob'))
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': self.host})
        self.jsrv.families.sync = True

        def picker(path):
            c, body, _ = self.j.get(path)
            self.assertEqual(c, 200)
            row = next(f for f in body['families'] if f.get('shared'))
            return row['needs_you'], row['power']

        with mock.patch.object(sharedproxy, 'forward', wraps=sharedproxy.forward) as forward:
            for path in ('/api/state', '/api/families', '/api/state?family=fam'):
                self.assertEqual(picker(path), (None, None))
            forward.assert_not_called()
            c, summary, _ = self.j.get('/api/summary' + q)
            self.assertEqual((c, summary), (200, {'needs_you': 0, 'power': 'never_ticked'}))
            self.assertEqual(picker('/api/families'), (0, 'never_ticked'))
            self.assertEqual(picker('/api/state'), (0, 'never_ticked'))
            forward.assert_called_once_with(self.jdir, 'GET', '/api/summary', '')
            members.revoke(self.fdir, 'bob')
            self.assertEqual(self.j.get('/api/summary' + q)[0], 401)

    def test_old_host_never_falls_back_to_full_state(self):
        from brickyard.ui import sharedproxy
        q = '?family=shared:fam'
        members.join(self.jdir, self.host, members.add(self.fdir, 'bob'))
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': self.host})
        for status in (403, 404):
            with mock.patch.object(sharedproxy, 'forward', return_value=(status, b'{"error":"old"}', None)) as f:
                self.assertEqual(self.j.get('/api/summary' + q)[0], status)
                self.assertEqual(self.j.get('/api/state')[0], 200)
                f.assert_called_once_with(self.jdir, 'GET', '/api/summary', '')
        for raw in (b'{"needs_you":1}', b'{"needs_you":1,"power":"unknown","tasks":["not a summary"]}'):
            with mock.patch.object(sharedproxy, 'forward', return_value=(200, raw, None)):
                self.assertEqual(self.j.get('/api/summary' + q)[1], {'needs_you': 1, 'power': None})
        for raw in (b'{}', b'<html>old</html>', b'{"tasks":{"counts":{"needs_you":1}}}'):
            with mock.patch.object(sharedproxy, 'forward', return_value=(200, raw, None)):
                c, error, _ = self.j.get('/api/summary' + q)
                self.assertEqual((c, error['reason']), (502, 'summary_unsupported'))

    def test_summary_does_not_follow_a_redirect_to_full_state(self):
        from brickyard.ui import sharedproxy
        calls = []

        def redirect(handler):
            calls.append(handler.path)
            handler.send_response(302 if len(calls) == 1 else 200)
            handler.send_header('Location', '/api/state')
            handler.send_header('Content-Length', '0')
            handler.end_headers()

        with mock.patch.object(sharedproxy, 'target', return_value=(self.host, 'test', None)), \
             mock.patch.object(self.srv.RequestHandlerClass, 'do_GET', redirect):
            result = sharedproxy.forward(self.jdir, 'GET', '/api/summary', '')
        self.assertEqual(calls, ['/api/summary'])
        self.assertEqual(result, sharedproxy.unsupported_summary())

    def test_summary_reads_are_bounded_including_http_errors(self):
        import io
        import urllib.error
        from brickyard.ui import sharedproxy
        members.join(self.jdir, self.host, members.add(self.fdir, 'bob'))
        members._save_joining(self.jdir, {'state': 'joined', 'family': 'fam', 'name': 'bob', 'url': self.host})

        class Response(io.BytesIO):
            status, headers = 200, {}
            def read(self, size=-1):
                self.read_size = size
                return super().read(size)

        def request(status, path, raw):
            response = Response(raw)
            def opener(req, timeout=None):
                if status != 200:
                    raise urllib.error.HTTPError(req.full_url, status, 'error', {}, response)
                return response
            reply = sharedproxy.forward(self.jdir, 'GET', path, '', opener=opener)
            self.assertTrue(response.closed)
            return reply, response.read_size

        limit = sharedproxy.SUMMARY_MAX_BYTES
        large = b'x' * (limit * 10)
        for status in (200, 404, 502):
            (c, raw, _), size = request(status, '/api/summary', large)
            self.assertEqual((c, json.loads(raw)['reason'], size), (502, 'summary_unsupported', limit + 1))
        self.assertEqual(request(200, '/api/summary', large[:limit])[0][1], large[:limit])
        self.assertEqual(request(200, '/api/state', large)[0][1], large)

    def test_shared_board_through_own_console(self):
        # R10564-2: after joining, the member's own console forwards the board routes to the host with the token
        from brickyard.control.common import paths
        from brickyard.ui import sharedproxy
        key = sharedproxy.shared_key(paths(self.jdir)['name'])
        q = '?family=' + key
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)              # not joined yet: nothing goes out
        code = self.code()
        self.joining(op='apply', code=code, name='bob', url=self.host)
        self.c.post('/api/cooperate', {'op': 'approve', 'id': self.c.get('/api/cooperate')[1]['pending'][0]['id']})
        self.assertEqual(self.joining(op='check')[1]['joining']['state'], 'joined')
        c, st, _ = self.j.get('/api/state' + q)
        self.assertEqual((c, st.get('member')), (200, 'bob'), st)
        self.assertNotIn('abm_', json.dumps(st))                           # the token never reaches the page
        c, res, _ = self.j.post('/api/submit' + q, {'text': '@scripts from bob at home', 'family': key})
        self.assertEqual(c, 200, res)
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertEqual(ev['trigger']['member'], 'bob')                    # on the host's board, as bob
        self.assertEqual(self.j.get('/api/card?id=' + res['id'] + '&family=' + key)[0], 200)
        jb = os.path.join(paths(self.jdir)['board'], 'board.jsonl')
        self.assertNotIn('from bob at home', open(jb, encoding='utf-8').read() if os.path.exists(jb) else '')
        # R10564-3: the shared item carries the host's count and dot (what bob sees there), in the local picker
        # and on the shared page, whose picker is this console's own list with the shared item current
        fams = self.jsrv.families
        fams.sync = True
        auth = dict(FWD, Authorization='Bearer ' + members.coordinator(self.jdir)['token'])
        hrow = self.c.get('/api/state?family=fam', headers=auth)[1]['families'][0]
        want = (hrow['needs_you'], hrow['power'])
        self.assertIsNotNone(want[0])
        row = lambda st: [(f['needs_you'], f['power']) for f in st['families'] if f['name'] == key]
        self.assertEqual(row(self.j.get('/api/state')[1]), [want])
        st = self.j.get('/api/state' + q)[1]
        self.assertEqual((st['member'], row(st)), ('bob', [want]))
        self.assertEqual([(f['name'], f['current']) for f in st['families']],
                         [(paths(self.jdir)['name'], False), (key, True)])
        # ETag: the host's + the list's; a 304 while both hold, a full reply once the local list moved
        c, body, tag = fams.shared_state(key, self.jdir, 'family=' + key)
        self.assertEqual(c, 200)
        self.assertIn('~', tag)
        self.assertEqual(fams.shared_state(key, self.jdir, 'family=' + key, tag)[0], 304)
        fams.shared_counts[key] = (fams.shared_counts[key][0], 99, 'paused')
        self.assertEqual(fams.shared_state(key, self.jdir, 'family=' + key, tag)[0], 200)
        # owner routes are refused here, before anything is sent
        self.assertEqual(self.j.get('/api/settings' + q)[0], 403)
        self.assertEqual(self.j.post('/api/pause' + q, {})[0], 403)
        self.assertEqual(self.j.post('/api/cooperate' + q, {'op': 'regen'})[0], 403)
        # host gone: 502 with one plain sentence (R10564-4): nothing listens there = its console is not running
        members.join(self.jdir, 'http://127.0.0.1:9', members.coordinator(self.jdir)['token'])
        c, res, _ = self.j.get('/api/state' + q)
        self.assertEqual((c, res['reason']), (502, 'refused'), res)
        self.assertEqual(res['error'], sharedproxy.MESSAGES['refused'])
        self.assertNotIn('abm_', json.dumps(res))
        # left the board: refused again
        self.joining(op='forget')
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)

    def test_shared_board_unreachable_reasons(self):
        # R10564-4: each way the host can be unreachable gets its own plain sentence
        import io
        import socket
        import urllib.error
        from brickyard.ui import sharedproxy
        members.join(self.jdir, 'https://host.example.ts.net', 'abm_x')
        members._save_joining(self.jdir, dict(members._joining(self.jdir) or {}, state='joined', family='fam'))

        def opener_raising(exc):
            def op(req, timeout=None):
                raise exc
            return op
        cases = [
            (urllib.error.URLError(socket.gaierror(11001, 'getaddrinfo failed')), 'funnel_off'),
            (urllib.error.URLError(ConnectionRefusedError(10061, 'refused')), 'refused'),
            (urllib.error.URLError(socket.timeout('timed out')), 'timeout'),
            (TimeoutError('timed out'), 'timeout'),
            (urllib.error.HTTPError('u', 502, 'Bad Gateway', {}, io.BytesIO(b'')), 'console_off'),
        ]
        for exc, want in cases:
            c, raw, _ = sharedproxy.forward(self.jdir, 'GET', '/api/state', '', opener=opener_raising(exc))
            res = json.loads(raw)
            self.assertEqual((c, res['reason'], res['error']), (502, want, sharedproxy.MESSAGES[want]), exc)
            self.assertNotIn('abm_', raw.decode())
        # the host console's own 503 ({"error": ...}) is passed on as is
        own = urllib.error.HTTPError('u', 503, 'x', {}, io.BytesIO(b'{"error": "busy"}'))
        c, raw, _ = sharedproxy.forward(self.jdir, 'GET', '/api/state', '', opener=opener_raising(own))
        self.assertEqual((c, json.loads(raw)), (503, {'error': 'busy'}))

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
