# Dynamic ingress: what a busy instance does with a new user instruction (vendor-neutral)

The user may talk to any instance at any time (spec §6a): in an interactive session, or as a note on the
card a daemon instance holds. There is no front desk: whichever instance receives a new instruction while it
is working applies these rules. Inputs it needs: its own workload and current card, and the board.

One card, one instance: the daemon starts one instance per ready card (within the family's cap and budget),
and an instance ends when it holds no card any more. No instance stays around to take further work, and no
instance starts, stops or messages another (the headless rules in every daemon brief); new work reaches an
instance only as a card the daemon starts it for.

## Before anything: keep the channel open
- Run anything long (builds, test suites, simulations, downloads) in the background, so new
  instructions reach you between steps instead of after the command.
- An explicit user instruction counts as admission: you may post a card for it without asking again, within
  any policy the user set (spend, irreversible actions, direction always need approval). Starting the
  instance for it is the daemon's job, within the cap. Proposals you make on your own initiative still need
  approval.

## Decide, in this order (first match wins)
| # | The new instruction… | Do | Why |
|---|---|---|---|
| 1 | is tiny: a short answer or a few minutes of work, no conflict with your current files | finish the current step, then do it; resume the current card | a fresh instance has to load its context first, which costs more than a tiny job |
| 2 | touches the files you are editing, or needs your current card's result | **enqueue**: `ab post --to <your workload> --title … --body … --after <current item>` | parallel edits conflict; doing it early means rework |
| 3 | is anything else: another workload's work, or your own workload's but on disjoint resources | **post a self-contained card** (`ab post --to <workload> …`) and keep working; the daemon starts a fresh instance for it (in its own worktree) when the cap allows, otherwise it stays queued and the dashboard shows it as waiting | independent, so parallelism pays; bounded concurrency |

Notes on the cases:
- A live instance of the target workload does not take the new card: it holds its own card and ends with it.
- Work for another instance always goes through the board. That gives the claim, the lease, the result
  path, and a record if the start fails. (The separate Job channel, `jobs post / brief / capacity /
  pending`, was removed in R2108; an ordinary item does the same.)
- Never hand another instance a pointer to "this conversation": the item must stand alone —
  background, goal, inputs and files, done-criteria, how to report.

## Tell the user, in one line, which branch you took
"Queued as R14 after the current step" / "Posted R15 to `scripts`; a fresh instance takes it and reports on
the board". Then continue the current card.

## Results come back through the board
The instance that takes the card reports with `done --fields-file` / `report` posts; they reach the
requester's inbox (or wake the card that waits on them). No acknowledgements, no FYI messages; the user sees
pending and finished work on the board view / dashboard.
