"""Claude Code runtime adapter: the Agent Runtime Interface (`brickyard.runtime.Runtime`) over the
headless `claude` CLI, in two modes (`ClaudeCode(mode=...)`, the policy entry point):

  resident (default)  ClaudeResidentRuntime: one long-lived `claude -p --input-format stream-json` process
                      per instance, owned by an brickyard.resident supervisor on 127.0.0.1:<port>; each
                      turn is one stdin line (`user_message`), parsed by `ClaudeProtocol`.
  per_turn            ClaudeRuntime: one turn = one `claude -p` process; the conversation persists on disk
                      between turns and is continued with `--resume <session id>`.

Headless flags used (from `claude --help`, 2.1.325):
  -p / --print                        non-interactive: run the prompt (read from stdin), print, exit
  --output-format stream-json         one JSON object per line; requires --verbose with -p
  --verbose
  --session-id <uuid>                 first turn: we choose the conversation id = the brickyard instance id
  --resume <uuid>                     later turns: continue that conversation (same id, no fork)
  --name <name>                       display name (`<family>/<workload>#n`) in the app's session list
  --permission-mode <mode>            acceptEdits | auto | bypassPermissions | manual | dontAsk | plan
  --permission-prompts none           -p: anything that would prompt is denied at once (nobody is there to answer)
  --allowedTools / --disallowedTools  permission rules, e.g. "Bash(git status *)"
  --add-dir <dir>                     extra directories the file tools may use
  --model <model> / --effort <level>  optional
  --max-budget-usd <amount>           per-process spend cap (-p only)
  --tools <a,b,…>                     the built-in tools available (R239; MCP tools are not affected)
  --strict-mcp-config                 only the servers of --mcp-config (R239)
  --disable-slash-commands            no skills / slash commands (R239)
  --input-format stream-json          resident: the process stays up and reads one JSON user message per line
The working directory is the process cwd. The prompt goes on stdin (no command-line length limit).

Output parsed (stream-json lines):
  {"type":"system","subtype":"init","session_id":…,"model":…}
  {"type":"assistant","message":{"model":…,"usage":{input_tokens, cache_read_input_tokens,
        cache_creation_input_tokens, output_tokens}},"parent_tool_use_id":null}   -> context % (last main-chain one)
  {"type":"rate_limit_event","rate_limit_info":{"status":…,"utilization":…,"resetsAt":…,"rateLimitType":…,
        "unifiedWindows":{"<window>":{"utilization":…,"resetsAt":…}}}}   -> plan usage (highest window of the
        newest event) and when that window resets
  {"type":"result","subtype":"success"|"error_…","is_error":…,"total_cost_usd":…,"usage":{…},
        "modelUsage":{"<model>":{"contextWindow":…}},"model_usage_since_last_result":{"<model>":{"costUSD":…}},
        "session_id":…,"result":"…"}
  total_cost_usd / modelUsage are running totals (across the turns of a streaming session, and carried over
  by --resume); per-turn cost = sum of model_usage_since_last_result costUSD, else the total's difference.
`--output-format json` (a single result object) is parsed too, without context %.

Default permissions (the trade-off is in docs/daemon.md): `acceptEdits` + `--permission-prompts none` +
allow rules for exactly the brickyard shim and the plan-arming script. Edits inside the working dir
(and --add-dir dirs) are accepted; reads work; every other tool call that would ask (any other shell
command, web access, edits elsewhere) is denied and the model is told so. Nothing is bypassed.

Dry run: `ClaudeRuntime(dry_run=True)` (or `--dry-run` on the CLI below) returns/prints the command
and launches nothing.

CLI (manual checks; never needed by the daemon):
  python runtime_claude.py which
  python runtime_claude.py [--dry-run] start --workload W --workdir D --brief-file F [--instance UUID] [--name N]
  python runtime_claude.py [--dry-run] send --instance UUID --workdir D --text T
  python runtime_claude.py parse <turn-output.jsonl>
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
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from brickyard.gitcmd import GIT_WRITE  # noqa: E402
from brickyard.procs import proc_ctime, proc_exe, same_process  # noqa: E402
from brickyard.prompttext import texts  # noqa: E402
from brickyard.runtime import Runtime, RuntimeError_, editor_env  # noqa: E402

TEXT = texts(__file__)
ABX = os.path.join(HERE, 'abx.py')
CONFIG = os.path.join(HERE, 'config.toml')
# R111 / R1305: there is no rules file. The start brief (briefs.py) is complete for headless instances, and
# rules_interactive.md (for interactive sessions) was deleted: nothing delivered it to a session.
# R1853: instances run with auto memory off, so the user's standing preferences that memory used to carry are put
# in every brief. R2006: their values come from the [user] section of ~/.config/brickyard/config.toml
# (brickyard.userprefs), one file for every family.
def prefs_step():
    from brickyard import userprefs
    return TEXT('preferences', prefs=userprefs.prefs_text())
# R1169: where pln_pointer_arm.sh writes pln_registry/<id>. Since R1422 instances no longer arm, but the daemon
# still clears what older instances (and interactive hand-off successors) armed.
PLN_HOME = os.path.join(os.path.expanduser('~'), '.claude')
# R1519: the plan lint (R1351) and archiver (R727) are core commands now (`ab plan lint|archive`, brickyard/plan.py),
# reached through the abx shim; nothing under ~/.claude is called for them.
# R9589: every hook of an instance goes through this one entry (plan_write_guard R1168, modify_guard R3580,
# action_rules_hook R574 + file_knowledge R3406, handoff_hook's checkpoint R4440); see instance_settings
HOOK_ENTRY = os.path.join(HERE, 'hook_entry.py')
from hook_entry import GUARD_TOOLS  # noqa: E402
# Inherited from a parent session if the daemon itself was launched from one; the child sets its own.
def quiet_git_bash(current=None):
    """Windows: the Git Bash to give Claude Code so its Bash tool never flashes a console window (board R96).
    Claude Code starts the shell without a console; Git's launcher `<Git>\bin\bash.exe` then gives its inner
    `usr\bin\bash.exe` a new, visible console on every call. Starting `usr\bin\bash.exe` directly needs none
    (measured 2026-11-18). -> that path, or None when no Git for Windows is found."""
    roots = []
    if current:
        c = os.path.normpath(current)
        if os.path.basename(os.path.dirname(os.path.dirname(c))).lower() == 'usr':
            return c if os.path.isfile(c) else None   # already the inner bash
        roots.append(os.path.dirname(os.path.dirname(c)))          # <Git>\bin\bash.exe -> <Git>
    import shutil
    g = shutil.which('git')
    if g:
        d = os.path.dirname(os.path.abspath(g))
        for _ in range(3):                                          # <Git>\cmd or <Git>\mingw64\bin
            roots.append(d)
            d = os.path.dirname(d)
    for v in ('ProgramFiles', 'ProgramW6432', 'LOCALAPPDATA'):
        if os.environ.get(v):
            roots.append(os.path.join(os.environ[v], 'Git'))
            roots.append(os.path.join(os.environ[v], 'Programs', 'Git'))
    for r in roots:
        p = os.path.join(r, 'usr', 'bin', 'bash.exe')
        if os.path.isfile(p):
            return p
    return None


DROP_ENV = ('CLAUDECODE', 'CLAUDE_CODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SSE_PORT')
PERMISSION_MODES = ('acceptEdits', 'auto', 'bypassPermissions', 'manual', 'default', 'dontAsk', 'plan')
# R239: the built-in tools a board instance gets (`--tools`; runtime option `tools`, null = all). What the
# brief uses, plus ToolSearch (MCP tools stay deferred behind it), Agent (instances do use it, and it is the
# only way to read a web page) and WebSearch (deferred: costs nothing until fetched).
INSTANCE_TOOLS = ('Bash', 'PowerShell', 'Read', 'Edit', 'Write', 'Grep', 'Glob', 'ToolSearch', 'TaskStop',
                  'Monitor', 'Agent', 'WebSearch')
# R6160 (user's pick in R6146): built-in sub-agents taken off every instance's Agent list; Explore and
# general-purpose stay
UNUSED_SUBAGENTS = ('Agent(statusline-setup)', 'Agent(Plan)')
RESULT_TAIL = 400


def write_rule(plan_dir=None):
    """The ways of calling tools that pass without an approval prompt (board R423: the user answered 11 repeated
    permission refusals with 'rewrite'). This is the full wording."""
    scratch = f'`{_posix(os.path.join(plan_dir, "_scratch"))}`' if plan_dir else TEXT('write-rule.scratch')
    return TEXT('write-rule', scratch=scratch)


def _posix(p):
    return os.path.abspath(p).replace(os.sep, '/')


def _rule_abs(p):
    """An absolute path in Claude Code permission-rule form: `//` + the path, a Windows drive as `/c/...`
    (Claude Code matches Windows paths in POSIX form: `C:\\Users` -> `/c/Users`)."""
    p = _posix(p)
    m = re.match(r'^([A-Za-z]):/(.*)$', p)
    if m:
        return f'//{m.group(1).lower()}/{m.group(2)}'.rstrip('/')
    return '/' + p.rstrip('/')


PLAN_GIT = ('status*', 'diff*', 'log*', 'add *', 'commit *')
REPO_GIT = ('status*', 'diff*', 'log*', 'show*', 'add *', 'commit *', 'branch --show-current', 'switch -c *')


def _knowledge_repos(env):
    """R11095-1: the knowledge repositories `<folder>/.brickyard` (brickyard.knowledge.knowledge_repo) of the
    instance's plan and family folders, no duplicates."""
    try:
        from brickyard import knowledge as kn
    except Exception:
        return []
    out = []
    for d in (env.get('AB_PLAN_DIR'), env.get('AB_FAMILY_DIR')):
        h = kn.knowledge_repo(d) if d else ''
        if h and h not in out:
            out.append(h)
    return out


def builtin_rules(env):
    """R730: the rules every board instance needs, from its env instead of each family's policy.json.
    -> (allowed, disallowed).
    - its plan repo (AB_PLAN_DIR): git status/diff/log/add/commit; Edit of its progress.md denied (the daemon's
      reconcile writes it, R710-2);
    - its family's daemon (AB_FAMILY_DIR): `python -m brickyard.daemon --family-dir <it> status [--json]`;
    - the repo its worktree came from (AB_WORKTREE_REPO): git status/diff/log/show/add/commit and
      `merge --ff-only <workload>/*` (its own branches only);
    - R4408 (user answer R4438=A): Edit (= every file-writing tool) of `knowledge/**` under its own plan folder
      and family folder only. Without an explicit allow, permission mode `auto` hands the write to its
      classifier, which at times refused it as 'Undermining Oversight' on a modify:no item (R4382) although the
      modify guard lets knowledge/ through; the guard hook still runs first."""
    allow, deny = [], []
    plan = env.get('AB_PLAN_DIR')
    if plan:
        p = _posix(plan)
        allow += [f'Bash(git -C {p} {t})' for t in PLAN_GIT]
        allow.append(f'Edit({_rule_abs(plan)}/knowledge/**)')
        tail = '/'.join(p.rstrip('/').split('/')[-2:])
        deny.append(f'Edit(**/{tail}/progress.md)')
    fam = env.get('AB_FAMILY_DIR')
    if fam:
        f = _posix(fam)
        allow.append(f'Edit({_rule_abs(fam)}/knowledge/**)')
        allow += [f'Bash(python -m brickyard.daemon --family-dir {f} status)',
                  f'Bash(python -m brickyard.daemon --family-dir {f} status --json)']
    for kh in _knowledge_repos(env):     # R11095-1: the knowledge repository: its git and Edit
        allow += [f'Bash(git -C {_posix(kh)} {t})' for t in PLAN_GIT + ('mv *', 'rm *')]
        allow.append(f'Edit({_rule_abs(kh)}/knowledge/**)')
    kh = env.get('AB_KNOWLEDGE_HOME')
    if kh:      # R11131-1: its card's knowledge worktree; `merge card/*` settles a knowledge conflict card,
        # `merge origin/*` a conflict with the cloud (user answer R20869=A)
        allow += [f'Bash(git -C {_posix(kh)} {t})' for t in PLAN_GIT + ('show*', 'mv *', 'rm *', 'merge card/*',
                                                                        'merge origin/*', 'merge --abort')]
        allow.append(f'Edit({_rule_abs(kh)}/knowledge/**)')
    repo = env.get('AB_WORKTREE_REPO')
    if repo:
        r = _posix(repo)
        allow += [f'Bash(git -C {r} {t})' for t in REPO_GIT]
        prefix = (env.get('AB_WORKTREE_BRANCH') or '').split('/')[0] or env.get('AB_WORKLOAD')
        if prefix:
            allow.append(f'Bash(git -C {r} merge --ff-only {prefix}/*)')
    out = []
    for t in allow:
        if t not in out:
            out.append(t)
    return out, deny


_GIT_RULE = re.compile(r'^Bash\(git -C (.+?) ([a-z][a-z-]*)\b')
GIT_READ = ('status', 'diff', 'log', 'show', 'branch')     # `branch --show-current`; -d/-D are denied globally
def _under(p, root):
    p, root = (os.path.normcase(os.path.abspath(x)) for x in (p, root))
    return p == root or p.startswith(root.rstrip('\\/') + os.sep)


def unauthorized_rules(allowed, env, repos=()):
    """R3580: `allowed` of an instance whose item is not authorized to modify what its family maintains, without the
    git rules that change a code repo (`repos` = the families' Code and Reference checkouts, + the instance's worktree
    and its repo). Kept: every non-git rule, read-only git, git in any other repo (R3905: Code blocklist only; output
    lives in its own repo), and all git in the plan / family folder (knowledge). What refuses such a git command is the
    hook, by the repo it acts on (modifyguard.git_refusal, R17510): no deny rule here, since Claude Code copies
    --disallowedTools into the instance's context under permission mode `auto`."""
    own = [d for d in (env.get('AB_PLAN_DIR'), env.get('AB_FAMILY_DIR')) if d] + _knowledge_repos(env)
    known = [r for r in list(repos) + [env.get('AB_WORKTREE'), env.get('AB_WORKTREE_REPO')] if r]

    def is_code(p):
        return any(_under(p, r) for r in known) and not any(_under(p, d) for d in own)

    out = []
    for t in allowed:
        m = _GIT_RULE.match(t) if isinstance(t, str) else None
        if not m or m.group(2) in GIT_READ or not is_code(m.group(1)):
            out.append(t)
    return out


def reference_rules(allowed, refs):
    """R4096 (user answer R4099=A): a Reference checkout is kept whole, as upstream has it, for every instance,
    authorized or not: `allowed` without git-write rules into one. Refused by the hook (see unauthorized_rules). Not
    refused: clone, fetch, pull (updating it) and deleting the whole folder."""
    def is_ref(p):
        return any(_under(p, r) for r in refs)

    out = []
    for t in allowed:
        m = _GIT_RULE.match(t) if isinstance(t, str) else None
        if not m or m.group(2) not in GIT_WRITE or not is_ref(m.group(1)):
            out.append(t)
    return out


def _q(p):
    """Quote a path for a shell command only when it needs it."""
    return f'"{p}"' if re.search(r'\s', p) else p


def _action_matcher(base, event, env):
    """R4033: the action-rules hook's matcher for `event` = `base` plus every other tool a hook skill of this
    instance's family names for that event (a family skill on WebSearch/WebFetch must reach the hook; the hook
    itself still decides by the skill's `trigger:` lines). A broken skill folder leaves `base` as it was."""
    tools = base.split('|')
    try:
        from brickyard import actionrules
        for _t, ev, names, _k, _a in actionrules.hook_triggers(actionrules.family_dir_of(env), scoped=True):
            if ev == event:
                tools += [n for n in names if n not in tools]
    except Exception:
        pass
    return '|'.join(tools)


def _version_key(v, p):
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r'[.\-]', v)), os.path.getmtime(p)


def find_exe():
    """$AB_CLAUDE_EXE, `claude` on PATH, the newest desktop-bundled CLI, else the CLI bundled with the newest
    Claude Code extension for VS Code (R1540, from PR #1: a machine with only the extension installed)."""
    env = os.environ.get('AB_CLAUDE_EXE')
    if env:
        return env
    import shutil
    w = shutil.which('claude')
    if w:
        return w
    base = os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local')
    hits = glob.glob(os.path.join(base, 'Claude-Data', 'claude_*', 'claude-code', '*', '*', 'claude.exe'))
    if hits:
        return max(hits, key=lambda p: _version_key(os.path.basename(os.path.dirname(os.path.dirname(p))), p))
    return vscode_extension_exe()


EXE_NOT_FOUND = ('claude executable not found: no `claude` on PATH, no desktop-bundled CLI, no VS Code extension '  # not-prompt: the user (start failed row, its request card) and the log
                 'CLI; set AB_CLAUDE_EXE or runtime option exe')


class ClaudeExeNotFound(RuntimeError_):
    """R18793: no claude executable anywhere find_exe looks: a retry finds none either until one is installed."""


def extension_binary(ext_dir, plat=None, arch=None, musl=None):
    """The CLI inside one Claude Code extension folder, looked up the way the extension does it:
    resources/native-binaries/<platform>-<arch>[-musl]/ (Node names: win32|darwin|linux, x64|arm64), on Windows
    arm64 also win32-x64, then resources/native-binary/. -> path or None."""
    import platform
    plat = plat or ('linux' if sys.platform.startswith('linux') else sys.platform)
    if arch is None:
        m = platform.machine().lower()
        arch = {'amd64': 'x64', 'x86_64': 'x64', 'aarch64': 'arm64'}.get(m, m)
    if musl is None:   # libc_ver() can come back empty on glibc too: musl only when it names no glibc and musl is there
        musl = plat == 'linux' and platform.libc_ver()[0] != 'glibc' and bool(glob.glob('/lib/ld-musl-*'))
    exe = 'claude.exe' if plat == 'win32' else 'claude'
    res = os.path.join(ext_dir, 'resources')
    tries = [os.path.join(res, 'native-binaries', f'{plat}-{arch}{"-musl" if musl else ""}', exe)]
    if plat == 'win32' and arch == 'arm64':
        tries.append(os.path.join(res, 'native-binaries', 'win32-x64', exe))
    tries.append(os.path.join(res, 'native-binary', exe))
    return next((p for p in tries if os.path.isfile(p)), None)


# where VS Code keeps extensions: stable, Insiders, and the server side of a Remote / WSL / SSH window
EXTENSION_ROOTS = ('.vscode', '.vscode-insiders', '.vscode-server')


def vscode_extension_exe(home=None, **kw):
    """The CLI of the newest Claude Code extension (`<home>/<root>/extensions/anthropic.claude-code-<ver>-<platform>/`
    for each of EXTENSION_ROOTS; version from the folder name, then the binary's mtime). -> path or None."""
    found = []
    for root in EXTENSION_ROOTS:
        pat = os.path.join(home or os.path.expanduser('~'), root, 'extensions', 'anthropic.claude-code-*')
        for d in glob.glob(pat):
            p = extension_binary(d, **kw)
            if p:
                m = re.match(r'anthropic\.claude-code-(\d+(?:\.\d+)*)', os.path.basename(d))
                found.append((_version_key(m.group(1) if m else '0', p), p))
    return max(found)[1] if found else None


# ---------------------------------------------------------------- output parsing
def window_for(model):
    from handoff_hook import window_for as wf   # same rule as the rotation hook (1M for 5.x and opus-4-7+)
    return wf(model)


def parse_output(text):
    """stream-json (or json) output of one `claude -p` run -> telemetry dict (brickyard.runtime keys)."""
    objs = []
    for line in (text or '').splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if isinstance(o, dict):
            objs.append(o)
    return telemetry_from_events(objs)


def _since_last(o):
    """`model_usage_since_last_result` (2.1.3xx): per-model usage and cost counted since the previous result
    -> (usd, tokens) or (None, None). The CLI documents it as the thing to *sum* over results; `total_cost_usd`
    and `modelUsage` are running totals (across turns in a streaming session, and carried over by --resume)."""
    mus = o.get('model_usage_since_last_result')
    if not isinstance(mus, dict) or not mus:
        return None, None
    usd = tok = 0.0
    for v in mus.values():
        if isinstance(v, dict):
            usd += float(v.get('costUSD') or 0)
            tok += sum(float(v.get(k) or 0) for k in ('inputTokens', 'outputTokens', 'cacheReadInputTokens',
                                                     'cacheCreationInputTokens'))
    return usd, int(tok)


# R1336: "There's an issue with the selected model (<name>). It may not exist or you may not have access to it."
# (CLI 2.1.330: the turn ends in ~1 s at no cost when the account's organisation has the model switched off)
_MODEL_REFUSED = re.compile(r'issue with the selected model', re.I)
# R4221: the CLI or the API turning down --effort for this model. The exact wording was not seen first-hand
# (no refusal on record yet): "effort" next to invalid / unsupported / not available / must be one of, in
# either order, within one sentence. The daemon then restarts the item on the default effort.
_EFFORT_REFUSED = re.compile(
    r'\beffort\b[^.\n]{0,80}\b(invalid|unsupported|not supported|not available|does not support|'
    r'doesn\'t support|must be one of|not allowed)|(invalid|unsupported|not supported|not available|'
    r'does not support|doesn\'t support)[^.\n]{0,80}\beffort\b', re.I)


def telemetry_from_events(objs, state=None):
    """Parsed stream-json objects of one turn -> telemetry. `state` (resident mode) persists across turns
    of one process: the model (system/init comes once) and the last running cost total."""
    st = state if state is not None else {}
    tele = {'ended': False, 'ok': None, 'error': None, 'session': st.get('session'), 'context_pct': None,
            'tokens': None, 'cost_usd': None, 'plan_usage_pct': None, 'plan_usage_resets_t': None, 'plan_usage_windows': None,
            'result': None, 'model': st.get('model')}
    ctx_used = None
    for o in objs:
        typ = o.get('type')
        if o.get('session_id'):
            tele['session'] = o['session_id']
        if typ == 'system' and o.get('subtype') == 'init':
            tele['model'] = o.get('model') or tele['model']
        elif typ == 'assistant' and not o.get('parent_tool_use_id'):
            msg = o.get('message') or {}
            u = msg.get('usage')
            if u:
                ctx_used = (u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0)
                            + u.get('cache_creation_input_tokens', 0))
                tele['model'] = msg.get('model') or tele['model']
        elif typ == 'rate_limit_event':
            # newest event wins (a turn can span a window reset). After a reset the CLI drops the top-level
            # utilization and reports it only per window, in unifiedWindows.<name>.utilization (board R142).
            info = o.get('rate_limit_info') or {}
            pct, resets = None, None
            wins = info.get('unifiedWindows')
            for w in [info] + (list(wins.values()) if isinstance(wins, dict) else []):
                if not isinstance(w, dict) or not isinstance(w.get('utilization'), (int, float)):
                    continue
                u = float(w['utilization'])
                u = u * 100.0 if u <= 1.0 else u
                if pct is None or u > pct:
                    pct, resets = u, w.get('resetsAt', info.get('resetsAt'))
            # R661: every window by its CLI name too (five_hour, seven_day = the whole account, and a
            # model-specific one), kept across the turn's events: one event often carries only one of them.
            kind = info.get('rateLimitType') if isinstance(info.get('rateLimitType'), str) else None
            named = dict(wins) if isinstance(wins, dict) else {}
            if kind and kind not in named:
                named[kind] = info
            for name, w in named.items():
                if not isinstance(w, dict):
                    continue
                u = w.get('utilization')
                u = None if not isinstance(u, (int, float)) else float(u) * 100.0 if u <= 1.0 else float(u)
                if name == kind and info.get('status') == 'rejected':
                    u = 100.0
                if u is None:
                    continue
                r = w.get('resetsAt', info.get('resetsAt'))
                if tele.get('plan_usage_windows') is None:
                    tele['plan_usage_windows'] = {}
                tele['plan_usage_windows'][str(name)] = {
                    'pct': u, 'resets_t': float(r) if isinstance(r, (int, float)) else None}
            if info.get('status') == 'rejected':
                pct, resets = 100.0, info.get('resetsAt')
            if pct is not None:
                tele['plan_usage_pct'] = pct
                tele['plan_usage_resets_t'] = float(resets) if isinstance(resets, (int, float)) else None
        elif typ == 'result':
            tele['ended'] = True
            tele['ok'] = not o.get('is_error') and o.get('subtype', 'success') == 'success'
            if not tele['ok']:
                tele['error'] = o.get('subtype') or 'error'
                if isinstance(o.get('result'), str) and o['result']:
                    tele['error'] += ': ' + ' '.join(o['result'].split())[:200]
                    if _MODEL_REFUSED.search(o['result']):
                        tele['model_unavailable'] = True   # R1336: the account may not use --model's model
                    elif _EFFORT_REFUSED.search(o['result']):
                        tele['effort_unavailable'] = True  # R4221: --effort's level is not taken here
            if isinstance(o.get('num_turns'), int):
                # R12547: a subagent's failure notice is a result too, 'success' with 0 turns: it ran nothing
                tele['num_turns'] = (tele.get('num_turns') or 0) + o['num_turns']
            usd, tok = _since_last(o)
            total = o.get('total_cost_usd')
            if usd is not None:                 # per-result figure: these add up
                tele['cost_usd'] = round((tele['cost_usd'] or 0.0) + usd, 6)
            elif total is not None and state is None:
                tele['cost_usd'] = float(total)   # one process, one result: its total
            elif total is not None:             # streaming session: the total runs across turns
                prev = st.get('last_total_cost_usd')
                usd = float(total) - prev if prev is not None and float(total) >= prev else float(total)
                tele['cost_usd'] = round((tele['cost_usd'] or 0.0) + usd, 6)
            if total is not None:
                st['last_total_cost_usd'] = float(total)
            u = o.get('usage') or {}
            if tok is not None:
                tele['tokens'] = tok
            elif u:
                tele['tokens'] = sum(int(u.get(k) or 0) for k in ('input_tokens', 'output_tokens',
                                                                 'cache_read_input_tokens',
                                                                 'cache_creation_input_tokens'))
            if isinstance(o.get('result'), str):
                tele['result'] = o['result'][-RESULT_TAIL:]
            mu = o.get('modelUsage') or {}
            win = None
            if tele['model'] and isinstance(mu.get(tele['model']), dict):
                win = mu[tele['model']].get('contextWindow')
            if not win and mu:
                win = max((v.get('contextWindow') or 0) for v in mu.values() if isinstance(v, dict)) or None
            tele['_window'] = win
            if o.get('permission_denials'):
                tele['permission_denials'] = len(o['permission_denials'])
    if ctx_used is not None:
        tele['context_tokens'] = ctx_used   # absolute size: the daemon's rotate_at_tokens (R299)
        win = tele.pop('_window', None) or st.get('window') or window_for(tele['model'])
        if state is not None and win:
            st['window'] = win
        tele['context_pct'] = round(ctx_used * 100.0 / win, 1) if win else None
    tele.pop('_window', None)
    if state is not None:
        st['model'] = tele['model'] or st.get('model')
        st['session'] = tele['session'] or st.get('session')
    return tele


# ---------------------------------------------------------------- process helpers
def _ours(handle):
    """The handle's turn process still runs and is the one we started (R1196: same rule as
    brickyard.procs.same_process; handles from before R1196 have no ctime/exe and fall back to the pid)."""
    return same_process(handle.get('pid'), handle.get('ctime'), handle.get('exe'), alive_fn=pid_alive)


def pid_alive(pid):
    if not pid:
        return False
    if os.name == 'nt':
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == 259                    # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _has_result(path):
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as fh:
            fh.seek(max(0, size - 256 * 1024))
            data = fh.read()
        return b'"type":"result"' in data or b'"type": "result"' in data
    except OSError:
        return False


# R12789: what the CLI could authenticate to Anthropic with; all removed when it runs on another vendor's endpoint
ANTHROPIC_CREDENTIALS = ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
                         'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY')
API_KEYS = ('base_url', 'key_env', 'key_file', 'label', 'env')


def check_api(api):
    """R12789: the `api` option = Claude Code on another vendor's Anthropic-compatible endpoint (DeepSeek
    documents exactly this: ANTHROPIC_BASE_URL + ANTHROPIC_AUTH_TOKEN). {base_url (required), key_env: the variable
    holding the key, key_file: else a file with it, label: for messages, env: more variables for the CLI (model
    names, ...)} -> the dict, or None when not set."""
    if not api:
        return None
    if not isinstance(api, dict) or not isinstance(api.get('base_url'), str) or not api['base_url'].strip():
        raise RuntimeError_('option api: a dict with a base_url string')
    bad = sorted(set(api) - set(API_KEYS))
    if bad:
        raise RuntimeError_(f'option api: unknown keys {", ".join(bad)} (known: {", ".join(API_KEYS)})')
    if api.get('env') is not None and not isinstance(api['env'], dict):
        raise RuntimeError_('option api.env: a dict of variable -> value')
    return dict(api)


class ClaudeRuntime(Runtime):
    name = 'claude-code'
    system_prompt_file = True   # R4334: build_args passes $AB_SYSTEM_PROMPT_FILE as --append-system-prompt-file
    action_rule_hooks = True    # R6275 (#3): instance_settings always installs action_rules_hook.py
    # R6750: its brief says to send independent calls in one message (start-parallel): without that line opus
    # instances fell from ~1.6 to ~1.4 calls per message although CC's own prompt says it (R6694)
    parallel_calls = True

    def __init__(self, exe=None, permission_mode='acceptEdits', permission_prompts='none', allowed_tools=None,
                 extra_allowed_tools=(), disallowed_tools=(), model=None, effort=None, add_dirs=(), extra_args=(),
                 output_format='stream-json', max_turn_usd=None, log_dir=None, dry_run=False, python='python',
                 mode='per_turn', max_process_usd=None, git_bash=None, ask_model='claude-haiku-5-5',
                 tools=INSTANCE_TOOLS, strict_mcp_config=True, slash_commands=False, api=None):
        if mode != 'per_turn':
            raise RuntimeError_(f'ClaudeRuntime is the per-turn runtime; for mode {mode!r} use ClaudeCode '
                                '(mode="resident" | "per_turn") or ClaudeResidentRuntime')
        if permission_mode not in PERMISSION_MODES:
            raise RuntimeError_(f'permission_mode {permission_mode!r} not one of {", ".join(PERMISSION_MODES)}')
        if output_format not in ('stream-json', 'json'):
            raise RuntimeError_('output_format is stream-json or json (the daemon parses one of them)')
        self.git_bash = git_bash   # None: pick usr\bin\bash.exe (quiet_git_bash); a path: use it; False: leave alone
        # R18793: a path given (option exe, $AB_CLAUDE_EXE) is used as given; a found one is looked up again when
        # it is gone (the desktop app deletes the old version folder on each CLI update; an executor runs for days)
        self._exe_given = exe or os.environ.get('AB_CLAUDE_EXE') or None
        self._exe_found = None if self._exe_given else find_exe()
        if not self._exe_given and not self._exe_found:
            if not dry_run:
                raise ClaudeExeNotFound(EXE_NOT_FOUND)
            self._exe_given = 'claude'
        self.permission_mode = permission_mode
        self.permission_prompts = permission_prompts
        self.python = python
        self.allowed = list(self.default_allowed() if allowed_tools is None else allowed_tools) + list(extra_allowed_tools)
        self.disallowed = list(disallowed_tools)
        self.model, self.effort = model, effort
        self.add_dirs = list(add_dirs)
        self.extra_args = list(extra_args)
        self.output_format = output_format
        self.max_turn_usd = max_turn_usd
        self.log_dir = log_dir
        self.dry_run = dry_run
        self.max_process_usd = max_process_usd
        self.ask_model = ask_model   # ask() without a model (the router classifier, R372): a small fast one
        # R239: a lean start-up context (47k -> ~17k tokens on the first call, measured 2026-11-21). `tools`:
        # the built-in tools an instance gets (None = all of them); MCP tools are not affected and stay
        # deferred behind ToolSearch. `strict_mcp_config`: only the --mcp-config servers from extra_args (drops
        # user-scope servers and claude.ai connectors); applied only when extra_args names one, so a family
        # without one keeps its MCP servers. `slash_commands=False`: no skills / slash commands listed (the
        # plan rules come with the first plan edit, action_rules_hook.py).
        self.tools = None if tools is None else list(tools)
        self.strict_mcp_config = strict_mcp_config
        self.slash_commands = slash_commands
        self.api = check_api(api)

    @property
    def exe(self):
        """The CLI to start now: the given path, else the found one while it still exists, else find_exe again
        (R18793) -> path; none anywhere -> ClaudeExeNotFound."""
        if self._exe_given:
            return self._exe_given
        if not os.path.isfile(self._exe_found):
            found = find_exe()
            if not found:
                raise ClaudeExeNotFound(f'{EXE_NOT_FOUND} (was {self._exe_found})')
            self._exe_found = found
        return self._exe_found

    @exe.setter
    def exe(self, path):
        self._exe_given = path

    @property
    def exe_given(self):
        """The path set by option exe / $AB_CLAUDE_EXE (or the dry-run stand-in), else None."""
        return self._exe_given

    # ---------- R12789: another vendor's Anthropic-compatible endpoint ----------
    def api_key(self):
        """The endpoint's key: $<key_env>, else the first line of <key_file>; None when neither has one."""
        if not self.api:
            return None
        k = (os.environ.get(self.api.get('key_env') or '') or '').strip()
        if k:
            return k
        f = self.api.get('key_file')
        if f:
            try:
                with open(os.path.expanduser(f), encoding='utf-8') as fh:
                    return fh.readline().strip() or None
            except OSError:
                return None
        return None

    def api_env(self, e):
        """R12789: point the CLI at `api.base_url` with the endpoint's key. Every Anthropic credential is taken
        out first (an account's OAuth token, ANTHROPIC_API_KEY, ...): the CLI must never send the user's Claude
        login to another vendor. No key -> refuse to start (else the CLI would fall back to the ~/.claude login
        and send that to the endpoint)."""
        for k in ANTHROPIC_CREDENTIALS:
            e.pop(k, None)
        key = self.api_key()
        if not key:
            if not self.dry_run:
                raise RuntimeError_(f'{self.api.get("label") or "the endpoint"}: no API key; set '
                                    f'{self.api.get("key_env") or "the key_env variable"}'
                                    + (f' or write it to {self.api["key_file"]}' if self.api.get('key_file') else ''))
            key = '<key>'
        e['ANTHROPIC_BASE_URL'] = self.api['base_url']
        e['ANTHROPIC_AUTH_TOKEN'] = key
        if self.api.get('key_env'):
            e.pop(self.api['key_env'], None)     # once is enough: not a second copy in the agent's shell
        e['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC'] = '1'   # no telemetry / update checks to Anthropic
        for k, v in (self.api.get('env') or {}).items():
            e[str(k)] = str(v)
        return e

    # ---------- commands the agent runs ----------
    def shim(self):
        return f'{self.python} {_q(_posix(ABX))}'

    def tool_cmds(self):
        s = self.shim()
        return {'ab': f'{s} ab', 'handoff': f'{s} handoff',
                'rules': None, 'lint': f'{s} ab plan lint'}

    def plan_archive_cmd(self):
        """R727/R1519: the core archiver `ab plan archive` (moves completed phases / old session blocks to
        *_archive.md), run through the abx shim so it needs no install."""
        return [self.python, ABX, 'ab', 'plan', 'archive', '{plan_dir}']

    def plan_pointer_home(self):
        """R1169: pln_pointer_arm.sh writes pln_registry/<id> under ~/.claude; the daemon clears them there."""
        return PLN_HOME

    def memory_snapshot_root(self):
        """R1172: Claude Code keeps auto-memory in ~/.claude/projects/<project>/memory/."""
        return os.path.join(os.path.expanduser('~'), '.claude', 'projects')

    def default_allowed(self):
        """Exactly the commands the briefs tell the agent to run; everything else stays denied."""
        return [f'Bash({self.shim()} *)']   # R239: no Skill(...) rule, skills are off (slash_commands=False)

    def setup_steps(self, workload, plan_dir, workdir):
        """R1422: no fixed Skill(planning-with-files) call and no pointer arming at start (~36 s per item). The
        brief already carries the plan rules an instance needs; the brickyard hooks find the plan through
        $AB_PLAN_DIR, and the only thing a pointer added was the global pln_hook reminders, which tell a daemon
        instance to read all three plan files and to write progress.md (both wrong for it, R710-2)."""
        # R574: no pointer at SKILL.md either; the rules for editing task_plan.md arrive with the edit
        # (action_rules_hook.py, plan_write_guard.py) or on `ab rules plan`.
        return [write_rule(plan_dir), prefs_step()]

    # ---------- command building ----------
    def _dirs(self, workdir, env):
        out = []
        wd = os.path.normcase(os.path.abspath(workdir))
        for d in list(self.add_dirs) + [env.get('AB_FAMILY_DIR'), env.get('AB_PLAN_DIR'), env.get('AB_WORKTREE'),
                                        env.get('AB_WORKTREE_REPO')]:   # R730: the repo its worktree came from
            if not d:
                continue
            nd = os.path.normcase(os.path.abspath(d))
            if nd == wd or nd.startswith(wd + os.sep):
                continue
            if _posix(d) not in out:
                out.append(_posix(d))
        return out

    def build_args(self, session, workdir, env, first, name=None, limits=None, resident=False):
        """`resident`: one long-lived process reading user messages from stdin (stream-json both ways); its
        --max-budget-usd would cap the whole process lifetime, so only `max_process_usd` is passed."""
        if resident:
            a = [self.exe, '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose']
        else:
            a = [self.exe, '-p', '--output-format', self.output_format]
            if self.output_format == 'stream-json':
                a.append('--verbose')
        a += ['--session-id', session] if first else ['--resume', session]
        if first and name:
            a += ['--name', name]
        a += ['--permission-mode', self.permission_mode]
        if self.permission_prompts:
            a += ['--permission-prompts', self.permission_prompts]
        allowed = list(self.allowed)
        if env.get('AB_WORKTREE'):   # its own worktree (daemon/worktrees.py, board R261): git rights there
            from brickyard.daemon import worktrees
            allowed += [t for t in worktrees.tools({'path': env['AB_WORKTREE'],
                                                    'base': env.get('AB_WORKTREE_BASE') or 'master'})
                        if t not in allowed]
        b_allow, b_deny = builtin_rules(env)
        allowed += [t for t in b_allow if t not in allowed]
        disallowed = list(self.disallowed) + [t for t in b_deny if t not in self.disallowed]
        if self.unauthorized(env):   # R3580: its item may not modify what the family maintains
            allowed = unauthorized_rules(allowed, env, self.code_repos(env))
        allowed = reference_rules(allowed, self.reference_repos(env))   # R4096: whatever the item says
        # R6160: built-in sub-agents a worker never uses, off the Agent tool's list (~90 tokens each per call)
        disallowed += [t for t in UNUSED_SUBAGENTS if t not in disallowed]
        if allowed:
            a += ['--allowedTools'] + allowed
        if disallowed:
            a += ['--disallowedTools'] + disallowed
        for d in self._dirs(workdir, env):
            a += ['--add-dir', d]
        from brickyard import accounts
        # R883: the model picked for the instance's item (AB_MODEL, set by the daemon), else the stored default
        # R12789: on another vendor's endpoint the stored default is a Claude model: leave it to api.env's
        # ANTHROPIC_MODEL instead
        mdl = self.model or env.get('AB_MODEL') or (None if self.api else accounts.model())
        if mdl and mdl != accounts.CLI_DEFAULT_MODEL:   # R14570: the stored default was refused: the CLI's own
            a += ['--model', mdl]
        # R4221: the effort picked for the instance's item (AB_EFFORT, set by the daemon: default medium)
        eff = self.effort or env.get('AB_EFFORT')
        if eff:
            a += ['--effort', eff]
        if resident:
            cap = [self.max_process_usd] if self.max_process_usd is not None else []
        else:
            cap = [x for x in ((limits or {}).get('max_usd'), self.max_turn_usd) if x is not None]
        if cap:
            a += ['--max-budget-usd', f'{min(cap):.2f}']
        if self.tools is not None:
            a += ['--tools', ','.join(self.tools)]   # one comma-joined value: nothing variadic to swallow
        if self.strict_mcp_config and any(isinstance(x, str) and x.split('=', 1)[0] == '--mcp-config'
                                          for x in self.extra_args):
            a.append('--strict-mcp-config')
        if not self.slash_commands:
            a.append('--disable-slash-commands')
        sys_file = env.get('AB_SYSTEM_PROMPT_FILE')
        if sys_file and os.path.isfile(sys_file):
            # R4334: the brief's rules after Claude Code's own system prompt: in the 1-hour cache prefix that
            # instances share (measured: two runs with other --add-dir dirs read it all from cache)
            a += ['--append-system-prompt-file', sys_file]
        # R9589: resident: the hooks are served by the instance's supervisor; it puts its port in for PORT_TOKEN
        # when it starts the child (brickyard.resident)
        url = f'http://127.0.0.1:{PORT_TOKEN}/hook' if resident else None
        a += ['--settings', json.dumps(self.instance_settings(env, url), separators=(',', ':'))]
        a += self.extra_args
        return a

    def unauthorized(self, env):
        """R3580: does the board say an item this instance claimed may not modify (modifyguard)? Read when the
        process's arguments are built (the daemon claims the item first); never raises."""
        try:
            from brickyard import modifyguard
            return bool(modifyguard.unauthorized_items(env.get('AB_BOARD'), env.get('AB_INSTANCE'),
                                                       env.get('AB_REMOTE')))     # R14520: a member's, the host's
        except Exception:
            return False

    def code_repos(self, env):
        """Every family's registered code checkouts (policy `worktrees.*.repo`, `code_repos`; R3994: not only this
        family's), for unauthorized_rules."""
        try:
            from brickyard import modifyguard
            return modifyguard.all_code_repos(env.get('AB_FAMILY_DIR'))
        except Exception:
            return []

    def reference_repos(self, env):
        """R4096: every family's Reference checkouts (modifyguard.reference_repos), for reference_rules."""
        try:
            from brickyard import modifyguard
            return modifyguard.reference_repos(env.get('AB_FAMILY_DIR'))
        except Exception:
            return []

    def ask_args(self, system=None, model=None):
        """One stateless call (R372, the console's router classifier): no tools, no hooks/CLAUDE.md/MCP
        (--safe-mode; auth and model selection work normally), not saved as a session, a short system prompt."""
        a = [self.exe, '-p', '--output-format', 'json', '--tools', '', '--safe-mode', '--no-session-persistence',
             '--permission-prompts', 'none']
        if model or self.ask_model:
            a += ['--model', model or self.ask_model]
        if system:
            a += ['--system-prompt', system]
        return a

    def ask(self, prompt, system=None, model=None, timeout=120.0):
        try:
            args = self.ask_args(system, model)
        except ClaudeExeNotFound as e:
            return {'ok': False, 'text': '', 'error': str(e), 'cost_usd': None}
        if self.dry_run:
            return {'ok': False, 'text': '', 'error': 'dry run: ' + ' '.join(shlex.quote(x) for x in args),
                    'cost_usd': None}
        env = self.child_env({})
        flags = 0x08000000 if os.name == 'nt' else 0   # NO_WINDOW
        try:
            p = subprocess.run(args, input=prompt.encode('utf-8'), capture_output=True, timeout=timeout,
                               env=env, cwd=os.path.expanduser('~'), creationflags=flags)
        except subprocess.TimeoutExpired:
            return {'ok': False, 'text': '', 'error': f'no answer within {timeout:.0f}s', 'cost_usd': None}
        except OSError as e:
            return {'ok': False, 'text': '', 'error': f'could not run {args[0]}: {e}', 'cost_usd': None}
        out = p.stdout.decode('utf-8', errors='replace')
        res = None
        for line in out.splitlines():
            line = line.strip()
            if line.startswith('{'):
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and o.get('type') == 'result':
                    res = o
        if res is None:
            err = ' '.join(p.stderr.decode('utf-8', errors='replace').split())[-300:]
            return {'ok': False, 'text': '', 'cost_usd': None,
                    'error': f'exit {p.returncode}, no result' + (f': {err}' if err else '')}
        usd = _since_last(res)[0]
        if usd is None and isinstance(res.get('total_cost_usd'), (int, float)):
            usd = float(res['total_cost_usd'])
        ok = not res.get('is_error') and res.get('subtype', 'success') == 'success'
        mu = res.get('modelUsage')
        used = next(iter(mu), None) if isinstance(mu, dict) and len(mu) == 1 else None
        return {'ok': ok, 'text': str(res.get('result') or ''), 'cost_usd': usd,
                'model': used or model or self.ask_model,
                'error': None if ok else (str(res.get('result') or res.get('subtype') or 'error'))[:300]}

    def instance_settings(self, env, hook_url=None):
        """Settings layered on for every instance the daemon starts (not the user's files). R1853: auto memory
        is off for instances (the plan's knowledge/ replaces it; the user's own preferences come from config.toml
        [user]); the user's interactive sessions keep it, since this is a per-process setting, not their
        settings file.

        R9589: one hook per event, both going to hook_entry.py (it dispatches by event and tool and merges the
        answers): `hook_url` set (resident mode: the instance's supervisor, `POST /hook`) -> an HTTP hook, no
        process per call; else one command hook `python hook_entry.py`. What it runs:
        - PreToolUse Write: the plan write guard (R1168: a Write over an existing task_plan/findings/progress.md
          or knowledge/* file is refused, Edit instead).
        - PreToolUse Write|Edit|MultiEdit|NotebookEdit, when the instance has a board: the modify guard (R3580:
          file writes of an instance whose item is not authorized to modify are refused outside the family's
          data folders, knowledge/, _scratch/ and the board; R17510: on Bash|PowerShell, git commands that change
          a code repo or a Reference). Its board and instance come from the command line
          or the supervisor's environment, never from the hook process's: a project settings file's `env`
          reaches hook processes. `disableAllHooks` is stated so that such a file cannot switch the hooks off
          (a key left out of --settings keeps the value of the files under it).
        - Pre/PostToolUse: the action rules (R574: rules needed only while doing one thing reach the instance at
          that moment, once each; R531/R1252 the knowledge writing rules; R3406 Read too, for the knowledge
          entries on a code file, file_knowledge.py). R7212: no Agent|Task (the `subagent` topic is gone).
        - PostToolUse, every tool, when the daemon sets AB_ROTATE_TOKENS: the checkpoint (R299, R4440)."""
        s = {'hooks': {}, 'autoMemoryEnabled': False}
        # R6160: no Co-Authored-By attribution: drops Claude Code's commit/PR attribution reminder (~210 tokens
        # per call); instance commits carry no such line
        s['attribution'] = {'commit': '', 'pr': ''}
        # R14520: a member's instance (AB_REMOTE) gets the same guards; they read its cards from the host
        guard = bool((env.get('AB_BOARD') or env.get('AB_REMOTE')) and env.get('AB_INSTANCE'))
        if hook_url:
            hook = {'type': 'http', 'url': hook_url, 'headers': {'X-AB-Resident': '1'}, 'timeout': 60}
        else:
            cmd = f'{self.python} {_q(_posix(HOOK_ENTRY))}'
            if guard:
                if env.get('AB_BOARD'):
                    cmd += f' --board {_q(_posix(env["AB_BOARD"]))}'
                cmd += f' --instance {_q(env["AB_INSTANCE"])}'
                for flag, k in (('--remote', 'AB_REMOTE'), ('--family-dir', 'AB_FAMILY_DIR'),
                                ('--plan-dir', 'AB_PLAN_DIR'), ('--worktree', 'AB_WORKTREE'),
                                ('--worktree-repo', 'AB_WORKTREE_REPO')):
                    if env.get(k):
                        cmd += f' {flag} {_q(_posix(env[k]))}'
            hook = {'type': 'command', 'command': cmd}
        pre = []
        for t in (['Write'] + (list(GUARD_TOOLS) if guard else [])
                  + _action_matcher('Bash|PowerShell|Edit|Write|MultiEdit', 'PreToolUse', env).split('|')):
            if t not in pre:
                pre.append(t)
        s['hooks']['PreToolUse'] = [{'matcher': '|'.join(pre), 'hooks': [hook]}]
        post = {'hooks': [hook]}    # no matcher: every tool (the checkpoint reads the context after any call)
        if not env.get('AB_ROTATE_TOKENS'):
            post['matcher'] = _action_matcher('Read|Edit|Write|MultiEdit|Bash|PowerShell', 'PostToolUse', env)
        s['hooks']['PostToolUse'] = [post]
        if guard:
            s['disableAllHooks'] = False
        return s

    def account(self):
        """R478: the account selected in the console settings (brickyard.accounts), None = the CLI's own login.
        Read every time, so a switch applies to the next process started, with no daemon restart.
        R12789: on another vendor's endpoint (`api`) there are no Claude accounts."""
        if self.api:
            return None
        from brickyard import accounts
        return accounts.current()

    def account_names(self):
        """R1336: the stored account names (the daemon checks that an instance's own account still exists)."""
        if self.api:
            return []
        from brickyard import accounts
        return accounts.names()

    def child_env(self, env):
        e = editor_env(os.environ, drop=DROP_ENV + ('AB_ACCOUNT',))   # R1540: no editor IPC / git helpers
        e.update({k: str(v) for k, v in env.items()})
        # R478: a selected account = a `claude setup-token` OAuth token; the CLI uses it instead of the login in
        # ~/.claude, everything else (settings, hooks, skills, session files) stays the same, so a session
        # started under one account can resume under the other.
        # R1336: AB_ACCOUNT (set by the daemon) = the account this instance runs under: its own from its first
        # turn on, whatever is selected now ("default" = the CLI's own login). An account that was removed
        # since, or no AB_ACCOUNT (the router's `ask`, a run outside the daemon): the selected one.
        from brickyard import accounts
        acct = accounts.load()
        use = env.get('AB_ACCOUNT')
        if use in accounts.RESERVED:
            use = None
        elif use not in acct['accounts']:
            use = acct['current']
        if use and not self.api:
            e['CLAUDE_CODE_OAUTH_TOKEN'] = acct['accounts'][use]['token']
        if self.api:
            self.api_env(e)
        e['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] = '1'   # R1853: the CLI checks this before settings.autoMemoryEnabled
        # R429: conversation cache writes on the 5-minute tier ($5/M on Opus 5.5) instead of the 1-hour one ($8/M);
        # the shared system prefix stays on 1h. An instance lives ~3 min and 0-1.4% of its calls come more than 5 min
        # after the previous one (2026-11-21 logs: net 9-18% of spend). Undocumented CLI variable (seen in 2.1.326):
        # after a CLI update check that `modelUsage.*.cacheCreationEphemeral1hInputTokens` in a turn's result is
        # still 0. Set it to `1h` in the daemon's environment to override.
        e.setdefault('CLAUDE_CODE_MESSAGES_PROMPT_CACHE_TTL', '5m')
        e.setdefault('AB_CONFIG', CONFIG)
        e.setdefault('AB_CMD', self.tool_cmds()['ab'])
        e.setdefault('AB_PLAN_LINT', self.tool_cmds()['lint'])   # R1351: `ab done` names it in its knowledge hint
        src = os.path.join(REPO, 'src')   # R423: `python -m brickyard.daemon … status` works as allowed, no prefix
        if src not in (e.get('PYTHONPATH') or '').split(os.pathsep):
            e['PYTHONPATH'] = src + (os.pathsep + e['PYTHONPATH'] if e.get('PYTHONPATH') else '')
        if os.name == 'nt' and self.git_bash is not False and 'CLAUDE_CODE_GIT_BASH_PATH' not in env:
            gb = self.git_bash or quiet_git_bash(e.get('CLAUDE_CODE_GIT_BASH_PATH'))
            if gb:
                e['CLAUDE_CODE_GIT_BASH_PATH'] = gb
                e.setdefault('MSYSTEM', 'MINGW64')   # what Git's launcher would set: /mingw64/bin on PATH in login shells
        return e

    def turn_paths(self, inst, n, env):
        root = self.log_dir or os.path.join(env.get('AB_RUNTIME_DIR') or os.path.join(os.getcwd(), '_runtime'),
                                            'claude')
        d = os.path.join(root, inst)
        return {'dir': d, 'prompt': os.path.join(d, f'turn-{n}.prompt.md'), 'out': os.path.join(d, f'turn-{n}.jsonl'),
                'err': os.path.join(d, f'turn-{n}.err.txt')}

    def render(self, args, workdir, tp, env):
        """One readable command line (for logs and dry runs). `tp` None: stdin/stdout are pipes."""
        shown = ' '.join(f'{k}={shlex.quote(str(v))}' for k, v in sorted(env.items())
                         if k in ('AB_BOARD', 'AB_WORKLOAD', 'AB_INSTANCE', 'AB_PLAN_DIR', 'AB_CONFIG'))
        cmd = ' '.join(shlex.quote(_posix(x) if i == 0 else x) for i, x in enumerate(args))
        if tp is None:
            return f'cd {shlex.quote(_posix(workdir))} && {shown} {cmd}'
        return (f'cd {shlex.quote(_posix(workdir))} && {shown} {cmd} < {shlex.quote(_posix(tp["prompt"]))} '
                f'> {shlex.quote(_posix(tp["out"]))} 2> {shlex.quote(_posix(tp["err"]))}')

    def _launch(self, inst, n, text, workdir, env, first, name, limits):
        tp = self.turn_paths(inst, n, env)
        args = self.build_args(inst, workdir, env, first, name, limits)
        full_env = self.child_env(env)
        cmd = self.render(args, workdir, tp, full_env)
        handle = {'instance': inst, 'session': inst, 'turn': n, 'pid': None, 'cmd': cmd, **tp}
        if self.dry_run:
            print(cmd)
            return dict(handle, dry_run=True)
        if not os.path.isdir(workdir):
            raise RuntimeError_(f'working dir does not exist: {workdir}')
        os.makedirs(tp['dir'], exist_ok=True)
        with open(tp['prompt'], 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        flags = 0
        kw = {}
        if os.name == 'nt':
            flags = 0x00000200 | 0x08000000   # NEW_PROCESS_GROUP | NO_WINDOW (never DETACHED_PROCESS: brickyard/winproc.py)
        else:
            kw['start_new_session'] = True
        with open(tp['prompt'], 'rb') as fin, open(tp['out'], 'wb') as fout, open(tp['err'], 'wb') as ferr:
            proc = subprocess.Popen(args, cwd=workdir, env=full_env, stdin=fin, stdout=fout, stderr=ferr,
                                    creationflags=flags, close_fds=True, **kw)
        handle['pid'] = proc.pid
        handle['ctime'] = proc_ctime(proc.pid)   # R1196: alive() checks pid + creation time + exe
        handle['exe'] = proc_exe(proc.pid)
        return handle

    # ---------- the interface ----------
    def new_instance_id(self):
        import uuid
        return str(uuid.uuid4())   # --session-id needs a UUID; it doubles as the brickyard instance id

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return self._launch(instance_id, 1, brief, workdir, env, True, name, limits)

    def start_ready(self):
        """R18795: the claude CLI a start would run is there: the one it holds, else the one find_exe finds now
        (the desktop app's update removed the old version's folder; starts look it up again)."""
        import shutil
        return any(x and (os.path.isfile(x) or shutil.which(x)) for x in (self.exe, find_exe()))

    def send(self, handle, text, workdir, env, limits=None):
        if self.alive(handle):
            raise RuntimeError_(f'{handle["instance"]} is in a turn; one turn at a time')
        return self._launch(handle['instance'], int(handle.get('turn') or 1) + 1, text, workdir, env, False, None,
                            limits)

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        tp = self.turn_paths(instance_id, 1, env)
        return self.render(self.build_args(instance_id, workdir, env, True, name, limits), workdir, tp,
                           self.child_env(env))

    def describe_send(self, handle, text, workdir, env, limits=None):
        n = int(handle.get('turn') or 1) + 1
        tp = self.turn_paths(handle['instance'], n, env)
        return self.render(self.build_args(handle['instance'], workdir, env, False, None, limits), workdir, tp,
                           self.child_env(env))

    def alive(self, handle):
        if not handle.get('pid'):
            return False
        if handle.get('out') and _has_result(handle['out']):
            return False
        return _ours(handle)

    def stop(self, handle):
        pid = handle.get('pid')
        if not pid or not _ours(handle) or (handle.get('out') and _has_result(handle['out'])):
            return
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, creationflags=0x08000000)
        else:
            import signal
            try:
                os.killpg(int(pid), signal.SIGTERM)
            except OSError:
                pass

    def telemetry(self, handle):
        out = handle.get('out')
        if not out:
            return {'ended': True, 'ok': False, 'error': 'no output recorded'} if handle.get('pid') else {}
        try:
            with open(out, encoding='utf-8', errors='replace') as fh:
                tele = parse_output(fh.read())
        except OSError:
            return {'ended': True, 'ok': False, 'error': f'output missing: {out}'}
        if not tele['ended']:
            err = ''
            try:
                with open(handle.get('err') or '', encoding='utf-8', errors='replace') as fh:
                    err = ' '.join(fh.read().split())[-300:]
            except OSError:
                pass
            tele.update(ended=True, ok=False, error='process exited without a result' + (f': {err}' if err else ''))
        return tele


# ---------------------------------------------------------------- resident mode
from brickyard.resident import PORT_TOKEN, ResidentRuntime  # noqa: E402

RESIDENT_KEYS = ('ports', 'supervisor_python', 'start_timeout', 'stop_grace', 'stop_wait', 'http_timeout', 'linger_s')


def user_message(text):
    """One stdin line for `--input-format stream-json`: an SDK user message. Shape checked against the
    2.1.325 binary's input parser: `type` "user", `message.role` "user", `message.content` a string (or a
    content-block array); `parent_tool_use_id`, `session_id`, `uuid` optional. ASCII-escaped, so the line
    never contains a raw newline."""
    return json.dumps({'type': 'user', 'message': {'role': 'user', 'content': text}, 'parent_tool_use_id': None})


def _tool_arg(inp):
    if not isinstance(inp, dict):
        return str(inp)
    for k in ('command', 'file_path', 'pattern', 'path', 'url', 'query', 'description', 'prompt', 'skill'):
        if inp.get(k):
            return str(inp[k])
    return json.dumps(inp, ensure_ascii=False)


def _clip(s, n):
    s = str(s if s is not None else '')
    return s if len(s) <= n else s[:n - 1] + '\u2026'


def event_steps(event):
    """stream-json event -> [{kind, text, tool?}] for the console's turn history."""
    t = event.get('type')
    msg = event.get('message') or {}
    content = msg.get('content') if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if not isinstance(b, dict):
            continue
        if t == 'assistant' and b.get('type') == 'text' and (b.get('text') or '').strip():
            out.append({'kind': 'text', 'text': _clip(b['text'].strip(), 1200)})
        elif t == 'assistant' and b.get('type') == 'tool_use':
            out.append({'kind': 'tool', 'tool': b.get('name'), 'text': _clip(_tool_arg(b.get('input')), 400)})
        elif t == 'user' and b.get('type') == 'tool_result':
            c = b.get('content')
            if isinstance(c, list):
                c = ' '.join(x.get('text', '') for x in c if isinstance(x, dict))
            out.append({'kind': 'tool_result', 'text': _clip((c or '').strip(), 300),
                        'error': bool(b.get('is_error'))})
    return out


def event_tool_events(event):
    """stream-json event -> [{kind: 'tool', id, tool, text, msg} | {kind: 'tool_result', id, text, error}],
    unclipped. `msg` is the assistant message id: stream-json sends one event per content block, so the calls
    of one message (parallel calls) arrive as separate events that share it (turnaudit.parallelism)."""
    t = event.get('type')
    msg = event.get('message') or {}
    content = msg.get('content') if isinstance(msg, dict) else None
    if not isinstance(content, list):
        return []
    out = []
    for b in content:
        if not isinstance(b, dict):
            continue
        if t == 'assistant' and b.get('type') == 'tool_use':
            out.append({'kind': 'tool', 'id': b.get('id'), 'tool': b.get('name'), 'text': _tool_arg(b.get('input')),
                        'msg': msg.get('id')})
        elif t == 'user' and b.get('type') == 'tool_result':
            c = b.get('content')
            if isinstance(c, list):
                c = '\n'.join(x.get('text', '') for x in c if isinstance(x, dict))
            out.append({'kind': 'tool_result', 'id': b.get('tool_use_id'), 'text': c or '',
                        'error': bool(b.get('is_error'))})
    return out


class ClaudeProtocol:
    """The resident line protocol of `claude -p --input-format stream-json --output-format stream-json`
    (brickyard.resident's protocol interface). Loaded twice: in the daemon (argv) and in the supervisor
    (encode / parse / telemetry), with the same JSON options."""
    name = 'claude-code'
    log_name = 'claude'

    def __init__(self, **options):
        self.cli = ClaudeRuntime(**options)

    def argv(self, instance_id, workdir, env, name=None, limits=None):
        return self.cli.build_args(instance_id, workdir, env, True, name, None, resident=True)

    def child_env(self, env):
        return self.cli.child_env(env)

    def render(self, argv, workdir, env):
        return self.cli.render(argv, workdir, None, self.cli.child_env(env))

    def encode_user(self, text):
        return user_message(text)

    def parse(self, line):
        line = line.strip()
        if not line.startswith('{'):
            return []
        try:
            o = json.loads(line)
        except ValueError:
            return []
        if not isinstance(o, dict) or o.get('type') == 'keep_alive':   # R17952: no work of the agent
            return []
        return [o]

    def turn_ended(self, event):
        return event.get('type') == 'result'

    def background_jobs(self, event):
        """R7737: claude reports its running background tasks (Bash run_in_background, background agents) in
        a `background_tasks_changed` event each time the set changes -> how many are left, else None."""
        if event.get('type') == 'system' and event.get('subtype') == 'background_tasks_changed':
            return len(event.get('tasks') or [])
        return None

    def steps(self, event):
        """One stream-json event -> console steps: the assistant's text, each tool call (name + its main
        argument) and short tool results. Thinking and system events are left out."""
        return event_steps(event)

    def tool_events(self, event):
        """For brickyard.turnaudit: tool calls and their results, full text, with ids to pair them."""
        return event_tool_events(event)

    def telemetry(self, events, state):
        return telemetry_from_events(events, state)

    def hook(self, data):
        """R9589: one Claude Code hook call (its JSON input), served in the supervisor -> the hook's JSON answer
        ({} = nothing to say). The guard's board and instance come from the supervisor's environment, which the
        daemon set and the instance cannot change (hook_entry.guard_from_env)."""
        import hook_entry
        return hook_entry.dispatch(data, os.environ, hook_entry.guard_from_env(os.environ)) or {}

    def replies(self, event):
        """Nobody can answer a host request (a permission prompt under --permission-prompts host, an MCP
        elicitation, ...): refuse it at once instead of letting the turn wait forever."""
        if event.get('type') == 'control_request' and event.get('request_id'):
            sub = (event.get('request') or {}).get('subtype') or 'control'
            return [json.dumps({'type': 'control_response', 'response': {
                'subtype': 'error', 'request_id': event['request_id'],
                'error': TEXT('no-host', sub=sub)}})]
        return []


class ClaudeResidentRuntime(ResidentRuntime):
    """One long-lived `claude -p --input-format stream-json` process per instance behind a resident
    supervisor on 127.0.0.1:<port>. Same options as ClaudeRuntime (permissions, tools, model, ...) plus the
    resident ones (RESIDENT_KEYS) and `max_process_usd` (--max-budget-usd for the whole process lifetime;
    the daemon's per-turn cap cannot be applied inside a running process, see docs/daemon.md)."""
    name = 'claude-code-resident'
    system_prompt_file = True   # R4334: its argv is ClaudeRuntime.build_args
    action_rule_hooks = True    # R6275 (#3): and its settings ClaudeRuntime.instance_settings
    parallel_calls = True       # R6750: as ClaudeRuntime

    def __init__(self, log_dir=None, dry_run=False, **options):
        res = {k: options.pop(k) for k in RESIDENT_KEYS if k in options}
        options.pop('mode', None)
        options.pop('output_format', None)    # always stream-json
        self.cli = ClaudeRuntime(log_dir=log_dir, dry_run=dry_run, **options)
        # R18793: only a given path is fixed here; a found one is resolved again at each start (start below)
        proto_opts = dict(options, exe=self.cli.exe_given)
        super().__init__(protocol=ClaudeProtocol(**proto_opts),
                         protocol_spec=f'{os.path.abspath(__file__)}:ClaudeProtocol', protocol_options=proto_opts,
                         log_dir=log_dir, dry_run=dry_run, **res)

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        """R18793: the supervisor's protocol (spec protocol_options) gets the path resolved for this start, the
        same one as argv[0], so it never looks for one itself."""
        self.protocol_options = dict(self.protocol_options, exe=self.protocol.cli.exe)
        return super().start(instance_id, workload, brief, workdir, env, name, limits)

    def new_instance_id(self):
        return self.cli.new_instance_id()

    def start_ready(self):
        return self.cli.start_ready()     # R18795

    def telemetry(self, handle):
        """R1358: a turn result saved (or served) by a supervisor started before R1336 has the refusal only as
        text: mark it here too, so the daemon can still end such an instance."""
        tele = super().telemetry(handle)
        if tele and tele.get('ok') is False and not tele.get('model_unavailable') \
                and _MODEL_REFUSED.search(f"{tele.get('result') or ''} {tele.get('error') or ''}"):
            tele['model_unavailable'] = True
        elif tele and tele.get('ok') is False and not tele.get('model_unavailable') \
                and not tele.get('effort_unavailable') \
                and _EFFORT_REFUSED.search(f"{tele.get('result') or ''} {tele.get('error') or ''}"):
            tele['effort_unavailable'] = True   # R4221: also a refusal that only reached the error text
        return tele

    def tool_cmds(self):
        return self.cli.tool_cmds()

    def setup_steps(self, workload, plan_dir, workdir):
        return self.cli.setup_steps(workload, plan_dir, workdir)

    def plan_archive_cmd(self):
        return self.cli.plan_archive_cmd()

    def plan_pointer_home(self):
        return self.cli.plan_pointer_home()

    def memory_snapshot_root(self):
        return self.cli.memory_snapshot_root()

    def ask(self, prompt, system=None, model=None, timeout=120.0):
        return self.cli.ask(prompt, system, model, timeout)

    def account(self):
        return self.cli.account()

    def account_names(self):
        return self.cli.account_names()


def ClaudeCode(mode='resident', **options):
    """The default adapter entry (`adapters/claude_code/runtime_claude.py:ClaudeCode`): mode "resident" (one
    long-lived process per instance, the default) or "per_turn" (one `claude -p --resume` process per turn)."""
    if mode == 'resident':
        return ClaudeResidentRuntime(**options)
    if mode == 'per_turn':
        return ClaudeRuntime(**{k: v for k, v in options.items() if k not in RESIDENT_KEYS})
    raise RuntimeError_(f'mode {mode!r}: resident | per_turn')


# ---------------------------------------------------------------- CLI
def main(argv=None):
    import argparse
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    p = argparse.ArgumentParser(prog='runtime_claude.py')
    p.add_argument('--dry-run', action='store_true', help='print the command, run nothing')
    p.add_argument('--exe')
    p.add_argument('--permission-mode', default='acceptEdits')
    p.add_argument('--model')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('which')
    s = sub.add_parser('start')
    s.add_argument('--workload', required=True)
    s.add_argument('--workdir', required=True)
    s.add_argument('--brief-file', required=True)
    s.add_argument('--instance')
    s.add_argument('--name')
    s.add_argument('--board')
    s = sub.add_parser('send')
    s.add_argument('--instance', required=True)
    s.add_argument('--workdir', required=True)
    s.add_argument('--text', required=True)
    s.add_argument('--turn', type=int, default=1, help='number of the last finished turn')
    s = sub.add_parser('parse')
    s.add_argument('file')
    a = p.parse_args(argv)
    if a.cmd == 'which':
        print(find_exe() or 'not found')
        return 0
    if a.cmd == 'parse':
        with open(a.file, encoding='utf-8', errors='replace') as fh:
            print(json.dumps(parse_output(fh.read()), indent=1))
        return 0
    rt = ClaudeRuntime(exe=a.exe, permission_mode=a.permission_mode, model=a.model, dry_run=a.dry_run)
    if a.cmd == 'start':
        with open(a.brief_file, encoding='utf-8') as fh:
            brief = fh.read()
        inst = a.instance or rt.new_instance_id()
        env = {'AB_WORKLOAD': a.workload, 'AB_INSTANCE': inst}
        if a.board:
            env['AB_BOARD'] = a.board
        h = rt.start(inst, a.workload, brief, a.workdir, env, a.name)
    else:
        env = {'AB_INSTANCE': a.instance}
        h = rt.send({'instance': a.instance, 'turn': a.turn}, a.text, a.workdir, env)
    if not a.dry_run:
        print(json.dumps(h, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
