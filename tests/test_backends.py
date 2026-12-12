"""The DeepSeek backend (R12789): Claude Code (the claude_code adapter) pointed at DeepSeek's Anthropic-compatible
endpoint, replacing the own tool loop of R1544. No model is called and no money is spent: the live tests run the
real `claude` CLI (skipped when none is installed) against a local fake Anthropic endpoint."""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'deepseek'))

from brickyard import adapters, confdir  # noqa: E402
from brickyard.runtime import RuntimeError_, load_runtime  # noqa: E402
import runtime_deepseek as rds  # noqa: E402
import runtime_claude as rc  # noqa: E402

KEY_VARS = ('DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS',
            'AB_ACCOUNT') + rc.ANTHROPIC_CREDENTIALS


class NoKeys(unittest.TestCase):
    """No real credentials from the machine running the tests, and never the user's key files or accounts."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = os.path.realpath(self.tmp.name)
        self._env = mock.patch.dict(os.environ, dict({k: '' for k in KEY_VARS}, USERPROFILE=self.root,
                                                     HOME=self.root, XDG_CONFIG_HOME=os.path.join(self.root, '.config'),
                                                     AB_CONFIG_DIR=os.path.join(self.root, 'abconf')))
        self._env.start()
        for k in KEY_VARS:
            os.environ.pop(k, None)
        self.keyfile = os.path.join(self.root, 'deepseek_api_key')
        self._files = [mock.patch.object(rds, 'API_KEY_FILE', self.keyfile)]
        for p in self._files:
            p.start()

    def tearDown(self):
        for p in self._files:
            p.stop()
        self._env.stop()
        for _ in range(20):     # a CLI that just ended may hold its cwd or a file a moment longer
            try:
                self.tmp.cleanup()
                return
            except OSError:
                time.sleep(0.25)


class DiscoveryTests(NoKeys):
    def test_backend_is_listed_and_loads_without_credentials(self):
        found = {a['folder']: a for a in adapters.discover()}
        self.assertIsNone(found['deepseek']['error'])
        rt = load_runtime(found['deepseek']['adapter'], dict(found['deepseek']['options'], dry_run=True),
                          base_dir=REPO)
        self.assertEqual(rt.name, 'deepseek')
        self.assertTrue(rt.setup_steps('w', self.root, self.root))
        self.assertIn('brickyard', rt.tool_cmds()['ab'])
        self.assertFalse({'gemini', 'vertex'} & set(found))      # R12838: replaced by the acp adapter
        self.assertFalse(os.path.exists(os.path.join(REPO, 'adapters', 'deepseek', 'tool_loop.py')))   # R12789

    def test_old_options_still_load(self):
        """A policy written for the own tool loop (or the Vertex / Gemini adapters) still loads: dropped."""
        rt = rds.DeepSeek(mode='per_turn', dry_run=True, thinking=True, max_usd=10.0, max_steps=40,
                          tool_timeout=120.0, max_output=16384, location='global', auth='vertex',
                          base_url='https://api.deepseek.com', api_key_file=self.keyfile)
        self.assertEqual(rt.api['base_url'], rds.BASE_URL)     # the old OpenAI-format default moves over
        self.assertEqual(rt.api['key_file'], self.keyfile)

    def test_key_and_login_manifests(self):   # read by the VS Code extension's backend picker
        found = {a['folder']: a for a in adapters.discover()}
        for name in ('claude_code', 'codex', 'deepseek', 'acp'):
            self.assertIsNone(found[name]['error'], name)
        key = found['deepseek']['manifest']['api_key']
        self.assertEqual(key['env'], [rds.KEY_ENV])
        # the file the extension writes is the one the runtime reads
        self.assertEqual(os.path.normpath(os.path.expanduser(key['file'])),
                         os.path.normpath(confdir.config_path('deepseek_api_key')))
        self.assertTrue(key['label'] and key['url'].startswith('https://'))
        self.assertEqual(found['codex']['manifest']['login'], {'check': ['login', 'status'], 'command': ['login']})
        self.assertNotIn('api_key', found['acp']['manifest'])    # the agent CLI's own login (R12788)


class EnvTests(NoKeys):
    def rt(self, **kw):
        return rds.DeepSeek(mode='per_turn', **kw)

    def test_key_and_endpoint_go_in_claude_credentials_go_out(self):
        os.environ.update(DEEPSEEK_API_KEY='sk-ds', CLAUDE_CODE_OAUTH_TOKEN='sk-ant-oat-x', ANTHROPIC_API_KEY='sk-ant')
        e = self.rt().child_env({'AB_ACCOUNT': 'work'})
        self.assertEqual(e['ANTHROPIC_BASE_URL'], 'https://api.deepseek.com/anthropic')
        self.assertEqual(e['ANTHROPIC_AUTH_TOKEN'], 'sk-ds')
        for k in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'DEEPSEEK_API_KEY'):
            self.assertNotIn(k, e)
        self.assertEqual(e['ANTHROPIC_MODEL'], 'deepseek-flash[1m]')
        self.assertEqual(e['ANTHROPIC_DEFAULT_HAIKU_MODEL'], 'deepseek-flash')
        self.assertEqual(e['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC'], '1')

    def test_a_selected_claude_account_is_never_passed(self):
        os.environ['DEEPSEEK_API_KEY'] = 'sk-ds'
        acct = {'current': 'work', 'accounts': {'work': {'token': 'sk-ant-oat-work'}}}
        with mock.patch('brickyard.accounts.load', return_value=acct):
            e = self.rt().child_env({})
        self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', e)
        self.assertIsNone(self.rt().account())
        self.assertEqual(self.rt().account_names(), [])

    def test_key_file_when_no_variable(self):
        with open(self.keyfile, 'w', encoding='utf-8') as fh:
            fh.write('sk-file\n')
        self.assertEqual(self.rt().child_env({})['ANTHROPIC_AUTH_TOKEN'], 'sk-file')

    def test_no_key_refuses_to_start(self):
        """Else the CLI would fall back to the ~/.claude login and send it to DeepSeek."""
        with self.assertRaisesRegex(RuntimeError_, 'DeepSeek: no API key.*DEEPSEEK_API_KEY'):
            self.rt().child_env({})

    def test_model(self):
        os.environ['DEEPSEEK_API_KEY'] = 'sk-ds'
        rt = self.rt()
        with mock.patch('brickyard.accounts.model', return_value='claude-opus-5-5'):
            a = rt.build_args('11111111-1111-1111-1111-111111111111', self.root, {}, True)
            self.assertNotIn('--model', a)          # the stored Claude default is not used: ANTHROPIC_MODEL is
            a = rt.build_args('11111111-1111-1111-1111-111111111111', self.root,
                              {'AB_MODEL': 'deepseek-v4-pro[1m]'}, True)
            self.assertEqual(a[a.index('--model') + 1], 'deepseek-v4-pro[1m]')

    def test_resident_supervisor_gets_the_api_option(self):
        os.environ['DEEPSEEK_API_KEY'] = 'sk-ds'
        rt = rds.DeepSeek(dry_run=True)
        self.assertEqual(rt.name, 'deepseek')
        self.assertEqual(rt.protocol_options['api']['base_url'], rds.BASE_URL)
        self.assertEqual(rt.protocol.child_env({})['ANTHROPIC_AUTH_TOKEN'], 'sk-ds')

    def test_the_handle_names_the_agent(self):   # the VS Code extension offers no Open Conversation for it
        os.environ['DEEPSEEK_API_KEY'] = 'sk-ds'
        for mode in ('per_turn', 'resident'):
            rt = rds.DeepSeek(mode=mode, dry_run=True)
            with mock.patch('builtins.print'):
                h = rt.start(rt.new_instance_id(), 'w', 'brief', self.root, {'AB_RUNTIME_DIR': self.root})
            self.assertEqual((h['agent'], h['turn']), ('deepseek', 1), mode)
        rt = rds.DeepSeek(mode='per_turn', dry_run=True)
        with mock.patch('builtins.print'):
            h = rt.send(h, 'go on', self.root, {'AB_RUNTIME_DIR': self.root})
        self.assertEqual((h['agent'], h['turn']), ('deepseek', 2))

    def test_bad_api_option(self):
        with self.assertRaisesRegex(RuntimeError_, 'base_url'):
            rc.ClaudeRuntime(dry_run=True, api={'key_env': 'X'})
        with self.assertRaisesRegex(RuntimeError_, 'unknown keys'):
            rc.ClaudeRuntime(dry_run=True, api={'base_url': 'http://x', 'oops': 1})


# ---------------------------------------------------------------- live: the real claude CLI, a fake endpoint
def sse(model, blocks, stop):
    """An Anthropic Messages stream: `blocks` = [('text', str) | ('tool_use', id, name, input)]."""
    ev = [('message_start', {'type': 'message_start', 'message': {
        'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': model, 'content': [], 'stop_reason': None,
        'stop_sequence': None, 'usage': {'input_tokens': 12, 'output_tokens': 1}}})]
    for i, b in enumerate(blocks):
        if b[0] == 'text':
            ev += [('content_block_start', {'type': 'content_block_start', 'index': i,
                                            'content_block': {'type': 'text', 'text': ''}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': i,
                                            'delta': {'type': 'text_delta', 'text': b[1]}})]
        else:
            ev += [('content_block_start', {'type': 'content_block_start', 'index': i, 'content_block': {
                       'type': 'tool_use', 'id': b[1], 'name': b[2], 'input': {}}}),
                   ('content_block_delta', {'type': 'content_block_delta', 'index': i, 'delta': {
                       'type': 'input_json_delta', 'partial_json': json.dumps(b[3])}})]
        ev.append(('content_block_stop', {'type': 'content_block_stop', 'index': i}))
    ev += [('message_delta', {'type': 'message_delta', 'delta': {'stop_reason': stop, 'stop_sequence': None},
                              'usage': {'output_tokens': 5}}),
           ('message_stop', {'type': 'message_stop'})]
    return ''.join(f'event: {n}\ndata: {json.dumps(d)}\n\n' for n, d in ev).encode('utf-8')


def prompt_texts(body):
    """The text of every user message of a Messages request (string content or text blocks)."""
    for m in body.get('messages') or []:
        c = m.get('content') if m.get('role') == 'user' else None
        if isinstance(c, str):
            yield c
        elif isinstance(c, list):
            yield from (b.get('text') or '' for b in c if isinstance(b, dict) and b.get('type') == 'text')


class FakeAnthropic(http.server.BaseHTTPRequestHandler):
    """Records every request; /v1/messages: a Read tool call when the prompt says READ:<path> and no tool result
    came back yet, else a text answer."""
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(n) if n else b''
        try:
            body = json.loads(raw or b'{}')
        except ValueError:
            body = {}
        FakeAnthropic.seen.append({'path': self.path, 'auth': self.headers.get('Authorization'),
                                   'key': self.headers.get('x-api-key'), 'body': body})
        if not self.path.split('?')[0].endswith('/v1/messages'):
            return self._send(404, 'application/json', b'{"type":"error","error":{"type":"not_found_error"}}')
        text = json.dumps(body.get('messages') or [])
        model = body.get('model') or 'm'
        has_result = '"tool_result"' in text
        path = next((ln.split('READ:', 1)[1].strip() for s in prompt_texts(body) for ln in s.splitlines()
                     if 'READ:' in ln), None)
        if path and not has_result and any(t.get('name') == 'Read' for t in body.get('tools') or []):
            blocks, stop = [('tool_use', 'toolu_1', 'Read', {'file_path': path})], 'tool_use'
        else:
            blocks, stop = [('text', 'pong' if not has_result else 'done reading')], 'end_turn'
        if body.get('stream'):
            return self._send(200, 'text/event-stream', sse(model, blocks, stop))
        content = [{'type': 'text', 'text': b[1]} if b[0] == 'text' else
                   {'type': 'tool_use', 'id': b[1], 'name': b[2], 'input': b[3]} for b in blocks]
        self._send(200, 'application/json', json.dumps({
            'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': model, 'content': content,
            'stop_reason': stop, 'stop_sequence': None, 'usage': {'input_tokens': 12, 'output_tokens': 5}}).encode())

    def _send(self, code, ctype, data):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


CLAUDE = rc.find_exe()


@unittest.skipUnless(CLAUDE, 'no claude CLI installed')
class LiveCliTests(NoKeys):
    """The real Claude Code CLI, started exactly as the adapter starts it, against a fake endpoint."""
    def setUp(self):
        super().setUp()
        FakeAnthropic.seen = []
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeAnthropic)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'
        os.environ.update(DEEPSEEK_API_KEY='sk-deepseek-test', CLAUDE_CODE_OAUTH_TOKEN='sk-ant-oat-must-not-leak',
                          ANTHROPIC_API_KEY='sk-ant-must-not-leak')

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        super().tearDown()

    def assert_only_deepseek_key(self):
        msgs = [s for s in FakeAnthropic.seen if s['path'].split('?')[0].endswith('/v1/messages')]
        self.assertTrue(msgs, FakeAnthropic.seen)
        for s in FakeAnthropic.seen:
            self.assertEqual(s['auth'], 'Bearer sk-deepseek-test', s['path'])
            self.assertNotIn('must-not-leak', json.dumps(s))
        return msgs

    def test_ask(self):
        rt = rds.DeepSeek(mode='per_turn', base_url=self.base, exe=CLAUDE)
        r = rt.ask('say pong', timeout=120)
        self.assertTrue(r['ok'], r)
        self.assertEqual(r['text'], 'pong')
        msgs = self.assert_only_deepseek_key()
        self.assertEqual(msgs[-1]['body']['model'], 'deepseek-flash')

    def test_a_turn_with_a_tool_call(self):
        work = os.path.join(self.root, 'work')
        os.makedirs(work)
        note = os.path.join(work, 'note.txt')
        with open(note, 'w', encoding='utf-8') as fh:
            fh.write('the secret word is heron\n')
        rt = rds.DeepSeek(mode='per_turn', base_url=self.base, exe=CLAUDE)
        h = rt.start(rt.new_instance_id(), 'w', f'READ:{note}\n', work,
                     {'AB_RUNTIME_DIR': os.path.join(self.root, '_runtime'), 'AB_MODEL': 'deepseek-v4-pro[1m]'})
        while rt.alive(h):          # R11189: no deadline, a hang is the suite's outer timeout
            time.sleep(0.1)
        tele = rt.telemetry(h)
        self.assertTrue(tele.get('ok'), (tele, open(h['err'], encoding='utf-8', errors='replace').read()))
        msgs = self.assert_only_deepseek_key()
        main = [m for m in msgs if any(t.get('name') == 'Read' for t in m['body'].get('tools') or [])]
        self.assertEqual(main[0]['body']['model'], 'deepseek-v4-pro')      # [1m] is the CLI's, not sent
        back = json.dumps(main[-1]['body']['messages'])
        self.assertIn('tool_result', back)
        self.assertIn('heron', back)                                      # the CLI really ran Read
        self.assertIn('done reading', tele.get('result') or open(h['out'], encoding='utf-8').read())


if __name__ == '__main__':
    unittest.main()
