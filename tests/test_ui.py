"""Local web console (brickyard.ui): router rules, JSON views, POST writes, server binding.
Zero tokens: temp family dirs, FakeRuntime, a server on 127.0.0.1 with an ephemeral port.
R3058: the power / Playbooks tests are in test_ui_power.py and the settings drawer's in test_ui_settings.py; the
fixtures they share (SPEC, UP, make_family, Client, ServerBase) stay here.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, 'src')
sys.path.insert(0, SRC)

from brickyard import members  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.control.common import read_json, read_jsonl  # noqa: E402
from brickyard.control.reconcile import decide, reconcile  # noqa: E402
from brickyard.control.spec import parse_spec  # noqa: E402
from brickyard.control.status import write_status  # noqa: E402
from unittest import mock  # noqa: E402

from brickyard.daemon import power, tick  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.inbox import compute  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from brickyard.ui import router, views  # noqa: E402
from brickyard.ui.server import make_server  # noqa: E402
from polfile import read_policy, write_policy  # noqa: E402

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
class RouterTest(unittest.TestCase):
    def r(self, text, **kw):
        return router.route(text, spec(), **kw)

    def test_prefix_wins(self):
        r = self.r('@female fix the mirror bot in scripts/')
        self.assertEqual((r['workload'], r['how']), ('female', 'prefix'))
        self.assertEqual(r['text'], 'fix the mirror bot in scripts/')

    def test_prefix_case_and_separator(self):
        r = self.r('@Scripts: do it')
        self.assertEqual((r['workload'], r['text']), ('scripts', 'do it'))
        self.assertEqual(self.r('@scripts，中文分隔')['text'], '中文分隔')

    def test_prefix_unknown_or_human_is_unrouted(self):
        r = self.r('@nobody do it')
        self.assertEqual((r['workload'], r['how']), (None, 'unrouted'))
        self.assertIn('unknown workload @nobody', r['reason'])
        self.assertIsNone(self.r('@me do it')['workload'])
        self.assertIsNone(self.r('@user do it')['workload'])

    def test_prefix_known_from_board(self):
        r = self.r('@extra do it', known=['extra'])
        self.assertEqual((r['workload'], r['how']), ('extra', 'prefix'))

    def test_type_tag(self):
        r = self.r('#route-table @scripts regenerate it')
        self.assertEqual((r['workload'], r['type'], r['text']), ('scripts', 'route-table', 'regenerate it'))
        self.assertEqual(self.r('@scripts #x go')['type'], 'x')

    def test_no_prefix_is_not_guessed_from_the_text(self):
        """R2837: no keyword scoring (names, Owns, Notes) and no classifier: without `@` the top workload gets it,
        without a top workload in the spec the user picks among all targets."""
        for t in ('the scripts need a retry', '女号今天做支线', 'rewrite docs/setup.md'):
            r = self.r(t)
            self.assertEqual((r['workload'], r['how']), (None, 'unrouted'), t)
            self.assertEqual(r['candidates'], ['scripts', 'female', 'analysis', 'upkeep'])
            self.assertEqual(self.r(t, fallback='upkeep')['workload'], 'upkeep')
        self.assertFalse(hasattr(router, 'score') or hasattr(router, 'Classifier'))

    def test_humans_are_never_targets(self):
        self.assertNotIn('me', [w['name'] for w in router.targets(spec())])
        self.assertIsNone(self.r('ask the user')['workload'])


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


class SecondConsoleTest(unittest.TestCase):
    def test_second_console_on_same_port_fails_to_bind(self):
        """R7782: a duplicate console (restart/watchdog race) must not share the port with the registered one."""
        with tempfile.TemporaryDirectory() as tmp:
            fdir = make_family(tmp)
            srv = make_server(fdir, port=0)
            try:
                with self.assertRaises(OSError):
                    make_server(fdir, port=srv.server_address[1]).server_close()
            finally:
                srv.server_close()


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

    def start_scripts(self):
        """One daemon tick with the FakeRuntime: starts `scripts` (and `female`); their first turns end, each
        holding an item (self.held[instance]): R5253, one task per instance, else the turn's end ends it."""
        for wl in ('scripts', 'female'):   # R7216: an instance starts only with an item the daemon claims for it
            self.board.post('request', wl, 'user', f'held by {wl}')
        tick(self.fdir, self.rt)
        self.held = {it['instance']: it['id'] for it in self.board.fold().values()
                     if it.get('state') == 'claimed' and it.get('instance')}
        for inst in list(self.rt.turns):
            self.rt.finish(inst, cost_usd=0.25, context_pct=30.0, result=f'hello from {inst}')
        tick(self.fdir, self.rt)
        reg = Registry(self.fdir)
        return next(r['id'] for r in reg.active() if r['workload'] == 'scripts')


class LiveUpdateTest(ServerBase):
    """R1816: /api/state names the page files' version and this console process, so an open page reloads
    itself on new front-end code and says "restarting" (not "offline") while the daemon restarts the console."""

    def test_state_carries_ui_version_boot_and_stale(self):
        from brickyard.ui import server
        st = self.c.get('/api/state')[1]['console']
        self.assertEqual((st['boot'], st['ui'], st['stale']), (server.BOOT, server.ui_version(), False))
        self.assertRegex(st['ui'], r'^[0-9a-f]{12}$')

    def test_ui_version_follows_file_content_not_mtime(self):
        from brickyard.ui import server
        with tempfile.TemporaryDirectory() as d:
            for n in set(server.STATIC_FILES.values()):
                with open(os.path.join(d, n), 'w', encoding='utf-8') as fh:
                    fh.write('x ' + n)
            with mock.patch.object(server, 'STATIC', d):
                v1 = server.ui_version()
                p = os.path.join(d, 'app.js')
                os.utime(p, ns=(1, 1))   # only touched: the same version
                self.assertEqual(server.ui_version(), v1)
                with open(p, 'w', encoding='utf-8') as fh:
                    fh.write('changed')
                self.assertNotEqual(server.ui_version(), v1)

    def test_stale_only_for_this_process_with_changed_code(self):
        from brickyard.daemon import console
        from brickyard.ui import server
        self.assertFalse(server.console_stale(self.fdir))   # no record
        rec = {'pid': os.getpid(), 'started_t': 1.0, 'modules': ['ui/server.py']}
        console.save_record(self.fdir, rec)
        self.assertTrue(server.console_stale(self.fdir))     # server.py is newer than t=1
        console.save_record(self.fdir, dict(rec, pid=os.getpid() + 1))
        self.assertFalse(server.console_stale(self.fdir))    # another console's record
        console.save_record(self.fdir, dict(rec, started_t=time.time() + 60))
        self.assertFalse(server.console_stale(self.fdir))    # nothing changed since it started

    def _told(self, py_changed):
        """-> the page version told before and after a merge that changes app.js (and a loaded .py: py_changed)."""
        from brickyard.daemon import console
        from brickyard.ui import server
        static = os.path.join(self.fdir, 'static_copy')
        shutil.copytree(server.STATIC, static)
        rec = {'pid': os.getpid(), 'started_t': time.time() + 60, 'modules': ['ui/server.py']}
        with mock.patch.object(server, 'STATIC', static):
            console.save_record(self.fdir, rec)
            a = self.c.get('/api/state')[1]['console']
            with open(os.path.join(static, 'app.js'), 'a', encoding='utf-8') as fh:
                fh.write('\n// new version\n')
            if py_changed:
                console.save_record(self.fdir, dict(rec, started_t=1.0))
            b = self.c.get('/api/state')[1]['console']
            self.assertEqual((a['stale'], b['stale']), (False, py_changed))
            console.save_record(self.fdir, rec)      # as the restarted console: not stale any more
            c = self.c.get('/api/state')[1]['console']
        return a['ui'], b['ui'], c['ui']

    def test_new_page_is_told_at_once_when_only_the_page_changed(self):
        a, b, c = self._told(False)
        self.assertNotEqual(a, b)
        self.assertEqual(b, c)

    def test_new_page_is_told_only_after_the_restart(self):
        # R19369: else the open page reloads itself into the console's restart and may stay blank (R19360)
        a, b, c = self._told(True)
        self.assertEqual(a, b)
        self.assertNotEqual(b, c)

    def test_page_reloads_when_idle_and_says_restarting(self):
        from brickyard.ui import server
        with open(os.path.join(server.STATIC, 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        for s in ('function liveState', 'function reloadHold', 'saveDrafts(); location.reload()', 'restoreDrafts()',
                  "badge('restarting', 'running')", 'composing ||'):
            self.assertIn(s, js)


class ChangeStreamTest(ServerBase):
    """R14211 (R14137-1): GET /api/events tells an open page when to read again; the console learns of a change
    when it is rung (wakeup.py), not by looking on a timer."""

    def open_stream(self, query=''):
        import http.client
        conn = http.client.HTTPConnection('127.0.0.1', self.srv.server_address[1])
        conn.request('GET', '/api/events' + query, headers=self.c.owner)
        r = conn.getresponse()
        self.addCleanup(conn.close)
        self.assertEqual((r.status, r.getheader('Content-Type')), (200, 'text/event-stream; charset=utf-8'))
        return r

    @staticmethod
    def next_msg(r):
        while True:
            line = r.readline()
            if not line:
                return None
            if line.startswith(b'data:'):
                return json.loads(line[5:])

    def test_a_board_write_reaches_the_page_through_the_board_service(self):
        # R14997 (R14510-3): the board's changes come from the board service's subscription (/api/member/watch),
        # not from a ring: no wake socket is open here, and the board folder is not listened in any more
        from brickyard.ui import server
        self.assertNotIn(os.path.join(self.fdir, '_board'), self.srv.push.dirs())
        r = self.open_stream()
        self.assertEqual(self.next_msg(r), {'hello': server.BOOT})
        # R14225: this reader's {needs_you, power} right after hello (it replaced GET /api/summary)
        self.assertEqual(self.next_msg(r), {'summary': self.srv.families.board_summary(self.srv.families.home, None)})
        self.assertIsNone(self.srv.push.listener)
        self.board.post('request', 'scripts', 'user', 'a new task')
        self.assertEqual(self.next_msg(r), {'changed': True})

    def test_the_console_rings_in_runtime_folders_only(self):
        from brickyard import wakeup
        from brickyard.daemon.registry import runtime_dir
        port = self.srv.push.start()
        self.addCleanup(self.srv.push.listener.close)
        self.assertEqual(wakeup.read_port(runtime_dir(self.fdir), wakeup.CONSOLE_PORT_FILE), port)
        self.assertIsNone(wakeup.read_port(os.path.join(self.fdir, '_board'), wakeup.CONSOLE_PORT_FILE))

    def test_no_board_service_the_page_is_told_why_and_gets_no_hello(self):
        # R14997 (R14496): hello only once the service answered; else one `down` line with the reason, and the end
        from brickyard.ui import boardconn
        with mock.patch.dict(os.environ, {'AB_BOARD_TRANSPORT': 'http'}):
            r = self.open_stream()
            msg = self.next_msg(r)
            self.assertEqual(set(msg), {'down'}, msg)
            self.assertEqual(msg['down']['reason'], 'service_off')
            self.assertIn(boardconn.MESSAGES['service_off'], msg['down']['error'])
            self.assertIsNone(self.next_msg(r))                          # the stream ends: the page waits and retries

    def test_a_running_turns_output_tells_the_page(self):
        # R14997 (R14493 point 1): the executor's output watcher writes its stamp and rings; the open page is told
        # `output` (its attach drawer reads again) while the turn writes nothing to the board
        from brickyard.daemon import outwatch
        out = os.path.join(self.tmp.name, 'turn-1.jsonl')
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write('{"type": "system"}\n')
        reg = Registry(self.fdir)
        reg.instances['scripts-1'] = {'id': 'scripts-1', 'workload': 'scripts', 'state': 'active',
                                      'turn': {'n': 1, 'running': True}, 'handle': {'instance': 'scripts-1', 'out': out}}
        reg.save()
        rung = []
        w = outwatch.Watcher(self.fdir, ring=lambda: rung.append(1))
        self.assertFalse(w.look())                                     # the first look learns where the turn stands
        with open(out, 'a', encoding='utf-8') as fh:                  # an earlier write made the stamp's folder
            fh.write('{"type": "user"}\n')
        self.assertTrue(w.look())
        r = self.open_stream()
        self.next_msg(r)
        self.next_msg(r)
        push = self.srv.push
        push.look()                                                    # the console's first look at the stamps
        self.assertFalse(w.look())                                     # nothing written: no stamp, no ring
        with open(out, 'a', encoding='utf-8') as fh:
            fh.write('{"type": "assistant"}\n')
        self.assertTrue(w.look())
        self.assertEqual(rung, [1, 1])
        self.assertTrue(push.look())
        self.assertEqual(self.next_msg(r), {'output': True})           # not `changed`: the state is as it was

    def test_summary_first_then_only_when_it_moves(self):
        # R14225 (R14170): the pair goes out on connect and after a change only when it differs from the last one
        import threading
        import time
        push, out = self.srv.push, []
        vals = iter([{'needs_you': 0, 'power': None}, {'needs_you': 0, 'power': None}, {'needs_you': 1, 'power': None}])
        t = threading.Thread(target=push.stream, args=(None, out.append, None, '', lambda: next(vals)), daemon=True)
        t.start()

        def upto(n):
            while len(out) < n and t.is_alive():
                time.sleep(0.01)
            return out[:n]
        upto(2)
        push.bump(None)
        upto(3)
        push.bump(None)
        upto(5)
        push.close()
        t.join()
        self.assertEqual(out[1:], [{'summary': {'needs_you': 0, 'power': None}}, {'changed': True}, {'changed': True},
                                   {'summary': {'needs_you': 1, 'power': None}}, {'restart': True}])
        self.assertEqual(self.c.get('/api/summary')[0], 404)            # the timed read it replaced is gone

    def test_a_ring_without_a_change_tells_nobody(self):
        r = self.open_stream()
        self.next_msg(r)
        self.next_msg(r)                                                # the summary after hello
        push = self.srv.push
        self.assertFalse(push.look())                                  # rung, files as before: no line
        self.assertEqual(push.ver.get(None, 0), 0)
        self.board.post('request', 'scripts', 'user', 'a new task')
        self.assertTrue(push.look())
        self.assertEqual(self.next_msg(r), {'changed': True})

    def test_a_restart_tells_the_page_before_the_stream_ends(self):
        r = self.open_stream()
        self.next_msg(r)
        self.next_msg(r)
        self.srv.push.close()
        self.assertEqual(self.next_msg(r), {'restart': True})
        self.assertIsNone(self.next_msg(r))

    def test_unknown_family_and_shared_key_without_a_join_are_refused(self):
        self.assertEqual(self.c.get('/api/events?family=nope')[0], 404)
        self.assertEqual(self.c.get('/api/events?family=shared:' + os.path.basename(self.fdir))[0], 409)

    def test_page_reads_nothing_on_a_timer(self):
        from brickyard.ui import server
        with open(os.path.join(server.STATIC, 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        with open(os.path.join(server.STATIC, 'index.html'), encoding='utf-8') as fh:
            html = fh.read()
        self.assertNotRegex(js, r'setInterval\([^\n]*(refresh\(|loadAttach\(|runnerPoll\(|joinPoll\(|fetch\()')
        self.assertNotIn('POLL_MS', js)
        self.assertNotIn('btn-refresh', html)
        self.assertNotIn('btn-auto-refresh', html)
        self.assertIn("famPath('/api/events')", js)

    def test_page_backs_off_and_shows_why(self):
        # R14997 (R14496): run the page's real stream code under node against a console whose stream says `down`
        # every time: the pauses between tries double from 1 s and stop growing at 60 s, a `hello` does not reset
        # them, and the header shows the console's sentence
        if not shutil.which('node'):
            self.skipTest('node not installed')
        from brickyard.ui import server
        app = os.path.join(server.STATIC, 'app.js')
        r = subprocess.run(['node', '-e', PUSH_JS, app], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got['waits'], [1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000])
        self.assertIn('the host is off', got['hstat'])
        self.assertIn('Trying again in 60 s', got['hstat'])
        self.assertEqual(got['refreshes'], 0)                           # no page read while it cannot connect
        self.assertEqual(got['hello_waits'], [4000])                    # down, down, hello+end, down: still growing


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


class FamiliesTest(ServerBase):
    """R1537: one console shows every board family in the same .planning folder."""

    def add_sibling(self, name, board=True):
        d = os.path.join(os.path.dirname(self.fdir), name)
        os.makedirs(d)
        with open(os.path.join(d, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC.replace('# fam', '# ' + name))
        if board:
            Board(os.path.join(d, '_board')).ensure()
        return d

    def touch_board(self, d, t, **ev):
        """Append one board event at time `t` (R4942: the sort reads event times, not the file's mtime)."""
        log = os.path.join(d, '_board', 'board.jsonl')
        try:      # R14993: a real event has its seq (the board service's items reply counts on it)
            with open(log, encoding='utf-8') as fh:
                n = sum(1 for _ in fh)
        except OSError:
            n = 0
        e = dict({'op': 'note', 'from': 'user'}, t=t, seq=n + 1, **ev)
        with open(log, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(e) + '\n')

    def test_daemon_notices_do_not_count_as_use(self):
        """R4942: a daemon notice (auto-restart) or a later file write does not move a family up."""
        idle = self.add_sibling('idle')
        self.touch_board(self.fdir, 2_000_000)
        self.touch_board(idle, 1_000_000)
        for i in range(3):   # pad so the scan crosses a 64 KiB chunk boundary
            self.touch_board(idle, 5_000_000 + i, op='post', kind='notice', **{'from': 'daemon'},
                             body='x' * 40_000)
        os.utime(os.path.join(idle, '_board', 'board.jsonl'), (9_000_000, 9_000_000))
        code, st, _ = self.c.get('/api/families')
        self.assertEqual([f['name'] for f in st['families']], ['fam', 'idle'])
        self.touch_board(idle, 3_000_000, op='post', kind='request', **{'from': 'daemon'})   # daemon request counts
        code, st, _ = self.c.get('/api/families')
        self.assertEqual([f['name'] for f in st['families']], ['idle', 'fam'])

    def test_lists_board_families_most_recently_used_first(self):
        """R4731: newest board event first; equal times keep home first, then by name."""
        zeta = self.add_sibling('zeta')
        alpha = self.add_sibling('alpha')
        self.add_sibling('noboard', board=False)
        self.add_sibling('fam--scripts')                 # a workload plan dir, not a family
        for d in (self.fdir, zeta, alpha):
            self.touch_board(d, 1_000_000)
        code, st, _ = self.c.get('/api/state')
        self.assertEqual(code, 200)
        self.assertEqual([f['name'] for f in st['families']], ['fam', 'alpha', 'zeta'])
        self.assertEqual([f['current'] for f in st['families']], [True, False, False])
        self.assertTrue(st['families'][0]['home'])
        self.touch_board(zeta, 3_000_000)
        self.touch_board(self.fdir, 2_000_000)
        code, st, _ = self.c.get('/api/families?family=alpha')
        self.assertEqual([f['name'] for f in st['families']], ['zeta', 'fam', 'alpha'])
        self.assertEqual([f['current'] for f in st['families']], [False, False, True])
        self.assertEqual([f['home'] for f in st['families']], [False, True, False])

    def test_needs_you_count_per_family(self):
        """R179: the picker shows each family's Needs-you count; a sibling's is recounted when its board changes."""
        other = self.add_sibling('other')
        self.srv.families.sync = True
        self.c.post('/api/submit', {'text': 'no prefix, nobody routes this'})   # unrouted -> needs you
        code, st, _ = self.c.get('/api/state')
        got = {f['name']: f['needs_you'] for f in st['families']}
        base = self.c.get('/api/state?family=other')[1]['waiting']['count']   # R13527: its alerts count too
        self.assertEqual(got, {'fam': st['tasks']['counts']['needs_you'] + st['waiting']['count'], 'other': base})
        self.c.post('/api/submit?family=other', {'text': 'no prefix either'})
        code, st2, _ = self.c.get('/api/state?family=other')
        self.assertGreater(st2['tasks']['counts']['needs_you'], 0)
        code, st, _ = self.c.get('/api/state')
        self.assertEqual({f['name']: f['needs_you'] for f in st['families']}['other'],
                         st2['tasks']['counts']['needs_you'] + st2['waiting']['count'])

    def test_picker_count_includes_alerts(self):
        """R13527: the picker's number is Tasks' Needs you + the Alerts count: a question no task card hosts
        (an Alerts row, not in Needs you) counts, in the current family and in a sibling counted in the background."""
        other = self.add_sibling('other')
        self.srv.families.sync = True
        pick = lambda st, n: {f['name']: f for f in st['families']}[n]
        st0 = self.c.get('/api/state')[1]
        self.board.post('request', 'user', 'female', 'merchant or mine?', instance='f1', wait=True)
        code, st = self.c.get('/api/state')[:2]
        self.assertEqual(st['waiting']['count'], st0['waiting']['count'] + 1)
        self.assertEqual(st['tasks']['counts']['needs_you'], st0['tasks']['counts']['needs_you'])
        row = pick(st, 'fam')
        self.assertEqual((row['needs_you'], row['alerts']),
                         (st['tasks']['counts']['needs_you'] + st['waiting']['count'], st['waiting']['count']))
        before = pick(st, 'other')
        Board(os.path.join(other, '_board')).post('request', 'user', 'female', 'left or right?', instance='f2',
                                                  wait=True)
        row = pick(self.c.get('/api/state')[1], 'other')
        self.assertEqual((row['needs_you'], row['alerts']), (before['needs_you'] + 1, before['alerts'] + 1))

    def test_power_state_per_family(self):
        """R3277: the picker shows each family's power state; the shutdown marker shows as terminated."""
        from brickyard.daemon import power
        other = self.add_sibling('other')
        self.srv.families.sync = True
        code, st, _ = self.c.get('/api/state')
        got = {f['name']: f['power'] for f in st['families']}
        self.assertEqual(got['fam'], st['power']['state'])
        self.assertIn(got['other'], ('running', 'paused', 'never_ticked'))
        power.write_shutdown(other)
        code, st, _ = self.c.get('/api/state')
        self.assertEqual({f['name']: f['power'] for f in st['families']}['other'], 'terminated')
        with open(os.path.join(os.path.dirname(__file__), '..', 'src', 'brickyard', 'ui', 'static', 'app.js'),
                  encoding='utf-8') as fh:
            js = fh.read()
        for s in ('id="family-menu"', 'id="family-manage"', 'data-famop="add"', 'FAM_POWER', 'FAM_ICONS'):
            self.assertIn(s, js)
        # R3296: no gear menu and no state word next to the dot (the word is the dot's tooltip)
        for s in ('family-manage-menu', 'GEAR_ICON', 'fam-state'):
            self.assertNotIn(s, js)

    def test_family_param_switches_reads_and_writes(self):
        other = self.add_sibling('other')
        code, st, _ = self.c.get('/api/state?family=other')
        self.assertEqual((code, st['family'], st['family_dir']), (200, 'other', other))
        self.assertFalse(st['attach']['enabled'])          # default factory: no runtime for siblings
        code, res, _ = self.c.post('/api/submit?family=other', {'text': '@scripts in the other family'})
        self.assertEqual(code, 200)
        self.assertIn(res['id'], Board(os.path.join(other, '_board')).fold())
        self.assertEqual(self.items(), {})                  # home board untouched
        code, res2, _ = self.c.post('/api/submit', {'text': '@scripts home', 'family': 'fam'})
        self.assertIn(res2['id'], self.items())
        code, st, _ = self.c.get('/api/tasks?family=other')
        self.assertEqual(code, 200)
        self.assertIn(res['id'], json.dumps(st))

    # ---- R563: add / rename / delete a family from the picker (POST /api/family, ui/famadmin.py)
    def fam(self, **body):
        return self.c.post('/api/family', body)

    def names(self):
        return sorted(f['name'] for f in self.c.get('/api/families')[1]['families'])   # R4731: shown newest first

    def test_family_add_creates_a_board_family_with_the_goal(self):
        code, res, _ = self.fam(op='add', name='newproj', goal='Ship the thing.')
        self.assertEqual(code, 200, res)
        d = os.path.join(os.path.dirname(self.fdir), 'newproj')
        self.assertEqual(res['dir'], d)
        self.assertTrue(Board(os.path.join(d, '_board')).exists())
        with open(os.path.join(d, 'task_plan.md'), encoding='utf-8') as fh:
            text = fh.read()
        self.assertIn('Ship the thing.', text)
        self.assertIn('| newproj | long | ai | paused |', text)
        self.assertEqual(self.names(), ['fam', 'newproj'])
        self.assertEqual(self.c.get('/api/state?family=newproj')[0], 200)
        self.assertEqual(self.fam(op='add', name='NewProj')[0], 409)          # taken (case-insensitive)

    def test_family_bad_names_and_ops(self):
        for name in ('', '..', 'a/b', 'a--b', '_x', 'con', 'a b', 'x' * 65):
            self.assertEqual(self.fam(op='add', name=name)[0], 400, name)
        self.assertEqual(self.fam(op='nope', name='x')[0], 400)
        self.assertEqual(self.fam(op='remove', name='ghost')[0], 404)
        self.assertEqual(os.listdir(os.path.dirname(self.fdir)), ['fam'])

    def test_family_rename_moves_dir_plan_dirs_and_workload_row(self):
        self.fam(op='add', name='old', goal='g')
        parent = os.path.dirname(self.fdir)
        os.makedirs(os.path.join(parent, 'old--side'))
        self.c.get('/api/state?family=old')                                    # builds its App (dropped by the rename)
        code, res, _ = self.fam(op='rename', name='old', new='fresh')
        self.assertEqual(code, 200, res)
        self.assertEqual(self.names(), ['fam', 'fresh'])
        self.assertFalse(os.path.exists(os.path.join(parent, 'old')))
        self.assertTrue(os.path.isdir(os.path.join(parent, 'fresh--side')))
        with open(os.path.join(parent, 'fresh', 'task_plan.md'), encoding='utf-8') as fh:
            self.assertIn('| fresh | long | ai | paused |', fh.read())
        code, st, _ = self.c.get('/api/state?family=fresh')
        self.assertEqual((code, st['family']), (200, 'fresh'))
        self.assertEqual(self.c.get('/api/state?family=old')[0], 404)

    def test_family_rename_refused_home_taken_open_items(self):
        self.assertEqual(self.fam(op='rename', name='fam', new='other')[0], 409)   # the console's home
        self.fam(op='add', name='aa')
        self.fam(op='add', name='bb')
        self.assertEqual(self.fam(op='rename', name='aa', new='bb')[0], 409)
        self.assertEqual(self.fam(op='rename', name='aa', new='a--b')[0], 400)
        self.c.post('/api/submit?family=aa', {'text': '@aa do it'})
        code, res, _ = self.fam(op='rename', name='aa', new='cc')
        self.assertEqual(code, 409)
        self.assertIn('open task', res['error'])
        self.assertEqual(self.names(), ['aa', 'bb', 'fam'])

    def test_family_remove_moves_to_trash_and_refuses_a_live_one(self):
        self.fam(op='add', name='gone')
        parent = os.path.dirname(self.fdir)
        d = os.path.join(parent, 'gone')
        self.assertEqual(self.fam(op='remove', name='fam')[0], 409)             # the console's home
        os.makedirs(os.path.join(d, '_runtime'), exist_ok=True)
        with open(os.path.join(d, '_runtime', 'daemon.json'), 'w', encoding='utf-8') as fh:
            json.dump({'pid': 999999, 'ctime': 1.0}, fh)                         # a daemon ran here, not terminated
        code, res, _ = self.fam(op='remove', name='gone')
        self.assertEqual(code, 409)
        self.assertIn('Terminate', res['error'])
        power.write_shutdown(d)
        write_policy(d, {'code_repos': {'x': 'C:/x'}})                           # R7685: its policy section
        released = []
        with open(os.path.join(d, '_runtime', 'instances.json'), 'w', encoding='utf-8') as fh:
            json.dump({'instances': {'a': {'worktree': {'path': self.tmp.name, 'repo': 'r', 'branch': 'b', 'base': 'm'}},
                                     'b': {'worktree': {'path': self.tmp.name, 'repo': 'r'}, 'worktree_released': True}}},
                      fh)
        with mock.patch('brickyard.daemon.worktrees.release',
                        lambda wt: released.append(wt['path']) or (True, f'removed worktree {wt["path"]}')), \
                mock.patch('brickyard.daemon.watchdog.remove_task', lambda fdir: (True, 'scheduled task removed')):
            code, res, _ = self.fam(op='remove', name='gone')
        self.assertEqual(code, 200, res)
        self.assertFalse(os.path.exists(d))
        self.assertTrue(os.path.isfile(os.path.join(res['trash'], 'gone', 'task_plan.md')))
        self.assertEqual(os.path.dirname(res['trash']), os.path.join(parent, '_trash'))
        self.assertEqual(self.names(), ['fam'])                                  # _trash is not a family
        self.assertEqual(read_policy(d), {})
        self.assertEqual(read_policy(self.fdir)['max_total'], 4)                # other families kept
        self.assertEqual(read_json(os.path.join(res['trash'], 'policy-section.json')),
                         {'gone': {'code_repos': {'x': 'C:/x'}}})
        self.assertEqual(released, [self.tmp.name])                                    # the released one skipped
        self.assertIn('scheduled task removed', res['message'])

    def test_family_rename_moves_its_policy_section(self):
        self.fam(op='add', name='old2')
        parent = os.path.dirname(self.fdir)
        write_policy(os.path.join(parent, 'old2'), {'code_repos': {'x': 'C:/x'}})
        self.assertEqual(self.fam(op='rename', name='old2', new='new2')[0], 200)
        self.assertEqual(read_policy(os.path.join(parent, 'old2')), {})
        self.assertEqual(read_policy(os.path.join(parent, 'new2')), {'code_repos': {'x': 'C:/x'}})

    def test_family_post_needs_ui_header(self):
        self.assertEqual(self.c.post('/api/family', {'op': 'add', 'name': 'x'}, headers={'X-AB-UI': None})[0], 403)

    def test_picker_page_has_the_family_actions(self):
        js = self.c.get('/app.js')[1]
        for s in ('data-famop="add"', 'data-famop="rename"', 'data-famop="remove"', "'/api/family'"):
            self.assertIn(s, js)
        self.assertIn('id="fam-dlg"', self.c.get('/')[1])

    def test_unknown_family_is_404_and_no_path_escape(self):
        for name in ('nope', '..', '../fam'):
            self.assertEqual(self.c.get('/api/state?family=' + urllib.request.quote(name))[0], 404, name)
            self.assertEqual(self.c.post('/api/submit?family=' + urllib.request.quote(name), {'text': 'x'})[0],
                             404, name)
        self.assertEqual(self.items(), {})

    def test_factory_builds_sibling_once(self):
        from brickyard.ui.server import App
        self.add_sibling('other')
        built = []
        self.srv.families.factory = lambda d: built.append(d) or App(d)
        self.c.get('/api/state?family=other')
        self.c.get('/api/waiting?family=other')
        self.assertEqual(len(built), 1)

    def test_card_and_titles_of_another_family_by_family_id(self):
        """R13077 (R13074): ids are each board's own sequence, so the same id names different cards on two boards;
        `<family>:R1` opens and titles the card of that family's board, a bare id stays this board's."""
        d = self.add_sibling('other')
        own = self.board.post('request', 'scripts', 'user', 'home card')['id']
        far = Board(os.path.join(d, '_board')).post('request', 'other', 'user', 'far card')['id']
        self.assertEqual(own, far)                                       # both boards count from 1
        home = os.path.basename(self.fdir)
        code, v, _ = self.c.get(f'/api/card?id=other:{far.lower()}')
        self.assertEqual((code, v['title'], v['family']), (200, 'far card', 'other'))
        # R13079's drawer buttons post to this page's board: none on another family's card
        self.assertEqual((v['task']['own'], v['task']['unread']), (False, False))
        code, v, _ = self.c.get(f'/api/card?id={own}')
        self.assertEqual((code, v['title']), (200, 'home card'))
        self.assertNotEqual(v['task'].get('own'), False)
        self.assertNotIn('family', v)
        self.assertEqual(self.c.get(f'/api/card?id={home}:{own}')[1]['title'], 'home card')   # own family written out
        self.assertEqual(self.c.get(f'/api/card?id=other:R999')[0], 404)
        self.assertEqual(self.c.get(f'/api/card?id=nosuch:{own}')[0], 404)
        code, v, _ = self.c.get(f'/api/titles?ids={own},other:{far},nosuch:{own}')
        self.assertEqual(v['titles'], {own: 'home card', f'other:{far}': 'far card'})

    def _ext_family(self, parent, name):
        d = os.path.join(parent, name)
        os.makedirs(d)
        Board(os.path.join(d, '_board')).ensure()
        return d

    def test_registered_family_root_cross_directory(self):
        """R2584: config family_roots pulls in families outside the console's own .planning folder."""
        import shutil
        from brickyard.ui.server import board_families
        other = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(other, ignore_errors=True))
        self._ext_family(other, 'extra')                  # a registered path that is itself a family
        planning = os.path.join(other, 'proj', '.planning')
        os.makedirs(planning)
        self._ext_family(planning, 'beta')                  # a registered parent root, scan its children
        self._ext_family(planning, 'gamma--wl')             # workload plan dir: not a family
        cfg = {'family_roots': [os.path.join(other, 'extra'), planning]}
        fams = board_families(self.fdir, cfg)
        names = [n for n, _ in fams]
        self.assertEqual(names[0], 'fam')                   # home always first
        self.assertEqual(set(names), {'fam', 'extra', 'beta'})
        self.assertEqual(names[1:], sorted(names[1:]))      # rest sorted by name
        self.assertEqual(dict(fams)['extra'], os.path.join(other, 'extra'))

    def test_registered_roots_dedup_and_shapes(self):
        from brickyard.ui.server import registered_roots
        self.assertEqual(registered_roots({}), [])
        self.assertEqual(registered_roots({'family_roots': os.path.join('a', 'b')}),
                         [os.path.abspath(os.path.join('a', 'b'))])
        self.assertEqual(registered_roots({'console': {'family_roots': ['x']}}), [os.path.abspath('x')])

    def test_home_wins_over_registered_duplicate(self):
        """A registered family whose path or name duplicates the home is not listed twice."""
        from brickyard.ui.server import board_families
        cfg = {'family_roots': [self.fdir]}                  # register the home itself
        names = [n for n, _ in board_families(self.fdir, cfg)]
        self.assertEqual(names.count('fam'), 1)


class ServerTest(ServerBase):
    def test_binds_loopback_by_default(self):
        self.assertEqual(self.srv.server_address[0], '127.0.0.1')

    def test_static_page(self):
        code, html, ctype = self.c.get('/')
        self.assertEqual(code, 200)
        self.assertIn('text/html', ctype)
        self.assertIn('Sessions &amp; processes', html)
        self.assertNotIn('Waiting on you', html)   # R9064: the column is gone; its rows are the Alerts block
        self.assertIn('id="waiting"', html)
        code, js, ctype = self.c.get('/app.js')
        self.assertEqual((code, ctype.split(';')[0]), (200, 'text/javascript'))
        self.assertNotRegex(js + html, r'https?://(?!127\.0\.0\.1)')   # no CDN
        self.assertEqual(self.c.get('/../server.py')[0], 404)

    def test_phone_shell_files(self):
        """R16735: a phone can add the console to its home screen: the page names the manifest, the manifest's icons
        are there, of the size they say, and a browser that has no token yet gets all of it."""
        import struct

        def get(path):      # no token, as bytes
            with urllib.request.urlopen(self.c.base + path) as r:
                return r.read(), r.headers.get('Content-Type')
        html = get('/')[0].decode('utf-8')
        for path in ('/app.webmanifest', '/icon-180.png', '/icon.svg', '/shell.js'):
            self.assertIn(f'"{path}"', html)
        self.assertLess(html.index('/shell.js'), html.index('/app.js'))     # a launch may go to another family first
        data, ctype = get('/app.webmanifest')
        self.assertEqual(ctype.split(';')[0], 'application/manifest+json')
        m = json.loads(data)
        self.assertEqual((m['display'], m['scope']), ('standalone', '/'))
        self.assertEqual({i['purpose'] for i in m['icons']}, {'any', 'maskable'})
        for path, size in [(i['src'], i['sizes']) for i in m['icons']] + [('/icon-180.png', '180x180')]:
            png, ctype = get(path)
            self.assertEqual((ctype, png[:8]), ('image/png', b'\x89PNG\r\n\x1a\n'))
            self.assertEqual('%dx%d' % struct.unpack('>II', png[16:24]), size)
        self.assertEqual(get('/sw.js')[1].split(';')[0], 'text/javascript')     # a worker is refused as another type
        # the narrow layout comes later in app.css than the notch's rules: it must not set the header back under the clock
        import re
        pads = re.findall(r'^ *\.top \{[^}]*?padding(?:-top)?: ([^;}]*)', get('/app.css')[0].decode('utf-8'), re.M)
        self.assertGreater(len(pads), 2)
        self.assertEqual([p for p in pads[1:] if 'safe-area-inset-top' not in p], [])

    def test_app_js_has_no_dangling_identifier(self):
        # R950: R885 removed `urg`'s declaration but left `urg.addEventListener(...)` in addComposer, so
        # + New task threw a ReferenceError. Every name app.js reads a member of must be declared somewhere in
        # the file (or be a browser global); plus a syntax check when node is installed.
        import shutil
        path = os.path.join(SRC, 'brickyard', 'ui', 'static', 'app.js')
        with open(path, encoding='utf-8') as f:
            js = f.read()
        self.assertNotRegex(js, r'\burg\b|\burgent\b')
        ident = r'[A-Za-z_$][\w$]*'
        declared = set(re.findall(r'(?<![.\w$])(%s)\s*(?:=(?!=)|=>|\+\+|--|[-+*/|&]=)' % ident, js))
        declared |= set(re.findall(r'\bfunction\s*\*?\s*(%s)' % ident, js))
        declared |= set(re.findall(r'\b(?:const|let|var|class)\s+(%s)' % ident, js))
        for params in re.findall(r'\(([^()]*)\)\s*(?:=>|\{)', js):                   # (a, b) => / function f(a, b) {
            declared |= set(re.findall(ident, params))
        for names in re.findall(r'\b(?:const|let|var)\s*[\[{]([^=;]*?)[\]}]\s*(?:=|of\b)', js):   # destructuring
            declared |= set(re.findall(ident, names))
        known = {'document', 'window', 'location', 'localStorage', 'sessionStorage', 'navigator', 'history',
                 'console', 'JSON', 'Math', 'Object', 'Array', 'String', 'Number', 'Date', 'Promise', 'CSS',
                 'URL', 'Intl', 'Set', 'Map', 'RegExp', 'Symbol', 'Error', 'this', 'performance', 'crypto',
                 'event', 'arguments', 'globalThis', 'Notification', 'matchMedia', 'Boolean',
                 'Idiomorph'}   # static/idiomorph.js, loaded before app.js (R1220)
        code = re.sub(r'/\*.*?\*/', '', js, flags=re.S)
        code = re.sub(r'(?m)(^|\s)//.*$', '', code)
        kw = {'return', 'await', 'typeof', 'new', 'in', 'of', 'else', 'throw', 'case', 'delete', 'void', 'yield'}
        used = {m.group(2) for m in re.finditer(      # `word name.x` after a non-keyword is prose in a string
            r'(?:\b([A-Za-z]+) +)?(?<![.\w$\'"/#-])(%s)\.(?!(?:json|md|py|js|txt)\b)(?=[A-Za-z_$])' % ident, code)
            if not m.group(1) or m.group(1) in kw}
        self.assertIn('ta', used)
        self.assertEqual(sorted(used - declared - known), [])
        node = shutil.which('node')
        if node:
            r = subprocess.run([node, '--check', path], capture_output=True, text=True)   # R11189: no deadline
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_app_js_has_no_duplicate_top_level_name(self):
        # R14364: R14211 added a 2nd top-level `async function followUp()`; app.js is one classic-script scope,
        # so it silently replaced the Quote-box builder `followUp(t, drawer)` and every finished card showed
        # `[object Promise]`. A top-level function/const/let/class name is declared once.
        path = os.path.join(SRC, 'brickyard', 'ui', 'static', 'app.js')
        with open(path, encoding='utf-8') as f:
            js = f.read()
        names = re.findall(r'(?m)^(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)'
                           r'|^(?:const|let|var|class)\s+([A-Za-z_$][\w$]*)', js)
        names = [a or b for a, b in names]
        self.assertIn('followUp', names)
        dup = sorted({n for n in names if names.count(n) > 1})
        self.assertEqual(dup, [])

    def _state(self, etag=None):
        """-> (status, ETag, parsed body or None) of one GET /api/state, conditional when `etag` is given."""
        req = urllib.request.Request(self.c.base + '/api/state', headers=dict(self.c.owner, **({'If-None-Match': etag} if etag else {})))
        try:
            with urllib.request.urlopen(req) as r:          # R11189: no deadline
                return r.status, r.headers.get('ETag'), json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers.get('ETag'), None

    def test_state_etag_and_304(self):   # R1220: the page's poll costs nothing while the state is the same
        from brickyard.ui import server
        old = server.STATE_MAX_AGE
        self.addCleanup(lambda: setattr(server, 'STATE_MAX_AGE', old))
        server.STATE_MAX_AGE = 3600      # R19808: a loaded machine may take more than the 5 s between two polls
        code, tag, st = self._state()
        self.assertEqual(code, 200)
        self.assertRegex(tag, r'^"[0-9a-f]{40}"$')
        self.assertEqual(next(iter(st)), 'now')
        builds = []
        real = self.srv.families.state
        self.srv.families.state = lambda app, used=None: (builds.append(1), real(app, used))[1]
        self.assertEqual(self._state(tag)[:2], (304, tag))            # same state: no body
        self.assertEqual(self._state(tag)[:2], (304, tag))
        self.assertEqual(builds, [])                                   # ... and no rebuild (files unchanged)
        self.assertEqual(self._state()[0], 200)                        # no etag (forced refresh, curl): rebuilt
        self.assertEqual(builds, [1])
        self.assertEqual(self._state('"stale"')[:2], (200, tag))       # another etag: the full state
        new = self.c.post('/api/submit', {'text': '@scripts a new task'})[1]['id']   # R14211: no busy-board floor:
        # the page reads only when told the files changed, and gets that change at once
        code, tag2, st = self._state(tag)
        self.assertEqual(code, 200)
        self.assertNotEqual(tag2, tag)
        self.assertIn(new, [t['id'] for t in st['tasks']['tasks']])
        n = len(builds)
        self.assertEqual(self._state(tag2)[:2], (304, tag2))
        self.assertEqual(len(builds), n)
        server.STATE_MAX_AGE = 0                                       # past the max age: rebuilt (what no file
        self._state(tag2)                                              # shows: processes, clock-derived fields)
        self.assertEqual(len(builds), n + 1)

    def _timing(self, etag=None):
        req = urllib.request.Request(self.c.base + '/api/state', headers=dict(self.c.owner, **({'If-None-Match': etag} if etag else {})))
        try:
            with urllib.request.urlopen(req) as r:
                return r.headers.get('ETag'), r.headers.get('Server-Timing')
        except urllib.error.HTTPError as e:
            with e:
                return e.headers.get('ETag'), e.headers.get('Server-Timing')

    def test_state_server_timing_names_the_parts(self):   # R15779: where a slow /api/state spends its time
        tag, timing = self._timing()
        parts = dict(p.split(';dur=') for p in timing.split(', '))
        for name in ('snap', 'sessions', 'board', 'families', 'json', 'total',   # this console's parts
                     'svc-snap', 'svc-tasks', 'svc-waiting'):                   # the board service's build
            self.assertIn(name, parts)
            self.assertGreaterEqual(float(parts[name]), 0.0)
        from brickyard.ui import server
        with mock.patch.object(server, 'STATE_MAX_AGE', 3600):         # R19808: however slow the machine is
            self.assertEqual(self._timing(tag)[1], 'cached;dur=0.0')  # answered from the cache: nothing built

    def test_state_has_no_clock_numbers(self):
        # R1236: the state carries timestamps only; "x ago" / "x left" are counted by the page (app.js tick()).
        # A number that moves with the clock (an age, a lease_left) would make every rebuild a new ETag, i.e.
        # a full body and a redraw for a board on which nothing happened.
        from brickyard.ui.server import App
        self.start_scripts()
        a = self.board.post('request', 'scripts', 'user', 'a claimed task')['id']
        self.board.claim(a, 'scripts', 'inst-1')   # R4440: no claim --eta; the card shows the default
        w = self.board.post('request', 'scripts', 'user', 'a waiting task')['id']
        self.board.claim(w, 'scripts', 'inst-2')
        self.board.wait(w, 'inst-2', ['restart:daemon'], 'waits for the restart', deadline_s=3600)
        self.board.post('request', 'female', 'user', 'a ready task')
        t = time.time() + 30
        one, two = (App(self.fdir, runtime=self.rt, now=t + dt).state() for dt in (0, 7))
        self.assertEqual(two.pop('now') - one.pop('now'), 7)
        self.assertEqual(json.dumps(one, sort_keys=True, indent=1).splitlines(),
                         json.dumps(two, sort_keys=True, indent=1).splitlines())
        eta = next(c for c in one['tasks']['tasks'] if c['id'] == a)['claim']['eta']
        self.assertEqual(eta['claim_t'], self.items()[a]['claim_t'])
        tag = self._state()[1]                         # ... so a rebuild of the same board is a 304
        from brickyard.ui import server
        old = server.STATE_MAX_AGE
        self.addCleanup(lambda: setattr(server, 'STATE_MAX_AGE', old))
        server.STATE_MAX_AGE = 0
        time.sleep(0.05)
        self.assertEqual(self._state(tag)[:2], (304, tag))
        js = self.c.get('/app.js')[1]
        self.assertIn("setInterval(() => { if (!document.hidden) tick(); }, 1000);", js)
        self.assertNotIn('Math.floor(S.now / 30)', js)  # no column redraw just because time passed

    def test_state_and_each_endpoint(self):
        code, st, _ = self.c.get('/api/state')
        self.assertEqual(code, 200)
        for k in ('family', 'now', 'tasks', 'waiting', 'sessions', 'workloads', 'attach', 'power'):
            self.assertIn(k, st)
        self.assertEqual(st['family'], 'fam')
        for path, key in (('/api/tasks', 'tasks'), ('/api/waiting', 'items'), ('/api/sessions', 'workloads'),
                          ('/api/workloads', 'targets')):
            code, body, _ = self.c.get(path)
            self.assertEqual(code, 200, path)
            self.assertIn(key, body, path)
        names = [w['name'] for w in self.c.get('/api/workloads')[1]['targets']]
        self.assertEqual(names, ['scripts', 'female', 'analysis', 'upkeep'])
        code, r, _ = self.c.get('/api/route?text=' + urllib.request.quote('@female 今天做支线'))
        self.assertEqual((code, r['workload'], r['how']), (200, 'female', 'prefix'))
        self.assertEqual(self.c.get('/api/nope')[0], 404)

    def test_post_needs_header_and_loopback_host(self):
        code, body, _ = self.c.post('/api/submit', {'text': 'x'}, headers={'X-AB-UI': None})
        self.assertEqual(code, 403)
        # R8369: a non-loopback Host counts as remote: without a member token it is 401
        code, _, _ = self.c.post('/api/submit', {'text': 'x'}, headers={'Host': 'evil.example:80'})
        self.assertEqual(code, 401)
        code, _, _ = self.c.get('/api/state', headers={'Host': 'evil.example'})
        self.assertEqual(code, 401)
        self.assertEqual(self.items(), {})

    def test_refused_post_with_a_body_still_gets_its_reply(self):
        """R1755: a 403 sent with the body unread made Windows reset the connection: the client saw WinError
        10053/10054 instead of the reply. A body far larger than the socket buffer makes that certain."""
        big = {'text': 'x' * (4 << 20)}
        for headers in ({'X-AB-UI': None}, {'Host': 'evil.example:80'}):
            for _ in range(5):
                self.assertIn(self.c.post('/api/submit', big, headers=headers)[0], (401, 403), headers)
        self.assertEqual(self.items(), {})

    def test_submit_routed(self):
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts the scripts need a retry\nsecond line'})
        self.assertEqual(code, 200)
        self.assertEqual((res['to'], res['route']['how']), ('scripts', 'prefix'))
        it = self.items()[res['id']]
        self.assertEqual((it['kind'], it['from'], it['to'], it['wait']), ('request', 'user', 'scripts', True))
        self.assertEqual(it['title'], 'the scripts need a retry')
        self.assertEqual(it['body'], 'the scripts need a retry\nsecond line')
        ev = [e for e in self.board.events() if e.get('id') == res['id']][0]
        self.assertEqual(ev['instance'], 'ui')
        card = self.c.get('/api/tasks')[1]['tasks'][0]
        self.assertEqual((card['id'], card['state'], card['route']['how']), (res['id'], 'open', 'prefix'))

    def test_submit_override_and_type(self):
        # R885: an old page's `urgent` in the body is ignored (no such flag any more)
        code, res, _ = self.c.post('/api/submit', {'text': '#fix whatever', 'to': 'female', 'urgent': True})
        it = self.items()[res['id']]
        self.assertEqual((it['to'], it.get('urgent'), it['type'], it['title']), ('female', None, 'fix', 'whatever'))
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'me'})[0], 400)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'ghost'})[0], 400)
        self.assertEqual(self.c.post('/api/submit', {'text': '  '})[0], 400)

    def test_submit_intent_is_ignored(self):   # R4035: the field is gone; an old page's `intent` is dropped
        code, res, _ = self.c.post('/api/submit', {'text': 'the scripts need a retry', 'intent': 'discuss'})
        self.assertEqual(code, 200)
        self.assertNotIn('intent', res)
        self.assertNotIn('intent', self.items()[res['id']])
        self.assertNotIn('intent', self.c.get('/api/tasks')[1]['tasks'][0])

    def test_submit_and_quote_modify(self):   # R3556: the task's `modify` is the page's own choice, never inherited
        code, res, _ = self.c.post('/api/submit', {'text': 'the scripts need a retry', 'modify': False})
        self.assertEqual((code, res['modify']), (200, False))
        self.assertIs(self.items()[res['id']]['modify'], False)
        self.assertIs(self.c.get('/api/tasks')[1]['tasks'][0]['modify'], False)
        _, yes, _ = self.c.post('/api/submit', {'text': 'the scripts again', 'modify': True})
        self.assertIs(self.items()[yes['id']]['modify'], True)
        _, old, _ = self.c.post('/api/submit', {'text': 'the scripts, old page'})
        self.assertIsNone(self.items()[old['id']]['modify'])           # not stated: as before the field
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'modify': 'yes'})[0], 400)
        self.board.claim(yes['id'], yes['to'], 's1')
        self.board.done(yes['id'], 's1', 'ok')
        q = self.c.post('/api/quote', {'id': yes['id'], 'text': 'go on', 'modify': False})[1]
        self.assertIs(self.items()[q['id']]['modify'], False)

    def test_empty_quote_with_allow_changes_authorizes_the_proposal(self):   # R3663: no Authorize button
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts add a retry', 'modify': False})
        self.board.claim(res['id'], res['to'], 's1')
        self.board.done(res['id'], 's1', 'plan: add a retry to run.py')
        self.assertEqual(self.c.post('/api/quote', {'id': res['id'], 'text': ' ', 'modify': False})[0], 400)
        code, g, _ = self.c.post('/api/quote', {'id': res['id'], 'text': '', 'modify': True})
        self.assertEqual(code, 200, g)
        new = self.items()[g['id']]
        self.assertEqual((new['modify'], new['to'], new['refs'], new['from']), (True, res['to'], [res['id']], 'user'))
        self.assertTrue(new['body'].startswith('Authorized: make the change proposed'))
        from brickyard.itemview import item_lines   # R4233: the proposal reaches the instance at claim
        self.assertIn('plan: add a retry to run.py', '\n'.join(item_lines(new, self.items())))

    def test_empty_quote_with_plan_goes_with_the_recommendation(self):   # R16196-1; Default still refused (R16208)
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts which retry?', 'modify': 'discuss'})
        self.board.claim(res['id'], res['to'], 's1')
        self.board.done(res['id'], 's1', 'options A/B, recommend A')
        self.assertEqual(self.c.post('/api/quote', {'id': res['id'], 'text': '', 'modify': None})[0], 400)
        code, g, _ = self.c.post('/api/quote', {'id': res['id'], 'text': '  ', 'modify': 'discuss'})
        self.assertEqual(code, 200, g)
        new = self.items()[g['id']]
        self.assertEqual((new['modify'], new.get('discuss'), new['refs']), (False, True, [res['id']]))
        self.assertTrue(new['body'].startswith('Go with your recommendation'), new['body'])
        js = self.c.get('/app.js')[1]
        self.assertIn("modify === true || modify === 'discuss'", js)

    def test_images_only_submit_and_quote(self):   # R7440: an image with no words is enough for both
        import base64
        png = 'data:image/png;base64,' + base64.b64encode(b'img').decode()
        code, res, _ = self.c.post('/api/submit', {'text': '', 'to': 'scripts', 'images': [{'data': png}]})
        self.assertEqual(code, 200, res)
        it = self.items()[res['id']]
        self.assertTrue(it['title'].startswith('See the attached image'), it['title'])
        self.assertIn('Attached images', it['body'])
        self.assertEqual(self.c.post('/api/submit', {'text': ' ', 'to': 'scripts'})[0], 400)
        self.board.claim(res['id'], res['to'], 's1')
        self.board.done(res['id'], 's1', 'ok')
        code, q, _ = self.c.post('/api/quote', {'id': res['id'], 'text': '', 'modify': False,
                                                'images': [{'data': png}]})
        self.assertEqual(code, 200, q)
        new = self.items()[q['id']]
        self.assertTrue(new['body'].startswith('See the attached image'), new['body'])
        self.assertIn('Attached images', new['body'])
        self.assertIs(new['modify'], False)
        self.assertEqual(self.c.post('/api/grant', {'id': res['id']})[0], 404)   # the endpoint is gone

    def _asked(self, text='may I change run.py?'):
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts add a retry', 'modify': False})
        self.board.claim(res['id'], res['to'], 's1')
        q = self.board.post('request', 'user', res['to'], text, refs=[res['id']], instance='s1',
                            options=[{'key': 'A', 'label': 'change run.py', 'desc': ''},
                                     {'key': 'B', 'label': 'leave it', 'desc': ''}])
        self.board.wait(res['id'], 's1', ['user'], 'asked')
        return res, q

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

    def test_typed_answer_with_allow_changes_authorizes(self):   # R7096 A: typed words count once the box is ticked
        res, q = self._asked()
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'text': 'only change run.py, not the wrapper',
                                                 'modify': True})
        self.assertEqual(code, 200, a)
        self.assertIs(self.items()[res['id']]['modify'], True)

    def test_typed_reply_without_allow_changes_does_not_authorize(self):   # R7096 A
        res, q = self._asked()
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'text': 'why run.py and not the wrapper?',
                                                 'modify': False})
        self.assertEqual(code, 200, a)
        self.assertIs(self.items()[res['id']]['modify'], False)
        self.assertEqual(self.c.post('/api/answer', {'id': self._asked()[1]['id'], 'option': 'A',
                                                     'modify': 'yes'})[0], 400)

    def test_submit_and_quote_discuss_only(self):   # R7652: modify "discuss" -> modify False + discuss
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts talk about the retry', 'modify': 'discuss'})
        self.assertEqual(code, 200, res)
        it = self.items()[res['id']]
        self.assertEqual((it['modify'], it.get('discuss')), (False, True))
        self.board.claim(res['id'], res['to'], 's1')
        self.board.done(res['id'], 's1', 'here is what I think')
        code, q, _ = self.c.post('/api/quote', {'id': res['id'], 'text': 'say more', 'modify': 'discuss'})
        self.assertEqual(code, 200, q)
        new = self.items()[q['id']]
        self.assertEqual((new['modify'], new.get('discuss')), (False, True))
        code, q2, _ = self.c.post('/api/quote', {'id': res['id'], 'text': 'now do it', 'modify': True})
        self.assertEqual(code, 200, q2)
        new = self.items()[q2['id']]
        self.assertEqual((new['modify'], new.get('discuss')), (True, None))
        self.assertEqual(self.c.post('/api/submit', {'text': '@scripts x', 'modify': 'maybe'})[0], 400)

    def test_allow_changes_on_a_discuss_only_question_authorizes_nothing(self):   # R7652
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts talk about the retry', 'modify': 'discuss'})
        self.board.claim(res['id'], res['to'], 's1')
        q = self.board.post('request', 'user', res['to'], 'A or B?', refs=[res['id']], instance='s1',
                            options=[{'key': 'A', 'label': 'a', 'desc': ''}, {'key': 'B', 'label': 'b', 'desc': ''}])
        self.board.wait(res['id'], 's1', ['user'], 'asked')
        self.assertTrue(self.items()[q['id']].get('discuss'))
        self.assertIsNone(self.items()[q['id']].get('modify'))
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'A', 'modify': True})
        self.assertEqual(code, 200, a)
        items = self.items()
        self.assertEqual(items[q['id']]['state'], 'done')
        self.assertNotIn('allow', items[q['id']])
        self.assertIs(items[res['id']]['modify'], False)
        self.assertNotIn('granted', items[res['id']])

    def test_question_that_needs_changes_is_marked(self):   # R14079
        def asked(modify, plain=False):
            mode = 'discuss' if modify == 'discuss' else modify
            _, res, _ = self.c.post('/api/submit', {'text': '@scripts add a retry', 'modify': mode})
            inst = f's-{res["id"]}'
            self.board.claim(res['id'], res['to'], inst)
            q = self.board.post('request', 'user', res['to'], 'change run.py or the wrapper?', refs=[res['id']],
                                instance=inst, needs_changes=not plain,
                                options=[{'key': 'A', 'label': 'run.py', 'desc': ''}])
            box = next(x for c in self.c.get('/api/tasks')[1]['tasks'] for x in c['questions'] if x['id'] == q['id'])
            return self.items()[q['id']].get('needs_changes'), box['needs_changes']
        self.assertEqual(asked(False), (True, True))                 # unauthorized asker: the box asks for the tick
        self.assertEqual(asked(False, plain=True), (None, False))    # not stated: an ordinary question
        self.assertEqual(asked(True), (None, False))                 # already authorized: nothing to tick
        self.assertEqual(asked('discuss'), (None, False))            # a Plan card's answer authorizes nothing

    def test_itemview_shows_modify_discuss(self):   # R7652
        from brickyard.itemview import item_lines
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts talk it over', 'modify': 'discuss'})
        lines = '\n'.join(item_lines(self.items()[res['id']]))
        self.assertIn('modify: discuss (', lines)
        self.assertNotIn('modify: no', lines)

    def test_allow_on_a_follow_up_question_authorizes_the_original_task(self):   # R3714: R3687 -> R3679 -> R3676
        res, q = self._asked()
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'text': 'why run.py?'})   # typed, unticked: not yet
        self.assertEqual(code, 200, a)
        q2 = self.board.post('request', 'user', res['to'], 'because; pick one', refs=[q['id']], instance='s1',
                             options=[{'key': 'A', 'label': 'change run.py', 'desc': ''}])
        code, a, _ = self.c.post('/api/answer', {'id': q2['id'], 'option': 'A', 'modify': True})
        self.assertEqual(code, 200, a)
        items = self.items()
        self.assertIs(items[res['id']]['modify'], True)
        self.assertEqual(items[res['id']]['granted']['via'], q2['id'])

    def test_allow_on_a_question_posted_with_parent_authorizes_that_task(self):   # R3877 (R3855 had only --parent)
        _, res, _ = self.c.post('/api/submit', {'text': '@scripts add a retry', 'modify': False})
        self.board.claim(res['id'], res['to'], 's1')
        q = self.board.post('request', 'user', res['to'], 'may I?', parent=res['id'], instance='s1',
                            options=[{'key': 'A', 'label': 'change run.py', 'desc': ''}])
        self.board.wait(res['id'], 's1', ['children'], 'asked')
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'A', 'modify': True})
        self.assertEqual(code, 200, a)
        self.assertIs(self.items()[res['id']]['modify'], True)

    def test_one_allowed_answer_authorizes_even_with_another_question_open(self):   # R7096 A: no round rule
        res, q = self._asked()
        self.board.post('request', 'user', res['to'], 'and may I change cli.py?', refs=[res['id']], instance='s1',
                        options=[{'key': 'A', 'label': 'yes', 'desc': ''}, {'key': 'B', 'label': 'no', 'desc': ''}])
        code, a, _ = self.c.post('/api/answer', {'id': q['id'], 'option': 'A', 'modify': True})
        self.assertEqual(code, 200, a)
        self.assertIs(self.items()[res['id']]['modify'], True)

    def test_page_has_the_modify_switch_and_no_authorize_button(self):   # R3576 / R3663: the page side of R3556
        js, html = self.c.get('/app.js')[1], self.c.get('/')[1]
        # R7652: a three-way select (Default / Plan / Allow changes) replaced the checkbox; R8385: "Discuss only"
        # is named Plan, and a Quote of a Plan card starts on Plan. R14492: New task and Quote share composerBox
        # (its html: test_md_render ComposerBoxTests), so the select is drawn by modifySelect for both.
        self.assertIn("modifySelect(`data-k=\"${k}-mod\"`, o.modify || '')", js)
        self.assertIn("modify: t.discuss ? 'discuss' : ''", js)
        self.assertNotIn('Discuss only', html)
        for opt in ("o('', 'Default')", "o('discuss', 'Plan')", "o('allow', 'Allow changes')"):
            self.assertIn(opt, js)
        self.assertNotIn('<input type="checkbox" class="modify">', html)
        self.assertNotIn('class="intent"', html)                       # the four-way dropdown is gone
        self.assertNotIn('select.intent', js)
        self.assertIn("const modify = modifyValue($('select.modify', box).value);", js)   # true / false / 'discuss'
        self.assertIn("function modifyValue(v) { return v === 'allow' ? true : v === 'discuss' ? 'discuss' : false; }",
                      js)
        self.assertIn("modify: c.modify === true ? 'allow' : (c.modify || '')", js)   # Default unless the draft set it
        self.assertIn("if (am) { answerModify[am.dataset.amod] = am.checked; return; }", js)   # R7096: the answer's
        self.assertIn("{ id: d.pick, option: d.key, modify,", js)     # a pick sends the switch with it
        self.assertIn("{ id: d.answer, text, modify,", js)             # so does a typed answer
        for gone in ('grantButton', '/api/grant', 'Authorize changes', 'd.grant'):
            self.assertNotIn(gone, js)
        # an empty Quote goes when Allow changes is on (R3663) or Plan (R16196-1)
        self.assertIn("if (!text.trim() && !images.length && !(quote && (modify === true || modify === 'discuss'))) {", js)

    def test_submit_records_trigger(self):   # R2717: what in the page sent it is kept on the post / done event
        from brickyard.itemview import item_lines
        tr = {'how': 'enter', 'isTrusted': True, 'repeat': False, 'ms_since_compositionend': 37,
              'composer_age_ms': 5000, 'visibility': 'visible', 'junk': {'x': 1}, 'text_len': 8}
        code, res, _ = self.c.post('/api/submit', {'text': 'the scripts need a retry', 'trigger': tr})
        self.assertEqual(code, 200)
        ev = [e for e in self.board.events() if e.get('id') == res['id'] and e['op'] == 'post'][0]
        self.assertEqual(ev['trigger'], {k: v for k, v in tr.items() if k != 'junk'})   # unknown keys dropped
        it = self.items()[res['id']]
        self.assertIn('trigger: enter isTrusted=True repeat=False ms_since_compositionend=37', '\n'.join(item_lines(it)))
        self.assertEqual(self.c.get('/api/tasks')[1]['tasks'][0]['trigger']['how'], 'enter')
        # no trigger (an old page) or a bad one: posted as before, no field
        _, r2, _ = self.c.post('/api/submit', {'text': 'the scripts again', 'trigger': 'click'})
        self.assertNotIn('trigger', [e for e in self.board.events() if e.get('id') == r2['id']][0])
        # an answer keeps it on its done event
        q = self.board.post('request', 'user', 'female', 'which first?')
        self.c.post('/api/answer', {'id': q['id'], 'text': 'mine', 'trigger': {'how': 'click', 'detail': 1}})
        self.assertEqual(self.items()[q['id']]['done_trigger'], {'how': 'click', 'detail': 1})

    def test_submit_model(self):   # R883: the model picked under the New task box is stored on the item and the card
        from brickyard.adapters import account_models
        m = account_models(None)[0]
        self.assertIn(m, self.c.get('/api/state')[1]['sessions']['daemon']['models'])
        code, res, _ = self.c.post('/api/submit', {'text': 'the scripts need a retry', 'model': m})
        self.assertEqual((code, res['model']), (200, m))
        self.assertEqual(self.items()[res['id']]['model'], m)
        self.assertEqual(self.c.get('/api/tasks')[1]['tasks'][0]['model'], m)
        _, res2, _ = self.c.post('/api/submit', {'text': 'the scripts again', 'model': ''})
        self.assertIsNone(self.items()[res2['id']]['model'])           # '' = the default
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'model': 'no-such-model'})[0], 400)
        self.board.claim(res['id'], res['to'], 's1')
        self.board.done(res['id'], 's1', 'ok')
        q = self.c.post('/api/quote', {'id': res['id'], 'text': 'go on'})[1]
        self.assertIsNone(self.items()[q['id']]['model'])              # a Quote sends its own pick, not the quoted one's
        q2 = self.c.post('/api/quote', {'id': res['id'], 'text': 'go on again', 'model': m})[1]
        self.assertEqual(self.items()[q2['id']]['model'], m)
        js = self.c.get('/app.js')[1]
        self.assertIn('<select class="model small" data-k="${k}-model"', js)   # composerBox's option row (R14492); R8141: same look as Changes
        self.assertIn("model = $('select.model', box).value || null", js)       # either box sends its select

    def test_submit_effort(self):   # R4221: the effort picked next to the model; one it can't take = the default
        d = self.c.get('/api/state')[1]['sessions']['daemon']
        self.assertEqual(d['effort_default'], 'medium')
        self.assertIn('xhigh', d['efforts']['*'])
        code, res, _ = self.c.post('/api/submit', {'text': 'the scripts need a retry', 'effort': 'high'})
        self.assertEqual((code, res['effort']), (200, 'high'))
        self.assertEqual(self.items()[res['id']]['effort'], 'high')
        self.assertEqual(self.c.get('/api/tasks')[1]['tasks'][0]['effort'], 'high')
        code, r2, _ = self.c.post('/api/submit', {'text': 'the scripts again', 'effort': 'turbo'})
        self.assertEqual(code, 200)                                    # not an error: falls back
        self.assertIsNone(self.items()[r2['id']]['effort'])            # None = the default (medium)
        self.board.claim(res['id'], res['to'], 's1')
        self.board.ran(res['id'], 's1', 'm-big', 'high')               # R14213: what it ran on, on its card
        self.board.done(res['id'], 's1', 'ok')
        t = next(x for x in self.c.get('/api/tasks')[1]['tasks'] if x['id'] == res['id'])
        self.assertEqual(t['runs'], [{'instance': 's1', 'model': 'm-big', 'effort': 'high'}])
        q = self.c.post('/api/quote', {'id': res['id'], 'text': 'go on'})[1]
        self.assertIsNone(self.items()[q['id']]['effort'])             # the Quote box's own pick only
        q2 = self.c.post('/api/quote', {'id': res['id'], 'text': 'go on again', 'effort': 'low'})[1]
        self.assertEqual(self.items()[q2['id']]['effort'], 'low')
        js, html = self.c.get('/app.js')[1], self.c.get('/')[1]
        self.assertIn('span class="effort-pick small"', js)          # R14186-1: a slider, not a select (composerBox, R14492)
        self.assertNotIn('select class="effort', html + js)
        # R8141: each starts on Default ('') and goes back to it after a send; no remembered pick
        self.assertIn('<option value="">Default (${d.model ? esc(d.model) : \'CLI\'})</option>', js)
        self.assertIn('`Default${dflt ? ` (${dflt})` : \'\'}`', js)
        self.assertIn("const eff = $('input.effort', box); if (eff) eff.value = '';", js)   # clearBox
        self.assertIn("const mdl = $('select.model', box); mdl.value = ''; refillEffort(mdl);", js)
        for gone in ("store('model'", "store('effort'"):
            self.assertNotIn(gone, js)
        self.assertIn("effort = eff && eff.value || null", js)         # either box sends its effort (sendBox, R14492)
        self.assertNotIn('Quote → new task', js)                       # the button just says Quote
        self.assertNotIn('model-select', js)                           # gone from the settings drawer's Account
        self.assertIn('worktrees-add', js)                             # Worktrees: a blank row only on Add

    def test_submit_with_images(self):   # R2820: attached images are saved as files, body references their paths
        import base64
        png = 'data:image/png;base64,' + base64.b64encode(b'not-really-a-png-but-valid-b64').decode()
        code, res, _ = self.c.post('/api/submit', {'text': 'look at this', 'to': 'scripts',
                                                   'images': [{'name': 'shot.png', 'data': png}]})
        self.assertEqual(code, 200)
        att = os.path.join(self.fdir, '_runtime', 'attachments')   # R15289: a local file, not under _board/
        self.assertFalse(os.path.exists(os.path.join(self.fdir, '_board', 'attachments')))
        files = sorted(os.listdir(att))
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].endswith('.png'))
        with open(os.path.join(att, files[0]), 'rb') as fh:
            self.assertEqual(fh.read(), b'not-really-a-png-but-valid-b64')
        body = self.items()[res['id']]['body']
        self.assertIn('Attached images', body)
        self.assertIn(files[0], body)
        self.assertIn(os.path.abspath(att), body)
        # images-only (R7440: empty text -> the section images-only of actions.prompts.md): still posts
        code2, res2, _ = self.c.post('/api/submit', {'text': '', 'to': 'scripts',
                                                     'images': [{'data': png}]})
        self.assertEqual(code2, 200)
        self.assertIn('Attached images', self.items()[res2['id']]['body'])

    def test_submit_bad_images_rejected(self):   # R2820: validation before any board write
        before = len(self.items())
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'scripts',
                                                     'images': [{'data': 'data:image/tiff;base64,AAAA'}]})[0], 400)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'scripts',
                                                     'images': [{'data': 'not-a-data-url'}]})[0], 400)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'scripts',
                                                     'images': [{'data': 'data:image/png;base64,@@bad@@'}]})[0], 400)
        self.assertEqual(self.c.post('/api/submit', {'text': 'x', 'to': 'scripts', 'images': 'nope'})[0], 400)
        self.assertEqual(len(self.items()), before)   # nothing posted on a bad attachment

    def test_submit_two_questions_is_an_ordinary_task(self):   # R2007: no type=triage any more (was R370)
        code, res, _ = self.c.post('/api/submit', {'text': '@scripts 的重试为什么没生效？日志在哪里看？'})
        self.assertEqual((code, res['to'], res['route']['type']), (200, 'scripts', None))
        self.assertNotIn('triage', res['route'])
        self.assertIsNone(self.items()[res['id']].get('type'))

    def test_unrouted_then_route(self):
        code, res, _ = self.c.post('/api/submit', {'text': 'what changed last week?'})
        self.assertEqual(res['to'], 'user')
        old = res['id']
        w = self.c.get('/api/waiting')[1]['items']
        self.assertFalse([x for x in w if x['type'] == 'unrouted'])   # R9064: only in Tasks' Needs you
        card = self.c.get('/api/tasks')[1]['tasks'][0]
        self.assertTrue(card['unrouted'])
        self.assertEqual(card['route']['candidates'], ['scripts', 'female', 'analysis', 'upkeep'])
        code, r, _ = self.c.post('/api/route', {'id': old, 'to': 'upkeep'})
        self.assertEqual(code, 200)
        items = self.items()
        self.assertEqual(items[old]['state'], 'cancelled')
        new = items[r['id']]
        self.assertEqual((new['to'], new['from'], new['refs'], new['wait']), ('upkeep', 'user', [old], True))
        cards = self.c.get('/api/tasks')[1]['tasks']
        self.assertEqual([c['id'] for c in cards], [r['id']])          # the old card folds into the new one
        self.assertEqual(cards[0]['route']['how'], 'chosen')
        self.assertEqual(self.c.post('/api/route', {'id': old, 'to': 'scripts'})[0], 409)   # already routed (CAS)
        self.assertFalse([x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'unrouted'])

    def test_question_bounced_back_and_answered(self):
        res = self.c.post('/api/submit', {'text': '@female do the side quest'})[1]
        tid = res['id']
        self.board.claim(tid, 'female', 'f1')
        self.board.post('report', 'user', 'female', f'{tid}: halfway', 'two of four done', refs=[tid], instance='f1')
        q = self.board.post('request', 'user', 'female', 'merchant or mine first?', 'merchant has a deadline',
                            refs=[tid], instance='f1', wait=True)
        card = self.c.get('/api/tasks')[1]['tasks'][0]
        self.assertEqual(card['claim']['instance'], 'f1')
        self.assertEqual([n['title'] for n in card['notes']], [f'{tid}: halfway'])
        self.assertEqual([x['id'] for x in card['questions']], [q['id']])
        self.assertEqual(card['open_questions'], 1)
        wq = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'question']
        self.assertEqual(wq, [])   # R9064: the task card hosts it, so the Alerts block does not list it again
        code, _, _ = self.c.post('/api/answer', {'id': q['id'], 'text': 'mine first'})
        self.assertEqual(code, 200)
        it = self.items()[q['id']]
        self.assertEqual((it['state'], it['result'], it['by']), ('done', 'mine first', 'user'))
        lines, stats = compute(self.board, 'female', 'f1', advance=False)
        self.assertIn(q['id'], stats['reply_ids'])                  # the asker sees the answer in its inbox
        self.assertEqual(self.c.post('/api/answer', {'id': q['id'], 'text': 'again'})[0], 409)
        self.assertEqual(self.c.post('/api/answer', {'id': tid, 'text': 'x'})[0], 400)   # not addressed to the user
        self.assertEqual(self.c.get('/api/tasks')[1]['tasks'][0]['questions'][0]['answer'], 'mine first')

    def test_question_cancelled_by_asker_has_no_answer(self):   # R5473: a cancel's reason is not your answer
        tid = self.c.post('/api/submit', {'text': '@female do the side quest'})[1]['id']
        self.board.claim(tid, 'female', 'f1')
        q = self.board.post('request', 'user', 'female', 'A or B?', 'x', refs=[tid], instance='f1', parent=tid)
        self.board.cancel(q['id'], 'f1', reason='bundled; reposting as two cards')
        card = self.c.get('/api/tasks')[1]['tasks'][0]
        got = card['questions'][0]
        self.assertIsNone(got['answer'])
        self.assertEqual(got['cancelled']['by'], 'female')
        self.assertEqual(got['cancelled']['reason'], 'bundled; reposting as two cards')
        self.assertEqual([c['cancelled_by'] for c in card['children']], ['female'])

    def test_cancel_task(self):
        tid = self.c.post('/api/submit', {'text': '@scripts x'})[1]['id']
        self.assertEqual(self.c.post('/api/cancel', {'id': tid})[0], 200)
        self.assertEqual(self.items()[tid]['state'], 'cancelled')
        other = self.board.post('request', 'scripts', 'female', 'not yours')
        self.assertEqual(self.c.post('/api/cancel', {'id': other['id']})[0], 400)

    def test_decide_proposal(self):
        self.board.post('request', 'upkeep', 'female', 'fix the docs')
        reconcile(self.fdir)
        w = self.c.get('/api/waiting')[1]['items']
        props = [x for x in w if x['type'] == 'proposal']
        self.assertIn('start:upkeep', [p['id'] for p in props])
        code, res, _ = self.c.post('/api/decide', {'id': 'start:upkeep', 'decision': 'approve', 'note': 'go'})
        self.assertEqual((code, res['decision']), (200, 'approve'))
        last = read_jsonl(os.path.join(self.fdir, '_board', 'decisions.jsonl'))[-1]
        self.assertEqual((last['id'], last['decision'], last['by'], last['note']), ('start:upkeep', 'approve', 'user', 'go'))
        doc = read_json(os.path.join(self.fdir, '_board', 'proposals.json'))
        self.assertEqual([p['state'] for p in doc['proposals'] if p['id'] == 'start:upkeep'], ['approved'])
        self.assertNotIn('start:upkeep', [x['id'] for x in self.c.get('/api/waiting')[1]['items']])
        self.assertEqual(self.c.post('/api/decide', {'id': 'nope:x', 'decision': 'approve'})[0], 404)
        self.assertEqual(self.c.post('/api/decide', {'id': 'start:upkeep', 'decision': 'maybe'})[0], 400)

    def test_ticking_daemon_shows_only_held_proposals(self):
        """R709: with the daemon ticking, an open proposal it has not held (it approves in-policy ones at that
        same tick) is not a request; one it held is; one decided in decisions.jsonl is gone at once."""
        import time
        self.board.post('request', 'upkeep', 'female', 'fix the docs')
        reconcile(self.fdir)
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time()
        reg.save()
        from brickyard.lock import FileLock   # R10370-1: ticking = a process holds run.lock
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=float('inf')):   # R11189: no deadline
            waiting = lambda: [x['id'] for x in self.c.get('/api/waiting')[1]['items']
                               if x['type'] in ('proposal', 'held')]
            self.assertNotIn('start:upkeep', waiting())
            reg = Registry(self.fdir)
            reg.set_held('start:upkeep', 'over_cap: 3 live + 1 > max_total 3', 'start `upkeep`', time.time())
            reg.save()
            self.assertIn('start:upkeep', waiting())
            decide(self.fdir, 'start:upkeep', 'approve', by='policy', refresh=False)   # proposals.json still says open
            self.assertNotIn('start:upkeep', waiting())

    def test_decide_held_daemon_action(self):
        reg = Registry(self.fdir)
        reg.set_held('wake:scripts', 'spend_over_budget: $10 spent today', 'wake `scripts`: new request R1', 100.0)
        reg.save()
        w = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'held']
        self.assertEqual([(x['id'], x['actions']) for x in w], [('wake:scripts', ['approve', 'reject'])])
        code, _, _ = self.c.post('/api/decide', {'id': 'wake:scripts', 'decision': 'reject'})
        self.assertEqual(code, 200)
        last = read_jsonl(os.path.join(self.fdir, '_board', 'decisions.jsonl'))[-1]
        self.assertEqual((last['id'], last['decision'], last['by']), ('wake:scripts', 'reject', 'user'))
        w = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'held']
        self.assertEqual(w, [])   # R440: a reject leaves Waiting on you at once, not at the daemon's next tick

    def test_reconcile_endpoint_and_stale_hint(self):
        self.board.post('request', 'upkeep', 'female', 'fix the docs')
        alerts = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'alert']
        self.assertIn('reconcile', [a['id'] for a in alerts])          # live view has a proposal not yet recorded
        code, res, _ = self.c.post('/api/reconcile')
        self.assertEqual(code, 200)
        self.assertGreaterEqual(res['open'], 1)
        self.assertTrue(os.path.isfile(os.path.join(self.fdir, 'dashboard.md')))

    def test_budget_alert(self):
        reg = Registry(self.fdir)
        import time
        reg.add_spend('x', 1, 12.0, time.time())
        reg.save()
        alerts = [x for x in self.c.get('/api/waiting')[1]['items'] if x['type'] == 'alert']
        self.assertIn(('budget', 'error'), [(a['id'], a['level']) for a in alerts])

    def test_sessions_registry_status_and_pids(self):
        inst = self.start_scripts()
        tid = self.c.post('/api/submit', {'text': '@scripts x'})[1]['id']
        self.board.claim(tid, 'scripts', inst)
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        for name, pid in (('alive', os.getpid()), ('dead', dead.pid)):
            st = write_status(self.fdir, 'mirror', name, 'running')
            st['pid'] = pid
            with open(os.path.join(self.fdir, '_status', 'mirror', name + '.json'), 'w', encoding='utf-8') as fh:
                json.dump(st, fh)
        s = self.c.get('/api/sessions')[1]
        wl = {w['name']: w for w in s['workloads']}
        self.assertNotIn('me', wl)                                    # people are not sessions
        i = [x for x in wl['scripts']['instances'] if x['id'] == inst][0]
        self.assertEqual((i['source'], i['state'], i['claims'], i['usd_today'], i['context_pct']),
                         ('daemon', 'active', sorted([self.held[inst], tid]), 0.25, 30.0))
        self.assertTrue(i['attachable'])
        mirror = {x['id']: [(p['how'], p['alive']) for p in x['processes']] for x in wl['mirror']['instances']}
        self.assertEqual(mirror['alive'][0], ('status', True))
        self.assertEqual(mirror['dead'], [('status', False)])
        self.assertIsNotNone(s['daemon']['last_tick'])
        self.assertAlmostEqual(s['daemon']['spent_today'], 0.5)
        self.assertEqual(s['daemon']['console']['pid'], os.getpid())
        self.assertNotIn('processes', s)                               # no flat process list any more
        self.assertEqual([a['text'] for a in i['actions']][:1], ['turn 1 ended'])
        self.assertIn(tid, [c['id'] for c in s['queue']['claims']])
        card = self.c.get('/api/tasks')[1]['tasks'][0]
        self.assertEqual(card['claim']['instance_name'], 'fam/scripts#1')

    def test_queue_splits_waiting_claims_from_working(self):
        """R767: an item in `ab wait` is not shown as a claim with instance/lease, and is counted as waiting."""
        inst = self.start_scripts()
        a = self.c.post('/api/submit', {'text': '@scripts work'})[1]['id']
        b = self.c.post('/api/submit', {'text': '@scripts parked'})[1]['id']
        self.board.claim(a, 'scripts', inst)
        self.board.claim(b, 'scripts', inst)
        self.board.wait(b, inst, ['restart:daemon'], 'done; 怎么验证: x')
        held = sorted(self.held.values())     # the start items each instance holds (start_scripts)
        q = self.c.get('/api/sessions')[1]['queue']
        self.assertEqual([c['id'] for c in q['claims']], held + [a])
        c = self.c.post('/api/submit', {'text': '@scripts nobody took this'})[1]['id']
        s = self.c.get('/api/sessions')[1]
        q = s['queue']
        # R2665: queue is the counts and the working claims; parked and ready cards are Monitors rows
        self.assertEqual(set(q), {'counts', 'claims', 'expired', 'unread_decisions'})
        rows = {m['card']['id']: m for m in s['monitors'] if m['card']}
        self.assertEqual((rows[b]['waits_for'], rows[b]['status']), ('daemon restart', 'paused'))
        self.assertEqual((rows[c]['kind'], rows[c]['waits_for'], rows[c]['status']),
                         ('ready', 'a session to claim it', 'ready, unclaimed · → scripts'))
        self.assertIn('why', rows[c]['qline'])                 # the queue line is the row's progress
        self.assertNotIn(a, rows)                              # a card being worked on waits for nothing
        self.assertEqual((q['counts'].get('working'), q['counts'].get('waiting')), (len(held) + 1, 1))
        self.assertNotIn('claimed', q['counts'])
        card = [t for t in self.c.get('/api/tasks')[1]['tasks'] if t['id'] == b][0]
        self.assertEqual(card['waiting']['pending'][0]['why'], 'restart on the next tick')

    def test_restart_when_says_when(self):
        """R818: a restart wait says when: the hold's eta/latest once merged, 'timer starts after merge' before."""
        import time
        import types
        snap = types.SimpleNamespace(now=9100.0, fdir=os.devnull, _restart=None, reg=types.SimpleNamespace(
            instances={}, data={'restart_hold': {'console': {'why': 'quiet', 'changed_t': 9050, 'quiet': 180.0,
                                                             'eta': 9230, 'latest': 10800}}}))
        it = {'id': 'R1', 'waiting': {'pending': ['restart:console']}}
        when = views.restart_when(snap, it, 'console')
        self.assertIn(f'auto-restart at {time.strftime("%H:%M", time.localtime(9230))}', when)
        self.assertIn(f'{time.strftime("%H:%M", time.localtime(10800))} at the latest', when)
        self.assertEqual(views.restart_when(snap, it, 'daemon'), 'restart on the next tick')
        snap.wait_missing = lambda key: {'R1': ['abc1234']} if key == 'unmerged' else {}
        it['waiting']['commit'] = 'abc1234'
        self.assertEqual(views.restart_when(snap, it, 'console'), 'timer starts after merge')
        self.assertIn('queued to merge, timer starts after merge', views.wait_short(snap, it))

    def test_restart_wait_shows_merge_stage(self):
        """R13204 (R13151-1): a card waiting on restart:console whose branch is not on master says which merge step
        it is at -- queued, merging, failed and which card repairs it -- and only says 'console restart' once
        merged. Replays R13079: merge failed while it waited, repair card R13105 (board seq 13107)."""
        import types
        from brickyard.board_waits import card_waits, waits_for
        snap = types.SimpleNamespace(now=9100.0, fdir=os.devnull, _restart=None,
                                     reg=types.SimpleNamespace(instances={'i1': {}}, data={}))
        snap.wait_missing = lambda key: {'R1': ['abc1234']} if key == 'unmerged' else {}
        snap.actions = lambda: []
        snap.events = []
        it = {'id': 'R1', 'state': 'claimed', 'instance': 'i1', 'title': 't', 'seq': 1,
              'merge': {'branch': 'brickyard/b11aa02d', 'state': 'failed', 'fix': 'R13105'},
              'waiting': {'on': ['restart:console'], 'pending': ['restart:console'], 'commit': 'abc1234', 't': 9000}}
        snap.items = {'R1': it}

        def row():
            snap._wait_facts = None
            g = card_waits(snap.items, it, views.wait_facts(snap))[0]
            return waits_for(g['on'], g['branch'], g['merge']), g['text']
        self.assertEqual(views.merge_status(snap, it), 'failed')
        first, prog = row()
        self.assertEqual(first, 'R13105 to repair the failed merge of its branch brickyard/b11aa02d')
        self.assertEqual(prog, 'merge failed, R13105 repairing it; console restart after it merges')
        short = views.wait_short(snap, it)
        self.assertIn('merge failed, R13105 repairing it', short)
        self.assertNotIn('queued to merge', short)
        it['merge'] = {'branch': 'brickyard/b11aa02d', 'state': 'pending'}
        first, prog = row()
        self.assertEqual(first, 'its branch brickyard/b11aa02d to merge')
        self.assertEqual(prog, 'queued to merge; console restart after it merges')
        snap.reg.instances['i1'] = {'merging': {'branch': 'brickyard/b11aa02d'}}
        first, prog = row()
        self.assertEqual(first, 'its branch brickyard/b11aa02d to finish merging')
        self.assertEqual(prog, 'merging; console restart after it merges')
        snap.wait_missing = lambda key: {'R1': ['abc1234']} if key == 'merged' else {}
        it['merge'] = {'branch': 'brickyard/b11aa02d', 'state': 'merged'}
        first, prog = row()
        self.assertEqual((first, prog), ('console restart', 'merged, console restart pending'))

    def test_attach_send_and_reply(self):
        inst = self.start_scripts()
        v = self.c.get('/api/attach?instance=' + inst)[1]
        self.assertEqual(v['turns'][0]['kind'], 'start')
        self.assertEqual(v['turns'][-1]['reply'], f'hello from {inst}')
        self.assertTrue(v['can_send'])
        code, res, _ = self.c.post('/api/attach', {'instance': inst, 'text': 'what are you doing? 你在做什么？'})
        self.assertEqual(code, 200, res)
        sent = self.rt.sent(inst)
        self.assertEqual(sent[-1]['text'], 'what are you doing? 你在做什么？')
        self.assertEqual(sent[-1]['env']['AB_INSTANCE'], inst)
        rec = Registry(self.fdir).instances[inst]
        self.assertEqual((rec['turn']['kind'], rec['turn']['running']), ('attach', True))
        n = rec['turn']['n']
        bdir = os.path.join(self.fdir, '_runtime', 'briefs')
        with open(os.path.join(bdir, f'{inst}-{n}.md'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), 'what are you doing? 你在做什么？')
        self.assertTrue(os.path.isfile(os.path.join(bdir, f'{inst}-{n - 1}.reply.md')))   # earlier reply kept
        acts = read_jsonl(os.path.join(self.fdir, '_runtime', 'actions.jsonl'))
        self.assertEqual((acts[-1]['action'], acts[-1]['kind']), ('send', 'attach'))
        # a turn in flight: no second send
        code, err, _ = self.c.post('/api/attach', {'instance': inst, 'text': 'again'})
        self.assertEqual(code, 409, err)
        v = self.c.get('/api/attach?instance=' + inst)[1]
        self.assertTrue(v['running'])
        self.assertFalse(v['can_send'])
        # the turn ends: its reply shows, the next send settles it (cost recorded like a daemon tick)
        self.rt.finish(inst, cost_usd=0.5, context_pct=40.0, result='working on R1')
        v = self.c.get('/api/attach?instance=' + inst)[1]
        self.assertEqual((v['turns'][-1]['kind'], v['turns'][-1]['reply']), ('attach', 'working on R1'))
        self.assertEqual(self.c.post('/api/attach', {'instance': inst, 'text': 'thanks'})[0], 200)
        rec = Registry(self.fdir).instances[inst]
        self.assertEqual((rec['turn']['n'], rec['context_pct'], rec['cost_usd']), (n + 1, 40.0, 0.75))
        self.assertEqual(self.c.post('/api/attach', {'instance': 'ghost', 'text': 'x'})[0], 404)
        self.assertEqual(self.c.get('/api/attach?instance=ghost')[0], 404)

    def test_attach_refuses_stopped_instance(self):
        inst = self.start_scripts()
        reg = Registry(self.fdir)
        reg.instances[inst]['state'] = 'stopped'
        reg.save()
        self.assertEqual(self.c.post('/api/attach', {'instance': inst, 'text': 'x'})[0], 409)
        self.assertEqual(self.rt.sent(inst), [])


class NoRuntimeTest(ServerBase):
    runtime = False

    def test_attach_disabled_with_reason(self):
        st = self.c.get('/api/state')[1]
        self.assertFalse(st['attach']['enabled'])
        self.assertIn('--runtime', st['attach']['reason'])
        code, err, _ = self.c.post('/api/attach', {'instance': 'x', 'text': 'hi'})
        self.assertEqual(code, 400)
        self.assertIn('no runtime', err['error'])


class MiscTest(unittest.TestCase):
    def test_runtime_from_policy_and_cli(self):
        from brickyard.ui.__main__ import load_runtime_for
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            self.assertEqual(load_runtime_for(fdir), (None, None))          # nothing configured: disabled
            rt, why = load_runtime_for(fdir, 'fake')
            self.assertEqual((rt.name, why), ('fake', None))
            write_policy(fdir, {'runtime': {'adapter': 'brickyard.ui.demo:EchoRuntime'}})
            self.assertEqual(load_runtime_for(fdir)[0].name, 'echo')
            rt, why = load_runtime_for(fdir, 'nope.py:X')
            self.assertIsNone(rt)
            self.assertIn('could not be loaded', why)

    def test_demo_family_builds_and_views_work(self):
        from brickyard.ui.demo import build_demo
        with tempfile.TemporaryDirectory() as d:
            fdir = build_demo(d)
            snap = views.Snapshot(fdir)
            t = views.tasks(snap)
            self.assertGreaterEqual(t['live'], 3)
            kinds = {x['type'] for x in views.waiting(snap)['items']}
            self.assertTrue({'proposal'} <= kinds, kinds)
            self.assertNotIn('unrouted', kinds)   # R9064: unrouted tasks are in Tasks' Needs you only
            s = views.sessions(snap)
            self.assertTrue(any(i['source'] == 'daemon' for w in s['workloads'] for i in w['instances']))

    def test_queue_line_and_notify_proposals_not_waiting(self):   # board R465
        import time
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d, {'max_total': 3})
            b = Board(os.path.join(fdir, '_board'))
            a = b.post('request', 'female', 'user', 'first')['id']
            c = b.post('request', 'female', 'user', 'second')['id']

            def card(tid, snap=None):
                return next(x for x in views.tasks(snap or views.Snapshot(fdir))['tasks'] if x['id'] == tid)

            q = card(c)['queue']   # daemon never ticked: that is the reason, and one item is ahead
            self.assertEqual(q['ahead'], 1)
            self.assertTrue(any('never ticked' in w for w in q['why']), q)
            alerts = [x for x in views.waiting(views.Snapshot(fdir))['items'] if x['type'] == 'alert']
            self.assertTrue(any(x['id'] == 'daemon-down' for x in alerts))
            from brickyard.daemon import power   # R46: terminated on purpose -> no daemon-down error
            power.write_shutdown(fdir, by='user', reason='test')
            snap = views.Snapshot(fdir)
            alerts = [x for x in views.waiting(snap)['items'] if x['type'] == 'alert']
            self.assertFalse(any(x['id'] == 'daemon-down' for x in alerts))
            self.assertTrue(any('terminated' in w for w in card(c, snap)['queue']['why']))
            os.remove(power.marker_path(fdir))
            reg = Registry(fdir)
            reg.data['last_tick'] = time.time()
            reg.data['instances']['i1'] = {'id': 'i1', 'workload': 'female', 'state': 'active', 'turn': {}}
            reg.save()
            from brickyard.lock import FileLock   # R10370-1: running = a process holds run.lock
            run_lock = FileLock(os.path.join(fdir, '_runtime', 'run.lock'), timeout=float('inf')).__enter__()   # R11189
            q = card(a)['queue']
            self.assertEqual(q['ahead'], 0)
            self.assertEqual(q['why'], ['`female` at its max 1/1'])
            self.assertIsNone(q['stuck'])
            # a saved unowned / unread proposal: never an approve/reject card; unowned is a warn alert
            snap = views.Snapshot(fdir)
            snap.saved = {'proposals': [
                {'id': f'unowned:{a}', 'kind': 'unowned', 'subject': a, 'state': 'open', 'summary': 'idle i1 not claiming',
                 'reason': 'r', 'action': 'look', 'first_t': time.time()},
                {'id': 'unread:D1', 'kind': 'unread', 'subject': 'D1', 'state': 'open', 'summary': 's', 'reason': 'r',
                 'action': 'x', 'first_t': time.time()}]}
            snap.reg.data['held'] = {'unowned:R9': {'summary': 'old', 'reason': 'notify', 'since': 1}}
            items = views.waiting(snap)['items']
            self.assertFalse([x for x in items if x['type'] in ('proposal', 'held')], items)
            self.assertTrue(any(x['type'] == 'alert' and x['id'] == f'unowned:{a}' and x['level'] == 'warn'
                                for x in items))
            self.assertEqual(card(a, snap)['queue']['stuck'], 'idle i1 not claiming')
            b.claim(a, 'female', 'i1')
            self.assertIsNone(card(a)['queue'])   # claimed: the line is gone
            run_lock.__exit__(None, None, None)    # R10370-1: a recent tick but no process holds run.lock = down
            self.assertTrue(any('not running' in w for w in card(c)['queue']['why']))

    def test_orphan_notice_to_user_waits_until_read(self):   # board R4183
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d, {})
            b = Board(os.path.join(fdir, '_board'))
            task = b.post('request', 'female', 'user', 'my task')['id']
            own = b.post('request', 'female', 'female', 'alert script card')['id']    # an agent's card to itself
            orphan = b.post('notice', 'user', 'female', f'see {own}', 'the alert fired')['id']
            hosted = b.post('notice', 'user', 'female', f'about {task}', 'x')['id']   # lives in the task thread
            b.post('notice', 'user', 'daemon', 'R1 merged', 'bookkeeping')            # the daemon's own: never here
            b.post('notice', 'female', 'female', 'to itself', 'x')                    # not to you

            def rows():
                return [x for x in views.waiting(views.Snapshot(fdir))['items'] if x.get('actions') == ['read']]
            r = rows()
            self.assertEqual([x['id'] for x in r], [orphan], r)
            self.assertEqual((r[0]['level'], r[0]['card'], r[0]['names']), ('info', orphan, [own]))
            self.assertNotIn(hosted, [x['id'] for x in rows()])
            from brickyard.ui import actions
            self.assertIn('seq', actions.mark_read(fdir, orphan))
            self.assertEqual(rows(), [])
            self.assertTrue(actions.mark_read(fdir, orphan)['already'])

    def test_no_budget_no_spent_today(self):   # board R264: an unset limit is not shown
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d, {'usd_per_day': None, 'max_total': 2})
            dm = views.sessions(views.Snapshot(fdir))['daemon']
            self.assertNotIn('spent_today', dm)
            self.assertNotIn('usd_per_day', dm)
            self.assertNotIn('usd_per_day', dm['policy'])
            self.assertEqual(dm['policy']['max_total'], 2)

    def test_answered_question_keeps_task_active_until_acted_on(self):   # board R202
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            import time
            clock = [time.time() - 3600]
            b = Board(os.path.join(fdir, '_board'), clock=lambda: clock[0])

            def card(tid):
                t = views.tasks(views.Snapshot(fdir))
                c = next(x for x in t['tasks'] if x['id'] == tid)
                return c, c in t['tasks'][:t['live']]

            def step():
                clock[0] += 10

            task = b.post('request', 'wl', 'user', 'do two things')['id']
            b.claim(task, 'wl', 'i1'); step()
            q = b.post('request', 'user', 'wl', 'A or B?', refs=[task], instance='i1', wait=True)['id']; step()
            b.done(task, 'i1', 'answered, asked ' + q); step()
            b.read(task, 'user'); step()
            self.assertEqual(card(task)[0]['followups'], [])          # question still open: open_questions keeps it
            b.claim(q, 'user', 'ui'); b.done(q, 'ui', 'A'); step()
            c, live = card(task)
            self.assertEqual(c['followups'], [{'id': q, 'from': 'wl'}])
            self.assertTrue(live)
            b.post('notice', 'user', 'wl', f'did A for {q}', instance='i1'); step()   # names the question: acted on
            c, live = card(task)
            self.assertEqual(c['followups'], [])
            self.assertFalse(live)
            q2 = b.post('request', 'user', 'wl', 'C?', refs=[task], instance='i1')['id']; step()
            b.claim(q2, 'user', 'ui'); b.done(q2, 'ui', 'yes'); step()
            self.assertTrue(card(task)[1])
            b.read(q2, 'wl')                                           # `ab read` by the asker
            self.assertFalse(card(task)[1])

    def test_asker_finishing_the_linked_task_clears_followup(self):   # R1014
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            import time
            clock = [time.time() - 3600]
            b = Board(os.path.join(fdir, '_board'), clock=lambda: clock[0])

            def step():
                clock[0] += 10

            def card(tid):
                t = views.tasks(views.Snapshot(fdir))
                return next(x for x in t['tasks'] if x['id'] == tid)

            task = b.post('request', 'wl', 'user', 'fix it')['id']
            b.claim(task, 'wl', 'i1'); step()
            q = b.post('request', 'user', 'wl', 'stop the stuck one?', refs=[task], instance='i1')['id']; step()
            b.claim(q, 'user', 'ui'); b.done(q, 'ui', 'switched model'); step()
            self.assertEqual(card(task)['followups'], [{'id': q, 'from': 'wl'}])
            b.done(task, 'i1', 'fixed'); step()                         # result does not name q
            b.read(task, 'user'); step()
            c = card(task)
            self.assertEqual(c['followups'], [])
            self.assertEqual(c['bucket'], 'done')
            self.assertNotEqual(c['stage'], 'working')

    def test_reply_to_answer_shows_in_question_box(self):   # board R962: answered where you asked
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            import time
            clock = [time.time() - 3600]
            b = Board(os.path.join(fdir, '_board'), clock=lambda: clock[0])

            def step():
                clock[0] += 10

            def card(tid):
                return next(x for x in views.tasks(views.Snapshot(fdir))['tasks'] if x['id'] == tid)

            task = b.post('request', 'wl', 'user', 'why?')['id']
            b.claim(task, 'wl', 'i1'); step()
            q = b.post('request', 'user', 'wl', 'A or B?', refs=[task], instance='i1')['id']; step()
            self.assertEqual(next(x for x in card(task)['questions'] if x['id'] == q)['replies'], [])
            b.claim(q, 'user', 'ui'); b.done(q, 'ui', 'neither'); step()
            # the asker had stopped: the daemon forwards the answer; it names the question and the task
            fwd = b.post('request', 'wl', 'daemon', f'user answered your question {q}', 'act on it',
                         refs=[q, task])['id']; step()
            c = card(task)
            box = next(x for x in c['questions'] if x['id'] == q)
            self.assertEqual([(r['id'], r['state']) for r in box['replies']], [(fwd, 'open')])
            self.assertNotIn(fwd, [n['id'] for n in c['notes']])        # not shown a second time in the thread
            b.claim(fwd, 'wl', 'i2'); b.done(fwd, 'i2', 'did C instead'); step()
            box = next(x for x in card(task)['questions'] if x['id'] == q)
            self.assertEqual(box['replies'][0]['result'], 'did C instead')
            self.assertEqual(len(box['replies']), 1)

    def test_tasks_scans_each_item_once(self):   # R168: no per-question rescan of the whole board
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            b = Board(os.path.join(fdir, '_board'))
            for n in range(30):
                task = b.post('request', 'wl', 'user', f'task {n}')['id']
                b.claim(task, 'wl', 'i1')
                q = b.post('request', 'user', 'wl', f'A or B {n}?', refs=[task], instance='i1')['id']
                b.claim(q, 'user', 'ui'); b.done(q, 'ui', 'A')
                b.post('notice', 'user', 'wl', f'did A for {q}', instance='i1')
                b.done(task, 'i1', f'done after {q}')
            snap = views.Snapshot(fdir)
            calls = [0]
            from brickyard import board_text
            real = board_text.ITEM_ID_RE

            class Counting:
                def findall(self, s):
                    calls[0] += 1
                    return real.findall(s)

            board_text._TEXT_IDS.clear()
            # R15779: Snapshot's id lookups go through board_text._text_ids (one regex per text, kept across builds)
            with mock.patch.object(board_text, 'ITEM_ID_RE', Counting()):
                out = views.tasks(snap)
                first = calls[0]
                again = views.tasks(views.Snapshot(fdir))   # the next build of an unchanged board
            self.assertEqual(out['total'], 30)
            self.assertTrue(all(c['followups'] == [] for c in out['tasks']))
            # each item's text and result are parsed once, however many questions there are (was ~items x questions)
            self.assertLessEqual(first, 2 * len(snap.items))
            # and not again in the next build: only a changed text is parsed again
            self.assertEqual(again['total'], 30)
            self.assertEqual(calls[0], first)

    def test_tasks_parses_snapshot_json_once(self):   # R178: archived cards shared one parse, not one each
        import brickyard.board as board_mod
        with tempfile.TemporaryDirectory() as d:
            fdir = make_family(d)
            b = Board(os.path.join(fdir, '_board'))
            for n in range(12):
                task = b.post('request', 'wl', 'user', f'task {n}')['id']
                b.claim(task, 'wl', 'i1')
                q = b.post('request', 'user', 'wl', f'A or B {n}?', refs=[task], instance='i1')['id']
                b.claim(q, 'user', 'ui'); b.done(q, 'ui', 'A')
                b.done(task, 'i1', f'done after {q}')
            b.post('request', 'wl', 'user', 'still open')
            self.assertGreater(b.compact(0, now=time.time() + 60)['items'], 20)
            board_mod._SNAP_CACHE.clear()
            loads = [0]
            real = board_mod.json.load

            def counting(fh, *a, **kw):
                if os.path.basename(getattr(fh, 'name', '')) == 'snapshot.json':
                    loads[0] += 1
                return real(fh, *a, **kw)

            with mock.patch.object(board_mod.json, 'load', counting):
                out = views.tasks(views.Snapshot(fdir))
            self.assertEqual(out['total'], 13)
            self.assertEqual(loads[0], 1)

    def test_ui_has_no_vendor_names(self):
        bad = re.compile(r'claude|anthropic|gemini|google|vertex|openai|gpt|llama|mistral', re.I)
        roots = [os.path.join(REPO, d, 'brickyard', 'ui') for d in ('src', 'prompts')]
        hits = []
        for dp, _, files in (x for root in roots for x in os.walk(root)):
            for f in files:
                if f.endswith(('.py', '.js', '.css', '.html', '.prompts.md')):
                    with open(os.path.join(dp, f), encoding='utf-8') as fh:
                        hits += [f'{f}:{n}' for n, line in enumerate(fh, 1) if bad.search(line)]
        self.assertEqual(hits, [])

    def test_pid_alive(self):
        from brickyard.ui.procs import pid_alive
        self.assertTrue(pid_alive(os.getpid()))
        self.assertIsNone(pid_alive(None))
        self.assertIsNone(pid_alive('x'))


class GatewayStatusTest(unittest.TestCase):
    """R2625: the read-only MCP gateway status view (views.gateway) over R2624's state.json interface."""

    def _write(self, data):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        self.addCleanup(lambda: os.path.isfile(path) and os.remove(path))
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
        return path

    def test_missing_file_is_not_present(self):
        g = views.gateway(path=os.path.join(tempfile.gettempdir(), 'no-such-gateway-state-xyz.json'))
        self.assertFalse(g['present'])
        self.assertIn('path', g)

    def test_running_with_live_pid(self):
        path = self._write({'schema_version': 1,
                            'gateway': {'status': 'running', 'pid': os.getpid(), 'updated_at': '2026-11-20T00:00:00Z',
                                        'last_error': None},
                            'backends': [
                                {'name': 'zotero', 'status': 'hot', 'pid': os.getpid(),
                                 'tools': ['a', 'b', 'c'], 'call_count': 2, 'last_error': None},
                                {'name': 'outlook', 'status': 'lazy', 'pid': None,
                                 'tools': ['x'], 'call_count': 0, 'last_error': None}]})
        g = views.gateway(path=path)
        self.assertTrue(g['present'])
        self.assertEqual(g['status'], 'running')
        self.assertFalse(g['crashed'])
        by = {b['name']: b for b in g['backends']}
        self.assertEqual(by['zotero']['status'], 'hot')
        self.assertEqual(by['zotero']['tools'], 3)
        self.assertEqual(by['zotero']['tool_names'], ['a', 'b', 'c'])  # R2719: 抽屉展开列工具名
        self.assertEqual(by['zotero']['calls'], 2)
        self.assertEqual(by['outlook']['status'], 'lazy')

    def test_running_but_dead_pid_shows_crashed(self):
        # a hard crash cannot write status->stopped; UI trusts 'running' only when the pid is alive
        dead = 2 ** 31 - 1
        path = self._write({'gateway': {'status': 'running', 'pid': dead}, 'backends': []})
        g = views.gateway(path=path)
        self.assertEqual(g['status'], 'stopped')
        self.assertTrue(g['crashed'])

    def test_stopped_status(self):
        path = self._write({'gateway': {'status': 'stopped', 'pid': None, 'last_error': 'boom'}, 'backends': []})
        g = views.gateway(path=path)
        self.assertEqual(g['status'], 'stopped')
        self.assertFalse(g['crashed'])
        self.assertEqual(g['last_error'], 'boom')

    def _gwfile(self, d, pid, started, backends, status='running'):
        with open(os.path.join(d, f'{pid}.json'), 'w', encoding='utf-8') as fh:
            json.dump({'schema_version': 1, 'gateway': {'status': status, 'pid': pid, 'started_at': started,
                                                        'updated_at': started},
                       'backends': backends}, fh)
        return os.path.join(d, f'{pid}.json')

    def test_merged_per_pid_files(self):
        """R3202: per-gateway files merged — newest gateway's manifest leads, hot if any is hot, older list
        flagged, a dead pid's file ignored and removed."""
        d = tempfile.mkdtemp(prefix='gwstate-')
        self.addCleanup(shutil.rmtree, d, True)
        be = lambda n, s='lazy', c=0: {'name': n, 'status': s, 'tools': ['t'], 'call_count': c}
        old = os.getppid()          # alive, started "earlier": 2 backends, zotero hot
        new = os.getpid()           # alive, newest: 3 backends incl. playwright, all lazy
        self._gwfile(d, old, '2026-11-24T01:00:00Z', [be('zotero', 'hot', 2), be('outlook'), be('legacyonly')])
        self._gwfile(d, new, '2026-11-24T02:00:00Z', [be('zotero', c=1), be('outlook'), be('playwright')])
        dead = self._gwfile(d, 2 ** 31 - 1, '2026-11-24T03:00:00Z', [be('ghost')])
        g = views.gateway_merged(state_dir=d, legacy=os.path.join(d, 'no-legacy.json'))
        self.assertTrue(g['present'])
        self.assertEqual(g['status'], 'running')
        self.assertEqual(g['count'], 2)
        self.assertEqual([b['name'] for b in g['backends']], ['zotero', 'outlook', 'playwright', 'legacyonly'])
        by = {b['name']: b for b in g['backends']}
        self.assertEqual(by['zotero']['status'], 'hot')
        self.assertEqual(by['zotero']['calls'], 3)
        self.assertFalse(by['playwright']['stale'])
        self.assertTrue(by['legacyonly']['stale'])
        self.assertEqual({x['pid']: x['differs'] for x in g['gateways']}, {new: False, old: True})
        self.assertFalse(os.path.exists(dead))
        self.assertEqual(g['cleaned'], 1)

    def test_merged_nothing_running(self):
        d = tempfile.mkdtemp(prefix='gwstate-')
        self.addCleanup(shutil.rmtree, d, True)
        self._gwfile(d, 2 ** 31 - 1, '2026-11-24T03:00:00Z', [])
        g = views.gateway_merged(state_dir=d, legacy=os.path.join(d, 'no-legacy.json'))
        self.assertEqual((g['status'], g['count'], g['crashed']), ('stopped', 0, True))
        g = views.gateway_merged(state_dir=os.path.join(d, 'missing'), legacy=os.path.join(d, 'no.json'))
        self.assertFalse(g['present'])

    def test_bad_json_is_not_present(self):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.write(fd, b'{ not json')
        os.close(fd)
        self.addCleanup(lambda: os.path.isfile(path) and os.remove(path))
        g = views.gateway(path=path)
        self.assertFalse(g['present'])


class McpServersTest(unittest.TestCase):
    """R3134: the MCP card lists the gateway and the servers beside it from policy's --mcp-config."""

    def _cfg(self, data):
        fd, path = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        self.addCleanup(lambda: os.path.isfile(path) and os.remove(path))
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
        return path

    def test_gateway_and_direct_server(self):
        path = self._cfg({'mcpServers': {
            'gateway': {'command': 'python', 'args': ['-I', 'C:/x/tools/mcp-gateway/mcp_gateway.py', '--config', 'b.json']},
            'playwright': {'command': 'cmd', 'args': ['/c', 'npx', '@playwright/mcp@latest', '--extension']}}})
        m = views.mcp_servers({'runtime': {'options': {'extra_args': ['--mcp-config', path]}}})
        by = {s['name']: s for s in m['servers']}
        self.assertTrue(by['gateway']['gateway'])
        self.assertFalse(by['playwright']['gateway'])
        self.assertEqual(by['playwright']['command'], 'cmd /c npx @playwright/mcp@latest --extension')
        self.assertEqual(m['errors'], [])

    def test_no_policy_or_unreadable_config(self):
        self.assertEqual(views.mcp_servers(None), {'servers': [], 'errors': []})
        missing = os.path.join(tempfile.gettempdir(), 'no-such-mcp-config-xyz.json')
        m = views.mcp_servers({'runtime': {'options': {'extra_args': [f'--mcp-config={missing}']}}})
        self.assertEqual(m['servers'], [])
        self.assertEqual(m['errors'][0]['path'], missing)


class CardViewTest(ServerBase):
    """R4160: GET /api/card shows any card by id, so a notice's 'see R477' reaches a card an agent posted to
    itself (the Tasks column lists only the user's own requests); app.js links card ids to it."""
    runtime = False

    def test_notice_reaches_the_self_posted_card_and_its_result(self):
        own = self.board.post('request', 'scripts', 'scripts', 'look into the failed run', 'read the log')['id']
        self.board.claim(own, 'scripts', 's1')
        self.board.done(own, 's1', 'cause: no path from the prison back to the hall')
        n = self.board.post('notice', 'user', 'scripts', 'training stopped, looking into it',
                            f'{own}: exit code 1')['id']
        code, v, _ = self.c.get('/api/card?id=' + n.lower())
        self.assertEqual(code, 200)
        self.assertEqual((v['id'], v['kind'], v['to']), (n, 'notice', 'user'))
        self.assertIn(f'{own}: exit code 1', v['task']['text'])
        self.assertEqual([r['id'] for r in v['names']], [own])
        self.assertEqual(v['names'][0]['result'], 'cause: no path from the prison back to the hall')
        code, r, _ = self.c.get('/api/card?id=' + own)
        self.assertEqual(code, 200)
        # R13079: an agent's own card comes as a task card (own False: no Quote / Rewind), its result in the thread
        t = r['task']
        self.assertEqual((t['id'], t['state'], t['own'], t['kind']), (own, 'done', False, 'request'))
        self.assertEqual(t['route']['how'], 'posted by scripts')
        self.assertEqual([x['kind'] for x in t['thread'] if x.get('kind') == 'done'], ['done'])
        self.assertNotIn('named_by', r)
        self.assertNotIn('names', r)                 # only a notice / report lists the cards it points to
        self.assertTrue(v['task']['unread'])         # a notice to you: Mark read takes it
        self.assertEqual(self.c.get('/api/card?id=R99999')[0], 404)
        self.assertEqual(self.c.get('/api/card?id=bogus')[0], 400)

    def test_user_task_is_the_tasks_card(self):
        """R13079 (R13069-2): the drawer gets the same card /api/tasks sends for one of your tasks (thread, rounds,
        sub-cards, the Quote / Rewind fields), so it draws as Tasks expanded, not as its own spread."""
        tid = self.board.post('request', 'scripts', 'user', 'count the runs', 'how many')['id']
        self.board.claim(tid, 'scripts', 's1')
        kid = self.board.post('request', 'scripts', 'scripts', 'count part 2', 'more', parent=tid)['id']
        self.board.claim(kid, 'scripts', 's2')
        self.board.done(kid, 's2', '5 more')
        self.board.done(tid, 's1', '12 runs')
        code, r, _ = self.c.get('/api/card?id=' + tid)
        self.assertEqual(code, 200)
        t = r['task']
        listed = next(x for x in self.c.get('/api/tasks')[1]['tasks'] if x['id'] == tid)
        self.assertEqual(set(t) - {'own', 'kind', 'parent'}, set(listed))
        self.assertEqual((t['own'], t['unread'], t['thread'], t['children']),
                         (True, True, listed['thread'], listed['children']))
        self.assertEqual([c['id'] for c in t['children']], [kid])
        """R6841: GET /api/titles gives the title of every asked id that is a card of this board (the page shows
        it beside the id in a result), also of one compaction took out of board.jsonl; other ids are left out."""
        old = self.board.post('request', 'scripts', 'scripts', 'turnaudit counts\n  serial lookups', 'body')['id']
        self.board.claim(old, 'scripts', 's1')
        self.board.done(old, 's1', 'counted')
        new = self.board.post('notice', 'user', 'scripts', 'x' * 300, f'see {old}')['id']
        self.assertGreater(self.board.compact(0, now=time.time() + 60)['items'], 0)
        self.assertNotIn(old, {e.get('id') for e in self.board.events()})     # only the snapshot has it now
        code, v, _ = self.c.get(f'/api/titles?ids={old.lower()},{new},R99999,bogus,{old}')
        self.assertEqual(code, 200)
        self.assertEqual(set(v['titles']), {old, new})
        self.assertEqual(v['titles'][old], 'turnaudit counts serial lookups')   # one line
        self.assertEqual(len(v['titles'][new]), 120)                            # a long title is cut
        self.assertEqual(self.c.get('/api/titles')[1], {'titles': {}})

    def test_app_js_links_card_ids(self):
        with open(os.path.join(os.path.dirname(__file__), '..', 'src', 'brickyard', 'ui', 'static', 'app.js'),
                  encoding='utf-8') as fh:
            js = fh.read()
        self.assertIn("return cardLinks(ticks(s)", js)          # every md() text links its card ids
        self.assertIn("api('/api/card?id='", js)
        self.assertIn('taskCard(c.task, true)', js)              # R13079: the drawer draws the Tasks card
        self.assertIn('[RDCPNI]', js)                            # the same id letters as board.ITEM_ID_RE


class MemberSeesNoPlanFilesTest(ServerBase):
    """R9539 (R9045-4b): a member token reads the board through the host, never a plan file: no text of
    task_plan.md, policy, knowledge, skills or _runtime in any MEMBER_GET reply; the owner's replies keep it."""
    runtime = False
    FWD = {'X-Forwarded-For': '203.0.113.9'}

    def setUp(self):
        super().setUp()
        from brickyard import members
        self.mk = {k: f'ZQX{k.upper()}MARK' for k in ('notes', 'owns', 'plan', 'know', 'skill', 'policy', 'status')}
        with open(os.path.join(self.fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC.replace('shared scripts', self.mk['notes']).replace('bot config', self.mk['owns'])
                     + f"\n## Notes\n{self.mk['plan']}\n")
        os.makedirs(os.path.join(self.fdir, 'knowledge'))
        with open(os.path.join(self.fdir, 'knowledge', 'k.md'), 'w', encoding='utf-8') as fh:
            fh.write(f"# k\n{self.mk['know']}\n")
        pb = os.path.join(self.fdir, 'skills', 'playbooks', 'ship')
        os.makedirs(pb)
        with open(os.path.join(pb, 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write(f"---\norder: 6\nbrief: {self.mk['skill']} it\nbutton: Ship\nstale_if: never, a test skill\n"
                     f"trigger: button\n---\nShip {{plan}}.\n")
        write_policy(self.fdir, dict(read_policy(self.fdir), notes=self.mk['policy']))
        cid = self.board.post('request', 'scripts', 'user', 'a task on the board')['id']
        self.board.claim(cid, 'scripts', 'scripts-1')
        write_status(self.fdir, 'scripts', 'scripts-1', 'running', note=self.mk['status'])
        self.cid = cid
        self.auth = dict(self.FWD, Authorization='Bearer ' + members.add(self.fdir, 'alice'))

    PATHS = ('/api/state', '/api/tasks', '/api/tasks?page=done', '/api/waiting', '/api/workloads',
             '/api/route?text=%40scripts+hi', '/api/titles?ids={cid}', '/api/card?id={cid}')

    def test_member_replies_hold_no_plan_file_text(self):
        for p in self.PATHS:
            p = p.format(cid=self.cid)
            code, body, _ = self.c.get(p, headers=self.auth)
            self.assertEqual(code, 200, (p, body))
            raw = json.dumps(body, ensure_ascii=False)
            for k, m in self.mk.items():
                self.assertNotIn(m, raw, (p, k))
            self.assertNotIn(json.dumps(self.fdir)[1:-1], raw, p)
        for p in ('/api/sessions', '/api/attach?instance=x', '/api/manual?topic=ship', '/api/settings'):
            self.assertEqual(self.c.get(p, headers=self.auth)[0], 403, p)
        st = self.c.get('/api/state', headers=self.auth)[1]
        self.assertEqual([t['id'] for t in st['tasks']['tasks']], [self.cid])     # the board stays readable
        self.assertEqual(st['tasks']['tasks'][0]['claim']['by'], 'scripts')
        self.assertEqual(self.c.get('/api/card?id=' + self.cid, headers=self.auth)[1]['title'], 'a task on the board')
        self.assertIn('scripts', [t['name'] for t in self.c.get('/api/workloads', headers=self.auth)[1]['targets']])
        for k in ('workloads', 'attach', 'reflect', 'manual', 'gateway', 'mcp'):
            self.assertNotIn(k, st)
        # R10228: of sessions only the Model / Effort picker lists reach a member (memberview.PICKER_KEYS)
        from brickyard.ui import memberview
        self.assertLessEqual(set(st.get('sessions', {})), {'daemon'})
        self.assertLessEqual(set(st.get('sessions', {}).get('daemon', {})), set(memberview.PICKER_KEYS))

    def test_owner_still_gets_them(self):
        st = self.c.get('/api/state')[1]
        raw = json.dumps(st, ensure_ascii=False)
        for k in ('notes', 'owns', 'skill', 'status'):
            self.assertIn(self.mk[k], raw, k)
        self.assertEqual(st['tasks']['tasks'][0]['claim']['status_note'], self.mk['status'])

    def test_page_copes_without_owner_parts(self):
        with open(os.path.join(SRC, 'brickyard', 'ui', 'static', 'app.js'), encoding='utf-8') as fh:
            js = fh.read()
        # R14736: a member's attach drawer lists only this machine's executor instances (S.runnerSess), never st.attach
        for s in ('if (st.member) return memberSessions();', "const list = (attachOf(st) || {}).instances || [];",
                  "return st && st.member ? ((S.runnerSess || {}).attach || null) : (st && st.attach) || null;",
                  'if (!at) return;'):
            self.assertIn(s, js)


class DaemonIdleStepTest(unittest.TestCase):
    """R16111-1 (R16140): the Daemon card judges an idle daemon by the ring / wake records (wakeup.unanswered), not
    by how long it has slept; a working step is still slow / stuck by its age."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fdir = make_family(self.tmp)
        self.rt = os.path.join(self.fdir, '_runtime')
        os.makedirs(self.rt, exist_ok=True)
        self.now = time.time()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mark(self, step, since, until=None):
        from brickyard.daemon import progress
        progress.enable(self.fdir)
        try:
            progress.mark(self.fdir, step, until=until, now=since)
        finally:
            progress.disable(self.fdir)

    def step(self):
        from brickyard.ui.views_sessions import _daemon
        with mock.patch('brickyard.ui.views_sessions.daemon_running', return_value=True):
            return _daemon(views.Snapshot(self.fdir, now=self.now))['step']

    def test_long_idle_sleep_is_neither_stuck_nor_unwoken(self):
        from brickyard import wakeup
        self.mark('idle', self.now - 3300, until=self.now + 300)       # 55 minutes into its hourly sleep
        wakeup._record(self.rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': False}, now=self.now - 3300)
        s = self.step()
        self.assertEqual((s['stuck'], s['slow'], s['unwoken']), (False, False, None))

    def test_rung_and_not_woken_is_marked(self):
        from brickyard import wakeup
        self.mark('idle', self.now - 600, until=self.now + 3000)
        wakeup._record(self.rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': False}, now=self.now - 600)
        wakeup._record(self.rt, wakeup.PORT_FILE, wakeup.RUNG, {}, now=self.now - 120)
        s = self.step()
        self.assertEqual(s['unwoken'], {'why': 'rung', 'at': self.now - 120})
        self.assertFalse(s['stuck'])

    def test_working_step_is_still_stuck_by_its_age(self):
        self.mark('merges', self.now - 3300)
        s = self.step()
        self.assertEqual((s['stuck'], s['slow'], s['unwoken']), (True, True, None))


class AskingLateTest(unittest.TestCase):
    """R18552-2: the sessions column's 'you answered <q>, instance not woken yet' (R561) is red only for an answer
    that came after the instance's last turn ended: one that came during that turn reached it in-turn, one that
    came while it works on its background jobs is seen when those jobs end."""
    STARTED, ANSWERED, ENDED = 1000.0, 1047.0, 1271.0   # bba6bb1c turn 1 00:05:33-00:10:04, R18517 closed 00:06:20
    BUSY = {'state': 'background', 'bg': {'busy': True}}
    turn = {'n': 1, 'running': False, 'started_t': STARTED, 'ended_t': ENDED}

    @staticmethod
    def snap_with(closed_t, state='done'):
        import types
        q = {'id': 'R18517', 'seq': 18517, 'title': 'allow changes?', 'kind': 'request', 'to': 'user',
             'poster': 'bba6bb1c', 'state': state, 'closed_t': closed_t}
        return types.SimpleNamespace(items={'R18517': q}, human={'user'})

    def ask(self, closed_t, now, activity=None, turn=None, state='done'):
        from brickyard.ui.views_sessions import _asking_of
        return _asking_of(self.snap_with(closed_t, state), 'bba6bb1c', turn or self.turn, now, activity)

    def test_answered_during_the_turn_is_not_listed(self):   # the live case (R18552)
        self.assertEqual(self.ask(self.ANSWERED, self.ANSWERED + 21 * 60, self.BUSY), [])
        self.assertEqual(self.ask(self.ANSWERED, self.ANSWERED + 3600, {'state': 'idle'}), [])

    def test_answered_after_the_turn_ended_goes_late(self):
        from brickyard.ui.views_sessions import ASK_LATE_S
        t = self.ENDED + 10
        self.assertEqual([(a['id'], a['late']) for a in self.ask(t, t + ASK_LATE_S, {'state': 'idle'})],
                         [('R18517', True)])
        self.assertEqual([(a['id'], a['late']) for a in self.ask(t, t + ASK_LATE_S - 1, {'state': 'idle'})],
                         [('R18517', False)])

    def test_answered_after_the_turn_while_background_busy_is_never_late(self):
        t = self.ENDED + 10
        self.assertEqual([(a['id'], a['late'], a['bg']) for a in self.ask(t, t + 3600, self.BUSY)],
                         [('R18517', False, True)])

    def test_a_running_turn_lists_no_answer(self):
        turn = {'n': 2, 'running': True, 'started_t': self.ENDED + 5}
        self.assertEqual(self.ask(self.ENDED + 10, self.ENDED + 3600, turn=turn), [])

    def test_open_question_is_listed_waiting(self):
        out = self.ask(None, self.ENDED + 3600, state='open')
        self.assertEqual([(a['id'], a['answered_t'], a['late']) for a in out], [('R18517', None, False)])


if __name__ == '__main__':
    unittest.main()
