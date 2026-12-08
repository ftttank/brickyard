"""Read side of the console: JSON views over the family's files. Nothing here writes.

Sources (all under the family dir): task_plan.md (spec), _board/board.jsonl (queue), _board/proposals.json
and decisions.jsonl (reconcile proposals), _status/ (instance status), the policy file (~/.config) and
_runtime/instances.json + actions.jsonl + briefs/ (the daemon's registry and log).

Tasks are board requests posted by workload `user`; a request from `user` to `user` is a task the
router could not place ("which workload?"). Requests to `user` from anyone else are questions.

R3058: this file was one 2178-line module and a merge-conflict hotspot; the code now lives in views_*.py by
what it serves, layered so each only imports the ones above it:
  views_snapshot  Snapshot, shared constants / helpers, daemon_down / terminated
  views_tasks     the Tasks tab: cards, thread, stages, ETA, wait / merge / restart status, queue lines, questions
  views_sessions  alerts, sessions & processes, the daemon row, Monitors, residual worktrees, queue, health
  views_waiting   the Alerts list (top of Sessions & processes), power state
  views_settings  MCP gateway / servers, the Settings tab        (independent)
  views_attach    Playbooks, reflect, the attach view            (independent)
This module re-exports every name they define or import, so `views.X` and `from .views import X` keep working.
Patch a name in the module that uses it (e.g. views_snapshot._ID), not here.
"""
from . import views_snapshot, views_tasks, views_sessions, views_waiting, views_settings, views_attach, views_now

for _m in (views_snapshot, views_tasks, views_sessions, views_waiting, views_settings, views_attach, views_now):
    globals().update({k: v for k, v in vars(_m).items() if not k.startswith('__')})
del _m
