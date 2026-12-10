"""ACP Runtime adapter (R12788, after Omnigent's generic ACP harness): any agent CLI that speaks the Agent Client
Protocol (JSON-RPC 2.0, one message per line on stdin/stdout) as a headless brickyard agent. First user: Gemini CLI
(`gemini --acp`; Gemini CLI 0.73 calls --experimental-acp deprecated). The vendor's CLI does the model calls, the tools and the login; brickyard stores no
credential and runs no tool loop of its own (that is what replaces the gemini / vertex adapters).

One worker process per turn (`python runtime_acp.py --run-turn <dir>/turn-<n>.job.json`), as the vertex adapter's
process mode: `start` / `send` write the job and return; the worker starts the agent command, then

    initialize {protocolVersion 1, clientCapabilities: no fs, no terminal}  (the agent uses its own tools)
    [authenticate {methodId: auth_method}]       only when the option auth_method is set
    session/new {cwd, mcpServers: []}            turn 1, or when the agent can't reload the conversation
    session/load {sessionId, cwd, mcpServers}    later turns, when initialize said agentCapabilities.loadSession
    session/prompt {sessionId, prompt: [text]}   -> {stopReason}; `session/update` notifications stream meanwhile

answers the agent's `session/request_permission` with its allow option (nobody can approve: the same stance as
Codex's approval_policy=never), refuses fs/* and terminal/* (not offered), sends `session/cancel` when the stop
file appears or nothing came from the agent for `idle_timeout` seconds, writes `turn-<n>.json` (telemetry + steps)
and ends the agent's process tree. Every message from the agent is kept in `turn-<n>.jsonl`; the prompt in
`turn-<n>.prompt.md`; the agent's stderr in `turn-<n>.agent-err.txt`.

A later turn the agent can't reload (no loadSession, or the load failed) runs in a new session whose prompt is
headed by the earlier turns' prompts and results (tails), so the instance still knows what it was doing.

Telemetry: result = the agent's last message (tail); ok = stopReason end_turn; tokens / cost / context come from
what the agent reports (`usage` on the prompt result, `usage_update` notifications), else None: the daemon then
never rotates the instance for context, as with Codex.

Options: command (argv list or a string split like a shell; default `gemini --acp`), label (shown in
the brief), model + model_args (`["--model", "{}"]`: appended when a model is set; the item's AB_MODEL is used only
when it is in `models`), add_dir_args (`["--include-directories", "{}"]`: the plan / family / worktree dirs outside
the workdir, comma-joined), auth_method, env_unset (variable names kept from the agent; default: the other
backends' credentials), idle_timeout (s, 1800), log_dir, python, dry_run, vertex_sa_env + vertex_location (the name of
a variable holding a service-account file, e.g. AB_GEMINI_SA_FILE, the vertex adapter's: when it names a file the agent
gets GOOGLE_GENAI_USE_VERTEXAI / GOOGLE_APPLICATION_CREDENTIALS / GOOGLE_CLOUD_PROJECT (the file's project_id) /
GOOGLE_CLOUD_LOCATION and auth_method defaults to vertex-ai, Gemini CLI's own Vertex login; unset: the CLI's own login).
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

from brickyard.procs import pid_alive, proc_ctime, proc_exe, same_process  # noqa: E402
from brickyard.runtime import Runtime, RuntimeError_, TELEMETRY_KEYS, clip, editor_env  # noqa: E402
from brickyard.winproc import background_kw  # noqa: E402

DEFAULT_COMMAND = ('gemini', '--acp')
PROTOCOL_VERSION = 1
RESULT_TAIL = 400
# The other backends' credentials: an ACP agent logs in with its own CLI and its shell tool must not see them.
OTHER_KEYS = ('AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS', 'DEEPSEEK_API_KEY', 'CODEX_API_KEY', 'OPENAI_API_KEY',
              'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN')
SESSION_ENV = ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT',
               'CODEX_THREAD_ID', 'CODEX_SANDBOX', 'CODEX_SANDBOX_NETWORK_DISABLED', 'AB_INSTANCE')
TURN_FILE = re.compile(r'turn-(\d+)\.json')
JOB_FILE = re.compile(r'turn-(\d+)\.job\.json')
AUTH_HINT = ('the agent wants a login: sign in once with its own CLI in a terminal (for Gemini CLI: run `gemini` '
             'and pick "Login with Google"), then send the instance again')


def _dump(path, data):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(data, fh, ensure_ascii=False, default=str)
    for i in range(20):              # Windows: a reader holding `path` open makes the replace fail for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.05)


def _posix(p):
    return os.path.abspath(p).replace(os.sep, '/')


def _kill_tree(pid):
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, creationflags=0x08000000)
    else:
        import signal
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            pass


class RpcError(Exception):
    def __init__(self, err):
        self.code = (err or {}).get('code')
        super().__init__(f'{(err or {}).get("message") or "error"} (code {self.code})')


class Turn:
    """One turn in the worker: the agent process, its JSON-RPC traffic, and what the console will show."""

    def __init__(self, argv, workdir, env, log_path, err_path, stop_file, idle_timeout):
        self.workdir, self.stop_file, self.idle_timeout = workdir, stop_file, idle_timeout
        self.log = open(log_path, 'a', encoding='utf-8', newline='\n')
        self.err = open(err_path, 'wb')
        self.proc = subprocess.Popen(argv, cwd=workdir, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.err, close_fds=True, **background_kw())
        self.wlock, self.n_id, self.pending = threading.Lock(), 0, {}
        self.last_t, self.replaying = time.time(), False
        self.steps, self.msg, self.last_msg, self.usage = [], [], None, {}
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    # ---- wire ----
    def _write(self, msg):
        with self.wlock:
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + '\n').encode('utf-8'))
            self.proc.stdin.flush()

    def request(self, method, params):
        with self.wlock:
            self.n_id += 1
            rid = self.n_id
        box = {'ev': threading.Event()}
        self.pending[rid] = box
        self._write({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
        return rid, box

    def wait(self, box, cancel=None):
        """The response of a request: its result, or RpcError. `cancel(why)` runs once on a stop or an idle agent;
        without an answer 10 s later the request is given up."""
        cancelled, t0 = None, 0.0
        while not box['ev'].wait(0.25):
            if self.proc.poll() is not None:
                self.reader.join(2)          # what it printed before exiting is still read
                if box['ev'].is_set():
                    break
                raise RpcError({'message': f'agent exited (code {self.proc.returncode})', 'code': None})
            why = None
            if os.path.exists(self.stop_file):
                why = 'stopped'
            elif self.idle_timeout and time.time() - self.last_t > self.idle_timeout:
                why = f'no output from the agent for {int(self.idle_timeout)} s'
            if why and cancelled is None:
                cancelled, t0 = why, time.time()
                if cancel:
                    cancel(why)
            if cancelled and (not cancel or time.time() - t0 > 10):
                raise RpcError({'message': cancelled, 'code': 'cancelled'})
        if 'error' in box:
            raise RpcError(box['error'])
        return box.get('result')

    def call(self, method, params, cancel=None):
        return self.wait(self.request(method, params)[1], cancel)

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode('utf-8', errors='replace').strip()
            if not line:
                continue
            self.last_t = time.time()
            try:
                m = json.loads(line)
            except ValueError:
                self.log.write(json.dumps({'raw': line[:2000]}, ensure_ascii=False) + '\n')
                continue
            self.log.write(line + '\n')
            self.log.flush()
            if not isinstance(m, dict):
                continue
            if 'method' not in m:
                box = self.pending.pop(m.get('id'), None)
                if box is not None:
                    box.update({'error': m['error']} if 'error' in m else {'result': m.get('result')})
                    box['ev'].set()
            elif 'id' in m:
                self._answer(m)
            elif m['method'] == 'session/update' and not self.replaying:
                self._update((m.get('params') or {}).get('update') or {})

    def _answer(self, m):
        try:
            if m['method'] == 'session/request_permission':
                opts = (m.get('params') or {}).get('options') or []
                pick = next((o for kind in ('allow_always', 'allow_once') for o in opts if o.get('kind') == kind), None)
                outcome = {'outcome': 'selected', 'optionId': pick['optionId']} if pick else {'outcome': 'cancelled'}
                tc = (m.get('params') or {}).get('toolCall') or {}
                self._flush()
                self.steps.append({'kind': 'note', 'text': clip(f'permission {"granted" if pick else "refused"}: '
                                                                 f'{tc.get("title") or tc.get("toolCallId")}', 300)})
                self._write({'jsonrpc': '2.0', 'id': m['id'], 'result': {'outcome': outcome}})
            else:                        # fs/*, terminal/*: not offered in initialize
                self._write({'jsonrpc': '2.0', 'id': m['id'],
                             'error': {'code': -32601, 'message': f'method not offered: {m["method"]}'}})
        except OSError:
            pass                         # the agent is gone; the waiting request finds that out

    # ---- session/update -> steps ----
    def _flush(self):
        if self.msg:
            text = ''.join(self.msg)
            self.msg = []
            if text.strip():
                self.last_msg = text
                self.steps.append({'kind': 'text', 'text': clip(text, 1200)})

    def _update(self, u):
        kind = u.get('sessionUpdate')
        if kind == 'agent_message_chunk':
            c = u.get('content') or {}
            if c.get('type') == 'text':
                self.msg.append(c.get('text') or '')
            return
        if kind in ('agent_thought_chunk', 'user_message_chunk', 'available_commands_update'):
            return
        self._flush()
        if kind == 'tool_call':
            raw = u.get('rawInput')
            detail = json.dumps(raw, ensure_ascii=False) if raw else ''
            self.steps.append({'kind': 'tool', 'tool': u.get('kind') or 'tool',
                               'text': clip(' '.join(x for x in (u.get('title'), detail) if x), 300)})
        elif kind == 'tool_call_update' and u.get('status') in ('completed', 'failed'):
            texts = [((c.get('content') or {}).get('text') or '') for c in u.get('content') or []
                     if c.get('type') == 'content']
            self.steps.append({'kind': 'tool_result', 'text': clip(f'[{u["status"]}] ' + '\n'.join(texts), 300)})
        elif kind == 'plan':
            self.steps.append({'kind': 'note', 'text': clip('plan: ' + '; '.join(
                f'{e.get("status")} {e.get("content")}' for e in u.get('entries') or []), 300)})
        elif kind == 'usage_update':
            self.usage.update(u)

    def close(self):
        try:
            self.proc.stdin.close()      # an ACP agent exits at EOF
        except OSError:
            pass
        try:
            self.proc.wait(3)
        except subprocess.TimeoutExpired:
            pass
        _kill_tree(self.proc.pid)        # Windows: a .cmd shim's node child outlives the shim
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            pass
        self.reader.join(2)
        for fh in (self.log, self.err):
            try:
                fh.close()
            except OSError:
                pass


class AcpRuntime(Runtime):
    """brickyard Runtime over an ACP agent CLI. Entry point of adapters/acp/adapter.json."""
    name = 'acp'
    turns_survive_restart = True
    stop_grace = 15.0

    def __init__(self, command=DEFAULT_COMMAND, label='Gemini CLI', model=None, models=(), model_args=(),
                 add_dir_args=(), auth_method=None, env_unset=OTHER_KEYS, idle_timeout=1800.0, log_dir=None,
                 python='python', dry_run=False, vertex_sa_env=None, vertex_location='global'):
        cmd = shlex.split(command, posix=os.name != 'nt') if isinstance(command, str) else list(command)
        if not cmd:
            raise RuntimeError_('acp: option command is empty')
        self.command, self.label, self.model, self.models = cmd, label, model, list(models or ())
        self.model_args, self.add_dir_args = list(model_args or ()), list(add_dir_args or ())
        self.auth_method, self.env_unset = auth_method, tuple(env_unset or ())
        self.idle_timeout = float(idle_timeout) if idle_timeout else None
        self.log_dir, self.python, self.dry_run = log_dir, python, dry_run
        self.vertex_sa_env, self.vertex_location = vertex_sa_env, vertex_location

    def options(self):
        return {'command': self.command, 'label': self.label, 'model': self.model, 'models': self.models,
                'model_args': self.model_args, 'add_dir_args': self.add_dir_args, 'auth_method': self.auth_method,
                'env_unset': list(self.env_unset), 'idle_timeout': self.idle_timeout, 'log_dir': self.log_dir,
                'python': self.python, 'vertex_sa_env': self.vertex_sa_env, 'vertex_location': self.vertex_location}

    def vertex_sa(self, env=None):
        """The service-account file named by the option vertex_sa_env (job env first, then the daemon's), or None.
        Set, the agent runs on Vertex AI with it (Gemini CLI's own vertex-ai login): those already on the vertex
        adapter's AB_GEMINI_SA_FILE move over with nothing to do."""
        if not self.vertex_sa_env:
            return None
        p = (env or {}).get(self.vertex_sa_env) or os.environ.get(self.vertex_sa_env)
        return p if p and os.path.isfile(p) else None

    def _vertex_env(self, sa, base):
        out = {'GOOGLE_GENAI_USE_VERTEXAI': 'true', 'GOOGLE_APPLICATION_CREDENTIALS': sa}
        if not base.get('GOOGLE_CLOUD_PROJECT'):
            try:
                with open(sa, encoding='utf-8') as fh:
                    proj = json.load(fh).get('project_id')
            except (OSError, ValueError, AttributeError):
                proj = None
            if proj:
                out['GOOGLE_CLOUD_PROJECT'] = proj
        if not base.get('GOOGLE_CLOUD_LOCATION') and self.vertex_location:
            out['GOOGLE_CLOUD_LOCATION'] = self.vertex_location
        return out

    def auth_for(self, env):
        return self.auth_method or ('vertex-ai' if self.vertex_sa(env) else None)

    # ---- commands ----
    def model_for(self, env):
        m = (env or {}).get('AB_MODEL')
        return m if m and m in self.models else self.model

    def _dirs(self, workdir, env):
        out, wd = [], os.path.normcase(os.path.abspath(workdir))
        for d in (env.get('AB_FAMILY_DIR'), env.get('AB_PLAN_DIR'), env.get('AB_WORKTREE'), env.get('AB_WORKTREE_REPO')):
            if not d:
                continue
            nd = os.path.normcase(os.path.abspath(d))
            if nd != wd and not nd.startswith(wd + os.sep) and _posix(d) not in out:
                out.append(_posix(d))
        return out

    def argv(self, workdir, env):
        exe = shutil.which(self.command[0]) or self.command[0]   # Windows: finds gemini.cmd
        args = [exe] + self.command[1:]
        model = self.model_for(env)
        if model and self.model_args:
            args += [a.replace('{}', model) for a in self.model_args]
        dirs = self._dirs(workdir, env or {})
        if dirs and self.add_dir_args:
            args += [a.replace('{}', ','.join(dirs)) for a in self.add_dir_args]
        return args

    def child_env(self, env):
        e = editor_env(dict(os.environ), drop=SESSION_ENV + self.env_unset)
        e.update({k: str(v) for k, v in (env or {}).items() if k not in self.env_unset})
        sa = self.vertex_sa(env)
        if sa:
            e.update(self._vertex_env(sa, e))
        src = os.path.join(REPO, 'src')
        pp = e.get('PYTHONPATH')
        if src not in (pp or '').split(os.pathsep):
            e['PYTHONPATH'] = src + (os.pathsep + pp if pp else '')
        e.setdefault('PYTHONIOENCODING', 'utf-8')
        return e

    def tool_cmds(self):
        return {'ab': f'{self.python} -m brickyard', 'handoff': f'{self.python} -m brickyard.handoff',
                'rules': None, 'lint': f'{self.python} -m brickyard ab plan lint'}

    def setup_steps(self, workload, plan_dir, workdir):
        steps = [f'You are a headless {self.label} agent: no human is watching and nobody can approve a command, so '
                 'do the work with your tools and report only through the board. Run each board command as its own '
                 'shell command.']
        try:
            from brickyard import userprefs
            steps.append("The user's standing preferences (values from "
                         f"{userprefs.path().replace(os.sep, '/')} [user]): " + userprefs.prefs_text())
        except Exception:
            pass
        return steps

    # ---- files ----
    def _dir(self, inst, env):
        root = self.log_dir or os.path.join((env or {}).get('AB_RUNTIME_DIR') or os.path.join(os.getcwd(), '_runtime'),
                                            self.name)
        return os.path.join(root, inst)

    @staticmethod
    def _next_turn(d):
        """A number no turn or job file in `d` used: an old turn file must not end the new turn at once."""
        n = 0
        for name in os.listdir(d):
            m = TURN_FILE.fullmatch(name) or JOB_FILE.fullmatch(name)
            if m:
                n = max(n, int(m.group(1)))
        return n + 1

    @staticmethod
    def _session(d):
        try:
            with open(os.path.join(d, 'session.txt'), encoding='utf-8') as fh:
                return fh.read().strip() or None
        except OSError:
            return None

    @staticmethod
    def _load(path):
        for _ in range(20):              # Windows: opening while the writer's os.replace lands fails for a moment
            try:
                with open(path, encoding='utf-8', errors='replace') as fh:
                    return json.load(fh)
            except FileNotFoundError:
                return None
            except (OSError, ValueError):
                time.sleep(0.05)
        return None

    # ---- the interface ----
    def new_instance_id(self):
        return str(uuid.uuid4())

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return self._launch(instance_id, brief, workdir, env)

    def send(self, handle, text, workdir, env, limits=None):
        if self.alive(handle):
            raise RuntimeError_(f'{handle["instance"]} is in a turn; one turn at a time')
        return self._launch(handle['instance'], text, workdir, env)

    def _launch(self, inst, text, workdir, env):
        d = self._dir(inst, env)
        cmd = f'{self.label} (ACP): ' + ' '.join(self.argv(workdir, env or {}))
        if self.dry_run:
            return {'instance': inst, 'agent': self.name, 'session': inst, 'cmd': cmd, 'dry_run': True}
        if not os.path.isdir(workdir):
            raise RuntimeError_(f'working dir does not exist: {workdir}')
        os.makedirs(d, exist_ok=True)
        n = self._next_turn(d)
        job, err = os.path.join(d, f'turn-{n}.job.json'), os.path.join(d, f'turn-{n}.err.txt')
        stop_file = os.path.join(d, 'stop')
        if os.path.exists(stop_file):
            os.remove(stop_file)
        with open(job, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump({'options': self.options(), 'instance': inst, 'turn': n, 'text': text, 'workdir': workdir,
                       'env': {k: str(v) for k, v in (env or {}).items()}}, fh, ensure_ascii=False)
        penv = editor_env(dict(os.environ), drop=SESSION_ENV)
        penv.setdefault('PYTHONIOENCODING', 'utf-8')
        with open(err, 'wb') as ferr:
            kw = dict(cwd=workdir, env=penv, stdin=subprocess.DEVNULL, stdout=ferr, stderr=ferr, close_fds=True)
            argv = [sys.executable, os.path.abspath(__file__), '--run-turn', job]
            try:   # out of the caller's job object if it allows (as resident.py / the codex adapter)
                proc = subprocess.Popen(argv, **kw, **background_kw(breakaway=True))
            except OSError:
                proc = subprocess.Popen(argv, **kw, **background_kw())
        return {'instance': inst, 'session': self._session(d) or inst, 'agent': self.name, 'pid': proc.pid,
                'ctime': proc_ctime(proc.pid), 'exe': proc_exe(proc.pid), 'turn': n, 'dir': d,
                'out': os.path.join(d, f'turn-{n}.json'), 'log': os.path.join(d, f'turn-{n}.jsonl'), 'err': err,
                'stop_file': stop_file, 'cmd': cmd}

    def _ours(self, handle):
        return same_process(handle.get('pid'), handle.get('ctime'), handle.get('exe'), alive_fn=pid_alive)

    def alive(self, handle):
        if not handle.get('pid') or (handle.get('out') and os.path.exists(handle['out'])):
            return False
        return bool(self._ours(handle))

    def stop(self, handle):
        if not self.alive(handle):
            return
        with open(handle['stop_file'], 'w', encoding='utf-8') as fh:
            fh.write('stop\n')           # the worker sends session/cancel and writes the turn file
        end = time.time() + self.stop_grace
        while self.alive(handle) and time.time() < end:
            time.sleep(0.2)
        if self.alive(handle):
            _kill_tree(handle['pid'])

    def health(self, handle):
        return None                      # per turn: no process between turns

    def telemetry(self, handle):
        out = handle.get('out')
        if not out or not os.path.exists(out):
            if self.alive(handle):
                return {'ended': False, 'ok': None}
            if not handle.get('pid'):
                return {}
            tail = ''
            try:
                with open(handle.get('err') or '', encoding='utf-8', errors='replace') as fh:
                    tail = ' '.join(fh.read().split())[-300:]
            except OSError:
                pass
            return {'ended': True, 'ok': False,
                    'error': 'turn did not finish (no turn file)' + (f': {tail}' if tail else '')}
        data = self._load(out)
        if data is None:
            return {'ended': True, 'ok': False, 'error': f'turn file unreadable: {out}'}
        return {k: data.get(k) for k in TELEMETRY_KEYS}

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return (f'{self.label} (ACP): start {workload} as {instance_id} in {workdir}: '
                + ' '.join(self.argv(workdir, env or {})))

    def describe_send(self, handle, text, workdir, env, limits=None):
        return f'{self.label} (ACP): continue {handle.get("instance")} ({" ".join(text.split())[:60]})'

    def last_output_t(self, handle):
        try:
            return os.path.getmtime(handle.get('log') or '')
        except OSError:
            return None

    def output_path(self, handle):
        return handle.get('log')

    def turn_history(self, handle):
        d = handle.get('dir')
        if not d or not os.path.isdir(d):
            return None
        out = []
        for name in os.listdir(d):
            m = TURN_FILE.fullmatch(name)
            t = self._load(os.path.join(d, name)) if m else None
            if t is None:
                continue
            out.append({'n': int(m.group(1)), 'prompt': t.get('prompt'), 'result': t.get('result'), 'ok': t.get('ok'),
                        'error': t.get('error'), 'cost_usd': t.get('cost_usd'), 'started_t': t.get('started_t'),
                        'ended_t': t.get('ended_t'), 'ended': t.get('ended', True)})
        return sorted(out, key=lambda x: x['n'])

    def turn_steps(self, handle, n):
        d = handle.get('dir')
        t = self._load(os.path.join(d, f'turn-{int(n)}.json')) if d else None
        return None if t is None else (t.get('steps') or [])

    # ---- the worker ----
    def _recap(self, d, n):
        """Earlier turns' prompts and results, for a new session that could not reload the old one."""
        parts = []
        for k in range(1, n):
            t = self._load(os.path.join(d, f'turn-{k}.json'))
            if t:
                parts.append(f'--- turn {k} prompt (tail):\n{(t.get("prompt") or "")[-3000:]}\n'
                             f'--- turn {k} your last message:\n{t.get("result") or "(none)"}')
        if not parts:
            return ''
        return ('(Your earlier conversation could not be reloaded; this is a new session. What it held:)\n'
                + '\n'.join(parts) + '\n--- now:\n')

    def run_job(self, job):
        inst, n, workdir, env = job['instance'], job['turn'], job['workdir'], job['env']
        d = self._dir(inst, env)
        stop_file = os.path.join(d, 'stop')
        res = {'ended': True, 'ok': False, 'error': None, 'session': None, 'result': None, 'tokens': None,
               'cost_usd': None, 'context_tokens': None, 'context_pct': None, 'turn': n, 'prompt': job['text'],
               'started_t': time.time(), 'steps': []}
        with open(os.path.join(d, f'turn-{n}.prompt.md'), 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(job['text'])
        turn = None
        try:
            turn = Turn(self.argv(workdir, env), workdir, self.child_env(env), os.path.join(d, f'turn-{n}.jsonl'),
                        os.path.join(d, f'turn-{n}.agent-err.txt'), stop_file, self.idle_timeout)
            init = turn.call('initialize', {'protocolVersion': PROTOCOL_VERSION,
                                            'clientCapabilities': {'fs': {'readTextFile': False, 'writeTextFile': False},
                                                                   'terminal': False},
                                            'clientInfo': {'name': 'brickyard', 'version': '1'}}) or {}
            auth = self.auth_for(env)
            if auth:
                turn.call('authenticate', {'methodId': auth})
            caps = init.get('agentCapabilities') or {}
            sid, text = self._session(d), job['text']
            if sid and caps.get('loadSession'):
                turn.replaying = True    # the agent replays the old conversation as updates: not this turn's steps
                try:
                    turn.call('session/load', {'sessionId': sid, 'cwd': os.path.abspath(workdir), 'mcpServers': []})
                except RpcError as e:
                    turn.steps.append({'kind': 'note', 'text': clip(f'session/load failed: {e}', 300)})
                    sid = None
                turn.replaying = False
                turn.msg = []
            else:
                sid = None
            if not sid:
                if n > 1:
                    text = self._recap(d, n) + text
                sid = (turn.call('session/new', {'cwd': os.path.abspath(workdir), 'mcpServers': []}) or {})['sessionId']
                with open(os.path.join(d, 'session.txt'), 'w', encoding='utf-8') as fh:
                    fh.write(sid)
            res['session'] = sid

            def cancel(why):
                turn.steps.append({'kind': 'note', 'text': why})
                try:
                    turn._write({'jsonrpc': '2.0', 'method': 'session/cancel', 'params': {'sessionId': sid}})
                except OSError:
                    pass
            out = turn.call('session/prompt', {'sessionId': sid, 'prompt': [{'type': 'text', 'text': text}]},
                            cancel=cancel) or {}
            stop = out.get('stopReason')
            res['ok'] = stop == 'end_turn'
            if not res['ok']:
                res['error'] = 'stopped' if os.path.exists(stop_file) else f'stopReason {stop}'
            usage = out.get('usage') or {}
            if usage:
                res['tokens'] = usage.get('totalTokens') or (
                    int(usage.get('inputTokens') or 0) + int(usage.get('outputTokens') or 0)) or None
        except RpcError as e:
            auth = e.code == -32000 or 'auth' in str(e).lower()
            res['error'] = f'{e}; {AUTH_HINT}' if auth else str(e)
        except FileNotFoundError as e:
            res['error'] = f'agent command not found ({self.command[0]}): install it; {e}'
        except Exception as e:
            res['error'] = f'{type(e).__name__}: {e}'
        finally:
            if turn is not None:
                turn.close()
                turn._flush()
                res['steps'] = turn.steps
                res['result'] = (turn.last_msg or '')[-RESULT_TAIL:] or None
                u = turn.usage
                if u.get('used') is not None:
                    res['context_tokens'] = int(u['used'])
                    if u.get('size'):
                        res['context_pct'] = round(100.0 * int(u['used']) / int(u['size']), 1)
                cost = u.get('cost') or {}
                if cost.get('amount') is not None and (cost.get('currency') or 'USD') == 'USD':
                    res['cost_usd'] = float(cost['amount'])
            res['ended_t'] = time.time()
            _dump(os.path.join(d, f'turn-{n}.json'), res)


def Acp(**options):
    """The policy entry (adapters/acp/adapter.json)."""
    return AcpRuntime(**options)


def run_turn_job(path):
    """`python runtime_acp.py --run-turn <job.json>`: run the turn the job describes."""
    with open(path, encoding='utf-8') as fh:
        job = json.load(fh)
    AcpRuntime(**job['options']).run_job(job)
    try:
        os.remove(path)                  # the brief and env are not needed once the turn file is there
    except OSError:
        pass


if __name__ == '__main__' and len(sys.argv) > 2 and sys.argv[1] == '--run-turn':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    run_turn_job(sys.argv[2])
