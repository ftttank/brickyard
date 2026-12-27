"""The board service (R14782, R14508-1; plan R14454 section 1 item 1): a resident process of its own on the owner's
machine that answers the board API, /api/member/* (memberwork.ROUTES, api memberwork.API_VERSION), for every family
the console of the same home serves (ui.server.board_families).

    python -m brickyard.boardsvc --family-dir <home family> [--port 0]

Who calls it:
- the console: every /api/member/* request it gets (a member's runner over the Funnel address, or the owner's token
  at loopback) is forwarded here as is (forward), with X-AB-Forwarded naming the way it came (reqroute.ROUTES); the
  members' configuration does not change. When the service is down the console answers the call itself with the
  same code (answer), so a member's runner never sees the service restart.
- the owner's executor and `ab` (the next steps of R14508) on this machine, straight to the recorded port with the
  family's owner token (members.owner_token).

Auth (`who`): `Authorization: Bearer <token>`: the family's owner token -> member = members.OWNER (whole board,
nothing cut); another device of the owner (R16741) -> the same, but only the calls that read (DEVICE_CALLS); an
owner's token that came another way than reqroute.TRUSTED is refused; else the token of a member's executor (R16747:
memberwork.EXECUTOR_CALLS, for that person's cards), of a member's device (their console's calls and a token for an
executor, memberwork.MEMBER_CALLS; an executor still at work with it finishes the cards it has, memberwork.finishing),
or of an instance this machine runs for a member (hostrun: `ab` calls only, held to that member's rights). The service listens on
loopback only and refuses any other peer.
Every POST needs X-AB-UI: 1, as the console's (a browser page cannot send it cross-origin without a preflight).

Writes: under a per-family lock in this process, and the board's own file lock (board.lock, Board.append) across
processes, so the console, the daemon's global work (merge train, compaction, Cooperate, approvals, plan upkeep)
and this service write side by side as before (they still open the board files themselves until step three).
Reads (memberwork.only_reads) take no lock (R16669). Each log line is parsed once and an unchanged board is replayed
once for all calls (Board `shared`). An owner's reply carries `took`, the seconds it spent here (Service.timed); the
daemon logs them with its slow steps (daemon/boardport.RemoteBoard.spent, core_lib.note_parts).

Start and restart (launcher.py): the serving process is a launcher's child; it exits launcher.RESTART when the code
it loaded changed (code_newer, looked at every CODE_LOOK_S), and the launcher starts it again on the new code. The
daemon's tick (core_console.ConsoleSteps.consoles -> ensure) and `daemon start` / the watchdog (watchdog.ensure)
start it when it is not running. Its record: _runtime/boardsvc.json {pid, ctime, exe, started_t, argv, cwd,
pythonpath, host, port, url, launcher, modules}; its log _runtime/boardsvc.log.
"""
import argparse
import json
import os
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import board as board_mod, callers, hostrun, members, memberwork, reqroute
from .board_base import BoardError, Worker
from .boardview import TOOK_HEADER, VIEW_PATH, Views   # noqa: E402  R14993: the console's board views
from .prompttext import texts

TEXT = texts(__file__)

ROUTES = frozenset(memberwork.ROUTES) | {memberwork.VERSION_PATH, VIEW_PATH}
FORWARDED = 'X-AB-Forwarded'        # the console's mark: the way the request came in (reqroute.ROUTES)
# R16741: what another device of the owner may call here: reads. It posts and answers through the console's own routes;
# the rest (claim, done, `call`: any Board method) is the work of this computer's daemon and `ab`.
DEVICE_CALLS = frozenset({VIEW_PATH, memberwork.VERSION_PATH, '/api/member/watch', '/api/member/list',
                          '/api/member/items', '/api/member/show'})
MAX_BODY = 4 << 20
CODE_LOOK_S = 30.0
FORWARD_TIMEOUT_S = memberwork.HOLD_MAX_S + 20      # a held cards/items call answers within HOLD_MAX_S
CODE_HTTP = {2: 400, 3: 409, 4: 404}                # BoardError.code -> http (ui.server.CODE_HTTP)
SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVING = False     # R14986: True in the board service process (boardclient.peer_board opens what it serves itself)


def _rt(fdir):
    from .daemon.registry import runtime_dir
    return runtime_dir(fdir)


def record_path(fdir):
    return os.path.join(_rt(fdir), 'boardsvc.json')


def log_path(fdir):
    return os.path.join(_rt(fdir), 'boardsvc.log')


def launcher_lock(fdir):
    return os.path.join(_rt(fdir), 'boardsvc.launcher.lock')


def read_record(fdir):
    from .control.common import read_json
    rec = read_json(record_path(fdir), None)
    return rec if isinstance(rec, dict) and rec.get('pid') and rec.get('port') else None


def is_running(rec):
    from .procs import same_process
    return bool(rec) and bool(same_process(rec.get('pid'), rec.get('ctime'), rec.get('exe')))


def write_record(fdir, host, port, launcher_pid=None):
    from .control.common import atomic_write
    from .daemon.loaded import loaded_files
    from .procs import proc_ctime, proc_exe
    pid = os.getpid()
    fdir = os.path.abspath(fdir)
    rec = {'pid': pid, 'ctime': proc_ctime(pid), 'exe': proc_exe(pid), 'started_t': time.time(),
           'argv': [sys.executable, '-m', 'brickyard.boardsvc', '--family-dir', fdir], 'cwd': os.getcwd(),
           'pythonpath': SRC_DIR, 'host': host, 'port': port, 'url': f'http://{host}:{port}/',
           'modules': loaded_files()}
    if launcher_pid:
        from . import launcher
        rec['launcher'] = launcher.info(launcher_pid)
    os.makedirs(_rt(fdir), exist_ok=True)
    atomic_write(record_path(fdir), json.dumps(rec, ensure_ascii=False, indent=1) + '\n')
    return rec


# ---------------------------------------------------------------- the calls (the service's and the console's fallback)

def who(fdir, token, route, path=VIEW_PATH, body=None):
    """-> whom `token` calls for on family `fdir`, for a call of `path` that came in by `route` (reqroute.ROUTES):
    members.OWNER, a member's name (their device) or a board_base.Worker (their executor on one machine, R16747);
    MemberError 401/403 otherwise, 409 for a device that does an executor's work."""
    if not token:
        raise members.MemberError('the board service needs Authorization: Bearer <owner or member token>', 401)
    it = callers.identify((fdir,), token, route)
    if it['role'] == 'owner':
        if not it['local'] and path not in DEVICE_CALLS:
            raise members.MemberError('this call is for the owner\'s computer only (another device uses the console\'s '
                                      'own routes)', 403)
        return members.OWNER
    if it['role'] == 'executor':
        if it['person'] == members.OWNER:
            raise members.MemberError('the owner\'s executor runs on the owner\'s computer, with its token', 403)
        if path not in memberwork.EXECUTOR_CALLS:
            raise members.MemberError(TEXT('executor.not-open'), 403)
        return Worker(it['person'], it['id'])
    if path == '/api/member/call':
        raise members.MemberError('the board call is the owner\'s (owner token on this machine only)', 403)
    if path != VIEW_PATH and path not in memberwork.MEMBER_CALLS and (
            path == '/api/member/claim' or not memberwork.finishing(fdir, it['person'])):
        memberwork.refuse_device(body)
    return it['person']


def answer(path, fdir, member, body, lock, family=None):
    """One /api/member/* call -> its reply (dict, `ok` not set). The held calls (cards, items) take `lock` per look
    and hold none while they wait; a call that only reads takes none (R16669); the rest run under it."""
    if path not in memberwork.MEMBER_CALLS:     # R14501: a member's executor reached the board (those, their console)
        members.note_seen(fdir, member)
    if memberwork.only_reads(path, body):
        lock = nullcontext()
    if path == '/api/member/cards':         # R10318: may hold
        return memberwork.held_cards(fdir, member, body, lock, family=family)
    if path == '/api/member/items':          # R14518: may hold
        return memberwork.held_items(fdir, member, body, lock, family=family)
    if path == '/api/member/watch':          # R14997: may hold; two stats a look, no lock
        memberwork.check_api(body)
        return memberwork.held_watch(fdir, member, body)
    with lock:
        return memberwork.handle(path, fdir, member, body)


@contextmanager
def _queued(lock, secs):
    """`lock` held, the seconds waited for it added to secs['queue'] (R16669)."""
    t = time.perf_counter()
    with lock:
        secs['queue'] = secs.get('queue', 0.0) + time.perf_counter() - t
        yield


def jsonable(v):
    """Board values (sets, tuples) as JSON can carry them."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [jsonable(x) for x in v]
    return v


class Service:
    """The families of one home (the console's home family and the ones it lists) and one lock per family."""

    def __init__(self, home, families=None):
        self.home = os.path.abspath(home)
        self._families = families
        self._locks = {}
        self._guard = threading.Lock()
        self.views = Views()          # R14993: POST /api/member/view (boardview), no family lock: a read

    def family_dir(self, name):
        from .control.common import paths
        from .ui.server import board_families
        if not name or name == paths(self.home)['name']:
            return self.home
        for n, d in (self._families() if self._families else board_families(self.home)):
            if n == name:
                return d
        raise members.MemberError(f'no board family {name!r} here', 404)

    def lock(self, fdir):
        key = os.path.normcase(os.path.abspath(fdir))
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def hostrun_call(self, path, fdir, token, body, route):
        """R16744: a call of an instance that works a member's card on this machine: hostrun.call, nothing else."""
        cred = None if route != 'local' else hostrun.identify(fdir, token)
        if not cred:
            raise members.MemberError(TEXT('hostrun.not-live'), 401)
        if path != '/api/member/call':
            raise members.MemberError(TEXT('hostrun.only-ab'), 403)
        memberwork.check_api(body)
        with nullcontext() if memberwork.only_reads(path, body) else self.lock(fdir):     # R16669: as answer()
            return hostrun.call(memberwork._board(fdir), cred, body.get('method'), body.get('args') or [],
                                body.get('kwargs') or {})

    def call(self, path, headers, raw, query=''):
        """-> (http code, reply dict) of one POST."""
        if path not in ROUTES:
            return 404, {'error': f'no board call {path}'}
        if headers.get('X-AB-UI') != '1':
            return 403, {'error': 'missing X-AB-UI header'}
        try:
            body = json.loads((raw or b'{}').decode('utf-8') or '{}')
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return 400, {'error': 'body must be a JSON object'}
        family = body.get('family') or {k: v[0] for k, v in parse_qs(query or '').items()}.get('family')
        try:
            fdir = self.family_dir(family)
            route = reqroute.forwarded(headers.get(FORWARDED))
            token = members.bearer(headers.get('Authorization'))
            if hostrun.is_token(token):
                return 200, {'value': jsonable(self.hostrun_call(path, fdir, token, body, route)), 'ok': True}
            member = who(fdir, token, route, path, body)
            if path == VIEW_PATH:
                res = self.views.answer(fdir, member, body)
                if res.get('unchanged'):
                    return 304, {'etag': res['etag'], 'took': res.get('took')}
                return 200, dict(jsonable(res), ok=True)
            return 200, self.timed(path, fdir, member, body, family)
        except members.MemberError as e:
            return e.http, {'error': str(e)}
        except BoardError as e:
            return CODE_HTTP.get(getattr(e, 'code', 4), 400), {'error': str(e)}
        except (TypeError, ValueError, KeyError) as e:     # a bad argument to a Board call
            return 400, {'error': f'{type(e).__name__}: {e}'}
        except Exception as e:                   # never kill the service over one request
            print(f'boardsvc: {path}: {e!r}', file=sys.stderr, flush=True)
            return 500, {'error': f'{type(e).__name__}: {e}'}

    def timed(self, path, fdir, member, body, family):
        """One call's reply; the owner's also says where its time went (R16669): `took` {total, queue (the family
        lock), parse (new log lines), snapshot (snapshot.json read again), fold (the replay, or the wait for another
        call's), alive, render (board.md, its own parse / fold / alive counted in those too)}. A held call (hold_s)
        waits on purpose: none."""
        if not memberwork.is_owner(member) or body.get('hold_s'):
            return dict(jsonable(answer(path, fdir, member, body, self.lock(fdir), family=family)), ok=True)
        secs, t = {}, time.perf_counter()
        board_mod.SPENT.secs = secs
        try:
            lock = self.lock(fdir) if path == '/api/member/cards' else _queued(self.lock(fdir), secs)
            res = jsonable(answer(path, fdir, member, body, lock, family=family))
        finally:
            board_mod.SPENT.secs = None
        secs['total'] = time.perf_counter() - t
        return dict(res, ok=True, took={k: round(v, 4) for k, v in secs.items()})


def make_handler(svc):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'brickyard-boardsvc'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, obj):
            if code == 304:          # R14993: a view still as the caller has it: no body, its ETag
                self.send_response(304)
                self.send_header('ETag', obj.get('etag') or '')
                if obj.get('took'):  # R15779: the state build's parts also when the result did not change
                    self.send_header(TOOK_HEADER, json.dumps(obj['took']))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return
            data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def _loopback(self):
            peer = str(self.client_address[0] if self.client_address else '')
            return peer.startswith('127.') or peer in ('::1', '::ffff:127.0.0.1')

        def do_GET(self):
            self.close_connection = True
            if not self._loopback():
                return self._send(403, {'error': 'loopback only'})
            if urlsplit(self.path).path == '/health':
                return self._send(200, dict(memberwork.version(), ok=True, pid=os.getpid()))
            self._send(404, {'error': 'POST /api/member/*'})

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            if not self._loopback() or n > MAX_BODY:
                self.close_connection = True
                return self._send(403 if n <= MAX_BODY else 413,
                                  {'error': 'loopback only' if n <= MAX_BODY else 'body too large'})
            raw = self.rfile.read(n) if n else b''
            u = urlsplit(self.path)
            code, obj = svc.call(u.path, self.headers, raw, u.query)
            self._send(code, obj)
    return Handler


def make_server(home, host='127.0.0.1', port=0, families=None):
    srv = ThreadingHTTPServer((host, port), make_handler(Service(home, families)))
    srv.daemon_threads = True
    return srv


# ---------------------------------------------------------------- the console's side

def forward(fdir, path, query, headers, raw, route, timeout=FORWARD_TIMEOUT_S):
    """In the console: send one /api/member/* call that came in by `route` to the recorded board service of home
    `fdir`. -> (code, bytes) of its reply, or None when no service is recorded or it cannot be reached."""
    import http.client
    rec = read_record(fdir)
    if not rec:
        return None
    hdrs = {'Content-Type': 'application/json', FORWARDED: route}
    for k in ('Authorization', 'X-AB-UI'):
        if headers.get(k) is not None:
            hdrs[k] = headers.get(k)
    conn = http.client.HTTPConnection('127.0.0.1', int(rec['port']), timeout=timeout)
    try:
        conn.request('POST', path + (f'?{query}' if query else ''), body=raw or b'', headers=hdrs)
        r = conn.getresponse()
        return r.status, r.read()
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


# ---------------------------------------------------------------- start / keep

def ensure(fdir, spawn=None):
    """Start the board service of home `fdir` when it is not running (nor restarting under its launcher).
    -> (action 'ok' | 'start', message). A second launcher of the same home exits at once (its lock), so two
    callers racing start only one."""
    from . import detach, launcher
    rec = read_record(fdir)
    if rec and is_running(rec):
        return 'ok', f'board service pid {rec["pid"]} on port {rec["port"]}'
    if rec and launcher.running(rec):
        return 'ok', f'board service restarting under its launcher (pid {rec["launcher"]["pid"]})'
    if launcher.family_gone(fdir):      # R18800: never a service (nor its _runtime folder made again) for no family
        return 'gone', f'no board family at {os.path.abspath(fdir)}: no board service started'
    argv, env, cwd = launcher.module_command('brickyard.boardsvc', ['--family-dir', os.path.abspath(fdir)])
    os.makedirs(_rt(fdir), exist_ok=True)
    pid, how = (spawn or detach.spawn)(argv, log_path(fdir), cwd=cwd, env=env)
    return 'start', f'board service started: pid {pid} ({how})'


def _code_keeper(rec, srv, flag):
    from .daemon.console import code_newer
    while not flag.get('stop'):
        time.sleep(CODE_LOOK_S)
        try:
            if code_newer(rec):
                flag['restart'] = True
                srv.shutdown()
                return
        except Exception:
            pass


def main(argv=None):
    from . import launcher
    from .detach import adopt_log
    adopt_log()     # started detached: its output goes to boardsvc.log
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog='python -m brickyard.boardsvc', description='the board service (R14782)')
    p.add_argument('--family-dir', required=True, help='the home family (the one its console serves)')
    p.add_argument('--port', type=int, default=0, help='loopback port (0: any free one, recorded in boardsvc.json)')
    a = p.parse_args(argv)
    fdir = os.path.abspath(a.family_dir)
    under = launcher.child_of()
    if under is None:
        return launcher.supervise(lambda n: launcher.module_command('brickyard.boardsvc', argv),
                                  launcher_lock(fdir), name='board service launcher',
                                  gone=lambda: launcher.family_gone(fdir),
                                  guard=launcher.host_guard(f'board service ({os.path.basename(fdir)})'))
    if launcher.renew('brickyard.boardsvc', argv, log_path(fdir)):
        return launcher.NOT_CODE
    try:
        srv = make_server(fdir, '127.0.0.1', a.port)
    except OSError as e:
        print(f'boardsvc: cannot bind 127.0.0.1:{a.port} ({e})', file=sys.stderr, flush=True)
        return launcher.NOT_CODE
    host, port = srv.server_address[:2]
    global SERVING
    SERVING = True
    rec = write_record(fdir, host, port, under or None)
    print(f'board service for {fdir} on http://{host}:{port}/ (pid {os.getpid()})', flush=True)
    flag = {}
    if under:
        threading.Thread(target=_code_keeper, args=(rec, srv, flag), daemon=True).start()
        # R18800: the family deleted (a test's temp folder): stop and exit 0, so the launcher ends too
        launcher.watch_family(fdir, lambda: (flag.update(gone=True), srv.shutdown()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        flag['stop'] = True
        srv.server_close()
    if flag.get('gone'):
        print(f'boardsvc: {fdir} is no board family any more; exiting', flush=True)
        return 0
    if flag.get('restart'):
        print('boardsvc: restarting on the new code', flush=True)
        return launcher.RESTART
    return 0


if __name__ == '__main__':
    sys.exit(main())
