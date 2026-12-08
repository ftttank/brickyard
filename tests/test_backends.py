"""The API-key backends ported from PR #1 (R1544): DeepSeek and Gemini (API key), plus what they changed in Vertex.
No model is called and no money is spent: DeepSeek talks to a local fake HTTP server, Gemini to a fake `requests`."""
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
for sub in ('deepseek', 'gemini', 'vertex'):
    sys.path.insert(0, os.path.join(REPO, 'adapters', sub))

from brickyard import adapters  # noqa: E402
from brickyard.runtime import load_runtime  # noqa: E402
from brickyard.winproc import background_kw  # noqa: E402
import deepseek_client as dc  # noqa: E402
import gemini_client as gc  # noqa: E402
import runtime_deepseek as rds  # noqa: E402
import runtime_gemini as rgm  # noqa: E402
import runtime_vertex as rv  # noqa: E402

# Monday 2026-11-23 02:30 UTC is peak; Saturday 2026-11-21 02:30 UTC is off-peak
PEAK_T = 1795401000.0
OFF_T = 1795228200.0
KEY_VARS = ('DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS')


def wait_done(rt, handle):
    while rt.alive(handle):         # R11189: no deadline, a hang is the suite's outer timeout
        time.sleep(0.05)
    return rt.telemetry(handle)


def wait_exit(rt, handle):
    """Until the turn's worker process is gone (it may still exit after writing its turn file). R11189: no deadline."""
    while rt._process_ours(handle):
        time.sleep(0.05)


class NoKeys(unittest.TestCase):
    """No real credentials from the machine running the tests, and never the user's key files."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = os.path.realpath(self.tmp.name)
        self._env = mock.patch.dict(os.environ, dict({k: '' for k in KEY_VARS}, USERPROFILE=self.root, HOME=self.root))
        self._env.start()
        for k in KEY_VARS:
            os.environ.pop(k, None)
        self._files = [mock.patch.object(dc, 'API_KEY_FILE', os.path.join(self.root, 'no-deepseek-key')),
                       mock.patch.object(gc, 'API_KEY_FILE', os.path.join(self.root, 'no-gemini-key'))]
        for p in self._files:
            p.start()

    def tearDown(self):
        for p in self._files:
            p.stop()
        self._env.stop()
        for _ in range(20):     # a worker that just ended may hold its cwd or a file a moment longer
            try:
                self.tmp.cleanup()
                return
            except OSError:
                time.sleep(0.25)


class DiscoveryTests(NoKeys):
    def test_backends_are_listed_and_load_without_credentials(self):
        found = {a['folder']: a for a in adapters.discover()}
        for name in ('deepseek', 'gemini', 'vertex'):
            self.assertIn(name, found)
            self.assertIsNone(found[name]['error'], name)
            rt = load_runtime(found[name]['adapter'], found[name]['options'], base_dir=REPO)
            self.assertEqual(rt.name, name)
            self.assertTrue(rt.setup_steps('w', self.root, self.root))
            self.assertIn('brickyard', rt.tool_cmds()['ab'])
        for name in ('deepseek', 'gemini'):
            self.assertIn('EXPERIMENTAL', found[name]['manifest']['description'])


# ---------------------------------------------------------------- DeepSeek
class FakeDeepSeek(http.server.BaseHTTPRequestHandler):
    replies = []        # (status, body) in order
    seen = []
    gate = None         # R11189: a threading.Event each reply waits for (the test releases it), instead of a delay
    again = None        # the reply once `replies` is used up (None: a plain 'done')

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        type(self).seen.append({'path': self.path, 'auth': self.headers.get('Authorization'),
                                'body': json.loads(self.rfile.read(n).decode('utf-8'))})
        if type(self).gate is not None:
            type(self).gate.wait()
        status, body = (type(self).replies.pop(0) if type(self).replies
                        else (200, type(self).again or reply_text('done')))
        data = json.dumps(body).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def reply_text(text, reasoning='thinking it over', tool_calls=None, usage=None):
    msg = {'role': 'assistant', 'content': text, 'reasoning_content': reasoning}
    if tool_calls:
        msg['tool_calls'] = tool_calls
    return {'choices': [{'message': msg, 'finish_reason': 'tool_calls' if tool_calls else 'stop'}],
            'usage': usage or {'prompt_tokens': 1000, 'completion_tokens': 100, 'prompt_cache_hit_tokens': 800,
                               'prompt_cache_miss_tokens': 200}}


def call(cid, name, args):
    return {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


class DeepSeekTests(NoKeys):
    def setUp(self):
        super().setUp()
        FakeDeepSeek.replies, FakeDeepSeek.seen, FakeDeepSeek.gate, FakeDeepSeek.again = [], [], None, None
        self.gates = []
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeDeepSeek)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'
        self.work = os.path.join(self.root, 'work')
        os.makedirs(self.work)
        self.env = {'AB_RUNTIME_DIR': os.path.join(self.root, '_runtime'), 'AB_INSTANCE': 'i1'}

    def gate(self):
        """Hold every reply until the returned event is set (tearDown sets it, so no handler thread is left)."""
        g = threading.Event()
        self.gates.append(g)
        FakeDeepSeek.gate = g
        return g

    def tearDown(self):
        for g in self.gates:
            g.set()
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def client(self, **kw):
        return dc.DeepSeekClient(base_url=self.base, api_key='sk-test', clock=lambda: PEAK_T, **kw)

    def test_request_shape_and_reasoning_sent_back_with_tools(self):
        FakeDeepSeek.replies = [(200, reply_text('', tool_calls=[call('c1', 'bash', {'command': 'echo hi'})])),
                                (200, reply_text('all done'))]
        c = self.client()
        tools = [{'name': 'bash', 'description': 'run', 'parameters': {'type': 'object', 'properties': {}}}]
        hist = [{'role': 'user', 'content': 'do it'}]
        r1 = c.complete('sys', hist, tools)
        self.assertEqual(r1.message['tool_calls'], [{'id': 'c1', 'name': 'bash', 'args': {'command': 'echo hi'}}])
        hist += [r1.message, {'role': 'tool', 'tool_call_id': 'c1', 'name': 'bash', 'content': '[exit 0] hi'}]
        self.assertEqual(c.complete('sys', hist, tools).message['content'], 'all done')
        first, second = FakeDeepSeek.seen
        self.assertEqual((first['path'], first['auth']), ('/chat/completions', 'Bearer sk-test'))
        b = first['body']
        self.assertEqual((b['model'], b['thinking'], b['stream']), ('deepseek-flash', {'type': 'enabled'}, False))
        self.assertEqual(b['messages'][0], {'role': 'system', 'content': 'sys'})
        a = second['body']['messages'][2]
        self.assertEqual(a['reasoning_content'], 'thinking it over')     # DeepSeek: 400 without it
        self.assertEqual(a['tool_calls'][0]['function']['name'], 'bash')
        self.assertEqual(second['body']['messages'][3], {'role': 'tool', 'tool_call_id': 'c1', 'content': '[exit 0] hi'})

    def test_cost_peak_and_off_peak(self):
        self.assertTrue(dc.is_peak(PEAK_T))
        self.assertFalse(dc.is_peak(OFF_T))
        c = self.client()
        peak = c.cost(1000, 800, 100, PEAK_T)       # 800 hit, 200 miss, 100 out
        self.assertAlmostEqual(peak, (800 * 0.006 + 200 * 0.30 + 100 * 1.20) / 1e6)
        self.assertAlmostEqual(c.cost(1000, 800, 100, OFF_T), peak / 2)
        FakeDeepSeek.replies = [(200, reply_text('ok'))]
        r = c.complete('s', [{'role': 'user', 'content': 'x'}], [])
        self.assertEqual((r.usage.input, r.usage.cached, r.usage.output), (1000, 800, 100))
        self.assertAlmostEqual(r.usage.usd, peak)
        self.assertNotIn('tools', FakeDeepSeek.seen[-1]['body'])

    def test_retry_then_error(self):
        FakeDeepSeek.replies = [(429, {'error': 'busy'}), (200, reply_text('ok'))]
        with mock.patch.object(dc, '_backoff', lambda k: 0):
            self.assertEqual(self.client().complete('s', [{'role': 'user', 'content': 'x'}], []).message['content'], 'ok')
            FakeDeepSeek.replies = [(400, {'error': {'message': 'reasoning_content missing'}})]
            with self.assertRaisesRegex(RuntimeError, 'DeepSeek 400.*reasoning_content'):
                self.client().complete('s', [{'role': 'user', 'content': 'x'}], [])

    def test_key_from_env_or_file_and_none(self):
        with self.assertRaisesRegex(RuntimeError, 'DEEPSEEK_API_KEY'):
            dc.DeepSeekClient(base_url=self.base)
        kf = os.path.join(self.root, 'k')
        with open(kf, 'w', encoding='utf-8') as fh:
            fh.write('sk-file\n')
        self.assertEqual(dc.DeepSeekClient(base_url=self.base, api_key_file=kf)._key, 'sk-file')
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-env'}):
            self.assertEqual(dc.DeepSeekClient(base_url=self.base, api_key_file=kf)._key, 'sk-env')
        with self.assertRaisesRegex(ValueError, 'no price'):
            dc.DeepSeekClient(model='deepseek-new', api_key='k')

    def test_runtime_runs_a_turn_through_the_tool_loop(self):
        FakeDeepSeek.replies = [
            (200, reply_text('', tool_calls=[call('c1', 'bash', {'command': 'echo from-deepseek'})])),
            (200, reply_text('', tool_calls=[call('c2', 'end_turn', {'note': 'echoed'})]))]
        rt = rds.DeepSeek(base_url=self.base, max_usd=1.0)
        gate = self.gate()          # R11189: the turn cannot end (and remove its job file) before we read it
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-test'}):
            h = rt.start('i1', 'w', 'run the echo', self.work, self.env)
            job = os.path.join(h['dir'], 'turn-1.job.json')
            with open(job, encoding='utf-8') as fh:
                self.assertNotIn('sk-test', fh.read())   # the key never goes into the job file
            gate.set()
            tele = wait_done(rt, h)
        self.assertTrue(tele['ok'], tele)
        self.assertEqual(rt.mode, 'process')         # the turn ran in its own worker process
        self.assertTrue(rt.turns_survive_restart)
        self.assertNotEqual(h['pid'], os.getpid())
        wait_exit(rt, h)
        self.assertFalse(os.path.exists(job))          # removed once the turn file is there
        self.assertEqual(tele['result'], 'echoed')
        self.assertGreater(tele['cost_usd'], 0)
        self.assertAlmostEqual(tele['context_pct'], round(1000 * 100.0 / 1_000_000, 1))
        self.assertEqual(tele['context_tokens'], 1000)     # R4530: the daemon's rotate_at_tokens reads it
        self.assertEqual(h['agent'], 'deepseek')
        self.assertTrue(h['dir'].endswith(os.path.join('_runtime', 'deepseek', 'i1')), h['dir'])
        self.assertTrue(os.path.isfile(os.path.join(self.root, '_runtime', 'deepseek_spend.jsonl')))
        tool_msg = FakeDeepSeek.seen[1]['body']['messages'][-1]
        self.assertEqual(tool_msg['role'], 'tool')
        self.assertIn('from-deepseek', tool_msg['content'])
        self.assertIn('DeepSeek agent', rt.setup_steps('w', self.work, self.work)[0])

    def test_worker_reports_a_missing_key(self):
        t = wait_done(self.rt(), self.rt().start('i2', 'w', 'hi', self.work, self.env))
        self.assertFalse(t['ok'])
        self.assertIn('DEEPSEEK_API_KEY', t['error'])
        self.assertEqual(FakeDeepSeek.seen, [])

    def rt(self, **kw):
        return rds.DeepSeek(base_url=self.base, **kw)

    def test_keys_and_editor_variables_stay_out_of_the_bash_tool(self):
        names = list(rv.SECRET_ENV) + ['VSCODE_GIT_IPC_HANDLE', 'ELECTRON_RUN_AS_NODE', 'GIT_ASKPASS', 'CLAUDECODE',
                                       'AB_INSTANCE']
        probe = os.path.join(self.root, 'probe.py')
        with open(probe, 'w', encoding='utf-8') as fh:
            fh.write(f'import json, os\nprint(json.dumps({{k: os.environ.get(k) for k in {names!r}}}))\n')
        FakeDeepSeek.replies = [
            (200, reply_text('', tool_calls=[call('c1', 'bash', {'command': f'"{sys.executable}" "{probe}"'})])),
            (200, reply_text('', tool_calls=[call('c2', 'end_turn', {'note': 'probed'})]))]
        askpass = os.path.join(self.root, 'Code', 'resources', 'app', 'extensions', 'git', 'dist', 'askpass.sh')
        outer = dict({k: f'leak-{k}-Zq9val' for k in rv.SECRET_ENV}, VSCODE_GIT_IPC_HANDLE='x',
                     ELECTRON_RUN_AS_NODE='1', GIT_ASKPASS=askpass, CLAUDECODE='1', AB_INSTANCE='outer')
        with mock.patch.dict(os.environ, outer):
            h = self.rt().start('i1', 'w', 'probe', self.work, self.env)
            with open(os.path.join(h['dir'], 'turn-1.job.json'), encoding='utf-8') as fh:
                self.assertNotIn('Zq9val', fh.read())
            t = wait_done(self.rt(), h)
        self.assertTrue(t['ok'], t)                     # the worker itself had the key
        out = FakeDeepSeek.seen[1]['body']['messages'][-1]['content']
        self.assertEqual(json.loads(out.split('\n', 1)[1]), dict({k: None for k in names}, AB_INSTANCE='i1'))
        for f in ('session.json', 'turn-1.json'):
            with open(os.path.join(h['dir'], f), encoding='utf-8') as fh:
                self.assertNotIn('Zq9val', fh.read(), f)

    def test_stop_ends_the_turn_after_the_current_step(self):
        # R9564 / R11189: no race between a sleeping step and the grace. The first step runs until the stop file
        # is there; any later step is a no-op tool call, so the turn only ends when the worker's stop watcher (it
        # polls the file) sees the stop. The grace is effectively infinite; the 'stopped' error (a killed worker
        # leaves 'did not finish', see the next test) shows the stop file ended the turn.
        rt = self.rt(max_steps=1_000_000)
        rt.stop_grace = 3600.0
        stop_file = os.path.join(rt._dir('i3', self.env), 'stop')
        waiter = os.path.join(self.root, 'wait_stop.py')
        with open(waiter, 'w', encoding='utf-8') as fh:
            fh.write('import os, sys, time\nwhile not os.path.exists(sys.argv[1]):\n    time.sleep(0.05)\n')
        FakeDeepSeek.replies = [(200, reply_text('', tool_calls=[call('c1', 'bash', {
            'command': f'"{sys.executable}" "{waiter}" "{stop_file}"'})]))]
        FakeDeepSeek.again = reply_text('', tool_calls=[call('c2', 'noop', {})])
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-test'}):
            h = rt.start('i3', 'w', 'sleep', self.work, self.env)
            while not FakeDeepSeek.seen:             # R11189: no deadline
                time.sleep(0.05)
            self.assertTrue(rt.alive(h))             # the first step waits for the stop file
            rt.stop(h)
            self.assertFalse(rt.alive(h))
        t = rt.telemetry(h)
        self.assertEqual((t['ok'], t['error']), (False, 'stopped'))   # ended by the stop file, not killed

    def test_stop_kills_a_worker_that_does_not_stop(self):
        rt = self.rt()
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-test'}):
            # R5396 / R11189: the worker hangs in its request until tearDown releases the reply, so the tiny grace
            # always runs out and stop kills it (taskkill /T /F or killpg); no race with a delayed reply.
            self.gate()
            rt.stop_grace = 0.5
            h = rt.start('i4', 'w', 'hang', self.work, self.env)
            while not FakeDeepSeek.seen:             # R11189: no deadline
                time.sleep(0.05)
            rt.stop(h)
            while rt.alive(h):                       # the kill may land a moment after taskkill returns
                time.sleep(0.05)
        self.assertIn('did not finish', rt.telemetry(h)['error'])

    def test_turn_numbers_never_reuse_a_failed_or_killed_turn(self):
        env = self.env
        rt = self.rt()
        key = {'DEEPSEEK_API_KEY': 'sk-test'}
        with mock.patch.dict(os.environ, key):
            h1 = rt.start('i1', 'w', 'turn one', self.work, env)
            self.assertTrue(wait_done(rt, h1)['ok'])
        wait_exit(rt, h1)
        h2 = rt.send(h1, 'turn two', self.work, env)        # no key: fails before its first step, leaves turn-2.json
        t2 = wait_done(rt, h2)
        self.assertEqual((h2['turn'], t2['ok']), (2, False))
        self.assertIn('DEEPSEEK_API_KEY', t2['error'])
        wait_exit(rt, h2)
        gate = self.gate()          # R11189: turn three cannot end until released (was a 2 s reply delay)
        with mock.patch.dict(os.environ, key):
            h3 = rt.send(h2, 'turn three', self.work, env)
            self.assertEqual(h3['turn'], 3)
            self.assertTrue(rt.alive(h3))              # not ended by turn 2's file
            with self.assertRaisesRegex(Exception, 'one turn at a time'):
                rt.send(h3, 'turn four', self.work, env)
            gate.set()
            FakeDeepSeek.gate = None
            self.assertTrue(wait_done(rt, h3)['ok'])
            wait_exit(rt, h3)
            with open(os.path.join(h3['dir'], 'turn-4.job.json'), 'w', encoding='utf-8') as fh:
                fh.write('{}')                         # what a killed worker leaves
            h5 = rt.send(h3, 'turn five', self.work, env)
            self.assertEqual(h5['turn'], 5)
            self.assertTrue(wait_done(rt, h5)['ok'])
        wait_exit(rt, h5)
        rt.telemetry(h5)
        with open(os.path.join(h5['dir'], 'session.json'), encoding='utf-8') as fh:
            s = json.load(fh)
        self.assertEqual(s['turn'], 5)
        self.assertEqual([m['content'] for m in s['history'] if m['role'] == 'user'],
                         ['turn one', 'turn three', 'turn five'])
        self.assertEqual([x['n'] for x in rt.turn_history(h5)], [1, 2, 3, 5])   # each turn once, no job rows
        while True:                     # Windows may refuse the delete a moment after the worker exits; R11189: no deadline
            rt._tidy(h5['dir'])
            left = sorted(f for f in os.listdir(h5['dir']) if f.endswith(('.job.json', '.err.txt')))
            if left == ['turn-4.job.json']:
                break
            time.sleep(0.1)

    def test_a_task_can_pick_another_priced_model(self):
        env = dict(self.env, AB_MODEL='deepseek-v4-pro')
        rt = self.rt(prices={'peak': [1, 1, 1], 'off': [1, 1, 1]})
        self.assertIn('deepseek-v4-pro', rt.describe_start('i9', 'w', 'b', self.work, env))
        self.assertIn('deepseek-v4-pro', rt.describe_send({'instance': 'i9'}, 'x', self.work, env))
        with mock.patch.dict(dc.CONTEXT_WINDOWS, {'deepseek-v4-pro': 500_000}):
            opts = rt.worker_options(rt.model_for(env))
        self.assertEqual((opts['model'], opts['window']), ('deepseek-v4-pro', 500_000))
        self.assertNotIn('prices', opts)                # custom prices are for the configured model only
        self.assertEqual(rt.model_for({'AB_MODEL': 'opus'}), 'deepseek-flash')   # another backend's model
        self.assertEqual(rt.model_for({}), 'deepseek-flash')
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-test'}):
            h = rt.start('i1', 'w', 'go', self.work, env)
            t = wait_done(rt, h)
        self.assertTrue(t['ok'], t)
        self.assertIn('deepseek-v4-pro', h['cmd'])
        self.assertEqual(FakeDeepSeek.seen[-1]['body']['model'], 'deepseek-v4-pro')
        self.assertLess(t['cost_usd'], 0.0008)          # list price of v4-pro, not the custom 1 USD / 1M

    def test_worker_home_is_the_test_root(self):
        kd = os.path.join(self.root, '.config', 'brickyard')
        os.makedirs(kd)
        with open(os.path.join(kd, 'deepseek_api_key'), 'w', encoding='utf-8') as fh:
            fh.write('sk-home\n')
        t = wait_done(self.rt(), self.rt().start('i1', 'w', 'hi', self.work, self.env))
        self.assertTrue(t['ok'], t)
        self.assertEqual(FakeDeepSeek.seen[-1]['auth'], 'Bearer sk-home')   # so never the user's real key file

    def test_worker_leaves_the_callers_job_object_when_allowed(self):
        real, flags = subprocess.Popen, []

        def popen(argv, **kw):
            flags.append({k: kw[k] for k in ('creationflags', 'start_new_session') if k in kw})
            if len(flags) == 1:
                raise PermissionError(5, 'the job forbids breakaway')
            return real(argv, **kw)
        rt = self.rt()
        with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'sk-test'}), mock.patch.object(rv.subprocess, 'Popen', popen):
            h = rt.start('i1', 'w', 'hi', self.work, self.env)
        self.assertEqual(flags, [background_kw(breakaway=True), background_kw()])
        self.assertTrue(wait_done(rt, h)['ok'])


# ---------------------------------------------------------------- Vertex / Gemini API key
class FakeResponse:
    status_code = 200
    headers = {}
    text = ''

    def json(self):
        return {'candidates': [{'content': {'parts': [{'text': 'hello'}]}, 'finishReason': 'STOP'}],
                'usageMetadata': {'promptTokenCount': 50, 'candidatesTokenCount': 5}}


def fake_requests(seen):
    def post(url, json=None, timeout=None, headers=None):
        seen.update(url=url, headers=headers, body=json)
        return FakeResponse()
    return types.SimpleNamespace(post=post, exceptions=types.SimpleNamespace(Timeout=TimeoutError,
                                                                              ConnectionError=ConnectionError))


class GeminiTests(NoKeys):
    def test_api_key_mode_sends_the_key_in_a_header(self):
        seen = {}
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'g-key'}), \
                mock.patch.dict(sys.modules, {'requests': fake_requests(seen)}):
            c = gc.GeminiClient()
            r = c.complete('sys', [{'role': 'user', 'content': 'hi'}], [])
        self.assertEqual(c.auth, 'api_key')
        self.assertEqual(seen['url'], 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent')
        self.assertNotIn('g-key', seen['url'])
        self.assertEqual(seen['headers'], {'x-goog-api-key': 'g-key'})
        self.assertEqual(r.message['content'], 'hello')
        self.assertGreater(r.usage.usd, 0)

    def test_key_file_and_missing_credentials(self):
        with self.assertRaisesRegex(RuntimeError, 'GEMINI_API_KEY'):
            gc.GeminiClient()
        with self.assertRaisesRegex(RuntimeError, 'AB_GEMINI_SA_FILE'):
            gc.GeminiClient(auth='vertex')
        with self.assertRaisesRegex(ValueError, 'auth'):
            gc.GeminiClient(auth='oauth')
        kf = os.path.join(self.root, 'gk')
        with open(kf, 'w', encoding='utf-8') as fh:
            fh.write('from-file')
        self.assertEqual(gc.GeminiClient(api_key_file=kf)._api_key, 'from-file')

    def test_runtime(self):
        rt = rgm.Gemini(location='x', project='p')
        self.assertEqual((rt.name, rt.gemini_opts['auth'], rt.project), ('gemini', 'api_key', None))
        self.assertTrue(rt._dir('i1', {'AB_RUNTIME_DIR': self.root}).endswith(os.path.join('gemini', 'i1')))
        self.assertTrue(rt._ledger_path({'AB_RUNTIME_DIR': self.root}).endswith('gemini_spend.jsonl'))
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'g-key'}):
            self.assertEqual(rt._build_client().auth, 'api_key')

    def test_vertex_keeps_to_the_service_account(self):
        policy = {'model': 'gemini-3.8-flash', 'location': 'global', 'project': 'my-proj', 'max_usd': 1}   # no auth
        with mock.patch.dict(os.environ, {'GEMINI_API_KEY': 'g-key'}):
            with self.assertRaisesRegex(RuntimeError, 'no Vertex credentials'):
                rv.Vertex(**policy)._build_client()      # an API key in the env does not switch Vertex over
            c = rv.Vertex(**dict(policy, auth='api_key'))._build_client()
        self.assertEqual(c.auth, 'api_key')
        self.assertTrue(c.url.startswith('https://generativelanguage.googleapis.com/'), c.url)   # no project URL
        rt = rv.Vertex(client=object())
        self.assertTrue(rt._dir('i1', {'AB_RUNTIME_DIR': self.root}).endswith(os.path.join('vertex', 'i1')))
        self.assertTrue(rt._ledger_path({'AB_RUNTIME_DIR': self.root}).endswith('vertex_spend.jsonl'))
        self.assertEqual(rt.mode, 'thread')             # an injected client cannot cross a process boundary
        self.assertEqual(rv.Vertex().mode, 'process')
        self.assertNotIn('auth', rds.DeepSeek().worker_options())
        with self.assertRaises(Exception):
            rv.Vertex(mode='fork')

    def test_turn_file_appears_only_when_complete(self):
        d = os.path.join(self.root, 's')
        agent = rv.VertexAgent(d, None, self.root)

        def half(obj, fh, **kw):
            fh.write('{"ended": tr')
            raise OSError('disk full')
        with mock.patch.object(rv.json, 'dump', half):
            with self.assertRaises(OSError):
                agent._write_turn(1, {'ended': True, 'ok': True, 'turn': 1}, [])
        out = os.path.join(d, 'turn-1.json')
        self.assertFalse(os.path.exists(out))
        agent._write_turn(1, {'ended': True, 'ok': True, 'turn': 1}, [{'kind': 'text', 'text': 'x'}])
        rt = rv.Vertex(client=object(), mode='process')
        handle = {'stop_file': os.path.join(d, 'stop'), 'out': out, 'pid': 1}
        self.assertFalse(rt.alive(handle))
        self.assertTrue(rt.telemetry(handle)['ok'])

    def test_turn_history_lists_each_turn_once(self):
        d = os.path.join(self.root, 's')
        os.makedirs(d)
        for name, data in (('turn-1.job.json', {'text': 'brief'}), ('turn-1.json', {'turn': 1, 'ok': True}),
                           ('turn-2.job.json', {'text': 'wake'}), ('turn-10.json', {'turn': 10, 'ok': False}),
                           ('turn-11.json.tmp', {})):
            with open(os.path.join(d, name), 'w', encoding='utf-8') as fh:
                json.dump(data, fh)
        hist = rv.Vertex(client=object()).turn_history({'dir': d})
        self.assertEqual([(x['n'], x['ok']) for x in hist], [(1, True), (10, False)])
        self.assertEqual(rv.Vertex._next_turn(d), 11)


if __name__ == '__main__':
    unittest.main()
