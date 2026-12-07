"""Vertex Runtime adapter: a real, headless brickyard agent backed by Google Vertex-AI Gemini (R2860, from
R2839 part 2/3). Not a sample: it claims board items and runs multi-turn tasks through a real tool-calling loop.

It implements `brickyard.runtime.Runtime` (new_instance_id / start / send / alive / stop / telemetry / health /
describe_* / setup_steps / tool_cmds / turn_history). The agent is driven by a `ModelClient` (llm.ModelClient):
in production the Vertex Gemini client in `adapters/gemini/gemini_client.py`, wrapped in `llm.MeteredClient` over
an `llm.Budget` so real spend has a hard cap. In tests a fake client is injected (`Vertex(client=...)`) so the
tool loop and telemetry can be exercised without creds or money.

Model of a turn: the brief / wake text becomes a
user message; the agent loops `client.complete(system, history, tools)` -> run each tool call -> feed results back,
until it calls `end_turn`, stops calling tools, hits max_steps, or the budget refuses. Tools:
  bash(command)            run a shell command in the workdir (this is how the agent calls the board:
                           `python -m brickyard ab claim|done|post ...`, git, pytest, anything)
  read_file(path)          read a file (relative to the workdir)
  write_file(path, text)   write a file
  end_turn(note)           finish the turn

Multi-turn & resume: the conversation (system + full message history + turn counter) is persisted to
`<runtime_dir>/vertex/<instance>/session.json` after every turn, so `send` continues the same conversation and a
`stop`ped instance resumes from disk. Each turn also writes `turn-<n>.json` (telemetry) and `turn-<n>.log` (steps).

Each turn runs in its own worker process (`python runtime_vertex.py --run-turn <dir>/turn-<n>.job.json`, mode
"process", the default): `start`/`send` write the job and return at once, `alive` checks the worker (pid and
creation time), `telemetry` reads the turn file, `stop` drops a stop file the worker checks between steps (and
ends the process if it is still there after 10 s). So a turn outlives the daemon, a one-shot `tick` and a console
that sent it. This is a per-turn runtime (no process is kept between turns). With an injected client (tests) the
turn runs in a thread of the caller instead (mode "thread"): a client object can't cross a process boundary.

Options (adapter.json `options`, passed to Vertex(**options)):
  model (gemini-3.8-flash), location (global), project (else the service-account's), max_usd (hard spend cap,
  default 25), max_steps (tool-loop steps per turn, 40), tool_timeout (per bash command, 120 s),
  max_tool_output (chars kept per tool result, 12000), ledger (spend ledger path), max_output (model tokens, 2048).
The model picked for a task (AB_MODEL, set by the daemon) replaces `model` for its turns when this runtime has a
price for it (known_models); any other value is ignored.
Credentials: the same service-account JSON as the Gemini client (AB_GEMINI_SA_FILE or AB_GEMINI_SECRETS,
no default file); loaded lazily on the first real turn, so this module imports and lists without Google libraries present.
"""
import importlib.util
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

from brickyard.runtime import Runtime, RuntimeError_, TELEMETRY_KEYS, clip, editor_env  # noqa: E402
from brickyard.llm import Budget, MeteredClient, BudgetExceeded, Usage  # noqa: E402
from brickyard.procs import pid_alive, proc_ctime, proc_exe, same_process  # noqa: E402
from brickyard.winproc import background_kw  # noqa: E402

DEFAULT_MODEL = 'gemini-3.8-flash'
CONTEXT_WINDOWS = {}          # per-model override; the default below covers the Gemini 3.x family
DEFAULT_CONTEXT_WINDOW = 1_000_000
RESULT_TAIL = 400
# Credentials of this adapter family. The worker reads them to build its client; the agent's bash tool never gets
# them, since a tool result goes back to the model, into session.json and onto the console.
SECRET_ENV = ('AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'DEEPSEEK_API_KEY')
# Variables of an agent session the daemon may have been started from (the editor's own go through editor_env);
# the daemon sets AB_INSTANCE for each instance itself.
SESSION_ENV = ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT',
               'CODEX_THREAD_ID', 'CODEX_SANDBOX', 'CODEX_SANDBOX_NETWORK_DISABLED', 'AB_INSTANCE')
TURN_FILE = re.compile(r'turn-(\d+)\.json')
JOB_FILE = re.compile(r'turn-(\d+)\.job\.json')
LEFTOVER = re.compile(r'turn-(\d+)\.(job\.json|err\.txt)')


def _dump(path, data):
    """Write JSON so a reader sees the whole file or none: alive() takes the turn file's existence as the end."""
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


def _gemini_module():
    gem_dir = os.path.join(REPO, 'adapters', 'gemini')
    if gem_dir not in sys.path:
        sys.path.insert(0, gem_dir)
    import gemini_client
    return gemini_client

BASE_SYSTEM = """You are a headless brickyard work session (an autonomous AI agent, no human watching). Your job is
to take one board item addressed to your workload and carry it out, then stop.

You work with tools, in turns. Each turn: think briefly, then act with the tools below; when the turn's work is
done (or you are blocked and have recorded why on the board), call end_turn. Never claim results of work you did
not actually run. Keep turns focused. Ask the user first before anything hard to reverse: deleting data or
history, force-pushing, publishing, sending mail.

Tools:
- bash(command): run one shell command in the working directory and get its stdout+stderr. This is how you use the
  board and everything else: `{ab} inbox|claim|done|post ...`, git, `python -m pytest ...`, file listing, etc.
  Run each board command as its own bash call (do not chain board commands with && or ;).
- read_file(path): read a file (path relative to the working directory, or absolute).
- write_file(path, text): create or overwrite a file.
- end_turn(note): finish this turn with a one-line note on what you did or are waiting for.

The board protocol and the specific task are in the first message. Follow it: claim one item, do it, mark it done
with a result, and end_turn."""


def _schema(**props):
    return {'type': 'object', 'properties': props, 'required': [k for k, v in props.items() if not v.pop('_opt', False)]}


def tool_specs():
    s = {'type': 'string'}
    return [
        {'name': 'bash', 'description': 'Run one shell command in the working directory; returns its combined '
         'stdout+stderr and exit code. Use it for the board CLI, git, tests and any other command.',
         'parameters': _schema(command=dict(s))},
        {'name': 'read_file', 'description': 'Read a text file (relative to the working directory, or absolute).',
         'parameters': _schema(path=dict(s))},
        {'name': 'write_file', 'description': 'Create or overwrite a text file.',
         'parameters': _schema(path=dict(s), text=dict(s))},
        {'name': 'end_turn', 'description': 'Finish this turn with a short note.',
         'parameters': _schema(note=dict(s, _opt=True))},
    ]


class VertexAgent:
    """The in-process turn engine: a conversation on disk plus a real tool-calling loop over a ModelClient.

    Separated from the Runtime so it can be unit-tested directly with a fake ModelClient (no threads, no Gemini).
    """

    def __init__(self, session_dir, client, workdir, env=None, max_steps=40, tool_timeout=120.0,
                 max_tool_output=12000, window=DEFAULT_CONTEXT_WINDOW, stop_event=None, drop_env=SECRET_ENV):
        self.dir = session_dir
        self.client = client
        self.workdir = workdir
        self.env = env or {}
        self.drop_env = tuple(drop_env)      # never passed to the bash tool
        self.max_steps = max_steps
        self.tool_timeout = tool_timeout
        self.max_tool_output = max_tool_output
        self.window = window
        self.stop_event = stop_event or threading.Event()
        os.makedirs(self.dir, exist_ok=True)
        self.state = self._load()

    # ---- persistence ----
    @property
    def _session_path(self):
        return os.path.join(self.dir, 'session.json')

    def _load(self):
        try:
            with open(self._session_path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {'history': [], 'turn': 0, 'instance': os.path.basename(self.dir)}

    def _save(self):
        tmp = self._session_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump(self.state, fh, ensure_ascii=False, default=str)
        os.replace(tmp, self._session_path)

    @property
    def history(self):
        return self.state['history']

    # ---- the turn ----
    def run_turn(self, text, system, n=None):
        """Append `text` as a user message and run one turn to completion; persist and return telemetry.
        `n`: the turn number the launcher picked (its handle waits for turn-<n>.json), else the next one."""
        n = int(n) if n else self.state['turn'] + 1
        self.state['turn'] = n
        self.history.append({'role': 'user', 'content': text})
        steps, usage = [], Usage()
        result, ok, error = None, True, None
        last_input = None
        try:
            for _ in range(self.max_steps):
                if self.stop_event.is_set():
                    ok, error = False, 'stopped'
                    break
                reply = self.client.complete(system, self.history, tool_specs())
                usage.add(reply.usage)
                last_input = reply.usage.input or last_input
                msg = reply.message
                self.history.append(msg)
                if (msg.get('content') or '').strip():
                    result = msg['content'].strip()
                    steps.append({'kind': 'text', 'text': clip(result, 1200)})
                calls = msg.get('tool_calls') or []
                if not calls:
                    break
                ended = False
                for c in calls:
                    name, args = c['name'], (c.get('args') or {})
                    steps.append({'kind': 'tool', 'tool': name, 'text': clip(json.dumps(args, ensure_ascii=False), 300)})
                    out = self._run_tool(name, args)
                    steps.append({'kind': 'tool_result', 'text': clip(out, 300)})
                    self.history.append({'role': 'tool', 'tool_call_id': c.get('id') or name, 'name': name,
                                         'content': out})
                    if name == 'end_turn':
                        result = args.get('note') or result
                        ended = True
                if ended:
                    break
            else:
                error = f'max_steps ({self.max_steps}) reached without end_turn'
                ok = False
        except BudgetExceeded as e:
            ok, error = False, f'budget: {e}'
        except Exception as e:  # a real failure of the model call; the conversation is still saved
            ok, error = False, f'{type(e).__name__}: {e}'
        self._save()
        tele = self._telemetry(n, ok, error, result, usage, last_input)
        self._write_turn(n, tele, steps)
        return tele

    def _telemetry(self, n, ok, error, result, usage, last_input):
        pct = round((last_input or 0) * 100.0 / self.window, 1) if self.window else None
        # context_tokens: the absolute size the daemon's rotate_at_tokens / cold_wake_tokens compare (R4530)
        return {'ended': True, 'ok': ok, 'error': error, 'session': self.state['instance'], 'context_pct': pct,
                'context_tokens': last_input, 'tokens': usage.input + usage.output, 'cost_usd': round(usage.usd, 6),
                'plan_usage_pct': None, 'plan_usage_resets_t': None,
                'result': (result or '')[-RESULT_TAIL:] or None, 'turn': n}

    def _write_turn(self, n, tele, steps):
        _dump(os.path.join(self.dir, f'turn-{n}.json'), {**tele, 'steps': steps})

    # ---- tools ----
    def _run_tool(self, name, args):
        try:
            if name == 'end_turn':
                return 'ok'
            if name == 'bash':
                return self._bash(str(args.get('command', '')))
            if name == 'read_file':
                return self._read(str(args.get('path', '')))
            if name == 'write_file':
                return self._write(str(args.get('path', '')), str(args.get('text', '')))
            return f'error: unknown tool {name}'
        except Exception as e:
            return f'error: {type(e).__name__}: {e}'

    def _abspath(self, path):
        return path if os.path.isabs(path) else os.path.join(self.workdir, path)

    def _bash(self, command):
        if not command.strip():
            return 'error: empty command'
        env = editor_env(dict(os.environ), drop=SESSION_ENV)
        env.update({k: str(v) for k, v in self.env.items()})
        for k in self.drop_env:
            env.pop(k, None)
        try:
            p = subprocess.run(command, shell=True, cwd=self.workdir, env=env, capture_output=True,
                               timeout=self.tool_timeout, creationflags=0x08000000 if os.name == 'nt' else 0)
        except subprocess.TimeoutExpired:
            return f'error: command timed out after {self.tool_timeout:.0f}s'
        out = (p.stdout or b'').decode('utf-8', 'replace') + (p.stderr or b'').decode('utf-8', 'replace')
        out = out if len(out) <= self.max_tool_output else out[:self.max_tool_output] + '\n…(truncated)'
        return f'[exit {p.returncode}]\n{out}' if out.strip() else f'[exit {p.returncode}] (no output)'

    def _read(self, path):
        with open(self._abspath(path), encoding='utf-8', errors='replace') as fh:
            data = fh.read()
        return data if len(data) <= self.max_tool_output else data[:self.max_tool_output] + '\n…(truncated)'

    def _write(self, path, text):
        full = self._abspath(path)
        os.makedirs(os.path.dirname(os.path.abspath(full)), exist_ok=True)
        with open(full, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        return f'wrote {len(text)} chars to {path}'


class Vertex(Runtime):
    """brickyard Runtime over Vertex Gemini. Entry point of adapters/vertex/adapter.json."""
    name = 'vertex'
    label = 'Vertex-Gemini'          # in the setup step: "You are a headless <label> agent"
    stop_grace = 10.0                # stop(): seconds a worker process gets to end its turn before it is killed
    default_auth = 'vertex'          # this backend is the service account; the gemini one passes auth='api_key'
    secret_env = SECRET_ENV          # kept from the agent's bash tool

    def __init__(self, model=DEFAULT_MODEL, location='global', project=None, max_usd=25.0, max_steps=40,
                 tool_timeout=120.0, max_tool_output=12000, ledger=None, max_output=2048, client=None,
                 window=None, mode=None, **gemini_opts):
        if mode not in (None, 'process', 'thread'):
            raise RuntimeError_(f'mode {mode!r}: process or thread')
        self.model = model
        self.location = location
        self.project = project
        self.max_usd = float(max_usd)
        self.max_steps = int(max_steps)
        self.tool_timeout = float(tool_timeout)
        self.max_tool_output = int(max_tool_output)
        self.ledger = ledger
        self.max_output = int(max_output)
        self.gemini_opts = gemini_opts
        self.window = window or CONTEXT_WINDOWS.get(model, DEFAULT_CONTEXT_WINDOW)
        self._client = client            # injected (tests) or built lazily on the first turn
        self._budget = None
        self._threads = {}               # instance -> {'thread', 'stop', 'turn'}
        self._lock = threading.Lock()
        # process: every turn runs in its own worker process (`python runtime_vertex.py --run-turn <job>`), so a
        # turn outlives the daemon, a one-shot `tick` and the console that sent it. thread: in the caller's
        # process (an injected client can't cross a process boundary, so that is the mode for tests).
        self.mode = mode or ('thread' if client is not None else 'process')
        self.turns_survive_restart = self.mode == 'process'

    def worker_options(self, model=None):
        """The options that rebuild this runtime in a turn's worker process (`model`: the turn's, see model_for)."""
        model = model or self.model
        return dict(self.gemini_opts, model=model, location=self.location, project=self.project,
                    max_usd=self.max_usd, max_steps=self.max_steps, tool_timeout=self.tool_timeout,
                    max_tool_output=self.max_tool_output, ledger=self.ledger, max_output=self.max_output,
                    window=self.window if model == self.model else self.context_window(model))

    # ---- the model of a turn ----
    def known_models(self):
        """The models this runtime has prices for: the ones a task may pick (AB_MODEL)."""
        return set(_gemini_module().PRICES)

    def context_window(self, model):
        return CONTEXT_WINDOWS.get(model, DEFAULT_CONTEXT_WINDOW)

    def model_for(self, env):
        """The model of a turn: the one picked for the instance's item (AB_MODEL, set by the daemon) when this runtime
        prices it, else the configured one. Any other value (say, a model of another backend) is ignored."""
        m = (env or {}).get('AB_MODEL')
        if m and m != self.model and self.mode == 'process' and m in self.known_models():
            return m
        return self.model          # an injected client (thread mode) has its model fixed

    # ---- model client + budget (lazy: no Google libs / creds needed to import or list) ----
    def _ledger_path(self, env):
        if self.ledger:
            return self.ledger
        root = (env or {}).get('AB_RUNTIME_DIR') or os.path.join(os.getcwd(), '_runtime')
        return os.path.join(root, f'{self.name}_spend.jsonl')

    def _metered(self, env, tag):
        if self._budget is None:
            self._budget = Budget(self._ledger_path(env), self.max_usd)
        if self._client is None:
            self._client = self._build_client()
        return MeteredClient(self._client, self._budget, max_output=self.max_output, tag=tag)

    def _build_client(self):
        opts = dict(self.gemini_opts)
        opts.setdefault('auth', self.default_auth)   # a policy written before `auth` existed: still the service account
        c = _gemini_module().GeminiClient(model=self.model, location=self.location, max_output=self.max_output, **opts)
        if self.project and c.auth == 'vertex':      # override the service-account's project
            c.project = self.project
            host = 'aiplatform.googleapis.com' if self.location == 'global' else f'{self.location}-aiplatform.googleapis.com'
            c.url = (f'https://{host}/v1/projects/{self.project}/locations/{self.location}'
                     f'/publishers/google/models/{self.model}:generateContent')
        return c

    # ---- paths / env ----
    def _dir(self, inst, env):
        root = (env or {}).get('AB_RUNTIME_DIR') or os.path.join(os.getcwd(), '_runtime')
        return os.path.join(root, self.name, inst)

    def child_env(self, env):
        e = {k: str(v) for k, v in (env or {}).items()}
        src = os.path.join(REPO, 'src')
        if src not in (e.get('PYTHONPATH') or os.environ.get('PYTHONPATH') or '').split(os.pathsep):
            prev = e.get('PYTHONPATH') or os.environ.get('PYTHONPATH')
            e['PYTHONPATH'] = src + (os.pathsep + prev if prev else '')
        return e

    def _system(self, env):
        ab = self.tool_cmds()['ab']
        return BASE_SYSTEM.format(ab=ab)

    # ---- the interface ----
    def new_instance_id(self):
        return str(uuid.uuid4())

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return self._launch(instance_id, brief, workdir, env, limits)

    def send(self, handle, text, workdir, env, limits=None):
        inst = handle['instance']
        if self.alive(handle):
            raise RuntimeError_(f'{inst} is in a turn; one turn at a time')
        return self._launch(inst, text, workdir, env, limits, handle=handle)

    def _launch(self, inst, text, workdir, env, limits, handle=None):
        if self.mode == 'process':
            return self._launch_process(inst, text, workdir, env)
        d = self._dir(inst, env)
        os.makedirs(d, exist_ok=True)
        stop = threading.Event()
        agent = VertexAgent(d, self._metered(env, tag=inst), workdir, env=self.child_env(env),
                            max_steps=self.max_steps, tool_timeout=self.tool_timeout,
                            max_tool_output=self.max_tool_output, window=self.window, stop_event=stop,
                            drop_env=self.secret_env)
        n = self._next_turn(d)
        system = self._system(env)

        def run():
            try:
                agent.run_turn(text, system, n=n)
            finally:
                with self._lock:
                    st = self._threads.get(inst)
                    if st and st.get('turn') == n:
                        st['done'] = True

        t = threading.Thread(target=run, name=f'{self.name}-{inst}-{n}', daemon=True)
        with self._lock:
            self._threads[inst] = {'thread': t, 'stop': stop, 'turn': n, 'done': False}
        t.start()
        return {'instance': inst, 'session': inst, 'agent': self.name, 'pid': os.getpid(), 'turn': n, 'dir': d,
                'out': os.path.join(d, f'turn-{n}.json'),
                'cmd': f'{self.name} {self.model}: turn {n} of {inst} in {workdir}'}

    @staticmethod
    def _next_turn(d):
        """A turn number nothing in `d` has used: past the session's counter and every turn and job file. A turn
        that failed before its first step leaves a turn file but no session entry, a killed worker only its job
        file; reusing either number would let an old file end the new turn at once."""
        n = 0
        try:
            with open(os.path.join(d, 'session.json'), encoding='utf-8') as fh:
                n = int(json.load(fh).get('turn') or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        for name in os.listdir(d):
            m = TURN_FILE.fullmatch(name) or JOB_FILE.fullmatch(name)
            if m:
                n = max(n, int(m.group(1)))
        return n + 1

    @staticmethod
    def _tidy(d):
        """Remove what finished turns leave: the job file and an empty err file (one with output stays)."""
        for name in os.listdir(d):
            m = LEFTOVER.fullmatch(name)
            if not m or not os.path.exists(os.path.join(d, f'turn-{m.group(1)}.json')):
                continue
            p = os.path.join(d, name)
            try:
                if m.group(2) == 'job.json' or os.path.getsize(p) == 0:
                    os.remove(p)
            except OSError:
                pass                     # still open in a worker that is exiting: next time

    def _popen(self, argv, **kw):
        try:   # leave the caller's job object too, if it kills its members on close (as resident.py does)
            return subprocess.Popen(argv, **kw, **background_kw(breakaway=True))
        except OSError:
            return subprocess.Popen(argv, **kw, **background_kw())

    # ---- process mode ----
    def _launch_process(self, inst, text, workdir, env):
        if not os.path.isdir(workdir):
            raise RuntimeError_(f'working dir does not exist: {workdir}')
        d = self._dir(inst, env)
        os.makedirs(d, exist_ok=True)
        self._tidy(d)
        n = self._next_turn(d)
        model = self.model_for(env)
        job = os.path.join(d, f'turn-{n}.job.json')
        err = os.path.join(d, f'turn-{n}.err.txt')
        stop_file = os.path.join(d, 'stop')
        if os.path.exists(stop_file):
            os.remove(stop_file)
        with open(job, 'w', encoding='utf-8', newline='\n') as fh:
            json.dump({'module': os.path.abspath(inspect.getfile(type(self))), 'class': type(self).__name__,
                       'options': self.worker_options(model), 'instance': inst, 'turn': n, 'text': text,
                       'workdir': workdir, 'env': {k: str(v) for k, v in (env or {}).items()}}, fh, ensure_ascii=False)
        penv = editor_env(dict(os.environ), drop=SESSION_ENV)     # the worker keeps the credentials, see _bash
        penv.update(self.child_env(env))
        penv.setdefault('PYTHONIOENCODING', 'utf-8')
        with open(err, 'wb') as ferr:
            proc = self._popen([sys.executable, os.path.abspath(__file__), '--run-turn', job], cwd=workdir,
                               env=penv, stdin=subprocess.DEVNULL, stdout=ferr, stderr=ferr, close_fds=True)
        return {'instance': inst, 'session': inst, 'agent': self.name, 'pid': proc.pid, 'ctime': proc_ctime(proc.pid),
                'exe': proc_exe(proc.pid), 'turn': n, 'dir': d, 'out': os.path.join(d, f'turn-{n}.json'), 'err': err,
                'stop_file': stop_file, 'cmd': f'{self.name} {model}: turn {n} of {inst} in {workdir}'}

    def run_job(self, job):
        """In the worker process: run one turn of `job` (written by _launch_process); a stop file ends it."""
        inst, n = job['instance'], job['turn']
        d = self._dir(inst, job['env'])
        stop = threading.Event()
        stop_file = os.path.join(d, 'stop')

        def watch():
            while not stop.is_set():
                if os.path.exists(stop_file):
                    stop.set()
                    return
                time.sleep(0.5)
        threading.Thread(target=watch, daemon=True).start()
        try:
            agent = VertexAgent(d, self._metered(job['env'], tag=inst), job['workdir'], env=self.child_env(job['env']),
                                max_steps=self.max_steps, tool_timeout=self.tool_timeout,
                                max_tool_output=self.max_tool_output, window=self.window, stop_event=stop,
                                drop_env=self.secret_env)
            agent.run_turn(job['text'], self._system(job['env']), n=n)
        except Exception as e:      # e.g. no credentials: the turn file says why
            _dump(os.path.join(d, f'turn-{n}.json'),
                  {'ended': True, 'ok': False, 'error': f'{type(e).__name__}: {e}', 'turn': n, 'steps': []})
        finally:
            stop.set()

    def _process_ours(self, handle):
        return same_process(handle.get('pid'), handle.get('ctime'), handle.get('exe'), alive_fn=pid_alive)

    def alive(self, handle):
        if handle.get('stop_file') is not None:           # a turn in a worker process
            if handle.get('out') and os.path.exists(handle['out']):
                return False
            return bool(self._process_ours(handle))
        inst = handle.get('instance')
        with self._lock:
            st = self._threads.get(inst)
        if not st:
            return False                 # not ours (e.g. daemon restarted): treat as not running
        return st['thread'].is_alive() and not st.get('done')

    def stop(self, handle):
        if handle.get('stop_file') is not None:
            if not self.alive(handle):
                return
            with open(handle['stop_file'], 'w', encoding='utf-8') as fh:
                fh.write('stop\n')                           # the worker ends the turn after the current step
            end = time.time() + self.stop_grace
            while self.alive(handle) and time.time() < end:
                time.sleep(0.2)
            if self.alive(handle):
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(handle['pid']), '/T', '/F'], capture_output=True,
                                   creationflags=0x08000000)
                else:
                    import signal
                    try:
                        os.killpg(int(handle['pid']), signal.SIGTERM)
                    except OSError:
                        pass
            return
        inst = handle.get('instance')
        with self._lock:
            st = self._threads.get(inst)
        if st:
            st['stop'].set()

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
            return {'ended': True, 'ok': False, 'error': 'turn did not finish (no telemetry file)' + (f': {tail}' if tail else '')}
        data = None
        for i in range(20):          # Windows: opening while the writer's os.replace lands fails for a moment
            try:
                with open(out, encoding='utf-8', errors='replace') as fh:
                    data = json.load(fh)
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        if data is None:
            return {'ended': True, 'ok': False, 'error': f'telemetry unreadable: {out}'}
        err = handle.get('err')
        try:
            if err and os.path.getsize(err) == 0 and not self._process_ours(handle):
                os.remove(err)           # nothing in it; while the worker still exits, _tidy gets it later
        except OSError:
            pass
        return {k: data.get(k) for k in TELEMETRY_KEYS}

    def health(self, handle):
        return None                      # per-turn: no process is kept between turns

    # ---- dry runs / briefs ----
    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return (f'{self.name} {self.model_for(env)}: start {workload} as {instance_id} in {workdir} '
                f'(cap ${self.max_usd:.2f})')

    def describe_send(self, handle, text, workdir, env, limits=None):
        return f'{self.name} {self.model_for(env)}: continue {handle.get("instance")} ({" ".join(text.split())[:60]})'

    def tool_cmds(self):
        return {'ab': 'python -m brickyard', 'handoff': 'python -m brickyard.handoff',
                'rules': None, 'lint': 'python -m brickyard ab plan lint'}

    def setup_steps(self, workload, plan_dir, workdir):
        steps = [f'You are a headless {self.label} agent: no human is watching, so do the work with your tools and '
                 'report only through the board. Run board commands with bash, one command per call.']
        try:
            from brickyard import userprefs
            steps.append("The user's standing preferences (values from "
                         f"{userprefs.path().replace(os.sep, '/')} [user]): " + userprefs.prefs_text())
        except Exception:
            pass
        return steps

    # ---- optional: turn history for the console ----
    def turn_history(self, handle):
        d = handle.get('dir')
        if not d or not os.path.isdir(d):
            return None
        out = []
        for name in os.listdir(d):
            m = TURN_FILE.fullmatch(name)          # not the job files next to them
            if not m:
                continue
            try:
                with open(os.path.join(d, name), encoding='utf-8') as fh:
                    t = json.load(fh)
            except (OSError, ValueError):
                continue
            out.append({'n': int(m.group(1)), 'prompt': None, 'result': t.get('result'), 'ok': t.get('ok'),
                        'error': t.get('error'), 'cost_usd': t.get('cost_usd'), 'started_t': None, 'ended_t': None,
                        'ended': t.get('ended', True)})
        return sorted(out, key=lambda x: x['n'] or 0)

    def turn_steps(self, handle, n):
        d = handle.get('dir')
        if not d:
            return None
        try:
            with open(os.path.join(d, f'turn-{int(n)}.json'), encoding='utf-8') as fh:
                return json.load(fh).get('steps') or []
        except (OSError, ValueError):
            return None


def run_turn_job(path):
    """`python runtime_vertex.py --run-turn <job.json>`: rebuild the runtime the job names and run its turn."""
    with open(path, encoding='utf-8') as fh:
        job = json.load(fh)
    spec = importlib.util.spec_from_file_location('_ab_turn_' + os.path.splitext(os.path.basename(job['module']))[0],
                                                  job['module'])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    rt = getattr(mod, job['class'])(**dict(job['options'], mode='process'))
    rt.run_job(job)
    if os.path.exists(os.path.join(os.path.dirname(path), f'turn-{job["turn"]}.json')):
        try:
            os.remove(path)              # the brief and env are not needed once the turn file is there
        except OSError:
            pass


if __name__ == '__main__' and len(sys.argv) > 2 and sys.argv[1] == '--run-turn':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    run_turn_job(sys.argv[2])
