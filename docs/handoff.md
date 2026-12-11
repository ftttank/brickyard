# Hand-offs (vendor-neutral)

One card, one instance: the daemon starts an instance for one ready card, and the instance ends when it
holds no card any more (`done`, or its wait settled; `core_lifecycle.done_worker`). An instance whose context
is nearly full before its card is finished is **rolled**: it writes a hand-off and retires, and a fresh
instance picks up the same card(s) (`brickyard.handoff`). (The separate one-off Job channel,
`brickyard.jobs`, was removed in R2108: an ordinary instance already does one item and exits.)

The module starts or stops nothing. Under the daemon only the daemon starts instances (a rotation's
successor too); without one, the user or a launcher does. The core only records state and renders briefs.

## Hand-off record
Posted to the board as a `notice` from the workload **to itself**, item type `handoff`, JSON body:
```json
{"handoff": 1, "workload": "scripts", "instance": "<old instance id>",
 "doing": "what it was in the middle of", "next": "the single next step",
 "threads": ["open thread", "..."], "notes": "", "plan_dir": "<abs plan dir>",
 "released": [{"id": "R12", "title": "...", "from": "female"}], "kept": []}
```
- Writing it **releases every claim the instance holds** first (unless `--keep-claims`), so the
  successor can claim them at once instead of waiting for the lease to run out.
- A notice from a workload to itself is not shown in that workload's inbox (it is "its own
  broadcast"), so the successor reads it explicitly: `latest_handoff(board, workload)` or
  `handoff show --latest`. Reading it with `show` marks it read by the workload (the `readers` list),
  which tells adapters the successor has picked it up.
- The plan files stay the durable state; the hand-off adds what the plan does not carry: held
  claims, the in-flight step, open threads.

## Rotation protocol (the retiring instance)
1. Finish the current atomic step; start nothing new.
2. Flush: new findings into findings.md, progress onto the board (`ab note` on the items you hold).
   Under the daemon the live state is the board and reconcile's `board-state` block in dashboard.md (R1129);
   instances never write progress.md (reconcile appends to it only with policy `plan_log=1`, off by default
   since R2312); a plan without a board flushes its status and next step.
3. `python -m brickyard.handoff write --doing "…" --next "…" [--thread "…"]… [--note "…"] [--plan-dir P]`.
4. Under the daemon, end the turn: the daemon starts the successor with a self-contained brief. Without
   one, have the successor started with it (`handoff brief` renders the neutral part; adapters prepend
   their setup steps, e.g. how to arm the plan).
5. Stop. Don't keep working in parallel with the successor.

## Successor protocol
1. Arm the same plan; do not read task_plan.md / progress.md in full: the hand-off and the cards carry the
   state (R7481).
2. `handoff show --latest` → what was in flight, next step, open threads, released claims.
3. `handoff reclaim --latest` → claims each released item back and prints each one as `ab claim` does (fields,
   linked cards, "Thread so far"). Reported as `lost` = another
   instance claimed it first (leave it); `gone` = it was finished or cancelled meanwhile.
4. `ab inbox` (not `--all`), then continue from the next step.

If the old instance died without a hand-off, its claims return to open when their lease expires
(default 4h); the successor proceeds from the plan alone.

## CLI
```
python -m brickyard.handoff [--board B] [--as W] [--instance I] <cmd>
  write --doing T --next T [--thread T]... [--note T] [--plan-dir P] [--keep-claims] [--json]
  show  [ID | --latest] [--json] [--no-ack]
  reclaim [ID | --latest] [--lease 4h] [--json]
  brief [--plan-dir P] [--ab-cmd CMD] [--handoff-cmd CMD] [--step S]... [--rules PATH]
```
Exit codes as in `ab`: 0 ok, 2 identity missing, 3 conflict, 4 not found.
