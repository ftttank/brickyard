"""Resident runtime: the per-instance supervisor (HTTP on 127.0.0.1), ResidentRuntime, the daemon driving it
(start / wake / stop, re-attach after a restart, a dead resident process), the console's attach and sessions
view, and the Claude protocol against a fake CLI. Zero tokens: the agent child is a small Python script
(tests/fake_resident.py, tests/fake_claude_child.py); no real agent is ever started. Every process a test
starts is stopped by that test.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import http.client
import json
import os
import sys
import tempfile
import time
import unittest

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, 'src')
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, 'adapters', 'claude_code'))

from brickyard.board import Board  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.procs import pid_alive  # noqa: E402
from brickyard import resident  # noqa: E402
from brickyard.resident import (ResidentRuntime, kill_tree, same_process)  # noqa: E402


def request(port, method, path, body=None):
    """The test's calls to the supervisor wait for its answer, however long (R11189: no socket deadline)."""
    return resident.request(port, method, path, body, timeout=None)
from polfile import write_policy  # noqa: E402

ECHO = os.path.join(HERE, 'fake_resident.py') + ':EchoProtocol'
FAKE_CLAUDE = os.path.join(HERE, 'fake_claude_child.py') + ':FakeClaudeProtocol'
T0 = 1_800_000_000.0


def wait_until(fn, step=0.05):
    """Until fn() is true -> its value. R11189: no deadline, a hang is the suite's outer timeout."""
    while True:
        v = fn()
        if v:
            return v
        time.sleep(step)


def release(path):
    """Create the gate file a fake resident waits for (fake_resident.wait_for)."""
    with open(path, 'w', encoding='utf-8'):
        pass


def read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def raw(port, method, path, body=b'', headers=None):
    c = http.client.HTTPConnection('127.0.0.1', port)      # R11189: no deadline
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, json.loads(r.read() or b'{}')
    finally:
        c.close()


class ResidentBase(unittest.TestCase):
    protocol = ECHO
    protocol_options = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.wd = os.path.join(self.tmp.name, 'wd')
        os.makedirs(self.wd)
        self.handles = []
        self.rt = self.runtime()

    def runtime(self, **kw):
        # R11656: http_timeout 3600, not the 5 s default: under the loaded full suite a slow /health answer
        # became Unreachable, so alive() read False before the turn ended and health() said ok None.
        opts = dict(protocol_spec=self.protocol, protocol_options=self.protocol_options, ports=0,
                    log_dir=os.path.join(self.tmp.name, 'logs'), stop_grace=3, stop_wait=5, http_timeout=3600)
        opts.update(kw)
        return ResidentRuntime(**opts)

    def tearDown(self):
        for h in self.handles:
            try:
                self.rt.stop(h)
            except Exception:
                pass
            for k in ('supervisor_pid', 'child_pid'):
                if same_process(h.get(k), h.get(k.replace('_pid', '_ctime'))):
                    kill_tree(h[k])
            for k in ('supervisor_pid', 'child_pid'):
                if h.get(k):
                    wait_until(lambda: not same_process(h[k], h.get(k.replace('_pid', '_ctime'))))
        self.tmp.cleanup()

    def start(self, inst='inst-1', brief='hello brief', rt=None):
        h = (rt or self.rt).start(inst, 'wl', brief, self.wd, {'AB_INSTANCE': inst, 'AB_WORKLOAD': 'wl'})
        self.handles.append(h)
        return h

    def settle(self, h, rt=None):
        rt = rt or self.rt
        wait_until(lambda: not rt.alive(h))
        return rt.telemetry(h)


# ====================================================================== the daemon over resident instances
SPEC = """# fam

## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | {desired} | 1 | | |
"""


class DaemonResidentTests(ResidentBase):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp.name, 'proj')
        self.fam = os.path.join(self.root, '.planning', 'fam')
        os.makedirs(self.fam)
        os.makedirs(os.path.join(self.root, '.planning', 'fam--scripts'))
        self.write_spec('running')
        write_policy(self.fam, {'max_total': 2, 'usd_per_day': 10.0,
                                'scale_by_backlog': False})   # Desired = warm count
        self.now = T0
        self.board = Board(os.path.join(self.fam, '_board'), clock=lambda: self.now)
        self.board.ensure()
        # R7216: an instance starts only with a ready item, which the daemon claims for it (preclaim)
        self.item = self.board.post('request', 'scripts', 'user', 'fix the mirror script')
        self.rt = self.runtime(log_dir=None)    # logs under <family>/_runtime/echo/<instance>/, as in real use

    def tearDown(self):
        self.handles += [r['handle'] for r in Registry(self.fam).instances.values()]
        super().tearDown()

    def write_spec(self, desired):
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC.format(desired=desired))

    def tick(self, rt=None):
        self.now += 60
        return tick(self.fam, rt or self.rt, now=self.now)

    def only(self, hold=True):
        """The one live instance. R5253 (one task per instance is fixed): `hold` gives it an item to hold
        first, so its turn ending does not end it and the test can go on with it."""
        recs = [r for r in Registry(self.fam).instances.values() if r['state'] not in ('stopped', 'failed')]
        self.assertEqual(len(recs), 1, recs)
        if hold and not any(i['state'] == 'claimed' and i.get('instance') == recs[0]['id']
                            for i in self.board.fold().values()):
            rid = self.board.post('request', 'scripts', 'user', f'held by {recs[0]["id"]}')['id']
            self.board.claim(rid, 'scripts', recs[0]['id'])
        return recs[0]

    @pytest.mark.always
    def test_start_wake_stop_through_the_port(self):
        acts = self.tick()
        self.assertIn('start', [a['action'] for a in acts])
        rec = self.only(hold=False)
        item = self.item         # claimed for it at the start (R7216), held over its first turn's end
        self.assertEqual(self.board.fold()[item['id']].get('instance'), rec['id'])
        h = rec['handle']
        for k in ('port', 'supervisor_pid', 'child_pid'):       # registry fields
            self.assertEqual(rec[k], h[k])
        self.assertTrue(os.path.isfile(os.path.join(self.fam, '_runtime', 'echo', rec['id'], 'turn-1.jsonl')))
        self.settle(h)
        acts = self.tick()
        end = [a for a in acts if a['action'] == 'turn_end'][0]
        self.assertEqual((end['ok'], end['cost_usd']), (True, 0.25))
        self.assertEqual(Registry(self.fam).spent_on(time.strftime('%Y-%m-%d', time.localtime(self.now))), 0.25)
        self.board.note(item['id'], 'go on', by='user')   # a wake for the holder (R5216: new work wakes nobody)
        acts = self.tick()
        send = [a for a in acts if a['action'] == 'send'][0]
        self.assertIn(f'127.0.0.1:{rec["port"]}/turn', send['cmd'])
        rec = self.only()
        self.assertEqual((rec['turn']['n'], rec['supervisor_pid'], rec['child_pid']),
                         (2, h['supervisor_pid'], h['child_pid']))      # same processes, one more turn
        self.settle(rec['handle'])
        self.assertIn('fix the mirror script', read(os.path.join(h['dir'], 'turn-2.prompt.md')))
        self.tick()
        self.board.cancel(item['id'], 'ui', reason='done elsewhere')   # pause needs no ready work
        self.write_spec('paused')
        acts = self.tick()
        self.assertIn('stop', [a['action'] for a in acts])
        rec = Registry(self.fam).instances[rec['id']]
        self.assertEqual(rec['state'], 'stopped')
        wait_until(lambda: not pid_alive(h['supervisor_pid']) and not pid_alive(h['child_pid']))

    @pytest.mark.always
    def test_daemon_restart_reattaches_without_a_second_start(self):
        self.tick()
        rec = self.only()
        rt2 = self.runtime(log_dir=None)          # a new daemon process: nothing in memory, only the registry
        self.settle(rec['handle'], rt2)
        acts = self.tick(rt2)
        self.assertNotIn('start', [a['action'] for a in acts])
        self.assertIn('turn_end', [a['action'] for a in acts])
        nxt = self.board.post('request', 'scripts', 'user', 'next thing')['id']
        self.board.claim(nxt, 'scripts', rec['id'])
        self.board.note(nxt, 'go on', by='user')          # a wake for the holder (R5216: new work wakes nobody)
        self.tick(rt2)
        rec2 = self.only()
        self.assertEqual((rec2['id'], rec2['turn']['n'], rec2['supervisor_pid']), (rec['id'], 2, rec['supervisor_pid']))
        self.settle(rec2['handle'], rt2)
        self.assertEqual(rt2.telemetry(rec2['handle'])['result'],
                         'echo: ' + read(os.path.join(rec['handle']['dir'], 'turn-2.prompt.md')))

# ====================================================================== the Claude protocol
class ClaudeResidentTests(ResidentBase):
    protocol = FAKE_CLAUDE
    protocol_options = {'exe': 'C:/bin/claude.exe'}

    @pytest.mark.always
    def test_protocol_against_a_fake_cli(self):
        sid = '11111111-2222-3333-4444-555555555555'
        h = self.start(sid, brief='first brief')
        t1 = self.settle(h)
        self.assertEqual((t1['ok'], t1['result'], t1['session'], t1['model']),
                         (True, 'got: first brief', sid, 'fake-model-1'))
        self.assertEqual((t1['cost_usd'], t1['context_pct'], t1['plan_usage_pct']), (0.1, 10.0, 10.0))
        h = self.rt.send(h, 'line one\nline "two" ü', self.wd, {})
        t2 = self.settle(h)
        self.assertEqual(t2['result'], 'got: line one\nline "two" ü')
        self.assertEqual((t2['cost_usd'], t2['context_pct'], t2['model']), (0.1, 20.0, 'fake-model-1'))
        h = self.rt.send(h, 'PERMISSION please', self.wd, {})
        self.assertEqual(self.settle(h)['result'], 'got: host said error')   # refused at once, turn ends
        self.assertTrue(self.rt.health(h)['ok'])


if __name__ == '__main__':
    unittest.main()
