# Dynamic ingress: what a busy instance does with a new user instruction (vendor-neutral)

The user may talk to any instance at any time (spec §6a). There is no front desk: whichever
instance receives a new instruction while it is working applies these rules. Inputs it needs:
its own workload and current task, the board, and the family's cap N (`$AB_CAP`, or the family
spec once it has one).

## Before anything: keep the channel open
- Run anything long (builds, test suites, simulations, downloads) in the background, so new
  instructions reach you between steps instead of after the command.
- An explicit user instruction counts as admission: you may start an instance for it without
  asking again, within the cap and within any policy the user set (spend, irreversible actions,
  direction always need approval). Proposals you make on your own initiative still need approval.

## Decide, in this order (first match wins)
| # | The new instruction… | Do | Why |
|---|---|---|---|
| 1 | is tiny: a short answer or a few minutes of work, no conflict with your current files | finish the current step, then do it; resume the current task | starting an instance costs a 50-100k-token warm-up |
| 2 | touches the files you are editing, or needs your current task's result | **enqueue**: `ab post --to <your workload> --title … --body … [--after <current item>]`, and add it to your plan's next steps | parallel edits conflict; doing it early means rework |
| 3 | belongs to another long-lived workload that has a live instance | **post a request** to that workload (`ab post --to <workload> …`); its instance takes it at its next turn | no warm-up; the owner of those resources does it |
| 4 | is independent: another workload without a live instance, or your own workload but disjoint resources | **post a self-contained item** (`ab post --to <workload> …`) and keep working; the daemon starts a fresh instance for it (in its own worktree) when the cap allows, otherwise it stays queued and the dashboard shows it as waiting | independent, so parallelism pays; bounded concurrency |

Notes on the cases:
- "Live instance" (case 3): `ab list` shows the workload's claims. If unsure, treat it as case 4: the
  posted item is addressed to that workload either way, so whichever instance comes first claims it.
- Work for another instance always goes through the board. That gives the claim, the lease, the result
  path, and a record if the start fails. (The separate Job channel, `jobs post / brief / capacity /
  pending`, was removed in R2108; an ordinary item does the same.)
- Never hand another instance a pointer to "this conversation": the item must stand alone —
  background, goal, inputs and files, done-criteria, how to report.

## Tell the user, in one line, which branch you took
"Queued as R14 after the current step" / "Posted R15 to `scripts`" / "Posted R16; a fresh instance
takes it and reports on the board". Then continue the current task.

## Results come back through the board
Spawned instances and other workloads report with `done --fields-file` / `report` posts, which reach
the requester's inbox at its next turn. No acknowledgements, no FYI messages; the user sees
pending and finished work on the board view / dashboard.
