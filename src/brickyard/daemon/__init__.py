"""Local "kubelet" daemon (spec §7d): acts on the control plane inside a user-set policy.

It reads and writes files only, and drives agent instances through the Agent Runtime Interface
(`brickyard.runtime`). Default = full automation inside the policy (~/.config/brickyard/policy.json): start, scale,
rotate at the context threshold, wake, pause. Out-of-policy actions wait for the user.

    python -m brickyard.daemon [--family-dir F] [--runtime SPEC] run [--once] [--dry-run] [--interval 60s]
    python -m brickyard.daemon ... tick [--dry-run]       (= run --once)
    python -m brickyard.daemon ... status | init-policy | approve ID | reject ID

Files (under the family dir; the policy is not one of them, R4805): _runtime/instances.json (registry),
_runtime/actions.jsonl (action log), _runtime/briefs/ (every text sent), _runtime/daemon.lock; once a day the
records older than policy board_compact_after move to _runtime/instances_history.jsonl / _runtime/actions/<day>.jsonl.
"""
from .core import Busy, Tick, summary, tick  # noqa: F401
from .policy import DEFAULT_POLICY, load_policy, write_template  # noqa: F401
