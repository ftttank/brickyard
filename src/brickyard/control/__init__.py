"""Control plane (P2): spec, status, reconcile proposals, user admission, dashboard.

Deterministic and token-free. It reads files and writes files; it never starts or
stops anything. Actuation stays with whoever approves a proposal.

Family directory layout (`<project>/.planning/<family>/`):
  task_plan.md                 spec: the `## Workloads` table (written by the user)
  control.json                 optional policy overrides (thresholds, cap)
  _status/<workload>/<inst>.json  status reported by each instance
  _board/board.jsonl           the queue (see brickyard.board)
  _board/proposals.json        reconcile output (regenerated)
  _board/decisions.jsonl       the user's approve/reject log (append-only)
  dashboard.md                 regenerated view

Entry point: python -m brickyard.control <cmd>
"""
from .reconcile import decide, load_policy, reconcile  # noqa: F401
from .spec import load_spec, parse_spec  # noqa: F401
from .status import read_statuses, write_status  # noqa: F401
