"""Hook for daemon instances (board R574): hand an instance the rules it needs only while doing one thing, at the
moment it does it, once per instance and topic. The texts are brickyard.actionrules (also `ab rules <topic>`).

Which call is the moment for which topic is not written here: each topic's folder says it
(src/brickyard/actionrules/<topic>/RULE.md, `trigger:` lines; the sentence put before the text is its `head:`).
This file only knows how to check a trigger line against a call, and what the path classes mean on this machine
(PATH_CLASSES: they depend on the instance's environment).

PostToolUse triggers: the call went through; the text asks the instance to check what it just did.
PreToolUse triggers: context only, never a permission decision, so what is allowed does not change. Used for a
call the permission layer refuses for good headless: a refused call never reaches PostToolUse, so it is said
before it. (R7212: the one topic that held a call back once, `subagent`, is gone; no topic refuses a call.)

Why a hook: these rules sat in every start brief and cost context on items that never got to that moment.
The knowledge writing rules (R531: the first edit of a .md under the plan's knowledge/) are the topic
`knowledge` here (R1252); their own hook, knowledge_rules_hook.py, was an empty shell and is gone (R2415).

Installed only through the --settings the claude_code runtime passes to the instances it starts
(runtime_claude.py, instance_settings); the user's ~/.claude/settings.json and interactive sessions are untouched.
The plan family (which topics apply, R2047) is the folder name of $AB_FAMILY_DIR (actionrules.family_of).
The plan comes from $AB_PLAN_DIR (else $AB_FAMILY_DIR), the lint command the knowledge rules name from $AB_PLAN_LINT.

As a hook:     python action_rules_hook.py      (hook JSON on stdin; prints additionalContext or nothing; exit 0)
"""
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

STATE_DIR = os.path.join(tempfile.gettempdir(), 'brickyard-action-rules')   # = actionrules.GIVEN_DIR
PLAN_FILES = ('task_plan.md', 'progress.md')


def _norm(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def plan_dirs(env):
    out = []
    for k in ('AB_PLAN_DIR', 'AB_FAMILY_DIR'):
        d = env.get(k)
        if d and d not in out:
            out.append(d)
    return out


def _full(path, cwd):
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    return _norm(path)


def _under(full, d):
    return full.startswith(_norm(d) + os.sep)


def home_config(full, env):
    """Is `full` under the user's home config (~/.claude, ~/.config)?"""
    home = env.get('USERPROFILE') or env.get('HOME') or os.path.expanduser('~')
    return any(_under(full, os.path.join(home, d)) for d in ('.claude', '.config'))


def plan_file(full, plans, env):
    """Is `full` task_plan.md / progress.md right in one of the plan dirs? -> that plan dir."""
    for d in plans:
        if os.path.dirname(full) == _norm(d) and os.path.basename(full) in PLAN_FILES:
            return d
    return None


def knowledge_entry(full, plans, env):
    """Is `full` a .md file under the knowledge/ dir of one of the plan dirs? -> that plan dir (R531)."""
    if not full.lower().endswith('.md'):
        return None
    for d in plans:
        kd = os.path.join(_home(d), 'knowledge')    # R9083-2: plan folder or <Code repo>/.brickyard
        if os.path.isdir(kd) and _under(full, kd):
            return d
    return None


def worktree_knowledge(full, plans, env):
    """R9809: is `full` a .md under `.brickyard/knowledge/` of another checkout (the instance's worktree) while a
    plan's knowledge home is `<main checkout>/.brickyard`? -> that plan dir. Such an edit rides the branch and
    conflicts at merge; the entry belongs in the home's copy (committed on master by `ab plan knowledge commit`).
    R11131-1: with a card knowledge worktree (AB_KNOWLEDGE_HOME) as home, an edit in the knowledge repository's
    main checkout is the wrong copy too (the daemon is its one writer)."""
    seg = os.sep + os.path.join('.brickyard', 'knowledge') + os.sep
    if not full.lower().endswith('.md') or os.path.normcase(seg) not in full:
        return None
    card = bool((env or {}).get('AB_KNOWLEDGE_HOME'))
    for d in plans:
        h = _home(d)
        if (card or os.path.basename(os.path.normpath(h)) == '.brickyard') and not _under(full, h):
            return d
    return None


def _home(d):
    """R9083-2: where the plan's knowledge/ and skills/ are (brickyard.knowledge.home); the plan dir on any error."""
    try:
        from brickyard import knowledge as kn
        return kn.home(d)
    except Exception:
        return d


def outside_plan(full, plans, env):
    """Is `full` outside every plan dir (code; knowledge/, _scratch, … are not) and its knowledge home?"""
    return not any(_under(full, d) or _under(full, _home(d)) for d in plans)


# the path classes a `trigger:` line may name: (full path, plan dirs, env) -> truthy (a str = the plan dir it is in)
PATH_CLASSES = {'plan-file': plan_file, 'knowledge-entry': knowledge_entry, 'worktree-knowledge': worktree_knowledge,
                'outside-plan': outside_plan,
                'home-config': lambda full, plans, env: home_config(full, env)}


def _dir_outside_plan(m, cwd, plans):
    """R6275 (#1): a command trigger whose regex has a `dir` group (`git -C <dir> commit`) fires only when that dir
    (else the call's cwd) is outside every plan dir: a commit of knowledge/ or task_plan.md is not a code commit,
    so the commit and recheck rules (~3700 chars) are not given for it. A regex without the group: any match."""
    if 'dir' not in m.re.groupindex:
        return True
    full = _full((m.group('dir') or '').strip('"\'') or cwd or os.getcwd(), cwd)
    return outside_plan(full, plans, None) and full not in {_norm(x) for p in plans for x in (p, _home(p))}


def topics_of(data, env):
    """Hook input -> [(topic, plan dir)] of the rules this call is the moment for, in the topics' `order`. The
    moments are the topics' own `trigger:` lines (brickyard.actionrules.hook_triggers). R2183: one call can be
    the moment of more than one topic (`git commit`: commit, recheck); each is given the first time.
    R6087: a topic with `each: trigger` is named `<topic>#<n>` per trigger line it matched (n from 0), each line
    its own moment."""
    from brickyard import actionrules
    tool = data.get('tool_name') or ''
    ti = data.get('tool_input') or {}
    event = 'PreToolUse' if data.get('hook_event_name') == 'PreToolUse' else 'PostToolUse'
    plans = plan_dirs(env)
    plan = plans[0] if plans else None
    out = {}
    fam = actionrules.family_dir_of(env)
    rs = actionrules.rules_of(fam)
    nth = {}
    # R2047/R3438: the product's topics and this family's own (<family dir>/skills/); no other family's
    for name, ev, tools, kind, arg in actionrules.hook_triggers(fam, scoped=True):
        nth[name] = nth.get(name, -1) + 1
        topic = f'{name}#{nth[name]}' if rs[name].get('each') else name
        if ev != event or tool not in tools or topic in out:
            continue
        if kind == 'path':
            path = ti.get('file_path') or ''
            hit = path and arg in PATH_CLASSES and PATH_CLASSES[arg](_full(path, data.get('cwd')), plans, env)
            if hit:
                out[topic] = hit if isinstance(hit, str) else plan
        elif kind == 'input':
            if ti.get(arg):
                out[topic] = plan
        elif kind == 'command':
            m = re.search(arg, (ti.get('command') or '').strip())
            if m and _dir_outside_plan(m, data.get('cwd'), plans):
                out[topic] = plan
    return list(out.items())


def first_time(key, state_dir=None, note=''):
    """True once per key (instance + topic): a marker file remembers it was shown. `note` (R4375): the digest of
    the text given, kept in the marker, so the daemon can tell the instance holds an old version
    (actionrules.changed_given) and not hand it a Quote."""
    from brickyard.actionrules import marker_name
    sd = state_dir or STATE_DIR
    try:
        os.makedirs(sd, exist_ok=True)
        fd = os.open(os.path.join(sd, marker_name(key)), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            if note:
                os.write(fd, note.encode('utf-8'))
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        return False
    except OSError:
        return True     # no state: showing it twice is better than never


def decide(data, env=None, state_dir=None):
    """Hook input -> hook output dict, or None when there is nothing to say."""
    env = os.environ if env is None else env
    from brickyard import actionrules
    inst = env.get('AB_INSTANCE') or data.get('session_id') or ''
    texts = []
    fam = actionrules.family_dir_of(env)
    rs = actionrules.rules_of(fam)
    for key, plan in topics_of(data, env):
        topic, _, part = key.partition('#')     # R6087: `<topic>#<n>`, one trigger line of an `each` topic
        if inst and not first_time(f'{inst}.{key}', state_dir, actionrules.digest(rs[topic])):
            continue
        text = (f'[brickyard] {rs[topic]["head"]} (shown once):\n'
                + actionrules.text(topic, plan.replace('\\', '/').rstrip('/') if plan else None,
                                   env.get('AB_PLAN_LINT') or None, fam, int(part) if part else None))
        texts.append(text)
    # R3406: the knowledge entries on the code file just read/edited, once per instance and entry (file_knowledge.py)
    try:
        import file_knowledge
        kt = file_knowledge.context(data, env, os.path.join(state_dir, 'knowledge-hook') if state_dir else None)
        if kt:
            texts.append(kt)
    except Exception:
        pass    # never in the way of the rules above or of the call
    if not texts:
        return None
    return {'hookSpecificOutput': {'hookEventName': data.get('hook_event_name') or 'PostToolUse',
                                   'additionalContext': '\n\n'.join(texts)}}


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    try:
        out = decide(json.loads(sys.stdin.buffer.read().decode('utf-8')))
        if out:
            print(json.dumps(out))
    except Exception:
        pass   # a broken hook must never block the instance
    sys.exit(0)
