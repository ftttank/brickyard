"""Local web console (spec §7d/§8 end state): a vendor-neutral page served by the core on 127.0.0.1.

    python -m brickyard.ui --family-dir <project>/.planning/<family> [--port 8765] [--runtime SPEC]

Columns: Tasks (submit + live cards; unrouted tasks and hosted questions under Needs you), Sessions & processes
(on top an Alerts block: held daemon actions, questions no task card hosts, budget/cap and other alerts; then
workloads, instances, daemon, queue, cost; R9064: no Waiting on you column any more), and an attach pane (one more turn for a daemon instance through the Agent Runtime Interface).

A pure view over the family's files with no state of its own; every button is a write through the
existing modules (board, control, daemon, runtime). See docs/ui.md.
"""
from .router import route  # noqa: F401
from .server import make_server  # noqa: F401
