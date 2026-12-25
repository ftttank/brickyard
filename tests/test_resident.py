"""Resident runtime: the per-instance supervisor (HTTP on 127.0.0.1), ResidentRuntime, the daemon driving it
(start / wake / stop, re-attach after a restart, a dead resident process), the console's attach and sessions
view, and the Claude protocol against a fake CLI. Zero tokens: the agent child is a small Python script
(tests/fake_resident.py, tests/fake_claude_child.py); no real agent is ever started. Every process a test
starts is stopped by that test.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import glob
import http.client
import json
import os
import socket
import sys
import tempfile
import time
import unittest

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
from brickyard.resident import (HEADER, ResidentRuntime, kill_tree, parse_ports,  # noqa: E402
                                 same_process)


def request(port, method, path, body=None):
    """The test's calls to the supervisor wait for its answer, however long (R11189: no socket deadline)."""
    return resident.request(port, method, path, body, timeout=None)
from brickyard.runtime import RuntimeError_  # noqa: E402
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


# ====================================================================== supervisor + ResidentRuntime
class SupervisorTests(ResidentBase):
    def test_supervisor_is_a_direct_child_so_a_spared_tree_kill_keeps_it(self):
        """R10901: under a Windows venv the supervisor ran behind the venv's python.exe launcher; the watchdog
        spared the supervisor but ended the launcher, whose job then ended the supervisor. Started with the base
        interpreter it is this process's own child, and the watchdog's kill list (tree minus the spared
        supervisor) holds nothing of the instance."""
        from brickyard.daemon import watchdog
        from brickyard.procs import ProcTable
        h = self.start()
        table = ProcTable.read()
        self.assertEqual(table.rows[h['supervisor_pid']]['ppid'], os.getpid())
        doomed = set(watchdog.tree_pids(os.getpid(), spare={h['supervisor_pid']}, table=table))
        self.assertFalse(doomed & {h['supervisor_pid'], h['child_pid']})
        self.assertFalse(any(table.rows.get(p, {}).get('ppid') in doomed - {os.getpid()}
                             for p in (h['supervisor_pid'], h['child_pid'])))

    def test_endpoints_turns_and_files(self):
        h = self.start()
        self.assertTrue(h['port'] and h['supervisor_pid'] and h['child_pid'])
        self.assertNotEqual(h['supervisor_pid'], h['child_pid'])
        t1 = self.settle(h)
        self.assertEqual((t1['ok'], t1['result'], t1['cost_usd'], t1['turn']), (True, 'echo: hello brief', 0.25, 1))
        code, hl = request(h['port'], 'GET', '/health')
        self.assertEqual(code, 200)
        self.assertEqual((hl['instance'], hl['child_alive'], hl['busy'], hl['turn'], hl['child_pid'], hl['pid']),
                         ('inst-1', True, False, 1, h['child_pid'], h['supervisor_pid']))
        # a waited turn returns its telemetry; per-turn cost is the delta of the running total
        code, r = request(h['port'], 'POST', '/turn', {'text': 'second', 'wait': True})
        self.assertEqual((code, r['turn'], r['ended']), (200, 2, True))
        self.assertEqual((r['telemetry']['result'], r['telemetry']['cost_usd'], r['telemetry']['context_pct']),
                         ('echo: second', 0.25, 20.0))
        code, t = request(h['port'], 'GET', '/turn?n=1')
        self.assertEqual(t['telemetry']['result'], 'echo: hello brief')
        code, ev = request(h['port'], 'GET', '/events?since=0')
        lines = [json.loads(e['line']) for e in ev['events']]
        self.assertEqual([x['ev'] for x in lines if x['ev'] != 'ready'], ['work', 'done', 'work', 'done'])
        code, ev2 = request(h['port'], 'GET', f'/events?since={ev["last_seq"] - 1}')
        self.assertEqual(len(ev2['events']), 1)
        d = h['dir']
        for f in ('turn-1.prompt.md', 'turn-1.jsonl', 'turn-1.result.json', 'turn-2.jsonl', 'resident.json',
                  'supervisor.log'):
            self.assertTrue(os.path.exists(os.path.join(d, f)), f)
        self.assertEqual(os.path.dirname(d), os.path.join(self.tmp.name, 'logs'))
        h2 = self.rt.send(dict(h, turn=2), 'ENV', self.wd, {})
        env = json.loads(self.settle(h2)['result'])
        self.assertEqual(env['AB_INSTANCE'], 'inst-1')
        self.assertEqual(os.path.normcase(env['cwd']), os.path.normcase(self.wd))
        self.assertIsNone(env['PYTHONPATH'])            # the supervisor's own import path is not leaked
        self.assertEqual(request(h['port'], 'GET', '/health')[1]['child_pid'], h['child_pid'])   # same process

    def test_agent_hooks_are_served_by_the_supervisor(self):   # R9589: no process per tool call
        h = self.start()
        self.settle(h)
        h2 = self.rt.send(dict(h, turn=1), 'ENV', self.wd, {})
        self.assertEqual(json.loads(self.settle(h2)['result'])['hook_url'], f'http://127.0.0.1:{h["port"]}/hook')
        code, r = request(h['port'], 'POST', '/hook', {'hook_event_name': 'PreToolUse', 'tool_name': 'Edit'})
        self.assertEqual((code, r['hookSpecificOutput']['additionalContext']), (200, 'seen Edit'))
        self.assertEqual(r['pid'], h['supervisor_pid'])            # answered in the supervisor itself
        code, r = request(h['port'], 'POST', '/hook', {'tool_name': 'BOOM'})
        self.assertEqual((code, r), (200, {}))                     # a broken hook lets the call through
        self.assertIn('hook_failed', read(os.path.join(h['dir'], 'supervisor.log')))
        self.assertEqual(raw(h['port'], 'POST', '/hook', b'{}', {})[0], 403)   # the header is still required
        self.assertTrue(self.rt.health(h)['ok'])

    def test_one_turn_at_a_time(self):
        gate = os.path.join(self.tmp.name, 'gate')
        h = self.start(brief=f'GATE {gate}')         # R11189: the turn is held until released (was SLOW 1.5)
        self.assertTrue(self.rt.alive(h))
        code, r = request(h['port'], 'POST', '/turn', {'text': 'more'})
        self.assertEqual(code, 409)
        self.assertIn('one turn at a time', r['error'])
        with self.assertRaises(RuntimeError_):
            self.rt.send(h, 'more', self.wd, {})
        release(gate)
        self.settle(h)
        h = self.rt.send(h, 'more', self.wd, {})
        self.assertEqual(self.settle(h)['result'], 'echo: more')

    def test_child_crash_ends_the_turn_and_health_turns_false(self):
        h = self.start()
        self.settle(h)
        self.assertTrue(self.rt.health(h)['ok'])
        h = self.rt.send(h, 'CRASH now', self.wd, {})
        t = self.settle(h)
        self.assertFalse(t['ok'])
        self.assertIn('agent process exited (code 3)', t['error'])
        hl = self.rt.health(h)
        self.assertEqual((hl['ok'], hl['process'], hl['child_alive']), (False, True, False))
        self.assertIn('exited', hl['error'])
        code, r = request(h['port'], 'POST', '/turn', {'text': 'again'})
        self.assertEqual(code, 503)
        self.rt.stop(h)
        wait_until(lambda: not pid_alive(h['supervisor_pid']))
        hl = self.rt.health(h)
        self.assertEqual((hl['ok'], hl['process']), (False, False))
        self.assertIn('exited (code 3)', self.rt.telemetry(h)['error'])   # read back from turn-2.result.json

    def test_host_and_header_protection(self):
        h = self.start()
        p = h['port']
        body = json.dumps({'text': 'x'}).encode()
        self.assertEqual(raw(p, 'POST', '/turn', body, {'Content-Type': 'application/json'})[0], 403)
        self.assertEqual(raw(p, 'POST', '/stop', b'{}', {HEADER: '0'})[0], 403)
        self.assertEqual(raw(p, 'GET', '/health', headers={'Host': 'evil.example:80'})[0], 403)
        self.assertEqual(raw(p, 'POST', '/turn', body, {'Host': 'evil.example', HEADER: '1'})[0], 403)
        self.assertEqual(raw(p, 'POST', '/turn', b'[1]', {HEADER: '1'})[0], 400)
        self.assertEqual(raw(p, 'POST', '/turn', b'{"text": ""}', {HEADER: '1'})[0], 400)
        self.assertEqual(raw(p, 'GET', '/health', headers={'Host': f'localhost:{p}'})[0], 200)
        self.assertTrue(self.rt.health(h)['ok'])        # nothing above reached the agent or stopped it
        self.assertEqual(request(p, 'GET', '/health')[1]['turn'], 1)
        # bound to loopback only: another local address of this machine gets no answer
        with open(os.path.join(h['dir'], 'resident.json'), encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['host'], '127.0.0.1')
        try:
            lan = socket.gethostbyname(socket.gethostname())
        except OSError:
            lan = '127.0.0.1'
        if not lan.startswith('127.'):
            with self.assertRaises(OSError):
                socket.create_connection((lan, p), timeout=2).close()

    def test_host_requests_are_answered_and_unsolicited_cost_is_carried(self):
        h = self.start(brief='ASK something')
        self.assertEqual(self.settle(h)['result'], 'answered: ASK something')
        h = self.rt.send(h, 'BG work', self.wd, {})
        self.assertEqual(self.settle(h)['cost_usd'], 0.25)
        wait_until(lambda: 'unsolicited_turn' in read(os.path.join(h['dir'], 'supervisor.log')))
        hl = self.rt.health(h)     # R7702: the host can see the agent ran a turn of its own
        self.assertEqual((hl['unsolicited_turns'], hl['unsolicited_busy'], hl['busy']), (1, False, False))
        self.assertEqual((hl['unsolicited_last']['ok'], hl['unsolicited_last']['n']), (True, 1))   # R9960
        self.assertGreaterEqual(hl['unsolicited_t'], self.rt.telemetry(h)['ended_t'])
        h = self.rt.send(h, 'next', self.wd, {})
        t = self.settle(h)
        self.assertEqual((t['cost_usd'], t['unsolicited_usd']), (0.75, 0.5))   # the background turn is billed
        self.assertEqual(self.rt.unreported_usd(h), 0.0)

    def test_cost_of_a_last_turn_of_its_own_can_still_be_read_after_the_stop(self):
        h = self.start(brief='BG work')     # R19758
        wait_until(lambda: self.rt.health(h)['unsolicited_turns'] == 1)
        self.assertEqual(self.rt.unreported_usd(h), 0.5)
        self.rt.stop(h)
        self.assertEqual(self.rt.unreported_usd(h), 0.5)

    def test_the_end_of_a_turn_of_its_own_rings_the_daemon(self):
        """R17952: rotation waits for the agent's background command; the turn it runs when that ends is sent by
        nobody, so its end advances the turn token like one of ours (else the daemon looks an hour later)."""
        rt_dir = os.path.join(self.tmp.name, 'rt')
        os.makedirs(rt_dir)
        h = self.rt.start('inst-1', 'wl', 'BG work', self.wd, {'AB_INSTANCE': 'inst-1', 'AB_RUNTIME_DIR': rt_dir})
        self.handles.append(h)
        wait_until(lambda: self.rt.health(h)['unsolicited_turns'] == 1)
        own_end = self.rt.health(h)['unsolicited_last']['ended_t']
        poke = resident.read_turn_poke(os.path.join(rt_dir, resident.TURN_POKE_FILE))
        self.assertGreaterEqual(int(poke) / 1e9, own_end)

    def test_empty_results_are_not_background_turns(self):
        """R12552: claude's per-failed-agent notification (success, num_turns 0, no cost) is no turn of its own:
        it neither counts in unsolicited_turns nor replaces unsolicited_last; a real one after it still does."""
        h = self.start()
        self.settle(h)
        h = self.rt.send(h, 'BG then NOTIFY', self.wd, {})
        self.settle(h)
        wait_until(lambda: 'notified' in ''.join(read(p) for p in glob.glob(os.path.join(h['dir'], 'turn-*.jsonl'))))
        hl = self.rt.health(h)
        self.assertEqual((hl['unsolicited_turns'], hl['unsolicited_last']['n']), (1, 1))
        self.assertIsNotNone(hl['unsolicited_t'])

    def test_background_jobs_left_running_count_as_busy_once_the_turn_ends(self):
        h = self.start()
        self.settle(h)
        h = self.rt.send(h, 'JOBS start', self.wd, {})
        self.settle(h)
        hl = self.rt.health(h)     # R7737: busy right away, before the agent wakes itself
        self.assertEqual((hl['busy'], hl['unsolicited_busy'], hl['background_jobs']), (False, True, 2))
        self.assertIsNotNone(hl['unsolicited_t'])
        h = self.rt.send(h, 'JOBS0 all done', self.wd, {})
        self.settle(h)
        hl = self.rt.health(h)
        self.assertEqual((hl['unsolicited_busy'], hl['background_jobs']), (False, 0))

    def test_graceful_stop_and_forced_stop(self):
        rt = self.runtime(protocol_options={'exit_delay': 0.3}, stop_grace=3600, stop_wait=3600)
        h = self.start(rt=rt)
        self.settle(h, rt)
        rt.stop(h)                                       # R11189: grace and wait 1h, the exit is not raced
        wait_until(lambda: not pid_alive(h['supervisor_pid']) and not pid_alive(h['child_pid']))
        st = json.loads(read(os.path.join(h['dir'], 'resident.json')))
        self.assertEqual(st['child_exit'], 0)            # it ended by itself when its input closed
        self.assertTrue(st['stopped_t'])
        # an agent that never exits by itself (R11189: 1h, was 30 s against the grace): killed after the grace
        rt2 = self.runtime(protocol_options={'exit_delay': 3600}, stop_grace=0.5)
        h2 = self.start('inst-2', rt=rt2)
        self.settle(h2, rt2)
        rt2.stop(h2)
        wait_until(lambda: not pid_alive(h2['child_pid']) and not pid_alive(h2['supervisor_pid']))

    def test_slow_agent_start_does_not_hold_back_the_port_report(self):
        # R501: the agent does not read stdin for a while and the brief is larger than the pipe buffer, so
        # writing turn 1 blocks. start() must return anyway (it waits for the port only), with turn 1 open.
        gate = os.path.join(self.tmp.name, 'gate')
        rt = self.runtime(protocol_options={'start_gate': gate})     # R11189: held until released (was 8 s)
        brief = 'big ' + 'x' * 300000
        h = self.start(brief=brief, rt=rt)
        code, hl = request(h['port'], 'GET', '/health')
        self.assertEqual((code, hl['busy'], hl['turn'], hl['child_alive'], hl['events']), (200, True, 1, True, 0))
        self.assertNotIn('first_turn_sent', read(os.path.join(h['dir'], 'supervisor.log')))
        self.assertTrue(rt.alive(h))                     # the daemon sees a turn in flight, not an ended one
        self.assertTrue(rt.health(h)['ok'])
        self.assertEqual(rt.telemetry(h), {'ended': False})
        self.assertEqual(request(h['port'], 'POST', '/turn', {'text': 'more'})[0], 409)
        release(gate)
        wait_until(lambda: not rt.alive(h))
        t = rt.telemetry(h)
        self.assertEqual((t['ok'], t['turn'], t['result']), (True, 1, 'echo: ' + brief))
        self.assertIn('first_turn_sent', read(os.path.join(h['dir'], 'supervisor.log')))

    def test_stop_while_the_first_turn_is_still_being_written(self):
        # R11189: the agent never starts reading (a gate never released; was a 120 s delay), no bound on stop()
        rt = self.runtime(protocol_options={'start_gate': os.path.join(self.tmp.name, 'never')})
        h = self.start(brief='x' * 300000, rt=rt)
        rt.stop(h)
        # stop() waits only stop_wait (5s) for the supervisor; its 2s stdin-lock wait + taskkill can take longer
        # under load, so poll for the kill instead of asserting right after stop() returns
        wait_until(lambda: not pid_alive(h['child_pid']))
        wait_until(lambda: not pid_alive(h['supervisor_pid']))
        self.assertIn('stdin_busy', read(os.path.join(h['dir'], 'supervisor.log')))
        self.assertFalse(rt.telemetry(h)['ok'])          # turn 1 is closed with an error, not left open

    def test_start_failures(self):
        rt = self.runtime(protocol_options={'python': os.path.join(self.tmp.name, 'no-such-python.exe')})
        with self.assertRaises(RuntimeError_) as cm:
            rt.start('inst-x', 'wl', 'b', self.wd, {})
        self.assertIn('could not start the agent', str(cm.exception))
        h = self.start('inst-y')
        with self.assertRaises(RuntimeError_) as cm:
            self.rt.start('inst-y', 'wl', 'b', self.wd, {})
        self.assertIn('already has a resident process', str(cm.exception))
        with self.assertRaises(RuntimeError_):
            self.runtime(ports='80-90')
        self.assertTrue(self.rt.health(h)['ok'])

    def test_port_range(self):
        self.assertEqual(parse_ports('47200-47202'), [47200, 47201, 47202])
        self.assertEqual(parse_ports([47300, 47300]), [47300])
        self.assertEqual(parse_ports(0), [0])
        lo = free_pair()
        rt = self.runtime(ports=f'{lo}-{lo + 1}')
        a, b = self.start('inst-a', rt=rt), self.start('inst-b', rt=rt)
        self.assertEqual(sorted([a['port'], b['port']]), [lo, lo + 1])
        with self.assertRaises(RuntimeError_) as cm:
            rt.start('inst-c', 'wl', 'b', self.wd, {})
        self.assertIn('no free port', str(cm.exception))


def free_pair():
    for lo in range(47600, 47900, 2):
        socks = []
        try:
            for p in (lo, lo + 1):
                s = socket.socket()
                s.bind(('127.0.0.1', p))
                socks.append(s)
            return lo
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
    raise unittest.SkipTest('no two free adjacent ports')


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

    def test_dead_supervisor_marks_failed_then_a_replacement_starts(self):
        self.tick()
        rec = self.only()
        self.settle(rec['handle'])
        self.tick()
        kill_tree(rec['supervisor_pid'])          # started by this test's daemon
        wait_until(lambda: not pid_alive(rec['supervisor_pid']))
        wait_until(lambda: not pid_alive(rec['child_pid']))   # its input closed: the agent ends too
        self.board.post('request', 'scripts', 'user', 'next thing')   # R7216: the replacement needs an item
        acts = self.tick()
        failed = [a for a in acts if a['action'] == 'failed']
        self.assertEqual(len(failed), 1)
        self.assertIn('resident process gone', failed[0]['reason'])
        self.assertEqual(Registry(self.fam).instances[rec['id']]['state'], 'failed')
        starts = [a for a in acts if a['action'] == 'start']   # existing rules: reconcile proposes a start
        self.assertEqual(len(starts), 1)
        self.assertNotEqual(starts[0]['instance'], rec['id'])

    def test_agent_exit_between_turns_fails_and_cleans_up(self):
        self.tick()
        rec = self.only()
        self.settle(rec['handle'])
        self.tick()
        kill_tree(rec['child_pid'])
        wait_until(lambda: self.rt.health(rec['handle'])['ok'] is False)
        acts = self.tick()
        self.assertIn('agent process exited', [a for a in acts if a['action'] == 'failed'][0]['reason'])
        wait_until(lambda: not pid_alive(rec['supervisor_pid']))   # the daemon stopped the supervisor

    def test_crash_after_launch_before_record_is_found_and_stopped(self):
        class DiesAfterLaunch(ResidentRuntime):
            def start(self, *a, **kw):
                super().start(*a, **kw)
                raise SystemExit('daemon killed right after the launch')
        with self.assertRaises(SystemExit):
            self.tick(DiesAfterLaunch(protocol_spec=ECHO, ports=0, stop_grace=3, stop_wait=5))
        rec = self.only()
        self.assertEqual(rec['state'], 'starting')
        self.assertEqual(set(rec['handle']), {'instance', 'runtime_dir'})
        st = wait_until(lambda: os.path.exists(os.path.join(self.fam, '_runtime', 'echo', rec['id'], 'resident.json'))
                        and json.loads(read(os.path.join(self.fam, '_runtime', 'echo', rec['id'], 'resident.json'))))
        self.handles.append({'supervisor_pid': st['pid'], 'supervisor_ctime': st['ctime']})
        wait_until(lambda: not self.rt.alive(rec['handle']))   # found from the placeholder: turn 1 has ended
        acts = self.tick()
        failed = [a for a in acts if a['action'] == 'failed']
        self.assertTrue(failed and 'launch not confirmed' in failed[0]['reason'])
        wait_until(lambda: not pid_alive(st['pid']))          # found through the placeholder and stopped

    def refused_then_notices(self, resets):
        """R12554: the first turn ends ok, then the agent's own turn is refused by the plan limit and three empty
        results follow (claude's per-failed-agent notices: success, num_turns 0, no cost). -> the instance record
        after the tick that judged them; it must be cut off by the limit, not cleared by the notices."""
        self.board.cancel(self.item['id'], 'ui', reason='replaced by the one below')
        self.item = self.board.post('request', 'scripts', 'user', f'fix it REFUSED {resets} NOTIFY')
        self.tick()
        rec = self.only(hold=False)
        h = rec['handle']
        self.settle(h)
        wait_until(lambda: 'notified' in ''.join(read(p) for p in glob.glob(os.path.join(h['dir'], 'turn-*.jsonl'))))
        self.tick()     # records the end of our turn (its health is asked while the turn still counts as running)
        self.tick()     # judges the agent's own turns since, from its health
        rec = Registry(self.fam).instances[rec['id']]
        self.assertEqual((rec['state'], rec.get('limit_cut')), ('active', True))
        self.assertEqual(Registry(self.fam).data['plan_limit']['until'], resets)
        return rec

    def test_paid_notices_between_refusals_keep_the_cut(self):   # R13056 (R7127's 15 seconds, in its order)
        """Refused, a notice carrying its subagent's cost, refused again, another such notice: the notices ran no
        turn of the main agent, so the daemon still sees the last refusal, holds the limit and marks the cut."""
        resets = self.now + 3600
        self.board.cancel(self.item['id'], 'ui', reason='replaced by the one below')
        self.item = self.board.post('request', 'scripts', 'user', f'fix it PAIDREFUSALS {resets}')
        self.tick()
        rec = self.only(hold=False)
        h = rec['handle']
        self.settle(h)
        wait_until(lambda: 'notified' in ''.join(read(p) for p in glob.glob(os.path.join(h['dir'], 'turn-*.jsonl'))))
        self.tick()
        self.tick()
        hl = self.rt.health(h)
        self.assertEqual((hl['unsolicited_turns'], hl['unsolicited_last']['ok']), (2, False))   # notices not counted
        rec = Registry(self.fam).instances[rec['id']]
        self.assertEqual((rec['state'], rec.get('limit_cut')), ('active', True))
        self.assertEqual(Registry(self.fam).data['plan_limit']['until'], resets)

    def test_own_turn_refused_then_empty_notices_resumes_after_the_reset(self):   # R12554 (R12547 + R12552)
        resets = self.now + 3600
        rec = self.refused_then_notices(resets)
        hl = self.rt.health(rec['handle'])
        self.assertEqual((hl['unsolicited_turns'], hl['unsolicited_last']['ok']), (1, False))   # notices not counted
        self.tick()
        self.assertEqual(Registry(self.fam).instances[rec['id']]['turn']['n'], 1)   # nothing while the window holds
        self.now = resets
        acts = self.tick()
        self.assertIn('send', [a['action'] for a in acts])
        rec = Registry(self.fam).instances[rec['id']]
        self.assertEqual((rec['turn']['n'], rec.get('limit_cut')), (2, None))
        self.assertIn('cut off by the plan usage limit', read(os.path.join(rec['handle']['dir'], 'turn-2.prompt.md')))

    def test_own_turn_refused_then_empty_notices_moves_to_a_switched_account(self):   # R12554 (R1686)
        acct = ['a']
        self.rt.account = lambda: acct[0]
        self.rt.account_names = lambda: ['a', 'b']
        rec = self.refused_then_notices(self.now + 3 * 3600)
        self.assertEqual(rec['account'], 'a')
        self.tick()
        self.assertEqual(len(Registry(self.fam).instances), 1)       # a is selected and over its limit: held
        acct[0] = 'b'                                                # the user switches
        self.tick()
        insts = Registry(self.fam).instances
        old = insts[rec['id']]
        self.assertEqual(old['state'], 'stopped')
        succ = insts[old['successor']]
        self.assertEqual((succ['account'], succ['state']), ('b', 'active'))
        self.assertNotEqual(self.board.fold()[self.item['id']].get('instance'), rec['id'])   # released by hand_on
        self.assertIn('reclaim --latest', read(os.path.join(succ['handle']['dir'], 'turn-1.prompt.md')))
        ho = [json.dumps(i) for i in self.board.fold().values() if 'cut off by the plan usage limit' in json.dumps(i)]
        self.assertEqual(len(ho), 1)                                 # the hand-off it reclaims: names item and switch
        self.assertIn(self.item['id'], ho[0])

    def test_console_attach_and_sessions_view_go_through_the_port(self):
        from brickyard.ui import actions, views
        self.tick()
        rec = self.only()
        self.settle(rec['handle'])
        r = actions.attach(self.fam, self.rt, rec['id'], 'hello from the console', now=self.now + 1)
        self.assertEqual(r['turn'], 2)
        self.assertIn(f':{rec["port"]}/turn', r['handle_cmd'])
        self.settle(rec['handle'])
        code, t = request(rec['port'], 'GET', '/turn?n=2')
        self.assertEqual(t['telemetry']['result'], 'echo: hello from the console')
        snap = views.Snapshot(self.fam, self.now + 2, runtime=self.rt)
        s = views.sessions(snap, self.rt)
        inst = [i for w in s['workloads'] for i in w['instances'] if i['id'] == rec['id']][0]
        self.assertEqual(inst['port'], rec['port'])
        procs = {p['pid']: p for p in inst['processes']}
        self.assertIn('resident supervisor', procs[rec['supervisor_pid']]['label'])
        self.assertIn(str(rec['port']), procs[rec['supervisor_pid']]['label'])
        self.assertEqual(procs[rec['child_pid']]['label'], 'agent process (resident)')
        self.assertTrue(procs[rec['child_pid']]['alive'])
        self.assertEqual(procs[rec['child_pid']]['depth'], 1)     # nested under its supervisor
        v = views.attach_view(snap, rec['id'], self.rt)
        self.assertEqual(v['turns'][-1]['reply'], 'echo: hello from the console')


# ====================================================================== the Claude protocol
class ClaudeResidentTests(ResidentBase):
    protocol = FAKE_CLAUDE
    protocol_options = {'exe': 'C:/bin/claude.exe'}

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

    def test_resident_argv_message_and_costs(self):
        import runtime_claude as rc
        rt = rc.ClaudeCode(exe='C:/bin/claude.exe', dry_run=True)
        self.assertIsInstance(rt, rc.ClaudeResidentRuntime)
        a = rt.protocol.argv('sid', self.wd, {'AB_WORKLOAD': 'w'}, 'fam/w#1', {'max_usd': 3.0})
        self.assertEqual(a[:7], ['C:/bin/claude.exe', '-p', '--input-format', 'stream-json', '--output-format',
                                 'stream-json', '--verbose'])
        self.assertEqual(a[a.index('--session-id') + 1], 'sid')
        self.assertEqual(a[a.index('--permission-prompts') + 1], 'none')
        self.assertNotIn('--max-budget-usd', a)            # would cap the whole process lifetime
        self.assertNotIn('--resume', a)
        a = rc.ClaudeCode(exe='x', dry_run=True, max_process_usd=50).protocol.argv('sid', self.wd, {})
        self.assertEqual(a[a.index('--max-budget-usd') + 1], '50.00')
        self.assertIsInstance(rc.ClaudeCode(mode='per_turn', exe='x', dry_run=True, ports='1-2'), rc.ClaudeRuntime)
        with self.assertRaises(RuntimeError_):
            rc.ClaudeRuntime(exe='x', mode='resident')
        msg = json.loads(rc.user_message('a\nb'))
        self.assertEqual(msg, {'type': 'user', 'message': {'role': 'user', 'content': 'a\nb'}, 'parent_tool_use_id': None})
        self.assertNotIn('\n', rc.user_message('a\nb'))
        # running totals: per-turn cost from model_usage_since_last_result, else the delta of total_cost_usd
        st = {}
        r1 = {'type': 'result', 'subtype': 'success', 'total_cost_usd': 1.0}
        r2 = {'type': 'result', 'subtype': 'success', 'total_cost_usd': 1.5}
        r3 = {'type': 'result', 'subtype': 'success', 'total_cost_usd': 2.5,
              'model_usage_since_last_result': {'m': {'costUSD': 0.9, 'inputTokens': 5, 'outputTokens': 1}}}
        self.assertEqual(rc.telemetry_from_events([r1], st)['cost_usd'], 1.0)
        self.assertEqual(rc.telemetry_from_events([r2], st)['cost_usd'], 0.5)
        t3 = rc.telemetry_from_events([r3], st)
        self.assertEqual((t3['cost_usd'], t3['tokens']), (0.9, 6))
        # R12547: a subagent's failure notice says it ran nothing; a result without the field says nothing
        notice = {'type': 'result', 'subtype': 'success', 'num_turns': 0, 'total_cost_usd': 2.5}
        self.assertEqual((rc.telemetry_from_events([notice], st)['num_turns'],
                          rc.telemetry_from_events([notice], st)['cost_usd']), (0, 0.0))
        self.assertIsNone(rc.telemetry_from_events([r1], {}).get('num_turns'))
        # per-turn mode (--resume carries the old total): the per-result figure wins too
        self.assertEqual(rc.parse_output(json.dumps(r3))['cost_usd'], 0.9)
        self.assertEqual(rc.parse_output(json.dumps(r2))['cost_usd'], 1.5)
        rep = rc.ClaudeProtocol(exe='x').replies({'type': 'control_request', 'request_id': 'r1',
                                                  'request': {'subtype': 'can_use_tool'}})
        self.assertEqual(json.loads(rep[0])['response']['request_id'], 'r1')
        p = rc.ClaudeProtocol(exe='x')   # R7737: the event claude sends when its background tasks change
        self.assertEqual(p.background_jobs({'type': 'system', 'subtype': 'background_tasks_changed',
                                            'tasks': [{'task_id': 'b1'}, {'task_id': 'b2'}]}), 2)
        self.assertEqual(p.background_jobs({'type': 'system', 'subtype': 'background_tasks_changed',
                                            'tasks': []}), 0)
        self.assertIsNone(p.background_jobs({'type': 'system', 'subtype': 'task_started'}))
        self.assertEqual(p.parse('{"type":"keep_alive"}'), [])   # R17952: no work; idle, it read as a turn in flight

    def test_desktop_update_removed_the_found_cli(self):
        """R18793: the desktop app updates its bundled CLI and deletes the old version folder while an owner
        executor keeps the runtime for days: the next start looks again (newest version now) instead of
        starting the deleted path ([WinError 2]); the spec carries that path; none left -> a clear error."""
        import shutil
        from unittest import mock
        import runtime_claude as rc
        base = os.path.join(self.tmp.name, 'local')

        def bundled(ver):
            p = os.path.join(base, 'Claude-Data', 'claude_x', 'claude-code', ver, 'h', 'claude.exe')
            os.makedirs(os.path.dirname(p))
            with open(p, 'wb'):
                pass
            return p
        old = bundled('2.1.352')
        env = {k: v for k, v in os.environ.items() if k != 'AB_CLAUDE_EXE'}
        env['LOCALAPPDATA'] = base
        with mock.patch.dict(os.environ, env, clear=True), mock.patch('shutil.which', return_value=None):
            rt = rc.ClaudeCode(log_dir=os.path.join(self.tmp.name, 'logs'), ports=0)
            self.assertEqual(rt.protocol.argv('sid', self.wd, {})[0], old)
            shutil.rmtree(os.path.dirname(os.path.dirname(old)))
            new = bundled('2.1.354')
            with self.assertRaises(RuntimeError_) as cm:   # the empty file is no program: started, then refused
                rt.start('inst-x', 'wl', 'b', self.wd, {'AB_INSTANCE': 'inst-x', 'AB_WORKLOAD': 'wl'})
            self.assertNotIsInstance(cm.exception, FileNotFoundError)
            spec = json.loads(read(glob.glob(os.path.join(self.tmp.name, 'logs', '**', 'resident.spec.json'),
                                             recursive=True)[0]))
            self.assertEqual((spec['argv'][0], spec['protocol_options'].get('exe')), (new, new))
            shutil.rmtree(os.path.join(base, 'Claude-Data'))
            with mock.patch.object(rc, 'vscode_extension_exe', return_value=None):
                with self.assertRaises(rc.ClaudeExeNotFound) as cm:
                    rt.protocol.argv('sid', self.wd, {})
            self.assertIn('claude executable not found', str(cm.exception))
        rt = rc.ClaudeCode(exe='C:/given/claude.exe', dry_run=True)   # given explicitly: kept as given
        self.assertEqual(rt.protocol.argv('sid', self.wd, {})[0], 'C:/given/claude.exe')

    def test_daemon_dry_run_with_the_default_runtime(self):
        import runtime_claude as rc
        from brickyard.daemon.policy import default_runtime, load_policy, write_template
        d = default_runtime()
        self.assertEqual(d['adapter'], 'adapters/claude_code/runtime_claude.py:ClaudeCode')
        self.assertEqual(d['options']['mode'], 'resident')
        fam = os.path.join(self.tmp.name, 'proj', '.planning', 'fam')
        os.makedirs(fam)
        write_template()   # R4805: into the (test's) policy file, serving every family
        pol = load_policy(fam)
        self.assertEqual(pol['runtime']['adapter'], d['adapter'])
        self.assertEqual(pol['runtime']['options']['mode'], 'resident')
        with open(os.path.join(fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC.format(desired='running'))
        b = Board(os.path.join(fam, '_board'))
        b.ensure()
        b.post('request', 'scripts', 'user', 'one task')   # the template scales by backlog (R345): no item, no start
        rt = rc.ClaudeCode(exe='C:/bin/claude.exe', dry_run=True)
        acts = tick(fam, rt, now=T0, dry_run=True)
        start = [a for a in acts if a['action'] == 'start'][0]
        self.assertIn('-m brickyard.resident serve --spec', start['cmd'])
        self.assertIn('--input-format stream-json', start['cmd'])
        self.assertIn('--session-id ' + start['instance'], start['cmd'])
        self.assertFalse(os.path.exists(os.path.join(fam, '_runtime', 'claude')))   # nothing launched or written

    def test_make_runtime_falls_back_to_default_when_policy_has_no_adapter(self):
        # R2732: a family with no policy.json (DEFAULT_POLICY -> runtime.adapter None) must still resolve a
        # runtime from the repo default (adapters/default_runtime.json), so the console Start button (R2701)
        # can bring it up instead of the daemon exiting at once with "no runtime".
        import argparse
        from brickyard.daemon.cli import make_runtime
        from brickyard.daemon.policy import default_runtime, load_policy
        fam = os.path.join(self.tmp.name, 'proj', '.planning', 'nopolicy')
        os.makedirs(fam)
        self.assertFalse(os.path.exists(os.path.join(fam, 'policy.json')))
        pol = load_policy(fam)
        self.assertIsNone((pol.get('runtime') or {}).get('adapter'))   # nothing configured
        self.assertEqual(default_runtime()['adapter'], 'adapters/claude_code/runtime_claude.py:ClaudeCode')
        # exe is supplied so construction never needs a real claude CLI (CI has none); the point is that the
        # default adapter is RESOLVED instead of make_runtime raising "no runtime".
        rt = make_runtime(argparse.Namespace(runtime=None, runtime_opt=[('exe', 'C:/bin/claude.exe')]), pol)
        self.assertEqual(rt.name, 'claude-code-resident')   # repo default (mode resident) loaded, no RuntimeError_
        # an explicit --runtime still wins over the default
        self.assertEqual(make_runtime(argparse.Namespace(runtime='fake', runtime_opt=[]), pol).name, 'fake')


if __name__ == '__main__':
    unittest.main()
