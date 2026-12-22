"""R14782 (R14508-1): the board service, its own process: /api/member/* for members and the owner's token, the
console forwarding to it (and answering itself while it is down)."""
import json
import os
import subprocess
import sys
import time
import unittest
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

    def test_member_token_through_the_console(self):
        a, b, holder = self.flow(lambda p, body: self.console(p, body, self.box), 'run1', owner=False)
        self.assertRegex(holder, r'^m\.alice\.[0-9a-f]{12}-run1$')
        self.assertEqual(self.items()[a]['state'], 'done')
        self.assertEqual(self.items()[b]['assignee'], 'alice')
        # a member may not make owner calls, nor use the owner token from outside
        self.assertEqual(self.console('/api/member/call', {'method': 'fold'}, self.alice)[0], 403)
        self.assertEqual(self.console('/api/member/items', {}, dict(FWD, **self.owner))[0], 403)

    def test_the_token_of_an_instance_run_for_a_member(self):
        """R16744 (R16102-1): what the service itself answers the credential of an instance that works alice's card:
        `ab` calls cut to her cards; the owner's calls, the other routes and the shared address are refused."""
        from brickyard import hostrun
        members.set_setting(self.fdir, 'alice', 'host_runs', True)
        own = self.board.post('request', 'scripts', 'user', 'the owner\'s')['id']
        mine = self.board.post('request', 'scripts', 'user', 'hers', assignee='alice',
                               trigger={'member': 'alice'})['id']
        with open(hostrun.issue(self.fdir, 'w1', 'alice', 'scripts'), encoding='utf-8') as fh:
            auth = {'Authorization': 'Bearer ' + json.load(fh)['token']}

        def ab(method, *args):
            return post(self.svc, '/api/member/call', {'method': method, 'args': list(args)}, auth)
        self.assertEqual(ab('view', mine)[0], 200)
        self.assertEqual(sorted(ab('fold')[1]['value']), [mine])
        for method, args in (('view', (own,)), ('note', (own, 'x')), ('grant', (mine, 'x')), ('scan', ())):
            self.assertGreaterEqual(ab(method, *args)[0], 400, method)
        self.assertEqual(post(self.svc, '/api/member/items', {}, auth)[0], 403)
        self.assertEqual(self.console('/api/member/call', {'method': 'fold'}, dict(FWD, **auth))[0], 401)
        hostrun.drop(self.fdir, 'w1')
        self.assertEqual(ab('fold')[0], 401)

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

    def test_reads_take_no_lock_and_the_owners_reply_says_where_its_time_went(self):
        """R16669: a call that only reads is answered while a write holds the family lock; the owner's reply carries
        `took`, which the daemon's port adds up (spent) and keeps out of what it returns; a member's has none."""
        from brickyard import hostrun
        from brickyard.daemon.boardport import RemoteBoard
        with open(hostrun.issue(self.fdir, 'w1', 'alice', 'scripts'), encoding='utf-8') as fh:
            run = 'Bearer ' + json.load(fh)['token']
        self.board.post('request', 'scripts', 'user', 'one')
        svc = boardsvc.Service(self.fdir, families=lambda: [])

        def call(path, body, token=self.owner['Authorization']):
            code, res = svc.call(path, {'X-AB-UI': '1', 'Authorization': token}, json.dumps(dict(body, api=API)).encode())
            self.assertEqual(code, 200, res)
            return res
        with svc.lock(self.fdir):                    # a write under way: a read that queued would hang here
            for method in ('alive', 'fold', 'last_seq', 'exists'):
                call('/api/member/call', {'method': method})
            got = call('/api/member/items', {})
            self.assertNotIn('took', call('/api/member/items', {}, self.box['Authorization']))
            call('/api/member/call', {'method': 'fold'}, run)      # an instance run for a member (R16744) too
        self.assertEqual(len(got['items']), 1)
        self.assertLessEqual({'total', 'parse', 'fold', 'alive'}, set(got['took']))
        self.assertNotIn('queue', got['took'])
        port = RemoteBoard({'member': members.OWNER}, time.time, call=call)
        port.settle()
        self.assertEqual(port.spent['calls'], 1)
        self.assertLessEqual({'wall', 'total', 'queue', 'parse', 'fold'}, set(port.spent))
        self.assertNotIn('took', port.call('/api/member/items', {}))

    def test_console_reads_the_board_through_the_service_views(self):
        """R14993: the console's board views come from the service (POST /api/member/view): the owner's whole,
        a member's cut to the memberview whitelist, 304 while unchanged; the console itself (real HTTP transport)
        reads its /api/state there and says the board cannot be read once the service is gone."""
        from unittest import mock
        from brickyard import boardclient
        from brickyard.ui import memberview
        cid = self.board.post('request', 'scripts', 'user', 'a task')['id']
        code, res = post(self.svc, '/api/member/view', {'what': 'state'}, self.owner)
        self.assertEqual(code, 200, res)
        self.assertEqual(set(res['value']), {'family', 'tasks', 'waiting', 'workloads', 'power'})
        self.assertEqual(post(self.svc, '/api/member/view', {'what': 'state', 'etag': res['etag']}, self.owner)[0],
                         304)
        code, card = post(self.svc, '/api/member/view', {'what': 'card', 'id': cid}, self.owner)
        self.assertEqual((code, card['value']['id']), (200, cid))
        self.assertEqual(post(self.svc, '/api/member/view', {'what': 'card', 'id': 'R99999'}, self.owner)[0], 404)
        code, mine = self.console('/api/member/view', {'what': 'state'}, self.alice)   # through the host console
        self.assertEqual(code, 200, mine)
        self.assertEqual(mine['value']['member'], 'alice')
        self.assertLessEqual(set(mine['value']), set(memberview.STATE_KEYS) | {'sessions', 'family_dir', 'member',
                                                                              'can_code'})      # R16744: their own
        self.assertIsNone(mine['value']['family_dir'])
        # R15247: the Model / Effort pickers' lists, read by the service from adapter.json (no sessions built)
        self.assertEqual(set(mine['value']['sessions']['daemon']), set(memberview.PICKER_KEYS))
        with mock.patch.dict(os.environ, {boardclient.TRANSPORT_ENV: ''}):
            code, st, _ = self.c.get('/api/state')
            self.assertEqual(code, 200, st)
            self.assertIn(cid, {t['id'] for t in st['tasks']['tasks']})
            # R15779: a 304 state view still says what the service's look took (X-AB-Took), for Server-Timing
            from brickyard.ui import boardconn
            conn = boardconn.Conn(boardconn._Alone(self.fdir))
            tag, value, _ = conn.view('state')
            self.assertIn('sig', conn.took)
            conn.took = {}
            self.assertEqual(conn.view('state', etag=tag)[:2], (tag, None))
            self.assertIn('sig', conn.took)
            self.proc.kill()
            self.proc.wait(10)
            code, st, _ = self.c.get('/api/state')
            self.assertEqual(code, 503, st)
            self.assertIn('board service', st['error'])
            code, res = self.console('/api/member/view', {'what': 'state'}, self.alice)
            self.assertEqual(code, 503, res)          # never answered from the board files by the console

    def test_console_writes_the_board_through_the_service(self):
        """R14994: the owner (loopback) and a member (their token, through the host console) each post a task,
        answer a question and mark a result read: all of it lands through the service (real HTTP transport); once
        the service is gone every one of those writes, Assign and a runner's call get 503 and the board is unchanged
        (the console no longer writes the board itself)."""
        from unittest import mock
        from brickyard import boardclient
        q1 = self.board.post('request', 'user', 'scripts', 'which one?')['id']
        q2 = self.board.post('request', 'user', 'scripts', 'and this?')['id']
        with mock.patch.dict(os.environ, {boardclient.TRANSPORT_ENV: ''}):
            code, own, _ = self.c.post('/api/submit', {'text': 'owner task', 'to': 'scripts'})
            self.assertEqual(code, 200, own)
            code, res = self.console('/api/submit', {'text': 'member task', 'to': 'scripts'}, self.alice)
            self.assertEqual(code, 200, res)
            mine = res['id']
            self.assertEqual(self.c.post('/api/answer', {'id': q1, 'text': 'the first'})[0], 200)
            code, res = self.console('/api/answer', {'id': q2, 'text': 'the second'}, self.alice)
            self.assertEqual(code, 200, res)
            self.board.claim(own['id'], 'scripts', 'scripts-1')
            self.board.done(own['id'], 'scripts-1', 'done it')
            self.assertEqual(self.console('/api/member/claim', {'id': mine, 'instance': 'r'}, self.box)[0], 200)
            code, res = self.console('/api/member/done', {'id': mine, 'instance': 'r', 'conclusion': 'did it',
                                                          'basis': 'none (test)', 'result': 'fine'}, self.box)
            self.assertEqual(code, 200, res)
            self.assertEqual(self.c.post('/api/read', {'id': own['id']})[0], 200)
            code, res = self.console('/api/read', {'id': mine}, self.alice)
            self.assertEqual(code, 200, res)
            items = self.items()
            self.assertEqual(items[mine]['trigger']['member'], 'alice')
            self.assertEqual((items[q1]['state'], items[q2]['state']), ('done', 'done'))
            self.assertEqual(items[q2]['result'], 'the second')
            self.assertIn('user', items[own['id']]['readers'])
            self.assertIn('member:alice', items[mine]['readers'])
            self.proc.kill()
            self.proc.wait(10)
            before = self.board.last_seq()
            code, res, _ = self.c.post('/api/submit', {'text': 'no service', 'to': 'scripts'})
            self.assertEqual(code, 503, res)
            self.assertIn('board service', res['error'])
            self.assertEqual(self.console('/api/submit', {'text': 'no service', 'to': 'scripts'}, self.alice)[0], 503)
            self.assertEqual(self.c.post('/api/assign', {'id': mine, 'member': 'alice'})[0], 503)
            self.assertEqual(self.console('/api/member/claim', {'id': mine, 'instance': 'r'}, self.box)[0], 503)
            self.assertEqual(self.board.last_seq(), before)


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

    def test_guards_ask_the_service(self):
        from brickyard import boardclient, causegate, modifyguard
        a = self.board.post('request', 'scripts', 'user', 'no modify')['id']
        self.board.claim(a, 'scripts', 'scripts-1')
        with unittest.mock.patch.dict(os.environ, {'AB_BOARD_TRANSPORT': ''}):
            boardclient._GUARD_MEMO.clear()
            got, own = modifyguard.limits(self.bdir, 'scripts-1'), modifyguard.board_limits(self.bdir, 'scripts-1')
            self.assertEqual({k: got[k] for k in own}, own)
            self.assertEqual(causegate.held_facts(self.bdir, 'scripts-1'),
                             causegate.board_held_facts(self.bdir, 'scripts-1'))
            self.assertEqual([h['id'] for h in causegate.held_facts(self.bdir, 'scripts-1')], [a])

    def test_global_modules_through_the_service(self):
        """R14986: reconcile reads the board with one scan through the real service (a second round gets only the
        event posted since), a caller's clock reaches the service's Board (`at`), and `ab compact` runs there with
        the board folder unreadable: this process never makes a Board on the family's board."""
        from brickyard import board as board_mod, boardclient
        from brickyard.control.reconcile import reconcile
        a = self.board.post('request', 'scripts', 'user', 'first')['id']
        made, sent = [], []
        real_init, real_post = board_mod.Board.__init__, boardclient.post

        def spy_init(b, root, *x, **k):
            made.append(os.path.abspath(root))
            real_init(b, root, *x, **k)

        def spy_post(fdir, path, body, **k):
            got = real_post(fdir, path, body, **k)
            if body.get('method') == 'scan':
                sent.append(len(got['value']['events']))
            return got
        with unittest.mock.patch.dict(os.environ, {'AB_BOARD_TRANSPORT': ''}), \
                unittest.mock.patch.object(board_mod.Board, '__init__', spy_init), \
                unittest.mock.patch.object(boardclient, 'post', spy_post):
            _, view, _ = reconcile(self.fdir, write=False)
            self.assertIn(a, view['items'])
            n = len(view['events'])
            at = round(time.time()) - 3600.5      # the caller's clock, an hour back
            b = boardclient.open_board(self.bdir, clock=lambda: at).post('request', 'scripts', 'user', 'second')
            _, view, _ = reconcile(self.fdir, write=False)
            self.assertEqual(len(view['events']), n + 1)
            self.assertEqual(view['items'][b['id']]['t'], at)
            self.assertEqual(sent, [n, 1])              # the second round got only the new event
            with self.assertRaises(boardclient.ServiceError):   # a service on older code: not answered (exit 5)
                boardclient.call(self.bdir, 'no_such_call')
        self.assertEqual([r for r in made if r.startswith(self.bdir)], [])
        self.assertIn('folded', self.ok('compact', '--after', '1s'))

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

    def test_a_users_answer_wakes_the_instance_that_asked_on_each_side(self):
        o, m, os_, ms = self.start_both()
        oi, mi = os_['instance'], ms['instance']
        oq, mq = self.ask(os_['env'], o), self.ask(ms['env'], m)
        self.ort.finish(oi)
        self.mrt.finish(mi)
        self.rounds()
        self.assertEqual(self.owner_reg().instances[oi]['state'], 'active')     # parked, holding its card
        self.assertEqual(self.member_reg().instances[mi]['state'], 'active')
        self.board.done(oq, 'user', 'A', force=True)
        self.board.done(mq, 'user', 'B', force=True)
        self.daemon_tick()
        self.assertEqual(self.sends(self.ort, oi), [])                # not the daemon's to wake any more
        self.rounds()
        (ow,), (mw,) = self.sends(self.ort, oi), self.sends(self.mrt, mi)
        self.assertIn(oq, ow['text'])
        self.assertIn(mq, mw['text'])
        it = self.items()
        self.assertEqual(it[oq]['delivered_to']['to'], 'instance:' + oi)
        self.assertEqual(it[mq]['delivered_to']['to'], 'instance:' + self.on_host(mi))
        self.assertEqual((len(self.starts(self.ort)), len(self.starts(self.mrt))), (1, 1))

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

    def test_a_card_cancelled_on_the_board_stops_its_instance_on_each_side(self):
        o, m, os_, ms = self.start_both()
        self.board.cancel(o, 'user', 'not needed')
        self.board.cancel(m, 'user', 'not needed')
        self.rounds()
        for reg, rt, inst in ((self.owner_reg(), self.ort, os_['instance']), (self.member_reg(), self.mrt, ms['instance'])):
            rec = reg.instances[inst]
            self.assertEqual(rec['state'], 'stopped', rec)
            self.assertIn('cancelled', rec['stop_reason'])
            self.assertIn({'op': 'stop', 'instance': inst}, rt.calls)

    def test_a_plan_limit_holds_each_executor_instead_of_claiming_again(self):
        o, m, os_, ms = self.start_both()
        for rt, start in ((self.ort, os_), (self.mrt, ms)):
            inst = start['instance']
            rt.turns[inst]['running'] = False     # the turn refused: the account hit its plan limit
            rt.turns[inst]['tele'] = {'ended': True, 'ok': False, 'error': "You've hit your limit", 'session': 's',
                                      'plan_usage_pct': 100.0, 'plan_usage_resets_t': time.time() + 3600}
        o2, m2 = self.post_cards('owner second', 'member second')
        self.rounds(3)
        it = self.items()
        self.assertEqual((it[o2]['state'], it[m2]['state']), ('open', 'open'))
        self.assertEqual((it[o]['state'], it[m]['state']), ('claimed', 'claimed'))
        self.assertIn('plan usage limit', self.owner_reg().data['not_started']['scripts'])
        self.assertIn('plan usage limit', self.member_reg().data['not_started']['scripts'])
        self.assertEqual((len(self.starts(self.ort)), len(self.starts(self.mrt))), (1, 1))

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
        self.assertEqual(((it[o].get('merge') or {}).get('state'), (it[m].get('merge') or {}).get('state')),
                         ('merged', 'merged'))

    def test_the_switch_takes_one_daemon_restart_and_keeps_the_live_instance(self):
        """Before: the daemon alone runs the working half and starts an instance that asks the user. The daemon's
        restart on the new code starts the owner executor (ownerexec.ensure beside the running board service); from
        its first round the executor looks after that instance: the answer wakes it from the executor's tick, not
        the daemon's, and nothing is stopped or started again."""
        from unittest import mock
        from brickyard.daemon import ownerexec
        ownerexec.drop_record(self.fdir)
        o = self.board.post('request', 'scripts', 'user', 'owner work')['id']
        self.daemon_tick()                                            # the daemon starts it (no executor yet)
        (start,) = self.starts(self.ort)
        inst = start['instance']
        self.assertEqual(self.items()[o]['instance'], inst)
        q = self.ask(start['env'], o)
        self.ort.finish(inst)
        self.daemon_tick()
        spawned = []
        with mock.patch.dict(os.environ, {'AB_OWNEREXEC': 'on'}):
            action, msg = ownerexec.ensure(self.fdir, spawn=lambda argv, log, cwd=None, env=None:
                                           (spawned.append(argv) or 4242, 'test'), pol=self.pol)
        self.assertEqual(action, 'start', msg)
        self.assertEqual(spawned[0][-2:], ['executor', '--owner'])
        ownerexec.write_record(self.fdir, ['test'])                   # ... and the executor it started runs
        self.board.done(q, 'user', 'A', force=True)
        self.daemon_tick()
        self.assertEqual(self.sends(self.ort, inst), [])
        self.owner_tick()
        (wake,) = self.sends(self.ort, inst)
        self.assertIn(q, wake['text'])
        self.assertEqual(self.owner_reg().instances[inst]['state'], 'active')
        self.assertNotIn('stop', [c['op'] for c in self.ort.calls])
        self.assertEqual(len(self.starts(self.ort)), 1)
        self.assertEqual(self.items()[o]['instance'], inst)


class GlobalModulesTest(unittest.TestCase):
    """R14986 acceptance (in-process transport, AB_BOARD_TRANSPORT=inproc): the global modules -- reconcile with the
    plan upkeep's cards, `ab compact`, `ab plan show|knowledge stale|knowledge audit` and knowaudit -- work, and
    no Board is made on the family's board except inside boardclient.call_at (the transport: the service's side)."""

    def setUp(self):
        import tempfile
        from test_control import Family
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name)
        self.bdir = os.path.join(self.f.dir, '_board')
        self.made, self.serving = [], []
        from brickyard import board as board_mod
        from brickyard import boardclient
        real_init, real_call = board_mod.Board.__init__, boardclient.call_at
        test = self

        def spy_init(b, root, *x, **k):
            if not test.serving:
                test.made.append(os.path.abspath(root))
            real_init(b, root, *x, **k)

        def spy_call(*x, **k):
            test.serving.append(1)
            try:
                return real_call(*x, **k)
            finally:
                test.serving.pop()
        for p in (unittest.mock.patch.object(board_mod.Board, '__init__', spy_init),
                  unittest.mock.patch.object(boardclient, 'call_at', spy_call)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.f.dir, name), 'w', encoding='utf-8') as fh:
            fh.write(text)

    def test_global_modules_never_open_the_board_themselves(self):
        import io
        from contextlib import redirect_stdout
        from brickyard import cli, knowaudit, plan
        from test_control import T0
        a = self.f.at(T0).post('request', 'scripts', 'user', 'first')['id']
        self.write('findings.md', '# Findings\n' + 'y' * 2000)
        self.write('progress.md', '# Progress\n\n## Session 2020-01-01 (someone)\n' + 'x' * 2000)
        _, view, _ = self.f.run(T0 + 10, plan_budget_kb=1, plan_archive_cmd='python -c pass')
        self.assertIn(a, view['items'])
        self.assertEqual((view['plan_upkeep']['trim'], view['plan_upkeep']['budget']), ('posted', 'posted'))
        posted = [i for i in self.f.board.fold(now=T0 + 10).values() if i['from'] == 'reconcile']
        self.assertEqual(len(posted), 2)
        self.assertTrue(all(i['t'] == T0 + 10 for i in posted))      # at reconcile's `now`, not the service's
        self.assertEqual(plan._board_counts(self.f.dir), {'open': 3})
        os.makedirs(os.path.join(self.f.dir, 'knowledge'))
        self.write(os.path.join('knowledge', 'e.md'), '---\ntitle: E\nevidence: x\n---\nbody\n')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(plan.main(['knowledge', 'stale', self.f.dir]), 0)
        self.assertEqual(knowaudit.replay(self.f.dir, [], {}), knowaudit.replay(self.f.dir, [], {}, items={}))
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['--board', self.bdir, 'compact', '--after', '1s']), 0)
        self.assertIn('folded', out.getvalue())
        # the compaction moved the events this process held and made a new snapshot: both come again
        from brickyard import boardclient
        evs, items = boardclient.open_board(self.bdir).scan(T0 + 20)
        self.assertEqual(evs, self.f.board.events())
        self.assertEqual(items, json.loads(json.dumps(self.f.board.fold(now=T0 + 20), ensure_ascii=False)))
        self.assertEqual([r for r in self.made if r.startswith(self.bdir)], [])

    def test_no_service_is_exit_5_and_the_daemon_skips_reconcile(self):
        from brickyard.boardclient import ServiceError
        from brickyard import plan
        from brickyard.control.reconcile import reconcile
        from test_control import T0
        os.makedirs(os.path.join(self.f.dir, 'knowledge'))
        with unittest.mock.patch.dict(os.environ, {'AB_BOARD_TRANSPORT': ''}):
            with self.assertRaises(ServiceError) as e:
                reconcile(self.f.dir, now=T0)
            self.assertEqual(e.exception.code, 5)
            self.assertEqual(plan.main(['knowledge', 'stale', self.f.dir]), 5)
        self.assertEqual([r for r in self.made if r.startswith(self.bdir)], [])

    def test_only_the_listed_modules_make_a_board(self):
        """The source: `Board(` only where boardclient's module doc says why. R15248 (R14993-C): ui/ too, where
        only the demo builder makes one (a new board, as `ab init`)."""
        import re
        allowed = {
            'ui/demo.py': 'R15248: builds a new demo board before any service serves it',
            'boardclient.py': 'the in-process transport and peer_board in the service process',
            'memberwork.py': 'the board service\'s own Board',
            'boardview.py': 'R14993: the board service\'s views, built in its process',
            'causegate.py': 'board_held_facts, run on the service\'s side',
            'modifyguard.py': 'board_limits, run on the service\'s side',
            'cli.py': '`ab init` makes a board before a service can serve it',
            'planinit.py': '`ab plan init|adopt` makes a board',
            # R14985: the daemon's tick, its notices, loaded and selfrestart go through the service (owner_port)
        }
        pkg = os.path.join(SRC, 'brickyard')
        found = set()
        for dp, _dn, fns in os.walk(pkg):
            for fn in fns:
                rel = os.path.relpath(os.path.join(dp, fn), pkg).replace(os.sep, '/')
                if not fn.endswith('.py'):
                    continue
                with open(os.path.join(dp, fn), encoding='utf-8') as fh:
                    if re.search(r'(?<![\w.])Board\(', fh.read()):
                        found.add(rel)
        self.assertEqual(sorted(found - set(allowed)), [])

    def test_ui_never_opens_the_board_folder(self):
        """R15289: no ui/ module opens a file under _board/ itself -- no Board(, no `_board` path, no
        paths(...)['board' | 'proposals'] -- except where a reason is listed: reconcile's proposals are read by the
        service's views (boardview.read_proposals), image attachments go to _runtime/attachments."""
        import re
        allowed = {
            'ui/demo.py': 'builds a new demo board, as `ab init` does',
            'ui/boardconn.py': 'names the board folder for the service client (SvcBoard), opens nothing',
        }
        pat = re.compile(r'(?<![\w.])Board\(|[\'"]_board[\'"]|'
                         r'(?:paths\([^)]*\)|(?<![\w.])p|self\.p)\[[\'"](?:board|proposals)[\'"]\]')
        found = set()
        ui = os.path.join(SRC, 'brickyard', 'ui')
        for fn in sorted(os.listdir(ui)):
            if fn.endswith('.py'):
                with open(os.path.join(ui, fn), encoding='utf-8') as fh:
                    if pat.search(fh.read()):
                        found.add('ui/' + fn)
        self.assertEqual(sorted(found - set(allowed)), [])
        self.assertIn('ui/demo.py', found)          # the pattern still sees a real one


class EnsureTest(unittest.TestCase):
    def test_ensure_starts_once_and_then_sees_it_running(self):
        import tempfile
        from test_ui import make_family
        with tempfile.TemporaryDirectory() as tmp:
            fdir = make_family(tmp)
            spawned = []

            def spawn(argv, log, cwd=None, env=None):
                spawned.append(argv)
                return 4242, 'test'
            action, msg = boardsvc.ensure(fdir, spawn=spawn)
            self.assertEqual(action, 'start', msg)
            self.assertEqual(spawned[0][-3:], ['brickyard.boardsvc', '--family-dir', os.path.abspath(fdir)][-3:])
            boardsvc.write_record(fdir, '127.0.0.1', 1)        # this process stands in for a running service
            self.assertEqual(boardsvc.ensure(fdir, spawn=spawn)[0], 'ok')
            self.assertEqual(len(spawned), 1)

    def test_ensure_starts_none_for_a_deleted_family(self):
        """R18800: a family folder that is gone (a test's temp folder) gets no service, nor its _runtime made again."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            fdir = os.path.join(tmp, 'proj', '.planning', 'fam')
            spawned = []
            action, msg = boardsvc.ensure(fdir, spawn=lambda *a, **k: spawned.append(a) or (1, 'test'))
            self.assertEqual((action, spawned), ('gone', []), msg)
            self.assertFalse(os.path.exists(fdir))

    def test_daemon_tick_starts_the_service_without_a_console(self):
        """R15349: the tick reads the board only through the service, so it starts one with no console record
        too: in this family, or in the sibling family whose service record already serves it."""
        import tempfile
        from types import SimpleNamespace
        from unittest import mock
        from brickyard.board import Board
        from brickyard.daemon.core_console import ConsoleSteps
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, 'a'), os.path.join(tmp, 'b')       # two sibling families
            for d in (a, b):
                Board(os.path.join(d, '_board')).ensure()
            homes = []
            t = SimpleNamespace(family_dir=b, log=lambda *a, **k: None, owner_executor=lambda: None)
            t.service_home = lambda: ConsoleSteps.service_home(t)
            with mock.patch.dict(os.environ, {'AB_BOARDSVC': 'on'}), \
                    mock.patch.object(boardsvc, 'ensure', lambda fdir: homes.append(fdir) or ('start', 'x')):
                ConsoleSteps.board_service(t)                       # no console.json, no service record anywhere
                boardsvc.write_record(a, '127.0.0.1', 1)            # a's service serves the folder
                ConsoleSteps.board_service(t)
            self.assertEqual(homes, [os.path.abspath(b), os.path.abspath(a)])


class OwnerTokenTest(unittest.TestCase):
    def test_owner_token_made_once_and_checked(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(members.owner_token(tmp, create=False))
            tok = members.owner_token(tmp)
            self.assertTrue(tok.startswith(members.OWNER_PREFIX))
            self.assertEqual(members.owner_token(tmp), tok)
            self.assertTrue(members.is_owner_token(tmp, tok))
            self.assertFalse(members.is_owner_token(tmp, tok + 'x'))
            self.assertEqual(boardsvc.who(tmp, tok, 'local'), members.OWNER)
            with self.assertRaises(members.MemberError):
                boardsvc.who(tmp, tok, 'public')                # forwarded from the public address


if __name__ == '__main__':
    unittest.main()
