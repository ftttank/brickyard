"""R14782 (R14508-1): the board service, its own process: /api/member/* for members and the owner's token, the
console forwarding to it (and answering itself while it is down)."""
import json
import os
import subprocess
import sys
import time
import unittest

import pytest
import unittest.mock
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)
sys.path.insert(0, HERE)

from brickyard import boardsvc, launcher, members, memberwork  # noqa: E402
from test_ui import ServerBase  # noqa: E402

API = memberwork.API_VERSION
FWD = {'X-Forwarded-For': '203.0.113.9'}


def post(base, path, body, headers):
    h = {'Content-Type': 'application/json', 'X-AB-UI': '1'}
    h.update(headers)
    req = urllib.request.Request(base + path, data=json.dumps(dict({'api': API}, **body)).encode('utf-8'),
                                 headers=h, method='POST')
    try:
        with urllib.request.urlopen(req) as r:           # R15024: no time limit (R11189)
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        with e:
            return e.code, json.loads(e.read() or b'{}')


def start_service(fdir, env):
    """-> (proc, record) of a `python -m brickyard.boardsvc` child once it wrote its record. The family folder is
    fresh, so any record is this child's: its pid is not compared with proc.pid, which under a Windows venv is the
    launcher's (Scripts\\python.exe starts the real interpreter as its own child, R14844). No deadline: a slow start
    under the full suite is waited out; a child that exits fails at once.
    R15024: started with the base interpreter, not the venv launcher, so `proc` IS the service: killing it and
    waiting for it means the service is gone (no longer answering, its files closed) before a test goes on or
    tearDown removes the folder. brickyard needs nothing from the venv (no dependencies; PYTHONPATH in env)."""
    python = getattr(sys, '_base_executable', None) or sys.executable
    proc = subprocess.Popen([python, '-m', 'brickyard.boardsvc', '--family-dir', fdir],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while True:
        rec = boardsvc.read_record(fdir)
        if rec:
            return proc, rec
        if proc.poll() is not None:
            raise AssertionError(f'the board service exited ({proc.returncode}) without writing its record')
        time.sleep(0.1)


class BoardServiceTest(ServerBase):
    """The acceptance: a real `python -m brickyard.boardsvc` process; a member's token (through the console's
    address, as an old runner calls) and the owner's token (straight to the service) each go through items, claim,
    post, done, wait, show and list."""
    runtime = False

    def setUp(self):
        super().setUp()
        self.alice = dict(FWD, Authorization='Bearer ' + members.add(self.fdir, 'alice'))
        self.box = dict(FWD, Authorization='Bearer ' + members.add_machine(self.fdir, 'alice', 'box')['token'])
        members.enable(self.fdir)
        self.owner = {'Authorization': 'Bearer ' + members.owner_token(self.fdir)}
        env = dict(os.environ, PYTHONPATH=SRC, **{launcher.ENV: '0'})   # serve in this child, no launcher
        self.proc, rec = start_service(self.fdir, env)
        self.svc = f'http://127.0.0.1:{rec["port"]}'

    def tearDown(self):
        self.proc.kill()
        self.proc.wait()
        super().tearDown()

    def console(self, path, body, headers):
        return post(self.c.base, path, body, headers)

    def flow(self, call, inst, owner):
        """items / claim / post / show / list / done on one card, wait on a second; -> the two card ids."""
        cards = []
        for title in ('first', 'second'):
            cid = self.board.post('request', 'scripts', 'user', title)['id']
            if not owner:
                self.assertEqual(self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[0], 200)
            cards.append(cid)
        a, b = cards
        code, res = call('/api/member/items', {})
        self.assertEqual(code, 200, res)
        self.assertTrue({a, b} <= {it['id'] for it in res['items']}, res)
        for cid in cards:
            code, res = call('/api/member/claim', {'id': cid, 'instance': inst})
            self.assertEqual(code, 200, res)
        holder = self.items()[a]['instance']
        code, res = call('/api/member/post', {'instance': inst, 'kind': 'request', 'to': 'scripts', 'from': 'scripts',
                                              'title': 'a child', 'parent': a})
        self.assertEqual(code, 200, res)
        child = res['id']
        code, res = call('/api/member/show', {'id': a})
        self.assertEqual(code, 200, res)
        self.assertIn('first', res['text'])
        code, res = call('/api/member/list', {'states': ['open', 'claimed']})
        self.assertEqual(code, 200, res)
        self.assertTrue({a, b, child} <= {it['id'] for it in res['items']}, res)
        self.board.cancel(child, 'user', 'not needed')
        code, res = call('/api/member/done', {'id': a, 'instance': inst, 'conclusion': 'did it',
                                              'basis': 'none (test)', 'result': 'fine'})
        self.assertEqual(code, 200, res)
        later = self.board.post('request', 'female', 'user', 'still open')['id']
        code, res = call('/api/member/wait', {'id': b, 'instance': inst, 'on': [f'after:{later}']})
        self.assertEqual(code, 200, res)
        self.assertEqual([x.split()[0] for x in res['pending']], [f'after:{later}'])
        return a, b, holder

    def test_owner_token_straight_to_the_service(self):
        call = (lambda p, body: post(self.svc, p, body, self.owner))
        a, b, holder = self.flow(call, 'scripts-1', owner=True)
        self.assertEqual(holder, 'scripts-1')               # its own instance name, no m.<member>.
        self.assertEqual(self.items()[a]['state'], 'done')
        code, res = call('/api/member/show', {'id': a})
        self.assertEqual(res['item']['id'], a)              # the whole card, not the member's cut
        code, res = call('/api/member/call', {'method': 'cancel', 'args': [b, 'scripts-1', 'no longer']})
        self.assertEqual(code, 200, res)
        self.assertEqual(self.items()[b]['state'], 'cancelled')
        code, res = call('/api/member/call', {'method': 'fold'})
        self.assertEqual(res['value'][b]['state'], 'cancelled')
        self.assertEqual(call('/api/member/call', {'method': 'compact'})[0], 400)   # not one of cli's calls
        # the owner token at this computer through the console works too; no token: 401 (R16741)
        self.assertEqual(self.console('/api/member/list', {}, self.owner)[0], 200)
        self.assertEqual(self.console('/api/member/list', {}, {})[0], 401)
        # a wrong token, and the service refuses a call without X-AB-UI
        self.assertEqual(post(self.svc, '/api/member/list', {}, {'Authorization': 'Bearer abo_x'})[0], 401)
        self.assertEqual(post(self.svc, '/api/member/list', {}, dict(self.owner, **{'X-AB-UI': '0'}))[0], 403)

NOBOARD = os.path.join(HERE, 'noboard_ab.py')


class OwnerAbTest(ServerBase):
    """R14784 (R14508-4): the owner's `ab` goes through the board service: with its board folder unreadable
    (tests/noboard_ab.py refuses every open / listdir under it) the everyday commands still work against a real
    service process, print what the in-process path prints, and with no service they fail clearly (exit 5)."""
    runtime = False

    def setUp(self):
        super().setUp()
        self.bdir = os.path.join(self.fdir, '_board')
        self.env = {k: v for k, v in os.environ.items() if k != 'AB_BOARD_TRANSPORT'}   # the real path
        env = dict(self.env, PYTHONPATH=SRC, **{launcher.ENV: '0'})
        self.proc, _ = start_service(self.fdir, env)

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        super().tearDown()

    def ab(self, *argv, inst='scripts-1', inproc=False):
        """-> (exit code, stdout, stderr) of `ab --board <board> --as scripts --instance <inst> ...`, the board
        folder unreadable unless `inproc` (then the files are read in that process, as before R14784)."""
        env = dict(self.env, PYTHONPATH=SRC, PYTHONIOENCODING='utf-8')
        base = ['--board', self.bdir, '--as', 'scripts', '--instance', inst] + list(argv)
        cmd = [sys.executable, '-m', 'brickyard'] + base if inproc else [sys.executable, NOBOARD, self.bdir] + base
        if inproc:
            env['AB_BOARD_TRANSPORT'] = 'inproc'
        r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', env=env, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout.strip(), r.stderr

    def fields(self, name, conclusion):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'conclusion': conclusion, 'explain': '做完了。', 'basis': [
                {'fact': 'none (a test)', 'from': 'none'}], 'knowledge': 'none'}, fh, ensure_ascii=False)
        return path

    def ok(self, *argv, **kw):
        code, out, err = self.ab(*argv, **kw)
        self.assertEqual(code, 0, out + err)
        self.assertNotIn('NOBOARD', err)
        return out

    @pytest.mark.always
    def test_everyday_commands_with_the_board_folder_unreadable(self):
        a = self.ok('post', '--to', 'scripts', '--title', 'first card', '--touches', '-').split()[0]
        b = self.ok('post', '--to', 'scripts', '--title', 'second card', '--touches', '-').split()[0]
        self.assertIn('first card', self.ok('claim', a))
        self.ok('claim', b)
        self.assertEqual(self.ok('show', a), self.ok('show', a, inproc=True))    # the same lines as before
        self.assertEqual(json.loads(self.ok('--json', 'show', a))['id'], a)
        listed = self.ok('list', '--state', 'claimed')
        self.assertIn(a, listed)
        self.assertEqual(listed, self.ok('list', '--state', 'claimed', inproc=True))
        self.ok('note', a, '--text', 'a fact')
        self.ok('renew', a)
        self.ok('inbox', '--peek')
        later = self.board.post('request', 'female', 'user', 'still open')['id']
        out = self.ok('wait', b, '--on', f'after:{later}', '--fields-file', self.fields('w.json', '等它'))
        self.assertIn(f'waits on after:{later}', out)
        self.assertIn(f'done {a}', self.ok('done', a, '--no-autocommit', '--fields-file',
                                           self.fields('d.json', '完成')))
        c = self.ok('post', '--to', 'scripts', '--title', 'third', '--touches', '-').split()[0]
        self.ok('cancel', c, '--reason', 'not needed')
        items = self.items()
        self.assertEqual((items[a]['state'], items[b]['state'], items[c]['state']), ('done', 'claimed', 'cancelled'))
        self.assertEqual(items[a]['instance'], 'scripts-1')
        # a refusal keeps the board's own message and exit code
        code, out, err = self.ab('claim', a)
        self.assertEqual(code, 3, err)
        code, out, err = self.ab('show', 'R99999')
        self.assertEqual((code, err.strip()), (4, 'ab: no item R99999'))

    def test_no_service_is_a_clear_error_not_a_local_read(self):
        self.board.post('request', 'scripts', 'user', 'x')
        self.proc.kill()
        self.proc.wait()
        code, out, err = self.ab('list')
        self.assertEqual(code, 5, out + err)
        self.assertIn('board service', err)
        self.assertNotIn('NOBOARD', err)          # it did not try the files
        os.remove(boardsvc.record_path(self.fdir))
        code, out, err = self.ab('show', 'R1')
        self.assertEqual(code, 5, out + err)
        self.assertIn('no board service recorded', err)


class OwnerMemberAcceptanceTest(ServerBase):
    """R14812 (R14783-3) acceptance: the owner's machine as it runs now -- a real board service process, the daemon's
    tick (the global half) and the owner executor (the working half: RemoteBoard with the owner token, over HTTP to
    that service; this test process stands in for it, ownerexec.json names it) on the owner's family -- beside one
    member executor on its own family folder (the console's address: it forwards /api/member/* to the service and
    serves /git/). FakeRuntime plays each machine's agents; their `ab` and `handoff` run with the env their executor
    gave them. One owner card (unassigned) and one member card (assigned to alice) go through each case side by side."""
    runtime = False

    def setUp(self):
        super().setUp()
        from polfile import write_policy
        from test_boardport import SPEC as MEMBER_SPEC
        from brickyard.daemon import ownerexec
        from brickyard.daemon.boardport import RemoteBoard
        from brickyard.runtime import FakeRuntime
        members.add(self.fdir, 'alice')
        got = members.add_machine(self.fdir, 'alice', 'box')       # R16747: the executor's own token
        self.tok, self.mid = got['token'], got['id']
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744
        self.pol = {'max_total': 4, 'usd_per_day': 10.0, 'max_concurrent_turns': 4, 'scale_by_backlog': True}
        write_policy(self.fdir, self.pol)
        self.proc, rec = start_service(self.fdir, dict(os.environ, PYTHONPATH=SRC, **{launcher.ENV: '0'}))
        self.svc = f'http://127.0.0.1:{rec["port"]}'
        self.ort = FakeRuntime()
        self.oport = RemoteBoard(ownerexec.owner_config(self.fdir), clock=time.time)
        self.assertEqual(self.oport.cfg['url'], self.svc)
        ownerexec.write_record(self.fdir, ['test'])      # the owner executor runs: the daemon leaves it the work
        # the member's own folder has another name: a test's policy file has one section per family folder name
        # (polfile), and the member's machine has its own policy
        root = os.path.join(self.tmp.name, 'member')
        self.mfam = os.path.join(root, '.planning', 'mfam')
        os.makedirs(self.mfam)
        os.makedirs(os.path.join(root, '.planning', 'mfam--scripts'))
        with open(os.path.join(self.mfam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(MEMBER_SPEC)
        write_policy(self.mfam, {'max_total': 3, 'usd_per_day': 10.0, 'max_concurrent_turns': 2})
        self.mport = RemoteBoard({'url': self.c.base, 'family': 'fam', 'token': self.tok, 'member': 'alice', 'machine': self.mid,
                                  'headers': FWD}, clock=time.time)
        self.mrt = FakeRuntime()
        # real instance ids are uuids; the fake's fake-<n> would give both machines a `fake-1`, and a hand-off names
        # its writer by the writer's own id
        ids = iter(range(1, 100))
        self.mrt.new_instance_id = lambda: f'mfake-{next(ids)}'

    def tearDown(self):
        from brickyard import gitserve
        self.proc.kill()
        self.proc.wait()
        for _ in range(gitserve.MAX_PROCS):     # test_gitserve R13789: transfers done before the folder goes
            self.srv.git_slots.acquire()
        super().tearDown()

    # ---- the two machines' rounds
    def daemon_tick(self):
        from brickyard.daemon import tick
        return tick(self.fdir, self.ort)

    def owner_tick(self):
        from brickyard.daemon import tick
        return tick(self.fdir, self.ort, port=self.oport, executor=True)

    def member_tick(self):
        from brickyard.daemon import tick
        return tick(self.mfam, self.mrt, port=self.mport, executor=True)

    def rounds(self, n=1):
        for _ in range(n):
            self.daemon_tick()
            self.owner_tick()
            self.member_tick()

    def on_host(self, inst):
        from brickyard.daemon.boardport import wire
        return f'm.alice.{self.mid}-{wire(inst)}'

    def owner_reg(self):
        from brickyard.daemon.registry import Registry
        return Registry(self.fdir)

    def member_reg(self):
        from brickyard.daemon.registry import Registry
        return Registry(self.mfam)

    @staticmethod
    def starts(rt):
        return [c for c in rt.calls if c['op'] == 'start']

    @staticmethod
    def sends(rt, inst):
        return [c for c in rt.calls if c['op'] == 'send' and c['instance'] == inst]

    def post_cards(self, owner='owner work', member='member work'):
        o = self.board.post('request', 'scripts', 'user', owner)['id']
        m = self.board.post('request', 'scripts', 'user', member)['id']
        memberwork.assign(self.fdir, m, 'alice')
        return o, m

    def start_both(self):
        """One card each, one round -> (owner card, member card, owner start call, member start call)."""
        o, m = self.post_cards()
        self.rounds()
        (os_,), (ms,) = self.starts(self.ort), self.starts(self.mrt)
        it = self.items()
        self.assertEqual((it[o]['state'], it[o]['instance']), ('claimed', os_['instance']))
        self.assertEqual((it[m]['state'], it[m]['instance']), ('claimed', self.on_host(ms['instance'])))
        return o, m, os_, ms

    # ---- what an instance runs
    def _run(self, main, env, argv):
        """`main(argv)` with the AB_* variables the executor gave the instance (`env`, its start's)."""
        import contextlib
        import io
        from unittest import mock
        from brickyard import remote
        remote._CFG_MEMO.clear()
        remote._GUARD_MEMO.clear()
        out, err = io.StringIO(), io.StringIO()
        sub = {k: v for k, v in env.items() if k.startswith('AB_')}
        with mock.patch.dict(os.environ, sub), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if 'AB_REMOTE' not in sub:
                os.environ.pop('AB_REMOTE', None)     # the owner's instance: its own board, no host
            rc = main(['--as', 'scripts', *argv])
        return rc, out.getvalue(), err.getvalue()

    def ab(self, env, *argv):
        from brickyard import cli
        rc, out, err = self._run(cli.main, env, argv)
        self.assertEqual(rc, 0, f'ab {argv}: {err}{out}')
        return out

    def handoff(self, env, *argv):
        from brickyard import handoff
        rc, out, err = self._run(handoff.main, env, argv)
        self.assertEqual(rc, 0, f'handoff {argv}: {err}{out}')
        return out

    def ask(self, env, cid):
        import re
        out = self.ab(env, 'post', '--to', 'user', '--kind', 'request', '--parent', cid, '--title',
                      'which way, A or B?', '--body', 'context')
        return re.search(r'R\d+', out).group(0)

    def fields(self):
        p = os.path.join(self.tmp.name, 'fields.json')
        with open(p, 'w', encoding='utf-8') as fh:
            json.dump({'conclusion': 'did it', 'explain': 'all fine', 'knowledge': 'none',
                       'basis': [{'fact': 'none (test)', 'from': 'none'}]}, fh)
        return p

    # ---- the cases
    @pytest.mark.always
    def test_each_executor_claims_its_own_cards_and_the_daemon_starts_none(self):
        o, m = self.post_cards()
        self.daemon_tick()
        self.assertEqual(self.starts(self.ort), [])                   # the global half starts nothing
        self.assertEqual(self.items()[o]['state'], 'open')
        self.rounds()
        it = self.items()
        self.assertEqual(it[o]['instance'], 'fake-1')                 # the owner's own instance name
        self.assertEqual(it[m]['instance'], self.on_host('mfake-1'))  # the member's under m.alice.
        self.assertEqual(self.owner_reg().instances['fake-1']['preclaimed'], o)
        self.assertNotIn('AB_REMOTE', self.starts(self.ort)[0]['env'])          # the owner's `ab` reads its board
        self.assertIn('AB_REMOTE', self.starts(self.mrt)[0]['env'])
        self.assertIsNotNone(self.owner_reg().data.get('executor_tick'))
        self.rounds()
        self.assertEqual((len(self.starts(self.ort)), len(self.starts(self.mrt))), (1, 1))   # no double start

    @pytest.mark.always
    def test_a_long_context_hands_each_card_to_a_successor(self):
        o, m, os_, ms = self.start_both()
        oi, mi = os_['instance'], ms['instance']
        self.ort.finish(oi, context_tokens=160000)
        self.mrt.finish(mi, context_tokens=160000)
        self.rounds()
        self.assertIn('rotation', self.sends(self.ort, oi)[-1]['text'])
        self.assertIn('rotation', self.sends(self.mrt, mi)[-1]['text'])
        self.handoff(os_['env'], 'write', '--doing', 'owner half', '--next', 'finish owner')
        self.handoff(ms['env'], 'write', '--doing', 'member half', '--next', 'finish member')
        self.ort.finish(oi)
        self.mrt.finish(mi)
        self.rounds()
        (_, osucc), (_, msucc) = self.starts(self.ort), self.starts(self.mrt)
        self.assertEqual(self.owner_reg().instances[osucc['instance']]['predecessor'], oi)
        self.assertEqual(self.member_reg().instances[msucc['instance']]['predecessor'], mi)
        self.assertEqual(self.owner_reg().instances[oi]['state'], 'stopped')
        self.assertEqual(self.member_reg().instances[mi]['state'], 'stopped')
        self.assertIn('next step: finish owner', self.handoff(osucc['env'], 'show', '--latest'))
        self.assertIn('next step: finish member', self.handoff(msucc['env'], 'show', '--latest'))
        self.handoff(osucc['env'], 'reclaim', '--latest')
        self.handoff(msucc['env'], 'reclaim', '--latest')
        self.rounds()
        it = self.items()
        self.assertEqual((it[o]['state'], it[o]['instance']), ('claimed', osucc['instance']))
        self.assertEqual((it[m]['state'], it[m]['instance']), ('claimed', self.on_host(msucc['instance'])))
        self.assertEqual((len(self.starts(self.ort)), len(self.starts(self.mrt))), (2, 2))   # nobody else took them

    @pytest.mark.always
    def test_handed_in_branches_land_through_the_owners_merge_train(self):
        """The owner's card: its instance's worktree branch on the owner's repository, landed by the daemon's
        merge train. The member's: its card branch ab/<id> pushed to the host's git service by the remote `ab done`,
        fetched from the member's namespace by the same train."""
        from test_gitserve import commit_file, git
        from test_mergequeue import suite_cmd
        from polfile import write_policy
        from brickyard import gitserve
        from brickyard.daemon import mergequeue
        repo = os.path.join(self.tmp.name, 'host-repo')
        git(self.tmp.name, 'init', '-q', '-b', 'master', repo)
        commit_file(repo, 'a.txt', 'a\n', 'init')
        cloud = os.path.join(self.tmp.name, 'cloud.git')      # Cooperate on: a train lands only after its sync
        git(self.tmp.name, 'init', '-q', '--bare', '-b', 'master', cloud)
        git(repo, 'remote', 'add', 'origin', cloud)
        git(repo, 'push', '-q', '-u', 'origin', 'master')
        write_policy(self.fdir, dict(self.pol, merge_queue=True, merge_cadence=0, repos={'scripts': [repo]},
                                     worktrees={'scripts': {'repo': repo, 'test': suite_cmd(self.tmp.name)}}))
        env = gitserve.auth_env(self.c.base, self.tok)
        clone = os.path.join(self.tmp.name, 'member', 'repo')
        git(self.tmp.name, 'clone', '-q', gitserve.remote_url(self.c.base, 'fam', 'code'), clone, env=env)
        write_policy(self.mfam, {'max_total': 3, 'usd_per_day': 10.0, 'max_concurrent_turns': 2,
                                 'worktrees': {'*': {'repo': clone.replace('\\', '/')}}})
        old, mergequeue.RUNNER = mergequeue.RUNNER, mergequeue.SyncRunner()
        self.addCleanup(setattr, mergequeue, 'RUNNER', old)
        o, m, os_, ms = self.start_both()
        owt = self.owner_reg().instances[os_['instance']]['worktree']['path']
        mwt = self.member_reg().instances[ms['instance']]['worktree']['path']
        commit_file(owt, 'owner.txt', 'o\n', f'{o}: owner change')
        mtip = commit_file(mwt, 'member.txt', 'm\n', f'{m}: member change')
        for start, cid in ((os_, o), (ms, m)):
            self.ab(start['env'], 'cause', cid, '--not-a-fix', 'a new feature')
            self.ab(start['env'], 'done', cid, '--fields-file', self.fields())
        self.assertEqual(git(repo, 'rev-parse', mergequeue.host_ref('alice', f'ab/{m}')), mtip)   # in its namespace
        self.ort.finish(os_['instance'])
        self.mrt.finish(ms['instance'])
        self.rounds(3)
        files = git(repo, 'ls-tree', '--name-only', 'master').split()
        self.assertIn('owner.txt', files)
        self.assertIn('member.txt', files)
        it = self.items()
        self.assertEqual(it[m]['delivery']['member'], 'alice')
        self.assertEqual(list(it[m]['timing']), list(memberwork.TIMING))      # R10241-4: every segment, in order
        self.assertTrue(all(v >= 0 for v in it[m]['timing'].values()), it[m]['timing'])
        self.assertLess(it[m]['timing']['agent_s'], 600)
        self.assertEqual(((it[o].get('merge') or {}).get('state'), (it[m].get('merge') or {}).get('state')),
                         ('merged', 'merged'))

    @pytest.mark.always
    def test_the_knowledge_a_member_card_writes_reaches_the_host(self):
        """R20445: the AB_REMOTE file names what the card's knowledge is compared with (knowledge_base), at the
        start and after a later turn's rewrite: without it the remote `ab done` pushed no knowledge at all."""
        from test_gitserve import commit_file, git
        from brickyard import gitserve
        host = os.path.join(self.fdir, '.brickyard')
        git(self.tmp.name, 'init', '-q', '-b', 'master', host)
        commit_file(host, 'knowledge/a.md', 'a\n', 'init')
        pd = self.mfam + '--scripts'
        self.assertTrue(os.path.isdir(pd))
        git(self.tmp.name, 'clone', '-q', gitserve.remote_url(self.c.base, 'fam', 'knowledge'),
            os.path.join(pd, '.brickyard'), env=gitserve.auth_env(self.c.base, self.tok))
        o, m, os_, ms = self.start_both()
        path = ms['env']['AB_REMOTE']

        def remote_file():
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        first = remote_file()
        self.assertEqual(first['knowledge_base'], 'origin/master')
        self.mrt.finish(ms['instance'], context_tokens=160000)      # its next turn (write the hand-off) rewrites the file
        self.rounds()
        self.assertTrue(self.sends(self.mrt, ms['instance']))
        later = remote_file()
        for k in ('knowledge', 'knowledge_base', 'pull_s', 'agent_t'):
            self.assertEqual(later[k], first[k], k)
        tip = commit_file(later['knowledge'], 'knowledge/b.md', 'b\n', f'{m}: learned')
        self.ab(ms['env'], 'cause', m, '--not-a-fix', 'a new feature')
        self.ab(ms['env'], 'done', m, '--fields-file', self.fields())
        self.assertEqual(self.items()[m]['state'], 'done')
        self.assertIn(tip, git(host, 'rev-list', '--all').split())


if __name__ == '__main__':
    unittest.main()
