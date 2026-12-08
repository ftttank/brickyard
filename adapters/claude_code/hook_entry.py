"""R9589: the one entry for every Claude Code hook of a daemon instance. It dispatches by event and tool to
the hooks that used to be separate processes, and merges their answers:

  PreToolUse   plan_write_guard (Write), modify_guard and brickyard.causegate (Write/Edit/MultiEdit/NotebookEdit,
               when the instance has a board), action_rules_hook (the moments said before a call)
  PostToolUse  action_rules_hook (the moments after a call + file_knowledge), handoff_hook's checkpoint (every
               tool, when $AB_ROTATE_TOKENS is set)

A deny from either guard wins (reasons joined, in that order); every additionalContext is joined. One part that
raises is skipped and the others still answer: a broken hook never blocks a call (as each hook did alone).

Why (R9589): each hook was one cold Python process (1.6-2.1 s each on this machine, of which bare interpreter
start-up alone 0.4-1.5 s under the load of the other workers), and an Edit went through two before and two after:
about 8 s per Edit. Two ways in, chosen by runtime_claude.instance_settings:

- resident mode (the default): an HTTP hook to the instance's own resident supervisor (brickyard.resident,
  `POST /hook`), which keeps this module loaded: no process per call. The supervisor lives exactly as long as
  the instance's claude process; its environment is the instance's (board, instance, plan and family folders),
  set by the daemon, which a project settings file cannot change. If it cannot be reached Claude Code counts it
  a non-blocking error and lets the call through, as a broken command hook did.
- per_turn mode: one command hook per event, `python hook_entry.py [--board B --instance I --family-dir F
  --plan-dir P]` (hook JSON on stdin; prints the merged answer or nothing; exit 0): one process, not two or three.

Guard arguments: `guard` = {'board', 'instance', 'family_dir', 'plan_dir'}; from the command line (per_turn) or
from the supervisor's environment (resident, guard_from_env). No board or instance: no modify guard.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
if os.path.join(REPO, 'src') not in sys.path:
    sys.path.insert(0, os.path.join(REPO, 'src'))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

GUARD_TOOLS = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')     # = modify_guard.TOOLS (not imported for it)


def guard_from_env(env):
    """The modify guard's arguments from an environment the instance cannot change (the supervisor's), or None."""
    if not (env.get('AB_BOARD') and env.get('AB_INSTANCE')):
        return None
    return {'board': env['AB_BOARD'], 'instance': env['AB_INSTANCE'], 'family_dir': env.get('AB_FAMILY_DIR'),
            'plan_dir': env.get('AB_PLAN_DIR')}


def _parts(data, env, guard):
    """-> [hook output dict or None] of every hook this call goes to, each computed on its own."""
    event = data.get('hook_event_name')
    tool = data.get('tool_name') or ''
    jobs = []
    if event == 'PreToolUse':
        if tool == 'Write':
            def pwg():
                import plan_write_guard
                return plan_write_guard.decide(data, env)
            jobs.append(pwg)
        if guard and tool in GUARD_TOOLS:
            def mg():
                import modify_guard
                return modify_guard.decide(data, guard['board'], guard['instance'], guard.get('family_dir'),
                                           guard.get('plan_dir'))
            jobs.append(mg)

            def cg():    # R12158: a card's first code edit waits for its cause (brickyard.causegate)
                from brickyard import causegate
                return causegate.decide(data, guard)
            jobs.append(cg)
    if event in ('PreToolUse', 'PostToolUse'):
        def ar():
            import action_rules_hook
            return action_rules_hook.decide(data, env)
        jobs.append(ar)
    if event == 'PostToolUse' and env.get('AB_ROTATE_TOKENS'):
        def cp():
            import handoff_hook
            ids = [i for i in (env.get('AB_INSTANCE', ''), data.get('session_id', '')) if i]
            t = handoff_hook.checkpoint_text(data.get('transcript_path') or '', ids,
                                             int(handoff_hook._num(env.get('AB_ROTATE_TOKENS'))), env)
            return {'hookSpecificOutput': {'additionalContext': t}} if t else None
        jobs.append(cp)
    out = []
    for job in jobs:
        try:
            out.append(job())
        except Exception:
            out.append(None)    # a broken part never blocks the call nor silences the others
    return out


def dispatch(data, env=None, guard=None):
    """Hook input -> the merged hook output dict, or None when no hook has anything to say."""
    env = os.environ if env is None else env
    deny, ctx = [], []
    for o in _parts(data, env, guard):
        hso = (o or {}).get('hookSpecificOutput') or {}
        if hso.get('permissionDecision') == 'deny':
            deny.append(hso.get('permissionDecisionReason') or '')
        if hso.get('additionalContext'):
            ctx.append(hso['additionalContext'])
    if not deny and not ctx:
        return None
    hso = {'hookEventName': data.get('hook_event_name') or 'PostToolUse'}
    if deny:
        hso.update(permissionDecision='deny', permissionDecisionReason='\n\n'.join(r for r in deny if r))
    if ctx:
        hso['additionalContext'] = '\n\n'.join(ctx)
    return {'hookSpecificOutput': hso}


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    try:
        import argparse
        ap = argparse.ArgumentParser()
        for k in ('--board', '--instance', '--family-dir', '--plan-dir'):
            ap.add_argument(k)
        a = ap.parse_args()
        g = ({'board': a.board, 'instance': a.instance, 'family_dir': a.family_dir, 'plan_dir': a.plan_dir}
             if a.board and a.instance else None)
        res = dispatch(json.loads(sys.stdin.buffer.read().decode('utf-8')), guard=g)
        if res:
            print(json.dumps(res, ensure_ascii=False))
    except BaseException:
        pass   # a broken hook must never block the instance
    sys.exit(0)
