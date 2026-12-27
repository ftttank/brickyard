"""R8369: members of a shared board (brickyard.members) and the console's remote-request guard."""
import json
import os
import sys
import tempfile
import unittest

import pytest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import members  # noqa: E402
from test_ui import ServerBase  # noqa: E402

FWD = {'X-Forwarded-For': '203.0.113.9'}   # what a tunnel (Tailscale Funnel) adds
FUNNEL = dict(FWD, **{'Tailscale-Funnel-Request': '?1'})
TAILNET = {'X-Forwarded-For': '100.101.102.103', 'X-Forwarded-Host': 'h.ts.net', 'Tailscale-User-Login': 'me@x'}


class RemoteConsoleTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        self.auth = dict(FWD, Authorization='Bearer ' + self.tok)

    def test_remote_needs_a_member_token(self):
        self.assertEqual(self.c.get('/api/state', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/events', headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/events?family=other', headers=self.auth)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers=dict(FWD, Authorization='Bearer abm_wrong'))[0], 401)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x'}, headers=FWD)[0], 401)
        self.assertEqual(self.c.get('/api/state', headers={'Tailscale-Funnel-Request': '?1'})[0], 401)
        self.assertEqual(self.c.get('/', headers=FWD)[0], 200)        # the page itself is public code
        self.assertEqual(self.items(), {})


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

    @pytest.mark.always
    def test_shared_board_through_own_console(self):
        # R10564-2: after joining, the member's own console forwards the board routes to the host with the token
        from brickyard.control.common import paths
        from brickyard.ui import sharedproxy
        key = sharedproxy.shared_key(paths(self.jdir)['name'])
        q = '?family=' + key
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)              # not joined yet: nothing goes out
        code = self.code()
        self.joining(op='apply', code=code, name='bob', url=self.host)
        self.c.post('/api/cooperate', {'op': 'approve', 'id': self.c.get('/api/cooperate')[1]['pending'][0]['id'],
                                       'role': 'member'})
        # R15024 (as R14876 at test_apply_approve_open): the check waits only JOIN_CHECK_WAIT_S for the watcher to
        # store the decision, too short under a loaded full suite: wait for it with no deadline (R11189) first
        with members._WATCH:
            members._WATCH.wait_for(lambda: members.joining_status(self.jdir)['state'] != 'pending')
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
        # ETag: of the whole reply (the host's view + this console's list); a 304 while both hold, a full reply once
        # the host's board or the local list moved
        tag, body = fams.shared_state(key, self.jdir)
        self.assertIsNotNone(body)
        self.assertEqual(fams.shared_state(key, self.jdir, tag), (tag, None))
        self.assertEqual(self.j.get('/api/state' + q, headers={'If-None-Match': tag})[0], 304)
        self.board.post('request', 'scripts', 'user', 'a new host task')
        tag2, body = fams.shared_state(key, self.jdir, tag)
        self.assertNotEqual(tag2, tag)
        self.assertIn('a new host task', body.decode('utf-8'))
        from brickyard.board import Board
        Board(os.path.join(os.path.dirname(self.jdir), 'otherfam', '_board')).post('request', 'x', 'user', 'local')
        self.assertIsNotNone(fams.shared_state(key, self.jdir, tag2)[1])
        # owner routes are refused here, before anything is sent
        self.assertEqual(self.j.get('/api/settings' + q)[0], 403)
        self.assertEqual(self.j.post('/api/pause' + q, {})[0], 403)
        self.assertEqual(self.j.post('/api/cooperate' + q, {'op': 'regen'})[0], 403)
        # host gone: 502 with one plain sentence (R10564-4): nothing listens there = its console is not running;
        # every read says so (R15247: never answered from anything kept here)
        members.join(self.jdir, 'http://127.0.0.1:9', members.coordinator(self.jdir)['token'])
        for p in ('/api/state' + q, '/api/tasks' + q, '/api/waiting' + q):
            c, res, _ = self.j.get(p)
            self.assertEqual((c, res['reason']), (502, 'refused'), (p, res))
            self.assertEqual(res['error'], sharedproxy.MESSAGES['refused'])
            self.assertNotIn('abm_', json.dumps(res))
        # left the board: refused again
        self.joining(op='forget')
        self.assertEqual(self.j.get('/api/state' + q)[0], 409)


if __name__ == '__main__':
    unittest.main()
