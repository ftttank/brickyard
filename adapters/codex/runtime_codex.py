"""Codex Runtime adapter (EXPERIMENTAL, ported from PR #1 in R1574; tested only against tests/fake_codex.py): OpenAI's
Codex CLI as a headless brickyard agent, one `codex exec` process per turn.

Permissions: approval_policy is always "never" and the default sandbox is workspace-write without network. The
options sandbox=danger-full-access, network=true, config (-c key=value) and extra_args go to codex as they are and
can widen what the agent may do (no sandbox, network, other approval settings): whoever writes the policy owns that.

    turn 1:   codex exec --json --sandbox <sandbox> --skip-git-repo-check -C <workdir> [--add-dir D]... [-m M]
                  [-p P] [extra args] -
    turn n:   codex exec [-p P] [extra args] resume --json --skip-git-repo-check -c sandbox_mode="<sandbox>"
                  -c sandbox_workspace_write.writable_roots=[D, ...] [-m M] <thread id> -
              (resume takes none of -p, --sandbox, -C, --add-dir and the other options of `exec` alone, so those
              go before `resume` or in as config overrides; it runs in the process's cwd = <workdir>)
Both also pass -c approval_policy="never" (nobody can answer a prompt) and the prompt on stdin (`-`); stdout is
the JSONL event stream, saved as <runtime>/codex/<instance>/turn-<n>.jsonl.

Events (codex-rs/exec/src/exec_events.rs, checked against the 0.171 binary): thread.started {thread_id},
turn.started, item.started / item.updated / item.completed {item}, turn.completed {usage: input_tokens,
cached_input_tokens, output_tokens, reasoning_output_tokens}, turn.failed {error.message}, error {message}.
Items: agent_message {text}, reasoning, command_execution {command, aggregated_output, exit_code, status},
file_change {changes: [{path, kind}]}, mcp_tool_call, web_search, todo_list, error.

The instance id is ours; Codex picks the conversation id (the thread id of turn 1), kept in the handle as
`session` and in <dir>/session.txt. `codex resume <session>` in the instance's workdir opens it interactively
(stop the instance first: one conversation, one process).

Telemetry: tokens = input + output of the turn. Codex reports a turn's usage summed over all its model calls,
which says nothing about how full the context is, and Codex compacts its context itself, so `context_pct` is
None and the daemon never rotates a Codex instance for context. `cost_usd` is None (a ChatGPT plan has no per-turn
price) unless the option `prices` = {input, cached_input, output} (USD per 1M tokens, for API-key use) is set.

Plan usage (R12787): `codex exec --json` reports no limits, but Codex's session log
(<CODEX_HOME>/sessions/YYYY/MM/DD/rollout-<time>-<thread>.jsonl) records each model call's token_count event with
rate_limits (primary = 5-hour, secondary = weekly window, used_percent and reset time); telemetry reads the newest
into plan_usage_pct / plan_usage_resets_t / plan_usage_windows, so the daemon schedules by Codex's own limit.

Home and environment: CODEX_HOME is the user's own ($CODEX_HOME / ~/.codex, R12962), so the user's AGENTS.md,
skills, hooks and MCP servers apply to agents as ~/.claude does to Claude instances; memories are off (NO_MEMORY).
Option codex_home='private' = brickyard's own ~/.config/brickyard/codex-home (R12787: separate config and session
logs, its own login, login_hint), or a folder. The child environment is an allow-list
(ENV_ALLOW, option env_allow), not the daemon's whole environment. A failed turn's error is classified
(error_kind: plan_limit, auth, certificate, network, model) and prefixed with a plain hint.

Options: exe ($AB_CODEX_EXE, `codex` on PATH, else the CLI inside the newest openai.chatgpt VS Code extension),
model, sandbox (workspace-write | read-only | danger-full-access), network (false: workspace-write without
network), add_dirs, config (["key=value", ...] passed as -c), profile, extra_args, prices, log_dir, python,
dry_run, codex_home, env_allow. Credentials: the CLI's own login into the Codex home (`codex login` with
CODEX_HOME set, stored in <home>/auth.json) or $CODEX_API_KEY.
"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))

from brickyard.procs import pid_alive, proc_ctime, proc_exe, same_process  # noqa: E402
from brickyard.runtime import Runtime, RuntimeError_, clip, editor_env  # noqa: E402
from brickyard.winproc import background_kw  # noqa: E402

# The credentials of the other backends (R1574; held here since R12838 removed the vertex adapter it came from).
OTHER_BACKEND_KEYS = ('AB_GEMINI_SA_FILE', 'AB_GEMINI_SECRETS', 'GEMINI_API_KEY', 'GOOGLE_API_KEY', 'DEEPSEEK_API_KEY')

SANDBOXES = ('read-only', 'workspace-write', 'danger-full-access')
RESULT_TAIL = 400
# Variables of a Codex or Claude Code session the daemon may have been started from (the editor's own go through
# brickyard.runtime.editor_env), and (R1574) the API keys of the other backends, which the shell commands Codex runs
# must not see. Applied after ENV_ALLOW too (an AB_ or CODEX_ name may match the allow-list).
DROP_ENV = ('CODEX_THREAD_ID', 'CODEX_SANDBOX', 'CODEX_SANDBOX_NETWORK_DISABLED',
            'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT',
            'AB_INSTANCE') + tuple(OTHER_BACKEND_KEYS)
# R12787: the child environment is an allow-list (everything else in the daemon's environment stays out, so a key
# of a backend added later cannot leak by default): what the OS, a shell, git, Python/Node and proxies/certificates
# need, Codex's own settings, and brickyard's AB_ variables. Names compare upper-case (Windows names are not
# case-sensitive). The option env_allow adds names (a trailing * = a prefix).
ENV_ALLOW = ('PATH', 'PATHEXT', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'OS', 'TEMP', 'TMP', 'TMPDIR',
             'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'USERNAME', 'USERDOMAIN', 'USER', 'LOGNAME',
             'COMPUTERNAME', 'HOSTNAME', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA', 'ALLUSERSPROFILE', 'PUBLIC',
             'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMW6432', 'COMMONPROGRAMFILES', 'COMMONPROGRAMFILES(X86)',
             'COMMONPROGRAMW6432', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER',
             'PSMODULEPATH', 'SHELL', 'TERM', 'LANG', 'LANGUAGE', 'TZ', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME',
             'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'DISPLAY', 'SSH_AUTH_SOCK', 'VIRTUAL_ENV', 'NVM_DIR',
             'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
             'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE', 'NODE_EXTRA_CA_CERTS', 'RUST_LOG',
             'CODEX_API_KEY', 'OPENAI_BASE_URL', 'CODEX_CA_CERTIFICATE')
ENV_ALLOW_PREFIXES = ('LC_', 'GIT_', 'PYTHON', 'CONDA', 'AB_', 'CODEX_')
# R12962: agents run in the user's own Codex home ($CODEX_HOME / ~/.codex) like Claude instances read ~/.claude:
# the user's AGENTS.md, skills, hooks and MCP servers apply; what brickyard passes (-c, flags, the brief, the
# project's AGENTS.md) wins over them. The option codex_home='private' keeps R12787's separate home below (own login).
PRIVATE_HOME = ('codex-home',)   # under brickyard.confdir (~/.config/brickyard/codex-home)
# R12962: Codex's memories stay off for agents (as Claude's auto memory, R1853): lessons go to the family knowledge/.
NO_MEMORY = ('-c', 'features.memories=false')
ROLLOUT_TAIL = 262144   # bytes of the session log read for the newest rate-limit reading
# R12787: what a failed turn's text says went wrong, first match wins (the raw text stays in the error)
ERROR_KINDS = (
    ('plan_limit', re.compile(r'usage limit|hit your [^.]{0,40}limit|rate.?limit|\b429\b|quota|insufficient_quota',
                              re.I)),
    ('auth', re.compile(r'\b401\b|unauthori[sz]ed|not logged in|not signed in|codex login|log ?in again|'
                        r'refresh token|token (?:is )?expired|invalid[_ ]api[_ ]key|authentication', re.I)),
    ('certificate', re.compile(r'certificate|UnknownIssuer|CERT_|self[- ]signed|tls handshake', re.I)),
    ('network', re.compile(r'error sending request|connection (?:refused|reset|closed)|dns error|failed to lookup|'
                           r'timed? ?out|stream disconnected|failed to connect|network is unreachable|'
                           r'os error 10060|os error 10061', re.I)),
    ('model', re.compile(r'model[^.]{0,60}(?:not found|does not exist|not supported|unsupported|not available)|'
                         r'unsupported model', re.I)),
)
ERROR_HINTS = {
    'plan_limit': 'Codex plan usage limit',
    'auth': 'Codex is not logged in for brickyard ({login})',
    'certificate': 'TLS certificate problem (a proxy that re-signs traffic: set SSL_CERT_FILE / CODEX_CA_CERTIFICATE)',
    'network': 'network error reaching the model',
    'model': 'the model option names a model this login cannot use',
}
# R1574: where VS Code keeps extensions: stable, Insiders, and the server side of a Remote / WSL / SSH window
# (the same roots as adapters/claude_code/runtime_claude.py EXTENSION_ROOTS)
EXTENSION_ROOTS = ('.vscode', '.vscode-insiders', '.vscode-server')
FINISH_TAIL = 8192   # bytes of the turn's event file alive() reads: the end event is the last line


def _posix(p):
    return os.path.abspath(p).replace(os.sep, '/')


def _version_key(path):
    m = re.search(r'openai\.chatgpt-(\d+(?:\.\d+)*)', path)
    return tuple(int(x) for x in m.group(1).split('.')) if m else (0,), os.path.getmtime(path)


def find_exe():
    """$AB_CODEX_EXE, `codex` on PATH, else the CLI bundled with the newest Codex extension for VS Code
    (`~/<root>/extensions/openai.chatgpt-<ver>-<platform>/bin/<platform>/codex[.exe]`, root in EXTENSION_ROOTS)."""
    env = os.environ.get('AB_CODEX_EXE')
    if env:
        return env
    import shutil
    w = shutil.which('codex')
    if w:
        return w
    name = 'codex.exe' if os.name == 'nt' else 'codex'
    home = os.path.expanduser('~')
    hits = [h for root in EXTENSION_ROOTS
            for h in glob.glob(os.path.join(home, root, 'extensions', 'openai.chatgpt-*', 'bin', '*', name))]
    return max(hits, key=_version_key) if hits else None


def toml_str(s):
    return json.dumps(str(s))   # a TOML basic string is a JSON string for these values


def classify_error(text):
    """R12787: the kind of a failed turn's error text (ERROR_KINDS), or None."""
    for kind, rx in ERROR_KINDS:
        if text and rx.search(text):
            return kind
    return None


def _window_name(minutes):
    if not isinstance(minutes, (int, float)):
        return 'window'
    if abs(minutes - 300) <= 5:
        return 'five_hour'
    if abs(minutes - 10080) <= 60:
        return 'seven_day'
    if abs(minutes - 43200) <= 1440:   # the free plan's only window (seen on CLI 0.175.0)
        return 'thirty_day'
    return f'{int(minutes)}_minutes'


def _iso_t(s):
    import datetime
    try:
        return datetime.datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def rate_limits_of(text):
    """R12787: the newest plan-usage reading in a Codex session log (rollout-*.jsonl): the last
    event_msg/token_count with rate_limits {primary, secondary: {used_percent, window_minutes, resets_at (epoch s)
    | resets_in_seconds (from the line's timestamp)}} -> {'pct', 'resets_t', 'windows': {name: {pct, resets_t}}}
    (pct = the fullest window), or None. `codex exec --json` itself reports no limits; the session log does."""
    last = None
    for line in text.splitlines():
        if '"rate_limits"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        p = o.get('payload') if isinstance(o.get('payload'), dict) else o
        if isinstance(p.get('rate_limits'), dict):
            last = (p['rate_limits'], _iso_t(o['timestamp']) if o.get('timestamp') else None)
    if not last:
        return None
    rl, t0 = last
    wins, pct, resets = {}, None, None
    for key in ('primary', 'secondary'):
        w = rl.get(key)
        if not isinstance(w, dict) or not isinstance(w.get('used_percent'), (int, float)):
            continue
        r = w.get('resets_at')
        if not isinstance(r, (int, float)):
            s = w.get('resets_in_seconds')
            r = t0 + s if isinstance(s, (int, float)) and t0 else None
        u = float(w['used_percent'])
        wins[_window_name(w.get('window_minutes'))] = {'pct': u, 'resets_t': float(r) if r else None}
        if pct is None or u > pct:
            pct, resets = u, (float(r) if r else None)
    if pct is not None and (rl.get('rate_limit_reached_type') or rl.get('spend_control_reached')):
        pct = max(pct, 100.0)   # Codex says a limit is reached: the daemon pauses at >= 100
    return {'pct': pct, 'resets_t': resets, 'windows': wins} if pct is not None else None


def parse_events(text):
    """JSONL of one turn -> telemetry dict + 'thread_id' + 'steps' (what the console's attach pane shows)."""
    tele = {'ended': False, 'ok': None, 'error': None, 'session': None, 'context_pct': None, 'tokens': None,
            'cost_usd': None, 'plan_usage_pct': None, 'plan_usage_resets_t': None, 'result': None}
    usage, steps, last_msg, errors = None, [], None, []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        typ = e.get('type')
        if typ == 'thread.started':
            tele['session'] = e.get('thread_id')
        elif typ == 'turn.completed':          # Codex's own verdict: an earlier `error` was a retry it got past
            usage = e.get('usage') or {}
            tele.update(ended=True, ok=True, error=None)
        elif typ == 'turn.failed':
            tele.update(ended=True, ok=False, error=((e.get('error') or {}).get('message')
                                                     or '; '.join(errors)[-500:] or 'turn failed'))
        elif typ == 'error':                   # also sent for stream retries ("Reconnecting... 1/5")
            errors.append(e.get('message') or 'error')
            steps.append({'kind': 'note', 'text': clip(e.get('message') or 'error', 300)})
        elif typ == 'item.completed':
            it = e.get('item') or {}
            kind = it.get('type')
            if kind == 'agent_message':
                last_msg = it.get('text') or last_msg
                steps.append({'kind': 'text', 'text': clip(it.get('text'), 1200)})
            elif kind == 'command_execution':
                steps.append({'kind': 'tool', 'tool': 'shell', 'text': clip(it.get('command'), 300)})
                steps.append({'kind': 'tool_result', 'text': clip(f'[exit {it.get("exit_code")}] '
                                                                   f'{it.get("aggregated_output") or ""}', 300)})
            elif kind == 'file_change':
                ch = ', '.join(f'{c.get("kind")} {c.get("path")}' for c in it.get('changes') or [])
                steps.append({'kind': 'tool', 'tool': 'file_change', 'text': clip(ch, 300)})
            elif kind == 'mcp_tool_call':
                steps.append({'kind': 'tool', 'tool': f'{it.get("server")}.{it.get("tool")}',
                              'text': clip(json.dumps(it.get('arguments'), ensure_ascii=False), 300)})
            elif kind == 'error':
                steps.append({'kind': 'note', 'text': clip(it.get('message'), 300)})
    if errors and not tele['ended']:           # no end event: the errors are the likeliest reason
        tele['error'] = '; '.join(errors)[-500:]
    if usage is not None:
        tele['tokens'] = int(usage.get('input_tokens') or 0) + int(usage.get('output_tokens') or 0)
        tele['usage'] = usage
    tele['result'] = (last_msg or '')[-RESULT_TAIL:] or None
    tele['steps'] = steps
    return tele


class CodexRuntime(Runtime):
    """brickyard Runtime over the Codex CLI. Entry point of adapters/codex/adapter.json."""
    name = 'codex'

    def __init__(self, exe=None, model=None, sandbox='workspace-write', network=False, add_dirs=(), config=(),
                 profile=None, extra_args=(), prices=None, log_dir=None, python='python', dry_run=False,
                 codex_home=None, env_allow=()):
        if sandbox not in SANDBOXES:
            raise RuntimeError_(f'sandbox {sandbox!r} not one of {", ".join(SANDBOXES)}')
        exe = exe or find_exe() or ('codex' if dry_run else None)
        if not exe:
            raise RuntimeError_('codex CLI not found: install it (npm i -g @openai/codex), install the Codex '
                                'extension for VS Code, or set AB_CODEX_EXE / the runtime option exe')
        self.exe = list(exe) if isinstance(exe, (list, tuple)) else [exe]
        self.model, self.sandbox, self.network, self.profile = model, sandbox, bool(network), profile
        self.add_dirs = list(add_dirs)
        self.config = list(config)
        self.extra_args = list(extra_args)
        self.prices = dict(prices) if prices else None
        self.log_dir, self.python, self.dry_run = log_dir, python, dry_run
        self.codex_home = codex_home          # None/'user' = $CODEX_HOME / ~/.codex, 'private' = brickyard's own
        self.env_allow = [str(x).upper() for x in env_allow]

    # ---------- the Codex home (config, login, session logs) ----------
    def home(self):
        """The CODEX_HOME the agents run with: R12962 default (or 'user') = the user's own ($CODEX_HOME, else
        ~/.codex); 'private' = brickyard's own under ~/.config/brickyard (R12787); any other value = that folder."""
        if self.codex_home in (None, '', 'user'):
            return os.environ.get('CODEX_HOME') or os.path.join(os.path.expanduser('~'), '.codex')
        if self.codex_home == 'private':
            from brickyard import confdir
            return confdir.config_path(*PRIVATE_HOME)
        return os.path.abspath(os.path.expanduser(self.codex_home))

    def login_hint(self):
        """The command that logs the CLI in for the agents (into home())."""
        exe = self.exe[-1] if self.exe else 'codex'
        if self.codex_home in (None, '', 'user'):
            return f'run: {exe} login (Codex home {self.home()})'
        if os.name == 'nt':
            return f"run in PowerShell: $env:CODEX_HOME='{self.home()}'; & '{exe}' login"
        return f'run: CODEX_HOME={shlex.quote(self.home())} {shlex.quote(exe)} login'

    def plan_usage(self, session):
        """R12787: the newest rate-limit reading of the thread's session log
        (<home>/sessions/YYYY/MM/DD/rollout-<time>-<thread>.jsonl), or None."""
        if not session:
            return None
        hits = glob.glob(os.path.join(glob.escape(self.home()), 'sessions', '*', '*', '*', f'rollout-*{glob.escape(session)}.jsonl'))
        if not hits:
            return None
        try:
            with open(max(hits, key=os.path.getmtime), 'rb') as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - ROLLOUT_TAIL))
                return rate_limits_of(fh.read().decode('utf-8', 'replace'))
        except OSError:
            return None

    # ---------- commands the agent runs ----------
    def tool_cmds(self):
        return {'ab': f'{self.python} -m brickyard', 'handoff': f'{self.python} -m brickyard.handoff',
                'rules': None,
                'lint': f'{self.python} -m brickyard ab plan lint'}

    def setup_steps(self, workload, plan_dir, workdir):
        steps = ['You are a headless Codex agent: no human is watching and nobody can approve a command, so do '
                 'the work with your tools and report only through the board. Run each board command as its own '
                 'shell command.']
        try:
            from brickyard import userprefs
            steps.append("The user's standing preferences (values from "
                         f"{userprefs.path().replace(os.sep, '/')} [user]): " + userprefs.prefs_text())
        except Exception:
            pass
        return steps

    # ---------- command building ----------
    def _dirs(self, workdir, env):
        out = []
        wd = os.path.normcase(os.path.abspath(workdir))
        for d in list(self.add_dirs) + [env.get('AB_FAMILY_DIR'), env.get('AB_PLAN_DIR'), env.get('AB_WORKTREE'),
                                        env.get('AB_WORKTREE_REPO')]:
            if not d:
                continue
            nd = os.path.normcase(os.path.abspath(d))
            if nd == wd or nd.startswith(wd + os.sep):
                continue
            if _posix(d) not in out:
                out.append(_posix(d))
        return out

    def _common(self):
        args = ['-c', 'approval_policy="never"', *NO_MEMORY]
        if self.sandbox == 'workspace-write':
            args += ['-c', f'sandbox_workspace_write.network_access={"true" if self.network else "false"}']
        if self.model:
            args += ['-m', self.model]
        for kv in self.config:
            args += ['-c', kv]
        return args

    def _exec_only(self):
        """Options of `codex exec` itself, which `exec resume` rejects after it: they go before the subcommand."""
        return (['-p', self.profile] if self.profile else []) + self.extra_args

    def build_args(self, workdir, env, session=None):
        dirs = self._dirs(workdir, env)
        if session is None:
            args = self.exe + ['exec', '--json', '--sandbox', self.sandbox, '--skip-git-repo-check',
                               '-C', _posix(workdir)]
            for d in dirs:
                args += ['--add-dir', d]
            return args + self._common() + self._exec_only() + ['-']
        args = self.exe + ['exec'] + self._exec_only() + ['resume', '--json', '--skip-git-repo-check',
                                                          '-c', f'sandbox_mode={toml_str(self.sandbox)}']
        if dirs and self.sandbox == 'workspace-write':
            args += ['-c', 'sandbox_workspace_write.writable_roots=[' + ', '.join(toml_str(d) for d in dirs) + ']']
        return args + self._common() + [session, '-']

    def _allowed(self, name):
        n = name.upper()
        if n in ENV_ALLOW or n.startswith(ENV_ALLOW_PREFIXES):
            return True
        return any(n == a or (a.endswith('*') and n.startswith(a[:-1])) for a in self.env_allow)

    def child_env(self, env):
        """R12787: only ENV_ALLOW (+ the option env_allow) of the daemon's environment, minus DROP_ENV and the
        editor's variables; then the daemon's per-instance `env` and CODEX_HOME = home()."""
        e = editor_env({k: v for k, v in os.environ.items() if self._allowed(k)}, drop=DROP_ENV)
        e.update({k: str(v) for k, v in (env or {}).items()})
        e['CODEX_HOME'] = self.home()
        src = os.path.join(REPO, 'src')
        pp = e.get('PYTHONPATH')
        if src not in (pp or '').split(os.pathsep):
            e['PYTHONPATH'] = src + (os.pathsep + pp if pp else '')
        e.setdefault('PYTHONIOENCODING', 'utf-8')
        return e

    def turn_paths(self, inst, n, env):
        root = self.log_dir or os.path.join((env or {}).get('AB_RUNTIME_DIR') or os.path.join(os.getcwd(), '_runtime'),
                                            'codex')
        d = os.path.join(root, inst)
        return {'dir': d, 'prompt': os.path.join(d, f'turn-{n}.prompt.md'), 'out': os.path.join(d, f'turn-{n}.jsonl'),
                'err': os.path.join(d, f'turn-{n}.err.txt')}

    def render(self, args, workdir, tp):
        cmd = ' '.join(shlex.quote(_posix(x) if i == 0 and os.path.isabs(str(x)) else str(x)) for i, x in enumerate(args))
        return (f'cd {shlex.quote(_posix(workdir))} && {cmd} < {shlex.quote(_posix(tp["prompt"]))} '
                f'> {shlex.quote(_posix(tp["out"]))} 2> {shlex.quote(_posix(tp["err"]))}')

    # ---------- the session id Codex chose ----------
    def session_of(self, handle):
        """The thread id of the instance's conversation: from the handle, session.txt, or the first turn's events."""
        if handle.get('session') and handle['session'] != handle.get('instance'):
            return handle['session']
        d = handle.get('dir')
        if not d:
            return None
        p = os.path.join(d, 'session.txt')
        try:
            with open(p, encoding='utf-8') as fh:
                sid = fh.read().strip()
            if sid:
                return sid
        except OSError:
            pass
        for name in sorted(glob.glob(os.path.join(d, 'turn-*.jsonl')), key=_turn_no):
            try:
                with open(name, encoding='utf-8', errors='replace') as fh:
                    sid = parse_events(fh.read()).get('session')
            except OSError:
                continue
            if sid:
                with open(p, 'w', encoding='utf-8') as fh:
                    fh.write(sid)
                return sid
        return None

    def _launch(self, inst, n, text, workdir, env, session):
        tp = self.turn_paths(inst, n, env)
        args = self.build_args(workdir, env, session)
        cmd = self.render(args, workdir, tp)
        handle = {'instance': inst, 'agent': 'codex', 'session': session or inst, 'turn': n, 'pid': None,
                  'cmd': cmd, 'workdir': _posix(workdir), **tp}
        if self.dry_run:
            print(cmd)
            return dict(handle, dry_run=True)
        if not os.path.isdir(workdir):
            raise RuntimeError_(f'working dir does not exist: {workdir}')
        os.makedirs(tp['dir'], exist_ok=True)
        os.makedirs(self.home(), exist_ok=True)   # the CLI refuses a CODEX_HOME that does not exist
        with open(tp['prompt'], 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        with open(tp['prompt'], 'rb') as fin, open(tp['out'], 'wb') as fout, open(tp['err'], 'wb') as ferr:
            kw = dict(cwd=workdir, env=self.child_env(env), stdin=fin, stdout=fout, stderr=ferr, close_fds=True)
            try:   # NEW_PROCESS_GROUP | NO_WINDOW, and out of the caller's job object if it allows (as resident.py)
                proc = subprocess.Popen(args, **kw, **background_kw(breakaway=True))
            except OSError:
                proc = subprocess.Popen(args, **kw, **background_kw())
        handle.update(pid=proc.pid, ctime=proc_ctime(proc.pid), exe=proc_exe(proc.pid))
        return handle

    # ---------- the interface ----------
    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return self._launch(instance_id, 1, brief, workdir, env, None)

    def send(self, handle, text, workdir, env, limits=None):
        if self.alive(handle):
            raise RuntimeError_(f'{handle["instance"]} is in a turn; one turn at a time')
        session = self.session_of(handle)
        if not session:
            raise RuntimeError_(f'{handle["instance"]}: no Codex thread id yet (turn 1 printed no thread.started)')
        return self._launch(handle['instance'], int(handle.get('turn') or 1) + 1, text, workdir, env, session)

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return self.render(self.build_args(workdir, env), workdir, self.turn_paths(instance_id, 1, env))

    def describe_send(self, handle, text, workdir, env, limits=None):
        n = int(handle.get('turn') or 1) + 1
        return self.render(self.build_args(workdir, env, self.session_of(handle) or '<thread id>'), workdir,
                           self.turn_paths(handle['instance'], n, env))

    def _ours(self, handle):
        return same_process(handle.get('pid'), handle.get('ctime'), handle.get('exe'), alive_fn=pid_alive)

    def _finished(self, handle):
        try:
            with open(handle.get('out') or '', 'rb') as fh:   # R1574: the tail only, not a long turn's whole log
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - FINISH_TAIL))
                data = fh.read()
        except OSError:
            return False
        return b'"turn.completed"' in data or b'"turn.failed"' in data

    def alive(self, handle):
        if not handle.get('pid') or self._finished(handle):
            return False
        return bool(self._ours(handle))

    def stop(self, handle):
        pid = handle.get('pid')
        if not pid or self._finished(handle) or not self._ours(handle):
            return
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, creationflags=0x08000000)
        else:
            import signal
            try:
                os.killpg(int(pid), signal.SIGTERM)
            except OSError:
                pass

    def health(self, handle):
        return None   # per turn: no process between turns

    def _cost(self, usage):
        if not self.prices or not usage:
            return None
        inp, cached = int(usage.get('input_tokens') or 0), int(usage.get('cached_input_tokens') or 0)
        out = int(usage.get('output_tokens') or 0)
        p = self.prices
        return round(((inp - cached) * float(p.get('input', 0)) + cached * float(p.get('cached_input', 0))
                      + out * float(p.get('output', 0))) / 1e6, 6)

    def telemetry(self, handle):
        out = handle.get('out')
        if not out:
            return {'ended': True, 'ok': False, 'error': 'no output recorded'} if handle.get('pid') else {}
        try:
            with open(out, encoding='utf-8', errors='replace') as fh:
                tele = parse_events(fh.read())
        except OSError:
            return {'ended': True, 'ok': False, 'error': f'output missing: {out}'}
        if tele.get('session') and handle.get('dir') and not os.path.isfile(os.path.join(handle['dir'], 'session.txt')):
            try:
                with open(os.path.join(handle['dir'], 'session.txt'), 'w', encoding='utf-8') as fh:
                    fh.write(tele['session'])
            except OSError:
                pass
        tele['session'] = tele.get('session') or self.session_of(handle)
        tele['cost_usd'] = self._cost(tele.pop('usage', None))
        tele.pop('steps', None)
        err = ''
        if not tele['ended'] or not tele['ok']:
            if not tele['ended'] and self.alive(handle):
                return {'ended': False, 'ok': None}
            try:
                with open(handle.get('err') or '', encoding='utf-8', errors='replace') as fh:
                    err = ' '.join(fh.read().split())[-300:]
            except OSError:
                pass
        if not tele['ended']:
            tele.update(ended=True, ok=False, error=tele.get('error') or ('codex exited without finishing the turn'
                                                                        + (f': {err}' if err else '')))
        pu = self.plan_usage(tele['session'])
        if pu:
            tele.update(plan_usage_pct=pu['pct'], plan_usage_resets_t=pu['resets_t'],
                        plan_usage_windows=pu['windows'] or None)
        if not tele['ok']:
            kind = classify_error(f'{tele.get("error") or ""} {err}')
            if kind:   # R12787: the kind first, in plain words, then Codex's own text
                tele['error_kind'] = kind
                tele['error'] = ERROR_HINTS[kind].format(login=self.login_hint()) + ': ' + (tele.get('error') or err)
        return tele

    # ---------- optional: turn history for the console ----------
    def turn_history(self, handle):
        d = handle.get('dir')
        if not d or not os.path.isdir(d):
            return None
        out = []
        for name in sorted(glob.glob(os.path.join(d, 'turn-*.jsonl')), key=_turn_no):
            n = _turn_no(name)
            try:
                with open(name, encoding='utf-8', errors='replace') as fh:
                    t = parse_events(fh.read())
                with open(os.path.join(d, f'turn-{n}.prompt.md'), encoding='utf-8', errors='replace') as fh:
                    prompt = fh.read()
            except OSError:
                continue
            out.append({'n': n, 'prompt': prompt, 'result': t.get('result'), 'ok': t.get('ok'), 'error': t.get('error'),
                        'cost_usd': self._cost(t.get('usage')), 'started_t': None, 'ended_t': None,
                        'ended': t.get('ended')})
        return out

    def turn_steps(self, handle, n):
        d = handle.get('dir')
        if not d:
            return None
        try:
            with open(os.path.join(d, f'turn-{int(n)}.jsonl'), encoding='utf-8', errors='replace') as fh:
                return parse_events(fh.read())['steps']
        except (OSError, ValueError):
            return None


def _turn_no(path):
    m = re.search(r'turn-(\d+)\.jsonl$', path)
    return int(m.group(1)) if m else 0


def Codex(**options):
    """The policy entry (adapters/codex/adapter.json)."""
    return CodexRuntime(**options)
