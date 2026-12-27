"""Resident runtime: one long-lived agent process per instance, behind a small supervisor that listens
on its own localhost port (like one uvicorn worker per instance).

    daemon / console ──HTTP 127.0.0.1:<port>──► supervisor (python -m brickyard.resident serve)
                                                   │ owns stdin/stdout of
                                                   ▼
                                                 agent child (one line in = one user message,
                                                              lines out = events)

The supervisor is started detached, so the instance survives daemon and console restarts (pod-like);
the daemon finds it again from the port, pids and creation times recorded in its registry. It is
vendor-neutral: everything product-specific is in a *protocol* object an adapter provides:

    argv(instance_id, workdir, env, name=None, limits=None) -> [str]   the child's command (first turn
                                                     is sent on stdin, not on the command line)
    child_env(env) -> {str: str}                     the child's full environment
    encode_user(text) -> str                         one stdin line (no newline) carrying a user message
    parse(line) -> [event dict]                      one stdout line -> events (bad lines -> [])
    turn_ended(event) -> bool                        this event closes the turn in flight
    telemetry(events, state) -> dict                 the turn's telemetry (brickyard.runtime keys);
                                                     `state` persists across turns (cumulative counters)
    replies(event) -> [str]       (optional)         lines to write back (e.g. answer a host request)
    render(argv, workdir, env) -> str  (optional)    a readable command line for logs / dry runs
    name, log_name                                   display name; folder under _runtime/ (`<log_name>/<inst>/`)

Supervisor HTTP API (127.0.0.1 only; every request needs a loopback Host, every POST the header
`X-AB-Resident: 1` and a JSON object body — a page on another origin can't add that header without a
CORS preflight, which is never answered):
    GET  /health                       child alive, busy, turn, turns done, last turn, pids, port
    GET  /events?since=N&limit=M       stdout lines after seq N (in-memory tail)
    GET  /turn?n=K                     turn K: {turn, ended, telemetry}
    POST /turn {text, wait=true, timeout=null, max_usd=null}
                                       start one turn (409 while one is in flight, 503 if the child is gone);
                                       wait=true blocks until it ends and returns its telemetry
    POST /stop {grace=20}              close the child's stdin, wait `grace` s, then end the child's process
                                       tree (it started it), then exit
    POST /hook {agent hook input}      R9589: the agent's own hooks, answered in this process by the protocol's
                                       optional `hook(data) -> dict` (no process per tool call); the child's
                                       argv names the port as PORT_TOKEN, replaced here when it is started
Files, in `<runtime_dir>/<log_name>/<instance>/`: resident.spec.json (what to run, written by the
runtime), resident.json (pid, port, child pid, creation times; written once the port is bound),
supervisor.log, child.err.txt, turn-N.prompt.md, turn-N.jsonl (raw stdout lines), turn-N.result.json.

CLI (manual checks):
    python -m brickyard.resident serve --spec FILE
    python -m brickyard.resident health|events|stop --port P
    python -m brickyard.resident send --port P --text T [--no-wait]
"""
import collections
import http.client
import json
import os
import random
import re
import shlex
import socket
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .procs import pid_alive, proc_ctime, proc_exe  # noqa: F401  (pid_alive re-exported)
from .procs import same_process as _same_process
from .runtime import Runtime, RuntimeError_, load_object
from .winproc import background_kw, quiet_kw

HEADER = 'X-AB-Resident'
PORT_TOKEN = '{AB_RESIDENT_PORT}'   # R9589: in the child's argv, replaced by the supervisor's port at start
LOOPBACK = ('127.0.0.1', 'localhost', '::1', '[::1]')
HOST = '127.0.0.1'
DEFAULT_PORTS = '47200-47299'
MAX_BODY = 8 << 20
RING = 2000                # stdout lines kept in memory for /events
LINE_MAX = 64 * 1024       # an event line in /events is cut here (the turn file keeps it whole)
KEEP_RESULTS = 200
CTIME_SLACK = 2.0
STATE_FILE = 'resident.json'
SPEC_FILE = 'resident.spec.json'
SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Busy(Exception):
    code = 409


class Gone(Exception):
    code = 503


class Unreachable(Exception):
    """The supervisor did not answer (not running, wrong process on the port, timeout)."""


def _now():
    return time.time()


def _atomic_json(path, obj):
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


TURN_POKE_FILE = 'turn_poke'   # R2856: in AB_RUNTIME_DIR; a turn ended or a resident process stopped


def write_turn_poke(path, names=None):
    """Advance the turn-end token (a fresh time_ns string) so a sleeping daemon ticks early: a turn slot
    or instance slot just freed (R2856). Best effort: the daemon's fixed interval covers a lost write.
    `names` (R19938): the wake port files to ring, default everyone's."""
    if not path:
        return
    try:
        tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(str(time.time_ns()))
        os.replace(tmp, path)
    except OSError:
        pass
    from . import wakeup
    # R14207: the daemon sleeps until rung, it no longer polls the file
    wakeup.ring(os.path.dirname(path), names or wakeup.EVERYONE)


def read_turn_poke(path):
    """The turn-end token as a string ('' if none/unreadable); the daemon compares it for change."""
    try:
        with open(path, encoding='utf-8') as fh:
            return fh.read().strip()
    except OSError:
        return ''


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def parse_ports(spec):
    """'47200-47299' | [lo, hi] | 8801 | 0 (any free port) -> list of ports to try."""
    if isinstance(spec, (list, tuple)) and len(spec) == 2:
        lo, hi = int(spec[0]), int(spec[1])
    elif isinstance(spec, int):
        lo = hi = spec
    else:
        s = str(spec).strip()
        lo, _, hi = s.partition('-')
        lo, hi = int(lo), int(hi or lo)
    if lo == 0:
        return [0]
    if not (1024 <= lo <= hi <= 65535):
        raise RuntimeError_(f'port range {spec!r}: want lo-hi within 1024-65535')
    return list(range(lo, hi + 1))


def same_process(pid, ctime, exe=None):
    """Is `pid` running and (when a creation time / exe was recorded) the process we started? The shared rule
    in procs.same_process (R1196): an unreadable creation time or a different exe means the pid was reused."""
    return _same_process(pid, ctime, exe)


def _sup_running(h):
    return same_process(h.get('supervisor_pid'), h.get('supervisor_ctime'), h.get('supervisor_exe'))


def _child_running(h):
    return same_process(h.get('child_pid'), h.get('child_ctime'), h.get('child_exe'))


def kill_tree(pid):
    """End a process and its children. Only ever called on processes this module started (checked by the
    caller against the recorded creation time)."""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(int(pid)), '/T', '/F'], capture_output=True, **quiet_kw())
        return
    import signal
    try:
        os.killpg(int(pid), signal.SIGTERM)   # started with start_new_session: its own group
    except OSError:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass


def base_python():
    """-> the interpreter that runs a supervisor: the base install behind a venv, not the venv's python.exe. On
    Windows that one is a launcher that runs the real interpreter as its child, in a job that kills it when the
    launcher ends: a watchdog that stopped the daemon's tree spared the supervisor but ended its launcher, and
    took the instance with it (R10901). brickyard has no third-party dependencies; SRC goes on PYTHONPATH."""
    base = getattr(sys, '_base_executable', None)
    return base if base and os.path.isfile(base) else sys.executable


def _detached_kw(breakaway=False):
    # NEW_PROCESS_GROUP | NO_WINDOW: its own hidden console, not killed with the parent's console (no
    # DETACHED_PROCESS: see brickyard/winproc.py); BREAKAWAY_FROM_JOB: not killed with the parent's job
    # (fails if the job forbids it: caller retries)
    return background_kw(breakaway)


# ====================================================================== client
def request(port, method, path, body=None, timeout=5.0, host=HOST):
    """-> (status, json). Raises Unreachable when nothing answers. Plain http.client: never goes through a
    proxy configured for the user's browser."""
    headers = {'Host': f'{host}:{int(port)}'}
    data = None
    if method == 'POST':
        data = json.dumps(body or {}, ensure_ascii=False).encode('utf-8')
        headers.update({'Content-Type': 'application/json', HEADER: '1'})
    conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        try:
            payload = json.loads(raw.decode('utf-8') or '{}')
        except ValueError:
            payload = {'error': raw[:200].decode('utf-8', 'replace')}
        return r.status, payload if isinstance(payload, dict) else {'value': payload}
    except (OSError, http.client.HTTPException) as e:
        raise Unreachable(f'{host}:{port}: {e}') from None
    finally:
        conn.close()


# ====================================================================== supervisor
CARRY_FILE = 'unreported.json'


class Supervisor:
    def __init__(self, spec):
        self.spec = spec
        self.instance = spec['instance']
        self.dir = spec['dir']
        os.makedirs(self.dir, exist_ok=True)
        self.protocol = load_object(spec['protocol'], spec.get('protocol_options'), spec.get('base_dir'),
                                    what='protocol')
        self.cv = threading.Condition()
        self.turn = 0
        self.busy = False
        self.turn_started = None
        self.cur = []
        self.results = collections.OrderedDict()
        self.state = {}
        self.carry_usd = 0.0
        if os.path.exists(self.path(CARRY_FILE)):   # an earlier supervisor's: billed when that one ended
            self.save_carry()
        self.bg_t = None      # R7702: newest output outside a turn we started (the agent woke itself)
        self.bg_turns = 0     # ... and how many such turns it closed
        self.bg_last = None   # R9960: the result of the newest such turn (ok, error, plan usage, session)
        self.bg_jobs = 0      # R7737: background jobs the agent says are still running (protocol.background_jobs)
        self.ring =collections.deque(maxlen=RING)
        self.seq = 0
        self.child = None
        self.child_ctime = None
        self.child_exe = None
        self.child_exit = None
        self.stopping = False
        self.stopped = threading.Event()
        self.turn_fh = None
        self.started_t = _now()
        self.last_activity = self.started_t
        self.server = None
        self.port = None
        self.stdin_lock = threading.Lock()
        self.log_fh = open(os.path.join(self.dir, 'supervisor.log'), 'a', encoding='utf-8', newline='\n')

    # ---------------------------------------------------------------- logging / files
    def log(self, what, **kw):
        e = {'t': _now(), 'what': what, **kw}
        try:
            self.log_fh.write(json.dumps(e, ensure_ascii=False) + '\n')
            self.log_fh.flush()
        except (OSError, ValueError):
            pass

    def path(self, name):
        return os.path.join(self.dir, name)

    def write_state(self, **extra):
        st = {'instance': self.instance, 'pid': os.getpid(), 'ppid': os.getppid(), 'ctime': proc_ctime(os.getpid()),
              'exe': proc_exe(os.getpid()), 'host': HOST,
              'port': self.port, 'url': f'http://{HOST}:{self.port}', 'child_pid': self.child and self.child.pid,
              'child_ctime': self.child_ctime, 'child_exe': self.child_exe, 'started_t': self.started_t,
              'dir': self.dir,
              'protocol': getattr(self.protocol, 'name', type(self.protocol).__name__)}
        st.update(extra)
        _atomic_json(self.path(STATE_FILE), st)
        return st

    # ---------------------------------------------------------------- server
    def bind(self):
        ports = parse_ports(self.spec.get('ports', DEFAULT_PORTS))
        if len(ports) > 1:   # concurrent starts: spread the first try; a taken port just moves on
            k = random.randrange(len(ports))
            ports = ports[k:] + ports[:k]
        last = None
        for p in ports:
            try:
                self.server = _Server((HOST, p), _make_handler(self))
                break
            except OSError as e:
                last = e
        else:
            raise OSError(f'no free port in {self.spec.get("ports")}: {last}')
        self.port = self.server.server_address[1]
        self.log('bound', port=self.port)

    # ---------------------------------------------------------------- child
    def start_child(self):
        env = dict(os.environ)
        for k, v in (self.spec.get('env_restore') or {}).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        kw = {}
        if os.name == 'nt':
            kw['creationflags'] = background_kw()['creationflags']   # NEW_PROCESS_GROUP | NO_WINDOW
        else:
            kw['start_new_session'] = True
        # R9589: the agent's hooks are served here (POST /hook): its argv names this port as PORT_TOKEN
        argv = [a.replace(PORT_TOKEN, str(self.port)) if isinstance(a, str) else a for a in self.spec['argv']]
        err = open(self.path('child.err.txt'), 'ab')
        try:
            self.child = subprocess.Popen(argv, cwd=self.spec['cwd'], env=env, stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=err, close_fds=True, **kw)
        finally:
            err.close()
        self.child_ctime = proc_ctime(self.child.pid)
        self.child_exe = proc_exe(self.child.pid)
        self.log('child_started', pid=self.child.pid, argv=self.spec.get('shown') or self.spec['argv'])
        threading.Thread(target=self.read_loop, name='stdout', daemon=True).start()

    def child_alive(self):
        return self.child is not None and self.child.poll() is None

    def read_loop(self):
        out = self.child.stdout
        for raw in iter(out.readline, b''):
            self.on_line(raw.decode('utf-8', 'replace').rstrip('\r\n'))
        code = self.child.wait()
        with self.cv:
            self.child_exit = code
            self.log('child_exited', code=code)
            if self.busy:
                self.end_turn(error=f'agent process exited (code {code}) during turn {self.turn}')
            self.cv.notify_all()
        if not self.stopping:   # nobody asked: keep answering /health for a while, then leave
            linger = float(self.spec.get('linger_s', 3600))
            t = threading.Timer(linger, self.stop, kwargs={'grace': 0, 'why': 'agent exited; linger over'})
            t.daemon = True   # must not keep the process up after a /stop
            t.start()

    def write_line(self, line):
        with self.stdin_lock:
            self.child.stdin.write((line + '\n').encode('utf-8'))
            self.child.stdin.flush()

    def on_line(self, line):
        replies = []
        with self.cv:
            self.seq += 1
            self.last_activity = _now()
            self.ring.append({'seq': self.seq, 't': self.last_activity, 'turn': self.turn, 'in_turn': self.busy,
                              'line': line if len(line) <= LINE_MAX else line[:LINE_MAX] + '…'})
            fh = self.turn_fh or self.open_turn_file(self.turn)
            try:
                fh.write(line + '\n')
                fh.flush()
            except (OSError, ValueError):
                pass
            try:
                events = self.protocol.parse(line) or []
            except Exception as e:
                self.log('parse_error', error=repr(e))
                events = []
            for ev in events:
                jobs = getattr(self.protocol, 'background_jobs', None)
                n_jobs = jobs(ev) if jobs is not None else None
                if n_jobs is not None:   # R7737: jobs left running count as work from the moment the turn ends
                    self.bg_jobs, self.bg_t = n_jobs, _now()
                rep = getattr(self.protocol, 'replies', None)
                if rep is not None:
                    try:
                        replies += list(rep(ev) or [])
                    except Exception as e:
                        self.log('reply_error', error=repr(e))
                if self.busy:
                    self.cur.append(ev)
                    if self.protocol.turn_ended(ev):
                        self.end_turn()
                else:
                    self.unsolicited(ev)
        for r in replies:   # outside the lock: a full pipe must not stall the reader
            try:
                self.write_line(r)
            except OSError as e:
                self.log('reply_write_failed', error=repr(e))

    def unsolicited(self, ev):
        """Output outside a turn we started (e.g. the agent reacting to background work). Kept in the logs;
        if it closes a turn of its own, its cost is carried into the next turn we report. /health reports when
        the last such output came (R7702): the host sees only the turns it sent, so an agent working through its
        own background jobs looked idle to it."""
        self.state.setdefault('_extra', []).append(ev)
        self.bg_t = _now()
        if self.protocol.turn_ended(ev):
            try:
                tele = self.protocol.telemetry(self.state.pop('_extra'), self.state) or {}
            except Exception as e:
                tele = {'error': repr(e)}
            if tele.get('cost_usd'):
                self.carry_usd += float(tele['cost_usd'])
                self.save_carry()
            if self.empty_result(ev, tele):
                # R12552: an agent CLI may print one such result per failed background agent (a task notification:
                # success, num_turns 0, no cost); it ran no turn, so it neither counts nor replaces bg_last
                self.log('unsolicited_empty_result')
                return
            self.bg_turns += 1
            # R9960: the host judges this turn too (a plan-limit refusal here left the instance cut off unseen)
            # R12547: with what it ran (num_turns, cost_usd), so an empty notice clears no plan-limit cut
            self.bg_last = {k: tele.get(k) for k in ('error', 'plan_usage_pct', 'plan_usage_resets_t', 'session',
                                                     'num_turns', 'cost_usd')}
            self.bg_last.update(ok=tele.get('ok', True) is not False, n=self.bg_turns, ended_t=self.bg_t)
            self.log('unsolicited_turn', cost_usd=tele.get('cost_usd'), ok=tele.get('ok'))
            write_turn_poke(self.spec.get('turn_poke'))   # R17952: it may be due for rotation now (own_jobs_running)

    @staticmethod
    def empty_result(ev, tele):
        """A turn-ending event that ran no model turn: num_turns 0 (from telemetry, else on the event itself)
        and succeeded. An error or plan-limit refusal is never empty (R9960 must see it). R13056: its cost is not
        asked: a notice carries the cost its cut-off subagent ran up (R7127: 0.11 and 0.124 USD), so a cost test
        let each one replace the refusal before it in bg_last; the cost is still carried (carry_usd)."""
        nt = tele.get('num_turns')
        if nt is None and isinstance(ev, dict):
            nt = ev.get('num_turns')
        return (nt == 0 and tele.get('ok', True) is not False and not tele.get('error')
                and (tele.get('plan_usage_pct') or 0) < 100)

    def open_turn_file(self, n):
        if self.turn_fh:
            try:
                self.turn_fh.close()
            except OSError:
                pass
        self.turn_fh = open(self.path(f'turn-{n}.jsonl'), 'a', encoding='utf-8', newline='\n')
        return self.turn_fh

    # ---------------------------------------------------------------- turns
    def submit(self, text, max_usd=None, prompt_written=False):
        n, line = self.begin_turn(text, max_usd, prompt_written)
        return self.send_turn(n, line)

    def begin_turn(self, text, max_usd=None, prompt_written=False):
        """Open turn n in our books (busy from here on) -> (n, the stdin line still to be written)."""
        with self.cv:
            if self.stopping:
                raise Gone('the resident process is stopping')
            if not self.child_alive():
                raise Gone(f'the agent process has exited (code {self.child_exit})')
            if self.busy:
                raise Busy(f'turn {self.turn} is in flight; one turn at a time')
            self.turn += 1
            n = self.turn
            if not prompt_written:
                with open(self.path(f'turn-{n}.prompt.md'), 'w', encoding='utf-8', newline='\n') as fh:
                    fh.write(text)
            self.open_turn_file(n)
            self.busy = True
            self.cur = []
            self.turn_started = _now()
            self.state['_max_usd'] = max_usd
            line = self.protocol.encode_user(text)
            self.log('turn_start', turn=n, chars=len(text), max_usd=max_usd)
        return n, line

    def send_turn(self, n, line):
        """Write the turn's line to the agent. Blocks while the agent is not reading (a slow start with a
        prompt larger than the pipe buffer)."""
        try:
            self.write_line(line)
        except (OSError, ValueError) as e:
            with self.cv:
                if self.busy and self.turn == n:
                    self.end_turn(error=f'could not write to the agent: {e}')
            raise Gone(f'could not write to the agent: {e}') from None
        return n

    def save_carry(self):
        """R19758: the cost of the agent's own turns no reported turn has billed yet, on disk: the host reads it when
        it ends the instance (unreported_usd), also when this process is gone."""
        try:
            _atomic_json(self.path(CARRY_FILE), {'usd': round(self.carry_usd, 6)})
        except OSError:
            pass

    def end_turn(self, error=None):
        """Close the turn in flight (caller holds the lock)."""
        n = self.turn
        try:
            tele = dict(self.protocol.telemetry(self.cur, self.state) or {})
        except Exception as e:
            tele = {'ok': False, 'error': f'telemetry failed: {e!r}'}
        tele['ended'] = True
        if error:
            tele.update(ok=False, error=error)
        tele.setdefault('ok', True)
        if self.carry_usd:
            tele['cost_usd'] = round((tele.get('cost_usd') or 0.0) + self.carry_usd, 6)
            tele['unsolicited_usd'] = round(self.carry_usd, 6)
            self.carry_usd = 0.0
            self.save_carry()
        tele.update(turn=n, started_t=self.turn_started, ended_t=_now())
        self.results[n] = tele
        while len(self.results) > KEEP_RESULTS:
            self.results.popitem(last=False)
        try:
            _atomic_json(self.path(f'turn-{n}.result.json'), tele)
        except OSError:
            pass
        self.busy = False
        self.cur = []
        self.log('turn_end', turn=n, ok=tele.get('ok'), error=tele.get('error'), cost_usd=tele.get('cost_usd'))
        write_turn_poke(self.spec.get('turn_poke'))   # R2856: a turn slot is free now
        self.cv.notify_all()

    def wait_turn(self, n, timeout=None):
        with self.cv:
            self.cv.wait_for(lambda: n in self.results or (self.turn == n and not self.busy), timeout)
            return self.results.get(n)

    def turn_view(self, n):
        with self.cv:
            if n in self.results:
                return {'turn': n, 'ended': True, 'telemetry': self.results[n]}
            if n == self.turn and self.busy:
                return {'turn': n, 'ended': False, 'started_t': self.turn_started}
        saved = _read_json(self.path(f'turn-{n}.result.json'))
        if saved is not None:
            return {'turn': n, 'ended': True, 'telemetry': saved}
        return None

    def health(self):
        with self.cv:
            last = self.results[next(reversed(self.results))] if self.results else None
            alive = self.child_alive()
            return {'ok': alive and not self.stopping, 'instance': self.instance, 'pid': os.getpid(),
                    'port': self.port, 'child_pid': self.child and self.child.pid, 'child_alive': alive,
                    'child_exit': self.child_exit, 'busy': self.busy, 'turn': self.turn,
                    'turn_started_t': self.turn_started if self.busy else None, 'turns_done': len(self.results),
                    'last': last and {k: last.get(k) for k in ('turn', 'ok', 'error', 'cost_usd', 'context_pct',
                                                                'ended_t')},
                    'started_t': self.started_t, 'uptime_s': round(_now() - self.started_t, 1),
                    'idle_s': None if self.busy else round(_now() - self.last_activity, 1),
                    # R7702: turns the agent ran by itself (woken by its own background work), not sent by us
                    'unsolicited_t': self.bg_t, 'unsolicited_turns': self.bg_turns,
                    'unsolicited_last': self.bg_last,
                    'unsolicited_busy': bool(not self.busy and (self.state.get('_extra') or self.bg_jobs)),
                    'background_jobs': self.bg_jobs,
                    'stopping': self.stopping, 'events': self.seq,
                    'protocol': getattr(self.protocol, 'name', type(self.protocol).__name__)}

    def events(self, since=0, limit=200):
        with self.cv:
            out = [e for e in self.ring if e['seq'] > since]
        return {'events': out[:max(1, min(int(limit), RING))], 'last_seq': self.seq}

    # ---------------------------------------------------------------- stop
    def stop(self, grace=20.0, why='stop requested'):
        with self.cv:
            if self.stopping:
                return
            self.stopping = True
        self.log('stopping', why=why, grace=grace)
        if self.child is not None:
            # a writer stuck on a full pipe (agent not reading) holds the lock: don't wait behind it, kill
            if self.stdin_lock.acquire(timeout=min(2.0, max(0.0, float(grace)))):
                try:
                    self.child.stdin.close()   # graceful: the agent ends when its input ends
                except (OSError, ValueError):
                    pass
                finally:
                    self.stdin_lock.release()
            else:
                self.log('stdin_busy', pid=self.child.pid)
                grace = 0
            try:
                self.child.wait(timeout=max(0.0, float(grace)))
            except subprocess.TimeoutExpired:
                self.log('child_kill', pid=self.child.pid)
                kill_tree(self.child.pid)
                try:
                    self.child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
        with self.cv:
            if self.busy:
                self.end_turn(error='stopped')
            self.child_exit = self.child.poll() if self.child is not None else None
        try:
            self.write_state(stopped_t=_now(), child_exit=self.child_exit)
        except OSError:
            pass
        write_turn_poke(self.spec.get('turn_poke'))   # R2856: an instance slot is free once this is seen stopped
        self.stopped.set()
        if self.server is not None:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def hook(self, data):
        """R9589: one hook call of the agent (`POST /hook`, its JSON input) -> the JSON answer: the protocol's
        `hook(data)`, {} when it has none or it raises (a broken hook lets the call through). Slow ones are
        logged, so the cost stays visible."""
        h = getattr(self.protocol, 'hook', None)
        if h is None:
            return {}
        t0 = _now()
        try:
            out = h(data) or {}
        except Exception as e:
            self.log('hook_failed', error=repr(e)[:300], tool=data.get('tool_name'))
            return {}
        took = _now() - t0
        if took > float(self.spec.get('hook_log_s', 0.5)):
            self.log('hook_slow', took_s=round(took, 2), event=data.get('hook_event_name'), tool=data.get('tool_name'))
        return out if isinstance(out, dict) else {}

    # ---------------------------------------------------------------- main
    def send_first(self, n, line):
        t0 = _now()
        try:
            self.send_turn(n, line)
            self.log('first_turn_sent', turn=n, took_s=round(_now() - t0, 2))
        except Gone as e:   # the turn is already closed with this error
            self.log('first_turn_failed', error=str(e))

    def run(self):
        self.bind()
        try:
            self.start_child()
        except OSError as e:
            self.write_state(error=f'could not start the agent: {e}', stopped_t=_now())
            self.log('child_start_failed', error=repr(e))
            self.server.server_close()
            return 3
        # Report the port as soon as it is bound and the agent is started: the starter's timeout measures
        # only that. Turn 1 is opened first (so /health says busy, turn 1 from the first poll on), but its
        # prompt is written to the agent from a thread: an agent that is slow to start does not read its
        # stdin yet, and a prompt larger than the pipe buffer would block here for as long as that takes.
        first = self.spec.get('first_turn')
        opened = None
        if first:
            with open(first, encoding='utf-8') as fh:
                text = fh.read()
            try:
                opened = self.begin_turn(
                    text, (self.spec.get('limits') or {}).get('max_usd'),
                    prompt_written=os.path.abspath(first) == os.path.abspath(self.path('turn-1.prompt.md')))
            except (Busy, Gone) as e:
                self.log('first_turn_failed', error=str(e))
        self.write_state()
        if opened:
            threading.Thread(target=self.send_first, args=opened, name='first-turn', daemon=True).start()
        try:
            self.server.serve_forever(poll_interval=0.5)
        finally:
            self.server.server_close()
            self.log('exit')
        return 0


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False      # on Windows SO_REUSEADDR would let two supervisors share a port
    daemon_threads = True

    def server_bind(self):
        if os.name == 'nt' and hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind would also call socket.getfqdn(host): a reverse lookup that
        # can hang on DNS (R10058) and the name is never used here, so bind without it.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _make_handler(sup):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'brickyard-resident'
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            pass

        def _host_ok(self):
            host = (self.headers.get('Host') or '').strip().lower()
            name = host.rsplit(':', 1)[0] if not host.endswith(']') else host
            return name in LOOPBACK

        def _send(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(data)

        def _err(self, code, msg):
            self._send(code, {'error': msg, 'instance': sup.instance})

        def do_GET(self):
            if not self._host_ok():
                return self._err(403, 'bad Host header')
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == '/health':
                    return self._send(200, sup.health())
                if u.path == '/events':
                    return self._send(200, dict(sup.events(int(q.get('since', 0)), int(q.get('limit', 200))),
                                                instance=sup.instance))
                if u.path == '/turn':
                    n = int(q.get('n') or sup.turn)
                    v = sup.turn_view(n)
                    if v is None:
                        return self._err(404, f'no turn {n}')
                    return self._send(200, dict(v, instance=sup.instance))
            except ValueError:
                return self._err(400, 'bad query')
            return self._err(404, 'not found')

        def do_POST(self):
            if not self._host_ok():
                return self._err(403, 'bad Host header')
            if self.headers.get(HEADER) != '1':
                return self._err(403, f'missing {HEADER} header')
            n = int(self.headers.get('Content-Length') or 0)
            if n > MAX_BODY:
                return self._err(413, 'body too large')
            try:
                body = json.loads((self.rfile.read(n) if n else b'{}').decode('utf-8') or '{}')
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._err(400, 'body must be a JSON object')
            path = urlsplit(self.path).path
            if path == '/hook':
                return self._send(200, sup.hook(body))
            if path == '/turn':
                text = body.get('text')
                if not isinstance(text, str) or not text.strip():
                    return self._err(400, 'text is required')
                try:
                    t = sup.submit(text, body.get('max_usd'))
                except (Busy, Gone) as e:
                    return self._err(e.code, str(e))
                if body.get('wait', True) is False:
                    return self._send(202, {'turn': t, 'ended': False, 'instance': sup.instance})
                timeout = body.get('timeout')
                tele = sup.wait_turn(t, None if timeout is None else float(timeout))
                if tele is None:
                    return self._send(202, {'turn': t, 'ended': False, 'instance': sup.instance})
                return self._send(200, {'turn': t, 'ended': True, 'telemetry': tele, 'instance': sup.instance})
            if path == '/stop':
                grace = float(body.get('grace', 20))
                self._send(200, {'stopping': True, 'instance': sup.instance, 'grace': grace})
                threading.Thread(target=sup.stop, kwargs={'grace': grace}, daemon=True).start()
                return
            return self._err(404, 'not found')

    return Handler


def serve(spec_path):
    spec = _read_json(spec_path)
    if not isinstance(spec, dict):
        print(f'resident: bad spec {spec_path}', file=sys.stderr)
        return 2
    sup = Supervisor(spec)
    try:
        return sup.run()
    except Exception as e:
        try:
            sup.write_state(error=f'{type(e).__name__}: {e}', stopped_t=_now())
        except OSError:
            pass
        sup.log('crashed', error=repr(e))
        if sup.child_alive():
            kill_tree(sup.child.pid)
        raise


# ====================================================================== runtime
class ResidentRuntime(Runtime):
    """Agent Runtime Interface over resident supervisors. Parametrized by a protocol object (see the module
    docstring); `protocol_spec` names it so the supervisor process can load it too ('path.py:Class' or
    'module:Class', built with `protocol_options`).

    Options: ports ('lo-hi', default 47200-47299), log_dir (default <AB_RUNTIME_DIR>/<log_name>),
    supervisor_python (default this interpreter's base install, not a venv launcher: base_python), start_timeout (s to wait for the port), stop_grace (s the
    agent gets to exit after its input closes), stop_wait (s stop() waits for the supervisor to exit),
    http_timeout, linger_s (how long a supervisor whose agent exited by itself keeps answering), dry_run.

    `alive(handle)` = a turn is in flight (what the daemon's observe step needs); `health(handle)` = the
    resident process itself is up.
    """
    name = 'resident'
    turns_survive_restart = True   # R281: the supervisor runs detached and owns the turn; the daemon only polls it
    watch_processes = True         # R14207: supervisor / agent pids are real: the daemon waits on their exit

    def __init__(self, protocol=None, protocol_spec=None, protocol_options=None, ports=DEFAULT_PORTS, log_dir=None,
                 supervisor_python=None, start_timeout=30.0, stop_grace=20.0, stop_wait=5.0, http_timeout=5.0,
                 linger_s=3600.0, dry_run=False, base_dir=None):
        if not protocol_spec:
            raise RuntimeError_('resident runtime: protocol_spec (path.py:Class or module:Class) is required')
        self.protocol_spec = protocol_spec
        self.protocol_options = dict(protocol_options or {})
        self.base_dir = base_dir
        self.protocol = protocol if protocol is not None else load_object(protocol_spec, self.protocol_options,
                                                                          base_dir, what='protocol')
        self.ports = ports
        parse_ports(ports)   # validate early
        self.log_dir = log_dir
        self.python = supervisor_python or base_python()
        self.start_timeout = float(start_timeout)
        self.stop_grace = float(stop_grace)
        self.stop_wait = float(stop_wait)
        self.http_timeout = float(http_timeout)
        self.linger_s = float(linger_s)
        self.dry_run = dry_run

    # ---------------------------------------------------------------- paths
    def log_root(self, env=None, runtime_dir=None):
        if self.log_dir:
            return self.log_dir
        rd = (env or {}).get('AB_RUNTIME_DIR') or runtime_dir or os.path.join(os.getcwd(), '_runtime')
        return os.path.join(rd, getattr(self.protocol, 'log_name', None) or 'resident')

    def inst_dir(self, inst, env=None, runtime_dir=None):
        safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in inst)
        return os.path.join(self.log_root(env, runtime_dir), safe)

    def supervisor_cmd(self, spec_path):
        return [self.python, '-m', 'brickyard.resident', 'serve', '--spec', spec_path]

    def _render_child(self, argv, workdir, env):
        r = getattr(self.protocol, 'render', None)
        if r is not None:
            return r(argv, workdir, env)
        return f'cd {shlex.quote(workdir)} && ' + ' '.join(shlex.quote(str(x)) for x in argv)

    # ---------------------------------------------------------------- interface
    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        argv = self.protocol.argv(instance_id, workdir, env, name, limits)
        d = self.inst_dir(instance_id, env)
        sup = ' '.join(shlex.quote(x.replace(os.sep, '/')) for x in self.supervisor_cmd(os.path.join(d, SPEC_FILE)))
        return (f'{sup}   # resident on 127.0.0.1:<free port in {self.ports}>; runs: '
                f'{self._render_child(argv, workdir, env)}; turn 1 = the brief, one stdin line')

    def describe_send(self, handle, text, workdir, env, limits=None):
        port = handle.get('port') or '<port>'
        return f'POST http://{HOST}:{port}/turn  (turn {int(handle.get("turn") or 1) + 1}, one stdin line)'

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        argv = self.protocol.argv(instance_id, workdir, env, name, limits)
        cmd = self.describe_start(instance_id, workload, brief, workdir, env, name, limits)
        d = self.inst_dir(instance_id, env)
        handle = {'instance': instance_id, 'session': instance_id, 'turn': 1, 'mode': 'resident', 'dir': d,
                  'pid': None, 'port': None, 'cmd': cmd}
        if self.dry_run:
            print(cmd)
            return dict(handle, dry_run=True)
        if not os.path.isdir(workdir):
            raise RuntimeError_(f'working dir does not exist: {workdir}')
        os.makedirs(d, exist_ok=True)
        prev = _read_json(os.path.join(d, STATE_FILE))
        if prev and not prev.get('stopped_t') and same_process(prev.get('pid'), prev.get('ctime'), prev.get('exe')):
            raise RuntimeError_(f'{instance_id} already has a resident process (pid {prev["pid"]}, port '
                                f'{prev.get("port")}); not starting a second one')
        try:
            os.remove(os.path.join(d, STATE_FILE))
        except FileNotFoundError:
            pass
        first = os.path.join(d, 'turn-1.prompt.md')
        with open(first, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(brief)
        child_env = self.protocol.child_env(env) if hasattr(self.protocol, 'child_env') else dict(os.environ, **env)
        sup_env = dict(child_env)
        restore = {'PYTHONPATH': child_env.get('PYTHONPATH')}
        sup_env['PYTHONPATH'] = SRC + (os.pathsep + child_env['PYTHONPATH'] if child_env.get('PYTHONPATH') else '')
        spec = {'instance': instance_id, 'workload': workload, 'name': name, 'dir': d, 'cwd': workdir, 'argv': argv,
                'shown': self._render_child(argv, workdir, env), 'protocol': self.protocol_spec,
                'protocol_options': self.protocol_options, 'base_dir': self.base_dir, 'ports': self.ports,
                'first_turn': first, 'limits': limits or {}, 'linger_s': self.linger_s, 'env_restore': restore,
                'turn_poke': (os.path.join(env['AB_RUNTIME_DIR'], TURN_POKE_FILE)
                              if (env or {}).get('AB_RUNTIME_DIR') else None)}   # R2856
        spec_path = os.path.join(d, SPEC_FILE)
        _atomic_json(spec_path, spec)
        with open(os.path.join(d, 'supervisor.out.txt'), 'ab') as out:
            kw = dict(cwd=d, env=sup_env, stdin=subprocess.DEVNULL, stdout=out, stderr=out, close_fds=True)
            try:   # leave the daemon's job object too, if it has one that kills its members on close
                proc = subprocess.Popen(self.supervisor_cmd(spec_path), **kw, **_detached_kw(breakaway=True))
            except OSError:
                proc = subprocess.Popen(self.supervisor_cmd(spec_path), **kw, **_detached_kw())
        st = self._wait_state(d, proc)
        proc.returncode = proc.returncode if proc.returncode is not None else 0   # detached: never waited for here
        if st.get('error'):
            raise RuntimeError_(f'resident process for {instance_id}: {st["error"]}')
        return dict(handle, pid=st['pid'], supervisor_pid=st['pid'], supervisor_ctime=st.get('ctime'),
                    supervisor_exe=st.get('exe'), child_pid=st.get('child_pid'), child_ctime=st.get('child_ctime'),
                    child_exe=st.get('child_exe'), port=st['port'], url=st.get('url'), started_t=st.get('started_t'))

    def _wait_state(self, d, proc):
        deadline = _now() + self.start_timeout
        path = os.path.join(d, STATE_FILE)
        while True:
            st = _read_json(path)
            if st and proc.pid in (st.get('pid'), st.get('ppid')):   # ppid: a venv launcher in between
                return st
            if proc.poll() is not None:
                tail = ''
                try:
                    with open(os.path.join(d, 'supervisor.out.txt'), encoding='utf-8', errors='replace') as fh:
                        tail = ' '.join(fh.read().split())[-400:]
                except OSError:
                    pass
                raise RuntimeError_(f'resident process exited at start (code {proc.returncode})'
                                    + (f': {tail}' if tail else ''))
            if _now() > deadline:
                kill_tree(proc.pid)   # ours, just started, never came up
                raise RuntimeError_(f'resident process did not report a port within {self.start_timeout:.0f}s')
            time.sleep(0.05)

    def _locate(self, handle):
        """-> handle with port/pids, filling them from the state file when the daemon died mid-start."""
        if handle.get('port'):
            return handle
        d = handle.get('dir') or (self.inst_dir(handle['instance'], runtime_dir=handle.get('runtime_dir'))
                                  if handle.get('instance') and (handle.get('runtime_dir') or self.log_dir) else None)
        st = _read_json(os.path.join(d, STATE_FILE)) if d else None
        if not st or st.get('instance') != handle.get('instance'):
            return handle
        return dict(handle, dir=d, port=st.get('port'), pid=st.get('pid'), supervisor_pid=st.get('pid'),
                    supervisor_ctime=st.get('ctime'), supervisor_exe=st.get('exe'), child_pid=st.get('child_pid'),
                    child_ctime=st.get('child_ctime'), child_exe=st.get('child_exe'))

    def _call(self, handle, method, path, body=None, timeout=None):
        if handle.get('supervisor_pid') and not _sup_running(handle):
            # don't knock on a dead port: a refused localhost connect takes ~2 s on Windows
            raise Unreachable(f'supervisor pid {handle["supervisor_pid"]} is not running')
        code, r = request(handle['port'], method, path, body, timeout or self.http_timeout)
        if r.get('instance') not in (None, handle['instance']):
            raise Unreachable(f'port {handle["port"]} is now another instance ({r.get("instance")})')
        return code, r

    def _health(self, handle):
        code, r = self._call(handle, 'GET', '/health')
        if code != 200 or r.get('instance') != handle['instance']:
            raise Unreachable(f'port {handle["port"]}: {r.get("error") or code}')
        return r

    def _ours_running(self, handle):
        return _sup_running(handle) or _child_running(handle)

    def alive(self, handle):
        h = self._locate(handle)
        if not h.get('port') or h.get('dry_run'):
            return False
        try:
            return bool(self._health(h).get('busy'))
        except Unreachable:
            return False

    def health(self, handle):
        h = self._locate(handle)
        if h.get('dry_run'):
            return None
        if not h.get('port'):
            return {'ok': False, 'process': self._ours_running(h), 'error': 'no resident process recorded'}
        last = None
        for _ in range(2):
            try:
                r = self._health(h)
                err = None
                if not r.get('child_alive'):
                    err = f'agent process exited (code {r.get("child_exit")})'
                elif r.get('stopping'):
                    err = 'resident process is stopping'
                return dict(r, ok=err is None, process=True, error=err)
            except Unreachable as e:
                last = e
                time.sleep(0.2)
        if _sup_running(h):
            return {'ok': None, 'process': True, 'error': f'resident process does not answer: {last}'}
        return {'ok': False, 'process': self._ours_running(h),
                'error': f'resident process gone (pid {h.get("supervisor_pid")}, port {h.get("port")})'}

    def send(self, handle, text, workdir, env, limits=None):
        h = self._locate(handle)
        if not h.get('port'):
            raise RuntimeError_(f'{handle.get("instance")}: no resident process recorded')
        try:
            code, r = self._call(h, 'POST', '/turn', {'text': text, 'wait': False,
                                                       'max_usd': (limits or {}).get('max_usd')})
        except Unreachable as e:
            raise RuntimeError_(f'resident process not reachable: {e}') from None
        if code not in (200, 202):
            raise RuntimeError_(f'resident process refused the turn ({code}): {r.get("error")}')
        return dict(h, turn=r['turn'], cmd=f'POST http://{HOST}:{h["port"]}/turn  (turn {r["turn"]}, one stdin line)')

    def telemetry(self, handle):
        h = self._locate(handle)
        n = int(h.get('turn') or 1)
        if h.get('port'):
            try:
                code, r = self._call(h, 'GET', f'/turn?n={n}')
                if code == 200:
                    return dict(r['telemetry']) if r.get('ended') else {'ended': False}
            except Unreachable:
                pass
        d = h.get('dir')
        saved = _read_json(os.path.join(d, f'turn-{n}.result.json')) if d else None
        if saved is not None:
            return saved
        if h.get('port') or h.get('pid'):
            return {'ended': True, 'ok': False, 'error': f'resident process gone before turn {n} ended'}
        return {}

    def unreported_usd(self, handle):
        """R19758: what the agent's own turns after its last reported turn cost (0.0 when there were none)."""
        d = self._dir(handle)
        return float(((_read_json(os.path.join(d, CARRY_FILE)) if d else None) or {}).get('usd') or 0.0)

    def _dir(self, handle):
        h = self._locate(handle)
        d = h.get('dir') or (self.inst_dir(h['instance'], runtime_dir=h.get('runtime_dir'))
                             if h.get('instance') and (h.get('runtime_dir') or self.log_dir) else None)
        return d if d and os.path.isdir(d) else None

    def turn_history(self, handle):
        """The saved turns (turn-N.prompt.md + turn-N.result.json) of one instance, running or not."""
        d = self._dir(handle)
        if not d:
            return None
        ns = sorted({int(m.group(1)) for m in (re.match(r'turn-(\d+)\.(?:prompt\.md|result\.json|jsonl)$', f)
                                                for f in os.listdir(d)) if m})
        out = []
        for n in ns:
            tele = _read_json(os.path.join(d, f'turn-{n}.result.json')) or {}
            try:
                with open(os.path.join(d, f'turn-{n}.prompt.md'), encoding='utf-8', errors='replace') as fh:
                    prompt = fh.read()
            except OSError:
                prompt = None
            out.append({'n': n, 'prompt': prompt, 'result': tele.get('result'), 'ok': tele.get('ok'),
                        'error': tele.get('error'), 'cost_usd': tele.get('cost_usd'),
                        'started_t': tele.get('started_t'), 'ended_t': tele.get('ended_t'),
                        'ended': bool(tele.get('ended'))})
        return out

    def turn_steps(self, handle, n, max_steps=80):
        """What happened inside turn n, from its raw output lines, through the protocol's optional
        `steps(event)` (-> list of step dicts). Without that hook: None."""
        d = self._dir(handle)
        fn = getattr(self.protocol, 'steps', None)
        if not d or fn is None:
            return None
        path = os.path.join(d, f'turn-{int(n)}.jsonl')
        if not os.path.exists(path):
            return []
        out, more = [], 0
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                for ev in self.protocol.parse(line):
                    for st in fn(ev) or []:
                        if len(out) < max_steps:
                            out.append(st)
                        else:
                            more += 1
        if more:
            out.append({'kind': 'note', 'text': f'… {more} more step(s) not shown ({os.path.basename(path)})'})
        return out

    def turn_audit(self, handle, n):
        """brickyard.turnaudit.audit() of turn n, from turn-N.jsonl through the protocol's optional
        `tool_events(event)`. Cached per file size + mtime (the console asks for every turn on each poll)."""
        d = self._dir(handle)
        fn = getattr(self.protocol, 'tool_events', None)
        if not d or fn is None:
            return None
        path = os.path.join(d, f'turn-{int(n)}.jsonl')
        try:
            st = os.stat(path)
        except OSError:
            return None
        cache = self.__dict__.setdefault('_audit_cache', {})
        key = (st.st_size, st.st_mtime_ns)
        hit = cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        from .turnaudit import audit_file
        a = audit_file(path, self.protocol)
        cache[path] = (key, a)
        return a

    def last_output_t(self, handle):
        """mtime of turn-N.jsonl of the current turn: the agent's raw output is appended there as it comes."""
        d = self._dir(handle)
        if not d:
            return None
        try:
            return os.path.getmtime(os.path.join(d, f'turn-{int(self._locate(handle).get("turn") or 1)}.jsonl'))
        except OSError:
            return None

    def output_path(self, handle):
        """turn-N.jsonl of the current turn (R329), or None."""
        d = self._dir(handle)
        return os.path.join(d, f'turn-{int(self._locate(handle).get("turn") or 1)}.jsonl') if d else None

    LAST_TOOL_TAIL = 256 * 1024     # R11071: bytes read from the end of turn-N.jsonl (every console poll)

    def last_tool(self, handle):
        """R11071 (Runtime.last_tool): from the tail of the current turn's turn-N.jsonl, through the protocol's
        optional `tool_events(event)`. The file's mtime is `t`: while a call runs nothing else is written."""
        path = self.output_path(handle)
        fn = getattr(self.protocol, 'tool_events', None)
        if not path or fn is None:
            return None
        try:
            size = os.path.getsize(path)
            with open(path, 'rb') as fh:
                fh.seek(max(0, size - self.LAST_TOOL_TAIL))
                lines = fh.read().decode('utf-8', 'replace').splitlines()
            t = os.path.getmtime(path)
        except OSError:
            return None
        if size > self.LAST_TOOL_TAIL:
            lines = lines[1:]       # cut mid-line
        calls, done = [], set()
        for line in lines:
            for ev in self.protocol.parse(line):
                for te in fn(ev) or []:
                    if te.get('kind') == 'tool':
                        calls.append(te)
                    elif te.get('kind') == 'tool_result':
                        done.add(te.get('id'))
        if not calls:
            return None
        open_ = [c for c in calls if c.get('id') not in done]
        c = (open_ or calls)[-1]
        return {'tool': c.get('tool'), 'text': str(c.get('text') or '')[:400], 'pending': bool(open_), 't': t}

    def stop(self, handle):
        h = self._locate(handle)
        if h.get('dry_run'):
            return
        asked = False
        if h.get('port'):
            try:
                code, _ = self._call(h, 'POST', '/stop', {'grace': self.stop_grace})
                asked = code == 200
            except Unreachable:
                pass
        sp = h.get('supervisor_pid')
        if asked:
            # the supervisor finishes the stop itself (closes the agent's input, kills it after stop_grace);
            # wait a little so the caller usually sees it gone, but don't hold a daemon tick for the grace
            deadline = _now() + self.stop_wait
            while _sup_running(h) and _now() < deadline:
                time.sleep(0.1)
            return
        if _sup_running(h):
            kill_tree(sp)            # started by us (pid + creation time + exe match); takes its child with it
        if _child_running(h):
            kill_tree(h['child_pid'])


# ====================================================================== CLI
def main(argv=None):
    import argparse
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    p = argparse.ArgumentParser(prog='python -m brickyard.resident')
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('serve', help='run a supervisor (the runtime starts these)')
    s.add_argument('--spec', required=True)
    for name in ('health', 'events', 'stop', 'send'):
        s = sub.add_parser(name)
        s.add_argument('--port', type=int, required=True)
        if name == 'events':
            s.add_argument('--since', type=int, default=0)
        if name == 'stop':
            s.add_argument('--grace', type=float, default=20)
        if name == 'send':
            s.add_argument('--text', required=True)
            s.add_argument('--no-wait', action='store_true')
    a = p.parse_args(argv)
    if a.cmd == 'serve':
        return serve(a.spec)
    try:
        if a.cmd == 'health':
            code, r = request(a.port, 'GET', '/health')
        elif a.cmd == 'events':
            code, r = request(a.port, 'GET', f'/events?since={a.since}')
        elif a.cmd == 'stop':
            code, r = request(a.port, 'POST', '/stop', {'grace': a.grace})
        else:
            code, r = request(a.port, 'POST', '/turn', {'text': a.text, 'wait': not a.no_wait}, timeout=None)
    except Unreachable as e:
        print(f'resident: {e}', file=sys.stderr)
        return 4
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if code < 400 else 3


if __name__ == '__main__':
    sys.exit(main())
