"""R14519 (R14507-2): the daemon's board port and its executor mode (daemon/boardport.py, daemon/core_executor.py).

The executor ticks against the host's real /api/member/* routes (memberwork.handle, R14595) over a real Board, so
what the executor's steps write lands on a board the test reads, under the host's `m.<member>.<inst>` names.
FakeRuntime plays the agent; no process starts."""
import os
import sys
import tempfile
import time
import unittest

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.daemon.boardport import RemoteBoard, wire  # noqa: E402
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
    def test_turn_slots_of_this_machine_limit_the_claims(self):
        ids = [self.card(f'w{n}') for n in range(3)]
        self.tick()
        items = self.host.fold()
        self.assertEqual(sorted(items[i]['state'] for i in ids), ['claimed', 'claimed', 'open'])
        self.assertIn('turn slots busy', self.reg().data['not_started']['scripts'])


def git(*args, cwd=None):
    import subprocess
    p = subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args], cwd=cwd,
                       capture_output=True, text=True, encoding='utf-8', errors='replace')
    if p.returncode:
        raise AssertionError(f'git {" ".join(args)}: {p.stderr or p.stdout}')
    return p.stdout.strip()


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

    @pytest.mark.always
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

    @pytest.mark.always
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

    @pytest.mark.always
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


def _now():
    import time
    return time.time()


class PortTests(unittest.TestCase):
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


class OwnerRoutes(HostRoutes):
    """R14783: the same routes for the owner's token (members.OWNER): no member to add, Cooperate not needed."""

    def __init__(self, fdir, clock):
        from brickyard import members, memberwork
        self.fdir, self.member, self.calls = fdir, members.OWNER, []
        self.mw = memberwork
        self.patch = unittest.mock.patch.object(
            memberwork, '_board', lambda d: Board(os.path.join(d, '_board'), clock=clock))
        self.patch.start()


class CrossCardChangeTests(unittest.TestCase):
    """R21363: an event that changes another card than its own (a repair card handed in, landed or cancelled; an
    answer handed over; a card merged into another) sends that one again too, so a port that asks for what changed
    since its last look has the board as it is now, not an hour later at the next whole read."""

    def setUp(self):
        from brickyard import members
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1.7e9
        self.b = Board(os.path.join(self.tmp.name, '_board'), clock=lambda: self.now)
        self.b.ensure()
        api = OwnerRoutes(self.tmp.name, lambda: self.now)
        self.addCleanup(api.patch.stop)
        self.port = RemoteBoard({'url': 'http://127.0.0.1:1', 'family': 'fam', 'token': 't',
                                 'member': members.OWNER}, clock=lambda: self.now, call=api)

    def same(self):
        """The port's look after a write -> its cards, the same as a fresh read of the board."""
        self.now += 1
        got, want = self.port.load()[1], self.b.fold()
        self.assertEqual(got, want)
        return got

    def deliver(self, rid, inst, branch):
        self.b.claim(rid, 'w', inst)
        self.b.done(rid, inst, 'changed it', extra={'merge': {
            'repo': 'r', 'base': 'master', 'branch': branch, 'path': 'wt', 'shas': [branch]}})

    def failed(self):
        """-> (a card whose merge failed, its repair card), the port up to date."""
        rid = self.b.post('request', 'w', 'user', 'change b', modify=True)['id']
        self.deliver(rid, 'i1', 'one')
        fix = self.b.post('request', 'w', 'daemon', 'repair it', modify=True, repairs=[rid])['id']
        self.b.mark_merge(rid, 'failed', fix=fix)
        self.assertEqual(self.same()[rid]['merge']['state'], 'failed')
        return rid, fix

    def test_repair_handed_in_and_landed(self):
        rid, fix = self.failed()
        self.deliver(fix, 'i2', 'two')
        m = self.same()[rid]['merge']
        self.assertEqual((m['state'], m['branch']), ('pending', 'two'))
        self.b.mark_merge(rid, 'merged')            # seen in base by its content: no commit named
        self.same()
        self.b.mark_merge(fix, 'merged', landed='abc')
        self.assertEqual(self.same()[rid]['merge']['landed'], 'abc')

    def test_repair_cancelled(self):
        rid, fix = self.failed()
        self.b.cancel(fix, 'not needed')
        self.assertEqual(self.same()[rid]['merge']['state'], 'dropped')

    def test_answer_handed_over_by_another_cards_event(self):
        q = self.b.post('request', 'user', 'w', 'which one?')['id']
        self.b.claim(q, 'user', 'console')
        self.b.done(q, 'console', 'the first')
        self.same()
        self.b.append({'op': 'post', 'kind': 'request', 'to': 'w', 'from': 'daemon', 'title': 'the answer',
                       'hands_over': q})
        self.assertTrue(self.same()[q]['delivered_to'])

    def test_card_merged_into_another(self):
        a = self.b.post('request', 'w', 'user', 'first')['id']
        self.same()
        self.b.append({'op': 'post', 'kind': 'request', 'to': 'w', 'from': 'user', 'title': 'second',
                       'body': 'also this', 'touches': ['x.py'], 'folded_into': a, 'fold_files': ['x.py']})
        self.assertIn('also this', self.same()[a]['body'])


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

import unittest.mock  # noqa: E402,F401


if __name__ == '__main__':
    unittest.main()
