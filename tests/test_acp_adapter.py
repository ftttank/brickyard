"""The ACP backend (adapters/acp, R12788). No model is called: the agent is tests/fake_acp_agent.py."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'acp'))

from brickyard import adapters  # noqa: E402
import runtime_acp as racp  # noqa: E402

FAKE = os.path.join(HERE, 'fake_acp_agent.py')


def wait_done(rt, handle):
    while rt.alive(handle):         # no deadline: a hang is the suite's outer timeout
        time.sleep(0.05)
    return rt.telemetry(handle)


class AcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = os.path.realpath(self.tmp.name)
        self.log = os.path.join(self.root, 'acp-calls.jsonl')
        self.work = os.path.join(self.root, 'work')
        self.plan = os.path.join(self.root, 'plans', 'fam')
        os.makedirs(self.work)
        os.makedirs(self.plan)
        self._env = mock.patch.dict(os.environ, {'FAKE_ACP_LOG': self.log, 'DEEPSEEK_API_KEY': 'sk-secret',
                                                 'VSCODE_PID': '1'})
        self._env.start()
        for k in ('FAKE_ACP_NO_LOAD', 'FAKE_ACP_AUTH'):
            os.environ.pop(k, None)
        self.env = {'AB_RUNTIME_DIR': os.path.join(self.root, '_runtime'), 'AB_PLAN_DIR': self.plan,
                    'AB_INSTANCE': 'i1'}

    def tearDown(self):
        self._env.stop()
        for _ in range(20):
            try:
                self.tmp.cleanup()
                return
            except OSError:
                time.sleep(0.25)

    def rt(self, **kw):
        return racp.AcpRuntime(**dict({'command': [sys.executable, FAKE], 'add_dir_args': ['--dirs', '{}'],
                                       'model_args': ['--model', '{}'], 'models': ['m-pro']}, **kw))

    def calls(self):
        with open(self.log, encoding='utf-8') as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def test_discovered(self):
        found = {a['name']: a for a in adapters.discover(REPO)}
        self.assertIn('acp', found)
        self.assertIsNone(found['acp']['error'])

    def test_two_turns_reload_the_same_session(self):
        rt = self.rt()
        h1 = rt.start('i1', 'w', 'brief one', self.work, self.env)
        t1 = wait_done(rt, h1)
        self.assertTrue(t1['ok'], t1)
        self.assertEqual(t1['result'], 'done: brief one')
        self.assertEqual((t1['tokens'], t1['context_tokens'], t1['context_pct'], t1['cost_usd']),
                         (120, 1234, 12.3, 0.01))
        steps = rt.turn_steps(h1, 1)
        kinds = [s['kind'] for s in steps]
        self.assertEqual(kinds, ['tool', 'note', 'tool_result', 'text'])
        self.assertIn('echo hi', steps[0]['text'])
        got = self.calls()
        perm = next(c for c in got if c.get('id') == 900 and c.get('got') == 'response')
        self.assertEqual(perm['result'], {'outcome': {'outcome': 'selected', 'optionId': 'always'}})
        fs = next(c for c in got if c.get('id') == 901 and c.get('got') == 'response')
        self.assertEqual(fs['error']['code'], -32601)
        init = next(c for c in got if c.get('got') == 'initialize')
        self.assertEqual(init['params']['clientCapabilities']['terminal'], False)

        h2 = rt.send(h1, 'wake two', self.work, dict(self.env, AB_MODEL='m-pro'))
        t2 = wait_done(rt, h2)
        self.assertTrue(t2['ok'], t2)
        self.assertEqual(t2['session'], t1['session'])
        self.assertEqual(t2['result'], 'done: wake two')       # the replayed "OLD REPLAY" is not this turn's
        load = [c for c in self.calls() if c.get('got') == 'session/load']
        self.assertEqual(load[0]['params']['sessionId'], t1['session'])
        hist = rt.turn_history(h2)
        self.assertEqual([x['n'] for x in hist], [1, 2])
        self.assertEqual(hist[0]['prompt'], 'brief one')
        self.assertFalse(os.path.exists(os.path.join(h2['dir'], 'turn-2.job.json')))

    def test_argv_model_and_dirs(self):
        rt = self.rt()
        argv = rt.argv(self.work, dict(self.env, AB_MODEL='m-pro'))
        self.assertEqual(argv[-4:], ['--model', 'm-pro', '--dirs', self.plan.replace(os.sep, '/')])
        self.assertNotIn('--model', rt.argv(self.work, dict(self.env, AB_MODEL='claude-opus-5-5')))
        self.assertNotIn('--dirs', rt.argv(self.work, {}))

    def test_no_load_session_gives_a_recap(self):
        os.environ['FAKE_ACP_NO_LOAD'] = '1'
        rt = self.rt()
        h1 = rt.start('i1', 'w', 'first brief', self.work, self.env)
        t1 = wait_done(rt, h1)
        t2 = wait_done(rt, rt.send(h1, 'second', self.work, self.env))
        self.assertTrue(t2['ok'], t2)
        self.assertNotEqual(t2['session'], t1['session'])
        prompts = [c for c in self.calls() if c.get('got') == 'session/prompt']
        text = prompts[-1]['params']['prompt'][0]['text']
        self.assertIn('could not be reloaded', text)
        self.assertIn('first brief', text)
        self.assertTrue(text.endswith('second'))

    def test_keys_and_editor_vars_do_not_reach_the_agent(self):
        rt = self.rt()
        wait_done(rt, rt.start('i1', 'w', 'b', self.work, self.env))
        seen = next(c['env'] for c in self.calls() if 'env' in c)
        self.assertNotIn('DEEPSEEK_API_KEY', seen)
        self.assertNotIn('VSCODE_PID', seen)
        self.assertIn('AB_INSTANCE', seen)          # the daemon's own, for this instance

    def test_vertex_service_account_moves_over(self):
        sa = os.path.join(self.root, 'sa.json')
        with open(sa, 'w', encoding='utf-8') as fh:
            json.dump({'type': 'service_account', 'project_id': 'proj-x'}, fh)
        for k in ('GOOGLE_CLOUD_PROJECT', 'GOOGLE_CLOUD_LOCATION', 'GOOGLE_GENAI_USE_VERTEXAI',
                  'GOOGLE_APPLICATION_CREDENTIALS'):
            os.environ.pop(k, None)
        os.environ['AB_GEMINI_SA_FILE'] = sa
        rt = self.rt(vertex_sa_env='AB_GEMINI_SA_FILE')
        t = wait_done(rt, rt.start('i1', 'w', 'b', self.work, self.env))
        self.assertTrue(t['ok'], t)
        got = self.calls()
        init = next(c for c in got if 'env' in c)
        self.assertEqual(init['google'], {'GOOGLE_GENAI_USE_VERTEXAI': 'true', 'GOOGLE_APPLICATION_CREDENTIALS': sa,
                                          'GOOGLE_CLOUD_PROJECT': 'proj-x', 'GOOGLE_CLOUD_LOCATION': 'global'})
        self.assertNotIn('AB_GEMINI_SA_FILE', init['env'])
        auth = next(c for c in got if c.get('got') == 'authenticate')
        self.assertEqual(auth['params'], {'methodId': 'vertex-ai'})
        # no such file, or the option off: the CLI's own login, no authenticate
        os.environ['AB_GEMINI_SA_FILE'] = os.path.join(self.root, 'missing.json')
        self.assertIsNone(rt.auth_for(self.env))
        os.environ['AB_GEMINI_SA_FILE'] = sa
        self.assertIsNone(self.rt().auth_for(self.env))
        self.assertNotIn('GOOGLE_GENAI_USE_VERTEXAI', self.rt().child_env(self.env))

    def test_login_needed_and_crash_and_missing_command(self):
        os.environ['FAKE_ACP_AUTH'] = '1'
        rt = self.rt()
        t = wait_done(rt, rt.start('i1', 'w', 'b', self.work, self.env))
        self.assertFalse(t['ok'])
        self.assertIn('sign in once', t['error'])
        os.environ.pop('FAKE_ACP_AUTH')
        t = wait_done(rt, rt.start('i2', 'w', 'crash now', self.work, self.env))
        self.assertFalse(t['ok'])
        self.assertIn('agent exited', t['error'])
        rt = self.rt(command=['no-such-acp-agent-xyz', '--acp'])
        t = wait_done(rt, rt.start('i3', 'w', 'b', self.work, self.env))
        self.assertFalse(t['ok'])
        self.assertIn('not found', t['error'])

    def test_stop_cancels_the_prompt(self):
        rt = self.rt()
        h = rt.start('i1', 'w', 'hang please', self.work, self.env)
        while not os.path.exists(self.log) or 'session/prompt' not in open(self.log, encoding='utf-8').read():
            time.sleep(0.05)
        rt.stop(h)
        t = wait_done(rt, h)
        self.assertFalse(t['ok'])
        self.assertEqual(t['error'], 'stopped')
        self.assertTrue(any(c.get('got') == 'session/cancel' for c in self.calls()))

    def test_dry_run(self):
        rt = self.rt(dry_run=True)
        h = rt.start('i1', 'w', 'b', self.work, self.env)
        self.assertTrue(h['dry_run'])
        self.assertIn('(ACP)', h['cmd'])
        self.assertIn('Gemini CLI', racp.AcpRuntime(command='gemini --acp').describe_start(
            'i', 'w', 'b', self.work, {}))


if __name__ == '__main__':
    unittest.main()
