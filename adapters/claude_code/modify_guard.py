"""PreToolUse hook for daemon instances (board R3580, part of R3556; user answer R3567=A): while the item an
instance works on is not authorized to modify what its family maintains (`modify` explicitly False), refuse a
Write / Edit / MultiEdit / NotebookEdit inside the family's code repos and their worktrees (R3905: a Code
blocklist; the plan folder's knowledge/ and _scratch/ and the board folder stay open). R3994: every family's code
repos, each family folder's skills/, wiki.md and policy.json, and the global policy file are closed too. The rule
itself is brickyard.modifyguard; an instance whose items are all authorized or not stated gets no output at all,
except R4096 (user answer R4099=A): a Reference checkout (policy `code_repos`) is refused to every instance,
authorized or not; runtime_claude.reference_rules denies the git verbs that change it.

Why a hook: a PreToolUse `permissionDecision: deny` holds in every permission mode and before allow rules
(code.claude.com/docs/en/hooks-guide "Hooks and permission modes", read 2026-11-25); permission rules cannot
express "everything but these folders", and `Write(<path>)` deny rules are not honoured (R1065).

Not covered: a file written by a shell command (Bash / PowerShell redirection, a script). The hook never sees
those paths; runtime_claude.unauthorized_rules narrows the git commands, the rest is the refusal text.

Board, instance and folders come from the command line the adapter wrote into the process's `--settings`
(runtime_claude.instance_settings), not from the environment: a project settings file's `env` reaches hook
processes, and a worker can write such a file.

As a hook:  python modify_guard.py --board <dir> --instance <id> [--family-dir <dir>] [--plan-dir <dir>]
            (hook JSON on stdin; prints a deny decision or nothing; exit 0)
A hook that breaks lets the call through (as plan_write_guard.py): only an explicit False restricts, and a
guard that fails closed would stop every file write of every instance when the board cannot be read.
"""
import argparse
import json
import os
import sys

TOOLS = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')
MATCHER = '|'.join(TOOLS)


def _core():
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), 'src')
    if src not in sys.path:
        sys.path.insert(0, src)
    from brickyard import modifyguard
    return modifyguard


def decide(data, board, instance, family_dir=None, plan_dir=None):
    """Hook input -> hook output dict, or None to let the call through."""
    if (data.get('tool_name') or '') not in TOOLS:
        return None
    ti = data.get('tool_input') or {}
    path = ti.get('file_path') or ti.get('notebook_path') or ''
    reason = _core().refusal(path, board, instance, family_dir, plan_dir, data.get('cwd'))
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
        ap = argparse.ArgumentParser()
        for k in ('--board', '--instance', '--family-dir', '--plan-dir'):
            ap.add_argument(k)
        a = ap.parse_args()
        out = decide(json.loads(sys.stdin.buffer.read().decode('utf-8')), a.board, a.instance, a.family_dir,
                     a.plan_dir)
        if out:
            print(json.dumps(out, ensure_ascii=False))
    except BaseException:
        pass   # a broken hook must never block the instance
    sys.exit(0)
