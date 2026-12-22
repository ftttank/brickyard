"""Agent Runtime Interface (spec §0b): how the core starts, drives and observes agent instances.

The core (the daemon) never knows which agent product runs an instance. An adapter implements
`Runtime` for one product; the daemon only calls these methods and reads the dicts they return.

Model: an *instance* is a resumable agent conversation. It does its work in *turns*: `start` runs
the first turn (the brief), `send` runs one more turn in the same conversation (a wake, a rotation
or a pause instruction). Between turns the instance spends nothing. A per-turn runtime holds no
process between turns; a *resident* runtime (`brickyard.resident`) keeps one long-lived agent
process per instance behind a small supervisor that listens on a localhost port.

    new_instance_id()                  -> str   the id the instance will carry everywhere (AB_INSTANCE)
    start(instance_id, workload, brief, workdir, env, name=None, limits=None) -> handle dict
    send(handle, text, workdir, env, limits=None)                             -> handle dict
    alive(handle)      -> bool   a turn is in flight right now
    stop(handle)       -> None   end the in-flight turn if any, and the instance's resident process if it
                                 has one; the conversation stays on disk
    health(handle)     -> None | {'ok': bool|None, 'process': bool, 'error': str|None, ...}
                                 optional: None = the runtime keeps no process between turns (per-turn);
                                 else whether the instance's resident process is up (`ok` None = can't tell
                                 right now) and whether any process of it still runs (`process`)
    telemetry(handle)  -> dict   about the last finished turn (see TELEMETRY_KEYS)
    describe_start(...) / describe_send(...) -> str   what start/send would run (dry runs)
    setup_steps(workload, plan_dir, workdir) -> [str]  product-specific steps put first in a brief
    tool_cmds()        -> {'ab': cmd, 'handoff': cmd, 'rules': path-or-None,
                           'lint': cmd-or-None (plan lint, run with the plan dir appended; R1351)}
    plan_archive_cmd() -> None | [str]   optional: the archiver reconcile runs on an over-budget plan dir (R727)
    plan_pointer_home() -> None | str   optional: where the plan pointers the setup steps arm live (R1169)
    memory_snapshot_root() -> None | str   optional: folder whose <project>/memory/** the daemon snapshots (R1172)
    extra_processes()  -> [{pid, ppid, exe, ctime}]   optional: processes the local OS process table can't
                          show (another host, a container); the console merges them into its table
    ask(prompt, system=None, model=None, timeout=120) -> None | {'ok', 'text', 'error', 'cost_usd', 'model'}
                          optional: one stateless model call without tools, waited for (built for the
                          router classifier R372, removed in R2837: no caller in the core now); model None = the adapter's small fast model. None = this
                          runtime can't.

A handle is a JSON-serialisable dict the adapter owns (process id, conversation id, log path, …);
the daemon stores it in its registry and passes it back. Keys the daemon reads: `pid` (display),
`session` (display), `cmd` (action log), and for resident runtimes `port`, `supervisor_pid`,
`child_pid` (copied into the registry record). Everything else is opaque. Before a start the daemon
records the placeholder `{'instance', 'runtime_dir'}`, so a runtime can find a launch it made even if
the daemon died before the handle came back.

`limits` may carry `max_usd` (spend cap for this turn); adapters that cannot enforce it ignore it.

Telemetry keys (all optional; None = unknown):
    ended        bool   the last turn has finished
    ok           bool   it finished without an error
    error        str    why not
    session      str    the product's conversation id (confirms the handle)
    context_pct  float  how full the context window was at the end of the turn (0..100; shown, not acted on)
    context_tokens int  the context's size in tokens at the end of the turn: the daemon rotates at policy
                        rotate_at_tokens (R299, R4530)
    tokens      int    tokens of the last turn
    cost_usd     float  cost of the last turn (USD; an estimate where the product only estimates)
    plan_usage_pct float  subscription plan usage reported by the product (0..100)
    plan_usage_resets_t float  epoch seconds when that usage window resets (the reading is void after it)
    plan_usage_windows dict  optional (R661): {window name: {pct, resets_t}} when the product reports several
                             limits (e.g. five_hour, seven_day = the whole account, a model-specific one)
    result       str    the final message of the turn (truncated)
"""
import importlib
import importlib.util
import os
import re
import sys

TELEMETRY_KEYS = ('ended', 'ok', 'error', 'session', 'context_pct', 'context_tokens', 'tokens', 'cost_usd',
                  'plan_usage_pct', 'plan_usage_resets_t', 'result')


class RuntimeError_(Exception):
    """An adapter could not do what was asked (bad config, launch failure)."""


class Runtime:
    name = 'abstract'
    # R281: True when a turn in flight lives outside the daemon / console process (it neither owns its pipes nor
    # its process tree) and the daemon finds it again after a restart; then an automatic restart need not wait for
    # running turns (daemon/autorestart.py). Off by default: a runtime has to know this about itself.
    turns_survive_restart = False
    # R14207: True when the pids in its handles are real processes of this machine the daemon may wait on for their
    # exit (daemon/procwatch.py). Off by default: a fake runtime's made-up pids could be anyone's.
    watch_processes = False

    def new_instance_id(self):
        import uuid
        return str(uuid.uuid4())

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        raise NotImplementedError

    def start_ready(self):
        """R18795: would a start find its executable now? True / False; None = this runtime cannot tell. The daemon
        asks while a workload's starts are paused for a missing executable (core_starts.starts_paused)."""
        return None

    def send(self, handle, text, workdir, env, limits=None):
        raise NotImplementedError

    def alive(self, handle):
        raise NotImplementedError

    def stop(self, handle):
        raise NotImplementedError

    def telemetry(self, handle):
        return {}

    def health(self, handle):
        return None

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return f'{self.name}: start {workload} as {instance_id} in {workdir}'

    def describe_send(self, handle, text, workdir, env, limits=None):
        return f'{self.name}: send one turn to {handle.get("instance")}'

    def setup_steps(self, workload, plan_dir, workdir):
        return []

    def tool_cmds(self):
        return {'ab': 'python -m brickyard', 'handoff': 'python -m brickyard.handoff',
                'rules': None, 'lint': None}

    def extra_processes(self):
        return []

    def plan_archive_cmd(self):
        """Optional (R727): argv that archives a plan dir's old history (`{plan_dir}` is filled in, else the dir is
        appended); reconcile runs it when progress.md / task_plan.md is over budget. None = no archiver."""
        return None

    def plan_pointer_home(self):
        """Optional (R1169): the product config dir holding `pln_registry/` and `scripts/pln_session_chain.py`
        (planning-with-files pointers the setup steps arm); the daemon clears an ending instance's pointers
        there. None = this runtime arms none."""
        return None

    def memory_snapshot_root(self):
        """Optional (R1172): folder whose `<project>/memory/**` the daemon snapshots into a local git repo there
        (brickyard.memsnap). None = this product keeps no such memory."""
        return None

    def ask(self, prompt, system=None, model=None, timeout=120.0):
        """One stateless model call, no tools, no conversation kept -> {'ok', 'text', 'error', 'cost_usd'};
        None = this runtime has no such call."""
        return None

    # ---- optional: turn history for the console (None = this runtime keeps none) ----
    def turn_history(self, handle):
        """-> [{n, prompt, result, ok, error, cost_usd, started_t, ended_t, ended}] oldest first, or None.
        Read from what the runtime saved; works for stopped instances too. No step detail (see turn_steps)."""
        return None

    def turn_steps(self, handle, n):
        """-> [{kind: 'text' | 'tool' | 'tool_result' | 'note', text, tool?}] for turn n, or None. What the
        agent said and did during the turn, already cut short (the console shows it as is)."""
        return None

    def turn_audit(self, handle, n):
        """-> brickyard.turnaudit.audit() of turn n (tool errors, permission denials, pytest runs), or None
        when this runtime can't read its turns' tool calls."""
        return None

    def last_output_t(self, handle):
        """-> epoch seconds of the newest output of the instance's current turn, or None (R652: tells a slow
        instance from a stuck one)."""
        return None

    def output_path(self, handle):
        """-> path of the file the instance's current turn output is appended to, or None."""
        return None

    def last_tool(self, handle):
        """R11071: -> {tool, text, pending, t} of the current turn's newest tool call (pending: no result yet, and
        then the newest such call; t: the newest output, = when a pending call started), or None (no call yet, or
        this runtime can't tell). The console's overview names an instance's step (tests, ab done …) from it."""
        return None


def clip(s, n=600):
    s = str(s if s is not None else '')
    return s if len(s) <= n else s[:n - 1] + '\u2026'


# R1540 (from PR #1): variables a daemon inherits when it was started from VS Code (a terminal there, an extension or
# an agent session in the editor): the editor's IPC handles and git helpers, which stop working once that window
# closes, ELECTRON_RUN_AS_NODE from the extension host, and TERM_PROGRAM=vscode, which makes some CLIs look for the
# editor to connect to. A background process must not reach into the user's editor. A GIT_ASKPASS / GIT_EDITOR the
# user set stays.
EDITOR_ENV = ('ELECTRON_RUN_AS_NODE', 'ENABLE_IDE_INTEGRATION')
EDITOR_ENV_PREFIXES = ('VSCODE_',)
_EDITOR_GIT_HELPER = re.compile(r'[\\/]extensions[\\/]git[\\/]', re.I)


def editor_env(env, drop=(), drop_prefixes=()):
    """A copy of `env` without the editor variables above and without the names in `drop` / prefixes in
    `drop_prefixes` (an adapter's own session variables). The editor's git commit-message helper becomes
    GIT_EDITOR=true (removing it would let git fall back to an editor that waits for a user)."""
    from_editor = (env.get('TERM_PROGRAM') or '').lower() == 'vscode'
    prefixes = EDITOR_ENV_PREFIXES + tuple(drop_prefixes)
    out = {}
    for k, v in env.items():
        if k in drop or k in EDITOR_ENV or k.startswith(prefixes):
            continue
        if k == 'GIT_ASKPASS' and _EDITOR_GIT_HELPER.search(v or ''):
            continue
        if k == 'GIT_EDITOR' and _EDITOR_GIT_HELPER.search(v or ''):
            v = 'true'
        if from_editor and k in ('TERM_PROGRAM', 'TERM_PROGRAM_VERSION'):
            continue
        out[k] = v
    return out


class FakeRuntime(Runtime):
    """Scripted runtime for tests: no processes, no tokens. Deterministic ids `fake-1`, `fake-2`, …

    Every start/send opens a turn that stays in flight until `finish(instance, …)` is called
    (or immediately, with `auto_finish=True`). `on_turn(rt, instance, kind, text)` runs when a turn
    opens: tests use it to play the agent (write a hand-off, claim an item). All calls are kept in
    `calls` for assertions.
    """
    name = 'fake'

    def __init__(self, auto_finish=False, on_turn=None, telemetry_defaults=None, ask_reply=None):
        self.auto_finish = auto_finish
        self.on_turn = on_turn
        self.ask_reply = ask_reply   # ask(): str = the model's text, callable(prompt) -> str, None = unsupported
        self.n = 0
        self.calls = []
        self.turns = {}          # instance -> {'running': bool, 'n': int, 'tele': {...}}
        self.history = {}        # instance -> [{n, prompt, result, ..., steps}] (what turn_history() reports)
        self.defaults = dict(telemetry_defaults or {})

    def new_instance_id(self):
        self.n += 1
        return f'fake-{self.n}'

    def _open(self, inst, kind, text):
        t = self.turns.setdefault(inst, {'running': False, 'n': 0, 'tele': {}})
        t['running'] = True
        t['n'] += 1
        t['tele'] = {}
        self.history.setdefault(inst, []).append({'n': t['n'], 'prompt': text, 'result': None, 'ok': None,
                                                  'error': None, 'cost_usd': None, 'started_t': None,
                                                  'ended_t': None, 'ended': False, 'steps': []})
        if self.on_turn:
            self.on_turn(self, inst, kind, text)
        if self.auto_finish and self.turns[inst]['running']:
            self.finish(inst)

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        self.calls.append({'op': 'start', 'instance': instance_id, 'workload': workload, 'brief': brief,
                           'workdir': workdir, 'env': dict(env), 'name': name, 'limits': limits})
        self._open(instance_id, 'start', brief)
        return {'instance': instance_id, 'session': f'sess-{instance_id}', 'pid': 1000 + self.n,
                'cmd': self.describe_start(instance_id, workload, brief, workdir, env, name, limits)}

    def send(self, handle, text, workdir, env, limits=None):
        inst = handle['instance']
        self.calls.append({'op': 'send', 'instance': inst, 'text': text, 'workdir': workdir, 'env': dict(env),
                           'limits': limits})
        self._open(inst, 'send', text)
        return dict(handle, cmd=self.describe_send(handle, text, workdir, env, limits))

    def finish(self, inst, **tele):
        """End the in-flight turn of `inst` with this telemetry (merged over the defaults)."""
        t = self.turns[inst]
        t['running'] = False
        steps = tele.pop('steps', [])
        tool_events = tele.pop('tool_events', None)
        t['tele'] = dict(self.defaults, ended=True, ok=True, session=f'sess-{inst}', **tele)
        h = (self.history.get(inst) or [None])[-1]
        if h is not None:
            h.update(ended=True, ok=t['tele'].get('ok'), error=t['tele'].get('error'), result=t['tele'].get('result'),
                     cost_usd=t['tele'].get('cost_usd'), steps=list(steps))
            if tool_events is not None:
                h['tool_events'] = list(tool_events)

    def alive(self, handle):
        return self.turns.get(handle['instance'], {}).get('running', False)

    def stop(self, handle):
        self.calls.append({'op': 'stop', 'instance': handle['instance']})
        t = self.turns.get(handle['instance'])
        if t and t['running']:
            t['running'] = False
            t['tele'] = dict(ended=True, ok=False, error='stopped')

    def telemetry(self, handle):
        return dict(self.turns.get(handle['instance'], {}).get('tele') or {})

    def ask(self, prompt, system=None, model=None, timeout=120.0):
        if self.ask_reply is None:
            return None
        self.calls.append({'op': 'ask', 'prompt': prompt, 'system': system, 'model': model})
        text = self.ask_reply(prompt) if callable(self.ask_reply) else self.ask_reply
        return {'ok': True, 'text': text, 'error': None, 'cost_usd': 0.0, 'model': model or 'fake-small'}

    def turn_history(self, handle):
        return [{k: v for k, v in h.items() if k != 'steps'} for h in self.history.get(handle['instance'], [])]

    def turn_steps(self, handle, n):
        h = next((x for x in self.history.get(handle['instance'], []) if x['n'] == int(n)), None)
        return None if h is None else list(h['steps'])

    def turn_audit(self, handle, n):
        h = next((x for x in self.history.get(handle['instance'], []) if x['n'] == int(n)), None)
        if h is None or 'tool_events' not in h:
            return None
        from .turnaudit import audit
        return audit(h['tool_events'])

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return f'fake start {instance_id} workload={workload} workdir={workdir} name={name}'

    def describe_send(self, handle, text, workdir, env, limits=None):
        return f'fake send {handle["instance"]}: {" ".join(text.split())[:60]}'

    def setup_steps(self, workload, plan_dir, workdir):
        return []

    def started(self):
        return [c for c in self.calls if c['op'] == 'start']

    def sent(self, inst=None):
        return [c for c in self.calls if c['op'] == 'send' and (inst is None or c['instance'] == inst)]


def load_runtime(spec, options=None, base_dir=None):
    """'fake' | 'pkg.module:Class' | 'path/to/file.py:Class' -> Runtime instance (Class(**options))."""
    options = dict(options or {})
    if not spec or spec == 'fake':
        return FakeRuntime(**options)
    return load_object(spec, options, base_dir, what='runtime')


def load_object(spec, options=None, base_dir=None, what='object'):
    """'pkg.module:Name' | 'path/to/file.py:Name' -> Name(**options) (a class or a factory function)."""
    options = dict(options or {})
    if not spec or ':' not in spec.replace(':\\', '').replace(':/', ''):
        raise RuntimeError_(f'{what} {spec!r}: use module:Class or path/to/file.py:Class')
    target, _, cls = spec.rpartition(':')
    if target.endswith('.py'):
        path = target if os.path.isabs(target) else os.path.join(base_dir or os.getcwd(), target)
        if not os.path.isfile(path):
            raise RuntimeError_(f'{what} file not found: {path}')
        name = '_ab_runtime_' + os.path.splitext(os.path.basename(path))[0]
        mod = sys.modules.get(name)
        if mod is None:
            sp = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(sp)
            sys.modules[name] = mod
            sp.loader.exec_module(mod)
    else:
        mod = importlib.import_module(target)
    try:
        klass = getattr(mod, cls)
    except AttributeError:
        raise RuntimeError_(f'{what} {spec!r}: no class {cls}') from None
    return klass(**options)
