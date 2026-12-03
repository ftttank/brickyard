"""PreToolUse hook for daemon instances (board R1168 / R1023, user answer R1139=A): refuse a Write that would
overwrite an existing plan file, so the planning rule "Edit, never Write, for existing plan files" is enforced
where it is checked instead of relying on the agent remembering it (R1013 §3 rule 2).

Why a hook: policy.json deny rules do not apply to Write(<path>) (measured R1065); they do apply to Edit.

Guarded (only when the file already exists; creating a new file stays allowed):
  .planning/<plan>/task_plan.md, findings.md, progress.md
  .planning/<plan>/knowledge/**   (any existing file)
  the same files under the instance's own $AB_PLAN_DIR / $AB_FAMILY_DIR (R574: plans kept outside `.planning`)
The refusal for task_plan.md / progress.md also carries the plan rules (brickyard.actionrules `plan`, R574).
progress.md is guarded too: instances of a daemon-managed plan never write it, and a Write over it would clobber
the board log reconcile generates (same "Edit, never Write" rule).

Installed only through the --settings the claude_code runtime passes to the instances it starts
(runtime_claude.py, instance_settings); the user's ~/.claude/settings.json and interactive sessions are untouched.

As a hook:     python plan_write_guard.py      (hook JSON on stdin; prints a deny decision or nothing; exit 0)
"""
import json
import os
import sys

PLAN_FILES = ('task_plan.md', 'findings.md', 'progress.md')


def _plan_rest(full, env):
    """-> (plan dir, [the file's path parts inside it]) or (None, None). A plan folder is `.planning/<plan>` or,
    R574, the instance's own $AB_PLAN_DIR / $AB_FAMILY_DIR (plans kept outside a `.planning` folder)."""
    for k in ('AB_PLAN_DIR', 'AB_FAMILY_DIR'):
        d = (env or {}).get(k)
        if d:
            d = os.path.normpath(os.path.abspath(d))
            if os.path.normcase(full).startswith(os.path.normcase(d) + os.sep):
                return d, [p.lower() for p in full[len(d) + 1:].replace('\\', '/').split('/') if p]
    raw = [p for p in full.replace('\\', '/').split('/') if p]
    parts = [p.lower() for p in raw]
    try:
        i = len(parts) - 1 - parts[::-1].index('.planning')
    except ValueError:
        return None, None
    if len(parts) < i + 3:
        return None, None
    lead = '/' if full.replace('\\', '/').startswith('/') else ''
    return lead + '/'.join(raw[:i + 2]), parts[i + 2:]


def guarded(path, cwd=None, env=None):
    """-> the reason to refuse a Write to `path`, or '' when it may go ahead."""
    if not path:
        return ''
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    full = os.path.normpath(os.path.abspath(path))
    if not os.path.isfile(full):
        return ''   # a new file: Write is the way to create it
    plan, rest = _plan_rest(full, env)
    if not rest:
        return ''
    if len(rest) == 1 and rest[0] in PLAN_FILES:
        kind = rest[0]
    elif len(rest) >= 2 and rest[0] == 'knowledge':
        kind = 'knowledge/' + '/'.join(rest[1:])
    else:
        return ''
    # R2187: the reason is the sent skill `hook-plan-guard` (brickyard/actionrules/hook-plan-guard/RULE.md).
    # R574: for task_plan.md / progress.md the plan rules come with it (`{plan-rules}`), not in the brief.
    try:
        src = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'src')
        if src not in sys.path:
            sys.path.insert(0, src)
        from brickyard import actionrules
        rules = ''
        if kind in ('task_plan.md', 'progress.md') and actionrules.applies('plan', actionrules.family_dir_of(env)):
            rules = actionrules.text('plan', plan.replace('\\', '/'))      # R2047: the topic's scope
        return actionrules.render('hook-plan-guard', {'plan-rules': bool(rules)},
                                  {'file': kind, 'plan-rules': rules})[0]
    except Exception:   # the skill cannot be read: the Write is refused all the same, in these few words
        return f'[brickyard plan guard] {kind} already exists: change it with Edit, not Write.'


def decide(data, env=None):
    """Hook input -> hook output dict, or None to let the call through."""
    if (data.get('tool_name') or '') != 'Write':
        return None
    ti = data.get('tool_input') or {}
    reason = guarded(ti.get('file_path') or '', data.get('cwd'), os.environ if env is None else env)
    if not reason:
        return None
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    try:
        out = decide(json.loads(sys.stdin.buffer.read().decode('utf-8')))
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except Exception:
        pass   # a broken hook must never block the instance
    sys.exit(0)
