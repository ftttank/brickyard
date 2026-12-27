"""Local web console (brickyard.ui): router rules, JSON views, POST writes, server binding.
Zero tokens: temp family dirs, FakeRuntime, a server on 127.0.0.1 with an ephemeral port.
R3058: the power / Playbooks tests are in test_ui_power.py and the settings drawer's in test_ui_settings.py; the
fixtures they share (SPEC, UP, make_family, Client, ServerBase) stay here.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import json
import os
import sys
import tempfile
import threading
import unittest

import urllib.error
import urllib.request
from unittest import mock

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, 'src')
sys.path.insert(0, SRC)

from brickyard import members  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.control.spec import parse_spec  # noqa: E402

from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui.server import make_server  # noqa: E402
from polfile import write_policy  # noqa: E402

UP = 'User preferences (config.toml)'   # R2458: the settings row of the user's config.toml
SPEC = """# fam
## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 2 | `scripts/`, bot config | shared scripts, mirror bot, 共享脚本 |
| female | long | ai | running | 1 | `chars/female/` | character route, 女号路线 |
| analysis | long | ai | paused | 2 | | one-off analyses, reports, 统计 |
| upkeep | long | ai | paused | 1 | `docs/` | repo upkeep, tests |
| me | long | human | running | 1 | | the user |
"""


def spec():
    return parse_spec(SPEC)


# ====================================================================== router
# ====================================================================== server + views
def make_family(root, policy=None):
    fdir = os.path.join(root, '.planning', 'fam')
    os.makedirs(fdir)
    with open(os.path.join(fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
        fh.write(SPEC)
    if policy is not None:
        write_policy(fdir, policy)
    Board(os.path.join(fdir, '_board')).ensure()
    return fdir


class Client:
    def __init__(self, srv):
        self.base = f'http://127.0.0.1:{srv.server_address[1]}'
        # R16741: the console goes by the token only: this computer's own, as its page gets; a test that sends headers
        # of a way in or a token of its own (headers=) says itself who it is
        self.owner = {"Authorization": "Bearer " + members.owner_token(srv.app.fdir)}

    def _as(self, headers):
        h = dict(headers or {})
        if not any(k.lower() in ('authorization', 'host') or k.startswith(('X-Forwarded', 'Tailscale')) for k in h):
            h.update(self.owner)
        return h

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers={k: v for k, v in self._as(headers).items() if v is not None})
        return self._do(req)

    def post(self, path, body=None, headers=None):
        h = {'Content-Type': 'application/json', 'X-AB-UI': '1'}
        h.update(self._as(headers))
        h = {k: v for k, v in h.items() if v is not None}
        req = urllib.request.Request(self.base + path, data=json.dumps(body or {}).encode('utf-8'), headers=h,
                                     method='POST')
        return self._do(req)

    def _do(self, req):
        try:
            with urllib.request.urlopen(req) as r:          # R11189: no deadline
                data = r.read()
                ctype = r.headers.get('Content-Type', '')
                return r.status, (json.loads(data) if 'json' in ctype else data.decode('utf-8')), ctype
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b'{}'), e.headers.get('Content-Type', '')


class ServerBase(unittest.TestCase):
    runtime = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fdir = make_family(self.tmp.name, {'max_total': 4, 'usd_per_day': 10,
                                                     'scale_by_backlog': False})
        # R15208: the state's `gateway` box reads ~/.mcp-gateway/state/<pid>.json of the machine's live gateways
        # (rewritten with every MCP call, and dead-pid files deleted): an empty dir of the test's own instead
        gw = os.path.join(self.tmp.name, 'mcp-gateway')
        env = mock.patch.dict(os.environ, {'MCP_GATEWAY_STATE_DIR': os.path.join(gw, 'state')})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('MCP_GATEWAY_STATE', None)
        legacy = mock.patch('brickyard.ui.views_settings._legacy_state_file',
                            lambda: os.path.join(gw, 'state.json'))
        legacy.start()
        self.addCleanup(legacy.stop)
        self.board = Board(os.path.join(self.fdir, '_board'))
        self.rt = FakeRuntime() if self.runtime else None
        self.srv = make_server(self.fdir, port=0, runtime=self.rt)
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()
        self.c = Client(self.srv)

    def tearDown(self):
        # R15292: an open /api/events stream's handler thread (a daemon thread: server_close does not join it)
        # reads board.jsonl for its summary after each `changed`; end the streams first (close waits until every
        # stream has left), or on Windows that open file keeps the temp dir from being removed
        self.srv.push.close()
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def items(self):
        return self.board.fold()

PUSH_JS = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('// ------------------------------------------------------------------ change stream');
const b = src.indexOf('// ------------------------------------------------------------------ boot');
const els = {};
const $ = sel => (els[sel] = els[sel] || { innerHTML: '', hidden: true, querySelectorAll: () => [] });
const document = { addEventListener() {}, hidden: false }, window = { addEventListener() {} };
const S = { lost: false }, esc = s => String(s), badge = (t) => '[' + t + ']';
let refreshes = 0;
const refresh = async () => { refreshes++; }, runnerPoll = () => {}, loadAttach = () => {}, loadSteps = () => {};
const joinPoll = () => {}, famPath = p => p, authFetch = (p, o) => fetch(p, o);
let script = [], waits = [];
function body(lines) {
  const enc = new TextEncoder(), chunks = lines.map(l => enc.encode('data: ' + JSON.stringify(l) + '\n\n'));
  return { getReader: () => ({ read: async () => chunks.length ? { value: chunks.shift(), done: false } : { done: true } }) };
}
const fetch = async () => ({ ok: true, body: body(script.shift() || [{ down: { reason: 'refused', error: 'the host is off' } }]) });
const setTimeout = (fn, ms) => { waits.push(ms); return 0; }, clearTimeout = () => {};
eval(src.slice(a, b) + ';globalThis.P = PUSH;');
(async () => {
  for (let i = 0; i < 8; i++) await pushConnect();
  const out = { waits: waits.slice(), hstat: $('#hstat').innerHTML, refreshes };
  P.tries = 0; waits = [];
  script = [[{ down: { reason: 'refused', error: 'x' } }], [{ down: { reason: 'refused', error: 'x' } }], [{ hello: 'b' }]];
  for (let i = 0; i < 4; i++) await pushConnect();
  out.hello_waits = waits.slice(2, 3);
  process.stdout.write(JSON.stringify(out));
})();
"""


class ServerTest(ServerBase):
    def test_post_needs_header_and_loopback_host(self):
        code, body, _ = self.c.post('/api/submit', {'text': 'x'}, headers={'X-AB-UI': None})
        self.assertEqual(code, 403)
        # R8369: a non-loopback Host counts as remote: without a member token it is 401
        code, _, _ = self.c.post('/api/submit', {'text': 'x'}, headers={'Host': 'evil.example:80'})
        self.assertEqual(code, 401)
        code, _, _ = self.c.get('/api/state', headers={'Host': 'evil.example'})
        self.assertEqual(code, 401)
        self.assertEqual(self.items(), {})

    def _asked(self, text='may I change run.py?'):
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts add a retry', 'modify': False})
        self.board.claim(res['id'], res['to'], 's1')
        q = self.board.post('request', 'user', res['to'], text, refs=[res['id']], instance='s1',
                            options=[{'key': 'A', 'label': 'change run.py', 'desc': ''},
                                     {'key': 'B', 'label': 'leave it', 'desc': ''}])
        self.board.wait(res['id'], 's1', ['user'], 'asked')
        return res, q

    @pytest.mark.always
    def test_a_day_at_the_console(self):
        """The user's side end to end, over HTTP: post a task, answer its question and allow changes, read the result,
        quote it for a next round, cancel that one. The page itself and its state load at every step."""
        def card(tid):
            return next(c for c in self.c.get('/api/tasks')[1]['tasks'] if c['id'] == tid)
        self.assertIn('/app.js', self.c.get('/')[1])
        res, q = self._asked()
        self.assertEqual(card(res['id'])['bucket'], 'needs_you')
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'B', 'modify': True})
        self.assertEqual(code, 200, a)
        self.board.settle()                                              # the answer brings the card back to its worker
        it = self.items()[res['id']]
        self.assertEqual((it['modify'], self.items()[q['id']]['picked']), (True, 'B'))
        if it['state'] == 'open':
            self.board.claim(res['id'], res['to'], 's2')
        self.board.done(res['id'], self.items()[res['id']]['instance'], 'left as it is')
        self.assertTrue(card(res['id'])['unread'])
        code, r, _ = self.c.post('/api/quote', {'id': res['id'], 'text': 'now the female route'})
        self.assertEqual((code, self.items()[r['id']]['refs']), (200, [res['id']]), r)
        self.assertEqual(self.c.post('/api/read', {'id': res['id']})[0], 200)
        self.assertFalse(card(res['id'])['unread'])
        self.assertEqual(self.c.post('/api/cancel', {'id': r['id']})[0], 200)
        self.assertEqual(self.items()[r['id']]['state'], 'cancelled')
        self.assertEqual(self.c.get('/api/state')[0], 200)

    def test_picking_an_option_alone_authorizes_nothing(self):   # R7096 A: only Allow changes authorizes
        res, q = self._asked()
        self.assertIsNone(self.items()[q['id']]['modify'])             # a question to the user carries none
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'A'})
        self.assertEqual(code, 200, a)
        items = self.items()
        self.assertIs(items[res['id']]['modify'], False)
        self.assertEqual(items[q['id']]['picked'], 'A')                # the pick is recorded, not guessed from text
        self.assertNotIn('allow', items[q['id']])
        self.assertEqual(items[q['id']]['state'], 'done')

    def test_option_with_allow_changes_authorizes_the_task_that_asked(self):   # R7096 A
        res, q = self._asked()
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'A', 'modify': True})
        self.assertEqual(code, 200, a)
        items = self.items()
        self.assertIs(items[res['id']]['modify'], True)
        self.assertEqual(items[res['id']]['granted']['via'], q['id'])
        self.assertIs(items[q['id']]['allow'], True)


if __name__ == '__main__':
    unittest.main()
