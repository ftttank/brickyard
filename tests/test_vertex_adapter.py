"""Vertex Runtime adapter (R2860): the tool-calling loop, multi-turn resume, budget gate and telemetry,
exercised with a fake ModelClient so no Vertex creds or real spend are needed."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, os.path.join(REPO, 'adapters', 'vertex'))

from brickyard import adapters  # noqa: E402
from brickyard.llm import Budget, MeteredClient, Reply, Usage  # noqa: E402
import runtime_vertex as rv  # noqa: E402


class FakeClient:
    """Returns scripted assistant replies in order; counts tokens so cost is non-zero."""
    model = 'fake-gemini'

    def __init__(self, *replies, usd=0.001):
        self.replies = list(replies)
        self.usd = usd
        self.calls = []

    def estimate_usd(self, system, messages, tools, max_output):
        return self.usd

    def complete(self, system, messages, tools):
        self.calls.append([dict(m) for m in messages])
        msg = self.replies.pop(0) if self.replies else {'role': 'assistant', 'content': 'finished', 'tool_calls': []}
        return Reply(dict(msg), Usage(input=120, cached=0, output=30, usd=self.usd))


def say(text='', *tool_calls):
    return {'role': 'assistant', 'content': text, 'tool_calls': list(tool_calls)}


def call(name, cid='c0', **args):
    return {'id': cid, 'name': name, 'args': args}


class AgentLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, 'work')
        self.sess = os.path.join(self.tmp.name, 'sess')
        os.makedirs(self.work)

    def tearDown(self):
        self.tmp.cleanup()

    def agent(self, client):
        return rv.VertexAgent(self.sess, client, self.work, max_steps=8, tool_timeout=30)

    def test_bash_tool_runs_and_output_comes_back(self):
        fc = FakeClient(say('running', call('bash', command='echo hello-ab')),
                        say('', call('end_turn', note='done the echo')))
        tele = self.agent(fc).run_turn('do the task', rv.BASE_SYSTEM.format(ab='python -m brickyard'))
        self.assertTrue(tele['ended'])
        self.assertTrue(tele['ok'])
        self.assertEqual(tele['result'], 'done the echo')
        self.assertGreater(tele['cost_usd'], 0)
        self.assertGreater(tele['tokens'], 0)
        # the tool result (echo output) was fed back into the model's second call
        second = fc.calls[1]
        self.assertTrue(any(m['role'] == 'tool' and 'hello-ab' in m['content'] for m in second))

    def test_write_then_read_file_tools(self):
        fc = FakeClient(say('', call('write_file', path='note.txt', text='persisted-123')),
                        say('', call('read_file', cid='c1', path='note.txt')),
                        say('', call('end_turn', note='read it back')))
        tele = self.agent(fc).run_turn('write and read', 'sys')
        self.assertTrue(tele['ok'])
        self.assertEqual(open(os.path.join(self.work, 'note.txt'), encoding='utf-8').read(), 'persisted-123')
        third = fc.calls[2]
        self.assertTrue(any(m['role'] == 'tool' and 'persisted-123' in m['content'] for m in third))

    def test_turn_ends_when_model_stops_calling_tools(self):
        fc = FakeClient(say('all done, nothing more to do'))   # no tool calls -> turn ends
        tele = self.agent(fc).run_turn('x', 'sys')
        self.assertTrue(tele['ok'])
        self.assertEqual(tele['result'], 'all done, nothing more to do')

    def test_max_steps_guard(self):
        # always calls a tool, never end_turn
        fc = FakeClient(*[say('', call('bash', command='echo loop')) for _ in range(20)])
        tele = self.agent(fc).run_turn('x', 'sys')
        self.assertFalse(tele['ok'])
        self.assertIn('max_steps', tele['error'])

    def test_multi_turn_resume_from_disk(self):
        fc1 = FakeClient(say('', call('end_turn', note='turn one')))
        rv.VertexAgent(self.sess, fc1, self.work).run_turn('first task', 'sys')
        # a fresh agent (as `send` builds) loads the saved conversation and continues it
        fc2 = FakeClient(say('', call('end_turn', note='turn two')))
        a2 = rv.VertexAgent(self.sess, fc2, self.work)
        self.assertEqual(a2.state['turn'], 1)
        tele = a2.run_turn('second task', 'sys')
        self.assertEqual(tele['turn'], 2)
        # the second model call saw the first turn's history (user 'first task' is present)
        self.assertTrue(any(m.get('content') == 'first task' for m in fc2.calls[0]))

    def test_budget_gate_stops_the_turn(self):
        ledger = os.path.join(self.tmp.name, 'spend.jsonl')
        metered = MeteredClient(FakeClient(say('', call('bash', command='echo hi')), usd=0.05),
                                Budget(ledger, cap_usd=0.0001), max_output=10)
        tele = self.agent(metered).run_turn('x', 'sys')
        self.assertFalse(tele['ok'])
        self.assertIn('budget', tele['error'])


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, 'work')
        os.makedirs(self.work)
        self.env = {'AB_RUNTIME_DIR': os.path.join(self.tmp.name, 'rt'), 'AB_WORKLOAD': 'w'}

    def tearDown(self):
        self.tmp.cleanup()

    def wait_done(self, rt, h):
        while rt.alive(h):              # R11189: no deadline, the suite's outer timeout catches a hang
            time.sleep(0.02)
        return not rt.alive(h)

    def test_start_runs_a_turn_and_telemetry_reads_it(self):
        fc = FakeClient(say('working', call('bash', command='echo started-ok')),
                        say('', call('end_turn', note='finished the item')))
        rt = rv.Vertex(client=fc, ledger=os.path.join(self.tmp.name, 'l.jsonl'))
        inst = rt.new_instance_id()
        h = rt.start(inst, 'w', 'claim and do R1', self.work, self.env)
        self.assertEqual(h['instance'], inst)
        self.assertTrue(self.wait_done(rt, h), 'turn did not finish')
        tele = rt.telemetry(h)
        self.assertTrue(tele['ended'] and tele['ok'])
        self.assertEqual(tele['result'], 'finished the item')
        self.assertIsNone(rt.health(h))

    def test_send_continues_and_rejects_concurrent_turn(self):
        fc = FakeClient(say('', call('end_turn', note='t1')), say('', call('end_turn', note='t2')))
        rt = rv.Vertex(client=fc, ledger=os.path.join(self.tmp.name, 'l.jsonl'))
        inst = rt.new_instance_id()
        h = rt.start(inst, 'w', 'first', self.work, self.env)
        self.assertTrue(self.wait_done(rt, h))
        h2 = rt.send(h, 'second wake', self.work, self.env)
        self.assertEqual(h2['turn'], 2)
        self.assertTrue(self.wait_done(rt, h2))
        self.assertEqual(rt.telemetry(h2)['result'], 't2')

    def test_tool_cmds_and_describe(self):
        rt = rv.Vertex(client=FakeClient())
        self.assertEqual(rt.tool_cmds()['ab'], 'python -m brickyard')
        self.assertIn('vertex', rt.describe_start('i', 'w', 'b', self.work, self.env).lower())

    def test_setup_steps_mention_headless(self):
        steps = rv.Vertex(client=FakeClient()).setup_steps('w', None, self.work)
        self.assertTrue(any('headless' in s.lower() for s in steps))


class ManifestTests(unittest.TestCase):
    def test_discovered_and_resolves(self):
        found = {a['folder']: a for a in adapters.discover()}
        self.assertIn('vertex', found)
        self.assertIsNone(found['vertex']['error'])
        self.assertEqual(found['vertex']['adapter'], 'adapters/vertex/runtime_vertex.py:Vertex')
        self.assertIn('max_usd', found['vertex']['options'])

    def test_loads_via_runtime_loader(self):
        from brickyard.runtime import load_runtime
        rt = load_runtime('adapters/vertex/runtime_vertex.py:Vertex', {'client': None}, base_dir=REPO)
        self.assertEqual(rt.name, 'vertex')


if __name__ == '__main__':
    unittest.main()
