"""Console read side, part of ui.views (R3058): MCP gateway / servers status and the Settings tab."""
import json
import os
import re

from ..procs import pid_alive
from ..control.common import read_json
from ..daemon.policy import DEFAULT_RUNTIME_FILE, REPO


# ---------------------------------------------------------------- MCP gateway status (read-only, R2625)
GATEWAY_STATE_ENV = 'MCP_GATEWAY_STATE'


GATEWAY_STATE_DIR_ENV = 'MCP_GATEWAY_STATE_DIR'


def gateway_state_path():
    """The shared single state file: set only when env MCP_GATEWAY_STATE names one (old layout); else None."""
    return os.environ.get(GATEWAY_STATE_ENV) or None


def gateway_state_dir():
    """R3202: by default each gateway writes ~/.mcp-gateway/state/<pid>.json (env MCP_GATEWAY_STATE_DIR moves it)."""
    return os.environ.get(GATEWAY_STATE_DIR_ENV) or os.path.join(os.path.expanduser('~'), '.mcp-gateway', 'state')


def _legacy_state_file():
    # written by gateways started before R3202; still read while such a gateway lives
    return os.path.join(os.path.expanduser('~'), '.mcp-gateway', 'state.json')


def _read_state(p):
    try:
        with open(p, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get('gateway'), dict) else None


def _backend_row(b):
    tnames = [t for t in (b.get('tools') or []) if isinstance(t, str)]
    return {'name': b.get('name'), 'status': b.get('status'), 'pid': b.get('pid'),
            'tools': len(b.get('tools') or []), 'tool_names': tnames,
            'calls': b.get('call_count'), 'last_error': b.get('last_error')}


def gateway_merged(state_dir=None, legacy=None, cleanup=True):
    """R3202: every board instance runs its own gateway; each writes <state_dir>/<pid>.json. Merge the files
    whose pid is alive: count of running gateways, backends = union (the newest-started gateway's manifest
    first and authoritative for tool lists; backends only older gateways have get `stale`), a backend is hot
    if any gateway has it hot (error if any has error and none hot), calls summed. Gateways whose backend
    list differs from the newest are flagged `differs`. Files of dead pids are ignored and deleted (a gateway
    removes its own file on a clean exit, so these are crash leftovers). `legacy` = the old shared state.json,
    taken in as one more gateway only while its pid is alive and running, never deleted."""
    d = state_dir or gateway_state_dir()
    legacy = _legacy_state_file() if legacy is None else legacy
    live, dead = [], 0
    try:
        names = sorted(os.listdir(d))
    except OSError:
        names = None
    for fn in names or []:
        if not fn.endswith('.json'):
            continue
        p = os.path.join(d, fn)
        st = _read_state(p)
        if st is None:
            continue
        g = st['gateway']
        if g.get('status') == 'running' and pid_alive(g.get('pid')):
            live.append(st)
        else:
            dead += 1
            if cleanup:
                try:
                    os.remove(p)
                except OSError:
                    pass
    old = _read_state(legacy) if legacy else None
    if old and old['gateway'].get('status') == 'running' and pid_alive(old['gateway'].get('pid')) \
            and all(s['gateway'].get('pid') != old['gateway'].get('pid') for s in live):
        live.append(old)
    if names is None and not live:
        return {'present': False, 'path': d, 'reason': 'no gateway state yet'}
    live.sort(key=lambda s: s['gateway'].get('started_at') or '', reverse=True)
    merged, order = {}, []
    for i, st in enumerate(live):
        for b in st.get('backends') or []:
            if not isinstance(b, dict) or not b.get('name'):
                continue
            m = merged.get(b['name'])
            if m is None:
                m = merged[b['name']] = dict(_backend_row(b), calls=0, stale=i > 0, pid=None)
                order.append(b['name'])
            if b.get('status') == 'hot' or (b.get('status') == 'error' and m['status'] != 'hot'):
                m['status'] = b['status']
                if b.get('last_error'):
                    m['last_error'] = b.get('last_error')
            m['calls'] += b.get('call_count') or 0
    newest = sorted(b.get('name') for b in (live[0].get('backends') or []) if isinstance(b, dict)) if live else []
    gws = []
    for st in live:
        g, bn = st['gateway'], [b.get('name') for b in st.get('backends') or [] if isinstance(b, dict)]
        gws.append({'pid': g.get('pid'), 'started_at': g.get('started_at'), 'updated_at': g.get('updated_at'),
                    'config_path': g.get('config_path'), 'backends': bn, 'differs': sorted(bn) != newest,
                    'legacy': st is old})
    top = live[0]['gateway'] if live else {}
    return {'present': True, 'path': d, 'status': 'running' if live else 'stopped',
            'raw_status': 'running' if live else 'stopped', 'crashed': not live and dead > 0,
            'count': len(live), 'pid': top.get('pid'), 'last_error': top.get('last_error'),
            'updated_at': max((g['updated_at'] or '' for g in gws), default=None) or None,
            'started_at': top.get('started_at'), 'config_path': top.get('config_path'),
            'backends': [merged[n] for n in order], 'gateways': gws, 'cleaned': dead if cleanup else 0}


def gateway(path=None):
    """The console's MCP gateway box. Default (no env MCP_GATEWAY_STATE, no `path`): the merged view of all
    running gateways (gateway_merged, R3202). An explicit single file keeps the old one-file reading below."""
    if path is None and not gateway_state_path():
        return gateway_merged()
    return gateway_file(path or gateway_state_path())


def gateway_file(path):
    """R2625 / R2616 B: a read-only view of the lazy MCP gateway for the console's status box (no buttons).
    Reads the gateway's state file (R2624 interface, schema_version=1: gateway{status,pid,...} +
    backends[]{name,status:lazy|hot|error,tools,call_count,last_error}) and reports the process state and each
    backend marked 已热启 (hot) / 懒等中 (lazy). Nothing here writes, starts, stops or restarts anything —
    a crashed gateway is left to the daemon to revive.

    Liveness (R2624 note): a hard crash cannot write status->stopped, so status may stay 'running' with a dead
    pid. We trust 'running' only when the pid is actually alive; otherwise we report it stopped (crashed).

    Caveat: with one shared file (env MCP_GATEWAY_STATE / config state_file) the box reflects the last writer;
    the default per-pid layout is read by gateway_merged instead."""
    p = path
    try:
        with open(p, encoding='utf-8') as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {'present': False, 'path': p, 'reason': 'no gateway state file yet'}
    except (OSError, ValueError) as e:
        return {'present': False, 'path': p, 'reason': f'cannot read the gateway state file: {type(e).__name__}'}
    if not isinstance(data, dict):
        return {'present': False, 'path': p, 'reason': 'malformed gateway state file'}
    g = data.get('gateway') or {}
    status = g.get('status')
    pid = g.get('pid')
    alive = pid_alive(pid)
    crashed = status == 'running' and alive is False
    shown = 'running' if status == 'running' and not crashed else 'stopped'
    backends = [_backend_row(b) for b in data.get('backends') or [] if isinstance(b, dict)]
    return {'present': True, 'path': p, 'status': shown, 'raw_status': status, 'crashed': crashed,
            'pid': pid, 'last_error': g.get('last_error'), 'updated_at': g.get('updated_at'),
            'started_at': g.get('started_at'), 'config_path': g.get('config_path'), 'backends': backends}


def _mcp_config_paths(dpol):
    """The `--mcp-config <path>` files policy.json's runtime.options.extra_args hands to every board instance."""
    rt = (dpol or {}).get('runtime')
    opts = rt.get('options') if isinstance(rt, dict) and isinstance(rt.get('options'), dict) else {}
    args = opts.get('extra_args') if isinstance(opts.get('extra_args'), list) else []
    out = []
    for i, a in enumerate(args):
        if a == '--mcp-config' and i + 1 < len(args) and isinstance(args[i + 1], str):
            out.append(args[i + 1])
        elif isinstance(a, str) and a.startswith('--mcp-config='):
            out.append(a.split('=', 1)[1])
    return out


def mcp_servers(dpol):
    """R3134: the MCP servers board instances get (from the `--mcp-config` files in policy.json), so the console's
    MCP card can show the gateway and the servers wired beside it (e.g. playwright) as sibling sections. A server
    whose args name mcp_gateway.py is the gateway (its live status comes from views.gateway); the rest are direct
    servers, shown by name + launch command only (they report no status file). Read-only."""
    servers, errors = [], []
    for p in _mcp_config_paths(dpol):
        try:
            with open(os.path.expanduser(p), encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            errors.append({'path': p, 'reason': type(e).__name__})
            continue
        ms = data.get('mcpServers') if isinstance(data, dict) else None
        for name, s in (ms or {}).items():
            if not isinstance(s, dict):
                continue
            args = [str(a) for a in (s.get('args') or [])]
            cmd = ' '.join([str(s.get('command') or s.get('url') or '')] + args).strip()
            servers.append({'name': name, 'config': p,
                            'gateway': any(a.replace('\\', '/').endswith('mcp_gateway.py') for a in args),
                            'command': cmd})
    return {'servers': servers, 'errors': errors}


# ---------------------------------------------------------------- settings: where the config files live (R2766)
# The user asked for a ⚙ settings button that does NOT edit anything here: it only tells them which files decide
# how this board runs (above all how the daemon connects agents — which agent product, with what credentials) and
# lets them open each file's folder in the OS file explorer. So this is a read-only roster of absolute paths; the
# reveal action (actions.reveal) opens one, and only the paths listed here may be opened.
def _settings_entry(label, what, path, group):
    p = os.path.abspath(os.path.expanduser(path))
    exists = os.path.exists(p)
    return {'group': group, 'label': label, 'what': what, 'path': p.replace('\\', '/'),
            'exists': exists, 'is_dir': os.path.isdir(p) if exists else str(path).endswith(('/', '\\'))}


def _adapter_dir(adapter):
    """The folder of the runtime adapter named in policy.json (`<path>.py:Class`, path relative to the repo, or
    absolute). The rules_*.md and the adapter code live there. A dotted `module:Class` has no folder we can
    point at -> None."""
    if not isinstance(adapter, str) or not adapter.strip():
        return None
    left = adapter.split(':', 1)[0].strip()
    if left.endswith('.py'):
        p = left if os.path.isabs(left) else os.path.join(REPO, left)
        return os.path.dirname(os.path.abspath(p))
    return None


ACTION_RULES_HOOK = 'action_rules_hook.py'   # an adapter that gives the action rules by hook has this file


def action_rules_src():
    """R2472: the folder of the skills' source (R4844: its jit/, principle/, manual/, one `<name>/RULE.md` per
    skill), whose folders the settings rows open, as the knowledge/ row does."""
    from .. import actionrules
    return os.path.dirname(os.path.abspath(actionrules.__file__))


def settings_entries(snap):
    """R2766/R827: the files that govern this board, read-only, each with its absolute path, grouped from the
    widest scope to the narrowest: every plan on this machine -> the current worker (adapter) -> this plan.
    Only files someone actually reads are listed (R827 dropped daemon/briefs.py, the brief's source code, which
    nobody reads, and default_runtime.json unless it is what decides the worker, i.e. policy.json names no
    adapter; R1253 dropped the adapter folder and the latest start brief; R1398 dropped both policy.json rows:
    the drawer's Policy panel edits those files and shows their paths)."""
    from .. import knowledge as kn
    from .. import userprefs
    from ..daemon.policy import default_runtime
    dpol = snap.dpol or {}
    rt = dpol.get('runtime') if isinstance(dpol.get('runtime'), dict) else {}
    rt = rt or {}
    adapter = rt.get('adapter')
    opts = rt.get('options') if isinstance(rt.get('options'), dict) else {}
    out = []
    # R435: the console is English-only; `what` says in one line who reads the file.

    g0 = 'Settings'     # R13678: your preferences are not skills: their own section, before the skill rows
    g1 = 'All plans on this machine'
    # userprefs.path(), not $AB_CONFIG: a worker's $AB_CONFIG is the adapter's identity config (instance_cmd,
    # plan_cmd), and userprefs deliberately ignores it. family_roots is read via identity.load_config, which is
    # this same file whenever the console runs without $AB_CONFIG (the normal case).
    up = userprefs.path()
    # R2458: the row is named for what it holds for the user (preferences); the file keeps its name, since
    # identity.py reads instance_cmd / plan_cmd / family_roots from the same file
    out.append(dict(_settings_entry(
        'User preferences (config.toml)', 'Your preferences for every family: answer language, where explanations '
        'go, what only you decide, and `style`: extra notes, empty by default. Every daemon puts them into each new '
        'instance\'s brief (instances started after a save get it). Whatever you write in style goes word for word '
        'into every instance\'s brief: add only your own habits (e.g. "fewer tables"), not rules the brief already '
        'has (the old built-in style sentence is now one of those and counts as empty). Language, explanations '
        'and style are set here; what only you decide is changed by hand in the file.',
        up, g0), edit='userprefs'))
    # R1398: no policy.json row here or under "This plan": the Policy panel covers both files (and names them)
    # R1282: accounts.json is not listed: it holds tokens, and the Account section does everything it stores
    n1 = len(out)   # R1417: the action rules row goes here (it needs the adapter, worked out below)

    g2 = 'Worker (current adapter)'
    eff = adapter
    if not (isinstance(adapter, str) and adapter.strip()):
        # policy.json names no adapter: the daemon falls back to the repo default, so that file decides the worker
        out.append(_settings_entry(
            'default_runtime.json', 'The worker the daemon uses, since policy.json names none.',
            DEFAULT_RUNTIME_FILE, g2))
        eff = (default_runtime() or {}).get('adapter')
    # R1253: no row for the adapter folder itself: it is source code, not a document someone reads
    adir = _adapter_dir(eff)
    ac =os.environ.get('AB_CONFIG')
    if ac and os.path.normcase(os.path.abspath(os.path.expanduser(ac))) != os.path.normcase(os.path.abspath(up)) \
            and not (adir and os.path.normcase(os.path.abspath(ac)).startswith(os.path.normcase(adir) + os.sep)):
        out.append(_settings_entry(
            'config.toml ($AB_CONFIG)', 'Identity config (instance_cmd, plan_cmd) the console was started with.',
            ac, g2))
    # R111: headless instances read no rules file; their rules are the start brief the daemon writes (R1305: the
    # rules file for interactive sessions is gone too, so no rules*.md row). R1253: the
    # brief is not listed: it is generated per item (each session's "start" turn shows the one it got).
    # R870/R1417: the rules given at the moment of an action, one set built into brickyard, listed under "All
    # plans". R2472: the row is their source folder (one `<name>/RULE.md` per skill), not a generated page.
    hook = bool(adir) and os.path.isfile(os.path.join(adir, ACTION_RULES_HOOK))
    # R4844: three kinds of skill, three folders, one row each
    src = action_rules_src()
    rows = [_settings_entry(
        'Just-in-time skills',
        'One folder per skill, its text in <name>/RULE.md (the source in the brickyard repo). A worker gets '
        'one skill at the moment it edits the plan, writes a knowledge entry, commits, reviews a PR, asks you, '
        '...; ' + ('sent by the adapter\'s hook or printed by `ab rules`.' if hook else
                   'this adapter has no hook, so a worker sees a skill when `ab rules` prints it.'),
        os.path.join(src, 'jit'), g1),
        _settings_entry('Principles', 'The start brief: every new worker gets these skills when it starts, one '
                        '<name>/RULE.md each.', os.path.join(src, 'principle'), g1),
        _settings_entry('Playbooks', 'One row each in the Playbooks menu; its page posts one card whose body is '
                        'the playbook. One with `default: off` shows only in a plan that turns it on (Policy: '
                        'manual_skills).', os.path.join(src, 'playbooks'), g1)]
    out[n1:n1] = rows
    for k in sorted(opts):
        v = opts[k]
        if isinstance(v, str) and v and ('/' in v or '\\' in v) and os.path.exists(os.path.expanduser(v)):
            out.append(_settings_entry(
                f'runtime.options.{k}', 'Credential / config file the worker is started with.', v, g2))

    g3 = 'This plan'
    # R1891: the drawer shows this row as the editable `## Goal` line (settings()['goal'], POST /api/goal)
    out.append(dict(_settings_entry(
        'task_plan.md', 'Goal: one sentence. Save replaces the `## Goal` line and commits task_plan.md.',
        snap.p['plan'], g3), edit='goal'))
    out.append(_settings_entry(
        'knowledge/', 'Verified findings; a new worker gets the titles that fit its task and reads those entries.',
        os.path.join(kn.home(snap.fdir), 'knowledge'), g3))   # the knowledge repository or the plan folder
    # R3438: this plan's own Just-in-time skills (for this family only), when it has any
    own = os.path.join(kn.home(snap.fdir), 'skills')
    names = {'jit': 'Just-in-time skills', 'principle': 'Principles', 'playbooks': 'Playbooks',
             'manual': 'Playbooks (old folder name manual/; read as playbooks/)'}
    for kind in names:      # R4844: the plan's own skills/<kind>/, the ones it has (R4979: manual/ = playbooks/)
        d = os.path.join(own, kind)
        if os.path.isdir(d):
            out.append(_settings_entry(
                f'skills/{kind}/', f'{names[kind]} of this plan only, one <name>/RULE.md each (the ones for every '
                'plan are in the brickyard repo, under All plans).', d, g3))
    if os.path.isdir(own) and any(os.path.isfile(os.path.join(own, n, 'RULE.md')) for n in os.listdir(own)):
        out.append(_settings_entry(
            'skills/', 'Skills of this plan only in the layout before R4844 (<name>/RULE.md straight in skills/): '
            'still read; move each into skills/jit/, principle/ or playbooks/.', own, g3))
    # R13306-1 (R13379): the family's two config files in its .brickyard repository, each at the path its reader
    # uses (guardrails.spec_path; read_policy_raw reads approval.json from the same folder); a row only when the
    # file exists, since without it the feature is off for this family (as the skills rows above)
    from ..guardrails import spec_path
    from ..daemon.policy import APPROVAL_FILE
    for label, what, p in (
            ('guardrails.json', 'Guardrail metrics: a few numbers judged every day over all families; a card goes '
             'out only when a day falls outside its usual range. Edited in the Memory section.',
             spec_path(snap.fdir)),
            ('approval.json', 'Approval classes of this family (require_approval): kinds of action that wait for '
             'you. Added to the policy file\'s list, never removing a class there. Edited in the Memory section.',
             os.path.join(snap.fdir, kn.HOME_DIR, APPROVAL_FILE))):
        if os.path.isfile(p):
            out.append(_settings_entry(label, what, p, g3))
    # R870: no `_board/` entry: queue data, not a document the user can read and check (the console shows it)
    return out


def adapter_choices(current):
    """R2861: the adapters the console settings panel can select among (auto-discovered manifests, part R2857).
    Each row carries what the panel needs to list and pick one; `selected` marks the one policy.json uses now."""
    from .. import adapters as _adapters
    out = []
    for a in _adapters.discover():
        out.append({'folder': a['folder'], 'name': a['name'], 'description': a['description'],
                    'adapter': a['adapter'], 'options': a['options'], 'credentials': a['credentials'],
                    'install': a['install'], 'error': a['error'],
                    'selected': bool(current and a['adapter'] == current)})
    return out


def settings(snap):
    """R2766: the read-only roster + R2861: the selectable list of worker adapters for the ⚙ settings drawer."""
    dpol = snap.dpol or {}
    rt = dpol.get('runtime') if isinstance(dpol.get('runtime'), dict) else {}
    cur = (rt or {}).get('adapter')
    return {'family': snap.family, 'family_dir': snap.fdir.replace('\\', '/'),
            'adapter': cur, 'adapters': adapter_choices(cur), 'accounts': account_choices(cur),
            'worktrees': worktree_settings(snap), 'code_repos': code_repo_settings(snap),
            'policy': policy_settings(snap), 'goal': goal_setting(snap),
            'userprefs': userprefs_setting(), 'entries': settings_entries(snap),
            'memory': _memory_listing(snap)}


def _memory_listing(snap):
    """R13384: the drawer's Memory section (ui.memory.listing): every memory kind, its entries, add/edit/delete."""
    from .memory import listing
    return listing(snap.fdir)


def userprefs_setting():
    """R2458/R13679: the [user] values of config.toml for the drawer's User preferences form (saved by POST
    /api/userprefs; `base` comes back with the save so an edit made meanwhile in the file is not overwritten)."""
    from .. import userprefs
    return userprefs.form()


def goal_setting(snap):
    """R1891: the `## Goal` line of task_plan.md for the drawer's editable Goal box (saved by POST /api/goal)."""
    from ..control.planschema import goal_text
    try:
        with open(snap.p['plan'], encoding='utf-8') as fh:
            return goal_text(fh.read())
    except OSError:
        return ''


def policy_settings(snap):
    """R1311: the settings drawer's Policy panel — one row per policy key the panel shows (daemon.policy
    POLICY_PANEL): its value in effect for this family, the default, which layer it comes from, when a change
    applies and whether the panel may edit it. Saved by POST /api/policy (actions.set_policy)."""
    from ..daemon.policy import panel
    return panel(snap.fdir)


def code_repo_settings(snap):
    """R1109: the settings drawer's Repos entry — repos this family reads but gets no worktree in (policy
    `code_repos`, {name: checkout}). Read-only for instances: code map, knowledge anchors, as_of, staleness;
    `ab done` never auto-commits there (that is policy `repos`). `unmapped`: repo names this family's knowledge
    anchors/watches use that neither code_repos nor a worktree maps, so their as_of falls back to a date and
    staleness never fires — the reason to add a row."""
    from .. import knowledge as kn
    from ..plan import unmapped_anchor_repos
    cr = (snap.dpol or {}).get('code_repos') or {}
    rows = [{'name': k, 'repo': str(v).replace('\\', '/')} for k, v in sorted(cr.items()) if isinstance(v, str)]
    mapped = {k.casefold() for k in kn.repos(snap.fdir)}
    kd = kn.knowledge_dir(snap.fdir)
    return {'rows': rows, 'unmapped': sorted(unmapped_anchor_repos(kd, mapped)) if kd else []}


def worktree_settings(snap):
    """R730: the settings drawer's Worktrees entry — which code repo each workload of this family gets its own
    git worktree in (kept in the global policy file's families.<name>.worktrees, the only place read: R4738)."""
    from ..daemon.policy import global_policy_path
    wts = (snap.dpol or {}).get('worktrees') or {}
    rows = [{'workload': wl, 'repo': (c.get('repo') or '').replace('\\', '/'), 'base': c.get('base') or 'master'}
            for wl, c in sorted(wts.items()) if isinstance(c, dict)]
    for r in rows:
        r['origin'] = repo_origin(r['repo']) if r['repo'] else None
    g = global_policy_path()
    return {'rows': rows, 'default_workload': snap.family,
            'path': (g or '').replace('\\', '/') or None,
            'shared_checkouts': [] if rows else shared_checkouts(snap.dpol, snap.fdir),
            'same_repo': same_repo_warnings(snap), 'stray_keys': stray_worktree_keys(snap)}


def repo_origin(repo):
    """R9095-1: the Code row's remote, read from git each time (git is the only record; the policy never stores
    it): `git remote get-url origin` -> the URL, '' when the repo has no origin (or is not a git repo)."""
    from ..daemon.worktrees import git
    if not os.path.isdir(repo):
        return ''
    rc, out = git(['-C', repo, 'remote', 'get-url', 'origin'], timeout=10)
    # a token written into an https URL (https://<token>@github.com/...) is not shown
    return re.sub(r'^(\w+://)[^/@]+@', r'\1', out.strip()) if rc == 0 else ''


def stray_worktree_keys(snap):
    """R7391: rows whose workload is no workload of this family: the daemon never gives those a worktree."""
    from ..daemon.worktrees import stray_keys
    names = [w.get('name') for w in ((getattr(snap, 'view', None) or {}).get('workloads') or [])]
    return {'keys': stray_keys(snap.dpol, names), 'workloads': sorted(n for n in names if n)}


def same_repo_warnings(snap):
    """R3905: output places of this family (plan folder, workdirs, `repos`) inside one of its code repos."""
    from .. import modifyguard
    try:
        return modifyguard.same_repo_warnings(snap.fdir, os.path.dirname(snap.p['plan']))
    except Exception:
        return []


_COMMIT_GRANT = re.compile(r'^Bash\(git -C (.+?) commit\b')


def shared_checkouts(pol, fdir):
    """R1088: repos a family without worktrees lets its instances `git commit` in (a `git -C <dir> commit` grant in
    runtime.options.extra_allowed_tools), outside the plan-families root. Parallel instances there share one
    checkout, so one's uncommitted edits can land in another's commit (the R261 problem worktrees fix), and the
    merge queue, precheck, `merges:<n>` and `restart:* --commit` have nothing to act on. Only these families get
    a warning: a family that commits no code (research, course, writing) needs no worktree."""
    opts = (((pol or {}).get('runtime') or {}).get('options') or {})
    root = os.path.normcase(os.path.abspath(os.path.dirname(fdir))) + os.sep
    out = []
    for t in opts.get('extra_allowed_tools') or []:
        m = _COMMIT_GRANT.match(t) if isinstance(t, str) else None
        if not m:
            continue
        d = m.group(1).replace('\\', '/')
        if not os.path.normcase(os.path.abspath(d)).startswith(root) and d not in out:
            out.append(d)
    return out


def account_choices(adapter):
    """R478: what the settings drawer needs for the account picker: whether the family's adapter runs workers
    under a selectable account, the stored account names and the selected one (None = the CLI's own login).
    Names only: a token is never sent to the page."""
    from .. import accounts as _accounts
    from ..adapters import account_help, account_models, supports_accounts
    ok = supports_accounts(adapter) and _accounts.path() is not None
    return {'supported': ok, 'current': _accounts.current() if ok else None,
            'names': _accounts.names() if ok else [], 'model': _accounts.model() if ok else None,
            'models': account_models(adapter) if ok else [], 'help': account_help(adapter) if ok else '',
            'path': (_accounts.path() or '').replace('\\', '/') if ok else None}


