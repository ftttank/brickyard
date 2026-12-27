"""R14519 (R14507-2): the daemon's board port and its executor mode (daemon/boardport.py, daemon/core_executor.py).

The executor ticks against the host's real /api/member/* routes (memberwork.handle, R14595) over a real Board, so
what the executor's steps write lands on a board the test reads, under the host's `m.<member>.<inst>` names.
FakeRuntime plays the agent; no process starts."""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.daemon.boardport import HEARTBEAT_S, LocalBoard, RemoteBoard, wire  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.remote import RemoteError  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
from polfile import write_policy  # noqa: E402

T0 = 1_800_000_000.0
SPEC = """# fam

## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 3 | | |
"""


class HostRoutes:
    """R14595: the host's real /api/member/* routes (memberwork.handle) over the host folder, for member `member`;
    a refusal becomes RemoteError with the exit code remote.call gives its HTTP status. The host's Board runs on the
    test clock (memberwork._board patched), so leases line up with the ticks."""

    STATUS_CODE = {400: 2, 401: 4, 403: 4, 404: 4, 409: 3}

    def __init__(self, fdir, member, clock):
        from brickyard import members, memberwork
        self.fdir, self.member, self.calls = fdir, member, []
        self.mw = memberwork
        self.patch = unittest.mock.patch.object(
            memberwork, '_board', lambda d: Board(os.path.join(d, '_board'), clock=clock))
        self.patch.start()
        members.add(fdir, member)
        members.set_setting(fdir, member, 'can_code', True)      # R16744
        members.enable(fdir)

    def __call__(self, path, body):
        self.calls.append((path, body))
        try:
            return self.mw.handle(path, self.fdir, self.member, dict(body, api=self.mw.API_VERSION))
        except self.mw.MemberApiError as e:
            raise RemoteError(str(e), self.STATUS_CODE.get(e.http, 4))
        except Conflict as e:
            raise RemoteError(str(e), 3)
        except BoardError as e:
            raise RemoteError(str(e), 4)


class ExecutorBase(unittest.TestCase):
    policy = {'max_total': 3, 'usd_per_day': 10.0, 'max_concurrent_turns': 2}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = T0
        root = os.path.join(self.tmp.name, 'proj')
        self.fam = os.path.join(root, '.planning', 'fam')          # the member's local family folder
        os.makedirs(self.fam)
        os.makedirs(os.path.join(root, '.planning', 'fam--scripts'))
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC)
        write_policy(self.fam, dict({'scale_by_backlog': True}, **self.policy))
        self.host = Board(os.path.join(self.tmp.name, 'host', '_board'), clock=lambda: self.now)   # the owner's
        self.host.ensure()
        self.api = HostRoutes(os.path.join(self.tmp.name, 'host'), 'ann', lambda: self.now)
        self.addCleanup(self.api.patch.stop)
        self.port = RemoteBoard({'url': 'https://host', 'family': 'fam', 'token': 't', 'member': 'ann'},
                                clock=lambda: self.now, call=self.api)
        self.rt = FakeRuntime()

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, advance=60.0):
        self.now += advance
        return tick(self.fam, self.rt, now=self.now, port=self.port, executor=True)

    def card(self, title='work', assignee='ann', **kw):
        return self.host.post('request', 'scripts', 'user', title, assignee=assignee, **kw)['id']

    def on_host(self, inst):
        return f'm.ann.{wire(inst)}'

    def reg(self):
        return Registry(self.fam)


class ExecutorStartTests(ExecutorBase):
    def test_claims_only_its_members_ready_cards_and_starts_one_instance_each(self):
        mine = self.card()
        other = self.card('owner card', assignee=None)
        bob = self.card('bob card', assignee='bob')
        acts = self.tick()
        self.assertEqual([a['action'] for a in acts if a['action'] == 'start'], ['start'])
        items = self.host.fold()
        self.assertEqual(items[mine]['state'], 'claimed')
        self.assertEqual(items[mine]['instance'], self.on_host('fake-1'))
        self.assertEqual(items[other]['state'], 'open')
        self.assertEqual(items[bob]['state'], 'open')
        self.assertIn(wire('fake-1'), [b['instances'] for p, b in self.api.calls if p.endswith('/heartbeat')][0])
        self.assertNotIn('/api/member/proposals', [p for p, _ in self.api.calls])
        self.assertEqual(self.reg().instances['fake-1']['preclaimed'], mine)

    def test_turn_slots_of_this_machine_limit_the_claims(self):
        ids = [self.card(f'w{n}') for n in range(3)]
        self.tick()
        items = self.host.fold()
        self.assertEqual(sorted(items[i]['state'] for i in ids), ['claimed', 'claimed', 'open'])
        self.assertIn('turn slots busy', self.reg().data['not_started']['scripts'])

    def test_host_names_map_back_to_registry_ids(self):
        rid = self.card()
        self.tick()
        self.rt.finish('fake-1')                 # its turn ends while it still holds the card: it stays idle
        self.tick()
        rec = self.reg().instances['fake-1']
        self.assertEqual(rec['state'], 'active')  # holds_claims saw the host's m.ann.<id> claim as its own
        self.assertEqual(self.host.fold()[rid]['instance'], self.on_host('fake-1'))


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def rest(self, s):
        self.t += s


class HostWatchTests(unittest.TestCase):
    """R18251 (R18232-1): the member's executor asks its host only with a held call."""

    def watch(self, answer, **kw):
        """-> (HostWatch, the calls' (time, body), the rings' times); answer(n, body, clock) is the host."""
        from brickyard.daemon.boardwatch import HostWatch
        clock, calls, rung = FakeClock(), [], []

        def call(path, body):
            self.assertEqual(path, '/api/member/items')
            calls.append((clock.t, body))
            return answer(len(calls), body, clock)
        port = RemoteBoard({'url': 'https://host', 'family': 'fam', 'token': 't', 'member': 'ann'}, clock=clock,
                           call=call)
        return HostWatch(port, notify=lambda: rung.append(clock.t), clock=clock, rest=clock.rest, **kw), calls, rung

    def run_for(self, w, secs):
        while w.clock() < secs:
            w.once()

    def test_a_quiet_minute_is_held_calls_only_and_rings_nobody(self):
        def holds(n, body, clock):
            clock.t += body['hold_s']
            return {'seq': 7, 'items': [], 'events': [], 'host': {'code': 'a'}, 'hold_s': body['hold_s']}

        def older(n, body, clock):       # knows neither hold_s nor code: answers at once
            return {'seq': 7, 'items': [], 'events': []}
        for host, code in ((holds, 'a'), (older, '')):
            with self.subTest(host=host.__name__):
                w, calls, rung = self.watch(host, since=7, code='a')
                self.run_for(w, 60)
                self.assertEqual([t for t, _ in calls], [0, 25, 50])
                self.assertTrue(all(b == {'since': 7, 'code': 'a', 'hold_s': 25} for _, b in calls), calls)
                self.assertEqual((rung, w.code), ([], code))

    def test_news_rings_once_and_is_not_asked_for_again(self):
        def host(n, body, clock):
            if n == 1:
                return {'seq': 9, 'items': [{'id': 'R1'}], 'host': {'code': 'a'}}
            if n == 2:
                return {'seq': 9, 'items': [], 'host': {'code': 'b'}}
            clock.t += 25
            return {'seq': 9, 'items': [], 'host': {'code': 'b'}}
        w, calls, rung = self.watch(host, since=7, code='a')
        self.run_for(w, 40)
        self.assertEqual([(b['since'], b['code']) for _, b in calls[:3]], [(7, 'a'), (9, 'a'), (9, 'b')])
        self.assertEqual((len(rung), w.code), (2, 'b'))

    def test_a_host_out_of_reach_is_tried_again_after_a_while(self):
        def host(n, body, clock):
            if n < 3:
                raise RemoteError('down', 5)
            clock.t += 25
            return {'seq': 7, 'items': []}
        w, calls, rung = self.watch(host, since=7)
        self.run_for(w, 31)
        self.assertEqual([t for t, _ in calls], [0, 15, 30])
        self.assertEqual(len(rung), 3)           # each failure, and that it answers again
        self.assertIsNone(w.error)


class HeldHost:
    """R19566: the host's end of the executor's held calls (the real held_items) with no clock in it: a hold lasts an
    hour, so only news ends one. `replies` has what each held call was answered with. After `expect(carries)` a call
    that looks again and again although the news is there, with no reply for which carries(reply) is true, sets
    `missed`: the hold did not see it. `over` ends the call still held when the test is done."""

    def __init__(self, host):
        import threading
        self.host, self.replies, self.missed = host, [], False
        self.carries, self.over = None, threading.Event()

    def expect(self, carries):
        """Call it once the news is on the host."""
        self.carries = carries

    def __call__(self, body):
        import threading
        from brickyard import memberwork
        late = []

        def nap(s):
            if self.over.is_set():
                raise RemoteError('the test is over', 5)
            carries = self.carries
            if carries and not any(carries(r) for r in self.replies):
                late.append(1)           # the first may follow a look made just before the news
                self.missed = self.missed or len(late) > 1
            time.sleep(s)
        got = memberwork.held_items(self.host, 'ann', dict(body, api=memberwork.API_VERSION, hold_s=3600),
                                    threading.Lock(), nap=nap)
        self.replies.append(got)
        return got


class MemberLoopTests(ExecutorBase):
    """R18251: cmd_executor on a member's machine, its host's real routes (held_items included) behind remote.call.
    R19566: no wait here has a deadline. The loop's own timed wakes are off (no_timed_wakes) and a hold lasts an hour
    (HeldHost), so a tick after the first one was rung for."""

    def no_timed_wakes(self):
        """-> the seconds to the next due moment (None: none) the executor's sleeps would have had."""
        import functools
        from unittest import mock
        from brickyard import memberwork
        from brickyard.daemon import cli, clocks
        real, dues = clocks.next_due, []

        def next_due(fdir, after, slot=''):
            due = real(fdir, after, slot=slot)
            dues.append(None if due is None else due - after)
            return None
        for p in (mock.patch.object(memberwork, 'HOLD_MAX_S', 3600), mock.patch.object(clocks, 'SWEEP_S', 1e6),
                  mock.patch.object(clocks, 'next_due', next_due),
                  mock.patch.object(cli, '_owner_wait', functools.partial(cli._owner_wait, keep_every=1e6))):
            p.start()
            self.addCleanup(p.stop)
        return dues

    def until(self, cond, th, held):
        """Wait for `cond`, however long it takes; fail when it can not come any more."""
        while not cond():
            self.assertFalse(held.missed, 'the held call did not end on the news')
            self.assertTrue(th.is_alive() or cond(), 'the executor ended')
            time.sleep(0.05)

    def test_the_loop_is_woken_by_a_new_card_and_by_a_turn_end_and_is_quiet_between(self):
        import json
        import threading
        from types import SimpleNamespace
        from unittest import mock
        from brickyard import remote
        from brickyard.daemon import cli, clocks
        from brickyard.daemon.registry import runtime_dir
        from brickyard.resident import TURN_POKE_FILE, write_turn_poke
        self.now = time.time()
        held, dues = HeldHost(os.path.join(self.tmp.name, 'host')), self.no_timed_wakes()
        calls, ticks, end = [], [], threading.Event()

        def call(cfg, path, body=None):
            calls.append((path, dict(body or {})))
            if path == '/api/member/items' and (body or {}).get('hold_s'):
                return held(body)
            return self.api(path, dict(body or {}))

        def ticked(fdir):
            ticks.append(1)
            if end.is_set():
                raise KeyboardInterrupt
        settings = os.path.join(self.tmp.name, 'remote.json')
        with open(settings, 'w', encoding='utf-8') as fh:
            json.dump({'url': 'https://host', 'family': 'fam', 'token': 't', 'member': 'ann'}, fh)
        a = SimpleNamespace(member=None, owner=False, remote=settings, once=False, dry_run=False, json=True,
                            show_text=False)
        self.addCleanup(clocks.STATE.pop, clocks._key(self.fam, clocks.EXECUTOR), None)

        def carries(rid):
            return lambda reply: any(i['id'] == rid for i in reply['items'])
        with mock.patch.object(remote, 'call', call), mock.patch.object(cli, 'make_runtime', lambda a, p: self.rt), \
                mock.patch.object(cli, '_executor_ticked', ticked), mock.patch('builtins.print'):
            th = threading.Thread(target=cli.cmd_executor, args=(a, self.fam), daemon=True)
            th.start()
            try:
                self.until(lambda: any(b.get('hold_s') for _, b in calls) and dues, th, held)
                n, asked = len(ticks), len(calls)
                time.sleep(3.0)
                self.assertEqual((len(ticks), len(calls)), (n, asked))        # nothing new: no tick, no call
                self.assertEqual((dues, held.replies), ([None], []))          # and no timed wake was due
                rid = self.card()
                held.expect(carries(rid))
                self.until(lambda: self.host.fold()[rid]['state'] == 'claimed', th, held)
                self.assertTrue(any(carries(rid)(r) for r in held.replies))   # what woke the loop for it
                time.sleep(4.0)                                               # the echo of its own claim
                n = len(ticks)
                write_turn_poke(os.path.join(runtime_dir(self.fam), TURN_POKE_FILE))
                self.until(lambda: len(ticks) > n, th, held)
            finally:
                end.set()
                held.over.set()
                write_turn_poke(os.path.join(runtime_dir(self.fam), TURN_POKE_FILE))
                th.join()
        self.assertNotIn('/api/member/cards', [p for p, _ in calls])

    def test_new_code_on_the_host_restarts_a_sleeping_executor_at_once(self):
        import threading
        from types import SimpleNamespace
        from unittest import mock
        from brickyard import launcher, memberhome, memberwork, remote
        from brickyard.daemon import boardport, cli, clocks
        tip, asked, calls = ['a' * 40], [], []
        held = HeldHost(os.path.join(self.tmp.name, 'host'))
        self.no_timed_wakes()

        class Home:
            checked_code, restarting, stopped, started_head = 'a' * 40, False, False, None

            def __init__(self, cfg):
                pass

            def prepare(h, self_update=False):
                return self.fam, 'settings', None

            def restart_due(self):
                return False

            def after_tick(self, error=None, every_s=None):
                asked.append((error, every_s))

            def should_restart(self, error=None, code=None):
                asked.append(code)
                self.restarting = code == 'b' * 40
                return self.restarting

            def save_status(self):
                pass

        def call(cfg, path, body=None):
            if path == '/api/member/items' and (body or {}).get('hold_s'):
                calls.append(body)
                return held(body)
            return self.api(path, dict(body or {}))
        a = SimpleNamespace(member='cfg', owner=False, remote=None, once=False, dry_run=False, json=True,
                            show_text=False)
        self.addCleanup(clocks.STATE.pop, clocks._key(self.fam, clocks.EXECUTOR), None)
        got = []
        cfg = {'url': 'https://host', 'family': 'fam', 'token': 't', 'member': 'ann'}
        with mock.patch.object(remote, 'call', call), mock.patch.object(cli, 'make_runtime', lambda a, p: self.rt), \
                mock.patch.object(memberhome, 'load_config', lambda p: {}), \
                mock.patch.object(memberhome, 'Home', Home), mock.patch.object(launcher, 'child_of', lambda: 1), \
                mock.patch.object(boardport, 'remote_config', lambda p: cfg), \
                mock.patch.object(memberwork, 'code_head', lambda *a: tip[0]), \
                mock.patch.object(memberwork, 'code_tip', lambda *a: lambda: tip[0]), mock.patch('builtins.print'):
            th = threading.Thread(target=lambda: got.append(cli.cmd_executor(a, None)), daemon=True)
            th.start()
            try:
                self.until(lambda: calls, th, held)
                tip[0] = 'b' * 40
                held.expect(lambda reply: reply['host']['code'] == tip[0])
                self.until(lambda: not th.is_alive(), th, held)
            finally:
                Home.should_restart = lambda self, error=None, code=None: True
                held.over.set()          # a loop that still sleeps is rung by the call that fails
                th.join()
        self.assertEqual(held.replies[0]['host']['code'], 'b' * 40)      # what woke it
        self.assertEqual(got, [launcher.RESTART])
        self.assertEqual(asked, [(None, memberhome.STATUS_EVERY_S), None, (None, memberhome.STATUS_EVERY_S), 'b' * 40])


class ExecutorGapTests(ExecutorBase):
    """R14443's member gaps the executor closes: cancel stops, plan limit holds, hand-over, kept processes."""

    def test_a_card_cancelled_on_the_host_stops_its_instance(self):
        rid = self.card()
        self.tick()
        self.host.cancel(rid, 'user', 'not needed')
        self.tick()
        rec = self.reg().instances['fake-1']
        self.assertEqual(rec['state'], 'stopped')
        self.assertIn('cancelled', rec['stop_reason'])

    def test_a_plan_limit_holds_new_claims_until_the_window_resets(self):
        self.card('first')
        self.tick()
        self.rt.turns['fake-1']['running'] = False      # a refused turn (FakeRuntime.finish always sets ok)
        self.rt.turns['fake-1']['tele'] = {'ended': True, 'ok': False, 'error': "You've hit your limit",
                                           'session': 'sess-fake-1', 'plan_usage_pct': 100.0,
                                           'plan_usage_resets_t': self.now + 3600}
        second = self.card('second')
        third = self.card('third')
        self.tick()
        self.tick()
        items = self.host.fold()
        self.assertEqual((items[second]['state'], items[third]['state']), ('open', 'open'))
        self.assertIn('plan usage limit', self.reg().data['not_started']['scripts'])
        self.assertEqual(len([c for c in self.rt.calls if c['op'] == 'start']), 1)

    def test_heartbeats_renew_live_instances_and_stop_with_them(self):
        self.card()
        self.tick()
        n = len([p for p, _ in self.api.calls if p.endswith('/heartbeat')])
        self.tick(advance=10)
        self.assertEqual(len([p for p, _ in self.api.calls if p.endswith('/heartbeat')]), n)   # not due yet
        self.tick(advance=HEARTBEAT_S)
        self.assertEqual(len([p for p, _ in self.api.calls if p.endswith('/heartbeat')]), n + 1)

    def test_an_authorized_card_is_handed_to_a_successor_with_a_handoff_on_the_host(self):
        rid = self.card(modify=False)
        self.tick()
        self.assertEqual(self.reg().instances['fake-1'].get('unauthorized'), rid)
        self.rt.finish('fake-1')
        self.host.grant(rid, 'user')
        self.tick()
        items = self.host.fold()
        ho = [i for i in items.values() if i.get('type') == 'handoff']
        self.assertEqual(len(ho), 1)
        self.assertEqual(ho[0]['poster'], self.on_host('fake-1'))
        starts = [c for c in self.rt.calls if c['op'] == 'start']
        self.assertEqual([c['instance'] for c in starts], ['fake-1', 'fake-2'])
        self.assertEqual(self.reg().instances['fake-2']['predecessor'], 'fake-1')

    def test_a_users_answer_wakes_its_asker_through_the_host(self):
        """R14595: items carries the done event of the question; wakes() hands the answer over with
        /api/member/deliver, recorded on the host under the instance's host name."""
        rid = self.card()
        self.tick()
        q = self.host.post('request', 'user', 'scripts', 'which way?', instance=self.on_host('fake-1'),
                           parent=rid)['id']
        self.rt.finish('fake-1')
        self.tick()
        self.host.done(q, 'user', 'A', force=True)
        self.tick()
        self.assertEqual(self.host.fold()[q]['delivered_to']['to'], 'instance:' + self.on_host('fake-1'))
        self.assertIn('/api/member/deliver', [p for p, _ in self.api.calls])

    def test_a_card_waiting_on_a_gone_process_is_met_through_the_host(self):
        rid = self.card()
        self.tick()
        self.host.wait(rid, self.on_host('fake-1'), ['proc:999999'], 'ran the job')
        self.rt.finish('fake-1')
        self.tick()
        it = self.host.fold()[rid]
        self.assertNotEqual(it['state'], 'claimed')
        self.assertIn(('/api/member/resolve_proc', {'pid': 999999, 'note': unittest.mock.ANY}),
                      [(p, b) for p, b in self.api.calls])

    def test_restart_wait_is_asked_once_its_branch_landed_and_again_on_new_code(self):
        """R14600: the executor asks the host to meet its restart:daemon with the code it runs (port.code_head),
        only once the card's branch landed, once per head."""
        rid = self.card()
        self.tick()
        self.host.wait(rid, self.on_host('fake-1'), ['restart:daemon'], 'live once loaded', 'c' * 40,
                       extra={'merge': {'repo': 'r', 'base': 'master', 'branch': f'ab/{rid}', 'shas': ['c' * 40]}})
        self.rt.finish('fake-1')
        self.port.code_head = 'a' * 40

        def asked():
            return [b for p, b in self.api.calls if p.endswith('/resolve_restart')]
        self.tick()
        self.assertEqual(asked(), [])                   # its branch has not landed yet
        self.host.mark_merge(rid, 'merged', landed='b' * 40)
        self.tick()
        self.tick()
        self.assertEqual(asked(), [{'id': rid, 'head': 'a' * 40}])     # once for this head
        self.port.code_head = 'b' * 40                  # restarted on newer code
        self.tick()
        self.assertEqual(asked()[-1], {'id': rid, 'head': 'b' * 40})


class ExecutorPickTests(ExecutorBase):
    """R14570 (R14531-2): this machine's own model / effort, never the card's; a refused one is left out next time."""

    def setUp(self):
        super().setUp()
        acc = os.path.join(self.tmp.name, 'accounts.json')
        with open(acc, 'w', encoding='utf-8') as fh:
            fh.write('{"current": null, "accounts": {}, "model": "m-own"}')
        p = unittest.mock.patch.dict(os.environ, {'AB_ACCOUNTS': acc})
        p.start()
        self.addCleanup(p.stop)

    def refuse(self, inst, **flag):
        self.rt.turns[inst]['running'] = False
        self.rt.turns[inst]['tele'] = dict({'ended': True, 'ok': False, 'session': 's', 'cost_usd': 0.0,
                                            'error': 'refused'}, **flag)

    def starts(self):
        return [c for c in self.rt.calls if c['op'] == 'start']

    def test_starts_on_this_machines_defaults_not_the_cards_picks(self):
        self.card(model='m-owner', effort='max')
        self.tick()
        (c,) = self.starts()
        self.assertEqual((c['env'].get('AB_MODEL'), c['env'].get('AB_EFFORT')), ('m-own', 'medium'))
        self.assertNotIn('Note from this machine', c['brief'])

    def test_a_refused_model_starts_again_without_it_and_the_instance_is_told(self):
        rid = self.card()
        self.tick()
        self.refuse('fake-1', model_unavailable=True)
        acts = self.tick()
        self.assertIn('model_blocked', [a['action'] for a in acts])
        self.assertEqual(self.reg().instances['fake-1']['state'], 'stopped')
        for _ in range(2):
            self.tick()
        c = self.starts()[-1]
        self.assertEqual(c['instance'], 'fake-2')
        self.assertEqual(self.host.fold()[rid]['instance'], self.on_host('fake-2'))
        from brickyard.accounts import CLI_DEFAULT_MODEL
        self.assertEqual(c['env'].get('AB_MODEL'), CLI_DEFAULT_MODEL)   # not accounts.json's again
        self.assertIn('default model m-own was refused', c['brief'])
        self.assertIn('explain', c['brief'])
        self.assertTrue(self.reg().instances['fake-2'].get('model_cli'))

    def test_a_refused_effort_starts_again_without_effort(self):
        self.card()
        self.tick()
        self.refuse('fake-1', effort_unavailable=True)
        self.tick()
        for _ in range(2):
            self.tick()
        c = self.starts()[-1]
        self.assertEqual(c['instance'], 'fake-2')
        self.assertNotIn('AB_EFFORT', c['env'])
        self.assertEqual(c['env'].get('AB_MODEL'), 'm-own')
        self.assertIn('default effort medium was refused', c['brief'])


def git(*args, cwd=None):
    import subprocess
    p = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], cwd=cwd,
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    if p.returncode:
        raise AssertionError(f'git {" ".join(args)}: {p.stderr or p.stdout}')
    return p.stdout.strip()


class ExecutorWorktreeTests(ExecutorBase):
    """R14569 (R14531-1): a member's worktrees are its card's, ab/<id>, as the host's git service and the remote
    `ab done` take them (core_executor's module doc). Bare repositories stand in for the host's code and knowledge."""

    def setUp(self):
        super().setUp()
        t = self.tmp.name
        self.code = self._host_repo('code.git', 'a.txt')
        self.home = os.path.join(t, 'home')
        self.clone = os.path.join(self.home, 'repo')
        git('clone', '-q', self.code, self.clone)
        kbare = self._host_repo('knowledge.git', 'knowledge/x.md')
        self.kclone = os.path.join(t, 'proj', '.planning', 'fam--scripts', '.brickyard')   # the plan's knowledge
        git('clone', '-q', kbare, self.kclone)
        write_policy(self.fam, dict({'scale_by_backlog': True, 'worktrees': {'*': {'repo': self.clone}}},
                                    **self.policy))

    def _host_repo(self, name, path):
        bare = os.path.join(self.tmp.name, name)
        git('init', '-q', '--bare', bare)
        seed = os.path.join(self.tmp.name, name + '-seed')
        git('init', '-q', seed)
        os.makedirs(os.path.dirname(os.path.join(seed, path)), exist_ok=True)
        with open(os.path.join(seed, path), 'w', encoding='utf-8') as fh:
            fh.write('one\n')
        git('-C', seed, 'add', '-A')
        git('-C', seed, 'commit', '-q', '-m', 'one')
        git('-C', seed, 'push', '-q', bare, 'HEAD:refs/heads/master')
        git('-C', bare, 'symbolic-ref', 'HEAD', 'refs/heads/master')
        return bare

    def wt(self, rid):
        return os.path.join(self.home, 'wt', rid).replace('\\', '/')

    def kwt(self, rid):
        return os.path.join(os.path.dirname(self.kclone), '_runtime', 'kwt', rid).replace('\\', '/')

    def branches(self, repo):
        return git('-C', repo, 'branch', '--format=%(refname:short)').split()

    def test_a_claimed_card_gets_an_ab_branch_worktree_from_origins_base(self):
        rid = self.card()
        self.tick()
        rec = self.reg().instances['fake-1']
        self.assertEqual(rec['worktree'], {'path': self.wt(rid), 'branch': f'ab/{rid}', 'base': 'origin/master',
                                           'repo': self.clone.replace('\\', '/'), 'card': rid})
        self.assertEqual(git('-C', self.wt(rid), 'rev-parse', 'HEAD'), git('-C', self.clone, 'rev-parse', 'origin/master'))
        env = [c for c in self.rt.calls if c['op'] == 'start'][0]['env']
        self.assertEqual((env['AB_WORKTREE'], env['AB_WORKTREE_BRANCH'], env['AB_WORKTREE_BASE']),
                         (self.wt(rid), f'ab/{rid}', 'origin/master'))
        self.assertEqual(env['AB_KNOWLEDGE_HOME'], self.kwt(rid))
        self.assertEqual(git('-C', self.kwt(rid), 'branch', '--show-current'), f'ab/{rid}')
        self.assertEqual(rec['kworktree'], {'path': self.kwt(rid), 'branch': f'ab/{rid}', 'base': 'origin/master'})

    def test_it_starts_from_the_branch_an_earlier_run_pushed(self):
        rid = self.card()
        seed = self.code + '-seed'
        with open(os.path.join(seed, 'a.txt'), 'w', encoding='utf-8') as fh:
            fh.write('two\n')
        git('-C', seed, 'commit', '-q', '-am', 'two')
        git('-C', seed, 'push', '-q', self.code, f'HEAD:refs/heads/ab/{rid}')
        git('-C', self.clone, 'fetch', '-q', 'origin')
        self.tick()
        self.assertEqual(git('-C', self.wt(rid), 'rev-parse', 'HEAD'), git('-C', seed, 'rev-parse', 'HEAD'))

    def test_the_work_another_machine_pushed_is_fetched_and_taken_in(self):
        """R16747: the card's branch on the host may be from another executor of this member: it is fetched when the
        card starts here, and a worktree this machine still has of it moves up to it; commits on both sides stay."""
        write_policy(self.fam, {'worktrees': {'*': {'repo': self.clone}}, 'max_total': 5, 'usd_per_day': 10.0,
                                'max_concurrent_turns': 5})
        seed = self.code + '-seed'
        self.port.machine = 'a' * 12
        for here in (None, 'behind', 'both'):
            rid = self.card(here or 'fresh')
            if here:
                git('-C', self.clone, 'worktree', 'add', '-q', '-b', f'ab/{rid}', self.wt(rid), 'origin/master')
            if here == 'both':
                git('-C', self.wt(rid), 'commit', '-q', '--allow-empty', '-m', 'mine')
            mine = git('-C', self.wt(rid), 'rev-parse', 'HEAD') if here else None
            git('-C', seed, 'commit', '-q', '--allow-empty', '-m', f'theirs {rid}')
            git('-C', seed, 'push', '-q', self.code, f'HEAD:refs/heads/ab/{rid}')
            theirs = git('-C', seed, 'rev-parse', 'HEAD')
            acts = self.tick()
            self.assertEqual(git('-C', self.wt(rid), 'rev-parse', 'HEAD'), mine if here == 'both' else theirs, here)
            self.assertEqual([a['item'] for a in acts if a['action'] == 'card_fetch'], [rid] if here == 'both' else [])

    def plan_part(self, **policy):
        """The host's policy with its code repository and `policy`; -> (the plan card, ann's part of it)."""
        write_policy(self.api.fdir, dict({'worktrees': {'scripts': {'repo': self.code}}}, **policy))
        r1 = self.host.post('request', 'elsewhere', 'user', 'plan it', modify=False)['id']
        pid = self.host.post('request', 'elsewhere', 'user', 'make it', refs=[r1], modify=True)['id']
        return pid, self.card('part', parent=pid, modify=True)

    def test_a_plans_card_starts_from_the_plans_branch(self):
        """R16255 (the host's policy plan_branches): the claim makes plan/<P> on the host, the executor fetches it
        (its clone was pulled before) and the card's base is origin/plan/<P>, in the brief and AB_REMOTE too."""
        import json
        pid, rid = self.plan_part(plan_branches=True)
        seed = self.code + '-seed'
        git('-C', seed, 'commit', '-q', '--allow-empty', '-m', 'an earlier part')
        git('-C', seed, 'push', '-q', self.code, f'HEAD:refs/heads/plan/{pid}')
        self.tick()
        wt = self.reg().instances['fake-1']['worktree']
        self.assertEqual((wt['base'], wt['plan'], wt['branch']), (f'origin/plan/{pid}', pid, f'ab/{rid}'))
        self.assertEqual(git('-C', self.wt(rid), 'rev-parse', 'HEAD'), git('-C', seed, 'rev-parse', 'HEAD'))
        call = [c for c in self.rt.calls if c['op'] == 'start'][0]
        self.assertEqual(call['env']['AB_WORKTREE_BASE'], f'origin/plan/{pid}')
        self.assertIn(f'origin/plan/{pid}', call['brief'])
        with open(call['env']['AB_REMOTE'], encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['base'], f'origin/plan/{pid}')

    def test_a_plans_card_falls_back_to_the_base(self):
        pid, rid = self.plan_part(plan_branches=True)
        git('-C', self.clone, 'remote', 'set-url', 'origin', self.code + '-gone')     # the fetch fails
        acts = self.tick()
        self.assertEqual([a['item'] for a in acts if a['action'] == 'plan_fetch'], [rid])
        self.assertEqual(self.reg().instances['fake-1']['worktree']['base'], 'origin/master')

    def test_plan_branches_off_on_the_host_changes_nothing(self):
        pid, rid = self.plan_part(plan_branches=False)
        self.tick()
        wt = self.reg().instances['fake-1']['worktree']
        self.assertEqual((wt['base'], 'plan' in wt), ('origin/master', False))
        self.assertNotIn(f'plan/{pid}', self.branches(self.code))

    def test_a_done_cards_worktrees_and_branches_go_when_its_instance_ends(self):
        rid = self.card()
        self.tick()
        self.host.done(rid, self.on_host('fake-1'), 'ok')
        self.rt.finish('fake-1')
        self.tick()
        rec = self.reg().instances['fake-1']
        self.assertEqual(rec['state'], 'stopped')
        self.assertIs(rec['worktree_released'], True)
        self.assertFalse(os.path.exists(self.wt(rid)))
        self.assertNotIn(f'ab/{rid}', self.branches(self.clone))
        self.assertFalse(os.path.exists(self.kwt(rid)))
        self.assertNotIn(f'ab/{rid}', self.branches(self.kclone))

    def test_an_unfinished_card_keeps_its_worktree_for_its_next_run(self):
        rid = self.card()
        self.tick()
        with open(os.path.join(self.wt(rid), 'a.txt'), 'w', encoding='utf-8') as fh:
            fh.write('half\n')
        git('-C', self.wt(rid), 'commit', '-q', '-am', 'half')
        sha = git('-C', self.wt(rid), 'rev-parse', 'HEAD')
        self.host.release(rid, self.on_host('fake-1'))     # e.g. the lease ran out: the card is open again
        self.rt.finish('fake-1')
        self.tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'stopped')
        self.assertTrue(os.path.isdir(self.wt(rid)))
        self.tick()
        rec = self.reg().instances['fake-2']                # the same card claimed again: the same worktree
        self.assertEqual((rec['preclaimed'], rec['worktree']['path']), (rid, self.wt(rid)))
        self.assertEqual(git('-C', self.wt(rid), 'rev-parse', 'HEAD'), sha)

    def test_a_kept_worktree_goes_once_its_card_is_settled(self):
        from brickyard.daemon import knowtrees, worktrees
        from brickyard.daemon.policy import load_policy
        mine = self.card('mine')
        rid = self.card(assignee='bob', parent=mine)   # in ann's view (its parent is hers), never claimed here
        cfg = worktrees.config(load_policy(self.fam), {}, 'scripts')
        worktrees.card_create(cfg, rid)                # a tree left from an earlier run
        knowtrees.ensure(os.path.dirname(self.kclone), rid, member=True)
        self.tick()
        self.assertTrue(os.path.isdir(self.wt(rid)))        # still open: kept
        self.host.cancel(rid, 'user', 'not needed')
        self.tick()
        self.assertFalse(os.path.exists(self.wt(rid)))
        self.assertNotIn(f'ab/{rid}', self.branches(self.clone))
        self.assertFalse(os.path.exists(self.kwt(rid)))


class ExecutorInstanceEnvTests(ExecutorBase):
    """R14555: an instance the executor starts gets its AB_REMOTE file; it goes when the instance stops."""
    policy = dict(ExecutorBase.policy, rotate_at_tokens=150000)

    def test_start_writes_the_remote_file_and_stopping_removes_it(self):
        import json
        rid = self.card()
        self.tick()
        env = [c for c in self.rt.calls if c['op'] == 'start'][0]['env']
        path = env['AB_REMOTE']
        with open(path, encoding='utf-8') as fh:
            cfg = json.load(fh)
        self.assertEqual((cfg['instance'], cfg['member'], cfg['token'], cfg['url']),
                         (wire('fake-1'), 'ann', 't', 'https://host'))
        self.assertEqual((env['AB_INSTANCE'], bool(env.get('AB_BOARD'))), ('fake-1', True))   # local registry
        self.assertEqual(env['AB_ROTATE_TOKENS'], '150000')     # R14733: member instances rotate too
        self.assertNotIn('predecessor', cfg)           # only a rotation successor's file names one
        self.host.cancel(rid, 'user', 'not needed')
        self.tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'stopped')
        self.assertFalse(os.path.exists(path))         # it held the token

    def test_a_stray_file_is_swept(self):
        from brickyard.daemon.registry import runtime_dir
        d = os.path.join(runtime_dir(self.fam), 'remote')
        os.makedirs(d)
        stray = os.path.join(d, 'gone.json')
        with open(stray, 'w') as fh:
            fh.write('{}')
        self.tick()
        self.assertFalse(os.path.exists(stray))


class OwnerPortTests(unittest.TestCase):
    """R14985: the owner's daemon's port (boardport.owner_port) reads only what changed after its last load, yet has
    the fold as it is now: a child's parent, a lease that ran out, a `ran` record (no `updated` of their own)."""

    def setUp(self):
        from brickyard.daemon.boardport import owner_port
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = T0
        self.fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(self.fam)
        self.board = Board(os.path.join(self.fam, '_board'), clock=lambda: self.now)
        self.board.ensure()
        self.port = owner_port(self.fam, clock=lambda: self.now)

    def fresh(self):
        return Board(os.path.join(self.fam, '_board'), clock=lambda: self.now).fold()

    def test_incremental_load_matches_the_fold(self):
        par = self.board.post('request', 'scripts', 'user', 'parent')['id']
        held = self.board.post('request', 'scripts', 'user', 'held')['id']
        self.board.claim(held, 'scripts', 'w1', lease_s=600)
        _, items = self.port.load()
        seq = self.port.seq
        self.assertEqual(items[held]['state'], 'claimed')
        kid = self.board.post('request', 'scripts', 'user', 'child', parent=par)['id']
        self.board.ran(held, 'w1', 'opus', 'high')
        self.now += 3600                     # the claim's lease ran out: no event says so
        _, items = self.port.load()
        self.assertGreater(self.port.seq, seq)
        want = self.fresh()
        self.assertEqual(items[par]['children'], [kid])
        self.assertEqual(items[held]['state'], 'open')
        self.assertEqual(items[held]['runs'], want[held]['runs'])
        self.assertEqual({i: (it['state'], it.get('children')) for i, it in items.items()},
                         {i: (it['state'], it.get('children')) for i, it in want.items()})

    def test_global_calls_go_through_the_service(self):
        rid = self.board.post('request', 'scripts', 'user', 'card')['id']
        self.board.claim(rid, 'scripts', 'w1')
        self.board.wait(rid, 'w1', ['merges:1'], 'faster\n复查: 耗时 | 现在 3s | 预期 1s | 何时 1 次合并\n'
                        '怎么验证: 控制台 Tasks 里看', deadline_s=86400)    # a recheck: the card closes at once
        fired = self.port.fire_rechecks(self.now, lambda t, inst=None: 1)     # judged here, written there
        self.assertEqual([(c, w) for c, _, w in fired], [(rid, 'met')])
        self.assertEqual(self.fresh()[fired[0][1]]['parent'], rid)
        self.assertEqual(self.port.fire_rechecks(self.now, lambda t, inst=None: 1), [])
        other = self.board.post('request', 'scripts', 'user', 'stale')['id']
        self.board.claim(other, 'scripts', 'gone')
        self.assertFalse(self.port.give_back(other, 'someone-else'))
        self.assertTrue(self.port.give_back(other, 'gone'))
        self.assertEqual(self.fresh()[other]['state'], 'open')


class BoardWatchTests(unittest.TestCase):
    """R14987: the owner's daemon subscribes to its board's changes on the board service (/api/member/watch held,
    daemon/boardwatch.py) instead of reading _board/poke."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(self.fam)
        self.board = Board(os.path.join(self.fam, '_board'))
        self.board.ensure()

    def test_held_watch_answers_when_the_stamp_moves(self):
        """The daemon's watch is R14997's call (the console's push holds the same one): the board's change stamp."""
        from brickyard import memberwork
        from brickyard.members import OWNER
        self.board.post('request', 'scripts', 'user', 'one')
        stamp = memberwork.held_watch(self.fam, OWNER, {'api': memberwork.API_VERSION})['stamp']
        self.assertEqual(stamp, memberwork.watch_stamp(self.fam))
        naps = []

        def nap(_s):          # the hold's wait: a note is written meanwhile
            naps.append(1)
            self.board.note(next(iter(self.board.fold())), 'a note', by='user')
        body = {'api': memberwork.API_VERSION, 'since': stamp, 'hold_s': 5}
        got = memberwork.held_watch(self.fam, OWNER, body, nap=nap)
        self.assertNotEqual(got['stamp'], stamp)
        self.assertEqual(got['hold_s'], 5)
        self.assertEqual(len(naps), 1)
        from brickyard.daemon.boardport import watch_port
        self.assertEqual(watch_port(self.fam).watch(None, 0), got['stamp'])    # the daemon's port: the same stamp

    def test_watcher_rings_on_a_change_and_after_the_service_came_back(self):
        from brickyard.daemon import boardwatch
        from brickyard.daemon.boardport import watch_port
        rung = []
        self.board.post('request', 'scripts', 'user', 'one')
        w = boardwatch.Watcher(self.fam, hold_s=0, notify=lambda: rung.append(1))
        self.assertTrue(w.once())                  # the first look: the stamp as it is
        self.assertFalse(w.once())                 # nothing changed
        self.board.post('request', 'scripts', 'user', 'two')
        self.assertTrue(w.once())
        from brickyard import memberwork
        self.assertEqual(w.stamp, memberwork.watch_stamp(self.fam))
        self.assertEqual((w.changes, len(rung)), (2, 2))

        class Down:
            def watch(self, since, hold_s):
                raise BoardError('no service')
        w.port, w.retry_s = Down(), 0
        self.assertFalse(w.once())
        self.assertFalse(w.ok)
        w.port = watch_port(self.fam)
        self.assertTrue(w.once())                  # back: the run loop ticks at once
        self.assertEqual(len(rung), 3)

    def test_subscribers_hear_every_change(self):
        """R15621: the proposer thread is woken by the same board changes as the run loop."""
        from brickyard.daemon import boardwatch
        heard = []
        boardwatch.subscribe(self.fam, lambda: heard.append(1))
        self.addCleanup(boardwatch._SUBS.pop, boardwatch._key(self.fam), None)
        w = boardwatch.Watcher(self.fam, hold_s=0, notify=lambda: None)
        w.once()
        self.board.post('request', 'scripts', 'user', 'two')
        w.once()
        self.assertEqual(len(heard), 2)

    def test_selfcheck_starts_a_dead_watch_thread(self):
        from brickyard.daemon import boardwatch
        self.assertEqual(boardwatch.check(self.fam), '')        # no run loop here: nothing to check
        w = boardwatch.Watcher(self.fam, hold_s=1, notify=lambda: None)
        boardwatch._WATCHERS[boardwatch._key(self.fam)] = w     # never started: as a thread that died
        self.addCleanup(boardwatch.stop, self.fam)
        self.assertIn('started again', boardwatch.check(self.fam))
        self.assertTrue(boardwatch._WATCHERS[boardwatch._key(self.fam)].alive())


def _server_base():
    from test_ui import ServerBase
    return ServerBase


class EndToEndBase(_server_base()):
    """A test host (the console's real /api/member/* routes over HTTP, member `alice`) and a member executor on its
    own family folder; start() posts and assigns a card and ticks once, ab() runs `ab` with an instance's env."""
    runtime = False

    def setUp(self):
        super().setUp()
        from brickyard import members
        members.add(self.fdir, 'alice')
        got = members.add_machine(self.fdir, 'alice', 'box')       # R16747: the executor's own token
        self.tok, self.mid = got['token'], got['id']
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744
        root = os.path.join(self.tmp.name, 'member')
        self.fam = os.path.join(root, '.planning', 'fam')
        os.makedirs(self.fam)
        os.makedirs(os.path.join(root, '.planning', 'fam--scripts'))
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC)
        write_policy(self.fam, {'max_total': 3, 'usd_per_day': 10.0, 'max_concurrent_turns': 2})
        self.port = RemoteBoard({'url': self.c.base, 'family': os.path.basename(self.fdir), 'token': self.tok,
                                 'member': 'alice', 'machine': self.mid, 'headers': {'X-Forwarded-For': '203.0.113.9'}}, clock=_now)
        self.mrt = FakeRuntime()

    def start(self, **kw):
        from brickyard import memberwork
        cid = self.board.post('request', 'scripts', 'user', 'member work', **kw)['id']
        memberwork.assign(self.fdir, cid, 'alice')
        tick(self.fam, self.mrt, port=self.port, executor=True)
        env = [c for c in self.mrt.calls if c['op'] == 'start'][-1]['env']
        self.assertEqual(self.items()[cid]['instance'], f'm.alice.{self.mid}-{wire(env["AB_INSTANCE"])}')
        return cid, env

    def ab(self, env, *argv):
        import contextlib
        import io
        from unittest import mock
        from brickyard import cli, remote
        remote._CFG_MEMO.clear()
        remote._GUARD_MEMO.clear()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {k: env[k] for k in ('AB_REMOTE', 'AB_INSTANCE', 'AB_BOARD')}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(['--as', 'scripts', *argv])
        return rc, out.getvalue(), err.getvalue()


class ExecutorEndToEndTest(EndToEndBase):
    """R14555 acceptance: an instance started by the executor against a test host runs `ab wait / note / read /
    cause` there, and its modify guard refuses a write for a card the user did not authorize."""

    def test_ab_commands_of_an_executor_instance_reach_the_host(self):
        import json
        cid, env = self.start()
        self.assertEqual(self.ab(env, 'note', cid, '--text', 'found later')[0], 0)
        self.assertIn('found later', [n['text'] for n in self.items()[cid]['notes']])
        self.assertEqual(self.ab(env, 'read', cid)[0], 0)
        rc, out, err = self.ab(env, 'cause', cid, '--not-a-fix', 'a new feature')
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.items()[cid]['cause'].get('not_a_fix'), 'a new feature')
        rc, out, err = self.ab(env, 'post', '--to', 'scripts', '--parent', cid, '--title', 'a part')
        self.assertEqual(rc, 0, err)
        fields = os.path.join(self.tmp.name, 'fields.json')
        with open(fields, 'w', encoding='utf-8') as fh:
            json.dump({'conclusion': 'did it', 'explain': 'all fine', 'knowledge': 'none',
                       'basis': [{'fact': 'none (test)', 'from': 'none'}]}, fh)
        rc, out, err = self.ab(env, 'wait', cid, '--on', 'children', '--fields-file', fields)
        self.assertEqual(rc, 0, err)
        part = [i for i in self.items().values() if i.get('parent') == cid][0]['id']
        self.assertEqual(self.items()[cid]['waiting']['pending'], [f'child:{part} (open)'])

    def test_the_modify_guard_of_an_executor_instance_refuses_an_unauthorized_card(self):
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))
        import hook_entry
        from brickyard import remote
        cid, env = self.start(modify=False)
        repo = os.path.join(self.tmp.name, 'repo')
        os.makedirs(repo)
        write_policy(self.fam, {'max_total': 3, 'worktrees': {'scripts': {'repo': repo.replace('\\', '/')}}})
        remote._GUARD_MEMO.clear()
        data = {'hook_event_name': 'PreToolUse', 'tool_name': 'Edit',
                'tool_input': {'file_path': os.path.join(repo, 'x.py')}}
        out = hook_entry.dispatch(data, env={}, guard=hook_entry.guard_from_env(env))
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn(f'{cid} is not authorized', out['hookSpecificOutput']['permissionDecisionReason'])


class MemberGapsAcceptanceTest(EndToEndBase):
    """R14532 (R14507-5): R14443's member gaps, end to end on one test host (the console's real /api/member/* over
    HTTP) and one member executor; the agent's `ab` runs with the env the executor gave it, its hooks with the guard
    that env gives; the host's daemon settling waits is Board.settle. Gap 7 (the member's console shows their
    instances' live output) is not closed here: R14532's child card. The switch of an old
    runner.json machine by one restart: test_runner.RunnerShellTest."""

    def starts(self):
        return [c for c in self.mrt.calls if c['op'] == 'start']

    def on_host(self, inst):
        return f'm.alice.{self.mid}-{wire(inst)}'

    def reg(self):
        return Registry(self.fam)

    def fields(self):
        import json
        p = os.path.join(self.tmp.name, 'fields.json')
        with open(p, 'w', encoding='utf-8') as fh:
            json.dump({'conclusion': 'asked the user', 'explain': 'waiting for the answer', 'knowledge': 'none',
                       'basis': [{'fact': 'none (test)', 'from': 'none'}]}, fh)
        return p

    def ask(self, env, cid):
        import re
        rc, out, err = self.ab(env, 'post', '--to', 'user', '--kind', 'request', '--parent', cid,
                               '--title', 'which way, A or B?', '--body', 'context')
        self.assertEqual(rc, 0, err)
        qid = re.search(r'R\d+', out).group(0)
        self.assertEqual(self.items()[qid]['to'], 'user')
        return qid

    def edit(self, env, path):
        """The instance's PreToolUse hook on an Edit of `path` -> (decision, reason)."""
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))
        import hook_entry
        from brickyard import remote
        remote._CFG_MEMO.clear()
        remote._GUARD_MEMO.clear()
        data = {'hook_event_name': 'PreToolUse', 'tool_name': 'Edit', 'tool_input': {'file_path': path}}
        out = hook_entry.dispatch(data, env={}, guard=hook_entry.guard_from_env(env)) or {}
        h = out.get('hookSpecificOutput') or {}
        return h.get('permissionDecision'), h.get('permissionDecisionReason') or ''

    def test_gap1_a_question_answered_wakes_the_same_instance(self):
        """The instance asks and ends its turn holding its card: it stays, idle; the answer wakes it."""
        cid, env = self.start()
        inst = env['AB_INSTANCE']
        qid = self.ask(env, cid)
        self.mrt.finish(inst)
        tick(self.fam, self.mrt, port=self.port, executor=True)
        self.assertEqual(self.reg().instances[inst]['state'], 'active')     # parked, not stopped
        self.board.done(qid, 'user', 'A', force=True)  # the user answers on the host
        tick(self.fam, self.mrt, port=self.port, executor=True)
        wakes = [c for c in self.mrt.calls if c['op'] == 'send']
        self.assertEqual([c['instance'] for c in wakes], [inst])            # the same instance, woken
        self.assertIn(qid, wakes[0]['text'])
        self.assertEqual(len(self.starts()), 1)
        it = self.items()[cid]
        self.assertEqual((it['state'], it['instance']), ('claimed', self.on_host(inst)))
        self.assertEqual(self.items()[qid]['delivered_to']['to'], 'instance:' + self.on_host(inst))

    def test_gap1_ab_wait_on_the_question_resumes_the_card_with_the_answer(self):
        """`ab wait --on after:<q> --resume` hands the card to the board (no instance has to stay alive); the host
        settles it once answered and the card comes back to this member's executor with the answer."""
        cid, env = self.start()
        inst = env['AB_INSTANCE']
        qid = self.ask(env, cid)
        rc, out, err = self.ab(env, 'wait', cid, '--on', f'after:{qid}', '--resume', '--fields-file', self.fields())
        self.assertEqual(rc, 0, err)
        self.mrt.finish(inst)
        tick(self.fam, self.mrt, port=self.port, executor=True)
        self.assertEqual(self.reg().instances[inst]['state'], 'stopped')    # it holds nothing while the card waits
        self.board.done(qid, 'user', 'A', force=True)
        self.board.settle()
        tick(self.fam, self.mrt, port=self.port, executor=True)
        (later,) = self.starts()[1:]
        it = self.items()[cid]
        self.assertEqual((it['state'], it['instance']), ('claimed', self.on_host(later['instance'])))
        self.assertEqual(self.items()[qid]['delivered_to']['to'], cid)      # the answer went with the card

    def test_gap2_guards_refuse_an_unauthorized_card_and_a_card_without_a_cause(self):
        repo = os.path.join(self.tmp.name, 'repo')
        os.makedirs(repo)
        git('init', '-q', '-b', 'master', cwd=repo)
        git('commit', '-q', '--allow-empty', '-m', 'one', cwd=repo)
        write_policy(self.fam, {'max_total': 3, 'usd_per_day': 10.0, 'max_concurrent_turns': 2,
                                'worktrees': {'scripts': {'repo': repo.replace('\\', '/')}}})
        path = os.path.join(repo, 'x.py')
        cid, env = self.start(modify=False)
        decision, why = self.edit(env, path)
        self.assertEqual(decision, 'deny')
        self.assertIn(f'{cid} is not authorized', why)
        self.board.cancel(cid, 'user', 'next case')
        tick(self.fam, self.mrt, port=self.port, executor=True)
        cid, env = self.start(modify=True)
        decision, why = self.edit(env, path)
        self.assertEqual(decision, 'deny')
        self.assertIn(f'{cid} has no cause on record', why)
        self.assertEqual(self.ab(env, 'cause', cid, '--not-a-fix', 'a new feature')[0], 0)
        self.assertIsNone(self.edit(env, path)[0])      # let through once the cause is on record

    def test_gap3_a_card_cancelled_on_the_host_stops_its_instance(self):
        cid, env = self.start()
        inst = env['AB_INSTANCE']
        self.board.cancel(cid, 'user', 'not needed')
        tick(self.fam, self.mrt, port=self.port, executor=True)
        rec = self.reg().instances[inst]
        self.assertEqual(rec['state'], 'stopped')
        self.assertIn('cancelled', rec['stop_reason'])
        self.assertIn({'op': 'stop', 'instance': inst}, self.mrt.calls)  # its turn in flight was stopped
        self.assertFalse(os.path.exists(env['AB_REMOTE']))

    def test_gap4_a_plan_limit_holds_the_executor_instead_of_claiming_again(self):
        from brickyard import memberwork
        first, env = self.start()
        inst = env['AB_INSTANCE']
        self.mrt.turns[inst]['running'] = False         # the turn refused: the account hit its plan limit
        self.mrt.turns[inst]['tele'] = {'ended': True, 'ok': False, 'error': "You've hit your limit",
                                        'session': 's', 'plan_usage_pct': 100.0,
                                        'plan_usage_resets_t': _now() + 3600}
        ids = []
        for t in ('second', 'third'):
            ids.append(self.board.post('request', 'scripts', 'user', t)['id'])
            memberwork.assign(self.fdir, ids[-1], 'alice')
        for _ in range(3):
            tick(self.fam, self.mrt, port=self.port, executor=True)
        items = self.items()
        self.assertEqual([items[i]['state'] for i in ids], ['open', 'open'])
        self.assertEqual((items[first]['state'], items[first]['instance']), ('claimed', self.on_host(inst)))
        self.assertIn('plan usage limit', self.reg().data['not_started']['scripts'])
        self.assertEqual(len(self.starts()), 1)

    def handoff(self, env, *argv):
        """`handoff <argv>` run by the instance whose env this is -> (rc, out, err)."""
        import contextlib
        import io
        from unittest import mock
        from brickyard import handoff, remote
        remote._CFG_MEMO.clear()
        remote._GUARD_MEMO.clear()
        out, err = io.StringIO(), io.StringIO()
        keys = ('AB_REMOTE', 'AB_INSTANCE', 'AB_BOARD', 'AB_WORKLOAD', 'AB_PREDECESSOR')
        with mock.patch.dict(os.environ, {k: env[k] for k in keys if k in env}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = handoff.main(['--as', 'scripts', *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_gap5_a_long_context_hands_the_card_to_a_successor_that_keeps_it(self):
        """R14733: past rotate_at_tokens the executor sends the rotation message; the instance's `handoff write`
        posts the record on the host and keeps its card; when its turn ends the executor starts a successor and
        moves the card to it (never open in between); the successor reads the hand-off and holds the card."""
        import json
        cid, env = self.start()
        inst = env['AB_INSTANCE']
        self.assertEqual(env['AB_ROTATE_TOKENS'], '150000')
        self.mrt.finish(inst, context_tokens=160000)
        tick(self.fam, self.mrt, port=self.port, executor=True)
        sends = [c for c in self.mrt.calls if c['op'] == 'send' and c['instance'] == inst]
        self.assertEqual(len(sends), 1)
        self.assertIn('rotation', sends[0]['text'])
        rc, out, err = self.handoff(env, 'write', '--doing', 'half of the parser', '--next', 'finish the parser',
                                    '--thread', 'the user has not confirmed the format')
        self.assertEqual(rc, 0, err)
        it = self.items()[cid]
        self.assertEqual((it['state'], it['instance']), ('claimed', self.on_host(inst)))   # kept, not released
        self.mrt.finish(inst)
        tick(self.fam, self.mrt, port=self.port, executor=True)
        (succ,) = self.starts()[1:]
        new = succ['instance']
        self.assertEqual(self.reg().instances[new]['predecessor'], inst)
        self.assertEqual(self.reg().instances[inst]['state'], 'stopped')
        it = self.items()[cid]
        self.assertEqual((it['state'], it['instance']), ('claimed', self.on_host(new)))
        ops = [e['op'] for e in self.board.events() if e.get('id') == cid]
        self.assertNotIn('release', ops)                  # the card never went back to the queue
        ho = [i for i in self.items().values() if i.get('type') == 'handoff']
        self.assertEqual([h['poster'] for h in ho], [self.on_host(inst)])
        with open(succ['env']['AB_REMOTE'], encoding='utf-8') as fh:
            cfg = json.load(fh)
        self.assertEqual((cfg['predecessor'], cfg['handoff']), (wire(inst), ho[0]['id']))
        rc, out, err = self.handoff(succ['env'], 'show', '--latest')
        self.assertEqual(rc, 0, err)
        self.assertIn('next step: finish the parser', out)
        self.assertIn('open thread: the user has not confirmed the format', out)
        self.assertIn(cid, out)
        rc, out, err = self.handoff(succ['env'], 'reclaim', '--latest')
        self.assertEqual(rc, 0, err)
        self.assertIn(f'claimed: {cid}', out)
        self.assertIn('member work', out)                 # the card as a claim prints it
        self.assertIn('scripts', self.items()[ho[0]['id']].get('readers') or [])   # show marked it read
        tick(self.fam, self.mrt, port=self.port, executor=True)
        self.assertEqual(self.items()[cid]['instance'], self.on_host(new))
        self.assertEqual(len(self.starts()), 2)

    def test_gap6_a_process_the_instance_registered_is_met_after_it_ends(self):
        """R14532: the instance's AB_BOARD is <family>/_board, so `ab proc` registers where kept_procs reads (it
        was the family folder: the registration went one folder up and the process was reported unregistered)."""
        import subprocess
        from brickyard import procs
        cid, env = self.start()
        inst = env['AB_INSTANCE']
        self.assertEqual(os.path.normcase(env['AB_BOARD']), os.path.normcase(os.path.join(self.fam, '_board')))
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        self.addCleanup(lambda: p.poll() is None and p.kill())
        rc, out, err = self.ab(env, 'proc', 'add', '--pid', str(p.pid), '--label', 'a long job', '--keep')
        self.assertEqual(rc, 0, err)
        self.assertEqual([e['pid'] for e in procs.read_procs(self.fam, 'scripts', inst)], [p.pid])
        self.assertEqual(self.items()[cid]['waiting']['on'], [f'proc:{p.pid}'])
        self.mrt.finish(inst)
        tick(self.fam, self.mrt, port=self.port, executor=True)
        self.assertTrue(self.items()[cid].get('waiting'))     # still running: the card keeps waiting
        # R16747: another executor of alice's, on a machine where no such process is: not its wait to meet
        from brickyard import members
        two = members.add_machine(self.fdir, 'alice', 'two')
        port2 = RemoteBoard(dict(self.port.cfg, token=two['token'], machine=two['id']), clock=_now)
        self.assertEqual((list(self.port.proc_gates()), port2.proc_gates()), ([p.pid], {}))
        p.kill()
        p.wait()
        tick(self.fam, self.mrt, port=self.port, executor=True)
        it = self.items()[cid]
        self.assertFalse(it.get('waiting'))
        self.assertTrue(any('a long job' in n['text'] for n in it['notes']), it['notes'])
        self.assertEqual(procs.read_procs(self.fam, 'scripts', inst), [])


def _now():
    import time
    return time.time()


class PortTests(unittest.TestCase):
    def test_wire_names_fit_the_hosts_instance_rule(self):
        from brickyard.memberwork import INST_RE
        self.assertTrue(INST_RE.fullmatch(wire('0b6c1f8e-3c2a-4d7e-9a51-1234567890ab')))

    def test_a_refusal_becomes_a_conflict_and_host_only_calls_refuse(self):
        def call(path, body):
            raise RemoteError('refused', 3)
        port = RemoteBoard({'member': 'ann'}, clock=lambda: 0, call=call)
        with self.assertRaises(Conflict):
            port.claim('R1', 'scripts', 'fake-1')
        with self.assertRaises(NotImplementedError):
            port.grant('R1', 'daemon')

    def test_a_claim_whose_reply_was_lost_is_still_ours(self):
        """R19343-2: the board service wrote the claim and went away before it answered; the port asks again: the
        daemon starts the instance it claimed for, and another instance is still refused."""
        from brickyard import members, memberwork, remote
        with tempfile.TemporaryDirectory() as fdir:
            with open(os.path.join(fdir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
                fh.write(SPEC)
            write_policy(fdir, dict({'scale_by_backlog': True}, **ExecutorBase.policy))
            board = Board(os.path.join(fdir, '_board'))
            rid = board.post('request', 'scripts', 'user', 'x')['id']
            claims = []

            def call(cfg, path, body=None):
                try:
                    got = memberwork.handle(path, fdir, members.OWNER, dict(body or {}, api=memberwork.API_VERSION))
                except (memberwork.MemberApiError, Conflict) as e:
                    raise RemoteError(str(e), 3) from None
                if path == '/api/member/claim':
                    claims.append(body['instance'])
                    if len(claims) == 1:
                        raise RemoteError('connection closed before the reply', 5)
                return got
            port = RemoteBoard({'url': 'http://127.0.0.1:1', 'family': 'fam', 'token': 't', 'member': members.OWNER,
                                'fdir': fdir}, clock=time.time)
            with unittest.mock.patch.object(remote, 'call', call), \
                    unittest.mock.patch('brickyard.daemon.boardport.inproc', lambda: False), \
                    unittest.mock.patch.object(RemoteBoard, '_find_service', lambda *a: None):
                acts = tick(fdir, FakeRuntime(), port=port)
                self.assertEqual(len(claims), 2, acts)
                self.assertEqual(claims[0], claims[1])
                with self.assertRaises(Conflict):
                    port.claim(rid, 'scripts', 'w2')
            it = board.fold()[rid]
            self.assertEqual((it['state'], it['instance']), ('claimed', claims[0]))
            self.assertEqual([r['id'] for r in Registry(fdir).active()], [claims[0]])     # it runs
            self.assertEqual(sum(e['op'] == 'claim' for e in board.events()), 1)                # written once

    def test_local_board_is_todays_board(self):
        with tempfile.TemporaryDirectory() as d:
            b = LocalBoard(os.path.join(d, '_board'), clock=lambda: T0)
            b.ensure()
            rid = b.post('request', 'scripts', 'user', 'x')['id']
            evs, items = b.load(T0)
            self.assertEqual((len(evs), items[rid]['state'], b.member), (1, 'open', None))


class OwnerRoutes(HostRoutes):
    """R14783: the same routes for the owner's token (members.OWNER): no member to add, Cooperate not needed."""

    def __init__(self, fdir, clock):
        from brickyard import members, memberwork
        self.fdir, self.member, self.calls = fdir, members.OWNER, []
        self.mw = memberwork
        self.patch = unittest.mock.patch.object(
            memberwork, '_board', lambda d: Board(os.path.join(d, '_board'), clock=clock))
        self.patch.start()


class OwnerExecutorTests(ExecutorBase):
    """R14783 (R14508-3): the owner's executor is the same executor over the owner's own family folder: the board
    service's routes with the owner token, the instances under their own names, the unassigned cards its work; while
    it runs the daemon leaves the working half to it (ownerexec.running), both on the one registry."""

    def setUp(self):
        super().setUp()
        self.host = Board(os.path.join(self.fam, '_board'), clock=lambda: self.now)   # the owner's own family
        self.host.ensure()
        self.api.patch.stop()
        self.api = OwnerRoutes(self.fam, lambda: self.now)
        self.addCleanup(self.api.patch.stop)
        from brickyard import members
        self.port = RemoteBoard({'url': 'http://127.0.0.1:1', 'family': 'fam', 'token': 't',
                                 'member': members.OWNER}, clock=lambda: self.now, call=self.api)
        self.executor_runs()

    def on_host(self, inst):
        return inst

    def tick(self, advance=60.0):
        """R14808: the daemon's tick (its reconcile writes the start / scale proposals), then the executor's."""
        self.daemon_tick(advance)
        return self.exec_tick(0.0)

    def exec_tick(self, advance=60.0):
        self.now += advance
        return tick(self.fam, self.rt, now=self.now, port=self.port, executor=True)

    def daemon_tick(self, advance=60.0):
        self.now += advance
        return tick(self.fam, self.rt, now=self.now)

    def executor_runs(self):
        from brickyard.daemon import ownerexec
        ownerexec.write_record(self.fam, ['test'])
        self.addCleanup(ownerexec.drop_record, self.fam)

    def test_claims_the_unassigned_cards_under_the_instances_own_names(self):
        mine = self.card(assignee=None)
        ann = self.card('ann card', assignee='ann')
        self.tick()
        items = self.host.fold()
        self.assertEqual((items[mine]['state'], items[mine]['instance']), ('claimed', 'fake-1'))
        self.assertEqual(items[ann]['state'], 'open')
        rec = self.reg().instances['fake-1']
        self.assertEqual(rec['preclaimed'], mine)
        self.assertNotIn('AB_REMOTE', self.rt.calls[0].get('env') or {})    # the owner's `ab` reads its board
        last = self.reg().data.get('last_tick')
        self.exec_tick()
        self.assertEqual(self.reg().data.get('last_tick'), last)             # the daemon's mark stays the daemon's
        self.assertEqual(self.reg().data.get('executor_tick'), self.now)
        self.rt.finish('fake-1')
        self.tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'active')   # its claim is its own name's

    def test_a_users_answer_wakes_its_asker_under_its_own_name(self):
        rid = self.card(assignee=None)
        self.tick()
        q = self.host.post('request', 'user', 'scripts', 'which way?', instance='fake-1', parent=rid)['id']
        self.rt.finish('fake-1')
        self.tick()
        self.host.done(q, 'user', 'A', force=True)
        self.tick()
        self.assertEqual(self.host.fold()[q]['delivered_to']['to'], 'instance:fake-1')

    def test_a_members_proc_wait_is_not_the_owners_to_meet(self):
        rid = self.card(assignee=None)
        self.tick()
        self.host.wait(rid, 'fake-1', ['proc:999999'], 'ran the job')
        self.assertEqual(self.port.proc_gates(), {999999: [rid]})
        self.host.claim(self.card('ann card', assignee='ann'), 'scripts', 'm.ann.x', extra={'member': 'ann'})
        other = [i for i in self.host.fold().values() if i.get('instance') == 'm.ann.x'][0]['id']
        self.host.wait(other, 'm.ann.x', ['proc:999998'], 'theirs')
        self.assertEqual(self.port.proc_gates(), {999999: [rid]})

    def test_the_daemon_leaves_the_working_half_to_a_running_owner_executor(self):
        rid = self.card(assignee=None)
        self.executor_runs()
        self.daemon_tick()
        self.assertEqual(self.host.fold()[rid]['state'], 'open')     # no start from the daemon while it runs
        self.assertEqual([c for c in self.rt.calls if c['op'] == 'start'], [])
        self.tick()
        self.assertEqual(self.host.fold()[rid]['instance'], 'fake-1')
        self.daemon_tick()                                            # the daemon keeps the executor's record
        self.assertEqual(self.reg().instances['fake-1']['state'], 'active')
        self.assertIsNotNone(self.reg().data.get('last_tick'))

    def test_a_daemon_tick_on_an_older_registry_does_not_write_a_stopped_instance_back_live(self):
        """R15877 (R15746): the executor stopped an instance and wrote its status `ending`; a daemon tick that read
        the registry before that (the two halves side by side, R15612) leaves the status file to the executor."""
        import json
        from brickyard.control.status import status_path
        from brickyard.daemon import core, registry
        self.card(assignee=None)
        self.tick()
        stale = registry._read_text(self.reg().path)
        self.assertEqual(json.loads(stale)['instances']['fake-1']['state'], 'active')
        r = self.reg()
        r.instances['fake-1']['state'] = 'stopping'
        r.save()
        self.rt.finish('fake-1')
        self.exec_tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'stopped')
        path = status_path(self.fam, 'scripts', 'fake-1')
        with open(path, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['state'], 'ending')

        class Older(registry.Registry):
            def __init__(s, family_dir, dry_run=False):
                super().__init__(family_dir, dry_run)
                s.base_text = stale
                s.data = registry._empty()
                s.data.update(json.loads(stale))
        with unittest.mock.patch.object(core, 'Registry', Older):
            self.daemon_tick()
        with open(path, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['state'], 'ending')
        self.assertEqual(self.reg().instances['fake-1']['state'], 'stopped')

    def gexec(self, advance=10.0):
        """R15611: the owner executor's run-loop tick (gated) -> the steps it ran."""
        from brickyard.daemon import clocks, core
        self.addCleanup(clocks.STATE.pop, clocks._key(self.fam, clocks.EXECUTOR), None)
        self.now += advance
        tick(self.fam, self.rt, now=self.now, port=self.port, executor=True, gated=True)
        return set(core.LAST_PHASES['phases'])

    def test_owner_executor_runs_each_step_by_its_triggers(self):
        """R15611 (R15527-1): first tick every step; a quiet one only the dispatch; a board event its steps."""
        first = self.gexec()
        self.assertTrue({'heartbeats', 'rotations', 'cancelled_claims', 'stopping', 'wakes'} <= first, first)
        self.gexec()
        quiet = self.gexec()
        self.assertIn('executor_starts', quiet)
        self.assertFalse(quiet & {'heartbeats', 'rotations', 'cancelled_claims', 'stopping', 'wakes'}, quiet)
        self.gexec()
        self.host.post('request', 'user', 'scripts', 'a question')
        ran = self.gexec()
        self.assertTrue({'cancelled_claims', 'stopping', 'wakes'} <= ran, ran)
        self.assertNotIn('rotations', ran)                      # a turn / control step
        rid = self.card(assignee=None)                          # the dispatch: the daemon's proposal, then a wake
        self.daemon_tick()
        self.gexec(0.0)
        self.assertEqual(self.host.fold()[rid]['instance'], 'fake-1')

    def test_the_daemons_gated_tick_rings_the_owner_executor(self):
        from brickyard import wakeup
        from brickyard.daemon import clocks, headclock
        from brickyard.daemon.registry import runtime_dir
        lis = wakeup.Listener([runtime_dir(self.fam)], name=wakeup.EXECUTOR_PORT_FILE)
        self.addCleanup(lis.close)
        self.addCleanup(clocks.STATE.pop, clocks._key(self.fam), None)
        self.addCleanup(headclock.forget, self.fam)
        self.addCleanup(headclock.join, self.fam, float('inf'))
        self.assertFalse(lis.wait(0.0))
        self.now += 60.0
        tick(self.fam, self.rt, now=self.now, gated=True)
        self.assertTrue(lis.wait(None))

    def test_owner_wait_ends_when_rung_due_or_the_keeper_says_so(self):
        from brickyard import wakeup
        from brickyard.daemon import cli, clocks
        from brickyard.daemon.registry import runtime_dir
        lis = wakeup.Listener([runtime_dir(self.fam)], name=wakeup.EXECUTOR_PORT_FILE)
        self.addCleanup(lis.close)
        rt = type('RT', (), {'watch_processes': False})()
        wakeup.ring(runtime_dir(self.fam))           # what a turn end / console action rings reaches it
        self.assertIsNone(cli._owner_wait(self.fam, rt, lis, cli._now(), lambda: 7))    # not the Keeper's 7
        self.assertEqual(cli._owner_wait(self.fam, rt, lis, cli._now(), lambda: 7, keep_every=0.05), 7)
        key = clocks._key(self.fam, clocks.EXECUTOR)
        self.addCleanup(clocks.STATE.pop, key, None)
        since = cli._now()
        clocks.STATE[key] = {'due': {'heartbeats': since + 0.2}}
        self.assertIsNone(cli._owner_wait(self.fam, rt, lis, since, lambda: 7))         # its due moment came

    def test_owner_wait_early_timeout_is_not_the_keepers_turn(self):
        """R15668: a listener wait that times out before the time it was asked for (Windows timer granularity, a
        loaded machine) is neither the due moment nor the Keeper's turn: the Keeper is asked only once keep_every
        has passed."""
        from brickyard.daemon import cli, clocks

        class EarlyListener:
            def wait(self, timeout):
                return False                        # times out at once, long before `timeout`
        rt = type('RT', (), {'watch_processes': False})()
        key = clocks._key(self.fam, clocks.EXECUTOR)
        self.addCleanup(clocks.STATE.pop, key, None)
        since = cli._now()
        clocks.STATE[key] = {'due': {'heartbeats': since + 0.2}}
        self.assertIsNone(cli._owner_wait(self.fam, rt, EarlyListener(), since, lambda: 7))

    def test_the_two_halves_do_not_wait_for_each_others_tick(self):
        """R15612: no lock over a whole tick between the daemon and the owner executor: the executor's tick holds
        only the working half's lock, the daemon's holds it only while no executor runs."""
        from brickyard.daemon.core_lib import Busy
        from brickyard.daemon.registry import runtime_dir, work_lock
        from brickyard.lock import FileLock
        rid = self.card(assignee=None)
        self.daemon_tick()
        with FileLock(os.path.join(runtime_dir(self.fam), 'daemon.lock'), timeout=1.0):   # a daemon tick runs
            self.exec_tick(0.0)
        self.assertEqual(self.host.fold()[rid]['instance'], 'fake-1')
        with work_lock(self.fam, 1.0):                # an executor tick runs: the daemon's deciding half goes on
            self.daemon_tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'active')
        from brickyard.daemon import ownerexec
        ownerexec.drop_record(self.fam)               # no executor: the daemon's tick is the working half's too
        with work_lock(self.fam, 1.0):
            self.now += 60.0
            with self.assertRaises(Busy):
                tick(self.fam, self.rt, now=self.now, lock_timeout=0.05)

    def test_without_an_owner_executor_the_daemon_runs_the_working_half_as_before(self):
        from brickyard.daemon import ownerexec
        rid = self.card(assignee=None)
        ownerexec.write_record(self.fam, ['test'])
        ownerexec.drop_record(self.fam)
        self.assertFalse(ownerexec.running(self.fam))
        self.daemon_tick()
        self.assertEqual(self.host.fold()[rid]['state'], 'claimed')

    # ---- R14808: the owner executor starts as the daemon does (tests/test_daemon.py: PolicyTests, CapTests,
    # BacklogTests.test_backlog_capped_by_the_plans_max, GlobalLimitTests / BudgetTests)
    def outcome(self, scenario, split):
        """Run `scenario(step)` on a fresh family, by the daemon alone (split False) or by the daemon + the owner
        executor -> what the user sees of the starts: started workloads, card states, held start/scale reasons,
        the decisions on proposals."""
        from brickyard.control.common import read_jsonl
        self.doCleanups()
        self.tearDown()
        self.setUp()
        if not split:
            from brickyard.daemon import ownerexec
            ownerexec.drop_record(self.fam)
        scenario(self.tick if split else self.daemon_tick)
        reg = self.reg()
        held = {k: v['reason'] for k, v in reg.data['held'].items() if k.startswith(('start:', 'scale:'))}
        dec = [(d['id'], d['decision'], d['by']) for d in read_jsonl(os.path.join(self.fam, '_board',
                                                                                  'decisions.jsonl'))]
        return {'started': [c['workload'] for c in self.rt.started()],
                'cards': sorted((i['title'], i['state']) for i in self.host.fold().values()),
                'held': held, 'decisions': dec}

    def same(self, scenario):
        daemon = self.outcome(scenario, False)
        owner = self.outcome(scenario, True)
        self.assertEqual(owner, daemon)
        return owner

    def plan(self, *rows):
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(SPEC.split('| scripts')[0] + '\n'.join(rows) + '\n')

    def test_a_paused_workload_starts_only_for_a_ready_card(self):
        # the daemon's rule (reconcile.candidates): paused keeps no warm instance, but a ready card still gets one
        # ("ready item(s) but spec says paused")
        idle = []

        def scenario(step):
            self.plan('| scripts | long | ai | paused | 3 | | |')
            step()
            step()
            idle.append(list(self.rt.started()))
            self.card(assignee=None)
            step()
        got = self.same(scenario)
        self.assertEqual(idle, [[], []])
        self.assertEqual((got['started'], got['cards']), (['scripts'], [('work', 'claimed')]))

    def test_a_human_or_script_workload_is_not_started(self):
        def scenario(step):
            self.plan('| scripts | long | ai | running | 3 | | |', '| desk | long | human | running | 1 | | |',
                      '| mirror | script | script | running | 1 | | |')
            self.host.post('request', 'desk', 'user', 'by hand')
            self.host.post('request', 'mirror', 'user', 'scripted')
            step()
            step()
        got = self.same(scenario)
        self.assertEqual(got['started'], [])
        self.assertIn('executor script', got['held']['start:mirror'])

    def test_the_plans_max_caps_the_starts(self):
        def scenario(step):
            self.plan('| scripts | long | ai | running | 1 | | |')
            write_policy(self.fam, {'scale_by_backlog': True, 'max_total': 5, 'max_concurrent_turns': 5})
            for n in range(3):
                self.card(f'w{n}', assignee=None)
            step()
            step()
        got = self.same(scenario)
        self.assertEqual(got['started'], ['scripts'])

    def test_over_budget_is_held_until_the_user_approves(self):
        from brickyard.control.reconcile import decide
        from brickyard.daemon.registry import day_of
        held = []

        def scenario(step):
            write_policy(self.fam, {'scale_by_backlog': True, 'max_total': 3, 'usd_per_day': 1.0})
            reg = self.reg()
            reg.data['spend'].append({'instance': 'old', 'turn': 1, 'usd': 1.5, 't': self.now,
                                      'day': day_of(self.now + 60)})
            reg.save()
            self.card(assignee=None)
            step()
            self.assertEqual(self.rt.started(), [])
            self.daemon_tick(0.0)        # the daemon alone (split: it leaves the hold to the executor) keeps it
            held.append(dict(self.reg().data['held']))
            decide(self.fam, 'start:scripts', 'approve', by='user', now=self.now)
            step()
        got = self.same(scenario)
        for h in held:
            self.assertIn('spend_over_budget: $1.50', h['start:scripts']['reason'])
        self.assertEqual(got['started'], ['scripts'])
        self.assertEqual(got['decisions'], [('start:scripts', 'approve', 'user')])   # no second one by policy

    def test_require_approval_holds_then_starts_on_approval(self):
        from brickyard.control.reconcile import decide

        def scenario(step):
            write_policy(self.fam, {'scale_by_backlog': True, 'max_total': 3, 'require_approval': ['scale']})
            self.card(assignee=None)
            step()
            self.assertIn('require_approval', self.reg().data['held']['start:scripts']['reason'])
            decide(self.fam, 'start:scripts', 'approve', by='user', now=self.now)
            step()
        got = self.same(scenario)
        self.assertEqual(got['started'], ['scripts'])

    # ---- R14811: start / keep / stop, restart:daemon, the switch, the console
    def test_switch_back_and_forth_keeps_the_live_instance(self):
        """The switch is one restart: an instance the daemon started lives on under the executor and back."""
        from brickyard.daemon import ownerexec
        ownerexec.drop_record(self.fam)
        rid = self.card(assignee=None)
        self.daemon_tick()                                            # the daemon starts it (no executor yet)
        self.assertEqual(self.host.fold()[rid]['instance'], 'fake-1')
        self.executor_runs()
        self.tick()
        self.tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'active')
        self.assertEqual([c['op'] for c in self.rt.calls].count('stop'), 0)
        ownerexec.drop_record(self.fam)                               # the executor stops: the daemon takes over
        self.daemon_tick()
        self.assertEqual(self.reg().instances['fake-1']['state'], 'active')
        self.assertEqual(self.host.fold()[rid]['state'], 'claimed')
        self.assertEqual(len(self.rt.started()), 1)

    def test_keeper_stops_on_terminate_policy_off_or_a_long_gone_daemon(self):
        from brickyard.daemon import ownerexec, power
        clock = [1000.0]
        held = [True]
        k = ownerexec.Keeper(self.fam, ownerexec.read_record(self.fam), clock=lambda: clock[0],
                             daemon_held=lambda f: held[0])
        self.assertIsNone(k.should_stop())
        held[0] = False                                               # a daemon restart: a gap of seconds
        self.assertIsNone(k.should_stop())
        clock[0] += 30
        held[0] = True
        self.assertIsNone(k.should_stop())
        held[0] = False
        self.assertIsNone(k.should_stop())
        clock[0] += ownerexec.DAEMON_GONE_S
        self.assertIn('no daemon', k.should_stop())
        held[0] = True
        with unittest.mock.patch.dict(os.environ, {'AB_OWNEREXEC': 'off'}):
            self.assertIn('owner_executor', k.should_stop())
        power.write_shutdown(self.fam)
        self.assertIn('terminated', k.should_stop())

    def test_restart_due_when_a_loaded_file_changed(self):
        from brickyard.daemon import ownerexec
        rec = ownerexec.read_record(self.fam)
        self.assertIn('daemon/core_executor.py', rec['modules'])
        k = ownerexec.Keeper(self.fam, dict(rec, started_t=time.time() + 3600, ctime=None))
        self.assertFalse(k.restart_due())
        k = ownerexec.Keeper(self.fam, dict(rec, started_t=1.0, ctime=None))
        self.assertTrue(k.restart_due())

    def test_restart_daemon_is_met_once_daemon_and_executor_run_the_commit(self):
        from brickyard.daemon import headclock, ownerexec, selfrestart
        rid = self.card(assignee=None)
        self.tick()
        self.host.wait(rid, 'fake-1', ['restart:daemon'], 'live after the restart', commit='abc1234')
        selfrestart.write_record(self.fam, ['run'])
        dpid = os.getpid()
        have = {dpid: True}

        class T:
            family_dir, now, board = self.fam, time.time(), self.host
            restart_code_newer = {'daemon': lambda r: True, 'console': lambda r: True}
            log = staticmethod(lambda what, **k: self.assertNotIn('error', what))

            @staticmethod
            def card_loaded(it, rec):
                return have.get(rec.get('_who', rec['pid']))
        ownerexec.save_record(self.fam, dict(ownerexec.read_record(self.fam), _who='x'))
        have['x'] = False                                            # the executor still runs the old code
        headclock.apply_restart_waits(T, headclock.plan_restart_waits(T))
        self.assertIn('restart:daemon', self.host.fold()[rid]['waiting']['on'])
        self.assertNotIn('restart:daemon', self.host.fold()[rid]['waiting']['resolved'])
        have['x'] = True                                             # it restarted on the commit
        headclock.apply_restart_waits(T, headclock.plan_restart_waits(T))
        w = self.host.fold()[rid].get('waiting')
        self.assertTrue(not w or 'restart:daemon' in w['resolved'], w)

    def test_executor_wait_wakes_when_an_instance_process_ends(self):
        import subprocess
        import sys as _sys
        from brickyard.daemon import cli
        from brickyard.daemon.registry import Registry
        p = subprocess.Popen([_sys.executable, '-c', 'import time; time.sleep(1.5)'])
        self.addCleanup(p.wait)
        from brickyard.procs import proc_ctime
        r = Registry(self.fam)
        r.instances['w-1'] = {'id': 'w-1', 'workload': 'scripts', 'state': 'active',
                              'handle': {'pid': p.pid, 'ctime': proc_ctime(p.pid)}}
        r.save()
        rt = type('RT', (), {'watch_processes': True})()
        self.assertTrue(cli._executor_wait(self.fam, rt, 3600.0))      # False when the time ran out

    def test_proposer_writes_a_new_cards_start_without_a_daemon_tick_and_rings_the_executor(self):
        """R15621: the daemon's proposer thread reconciles on a board change (not after the running tick's steps) and
        rings the owner executor, whose next tick starts the card -- no daemon tick in between."""
        from brickyard.daemon import proposer
        self.daemon_tick()                       # the run loop's first tick: the reconcile policy it uses
        rid = self.card(assignee=None)
        rung, said = [], []
        p = proposer.Proposer(self.fam, ring=rung.append, out=said.append)
        self.assertTrue(p.once())
        self.assertEqual(rung, [self.fam])
        self.assertIn('handed to the owner executor', said[0])
        # R15724: the hand-over is recorded for the console's "proposals" line
        handed = proposer.read_handed(self.fam)
        self.assertEqual([(x['kind'], x['ready']) for x in handed['proposals']], [('start', 1)])
        from types import SimpleNamespace
        from brickyard.ui.views_sessions import proposals_handed
        self.assertEqual(proposals_handed(SimpleNamespace(fdir=self.fam))['t'], handed['t'])
        self.exec_tick(0.0)
        self.assertEqual(self.host.fold()[rid]['state'], 'claimed')
        self.assertTrue(p.once())
        self.assertEqual(len(rung), 1)            # no new start proposal: nobody rung
        self.card('second', assignee=None)
        p.once()
        self.assertEqual(len(rung), 2)

    def test_proposer_does_nothing_without_an_owner_executor_or_a_tick_policy(self):
        from brickyard.daemon import proposer
        calls = []
        p = proposer.Proposer(self.fam, running=lambda f: True, propose=lambda f, o: calls.append(o))
        proposer._POLICY.pop(proposer._key(self.fam), None)
        self.assertFalse(p.once())               # no tick yet in this process
        proposer.note_policy(self.fam, {'max_total': 3})
        p.running = lambda f: False
        self.assertFalse(p.once())               # the daemon's tick proposes and starts itself
        self.assertEqual(calls, [])

    def test_owner_executor_wait_wakes_when_rung(self):
        """R15621: the owner executor's pause ends when the daemon's proposer rings it (ownerexec.ring)."""
        from brickyard import wakeup
        from brickyard.daemon import cli, ownerexec
        from brickyard.daemon.registry import runtime_dir
        lis = wakeup.Listener([runtime_dir(self.fam)], name=wakeup.EXECUTOR_PORT_FILE)
        self.addCleanup(lis.close)
        self.assertTrue(ownerexec.ring(self.fam))
        self.assertIsNone(cli._owner_wait(self.fam, self.rt, lis, cli._now(), lambda: 0))   # not the check's 0

    def test_owner_executor_without_once_runs_under_a_launcher(self):
        from brickyard import launcher
        from brickyard.daemon import cli, ownerexec
        got = {}

        def supervise(command, lock_path=None, name='', guard=None):
            got.update(argv=command(0)[0], lock=lock_path)
            return 0
        with unittest.mock.patch.object(launcher, 'supervise', supervise), \
                unittest.mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(launcher.ENV, None)
            self.assertEqual(cli.main(['--family-dir', self.fam, 'executor', '--owner']), 0)
        self.assertEqual(got['argv'][-5:], ['brickyard.daemon', '--family-dir', self.fam, 'executor', '--owner'])
        self.assertEqual(got['lock'], ownerexec.launcher_lock(self.fam))

    def test_console_daemon_card_shows_the_owner_executor(self):
        from types import SimpleNamespace
        from brickyard.ui.views_sessions import owner_executor
        self.exec_tick()
        snap = SimpleNamespace(fdir=self.fam, reg=self.reg())
        ox = owner_executor(snap)
        self.assertEqual((ox['running'], ox['pid'], ox['step']), (True, os.getpid(), None))
        self.assertNotIn('last_tick', ox)          # R15724: it ticks only when rung; an old tick says nothing
        # R15724: what it does now is its run loop's executor_step.json (the daemon's daemon_step.json is not it)
        from brickyard.daemon import ownerexec, progress
        progress.enable(self.fam, progress.EXECUTOR_FILE)
        try:
            progress.mark(self.fam, 'executor_starts', now=self.now)
        finally:
            progress.disable(self.fam)
        self.assertIsNone(progress.read(self.fam))
        ox = owner_executor(SimpleNamespace(fdir=self.fam, reg=self.reg()))
        self.assertEqual(ox['step'], {'name': 'executor_starts', 'since': self.now})
        ownerexec.drop_record(self.fam)
        ox = owner_executor(SimpleNamespace(fdir=self.fam, reg=self.reg()))
        self.assertEqual((ox['running'], ox['pid']), (False, None))

    def test_owner_config_reads_the_board_services_port_and_the_owner_token(self):
        from brickyard import boardsvc, members
        from brickyard.daemon import ownerexec
        with self.assertRaises(ValueError):
            ownerexec.owner_config(self.fam)
        boardsvc.write_record(self.fam, '127.0.0.1', 4321)
        cfg = ownerexec.owner_config(self.fam)
        self.assertEqual((cfg['url'], cfg['member'], cfg['family']), ('http://127.0.0.1:4321', members.OWNER, 'fam'))
        self.assertTrue(members.is_owner_token(self.fam, cfg['token']))


import unittest.mock  # noqa: E402,F401

if __name__ == '__main__':
    unittest.main()
