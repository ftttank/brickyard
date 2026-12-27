# The daemon: local "kubelet" + policy layer (spec §7d)

Default = **full automation inside a policy the user writes once**. The daemon starts instances,
rotates them at the context threshold, wakes them when an answer or note for their card arrives, scales them up and pauses
them, with no clicks. Anything outside the policy (over the $/day budget, over a cap, a change of
direction, irreversible, an install) is left for the user. The daemon and the console only read
and write files; agents are driven through the **Agent Runtime Interface** (`brickyard.runtime`),
so the daemon has no idea which agent product runs an instance (§0b).

Why a separate local process: in-app session tools (start a session, send it a message) only work from
inside a session. A small local process can launch headless agent CLI processes instead.

```
policy.json ─┐                         ┌─► runtime.start / send / stop ─► per instance: supervisor on 127.0.0.1:<port>
spec/status/ ├─► tick: observe → status → reconcile → decide → actuate ─┤        └─ one long-lived agent process
board        ┘                         └─► decisions.jsonl (by: policy), _runtime/*, _status/*
```
The default runtime is **resident** (see "Resident runtime" below): every instance works one card and is one
agent process, kept running across that card's turns and owned by a small supervisor that listens on its own localhost port, like one uvicorn worker per
instance. The daemon (kubelet) only starts supervisors, posts turns to their ports and reads their health;
supervisors survive daemon and console restarts (pod-like). `mode: "per_turn"` keeps the older model: one
headless process per turn, nothing running between turns.

## Running it
```
python -m brickyard.daemon --family-dir <project>/.planning/<family> init-policy      # once; writes ~/.config/brickyard/policy.json, then edit it
python -m brickyard.daemon --family-dir F --runtime adapters/claude_code/runtime_claude.py:ClaudeRuntime tick --dry-run --show-text
python -m brickyard.daemon --family-dir F run                 # tick every `interval` (policy), until Ctrl-C
python -m brickyard.daemon --family-dir F tick                # one tick (= run --once)
python -m brickyard.daemon --family-dir F status              # instances (and resident ports), spend today, what waits on you
python -m brickyard.daemon --family-dir F approve <id>        # a held daemon action, or a reconcile proposal
python -m brickyard.daemon --family-dir F reject  <id>
python -m brickyard.daemon --family-dir F stop <instance|name> [--why …]   # stop one instance (ends `stopped`)
python -m brickyard.daemon --family-dir F clear <instance|name>            # hide a failed one from the console
```
- `--runtime` defaults to `runtime.adapter` in policy.json (a path relative to the repo or the cwd, or
  `module:Class`); `--runtime-opt key=value` (JSON value) overrides `runtime.options`. `fake` is the
  scripted test runtime.
- `--dry-run` runs the whole tick read-only: it prints every approval, start and send with the exact
  command the adapter would run, and writes nothing (no registry, no decisions, no status files, no
  dashboard) and starts nothing. `--show-text` adds each brief / message.
- `run` holds `_runtime/run.lock` (one `run` per family); each tick holds `_runtime/daemon.lock`, and `_runtime/work.lock` too while no owner executor runs (the
  executor's ticks hold only `work.lock`; registry saves merge what each changed, R15612).
  A failing tick is logged (`tick_error`) and the loop continues.
- `--family-dir` defaults to the family of `$AB_PLAN_DIR`, else the current folder.

### Starting it so it outlives whoever started it; the watchdog (`detach.py`, `daemon/watchdog.py`, board R464)
On 2026-11-18 at 06:06 the Claude desktop app updated itself. The daemon, the console and two instances had been
started from a session inside the app, so they were in the app's process tree and job object, and they ended
with it. For 3.5 hours nothing ran and nothing noticed. So:
```
python -m brickyard.daemon --family-dir F --runtime adapters/claude_code/runtime_claude.py:ClaudeRuntime start --console-port 8797   # first time
python -m brickyard.daemon --family-dir F start               # later: from _runtime/daemon.json + console.json
python -m brickyard.daemon --family-dir F watchdog            # the scheduled check (below)
python -m brickyard.daemon --family-dir F install-watchdog    # an install: only on the user's approval
python -m brickyard.daemon --family-dir F uninstall-watchdog
```
- **Detached start.** `start` (and the watchdog's restarts) creates the process -- a launcher, R10306-4 -- with
  `detach.spawn`; a launcher starts its children as plain child processes, which it hands its log's handles (pythonw.exe does not inherit them) and which share its detachment. On Windows that is WMI `Win32_Process.Create` through
  PowerShell: the parent is `WmiPrvSE.exe`, so the process is in no job of the caller and survives the caller,
  its app and its console; its window is hidden (`ShowWindow=SW_HIDE`), so it has a hidden console that git,
  claude and python inherit (no flashing windows, R88). WMI cannot redirect output and its
  `EnvironmentVariables` replaces the whole environment, so the full environment is passed (minus `AB_INSTANCE`; the
  adapter drops its vendor's session variables when it starts an agent) plus `AB_STDIO_LOG`; the
  daemon's and the console's `main()` first point stdout/stderr at that file (`detach.adopt_log`). If WMI fails,
  CreateProcess with `CREATE_BREAKAWAY_FROM_JOB`, then without (the message says it then still ends with the
  caller). Elsewhere: a new session (`setsid`). Logs: `_runtime/logs/daemon.out.txt`, `_runtime/console.log`.
- **`start`** starts only what is down; with no record yet it takes `--runtime …` / `--console-port N`.
- **The watchdog** runs outside the daemon: a scheduled task of the current user (`install-watchdog`: at logon
  +30s and every 5 minutes, hidden, `pythonw`, 3 retries a minute apart; if Windows refuses the logon trigger
  without admin rights, only the repeating one, which also runs after a reboot once the user is logged on).
  Each run (one at a time, `_runtime/watchdog.lock`): the daemon is down when nobody holds `run.lock` (a
  process, or its launcher, that is alive without the lock is given 65s: a restart between two children), or
  stuck when the step its run loop is in (`_runtime/daemon_step.json`) has run longer than `watchdog_stale` (30m;
  R10370-1 — a slow tick alone no longer counts); a stuck one is killed with
  its launcher (pid and creation time must match `daemon.json`), then it is started from `daemon.json`. A console
  whose process is gone is started from `console.json`, unless its launcher still runs (it is restarting). Any restart: a line in `_runtime/logs/watchdog.log`, an action in `actions.jsonl`, a notice to
  the user on the board ("看门狗：… 停了，已重新启动", or "… 停了，重启失败") and a Windows notification.
- **Instances that ended while no daemon ran.** The first tick of a `run` (not a hand-over) records an
  instance whose turn process is gone without a result as `stopped`, reason `随宿主进程结束（守护进程不在时）`,
  not `failed` (it did not crash on its own); a resident instance whose process is gone, likewise. Its claims
  follow the usual rules (the lease lapses). Later ticks keep the failure path.
- **Console header:** a `daemon down` badge (red) only when nobody holds run.lock (`run loop off`); otherwise
  `now <step> · <age>` shows the run loop's current step, with a `slow step` (warn) or `stuck` (red, past
  `watchdog_stale`) badge.

## One tick (deterministic given files, runtime answers and *now*; `$AB_NOW` pins it)
1. **Observe**: for each instance whose turn was in flight, `runtime.alive`; a finished turn is read
   with `runtime.telemetry` → cost (added to today's spend), context %, tokens, plan usage. Three failed turns in a row (or a first turn that never got a
   conversation id) mark an instance `failed`.
2. **Status**: writes `_status/<workload>/<instance>.json` (`running` while a turn is in flight,
   `idle` between turns, `ending` once stopped) so reconcile counts the daemon's instances as live.
3. **Reconcile** (`brickyard.control`), with `max_total` from the policy as the cap.
4. **Proposals**: in policy → appended to `decisions.jsonl` with `by: "policy"` and actuated; out of
   policy → left open (and listed in `status` under "waiting on you" with the reason). A proposal the
   *user* approved is actuated even if it is out of policy: that approval is the user's decision.
   Rejected proposals are never actuated.
   | kind | daemon action | auto-approved when |
   |---|---|---|
   | start / scale | start instance(s) via the runtime | executor `ai`; within `max_total`, the spec's Max, `usd_per_day`; `scale` not in `require_approval` |
   | pause | stop the workload's instances (see Pauses) | the spec says paused, or the family is over the cap; all live instances are the daemon's |
   | stale | R13913: the card goes back to the queue (`give_back`), a fresh instance takes it; a holder that is still a live daemon instance is stopped instead (its cards go back). No instance is pointed at it: one card per instance leaves none free, and the holder cannot be woken (it is the one that looks gone). A card already open again (lease ran out) needs nothing. R20016: the next instance takes over the worktree the holder left, with its commits and uncommitted changes (`left_work`; a note on the card says so); the merge queue does not land that half-done branch by itself | the holder is an instance the daemon started and its process is confirmed gone (`auto_back`, R20015), at most twice per card (`MAX_AUTO_BACK`), the card is not parked with `ab wait`, and `takeover` is not in `require_approval`. Else never: a holder that only went quiet (e.g. the user's own session) may come back, so it is held for the user |
   | unblock / unread / unowned | none (notify class: nothing to approve, never a held action; the console shows an `unowned` as a warn alert, R465). R13913: an `unblock` card is ready backlog that backlog scale starts a fresh instance for | never |
5. **Rotation** (an instance whose context grew too large on its card), see below.
6. **Stopping**: instances being paused.
7. **Wakes**, see below.
8. **Console restarts**, see below. (Daemon restarts run between ticks, see below.)
9. Save the registry; append to the action log; re-run reconcile so `dashboard.md` is current.

Turns are what spend, not idle instances: an instance between turns makes no model calls. (A resident
instance keeps its process and its memory between turns; a per-turn one has no process at all.)
`max_concurrent_turns` bounds turns in flight; work beyond it waits for a free slot (in policy, not
an approval).

### Starts and briefs
Every start gets a self-contained brief (written to `_runtime/briefs/<instance>-<turn>.md`):
- **every instance is a peer** (R345, back to the v2 model "pods are peers"; there is
  no resident or dispatcher role, and R299 point 2 "the resident does not code, it dispatches, answers and
  merges" is void). Every instance gets the same brief: the adapter's setup steps (e.g. arm the plan), the
  **one** ready item the daemon already claimed for it (preclaim, R240), do it, `ab done` or `ab wait`, end the
  turn. R7216: when no item can be claimed for it (none ready, the claims lost their race), the instance is not
  started (log `no_item`, queue line "no ready item it could claim"). If the workload has an
  unread hand-off (or this is a rotation successor), the brief is the hand-off successor brief instead
  (`handoff show --latest`, `reclaim --latest`). One task per instance (fixed, for every instance; the
  `worker_one_task` switch is gone since R5253): the daemon stops an instance whose turn ended while it holds no claim and has posted no hand-off, so the next
  item gets a fresh instance (~30k context) instead of one carrying every earlier task. An instance that keeps
  an item claimed (waiting on the user) stays. A Quote of a card is new work like any other: a fresh instance
  takes it, its brief carrying the Thread so far (R12617 removed the R4353 exception that kept a finished
  instance warm for 5 minutes and sent the Quote to its session; `actions.jsonl` lines `warm`, `quote_resume`
  and `quote_fresh` before it are history).
  - What a privileged session used to do is ordinary work or code: **routing** is code (the console router's
    `@workload` prefix, else the top-level workload, R2837; "the top-level workload" means that workload's queue, whoever is free claims it); **splitting** is done by the
    worker who claims the item (it posts the parts that stand alone with `--parent` and runs `wait --on
    children`);
    **answering the user** is an ordinary item; **merging** is a merge-queue script the daemon runs (rebase
    on master, tests 0 failures, `--ff-only`; a conflict or failure becomes an item); **plan state**
    is a marked `board-state` block reconcile rewrites from the board (R362=A; landed in R369,
    `control/planstate.py`); since R1129 it lives in dashboard.md, not in the git-tracked task_plan.md. R710=A / R725: a daemon-managed task_plan has no `## Next Step`; its
    `## Direction` changes only on a user decision; progress.md is generated by reconcile (R710-2): the
    **progress log** (one line per done item in the day's `## Session … (board log)` block — off by default
    since R2312, `plan_log=0`, because the board itself is the human-readable history via `ab list --state done`; set
    `plan_log=1` to also mirror it here) and **plan-file
    budgets** (archive via the adapter's `plan_archive_cmd`, a `plan-trim` request for findings.md) are
    reconcile's (R727, `control/planupkeep.py`, see control.md). (The goal-drift check, R1005/R1163, was
    removed with the Goal Ledger it read: R445 / R449 = B.) The **wiki refresh** is not reconcile's any more
    (the R1010 daily auto refresh was removed in R2553: of 467 instances only the refresh cards read wiki.md),
    and R8245 removed the Wiki playbook and the console's Wiki button as well. Old policy keys `plan_wiki` / `plan_wiki_after` / `plan_wiki_guide` are
    ignored. So the briefs' "flush"
    (`briefs.flush_step`, used by the rotate and pause turns) is: findings into findings.md, progress onto
    the board (`ab note`); task_plan.md and progress.md are not hand-edited.
    **knowledge/ (R1027, R1351):** a plan dir with a `knowledge/` subdir (one `<slug>.md` per entry, front
    matter `title:`/`anchor:`) switches the knowledge rules over (`brickyard/knowledge.py`): briefs, flush
    and the successor brief say "edit/add knowledge/<slug>.md, run the plan lint (runtime `tool_cmds()['lint']`,
    exported to instances as `AB_PLAN_LINT`), `git -C <plan> commit … -- knowledge/<file>`"; the R1025 check
    turns on with knowledge/ alone and then needs the line to name an entry (slug, title, or an old findings.md
    `###` heading) or none (findings.md-only plans: any knowledge line, as before); plan-trim never fires on
    knowledge/ (R13568: no size cap; knowstale's review decides entry by entry), only on findings.md > 30KB.
  - One brief, no role: landed in R368 (registry `role` is always `peer` since the job channel was removed in R2108; `briefs.peer_brief`). Triage
    (R370: the router marked a request with 2+ questions, 2+ numbered parts or >1200 characters
    `type=triage`, "only split, do not implement") was removed in R2007: it read only the words and was rarely
    followed (R1991). The merge queue landed in R373
    (`daemon/mergequeue.py`, below under worktrees). The R372 router classifier was removed in R2837.
  Every brief also says: run only the test files for the code you changed; never the full suite (R532: only
  the merge queue runs it). The turn's test runs must end with 0 failures (R315): `ab done` / `ab wait` by an
  instance read its newest turn's raw output (`brickyard.turnaudit.gate`): the largest pytest run of the turn
  must be clean, or each failing test must be named in the result's `explain` and pass in a later run that names it.
  `ab done --force` skips it.
- **Notes added after the claim** (R532): a note by the user (`user`/`human`) on a claimed item, added after
  the claim, is "late" until something names it as `note <seq>` (`board.late_user_notes`: the done/wait
  result's `explain`, the wait's result, or a later note by an instance). `ab show` prints `!!` before it and a summary
  line; the inbox (and so the prompt hook) lists it first, every time, for the instance holding the item (for a
  waiting item: every instance of the workload); the daemon sends a `user note` wake to the holding instance
  (when it is idle; always on since R5216); `ab done` / `ab wait` refuse (unless `done --force`) and
  list the notes until `explain` has a `note <seq>: …` line for each.
- **A result that points to a note** (R2630): `ab done` / `ab wait` refuse (unless `done --force`) an `explain`
  that sends the reader to a note ("已在 note 里回答", "见 note 2590", "see the note") while the item holds an
  instance-written note of 200+ chars (`board.answer_left_in_note`). The user reads results (task card, a
  parent's children list, a Quote, question replies); an item with no task card of its own (one an instance
  posted, e.g. `ab plan reflect`) shows its notes nowhere.
- **turn audit** (R315): the console's turn history shows, per turn, tool errors, how many a permission check
  denied (expand to see which commands) and the turn's pytest runs, parsed from turn-N.jsonl
  (`Runtime.turn_audit`), not from what the instance reports. A kind of call denied 2+ times
  (`turnaudit.denial_key`, e.g. `Bash: git merge`; every chained command, `a && b` / `a; b` / `VAR=… cmd`, is
  one kind) is not asked about (R6087, the user's answer R6065: the answer was nearly always "write it another
  way", and an answer reached no later instance). The daemon writes it into the family's own Just-in-time skill
  `<family dir>/skills/jit/denied/RULE.md` (`daemon/deniedskill.py`): one `PreToolUse Bash,PowerShell command
  <pattern>` trigger line and one paragraph per kind (`each: trigger`), an existing pattern never twice (the
  pattern matches the program at the start of the command and the first word after its options, so a word only
  inside an argument such as a commit message does not fire it, R6364), and
  commits that file to the plan repo (the user sees it in git and can delete a line with its paragraph). Its
  `class:` names the wish, habit and interface parts, so a review knows which is which; a family's own `class:`
  lines stay when a kind is added (R17493). The
  action-rules hook gives that paragraph just before the next call of that kind, once per instance and line.
  The paragraph says what to do instead: known ways for kinds refused on purpose (`git merge` in a worktree,
  R5562; `git checkout -- <file>` in the shared plan repo, R5987), "split it" for chaining, else "do not retry or work around it; ask
  with `--type unblock`". A kind an allow rule covers in some form (the policy's rules or the runtime's own, e.g.
  the brief's `python …/abx.py *`) gets no line: the refusal was about the form, which the brief gives, and a
  line keyed on the program would fire before every granted call too (R8247). A grant that is really missing is asked by the instance that cannot go on, not by the
  daemon. Edit/Write refusals have no command to match: counted in the audit only. R423: only turns that end
  after this check first ran count (registry `denials_v`); a denial the current `extra_allowed_tools` /
  `add_dirs` would now allow (`turnaudit.allowed_by`), from an instance started before policy.json last
  changed, is not counted. Registry `denials[<kind>].written`: the commit, or why nothing was written.
- **Scaling 0..Max** (R345): the number of instances of an AI workload follows its queue (one instance per card). Ready,
  unclaimed items → `scale` up by the backlog, one instance per ready item, up to Max (
  the spec's Max column, `max_total`), and only while `usd_per_day` allows.
  Empty queue and no instance holding a claim → scale to **0**; a new item (a user message included) starts a
  fresh instance that claims it. No instance is kept warm for its own sake.
- All briefs end with the headless rules: communicate only through the board and plan files; never start,
  stop or message other sessions; on a rotation request flush, write the hand-off and end the turn
  (the daemon starts the successor); the policy's agent-side approval classes (irreversible, direction,
  install, paid runs) go to the user as a board request.
- Env given to every turn: `AB_BOARD`, `AB_WORKLOAD`, `AB_INSTANCE` (= the conversation id),
  `AB_PLAN_DIR` (if the plan folder exists), `AB_FAMILY_DIR`, `AB_RUNTIME_DIR`, `AB_DAEMON=1`;
  the adapter adds its own (e.g. `AB_CONFIG`). Working dir: `workdirs[<wl>]`, else `workdir`, else the
  project root (`<root>` of `<root>/.planning/<family>`). Name: `<family>/<workload>#n`.

### Rotation (rolling replace, §6)
- Trigger: the instance's last turn ended with at least `rotate_at_tokens` context tokens (default 150000,
  whatever the model's window; the runtime reports them as `context_tokens`), **or** the instance posted a
  hand-off on its own (e.g. a hook told it to). Not while a background job of its own (or the turn that job woke
  it for) is in flight (`Tick.own_jobs_running`, R17952): an `ab done` queued in the background is waited for.
  Handed in, the instance ends; refused, it is rotated once its own turn ends. R4530 removed the old % of the window
  threshold
  (`rotate_at_pct`): on a 1M window 85% is 850k and never came first; an old policy file naming it still loads.
- No cold wake (R13880, was R241): a wake (reply, note, or the resume after a plan-limit window)
  for an idle instance that still holds its card goes to the same conversation however long it sat idle; only
  `rotate_at_tokens` hands a large context on. `cold_wake_idle_s` / `cold_wake_tokens` left in a policy file are
  ignored.
- In-turn checkpoint (R299, R4440): the daemon gives every turn `AB_ROTATE_TOKENS` = `rotate_at_tokens`; the
  Claude adapter then layers a PostToolUse hook on that process only (`--settings`, not the user's settings
  files): `handoff_hook.py --checkpoint` gives the sent skill `hook-checkpoint` once when the context passes the
  token limit (R4513: no repeats). It asks first which parts another worker could start now (`ab post
  --parent`), then whether to carry on (the work still needs what was read) or to hand off with the findings
  and their file:line. R6530 removed the time signal (`AB_CHECKPOINT_S` = `eta_default` from `AB_TURN_T`): in
  3 days it led to no mid-task split (R6495).
- Plan write guard (R1168, user answer R1139=A): the same per-process `--settings` always carries a PreToolUse
  hook on `Write` (`plan_write_guard.py`) that refuses a Write over an **existing** `.planning/<plan>/`
  `task_plan.md`, `findings.md`, `progress.md` or any existing file under `knowledge/`, telling the agent to use
  Edit; creating a new file passes. A hook because policy.json deny rules do not apply to `Write(<path>)` (R1065).
- Modify guard (R3580): the same `--settings` carries a PreToolUse hook on `Write|Edit|MultiEdit|NotebookEdit`
  (`modify_guard.py`, rule in `brickyard/modifyguard.py`). While an item the instance claimed has `modify`
  explicitly false (not authorized to change what the family maintains), a file write is refused inside the
  family's code repos (policy `worktrees.*.repo`, `code_repos`) and their instance worktrees, except under the
  plan/family folder's `knowledge/` or `_scratch/` or the board folder; everywhere else it may write (R3905: a
  Code blocklist only, since a project's code and its output never share a repo; the earlier `data_dirs`
  allowlist is gone). The console's Code section warns when an output place of the family (plan folder,
  `workdir(s)`, `repos`) sits inside a Code repo. Items with `modify` true or unset: no effect. Board and
  instance are on the hook's command line, not read from the environment. For a file
  write the hook fails open. On `Bash|PowerShell` it reads the git commands of the line (R17510, `brickyard/gitcmd.py`)
  and refuses one that changes a code repo, or names no repo; when the board or the policy cannot be read it refuses
  (fails closed). The adapter also drops the allow rules for such git (`unauthorized_rules`). There is no deny rule
  per repo: Claude Code copies `--disallowedTools` into each instance's context. Other shell writes (a redirect, a
  script) are not seen; under permission mode `auto` they are up to the classifier.
  An instance with its own worktree changes code only there, whatever its `modify` (R20551): a file write or a git
  change in a Code repo's main checkout or in another instance's worktree is refused. Open: a file git ignores in the
  main checkout, the plan / family folder and knowledge, `git merge` into the main checkout when `merge_queue` is off,
  and a git command whose folder cannot be told. Only the Claude adapter has these hooks.
  `modify: prompts` (R16901; `brickyard/promptscope.py`): a knowledge review reconcile posts, and every card it sets
  off, may correct prompts without the user's tick. The hook lets it write the plan's own `skills/` and, in the repo
  that holds `prompts/brickyard/actionrules`, the files of `PROMPT_FILES` (the shared rules, the
  program's `*.prompts.md` text files) and `TEST_FILES`; other code (a program file, whatever changes in it), other families'
  skills, the policy file, `guardrails.json`, `approval.json` and the user's preferences are refused. It has a
  worktree and git rights, so `ab done` / `ab wait` also check the files its commits change (`cli._prompts_only`).
  Allow changes on its question lifts the limit (`Board.grant`).
  A Reference checkout (policy `code_repos` that is not also a Code repo) is read-only for every instance,
  authorized or not (R4096): the hook refuses writes into it and, there, git add, commit,
  checkout, restore, apply, stash, reset, switch, merge, rebase, cherry-pick, revert, am, rm, mv
  (`gitcmd.GIT_WRITE`). Clone, fetch, pull and deleting the whole folder are not refused by this.
- Cause gate (R12158, R12148-2): the same hook, for an instance whose held card may modify. Its first file write
  inside a code repo or worktree (the modify guard's list, minus `knowledge/`, `_scratch/`, the board) is refused
  until the card has a cause on record: `ab cause <id> --wrong --first --lost --delete --repro` (the wrong judgment,
  who first knew the right answer, why it did not get there, what the change deletes, a reproduction that fails
  now) or `ab cause <id> --not-a-fix "<why>"`. It is a note on the card in those words, so the console shows it
  with its time next to the result and commits; the folded item keeps it as `cause` (`brickyard/causegate.py`).
  A parked card (waiting), no card held, writes outside code and shell writes are not gated; it fails open.
  R12148-3: every to-do of a checklist (a Plan card's, or an unauthorized card's that proposes a change, R17955) carries a `cause` in the same form (refused without one). A card
  posted for that item (its body starts `R<plan>-<n> | …`) inherits it (`causegate.planned_cause`: its parent's
  Quote chain, then the card the id names); so does the authorized card that Quotes the list, for the one to-do no card
  under it was posted for (`causegate.own_todo`). The brief and the gate show it. A fix cause is not taken on trust: the
  card runs its repro first, then `ab cause <id> --confirm "<failing output now>"`; a repro that no longer fails
  means the plan's premise is gone: the card finds the cause again and records it with the five fields plus
  `--not-reproduced "<what it shows now>"` (re-typing the plan's cause or --not-a-fix is refused).
- Rules for one moment of work (R574): `action_rules_hook.py`, in the same `--settings`. PostToolUse: the first
  edit of `task_plan.md`/`progress.md` (topic `plan`), a background process (`proc`), the first code change or
  `git commit` (`commit`), the first change of a `.md` under the plan's `knowledge/` (`knowledge`, R531: the
  rules for writing an entry; also `ab plan knowledge rules <plan_dir>`; the start brief points at them in its
  step on recording knowledge). PreToolUse, context only and never a permission decision: before a call that is
  refused for good (`refused`). Once per instance and topic; texts in `brickyard.actionrules`, also printed by
  `ab rules <topic>` (the way for a runtime without hooks). `ab post --to user` prints the `ask` rules itself.
  The start brief names the topics in one line.
- At the threshold the daemon sends one turn: "flush the plan, `handoff write …`, end your turn; do not
  start a successor".
- The successor is started **only after the predecessor's hand-off exists and its turn has ended**;
  then the predecessor is stopped (`ending`). If `rotate_attempts` (2) rotation turns pass without a
  hand-off, the successor starts from the plan alone (claims return when their lease expires).
- `autostart_handoff: false` (or `rotate` in `require_approval`) makes every successor start wait for
  `approve rotate:<workload>:<instance>`. The budget also holds a successor start.
- A rotation replaces one instance with one: it is not charged against the caps.

### Wakes (one more turn for an idle instance; never for FYI)
| Wake | Sent when (since the workload's last delivered wake) |
|---|---|
| reply | a request the workload posted with `--wait` is done / cancelled by someone else; a question to `user`/`human` wakes even without `--wait`, and also on a user note (R561). It goes to the instance that posted it (else one holding a claim on an item the question names: refs, parent, ids in title/body). If neither is live, a closed question's answer is not woken to some other idle instance (it holds its own item and would drop it): `orphan_replies` takes it back to the card that asked (R1134, R3865; below); a user note on a still-open question still goes to the idlest |
| note | the user added a note to an item an instance of the workload holds (R532): to that holder |
| limit resume | the plan-usage window an instance was cut off in (holding a claim) has reset (R1575, `limit_resumes`) |
New ready work wakes nobody (R5216: the `work` wake and the `wake.*` switches are gone): a fresh instance takes
it (backlog scale), or a running instance's inbox hook shows it.
Notices, decisions, changes and reports never wake anyone (§6: no FYI wakes). A wake goes only to the instance it
is about; when no live instance holds that card nobody is woken (R13880: the fallback to any idle instance of the
workload is gone; the card's next instance reads the note). While that instance is in a turn the wake waits (the
adapter's hooks may show it sooner). A wake is one short message: what arrived, then "handle it, record, flush,
end your turn". These wakes are always on. R13913: reconcile's `unblock` / `stale` proposals wake nobody (one card
per instance: an idle instance holds its own card); see the proposal table above.

**Answers nobody is left to take (R646, `orphan_replies`, after the wakes).** With one task per instance the
instance that asked the user a question has usually stopped before the answer arrives, and a reply wake
reaches live instances only; the unread answer then kept the user's task in Working forever (the console's
follow-up, `awaiting_followup`). So for a question to the user that is answered/cancelled, not read by its
asking workload, not acted on (no later item of the workload names it, no done result of it names it), while
**no live instance of that workload can take it** — none is the poster or holds a claim on an item the
question names (R1134: before, any live instance of the workload blocked this, so with several instances it
never fired and the reply wake went to an unrelated idle instance that dropped it):
the answer goes back to **the card that asked**, never to a daemon forward card (R3865, the user's R3855 A).
Whose question it is comes from `board.question_owner`; ids only mentioned in the body count only when the
question has no parent/ref/after/chain link. In this order:
1. a claimed card of the workload whose wait names the question (`--on user` with the card named,
   `after:`/`child:<q>`, or children with q its child) → released back to open with the answer
   (`release_user_wait`) and a note carrying it, so a fresh instance takes the card on. A `user` wait is
   released only once every question the card asked this round is answered (R4799, `round_unanswered`): one
   instance then gets all the answers; until then (or while something else it waits on is pending) the
   question is looked at again next tick;
2. a card of the workload it names that is open, or claimed without a wait (its holder gone) → the answer is
   handed over to it (`hand_over`) and noted on it;
3. a restart-console / restart-daemon question (the daemon acts on it itself), or a plain acknowledgement of a
   question whose cards are all finished (no option picked, no counter-question) → `ab read Rq` as the
   workload: nothing to do;
4. a done card of the workload it names (its parent, then refs, then other ids) → reopened with the answer
   (`Board.reopen`) and a note; an answer sent with Allow changes also authorizes it (`Board.grant`; a Plan
   card is never authorized);
5. no card of the workload at all (a plan-wide reconcile question, or one naming nothing / only other
   workloads' cards) → a new task card of the user's own (poster `daemon`, refs = Rq): `modify` true if the
   answer was sent with Allow changes, else as the cards it names; a Plan card when the question or a card it
   names is one.
The answer is never silently dropped. Whether an answer was already taken is `board_text.answer_taken` (its
`delivered_to` first): an answer another route already handed on is only recorded, not delivered twice.
Each question is handled once (registry `orphan_replies`, which also keeps it out of later reply wakes; a
reply wake delivered to its asker is recorded there too as `woke <instance>`, so it is not posted again later;
`lost_handovers`, earlier in the same tick, undoes a wake whose instance ended without acting on it so this
routes it again); answers older than the first tick that ran this (`orphan_since`) are left alone. Chosen over
hiding the follow-up in the console (option b): the board then records that the answer was handled.

### Console restarts (`src/brickyard/daemon/console.py`)
An agent can't restart the console (its tools are limited; a board approval is not a tool permission), so the
daemon does it after the user approves:
- `python -m brickyard.ui` writes `_runtime/console.json` when it starts: pid, creation time, its arguments
  (+ `--family-dir`), cwd, the `src` dir for `PYTHONPATH`, url.
- A request to `user` with `--type restart-console` (from an agent: `ab post --to user --type restart-console
  --title "…"`; options default to approve / reject) is shown with buttons in Waiting on you.
- Answered **approve**: the daemon stops the recorded process (only if its creation time still matches, so a
  reused pid is never touched), starts the same command line detached (output to `_runtime/console.log`),
  waits until the new console rewrites the record, logs `console_restart`, and posts a notice with the outcome
  to the agent that asked. Rejected or cancelled: logged, nothing else. Each request is acted on once
  (`console_restarts` in the registry).
- With `auto_restart` off (the default restarts without asking: "Automatic restarts" below): when code the
  console loaded is newer than the running console, the daemon posts one such
  request itself (from `daemon`, recommended: approve), once per console process; a reject is not re-asked
  until the console restarts. `"propose_console_restart": false` in `policy.json` turns this off.

### One git worktree per instance (`src/brickyard/daemon/worktrees.py`, board R261)
Instances of one workload that share a checkout mix their uncommitted edits (one instance's `ab done` would
commit the other's work in progress, and a Rewind would undo it). With
`"worktrees": {"<workload>": {"repo": "<main checkout>", "base": "master"}}` in `policy.json` (optional: `dir`,
default next to the repo; `name`, default `<repo>-wt-{short}`; `branch`, default `{workload}/{short}`):
- **Start**: the daemon runs `git worktree add -b <branch> <path> <base>` and gives the instance that path as an
  extra dir, git rights there (status, diff, log, show, add, commit, `rebase <base>`, `branch --show-current`;
  Claude adapter), env `AB_WORKTREE`, `AB_WORKTREE_BRANCH`, `AB_WORKTREE_BASE`, `AB_WORKTREE_REPO`,
  `AB_REPOS` = the worktree (instead of the main checkout, for per-task commit tracking), and a paragraph in
  its brief. If git refuses, the instance is not started (logged `failed`, notice to the user). `worktree add` has
  300 s (`worktrees.add`, R19654-4); what a failed or timed-out one left (folder, lock, new branch) is removed at once.
  The 10-minute sweep (`_orphan_worktrees`) also removes one still locked as `initializing`, and an empty `dir`.
- **Not authorized** (R3556/R3578; the item's `modify`, `board.may_modify`): when the item an instance starts
  for says `modify: no` (the user did not authorize changing what the family maintains), the daemon makes no
  worktree: the instance reads the repo in the main checkout, its record has `unauthorized: <item>` and no
  `worktree` (so the merge queue and the worktree clean-up pass it by, and no restart wait follows), env
  `AB_MODIFY=no`, and its brief gets the `start-sort-unauthorized` step instead of the sort / live steps. Only
  an explicit `no` counts; an item without the field (`None`) starts as before. A fresh instance decides by the
  oldest ready item, which preclaim then takes (preclaim only hands it items of its own kind); a successor keeps
  its predecessor's judgment unless the item was authorized since. **Grant** (`Board.grant`, an option the
  user picks on the item's question, R3663; never a CLI command): a worktree-less instance never goes on with an item that is now
  authorized: the tick step `authorizations` (and `deliver`, for an answer to an idle asker) writes its hand-off
  (`hand_on`, claims released, the thread "the user authorized <id>") and a successor with a worktree continues;
  a turn in flight ends with the old instance. An item parked on `ab wait --on user` is re-opened by the answer
  (`orphan_replies`) and the fresh instance that takes it gets a worktree on the ordinary path.
  R8894: every request / incident to a worker carries a value, so no worker sorts its item by itself. The
  daemon's and reconcile's own cards state it: knowledge reviews `prompts` (see the modify guard),
  plan-budget cards False (they change only plan files), eta checks False (read-only), a kept process that stopped
  True, a `[merge]` card True, a recheck or after-merge card as the card it continues, the new card for an
  answer True with Allow changes, else from the items it names (none named or none says: False). A worker's card inherits (`_inherit_modify`);
  anything still without a value gets True, which is what no value always meant.
- **Publish** (R1464, user's R1466=A; `src/brickyard/publish.py`): `git push` stays denied; `ab publish <repo>
  --item <id> [--dry-run]` is the one way up. Only a repo of this family's worktrees (console: Code) with a
  cloud remote, only for an item the user posted (or one up its `--parent` chain) that the caller holds. It
  pushes the merged base, never forced, only when the remote branch is an ancestor of base (diverged history is
  refused). The commits the remote lacks go through the push thread's own scan first (R11624; `push_guard.json`
  words, the home-folder path, the repo's `user.email`, see the push thread in docs/ui.md); a hit stops it.
  The renamed public mirror (R8012, `publish_mirrors.json`) was removed in R11474: the code repo's origin is the
  public repo itself (R11310). `--tag vX.Y.Z` (R15903, user's R13816=A; `git tag` stays denied) pushes one
  annotated tag on the remote branch tip instead, under the same item and repo checks; a name the remote already
  has is refused, nothing is forced, no Release is made.
- **Rotation**: the successor takes over its predecessor's worktree (and whatever is uncommitted there).
- **End** (stopped / failed, not handed on): `git worktree remove` + `branch -d` only if the worktree has no
  uncommitted changes and its branch is merged into base. Otherwise it is kept and the user gets a notice.
  Logged as `worktree`.
- **Merge queue** (R373, policy `merge_queue`, default on; `daemon/mergequeue.py`): instances only commit, then
  `ab done` / `ab wait`; the daemon lands their branches in a background thread (the suite takes minutes, a tick
  must not wait). A branch is ready when its worktree is clean, it has commits not in base, and
  its instance is not in a turn, not starting/rotating/stopping, and holds no item it is still working on
  (every claim it keeps is an `ab wait`). **Merge train** (R532, `mergequeue.merge_train`): all branches ready
  in one tick (same repo and base as the oldest) go together: `rebase <base>` in the first worktree,
  `rebase <previous tip>` in each next one, so the last worktree holds them all. **One test round** (R19301, the
  user in R19282: one round from hand-in to live; `mergequeue.one_round`) runs there: the related tests, i.e. what
  `ab precheck` names on that worktree against base (every test marked `pytest.mark.always`: the complete flows and the
  faults that once set off an automatic rollback, R19888-4; the test files of every file the stack changes), the
  files of the tests each branch last failed in the queue (`<git-dir>/ab-merge-failed.json`, written when a branch is
  handed back) and `tests/test_commit_privacy.py`. Instead of them, not after them, the **full suite** (R19224,
  `mergequeue.full_reason`) when the whole stack's change picks half the test files or more (`QUICK_SHARE`), touches a
  file listed as `core` in the repo's `[tool.brickyard.merge]` (pyproject.toml: broken, the daemon could not send out
  the repair card), deletes a file, changes a settings file not listed there as `light`, or changes a program file no
  test covers; also in a repo without that table, and when this train joined cloud commits into base. The `merged` log
  line's `full` says why (none: the related tests). What passed on exactly this content is recorded for all worktrees
  of the repo (`<git common dir>/ab-pytest-ok/<tree id>.json`, by tests/conftest.py) and left out. No tests run at
  `ab done`, when a card lands in its plan's branch, or after landing, and test runs do not queue for each other.
  **A plan's branch** is not live: its cards land in it by rebase and fast-forward in a lane of their own
  (`core_merges.plan_merges`, Runner key `mergequeue.plan_lane`), beside the train into base and off its cadence; the
  plan is tested in the train that takes it into base as a whole. The tests are the
  worktree config's `test`, default `python -m pytest -q -p no:cacheprovider`, with `AB_*` removed and the
  worktree's `src` on `PYTHONPATH`; `test_timeout`, default 7200 s, only against a hung suite (R11189); a
  pytest command also gets `-p brickyard.testlimit`, which stops one test running over 600 s (setup, call and
  teardown together, `mergequeue.TEST_LIMIT`) and names it: under xdist as that worker's crash, which ends the
  whole run (the plugin sets `--max-worker-restart` to 0, no replacement worker, R15510); serially by its
  `[test limit] <id>` line, R15025; at
  below-normal CPU priority, `winproc.quiet_kw(low_priority=True)`, nice 10 on POSIX. No failed test is rerun
  (R11189: the tests hold no time limits, so a failure is not load; a test that still races time gets a fix
  item and is fixed itself). Failing -> first those tests on base alone (R8890, `base_probe`: a detached checkout
  `<repo>-basecheck`, removed after; a test pytest reports
  `not found` there, one a branch added, does not fail there and the rest are asked again without it, R14830,
  the same in each bisection step). Failing on base too:
  base or the environment is broken, no branch is blamed: each is `base_broken` (log `merge_base_broken`),
  stays queued as it was, and ONE `[merge] <base> 本身测试不过` item goes to the workload (reused while open
  for the same tests, registry `base_broken`); the branches are tried again once base moves or that item
  closes. Tests failing only on the branches -> bisect: only the failed tests (node ids) on the worktree holding the first half
  of the stack, and so on (R2219: seconds per step), finds the
  first branch that breaks it; it gets the item, the branches before it land at once (R532: for them the failed tests
  passed in the bisection, the others passed with the whole stack), the ones after it (and branches that conflicted
  with a branch of the train) are `requeued` for the next train; no second round here. A failure that names no test
  (a broken conftest, a timeout, a command that is not pytest) can not be bisected: base is only asked whether pytest
  collects there, a train of one is handed back, and a longer one is requeued whole and its branches go one per train
  (registry `merge_solo`). Branches not merged are reset to their own commits. Then `merge --ff-only <tested sha>` in
  the main checkout. The `merged` and `merge_failed` log lines have `suite_runs` (1: the round was the full suite),
  `quick_runs` (1: the related tests) and `probe_runs` (failed tests only: base, bisection). A
  rebase that stops on conflicts only in files the repo makes from its own code (R7221: `[tool.brickyard.regenerate]`
  in the repo's pyproject.toml maps a path to the command that writes it, `"{python}"` = the daemon's Python;
  here `docs/daemon.md`) deletes them (not one with `keep = true`), runs that command, stages the result and goes on.
  Any other file in conflict, or a command that writes nothing: a
  conflict (`rebase --abort`, conflicting files listed; a branch that still conflicts with the landing
  stack is `requeued` to the next round instead), a test failure
  (failed test names and the output's tail) or a refused merge becomes a request item (`[merge] …`; to the
  workload, a refused merge to the user). `merged` log lines carry `train` (branches in it).
  The branch is not tried again until its tip changes. The item is tagged
  with the card it repairs (`repairs`, R16438; `board_repair.py`) and both have one merge record: the repair's
  hand-in (`ab done`, or a wait on a restart) is the card's, so its landing marks both merged with the same commit,
  and cancelling the repair gives the merge up. Whoever takes it gets the failed branch's worktree, or, while its
  owner still holds that, a new one whose branch starts from the failed branch. While a branch is being merged
  its instance gets no turn (`merging` in the registry, with the branch tip it started from). A merge left by a
  process that is gone (the daemon restarted itself mid-merge) is finished as merged when that tip landed
  (`merge_recovered`), else dropped and retried (`merge_lost`). "Landed" / "merged" has one rule everywhere
  (R11095-4, `worktrees.content_in`): merging it into base would change nothing (`git merge-tree`), however it
  got there; it judges awaiting and dropped cards (a drop only means "stop waiting"), lost trains, and whether
  an ended instance's worktree and branch go (`branch -D`; when its card is merged, uncommitted changes a
  crashed instance left go too). R12137: a `restart:*` wait is not judged by content. The card's merge record
  carries the commit its branch landed as (`landed`, R12135; a card still waiting is marked too), and the wait is
  met when that commit is an ancestor of the HEAD the process started from (plain `git merge-base
  --is-ancestor`); a wait with no merge record (a commit outside a worktree) by the shas it names. A commit in a
  repo the process does not run (R19678: another Code repo) is met once it has landed there and the process
  started after the wait was posted. A card whose
  branch was given up (merge record `dropped`) goes back to `open` with a note (`wait_dropped_released`); one
  nothing exact can be said about (merged before `landed` was recorded, or a sha no repo has) keeps waiting and
  is listed as `unknown` in `_runtime/wait_commits.json`; the console shows it in red as "cannot tell"
  (`wait_commit_unknown`). A branch whose cards are all merged with `landed` is deleted by that record (every
  commit beyond base one they recorded), not by content. Rewind still reverts a recorded pre-rebase commit
  whose content is on base.
  Logged as `merge_start`, `merged`, `merge_failed`, `merge_skipped`, `merge_lost`. With `merge_queue: false`
  landing stays with the instance (commit, `rebase <base>`, `merge --ff-only <branch>` in the main checkout,
  a right granted separately).

### One knowledge branch per card (`src/brickyard/daemon/knowtrees.py`, R11131-1)

With a knowledge repository (`<plan folder>/.brickyard` with its own git, R11095-1), every card the daemon claims
for an instance (a Plan or question card too: writing knowledge needs no permission to change code) gets the
branch `card/<id>` and its worktree `<plan folder>/_runtime/kwt/<id>`; the instance gets it as `AB_KNOWLEDGE_HOME`,
which `knowledge.home` reads, so its brief, the hooks and `ab plan knowledge` name that folder. A later instance on
the same card (a successor, a hot Quote's new card gets its own) reuses it. The step `knowledge_cards` (board
trigger) merges the branch into the repository's checked-out branch when the card takes effect: done with no code
to land, or its merge record `merged` (R11095-4's content rule). What the worktree holds uncommitted is committed for
the card first; a cancelled card's branch is thrown away; a card whose code still waits keeps it. The daemon is the
main checkout's one writer (no lock with the code train; the push thread shares the repository's own base lock). A
conflicting merge is undone and goes to the family as ONE knowledge-only card (`modify: no`), not retried until the
repository's head moves. Logged as `knowledge_card` (`landed` / `dropped` / `conflict` / `rejected` / `failed`).

Commit check (`src/brickyard/knowcheck.py`, R11968-3): the same step writes the repository's `pre-commit` and
`pre-merge-commit` hooks (and its local `core.hooksPath`) whenever they differ, logged `knowcheck_installed`, so
every commit in the repository (a card's worktree, the main checkout, the card merges, the cloud join) refuses a
`skills/**/RULE.md` the skill loader cannot read or whose topic is in a second folder, and a
`knowledge/*.md` with an entry-lint problem; only the files
the commit adds or changes, read from the index. No train: per file, under a second. The card merge is `--no-ff` so
the hook always runs; what the daemon commits for a card at done goes in `--no-verify` and is checked by that
merge. A refused merge is undone and goes to the family as ONE knowledge-only card, like a conflict (`rejected`). A
fault of the checker itself (or its Python gone) lets the commit through with a note.

### Daemon restarts (`src/brickyard/daemon/selfrestart.py`, board R195)
The daemon replaces itself after the user approves, so nobody has to restart it by hand after a code change:
- `run` writes `_runtime/daemon.json` once it holds `run.lock`: pid, creation time, its arguments, cwd, the
  `src` dir for `PYTHONPATH`, and `log` = the file its stdout goes to (default `_runtime/logs/daemon.out.txt`).
- Between ticks (never inside one) it checks the board. With `auto_restart` off (by default it restarts
  without asking: "Automatic restarts" below), when code it loaded (`modules` in `daemon.json`; older records:
  `src/brickyard/**/*.py` without `ui/`) is newer than its own process, it posts one request to
  `user` with `--type restart-daemon` (from `daemon`, options approve / reject, recommended approve). Asked
  once per code version (`_runtime/daemon_restart.json` `proposed_for`): a reject is asked again only after
  the next code change. `"propose_daemon_restart": false` in `policy.json` turns this off. An agent can post
  the same request itself (`ab post --to user --type restart-daemon --title "…"`).
- **One way to restart (R10306-4, `src/brickyard/launcher.py`).** `run` is a small launcher; the daemon proper is
  its child (`daemon.json` holds the child's pid and `launcher` = the launcher's pid / creation time). Answered
  **approve** (or an automatic restart): between ticks the child releases `run.lock` and exits with code 75; the
  launcher starts a new child -- the command worked out again, so it runs the configured run copy
  (`release.retarget`) -- only after the old one is gone, appending to the same log. Two daemons never overlap and
  there is no hand-over that can half-fail. Any other exit code ends the launcher too (a crash is the watchdog's,
  or a container restart policy's), except a crash on a version still on trial (next point). The launcher holds `_runtime/daemon.launcher.lock` for its whole life: a second
  `run` for the same family waits 10s for it, then exits 3. The console (`python -m brickyard.ui`) and a member's
  runner use the same launcher. `AB_DAEMON_TAKEOVER` is only left for a daemon from before launchers handing over
  to its first launcher. Each request is acted on once (`done` in `daemon_restart.json`); `daemon_restart` in the
  action log records it, and an agent that asked gets a notice.
- **Back to the last good version (R19954, `src/brickyard/rollback.py`, `daemon/goodversion.py`).** Each machine keeps
  the last version that did a real job on it (an instance it started ended a turn well; how long it ran does not
  count) in `<run copy or member's clone>/.git/brickyard-versions.json`. A newer version is on trial until then. If one
  of its processes crashes 3 times, hangs 3 times (watchdog), or 3 ticks in a row or 3 starts fail, the copy goes back to
  the good version, every process of that machine restarts on it, and the user gets a Windows notification, a notice
  and a repair card. Until that card has merged (or closed) the copy does not move forward. The same fault a second
  time, or a good version that fails too: only a question to the user. Not covered: a wrong display or judgement that
  fails nothing, a machine whose first version has done no job yet, and records the old version cannot read (only the
  program goes back). A launcher started before this existed is replaced by its child (`launcher.renew`), on the program's own log when that child has no output (under pythonw.exe).
- Resident instances are not restarted: the new child reaches them on the ports in the registry (see
  "Resident instances across a daemon restart" below).
- A daemon started before this code existed has no record and never asks: restart that one by hand once.

### Automatic restarts (`src/brickyard/daemon/autorestart.py`, board R397)
Why: on 2026-11-18, 04:22–05:43, the daemon posted 19 restart requests in 80 minutes (R204, R214, R221, R247,
R275, R276, R286, R291, R293, R304, R305, R316, R317, R329, R330, R350, R351, R375, R376), 10 for the console
and 9 for itself, and the user approved every one. Each worker merges once per task, and every merge made both
processes "older than their code" because staleness looked at the whole package (R282). The user decided:
restarts happen by themselves.
- **Policy `auto_restart`** (default true): the daemon restarts the console and itself without a request and
  posts a notice to `user` (which process, which files, the commits since the HEAD it started from; it shows in
  the console with the other board items, and `console_restart` / `daemon_restart` with id `auto` is in the
  action log). `false` brings back the ask-first flow of the two sections above (with the narrower staleness
  check below).
- **Only the code it loaded.** `daemon.json` / `console.json` carry `modules`: the brickyard `.py` files the
  process imported (relative to `src/brickyard`). The daemon adds lazy imports to its list every loop, the
  console every 30s. A process is stale only when one of *its* files changed after it started: a merge that
  touched only `ui/` restarts only the console, one that touched only `daemon/` only the daemon, shared code
  (`board.py`, `control/`) both. A record without `modules` (a process from before R397) falls back to the old
  whole-tree check.
- **Words alone restart nothing** (R18242). The prompts are in `prompts/`, apart from the program; a running process looks
  each one up in the prompt pack when it needs it (`brickyard/promptpack.py`). The merge train makes the pack of the new
  commit, checks it and puts it in place whole before the program files move. A text that needs a newer program than
  the one a process runs is held back for that process: it gets the older wording until it restarts. A pack that fails
  the check moves nothing, and the daemon posts a notice. A member's executor takes the pack the moment the host names the
  new commit, cards in hand or not; its program moves only when idle. To go back, revert the change: the next merge
  makes the pack.
- **After merges settle.** A stale process is restarted only when no brickyard `.py` changed for
  `restart_quiet` (default `3m`) and no instance turn is in flight; if turns keep running, the restart goes
  ahead anyway once the change it waits for is older than `restart_max_defer` (default `30m`, `null` = wait for
  a gap however long). The same cap ends the quiet wait (R773): merges landing every 2–3 minutes reset it each
  time, so the console's "预计 HH:MM" kept moving 3m later; past `restart_max_defer` after the first change it
  waits for, the restart goes ahead even with a merge seconds ago. Each process is restarted at most once per change (`console_auto_for` in the registry,
  `auto_for` in `daemon_restart.json`): a failed restart posts a notice and is not retried until the code
  changes again.
- **On a beat (R837, `merge_cadence`, default `3m`).** The merge queue starts one train per round at most: the
  next one once `merge_cadence` passed since the last one started (a train that runs longer: right after it,
  never two at once); branches that got ready meanwhile go in one batch. The time between the end of a train
  and the next one is the restart window: with the cadence on, `restart_quiet` is not used (code changes only
  when a train merges), a stale process restarts as soon as no turn runs (console first, daemon after), and the
  next train waits for that restart, but one cadence at most after the round was due (in a busy family some
  turn nearly always runs; then the train goes and the daemon restarts right after it, R826). The registry's
  `merge_round` (`t`, `next`, `wait`, `latest`) feeds the console: "next at HH:MM (every 3m)" in the Daemon card's
  summary line and "next merge round at HH:MM (every 3m), restart after it" on `wait restart:*` cards still waiting
  for their merge. `merge_cadence: 0` brings back
  the event-driven queue and the quiet wait above.
- **Why it still waits is shown (R610).** While a stale process is held back, the daemon records why
  (`restart_hold.console` in the registry, `hold` in `daemon_restart.json`: `quiet` with `eta` = newest change +
  `restart_quiet`, or `turns` with `eta` = the `restart_max_defer` cap). The console shows it, plus any merge-queue
  branch in flight (`merging`, with its age), in the header and on every `wait restart:*` card, e.g.
  "merging (…, 2m; …); auto-restart at 12:05: code quiet for 3m". The console UI is English only (R1416).
- **One after the other.** The console goes first, inside the tick (the daemon waits until the new console
  rewrote its record); the daemon exits for its launcher between ticks, after that. Never both at once.
  The console restarts the same way when it has a launcher: the daemon writes `_runtime/console.restart` with the
  console's pid, the console (it looks every second) stops serving and exits 75, and its launcher starts the new
  code on the same port. A console without a launcher (started before R10306-4) is stopped and started again.
- Items waiting with `ab wait --on restart:daemon|console` settle as before (R300/R331): by commit, once the
  restarted process loaded it.
- The change that brings this in is itself loaded only after one more restart, which the old daemon still asks
  for.

### Pauses
- Instance mid-turn: marked `stopping`, nothing is interrupted; handled when the turn ends.
- Then it is stopped at once, with no hand-off turn (R7214; the `stop_handoff` setting and the
  `daemon-pause` message are gone): the cards it still holds go back to the queue and a fresh instance
  starts them over; a card it put on `ab wait` stays waiting. A `stop_handoff` key left in a policy file
  is ignored.
- An **idle-pause of a workload whose spec says running** is *not* auto-approved: an idle instance
  costs nothing between turns, and pausing it would make reconcile start it again next tick (the spec
  is the source of truth). Set Desired to `paused` in the spec instead.

### Stopping one instance (`src/brickyard/daemon/operator.py`, board R343)
Before R343 there was no way to stop a single instance, so it was done by killing its processes; the daemon
then saw the resident process gone and recorded `failed`, and the console kept it for a day.
- `stop <instance>` (or **Stop** on the session card in the console): the instance can be named by id, an id
  prefix (4+ chars), its full name (`wl/wl#8`) or the tail (`wl#8`, `#8`). Under `work.lock` it goes to
  `stopping` with `stop_by` and `stop_reason` "stopped by <who>: <why> (<time>)"; an action `stop_requested
  by=<who>` is logged. The next tick handles it as a pause (above): a turn in flight finishes, its cards go
  back to the queue, then `stopped`. A resident process that disappears while `stopping` is `stopped`
  too, never `failed`. It works with the daemon stopped as well; the change lands at its next tick.
  Note the workload's Desired still holds: if the spec says running / there is ready work, reconcile may
  start a fresh instance; set the spec to `paused` to keep it down.
- `stop` on an instance already marked `failed` records the stop afterwards (failed -> stopped, the daemon's
  reason kept in `failed_reason`), for processes ended by hand. Refused when it failed holding claims.
- **Clear** on a failed session (console, or `clear <instance>`): it leaves the Sessions column and the alerts
  at once; the record (`cleared_t`, `cleared_by`) and `actions.jsonl` (`cleared`) keep it.
- When a resident process is found gone, the failure says when the instance last answered a health check
  (`health_ok_t`, recorded every tick) and whether it held claims; the record keeps
  `gone: {last_ok_t, claims, idle}` and the console card shows "last answered … ago · idle, no claim held"
  (or the claims, in red), so a crash can be told from a process stopped from outside.

### Budget, plan usage
- Spend today = sum of per-turn `cost_usd` the runtime reported for turns that ended today (local
  date). Without `usd_per_day` (the default) nothing is capped by money. At or over it: no starts, no wakes, no rotation turns; turns in flight finish. Each
  turn is also given `max_usd` = what is left of today's budget (`turn_usd_cap: "remaining"`), which
  adapters pass to the product's own per-run cap.
- Plan usage (R926): reported and shown only; no ceiling holds starts (a `plan_usage_ceiling_pct` left in
  an old policy.json is ignored). The console header and `status` hide a reading older than
  `plan_usage_max_age` (5h) or whose window has reset (`plan_usage_resets_t`). Where the product reports
  several limits (telemetry `plan_usage_windows`), each is shown by name: `5h`, `week` (the whole account)
  and `week <name>` (a separate weekly limit, e.g. one model's); a window a later turn does not report is
  kept until it resets or is older than `plan_usage_max_age`.
- A held action can be approved once: `approve wake:<wl>`, `approve rotate:<wl>:<inst>`.

### Guardrail metrics (`src/brickyard/guardrails.py`, R12178)
A family with a `.brickyard/guardrails.json` (its own versioned folder) has the daemon judge a small fixed set of
daily numbers once a day: yesterday's count (or mean of a field) of matching action-log lines or board events, over
every family (read as `famcount` reads them, archives included), against the `baseline_days` (14) before it on which
any daemon ran. Above mean + `sigma` (3) standard deviations and at least `min_excess` above the mean: one request
card to the set's `to` workload (from `daemon`, modify off) naming the metric, its range and the families. Every
day's numbers go to the action log as one `guardrails` line; fewer than `min_days` (7) baseline days: logged, not
judged. A family without the file has no guardrails (only the family that maintains brickyard keeps one). Unlike a
recheck, it is tied to no change.

### Idempotency and restarts
- `_runtime/instances.json` is written **before** an instance is launched; the launch result is
  recorded right after. A record left in `starting` (the daemon died in between) is marked `failed` on
  the next tick and never retried blindly. A launch that raises is recorded `failed`; its proposal is
  marked actuated, so it is not retried until the condition clears and comes back.
- Before every start the daemon counts the workload's live instances from **both** reconcile's view
  and its own registry, so a restart (or status files that went stale while it was down) never
  double-starts. Instance ids are never reused.
- Each actuated proposal id is recorded with the instances it started. Ids are stable while their
  condition holds, so `pause`/`wake` proposals act at most once. A `start`/`scale` is re-checked every
  tick against the current state instead (R470): it starts `target - live` more (capped by policy and
  turn slots), so a worker that exits after its one task is replaced while the
  backlog lasts, even though the proposal keeps its id. It is not re-checked once an instance it
  started has `failed`, or its start (or a refill) launched nothing; the reason is logged as `skip` and
  shown on the dashboard under "Approved, acted on once, not refilled". "Approved, not yet acted on"
  lists only proposals with no actuated record, each with what it waits for (the held reason, or the
  daemon's next tick).
- **Resident instances across a daemon restart**: nothing is kept in the daemon's memory. The registry
  record holds the supervisor's `port`, `supervisor_pid` and `child_pid` (and the handle their creation
  times), so a restarted daemon simply talks to the same ports again: no second start, the turn in flight
  (if any) is observed normally. An idle resident instance's supervisor is asked for `/health` after a turn end or
  a control change, and at least hourly (a process that ends is seen at once);
  if the supervisor is gone or its agent process has exited, the instance is marked `failed` ("resident
  process gone: …") and whatever is left of it is stopped. From there the existing rules apply: reconcile
  sees one live instance fewer and proposes a start (in policy → a fresh instance, with the hand-off brief
  if the workload has an unread hand-off). A supervisor whose pid is alive but does not answer is given
  three ticks before it counts as gone.
- A launch that the daemon recorded as `starting` but never saw return (it died right after launching) is
  found through the placeholder handle (`runtime_dir` + instance id → the supervisor's `resident.json`),
  marked failed and stopped on the next tick, instead of running unmanaged.

## What it does / doesn't do without you
| By itself (in policy) | Waits for you | Never |
|---|---|---|
| start / scale `ai` workloads within caps and budget | anything over `max_total` / the spec's Max, `usd_per_day` | start `script` or `human` workloads |
| rotate instances at `rotate_at_tokens` (150k; successor after hand-off) | rotation successors when `autostart_handoff` is false | interrupt a turn in flight (pauses and rotations wait for the turn to end) |
| wake idle instances for replies, user notes, a plan-limit resume (not for new ready work: a fresh instance takes that) | every class listed in `require_approval` (e.g. `scale`, `pause`, `wake`, `rotate`); a `stale` takeover, unless the holder is a daemon instance whose process is gone (R13913, R20016) | act on `unread` / `unblock` proposals |
| pause spec-paused workloads and over-cap workloads | idle-pauses of workloads the spec says are running; pauses of workloads with instances it didn't start | install anything, touch `~/.claude`, change permissions |
| stop an instance whose turn left it no claim (one task per instance) | | pick a permissive permission mode |
Agents themselves are told (every brief) to ask the user, via a board request to `user`, before
anything irreversible, a change of direction, an install, or paid runs beyond the task.

## policy.json (`~/.config/brickyard/policy.json`)
One file for every family (`$AB_GLOBAL_POLICY` = another path, `off` = none, built-in defaults). Its top level
holds for all families; `families.<family folder name>` holds what one family needs and overrides the top level
(ceilings `usd_per_day` / `max_concurrent_turns` only go lower; deny lists and `require_approval` only grow).
R4805: there is no per-family `<family>/policy.json`; a file of that name is neither read nor written.
R12959: the one project-state key, the family's own approval classes, lives in the family's .brickyard repository
(`<plan folder>/.brickyard/approval.json`, `{"require_approval": [...]}`), added to the list here; a member's
runner reads it from its knowledge clone, so a member's brief names the same classes as the host's. Every other key
here is this machine's run setting.
<!-- policy-table: generated from src/brickyard/daemon/policy.py by `python -m brickyard.daemon.policydoc`; do not edit by hand -->
| Key | Default | Console | Meaning |
|---|---|---|---|
| `max_total` | 6 | Capacity | Live agent instances in this family, your own sessions included. |
| `max_concurrent_turns` | 6 | Capacity | Turns in flight at once (what spends); more wait their turn. |
| `scale_by_backlog` | true | Capacity | One instance per ready item, none when the queue is empty; off: up to Desired, each still only with a ready item. R345/R368: N ready items not taken by an idle live instance start min(N, Max) instances (within `max_total`, turn slots, budget); the rest end after their one task, and the spec's Desired only says running (>0) or paused (0). R7216: off, each instance is still started only with a ready item the daemon claims for it. |
| `rules_in_system` | true | Budget | The start rules go in the system prompt (cached once an hour for all instances); off: all in the first message. |
| `usd_per_day` | empty | Budget | Daily budget in USD (sum of per-turn cost, local calendar day); empty = none. Empty: nothing about it in the console either. |
| `turn_usd_cap` | `remaining` | Budget | Per-turn spend cap: "remaining" (of today's budget), a number, or empty for none. Passed to the runtime; "remaining" is no cap without `usd_per_day`. |
| `plan_usage_max_age` | `5h` | Budget | A plan-usage report older than this is not shown. |
| `require_approval` | `[spend_over_budget, over_cap, irreversible, direction, install]` | Approval (read-only) | Action classes that always wait for you. Read-only here: edit the family's .brickyard/approval.json (shared with members) or the policy file (this machine). Caps and budget always apply anyway; add `scale`, `pause`, `wake` or `rotate` to require approval for those too. The agent-side classes are also written into every brief. R12959: the family's own classes go in `<plan folder>/.brickyard/approval.json` ({"require_approval": [...]}), which members pull with the knowledge; the list is the union of both. |
| `approval_ttl` | `1h` | Approval | An approved start that was cleared before it ran carries over this long; empty = never. |
| `autostart_handoff` | true | Approval | Rotation starts the successor by itself; off: each rotation asks. |
| `auto_restart` | true | Approval | The daemon restarts the console / itself when their code changed; off: it asks. A notice says which process and which commits (R397). |
| `rotate_at_tokens` | 150000 | Rotation | Context tokens at which an instance is rotated, whatever its window. Rotation happens between turns; also the in-turn hand-off reminder (`AB_ROTATE_TOKENS`). |
| `rotate_attempts` | 2 | Rotation | Rotation turns without a hand-off before the successor starts from the plan alone. |
| `interval` | `1h` | Timing | Safety-net wake of the daemon (at least 1h): a self-check and the steps due by then; between them a tick runs only when something happened (a board change, a turn end, an instance process ending, a commit, a due moment). Read when `daemon run` starts. |
| `poke_poll` | `0.5s` | Timing | On: the daemon is woken between ticks the moment something happens (a local socket); this period is used only if that socket can not be opened. 0 or empty = off (it then just ticks every interval). Read when `daemon run` starts. |
| `watchdog_stale` | `30m` | Timing | The watchdog restarts a daemon stuck in one step for this long. A daemon whose process is gone is restarted at once; a long step under this only shows in the console (R10370-1). |
| `wait_deadline_default` | empty | Timing | Default deadline of a `merges:` wait; empty = none. |
| `eta_default` | `10m` | Timing | Expected time of an item claimed without an estimate. |
| `eta_overrun` | 2.0 | Timing | Past this many times its estimate a claimed item is slow or stuck. |
| `eta_quiet` | `10m` | Timing | Stuck = slow and its instance did nothing for this long. |
| `owner_executor` | true | Merge and restart | Instances are started and looked after by their own process (the owner executor, beside the board service); off: by the daemon itself. R14811: it restarts by itself on new code; `restart:daemon` is met once the daemon and it both run the commit. |
| `merge_queue` | true | Merge and restart | The daemon lands worktree branches (rebase, tests, fast-forward); instances only commit. |
| `plan_branches` | true | Merge and restart | The cards of a plan start from and land in the plan's own branch, which goes live as a whole once the plan is done. R16179-1: plan/<plan card id>; cards in no plan land in base as before. |
| `merge_cadence` | `3m` | Merge and restart | One merge round at most this often; 0 or empty = whenever branches are ready. R837: restarts happen in the gap after a round, without `restart_quiet`. |
| `restart_quiet` | `3m` | Merge and restart | (merge_cadence off) restart once no code changed for this long. |
| `restart_max_defer` | `30m` | Merge and restart | A restart waits for running turns at most this long; empty = no limit. |
| `board_compact_keep` | 600 | Housekeeping | Finished items kept in board.jsonl; older ones fold into the snapshot. 0 or empty = by age only. R1060: older ones fold into `_board/snapshot.json`, their events into `_board/archive/YYYY-MM.jsonl` (nothing deleted). R83: a kept item that hangs on no user task still on the board (nor on live work) folds anyway, so board.jsonl holds what the console shows. |
| `board_compact_after` | `1d` | Housekeeping | An item folds only once finished longer ago than this; 0 or empty = never compact. R1024/R1038: the daemon also uses it once a day: ended instance records older than this (holding no claim, worktree done, nothing live pointing at them) move from `instances.json` to `_runtime/instances_history.jsonl`, and action-log days from `actions.jsonl` to `_runtime/actions/YYYY-MM-DD.jsonl`; the console still finds both. Nothing is deleted. |
| `board_compact_every` | `6h` | Housekeeping | Compaction is checked at most this often. |
| `memory_snapshot_every` | `1h` | Housekeeping | Memory snapshot commits at most this often. |
| `manual_skills` | `[]` | Playbooks | Playbooks that are off unless a plan turns them on, comma-separated: each gets a row in the Playbooks menu. |
| `runtime` | — | file only | `{adapter, options}`: the adapter `path.py:Class` (or `module:Class`) and its options, passed to it unchanged. Not in the console panel on purpose: the options hold the allowed tools, add_dirs and the permission mode, and an editable permission key would let an instance widen its own. |
| `worktrees` | `{}` | file only | Per workload `{repo, base, dir, name, branch}`: one git worktree per instance (R261, see "One git worktree per instance"). Console: settings drawer, "Code (needs Allow changes)". |
| `code_repos` | `{}` | file only | `{name: checkout}`: repos instances only read (no worktree). `ab code map` and knowledge anchors `<name>:<path>` (checks, staleness) resolve through them, besides each `worktrees.*.repo`. Never `AB_REPOS`: `ab done` does not auto-commit here. Console: settings drawer, "Reference (read only)" (R1109, R1124, R3676). |
| `workdir` | project root | file only | Working dir of every instance. |
| `workdirs` | `{}` | file only | Per workload: its working dir, over `workdir`. |
| `repos` | `{}` | file only | Per workload: git repos (a path or a list) passed as `AB_REPOS`; `ab claim` records their HEADs, `ab done` auto-commits leftovers and records the task's commits for Rewind (`src/brickyard/gittrack.py`). |
| `plan_archive_cmd` | adapter default | file only | R727: argv reconcile runs on the family dir when progress.md / task_plan.md is over budget; empty = the runtime adapter's default, false or "" = never archive. |
| `memory_snapshot_root` | adapter default | file only | R1172: the daemon commits `<root>/*/memory/**` to a local git repo at `<root>` (the adapter names it), at most every `memory_snapshot_every`. First run: `git init` + a `.gitignore` that keeps only `<project>/memory/` (transcripts are never scanned). Each run: `git add -A`, then every staged path must be `.gitignore` or `<dir>/memory/…`, else the index is reset and the action log gets `memory_snapshot` `status: refused`; otherwise one commit `memory snapshot <date>`. No remote, no push, files never changed; no change = no commit. `false` / `""` = off; `$AB_MEMORY_SNAPSHOT=0` turns off only the adapter default (the test suite sets it). |
| (removed) `max_per_workload` | — | — | R3732: with one workload per family it repeated the spec's Max column and `max_total`; the spec's Max column is the per-workload cap. A `max_per_workload` key left in a policy file is ignored. |
| (removed) `wake` | — | — | R5216: the `reply` / `work` / `reconcile` / `note` switches are gone: the `work` wake (new ready work to an idle instance) no longer exists and the other wakes are always on. A `wake` key left in a policy file is ignored. |
| (removed) `worker_one_task` | — | — | R5253 (user answer R5218): one task per instance is fixed: every instance stops after a turn that leaves it no claim. A `worker_one_task` key left in a policy file is ignored. |
| (removed) `quote_resume_hot` | — | — | R12617 (user answer R12613): a Quote no longer goes on in the session of the worker that just finished the quoted card; it always gets a fresh instance with the Thread so far, and a worker that is done stops at once instead of waiting up to 5 minutes for a Quote. A `quote_resume_hot` key left in a policy file is ignored. |
| (removed) `stop_handoff` | — | — | R7214 (user answer R7181): no hand-off turn on pause; the stopped instance's cards go back to the queue. A `stop_handoff` key left in a policy file is ignored. |
| (removed) `preclaim` | — | — | R7216 (user answer R7182): a fresh instance always starts with an item the daemon claimed for it and is not started when none can be claimed; the `false` mode (the instance looks in the inbox and claims by itself) is gone, and so are the start skills that told it to. A `preclaim` key left in a policy file is ignored. |
| (removed) `eta_check` | — | — | R11095-6: no check card and no "stop it?" question for a stuck item any more (they were mostly false alarms under load and loaded the machine further); a stuck item is only red in the console, with Attach / Stop. A `eta_check` key left in a policy file is ignored. |
| (removed) `cold_wake_idle_s` | — | — | R13880: no cold wake any more. A wake (an answer, a note, the resume after a usage limit) for an idle instance that holds its card goes to the same conversation however long it sat idle; a large context is still rotated at `rotate_at_tokens`. A `cold_wake_idle_s` key left in a policy file is ignored. |
| (removed) `cold_wake_tokens` | — | — | R13880: gone with `cold_wake_idle_s`. A `cold_wake_tokens` key left in a policy file is ignored. |
<!-- /policy-table -->
`init-policy` writes a commented template. Unknown keys and keys starting with `_` are ignored.

### Suggested policy for a 7-workload project
Assume a family of this shape: ~5 AI workloads (shared scripts, a few feature lines, repo
upkeep, one-off analyses), 1 script workload (a bot), on one subscription plan.
```json
{
  "max_total": 6,
  "max_concurrent_turns": 3,
  "usd_per_day": 30,
  "require_approval": ["spend_over_budget", "over_cap", "irreversible", "direction", "install"],
  "autostart_handoff": true,
  "rotate_at_tokens": 150000,
  "rotate_attempts": 2,
  "turn_usd_cap": "remaining",
  "interval": "60s",
  "runtime": {"adapter": "adapters/claude_code/runtime_claude.py:ClaudeCode",
              "options": {"mode": "resident", "ports": "47200-47299"}}
}
```
- `max_total` 6: a stop on runaway scale-ups. An instance lives for one card, so a high cap costs nothing
  while the queue is empty. Your own interactive session counts too. Running instances hold memory:
  6 residents ≈ 1.5–4.5 GB (see below).
- `max_concurrent_turns` 3: turns, not warm instances, are what spend money and plan quota. Three
  parallel turns keep half the workloads moving while bounding burn rate to ~3x a single session, which
  leaves headroom in a 5-hour plan window for your own session; the rest queue (usually for minutes).
  Raise it if `status` shows wakes waiting long while plan usage stays low.
- `usd_per_day` 30: a runaway brake. Per-turn cost is the product's API-list estimate (on a
  subscription it is notional): ≈ 6 warm-ups (~$1 each) + 3 parallel instances working a few hours. A
  day that hits it is unusual and worth a look; tune it after a week of `status` spend figures.
- `rotate_at_tokens` 150000: the rotation threshold (between turns) and the in-turn hand-off reminder; an
  absolute size, so it holds on a 1M window too, and early enough that the hand-off turn itself fits.
- `rotate_attempts` 2: one retry absorbs a flaky turn; a second failure is a pattern
  the user should see rather than pay for again.
- `interval` 1h: only the safety net (R14207). Board writes, turn ends, console actions, instance process
  exits and the merge queue wake the daemon at once over a local socket, so nothing waits for this.

## Agent Runtime Interface (`src/brickyard/runtime.py`)
`new_instance_id()`, `start(instance_id, workload, brief, workdir, env, name, limits) -> handle`,
`send(handle, text, workdir, env, limits) -> handle` (one more turn), `alive(handle)` (a turn is in
flight), `stop(handle)` (also ends a resident process), `telemetry(handle)` (`ended, ok, error, session,
context_pct, tokens, cost_usd, plan_usage_pct, plan_usage_resets_t, result` of the last turn), optional `health(handle)`
(None = no process between turns; else `{ok, process, error}` for the instance's resident process),
`describe_start/describe_send` (dry runs), `setup_steps`, `tool_cmds`. The handle is adapter-owned JSON
stored in the registry. `FakeRuntime` scripts turns for tests (`finish(instance, context_pct=…,
cost_usd=…)`; `on_turn` plays the agent).

## Resident runtime (`src/brickyard/resident.py`, vendor-neutral)
```
daemon / console ──HTTP 127.0.0.1:<port>──► supervisor (python -m brickyard.resident serve --spec …)
                                              │ owns the child's stdin / stdout
                                              ▼
                                            agent child: one stdin line = one user message, stdout lines = events
```
- `ResidentRuntime(protocol_spec, protocol_options, ports, …)`. `start` writes
  `_runtime/<log_name>/<instance>/resident.spec.json` (argv, cwd, protocol, port range) and the brief as
  `turn-1.prompt.md`, launches the supervisor **detached** (Windows: `DETACHED_PROCESS | NEW_PROCESS_GROUP
  | NO_WINDOW`, plus `BREAKAWAY_FROM_JOB` when the daemon's job allows it; POSIX: its own session), and
  waits for `resident.json` (pid, port, child pid, creation times). The supervisor binds the first free
  port of the range (default `47200-47299`, exclusive bind, 127.0.0.1 only), starts the agent child and
  sends the brief as turn 1. `send` = `POST /turn {text, wait: false}`; `alive` = `/health` says busy;
  `telemetry` = `GET /turn?n=K` (or `turn-K.result.json` once the supervisor is gone); `stop` =
  `POST /stop` (the supervisor closes the child's stdin, waits `stop_grace` s, then ends the child's
  process tree and exits; `stop` waits up to `stop_wait` s for that). Only when the supervisor does not
  accept the stop does the runtime end the supervisor / child itself — every kill is checked against the
  pid **and** the creation time recorded at start, so nothing the runtime didn't start is touched.
- The adapter supplies a *protocol* object: `argv(instance, workdir, env, name, limits)`, `child_env(env)`,
  `encode_user(text)`, `parse(line) -> events`, `turn_ended(event)`, `telemetry(events, state)`, optional
  `replies(event) -> lines` (answer requests from the child) and `render(...)`. It is named by
  `path.py:Class` so the supervisor process can load it too.
- Supervisor HTTP API: `GET /health` (child alive, busy, turn, turns done, last turn, pids, uptime, idle
  time), `GET /events?since=N` (in-memory tail of stdout lines), `GET /turn?n=K`, `POST /turn {text,
  wait=true, timeout, max_usd}` (one turn at a time: 409 while one is in flight, 503 if the child is gone;
  `wait: true` blocks and returns the turn's telemetry), `POST /stop {grace}`. Same guard as the console:
  every request needs a loopback `Host`, every POST the header `X-AB-Resident: 1` and a JSON-object body.
- Files per instance: `resident.spec.json`, `resident.json`, `supervisor.log` (turn start/end, child exit,
  stop), `child.err.txt`, `turn-N.prompt.md`, `turn-N.jsonl` (raw stdout of turn N), `turn-N.result.json`.
- Output the child produces outside a turn (e.g. it reacts to background work) is logged; if it closes a
  turn of its own, its cost is added to the next reported turn (`unsolicited_usd`); an instance that ends first
  has it billed by the daemon at its end (`unreported.json`, spend row `own`; R19758), so spend is not lost. `/health` says when the last such output came
  (`unsolicited_t`, `unsolicited_turns`, `unsolicited_busy`); the daemon keeps it as the instance's `bg`.
- Each tick the daemon writes every instance record's `status` (`registry.instance_status`, R8254): `working`
  (a turn of ours runs, or starting / rotating), `background` (no turn of ours, but its own background jobs:
  one in flight, or its own output under 30 minutes ago), `waiting` (a question it asked the user still open,
  or an item it parked with `ab wait`: `waiting_on`), `idle`, or `ended` (stopping / stopped / failed:
  `detail`), with `t` (last activity) and `since`. This is the only place it is worked out: the console's
  session rows and task cards and `daemon status` show it as is.
- A supervisor whose child exited by itself keeps answering `/health` (so the daemon sees why) for
  `linger_s` (1 h), then exits.
- Manual use: `python -m brickyard.resident health|events|stop --port P`,
  `python -m brickyard.resident send --port P --text T [--no-wait]`.

## Adapter: Claude Code (`adapters/claude_code/runtime_claude.py`)
`ClaudeCode(mode=…, **options)` is the policy entry (`adapters/default_runtime.json`, written into new
policies by `init-policy`): `mode: "resident"` (default) → `ClaudeResidentRuntime`, `mode: "per_turn"` →
`ClaudeRuntime`. Existing policies naming `…:ClaudeRuntime` keep the per-turn runtime. The CLI is found
via `$AB_CLAUDE_EXE`, `claude` on PATH, or the newest
`%LOCALAPPDATA%\Claude-Data\claude_*\claude-code\<ver>\*\claude.exe`.

### Resident (default)
One `claude -p` process per instance that stays up and reads user messages from stdin; the supervisor on
127.0.0.1:<port> owns its pipes. Child command (logs in `_runtime/claude/<id>/`):
```
cd <workdir> && AB_BOARD=… AB_WORKLOAD=<wl> AB_INSTANCE=<uuid> AB_PLAN_DIR=… AB_CONFIG=<repo>/adapters/claude_code/config.toml \
  claude.exe -p --input-format stream-json --output-format stream-json --verbose \
  --session-id <uuid> --name '<family>/<wl>#1' --permission-mode acceptEdits --permission-prompts none \
  --allowedTools 'Bash(python <repo>/adapters/claude_code/abx.py *)' \
  [--add-dir …] [--model M] [--effort E] [--max-budget-usd <max_process_usd>] \
  --tools Bash,PowerShell,Read,Edit,Write,Grep,Glob,ToolSearch,TaskStop,Monitor,Agent,WebSearch \
  [--strict-mcp-config] --disable-slash-commands --settings <json> [extra_args…]
```
Each turn (the brief first, then every wake / rotation / pause / console message) is one stdin line:
```
{"type": "user", "message": {"role": "user", "content": "<text>"}, "parent_tool_use_id": null}
```
(the shape the 2.1.325 input parser accepts: `type` `user`, `message.role` `user`, `message.content` a
string or block array; other keys allowed are `uuid`, `session_id`, `parent_tool_use_id`, `timestamp`; a
line with another role ends the process with "Expected message role 'user'"). A turn ends at its `result`
event. Requests from the CLI to its host (`control_request`, e.g. a permission prompt if
`permission_prompts` were `host`) are refused at once with an error `control_response`, so a turn never
waits for an answer nobody can give. Graceful stop = close stdin (the CLI ends when its input ends).
- **Cost per turn.** In a streaming session `total_cost_usd` and `modelUsage` are *running totals* across
  turns (and a resumed session starts from the total its transcript saved). Per-turn cost is therefore the
  sum of `model_usage_since_last_result[*].costUSD` (the per-result figure the CLI documents for summing),
  else the difference of `total_cost_usd` from the previous result of the same process. The per-turn
  parser uses the per-result figure too when present (with `--resume` the total also includes earlier
  turns).
- **Per-turn spend cap.** `--max-budget-usd` caps a whole process lifetime, so the daemon's per-turn
  `max_usd` (rest of today's budget) cannot be applied to a resident process. The daemon still refuses
  to send a turn once the day's budget is spent; a single runaway turn is bounded only by
  `max_process_usd` (option; off by default) or by stopping the instance.
- **Memory / CPU.** Per resident instance: the supervisor (Python, stdlib) ≈ 20–30 MB, ~0 CPU while idle
  (blocked on a pipe read and a socket accept); the agent process ≈ 170–390 MB working set (≈ 450–750 MB
  committed), measured on this machine's interactive `claude.exe` 2.1.325 sessions, ~0 CPU while idle,
  plus any MCP servers your settings start for it (they live as long as the instance). 6 residents ≈
  1.5–4.5 GB. Per-turn mode holds nothing between turns but pays process start-up, MCP start-up and
  session-start hooks on every turn. Token cost is the same either way: every turn sends the conversation.
- **Open an instance in a terminal.** One conversation must not be driven by two processes. Stop the
  resident first: set the workload's Desired to `paused` in the spec (the daemon stops it without a
  hand-off; its cards go back to the queue), or `python -m brickyard.resident stop --port <port>` for a quick look (the daemon then marks
  it failed and, if the spec still says running, starts a replacement). Then
  `cd <workdir> && claude --resume <instance id>` (the instance id is the session id). The port, pids and
  workdir are in `python -m brickyard.daemon … status` / the console's sessions column.
- Options: everything `ClaudeRuntime` takes (below) except `output_format` (always stream-json) and
  `max_turn_usd` (not applicable), plus `ports`, `max_process_usd`, `stop_grace` (20 s),
  `start_timeout` (30 s), `stop_wait`, `http_timeout`, `linger_s`, `supervisor_python`.

### Per turn (`mode: "per_turn"`, the fallback)
One turn = one `claude -p` process; the conversation stays on disk and is continued by id.
First turn (prompt on stdin; output to `_runtime/claude/<id>/turn-1.jsonl`):
```
cd <workdir> && AB_BOARD=… AB_WORKLOAD=<wl> AB_INSTANCE=<uuid> AB_PLAN_DIR=… AB_CONFIG=<repo>/adapters/claude_code/config.toml \
  claude.exe -p --output-format stream-json --verbose --session-id <uuid> --name '<family>/<wl>#1' \
  --permission-mode acceptEdits --permission-prompts none \
  --allowedTools 'Bash(python <repo>/adapters/claude_code/abx.py *)' \
  [--add-dir <plan/family dir outside workdir>] [--model M] [--effort E] --max-budget-usd <rest of today's budget> \
  < turn-1.prompt.md > turn-1.jsonl 2> turn-1.err.txt
```
Later turns: the same, with `--resume <uuid>` instead of `--session-id … --name …`.
- The instance id **is** the conversation id (`--session-id` takes a UUID we choose), so `AB_INSTANCE`,
  the board's instance, and the hooks' session id agree, and nothing has to be parsed before the first
  turn ends (both modes). Telemetry comes from the stream: `system/init` (session, model), the last
  main-chain `assistant` usage (context % = input + cache read + cache creation over the window;
  `modelUsage` gives the window, else the hand-off hook's rule), `rate_limit_event.rate_limit_info.utilization`
  (plan usage; `status: rejected` = 100%), and `result` (cost as above, `usage`, `is_error`/`subtype`).
- A turn is in flight while its process lives and its output has no `result` line (robust to pid reuse).
  `stop` kills the process tree (`taskkill /T` on Windows); the conversation is kept.
- Env (both modes): parent-session variables (`CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`,
  `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_SSE_PORT`) are dropped; provider settings (e.g. a cloud
  provider's env) pass through.
- `python adapters/claude_code/runtime_claude.py --dry-run start|send …` prints the per-turn command;
  `parse <turn.jsonl>` prints the telemetry of any turn file (either mode).

### No console windows on Windows (board R88, R96)
Background processes never use `DETACHED_PROCESS` (`brickyard/winproc.py`: it voids `CREATE_NO_WINDOW`).
Claude Code also starts its Bash tool's shell without a console, so Git's launcher `<Git>\bin\bash.exe` gives
the inner `usr\bin\bash.exe` a new, visible console on every Bash call. The adapter therefore sets
`CLAUDE_CODE_GIT_BASH_PATH=<Git>\usr\bin\bash.exe` (+ `MSYSTEM=MINGW64`, what the launcher would set) in the
agent's environment (`quiet_git_bash()`). Runtime option `git_bash`: a path to use instead, or `false` to
leave the environment alone; an explicit `CLAUDE_CODE_GIT_BASH_PATH` in the instance env wins.

### Permissions: the default and its trade-off
Default: `--permission-mode acceptEdits --permission-prompts none` plus allow rules for exactly the
commands the briefs use (the brickyard shim).
- Lean start-up context (R239; first call 47k → ~17k tokens): `tools` (the built-in tools, `--tools`;
  default `INSTANCE_TOOLS` in runtime_claude.py, `null` = all), `strict_mcp_config` (default true:
  `--strict-mcp-config`, only when `extra_args` has a `--mcp-config`, so user-scope servers and claude.ai
  connectors are not loaded), `slash_commands` (default false: `--disable-slash-commands`, no skill list;
  the plan rules come with the first plan edit, R574). MCP tools stay deferred behind ToolSearch.
- Of the CLI's modes, `plan` cannot change files and `default`/`dontAsk` deny every edit that is not
  pre-approved by a rule; `acceptEdits` is the least permissive mode in which an agent can edit files in
  its working dir (and `--add-dir` dirs) without a rule per path. `auto` (a model classifier decides) and
  `bypassPermissions` are more permissive and never defaults.
- `--permission-prompts none`: headless, nobody can answer a prompt, so anything that would ask is
  denied at once and the model is told; nothing waits forever.
- Cost of this choice: agents cannot run tests, builds, git, package managers or web fetches unless you
  add rules (`runtime.options.extra_allowed_tools`, e.g. `["Bash(python -m unittest *)", "Bash(git status *)", "Bash(git diff *)", "Bash(git add *)", "Bash(git commit *)"]`).
  Add narrow prefixes, not `Bash`. If a workload needs broad shell access, prefer running it in its own
  worktree and adding a rule set for that workload's runtime options over switching mode.
- Authorization to change what the family maintains (R3556): the item's `modify` field (True = the user
  authorized it: the console's switch (New task, Quote), an option picked on its question, a Reflect click, or inherited from the item a
  worker's card was split from; False = not authorized; None = not stated, treated as allowed). Only a person's
  post (and the daemon's own cards, from Python) states it; a worker's `ab post` inherits it and cannot raise
  it. What enforces it today: an instance for a `modify: no` item has no worktree, so no git rights to commit
  and nothing for the merge queue (see the worktree section), and its brief tells it so. Its env carries
  `AB_MODIFY=no` (informational: nothing reads it). File writes by path are the modify guard's (R3580, its own
  change), which reads the item from the board rather than the env a worker could set; without it such an
  instance can still edit files in its working dir under `acceptEdits`.
- Options: `permission_mode`, `permission_prompts`, `allowed_tools` (replaces the defaults),
  `extra_allowed_tools`, `disallowed_tools`, `model`, `effort`, `add_dirs`, `extra_args`,
  `output_format` (`stream-json` | `json`, per-turn only), `max_turn_usd` (per-turn only), `log_dir`, `exe`,
  `dry_run`, `python` (the interpreter in the agent's shim command).

## Open risks / not covered
- **Cost figures are estimates.** `total_cost_usd` is the product's list-price estimate; on a
  subscription it is notional. Per-turn spend is only known when the turn ends, so parallel turns can
  overshoot the daily budget by up to `max_concurrent_turns` turns (each bounded by `--max-budget-usd` in `per_turn` mode only;
  the default `resident` mode has no per-turn bound).
- **Plan usage** relies on `rate_limit_event` carrying `utilization`; if the product stops sending it,
  the header just stops showing it (the value ages out).
- **Hooks in headless instances.** User-level hooks still run in `claude -p`. (The interactive rotation hook
  that told the model to `start_session` itself was removed in R1305; rotation is the daemon's alone.)
- **Allow-rule matching** (`Bash(python <path> *)`) depends on the CLI's prefix matcher; if a rule doesn't
  match, the agent's board commands are denied and it can't claim/finish work. Check the first live
  turn's output for `permission_denials`.
- Per-turn mode: a record left in `starting` after a crash is marked failed, but if the process had in
  fact launched it keeps running unmanaged until its turn ends (resident mode finds and stops it).
- **Resident mode, first real run**: check `_runtime/claude/<id>/turn-1.jsonl` for `system/init` and a
  `result`, `child.err.txt` for input-parse errors, that turn 2 (the first wake) reuses the same child pid,
  that per-turn `cost_usd` in `actions.jsonl` is per turn (not the running total), that an idle resident
  makes no API calls (plan usage flat overnight), that `/stop` ends the CLI within `stop_grace` (and its
  MCP servers with it), and that the supervisor survives closing the daemon's terminal. Hooks that assume
  one process per session (SessionStart / SessionEnd) now fire once per instance, not once per turn.
- Not covered: `script` executors (watchdog for bot workloads), the console's submit/attach modes, the
  ingress router, Goals/milestones. Approval of reconcile proposals still works through
  `python -m brickyard.control approve`.
