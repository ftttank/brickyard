# Control plane (P2)

The control plane covers spec, status, reconcile, user admission, and the dashboard.
It follows `multisession_design.md` §1, §4, §6b and §8 step 1. It is plain files plus one
deterministic script (`python -m brickyard.control`). It uses no model, makes no network
calls and costs zero tokens. **It never starts or stops anything.** It proposes. The user
approves or rejects, and that decision is only recorded. Whoever acts on an approved
proposal (a session, a daemon, or the user in the app) does the actuation.

```
spec (task_plan.md: ## Workloads)  ─┐
status (_status/<wl>/<inst>.json)  ─┼─► reconcile ─► _board/proposals.json ─► approve / reject ─► _board/decisions.jsonl
queue  (_board/board.jsonl)        ─┘        └────► dashboard.md
```

## Files (all under `<project>/.planning/<family>/`)

| File | Written by | What |
|---|---|---|
| `task_plan.md` → `## Workloads` | the user | the spec: desired state |
| `control.json` | the user (optional) | policy: thresholds and the instance cap |
| `_status/<workload>/<instance>.json` | each instance (hook, script loop, by hand) | observed state |
| `_board/board.jsonl` | `ab` (see README) | the queue: requests, decisions, … |
| `_board/proposals.json` | `reconcile` (regenerated) | current proposals + decisions + cleared history |
| `_board/decisions.jsonl` | `approve` / `reject` (append-only) | the user's admission log |
| `_board/control.lock` | control commands | serialises reconcile / approve / reject |
| `dashboard.md` | `reconcile` (regenerated) | the view; never edit |
| `dashboard.md` section `## Board state` (block `<!-- board-state ... -->`) | `reconcile` (R369; moved out of task_plan.md by R1129) | in progress / waiting (on what, commit) / ready unclaimed / blocked by `--after` / open questions to the user (`control/planstate.py` render_block). task_plan.md is the git-tracked spec and is no longer written; policy `plan_state` (default 1) only replaces a leftover block there with a one-line pointer, once, atomic + re-read before replace |
| `progress.md` block `## Session YYYY-MM-DD (board log)` | `reconcile` (R727, policy `plan_log`, default 1) | one line per item that newly became done (an `ab done` or a settled wait): `- R710 [45897859] done 15:40 — <title> → <first result line, not the 'how to verify' line>`. Appended to the end of that day's block (a new block at the end of the file if none); `_board/plan_upkeep.json` holds the board seq already logged (the first run only sets it: no back-fill), and an id already in the day's block is skipped. Same atomic compare-and-swap write as the board-state block; no `progress.md` = nothing written (`control/planupkeep.py`) |
| plan-file budgets | `reconcile` (R727, policy `plan_budget`, default 1; `plan_budget_kb`, default 30) | `progress.md` or `task_plan.md` over budget: runs policy `plan_archive_cmd` on the family dir (`{plan_dir}` filled in, else appended; `~` expanded; bare `python` = this interpreter). The core names no path: the daemon passes its runtime adapter's `plan_archive_cmd()` (Claude Code: the core `ab plan archive` through the abx shim, R1519; `brickyard/plan.py` also holds `ab plan lint`, the knowledge/ admission check) unless the daemon policy sets one (`""` = never). A failed or ineffective run is logged once to `_runtime/plan_upkeep.log` and retried after `plan_archive_retry` (6h). `findings.md` over budget needs judgment, so it becomes one `type: plan-trim` request to the family's workload (else the first ai workload): never two open, none within `plan_trim_cooldown` (24h) of the last one closing |

### Spec: the Workloads table

```markdown
## Workloads
| Workload | Kind (long|script) | Executor (ai|script|human) | Desired (running|paused|N) | Max | Owns (shared resources) | Notes |
|---|---|---|---|---|---|---|
| scripts | long   | ai     | running | 2 | `scripts/`, bot config | shared code |
| mirror  | script | script | running | 1 | game client            | bot         |
| methods | long   | ai     | paused  | 1 |                        | after results |
| user    | long   | human  | running | 1 |                        | me          |
```

- The table is the first one after a heading named `Workloads`, at any level. It ends at the next heading.
- Columns are matched by the first word of the header and may come in any order. Anything in
  parentheses is ignored, so `Kind (long|script)` is fine without escaping. Write `\|` for a
  literal pipe inside a cell.
- `Kind`: `long` or `script`. The `job` kind was removed in R2108 (every instance already does one item
  and ends); a row that still says `job` is listed under "Spec problems" and runs as `long`.
- `Desired`: `running` = 1, `paused` = 0, or a number. `Max` defaults to `max(desired, 1)` and is
  raised to `desired` if it's lower. `Executor` defaults to `ai`; `Kind` defaults to `long`.
- **Row order is priority order** (first = most important). The cap pauses from the bottom up.
- Problems (unknown kind/executor, bad numbers, duplicate rows, a resource with two owners) are
  listed under "Spec problems" on the dashboard. They never crash anything. If the table or the
  file is missing, the spec is empty, and the board-based proposals still work.
- A plan with a Workloads table is daemon-managed, and the rest of its task_plan.md follows plan
  format `ab/v1` ([plan.md](plan.md)); its problems are listed under "Spec problems" too (R1520).

### Status

```
python -m brickyard.control status --plan <project>/.planning/<family>--<workload> --instance <id> \
    [--state running|idle|ending] [--context-pct N] [--note TEXT] [--tokens N] [--cost-usd X]
```
- `--plan` defaults to `$AB_PLAN_DIR` or the brickyard config's `plan_cmd`. The family's top plan
  `<family>/` reports as workload `<family>`. `--family-dir F --workload W` also works.
- `--instance` defaults to `$AB_INSTANCE` or the config (same resolution as `ab`).
- The status file is written atomically (temp file + replace):
  ```json
  {"workload": "scripts", "instance": "3cb7", "state": "idle", "t": 1794964640.2, "ts": "2026-11-17T19:17:20-06:00",
   "state_since": 1794960000.0, "started_t": 1794950000.0, "context_pct": 40.0, "note": "on R12",
   "tokens": 120000, "cost_usd": 1.5}
  ```
  `state_since` survives reports that repeat the state, which is what the idle rule measures.
  Telemetry (`context_pct`, `tokens`, `cost_usd`) persists until it is re-reported. `note` is per report.
- **Stale**: a status older than `stale_after` (default 30m) means the instance is presumed gone.
  A *live* instance is fresh and `running` or `idle`; `ending` is not live. Instances should
  report at least every `stale_after` (an adapter's per-turn hook does this naturally).

## Reconcile

```
python -m brickyard.control reconcile [--family-dir F] [--dry-run] [--json]
    [--stale-after 30m] [--idle-after 2h] [--unblock-after 30m] [--unread-after 24h] [--max-total N]
```
`--family-dir` defaults to the family of `$AB_PLAN_DIR`, else the current folder. Policy comes from
built-in defaults, then `control.json` (same keys, `snake_case`, durations like `"2h"`), then flags.

| Kind | Proposed when | Id |
|---|---|---|
| `start` | a non-human spec workload has no live instance and Desired > 0, or it has ready items (even if paused) | `start:<wl>` |
| `scale` | 0 < live < Max and (live < Desired, or ready independent items > live). It always proposes +1. | `scale:<wl>:<target>` |
| `pause` | live instances and (spec says paused and there are no ready items or claims), or (AI workload, every live instance idle ≥ `idle_after`, no ready items, no claims), or the family's live AI instances exceed `max_total` (lowest-priority rows first) | `pause:<wl>` |
| `unowned` | an open item addressed to a workload that is not in the spec (nobody can claim it), or a ready item an idle daemon instance of its workload, holding no claim, has left unclaimed for `unclaimed_after` (15m). Merely queued (items ahead, a cap full, plan usage, the daemon down) is not `unowned`: the console shows that on the item (R465) | `unowned:<item>` |
| `unblock` | an open request/incident's `after` deps are all done, nobody claimed it for `unblock_after` | `unblock:<item>` |
| `stale` | a claim whose lease expired (the item folded back to open), or one whose holder's status is stale or `ending` | `stale:<item>` |
| `unread` | a decision older than `unread_after` that some addressed workloads haven't `ab read`. For a decision to `*`, every known non-human workload except the author must read it. | `unread:<item>` |

R2937: there is no codify proposal or `codify-review` card any more (R2299 had made the proposal a card; both are gone, and `_board/handlers.json` is no longer read). A family that keeps doing one step the same way, or whose code shows architecture signals, gets a family-scoped Just-in-time skill through Reflect instead. The old policy keys `plan_codify`, `codify_after`, `codify_cooldown` are ignored. Reconcile still counts done items per `type` that an AI instance handled (items to/from `user`/`human`, console-recorded answers `ui` and /pln-open `pln-open-readonly` never count, R440), for the dashboard and the console only.

Details:
- *Ready* means open, claimable (request/incident), addressed to that workload (not `*`), with all
  `after` deps done. Ready items are independent of each other by construction.
- *Handled by AI* means the item's claimer (or addressee, if it was force-done) is an `ai` workload,
  or isn't in the spec. Items done by instance `router`, or by an instance of a `script` workload,
  don't count.
- Human workloads (executor `human`, plus the addresses `user` and `human`) are never started or
  paused. Open requests addressed to them appear under "Waiting on you → Addressed to you".
- With `max_total` set, `start`/`scale` for AI workloads are charged against the cap in priority
  order. Those that don't fit are not proposed and are listed as "held back by cap" on the dashboard.
- An idle-pause of a workload whose spec says `running` tells you to also set Desired to `paused`.
  Otherwise `start` is proposed again on the next run, because the spec is the source of truth.

### Stable ids and decisions

A proposal's id is `<kind>:<subject>`. It keeps that id, its `first_t`, and the user's decision
for as long as the condition holds on consecutive runs. When the condition clears, the proposal
moves to `cleared` (the last 100 are kept). If the condition comes back later, it becomes a
**new** proposal `<kind>:<subject>#<n>`, so an old approval or rejection never carries over to
a new situation. A rejection is sticky only while the same condition persists.

```
python -m brickyard.control approve <id> [--family-dir F] [--by user] [--note TEXT]
python -m brickyard.control reject  <id> [--family-dir F] [--by user] [--note TEXT]
python -m brickyard.control proposals [--family-dir F] [--all] [--json]
python -m brickyard.control spec [--family-dir F] [--json]
```
- `approve`/`reject` work only on an *active* proposal. An unknown or cleared id exits with code 4.
  Each call appends one line to `decisions.jsonl` and refreshes `proposals.json` and `dashboard.md`.
  Use `--no-refresh` to skip the refresh. The latest decision for an id wins, so you can change your mind.
- `decisions.jsonl` line:
  ```json
  {"seq": 1, "t": 1794964640.3, "ts": "…", "id": "start:bot", "decision": "approve", "by": "user", "note": null,
   "proposal": {"kind": "start", "subject": "bot", "workload": "bot", "summary": "…", "reason": "…", "action": "…"}}
  ```
- `proposals.json` (sorted keys, indent 1): `family`, `generated_t`, `generated`, `policy`,
  `proposals` (each has `id`, `key`, `kind`, `subject`, `workload`, `summary`, `reason`, `action`,
  `detail`, `first_t`, `state` = open/approved/rejected, `decided_t`, `decided_by`, `decision_note`),
  `cleared` (the same fields plus `cleared_t`), and `gens` (generation counter per key).
- Exit codes: 0 ok, 2 usage, 4 not found / not allowed.

### Determinism

Reconcile is a pure function of (spec, status files, board log, handlers, previous
`proposals.json`, decisions log, policy, now). `$AB_NOW` pins *now*. The same inputs give the
same bytes in `proposals.json` and `dashboard.md`, and the tests check this.

## Dashboard (`dashboard.md`)

The dashboard is regenerated by every `reconcile` / `approve` / `reject`. Its split follows the
console (R2668): there is no Queue section.
1. **Waiting on you**: open proposals (id, what, why, suggested action, since) with the
   approve/reject command (unread decisions are open proposals too); requests addressed to you;
   approved proposals nobody has acted on yet; rejected ones that are still true (folded); spec problems.
2. **Board state**: the `planstate.render_block` block (in progress / waiting / ready / blocked / questions).
3. **Workloads**: one row per spec workload, plus any workload seen in status files or addressed
   by open work (marked *not in spec*). Columns: kind, executor, desired / live (max), fresh
   instances with state and context %, max context %, last activity (status reports and board
   events), backlog (ready / waiting / claimed). Under the table one line of card counts (ready,
   not started behind --after, claimed and paused, done, cancelled, unread decisions).
4. **Monitors**: the console's Monitors rows (`dashboard.monitor_rows`): one per condition a card waits
   on (paused `ab wait` card, card posted with --after, closed card's recheck), from `board.card_waits`
   and worded by `board.waits_for`, and one per ready card nobody claimed (queued for, N ahead, and
   the daemon's recorded reason from registry `not_started`). Judged from the board file only: no live
   merge count and no kept processes (those need the console's facts).
5. **Cost & health**: board events, posts, and completions in the last 24h; lease expiries;
   live / ending / stale instances; tokens and $ summed from live statuses; open work addressed
   outside the spec; the cap and anything held back; done-by-AI per item type (information only).
   Wakes vs baseline, plan drop-outs, over-budget files, and tokens per type are
   placeholders until runtime telemetry exists.

## Typical loop

1. The user writes the Workloads table.
2. Each instance's adapter hook runs `status` every turn (and `--state ending` on exit).
3. Something cheap runs `reconcile`: a turn-end hook, a scheduled task, or the user. It is
   idempotent, so running it often is fine.
4. The user reads `dashboard.md` and runs `approve` / `reject`.
5. A session or the user acts on approved proposals (for example starts an instance named
   `<family>/<workload>#n`). The next reconcile sees the new status and clears the proposal.

## Not covered here (later phases / adapters)

- Actuation: `start`/`stop` of instances goes through the Agent Runtime Interface (adapters, a
  local daemon). Approval is only recorded.
- A router that runs scripts per item type (§6b): there is none, and reconcile no longer
  counts items per type (R3026).
- Policy pre-authorization (§7d), where in-policy actions skip approval. `max_total` is the only policy enforced today.
- Goals / milestones, contracts, decision gates (§7b), recurring items.
- Per-type token cost, wakes per day, plan drop-outs: these need adapter telemetry.
