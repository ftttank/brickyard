"""The Codex CLI backend (adapters/codex, R1574, ported from PR #1). No model is called: Codex is tests/fake_codex.py."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'codex'))

from brickyard import adapters  # noqa: E402
from brickyard.winproc import background_kw  # noqa: E402
import runtime_codex as rcx  # noqa: E402

FAKE_CODEX = os.path.join(HERE, 'fake_codex.py')
KEY_VARS = ('DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS',
            'AB_CODEX_EXE', 'CODEX_API_KEY', 'CODEX_HOME')   # R12962: the default home is $CODEX_HOME, never the real one


def wait_done(rt, handle):
    while rt.alive(handle):         # R11189: no deadline, a hang is the suite's outer timeout
        time.sleep(0.05)
    return rt.telemetry(handle)


class NoKeys(unittest.TestCase):
    """No real credentials from the machine running the tests: a home in the temp dir, no key variables."""
    def setUp(self):
        # a killed turn's output file can stay locked for a moment on Windows
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = os.path.realpath(self.tmp.name)
        self._env = mock.patch.dict(os.environ, dict({k: '' for k in KEY_VARS}, USERPROFILE=self.root, HOME=self.root))
        self._env.start()
        for k in KEY_VARS:
            os.environ.pop(k, None)

    def tearDown(self):
        self._env.stop()
        for _ in range(20):     # a worker that just ended may hold its cwd or a file a moment longer
            try:
                self.tmp.cleanup()
                return
            except OSError:
                time.sleep(0.25)


class CodexTests(NoKeys):
    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.root, 'codex-calls.jsonl')
        self.work = os.path.join(self.root, 'work')
        self.fam = os.path.join(self.root, 'proj', '.planning', 'fam')
        os.makedirs(self.work)
        os.makedirs(self.fam)
        self.env = {'AB_RUNTIME_DIR': os.path.join(self.root, '_runtime'), 'AB_INSTANCE': 'i1',
                    'AB_FAMILY_DIR': self.fam, 'AB_PLAN_DIR': self.fam, 'FAKE_CODEX_LOG': self.log}

    def rt(self, **kw):
        return rcx.CodexRuntime(exe=[sys.executable, FAKE_CODEX], **kw)

    def calls(self):
        with open(self.log, encoding='utf-8') as fh:
            return [json.loads(x) for x in fh]

    def test_discovered_and_marked_experimental(self):
        found = {a['folder']: a for a in adapters.discover()}
        self.assertIsNone(found['codex']['error'])
        with open(os.path.join(REPO, 'adapters', 'codex', 'adapter.json'), encoding='utf-8') as fh:
            desc = json.load(fh)['description']
        for word in ('EXPERIMENTAL', 'danger-full-access', 'extra_args'):
            self.assertIn(word, desc)

    def test_two_turns_resume_the_same_thread(self):
        rt = self.rt(model='gpt-5.5-codex')
        askpass = os.path.join(self.root, 'Code', 'resources', 'app', 'extensions', 'git', 'dist', 'askpass.sh')
        with mock.patch.dict(os.environ, {'VSCODE_GIT_IPC_HANDLE': 'x', 'ELECTRON_RUN_AS_NODE': '1',
                                          'GIT_ASKPASS': askpass, 'ENABLE_IDE_INTEGRATION': 'true'}):
            h1 = rt.start('i1', 'w', 'first brief', self.work, self.env)
            t1 = wait_done(rt, h1)
        self.assertTrue(t1['ok'], t1)
        self.assertEqual(t1['result'], 'did: first brief')
        self.assertEqual(t1['tokens'], 1280)
        self.assertIsNone(t1['cost_usd'])
        self.assertIsNone(t1['context_pct'])
        thread = t1['session']
        self.assertTrue(thread and thread != 'i1')
        self.assertEqual(h1['agent'], 'codex')
        h2 = rt.send(h1, 'second wake', self.work, self.env)
        t2 = wait_done(rt, h2)
        self.assertTrue(t2['ok'], t2)
        self.assertEqual(t2['session'], thread)
        first, second = self.calls()
        a1 = first['argv']
        self.assertEqual(a1[:2], ['exec', '--json'])
        self.assertIn('--sandbox', a1)
        self.assertEqual(a1[a1.index('--sandbox') + 1], 'workspace-write')
        self.assertEqual(a1[a1.index('--add-dir') + 1], self.fam.replace(os.sep, '/'))
        self.assertIn('approval_policy="never"', a1)
        self.assertEqual(a1[a1.index('features.memories=false') - 1], '-c')     # R12962: Codex memories off
        self.assertEqual(a1[-1], '-')
        self.assertEqual(first['prompt'], 'first brief')
        for k in ('VSCODE_GIT_IPC_HANDLE', 'ELECTRON_RUN_AS_NODE', 'GIT_ASKPASS', 'ENABLE_IDE_INTEGRATION'):
            self.assertNotIn(k, first['env'])
        a2 = second['argv']
        self.assertEqual(a2[:3], ['exec', 'resume', '--json'])
        self.assertEqual(a2[-2:], [thread, '-'])
        self.assertIn('sandbox_mode="workspace-write"', a2)
        self.assertIn(f'sandbox_workspace_write.writable_roots=["{self.fam.replace(os.sep, "/")}"]', a2)
        self.assertNotIn('--sandbox', a2)
        self.assertEqual(os.path.realpath(second['cwd']), os.path.realpath(self.work))
        hist = rt.turn_history(h2)
        self.assertEqual([x['n'] for x in hist], [1, 2])
        self.assertEqual(hist[1]['prompt'], 'second wake')
        steps = rt.turn_steps(h2, 1)
        self.assertEqual([s['kind'] for s in steps], ['tool', 'tool_result', 'tool', 'text'])

    def test_profile_and_exec_options_go_before_resume(self):
        p = subprocess.run([sys.executable, FAKE_CODEX, 'exec', 'resume', '-p', 'work', 'tid', '-'], input='x',
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)               # the fake is as strict as the real CLI
        self.assertIn("unexpected argument '-p'", p.stderr)
        rt = self.rt(profile='work', extra_args=['--color', 'never'])
        h1 = rt.start('i1', 'w', 'first', self.work, self.env)
        self.assertTrue(wait_done(rt, h1)['ok'])
        t2 = wait_done(rt, rt.send(h1, 'second', self.work, self.env))
        self.assertTrue(t2['ok'], t2)
        first, second = self.calls()
        self.assertEqual(first['argv'][-5:], ['-p', 'work', '--color', 'never', '-'])
        self.assertEqual(second['argv'][:6], ['exec', '-p', 'work', '--color', 'never', 'resume'])
        self.assertEqual(second['argv'].count('-p'), 1)

    def test_a_retried_stream_error_does_not_fail_the_turn(self):
        rt = self.rt()
        h = rt.start('i6', 'w', 'FLAKY network', self.work, self.env)
        t = wait_done(rt, h)
        self.assertEqual((t['ok'], t['error']), (True, None))
        self.assertIn({'kind': 'note', 'text': 'Reconnecting... 1/5'}, rt.turn_steps(h, 1))
        self.assertTrue(rt.turn_history(h)[0]['ok'])
        t = rcx.parse_events('{"type": "error", "message": "quota"}\n{"type": "turn.failed", "error": {}}\n')
        self.assertEqual((t['ok'], t['error']), (False, 'quota'))
        t = rcx.parse_events('{"type": "error", "message": "stream lost"}\n')     # no end event
        self.assertEqual((t['ended'], t['error']), (False, 'stream lost'))

    def test_failed_and_crashed_turns(self):
        rt = self.rt()
        t = wait_done(rt, rt.start('i2', 'w', 'please FAIL', self.work, self.env))
        self.assertEqual((t['ok'], t['error']), (False, 'model refused'))
        t = wait_done(rt, rt.start('i3', 'w', 'CRASH now', self.work, self.env))
        self.assertFalse(t['ok'])
        self.assertIn('something broke', t['error'])

    def test_editor_and_session_variables_do_not_reach_codex(self):
        rt = self.rt()
        ext = os.path.join(self.root, 'Code', 'resources', 'app', 'extensions', 'git', 'dist')
        outer = {'GIT_ASKPASS': os.path.join(ext, 'askpass.sh'), 'GIT_EDITOR': f'"{os.path.join(ext, "git-editor.sh")}"',
                 'ENABLE_IDE_INTEGRATION': 'true', 'TERM_PROGRAM': 'vscode', 'TERM_PROGRAM_VERSION': '1.99.0',
                 'VSCODE_GIT_IPC_HANDLE': 'x', 'CLAUDECODE': '1', 'CODEX_THREAD_ID': 't', 'CODEX_HOME': 'h',
                 'AB_INSTANCE': 'outer'}
        with mock.patch.dict(os.environ, outer):
            e = rt.child_env(self.env)
        for k in ('GIT_ASKPASS', 'ENABLE_IDE_INTEGRATION', 'TERM_PROGRAM', 'TERM_PROGRAM_VERSION',
                  'VSCODE_GIT_IPC_HANDLE', 'CLAUDECODE', 'CODEX_THREAD_ID'):
            self.assertNotIn(k, e)
        # R12962: the user's own home by default ($CODEX_HOME, else ~/.codex); 'private' = brickyard's own (R12787)
        self.assertEqual((e['GIT_EDITOR'], e['CODEX_HOME'], e['AB_INSTANCE']), ('true', 'h', 'i1'))
        self.assertEqual(rt.child_env(self.env)['CODEX_HOME'], os.path.join(self.root, '.codex'))
        private = os.path.join(self.root, '.config', 'brickyard', 'codex-home')
        with mock.patch.dict(os.environ, outer):
            self.assertEqual(self.rt(codex_home='user').child_env(self.env)['CODEX_HOME'], 'h')
            self.assertEqual(self.rt(codex_home='private').child_env(self.env)['CODEX_HOME'], private)
        self.assertIn(private, self.rt(codex_home='private').login_hint())
        with mock.patch.dict(os.environ, {'GIT_ASKPASS': '/usr/local/bin/my-askpass'}):
            self.assertEqual(rt.child_env(self.env)['GIT_ASKPASS'], '/usr/local/bin/my-askpass')   # the user's own

    def test_only_allowed_variables_reach_codex(self):
        outer = {'SOME_NEW_BACKEND_TOKEN': 's', 'AWS_SECRET_ACCESS_KEY': 'a', 'MY_TOOL_HOME': 'm', 'LC_ALL': 'C',
                 'HTTPS_PROXY': 'http://p:1', 'AB_ACCOUNTS': 'x'}
        with mock.patch.dict(os.environ, outer):
            e = self.rt().child_env(self.env)
            e2 = self.rt(env_allow=['my_tool_*']).child_env(self.env)
            self.assertTrue(wait_done(self.rt(), self.rt().start('i9', 'w', 'go', self.work, self.env))['ok'])
        for k in ('SOME_NEW_BACKEND_TOKEN', 'AWS_SECRET_ACCESS_KEY', 'MY_TOOL_HOME'):
            self.assertNotIn(k, e)
        for k in ('PATH', 'LC_ALL', 'HTTPS_PROXY', 'AB_ACCOUNTS', 'AB_FAMILY_DIR', 'PYTHONPATH'):
            self.assertIn(k, e)
        self.assertEqual(e2['MY_TOOL_HOME'], 'm')
        self.assertNotIn('SOME_NEW_BACKEND_TOKEN', self.calls()[0]['env'])

    def test_plan_usage_read_from_the_session_log(self):
        rt = self.rt()
        h = rt.start('i10', 'w', 'go', self.work, self.env)
        t = wait_done(rt, h)
        self.assertTrue(os.path.isdir(rt.home()))
        self.assertEqual((t['plan_usage_pct'], t['plan_usage_resets_t']), (42.0, 1765290000.0))
        self.assertEqual(t['plan_usage_windows']['five_hour'], {'pct': 42.0, 'resets_t': 1765290000.0})
        week = t['plan_usage_windows']['seven_day']   # resets_in_seconds counts from the line's timestamp
        self.assertEqual((week['pct'], week['resets_t']), (7.0, rcx._iso_t('2026-12-09T10:00:00Z') + 3600))
        t = wait_done(rt, rt.start('i11', 'w', 'LIMIT', self.work, self.env))
        self.assertEqual((t['ok'], t['plan_usage_pct'], t['error_kind']), (False, 100.0, 'plan_limit'))
        self.assertIn('hit your usage limit', t['error'])          # the daemon's hit_plan_limit text stays
        self.assertIsNone(rcx.rate_limits_of('{"type": "event_msg", "payload": {"type": "token_count"}}'))

    def test_plan_usage_of_a_real_cli_line(self):
        # the shape Codex CLI 0.175.0 writes on a free ChatGPT plan: one 30-day window, secondary null
        rl = {'limit_id': 'codex', 'limit_name': None,
              'primary': {'used_percent': 3.0, 'window_minutes': 43200, 'resets_at': 1799454272},
              'secondary': None, 'credits': {'has_credits': False, 'unlimited': False, 'balance': None},
              'individual_limit': None, 'spend_control_reached': None, 'plan_type': 'free',
              'rate_limit_reached_type': None}
        line = lambda r: json.dumps({'timestamp': '2026-12-10T00:24:38.869Z', 'ordinal': 27, 'type': 'event_msg',
                                     'payload': {'type': 'token_count', 'info': {}, 'rate_limits': r}})
        self.assertEqual(rcx.rate_limits_of(line(rl)), {'pct': 3.0, 'resets_t': 1799454272.0,
                                                         'windows': {'thirty_day': {'pct': 3.0,
                                                                                    'resets_t': 1799454272.0}}})
        self.assertEqual(rcx.rate_limits_of(line(dict(rl, rate_limit_reached_type='primary')))['pct'], 100.0)

    def test_failures_are_classified(self):
        rt = self.rt()
        t = wait_done(rt, rt.start('i12', 'w', 'NOAUTH', self.work, self.env))
        self.assertEqual((t['ok'], t['error_kind']), (False, 'auth'))
        self.assertIn('not logged in', t['error'])
        self.assertIn(rt.home(), t['error'])                      # says how to log in, into which home
        self.assertIn('401 Unauthorized', t['error'])
        for text, kind in (('error sending request for url (https://chatgpt.com/backend-api/codex/responses)',
                            'network'),
                           ('invalid peer certificate: UnknownIssuer', 'certificate'),
                           ("The 'gpt-9' model is not supported when using Codex with a ChatGPT account.", 'model'),
                           ('model refused', None)):
            self.assertEqual(rcx.classify_error(text), kind, text)

    def test_other_backends_keys_do_not_reach_codex(self):
        rt = self.rt()
        keys = {'DEEPSEEK_API_KEY': 'd', 'GEMINI_API_KEY': 'g', 'GOOGLE_API_KEY': 'o', 'AB_GEMINI_SA_FILE': 's',
                'AB_GEMINI_SECRETS': 'x', 'CODEX_API_KEY': 'c'}
        with mock.patch.dict(os.environ, keys):
            e = rt.child_env(self.env)
            self.assertTrue(wait_done(rt, rt.start('i8', 'w', 'go', self.work, self.env))['ok'])
        seen = self.calls()[0]['env']
        for k in ('DEEPSEEK_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS'):
            self.assertNotIn(k, e)
            self.assertNotIn(k, seen)
        self.assertEqual(e['CODEX_API_KEY'], 'c')        # Codex's own key stays
        self.assertIn('CODEX_API_KEY', seen)

    def test_launch_leaves_the_callers_job_object_when_allowed(self):
        real, flags = subprocess.Popen, []

        def popen(argv, **kw):
            flags.append({k: kw[k] for k in ('creationflags', 'start_new_session') if k in kw})
            if len(flags) == 1:
                raise PermissionError(5, 'the job forbids breakaway')
            return real(argv, **kw)
        rt = self.rt()
        with mock.patch.object(rcx.subprocess, 'Popen', popen):
            h = rt.start('i7', 'w', 'go', self.work, self.env)
        self.assertEqual(flags, [background_kw(breakaway=True), background_kw()])
        self.assertTrue(wait_done(rt, h)['ok'])

    def test_stop_ends_a_running_turn(self):
        rt = self.rt()
        h = rt.start('i4', 'w', 'SLOW one', self.work, self.env)
        time.sleep(0.5)
        self.assertTrue(rt.alive(h))
        rt.stop(h)
        while rt.alive(h):              # R11189: no deadline
            time.sleep(0.1)
        self.assertFalse(rt.telemetry(h)['ok'])

    def test_finished_reads_only_the_tail(self):
        rt = self.rt()
        out = os.path.join(self.root, 'turn-1.jsonl')
        filler = json.dumps({'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'x' * 200}}) + '\n'
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write('{"type": "turn.completed"}\n' + filler * 100)   # an end event far from the end: not seen
        self.assertFalse(rt._finished({'out': out}))
        with open(out, 'a', encoding='utf-8') as fh:
            fh.write('{"type": "turn.completed", "usage": {}}\n')
        self.assertTrue(rt._finished({'out': out}))

    def test_prices_give_a_cost(self):
        rt = self.rt(prices={'input': 1.0, 'cached_input': 0.1, 'output': 8.0})
        t = wait_done(rt, rt.start('i5', 'w', 'go', self.work, self.env))
        self.assertAlmostEqual(t['cost_usd'], (200 * 1.0 + 1000 * 0.1 + 80 * 8.0) / 1e6)

    def test_dry_run_and_bad_sandbox(self):
        rt = rcx.CodexRuntime(exe='codex', dry_run=True)
        text = rt.describe_start('i1', 'w', 'b', self.work, self.env)
        self.assertIn('exec --json --sandbox workspace-write', text)
        with self.assertRaises(Exception):
            rcx.CodexRuntime(exe='codex', sandbox='yolo')

    def test_finds_the_cli_of_the_vscode_extension(self):
        home = os.path.join(self.root, 'home')
        name = 'codex.exe' if os.name == 'nt' else 'codex'

        def ext(root, ver):
            d = os.path.join(home, root, 'extensions', f'openai.chatgpt-{ver}-win32-x64', 'bin', 'windows-x86_64')
            os.makedirs(d)
            open(os.path.join(d, name), 'w').close()
        ext('.vscode', '26.1001.1')
        ext('.vscode', '26.1117.41037')
        with mock.patch.dict(os.environ, {'USERPROFILE': home, 'HOME': home, 'PATH': self.root}):
            self.assertIn('openai.chatgpt-26.1117.41037', rcx.find_exe())
            ext('.vscode-insiders', '26.1200.1')
            self.assertIn('.vscode-insiders', rcx.find_exe())
            ext('.vscode-server', '26.1300.1')
            self.assertIn('.vscode-server', rcx.find_exe())


if __name__ == '__main__':
    unittest.main()
