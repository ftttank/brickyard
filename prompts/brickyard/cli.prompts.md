The words cli.py (`ab`) gives an instance: refusals, what a command prints, the help of its options. How this file is
written: prompttext.py. `help.<command>.<option>` is the help of one option.

@@ help.rewrite
class: interface
watch: [#_parser, brickyard:src/brickyard/board_text.py#full_answer, brickyard:src/brickyard/board_text.py#compose_result]

R6617: a card that waited and came back shows its earlier results as `given` (the user has read them); the fields file then holds only what is new and the board puts the given text in front. Pass --rewrite when the conclusion itself changed: the file is then the whole result and replaces the given text

@@ bad-duration
class: interface
watch: [#_duration, #_dur]

bad duration {given} (use e.g. 5m, 40m, 2h)

@@ help.fields-file
class: interface
watch: [#_field_args, #_read_fields_file]

R9109-2 (required): the result as one JSON object of fields (the brief's "Handing in the result" and result_schema.json say which, and what goes in each)

@@ refused.field
class: interface
watch: [#_field_refusal]

not {cmd}: {why}
This field: {field}

@@ refused
class: interface
watch: [#_read_fields_file]

not {cmd}: {why}

@@ fields.required
class: interface
watch: [#_read_fields_file]

not {cmd}: --fields-file <path> is required (the result as one JSON file, R9109-2)

@@ fields.unreadable
class: interface
watch: [#_read_fields_file]

not {cmd}: --fields-file: {why}

@@ fields.more
class: interface
watch: [#_read_fields_file]

 ({n} more: {paths})

@@ help
class: interface
watch: [#_parser]

Work board addressed to workload names.

@@ help.board
class: interface
watch: [#_parser, brickyard:src/brickyard/identity.py#resolve]

board directory (default: $AB_BOARD or derived from the plan dir)

@@ help.as
class: interface
watch: [#_parser, brickyard:src/brickyard/identity.py#resolve]

my workload name (default: $AB_WORKLOAD or plan dir)

@@ help.instance
class: interface
watch: [#_parser, brickyard:src/brickyard/identity.py#resolve]

my instance id (default: $AB_INSTANCE or config instance_cmd, instance_env)

@@ help.json
class: interface
watch: [#_parser]

machine-readable output

@@ help.init
class: interface
watch: [#_parser]

create the board directory

@@ help.post
class: interface
watch: [#_parser]

post an item to a workload, to `user` (a question or a note to the user) or to `*` (all workloads)

@@ help.post.kind
class: interface
watch: [#_parser]

request / incident = work someone does (the daemon starts a worker); changed = FYI that you already changed something; decision / report / notice = FYI; FYI kinds are never worked

@@ help.post.after
class: interface
watch: [#_parser, brickyard:src/brickyard/board_waits.py#dep_met]

comma-separated ids this depends on: it is not started until each is done and its changes are merged (a cancelled question to the user no longer holds it, a cancelled task still does)

@@ help.post.touches
class: interface
watch: [#_parser, brickyard:src/brickyard/board_overlap.py]

R13205: the repo files this card will change, comma-separated (`-`: no code); default: the code paths its title and body name. A live card of the same workload that changes one of them takes this one in (not started yet) or holds it until it lands (started, or of another plan)

@@ help.post.wait
class: interface
watch: [#_parser]

its done is told to you if you still run then; to pause your card until it is done: `ab wait <your card> --on after:<its id>`

@@ help.post.type
class: interface
watch: [#_parser, brickyard:src/brickyard/board_overlap.py#eligible]

only for a card the program or a skill picks out by its type: to the user, `unblock` (a step refused to you, for the user to do), `restart-console`, `restart-daemon`. Leave it out on ordinary work: a card with a type is not compared with the others that change the same files (--touches)

@@ help.post.option
class: interface
watch: [#_parser]

an answer choice for a question to the user (repeat; the console shows buttons)

@@ help.post.recommend
class: interface
watch: [#_parser]

the recommended option key

@@ help.post.needs-changes
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.post]

R14079: a question to the user whose every answer means changing code: the console marks its answer box "Needs Allow changes" (an answer without the tick authorizes nothing)

@@ help.post.ask-owner
class: interface
watch: [#_parser, brickyard:src/brickyard/hostrun.py#_post]

R16744: on a member's card worked by this computer: the question is the owner's to answer (a permission, money, this computer), not the member's

@@ help.post.parent
class: interface
watch: [#_parser, brickyard:src/brickyard/board_waits.py#live_parts]

the item this one is handed on or split from: `ab done` refuses the parent while this one is live (`ab wait <parent> --on children`), and the parent shows this one's result

@@ help.post.origin
class: interface
watch: [#_parser, #cross_family_origin]

posting on another family's board: the card on your own board that gets this one's result as a note when it closes (default: the one you hold)

@@ help.list.mine
class: interface
watch: [#_parser]

only items addressed to me

@@ help.list.type
class: interface
watch: [#_parser]

only items of this type (e.g. unblock)

@@ help.claim.lease
class: interface
watch: [#_parser, #_dur, brickyard:src/brickyard/board_base.py#DEFAULT_LEASE_S, brickyard:src/brickyard/board.py#Board.fold]

how long the claim lasts after your last sign of activity; then the card is open again. e.g. 30m, 4h (default 4h)

@@ help.claim.steal
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.claim, brickyard:src/brickyard/board.py#Board.fold]

take over a card another instance holds now; refused when the card is open (one whose lease ran out is): claim that without --steal

@@ help.done.no-autocommit
class: interface
watch: [#_parser, brickyard:src/brickyard/gittrack.py#at_done]

leave uncommitted changes alone (they aren't this task's); its commits are still recorded

@@ help.done.after-merge
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/board.py#Board._after_merge]

R8198: a step that can run only once your branch is merged (rebuild and replace an exe, publish): when the merge queue has landed the branch (a card of a plan: when the plan goes live), the board posts STEP as a new card under this one for a fresh instance

@@ help.wait
class: interface
watch: [#_parser, #main, #dependency_waits, brickyard:src/brickyard/board.py#Board.settle]

hand in a claimed item that something still holds up (a restart, another card, the user, a process): it stays in Active until nothing it waits on is pending. After a restart it is then done (with --resume: back to open); after a card, the user's answer or a process it goes back to open for a fresh instance

@@ help.wait.on
class: interface
watch: [#_parser, brickyard:src/brickyard/board_base.py#WAIT_RE, brickyard:src/brickyard/board_waits.py#split_recheck, brickyard:src/brickyard/board_waits.py#own_merge_start]

restart:daemon | restart:console | child:<id> | after:<id> | merges:<n> | count:board|actions:<n> | proc:<pid> | children | user (repeatable, or comma-separated). merges:<n> and count: are a recheck: they count from your own branch's merge when it has one still to land (R2577); a step after the merge is `ab done --after-merge` (R8198)

@@ help.wait.count-pattern
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/board_waits.py, brickyard:src/brickyard/board.py#plan_rechecks]

with --on count:<board|actions>:<n> (R2323): the regex a record must match to count. board = each board event: its `op=<op>` and `on=<wait conditions>` lines, then title/body/result/text/reason; actions = each _runtime/actions.jsonl line (as JSON). Counted over every family, from the wait on, or from your own branch's merge when it has one still to land. Needs --deadline. The card closes (done) as soon as nothing else is pending; once n match, or at the deadline when at least one did, the daemon posts a new card for a fresh instance to judge the data (R2388); none by the deadline: only a note on the card (R12172)

@@ help.wait.commit
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/daemon/loaded.py#restart_target]

with --on restart:<proc>: the sha(s) of the change the restarted process must load. Once the merge queue has landed your branch, the commit it landed as is checked instead

@@ help.wait.deadline
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.wait, brickyard:src/brickyard/board.py#Board.resolve_expired_waits, brickyard:src/brickyard/board.py#plan_rechecks]

how long to wait at most, counted from now, e.g. 30m, 24h, 3d: if what the card waits for is still unmet by then, it goes back to open and a fresh instance concludes from what it has. Required with merges:<n> and count: (R2353), where it ends the recheck of the closed card; other waits have none by default

@@ help.wait.resume
class: interface
watch: [#_parser, #dependency_waits, brickyard:src/brickyard/board.py#Board.wait]

work is left to do once the conditions are met (e.g. re-measure after the restart): put the item back to open with the result as the next step, instead of settling it done. With restart:<proc> it needs --commit. A children / child: / after: / proc: wait always resumes (R601, R11199)

@@ help.wait-deadline
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.wait_deadline]

set the deadline of a card already waiting (R2353), counted from when its wait began, e.g. 3d: past it, still unmet, the card goes back to open

@@ help.note
class: interface
watch: [#_parser]

add a line to an item card without changing its state (e.g. a backfilled fact)

@@ help.note.child
class: interface
watch: [#_parser]

R3350: the note is that card's result (a hand-made post-back of a cross-family card; the console shows "result of FAMILY:ID")

@@ help.cause
class:
  - wish: before your card's first code edit, record why the code is wrong
  - interface: the rest
watch: [#_parser, brickyard:src/brickyard/causegate.py#refusal]

R12158: before your card's first code edit, record why the code is wrong (the five fields) or --not-a-fix and why; until then its code edits are refused. Shown on the card word for word with its time

@@ help.cause.wrong
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#fix_keys]

which judgment gives the wrong answer, for what input

@@ help.cause.first
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#fix_keys]

who first knows the right answer for sure, at which moment

@@ help.cause.lost
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#fix_keys]

why that answer does not reach the judgment (never kept, deleted, guessed instead)

@@ help.cause.delete
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#fix_keys]

what the change removes (the guess, special case or fallback it makes unneeded)

@@ help.cause.repro
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#fix_keys]

a test or command that fails now, and its failing output

@@ help.cause.not-a-fix
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#clean]

why this card fixes no wrong result (a new feature, a rename, a wording change the user asked for); instead of the five fields. An error the user asked you to fix is a fix

@@ help.cause.confirm
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#settle]

R12148-3: the plan item this card does carries a cause and its repro still fails: its failing output now; takes that cause over, alone

@@ help.cause.not-reproduced
class: interface
watch: [#_parser, brickyard:src/brickyard/causegate.py#settle]

R12148-3: the plan item's repro does not fail now: what it shows; with the five fields of the cause found again

@@ help.recheck
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.cancel_recheck]

R4612: `ab recheck cancel <id> --reason TEXT`: withdraw a closed card's pending recheck (what it counts can no longer move); notes why and who on the card, wakes no worker, posts no recheck card

@@ help.merge
class: interface
watch: [#_parser, brickyard:src/brickyard/board.py#Board.drop_merge, brickyard:src/brickyard/board.py#Board.release_dropped_waits]

R8746: `ab merge drop <id> --reason TEXT [--by <item>]`: a done or waiting card whose branch will never land as recorded (merge failed and another card redid the change, or the branch was given up) stops awaiting the merge; notes why, who and the superseding card on it; posts no --after-merge card; one waiting on a restart goes back to open

@@ help.merge.by
class: interface
watch: [#_parser]

the card that redid or replaced this change

@@ help.read
class: interface
watch: [#_parser]

mark an item as read by my workload: the user's answer to a question once you act on it, or an FYI item (decision, notice, …)

@@ help.inbox.peek
class: interface
watch: [#_parser]

don't advance my cursor

@@ help.inbox.all
class: interface
watch: [#_parser]

no line cap

@@ help.compact
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/board.py#Board.compact]

R133: fold finished items into snapshot.json + archive/ now, the way the daemon does every board_compact_every (useful while the family daemon is stopped); nothing is deleted

@@ help.compact.after
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/board.py#Board.compact]

fold only items finished longer ago than this (default: policy board_compact_after)

@@ help.compact.keep
class: interface
watch: [#_parser, #main, brickyard:src/brickyard/board.py#Board.compact]

most recently finished items kept in board.jsonl (default: policy board_compact_keep; only the ones the console shows stay)

@@ help.proc
class: interface
watch: [#_parser, #_proc]

register background processes you started (shown under you in the console)

@@ help.proc.add
class: interface
watch: [#_parser, #_proc]

register a process you started and left running

@@ help.proc.label
class: interface
watch: [#_parser, #_proc]

what it is, e.g. "dev server on :5173"

@@ help.proc.cmd
class: interface
watch: [#_parser, #_proc]

its command line

@@ help.proc.keep
class: interface
watch: [#_parser, #_proc, #_proc_wait, brickyard:src/brickyard/daemon/core_wakes.py#WakeSteps.kept_scan]

long-running on purpose (a guard, a monitor): listed as long-running, never orphaned. Without --on-exit, the one card you hold waits on it (proc:<pid>, R11199) and goes back to open when it is gone; holding none or several, the daemon posts a new card to your workload then

@@ help.proc.on-exit
class: interface
watch: [#_parser, #_proc, brickyard:src/brickyard/procs.py#RESTART_MAX, brickyard:src/brickyard/daemon/core_wakes.py#WakeSteps.kept_scan]

with --keep, instead of your card waiting on it: a workload or "user", who gets a new card when it is gone; or "restart" (needs --cmd): the daemon runs --cmd again in this directory, at most 3 times an hour, then posts the card to your workload

@@ help.proc.log
class: interface
watch: [#_parser, #_proc, brickyard:src/brickyard/daemon/core_wakes.py#WakeSteps.kept_scan]

with --keep: a log/status file it writes; its last lines go on the card, and "--on-exit restart" appends the new run's output to it

@@ help.proc.rm
class: interface
watch: [#_parser, #_proc]

forget a registered process (it ended, or you stopped it)

@@ help.proc.list
class: interface
watch: [#_parser, #_proc]

my registered processes and whether they still run

@@ help.adapter
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

agent backend adapters (R2857): `ab adapter list | use <name> [--option k=v] | add <folder>` (adapters/<vendor>/adapter.json)

@@ help.adapter.list
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

discovered adapters and the one policy.json selects

@@ help.adapter.repo
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

the brickyard repo whose adapters/ to scan (default: this install)

@@ help.adapter.use
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter, brickyard:src/brickyard/adapters.py#set_runtime]

point this plan's runtime (policy.json families.<name>.runtime) at an adapter; the rest of policy.json stays; it loads at the next daemon restart

@@ help.adapter.use.name
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

adapter folder or manifest name

@@ help.adapter.use.option
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

override a manifest default option (repeat; value is JSON when it parses)

@@ help.adapter.add
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

copy an external adapter folder into adapters/ so it is discoverable

@@ help.adapter.add.folder
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

path to an external adapter folder (with an adapter.json)

@@ help.adapter.add.name
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

folder name to register it under (default: the copied folder's own name)

@@ help.adapter.add.repo
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

the brickyard repo whose adapters/ to copy into (default: this install)

@@ help.adapter.add.force
class: interface
watch: [#_parser, brickyard:src/brickyard/adapters.py#cli_adapter]

overwrite an existing adapter of that name

@@ help.plan
class: interface
watch: [#_parser, brickyard:src/brickyard/plan.py#main]

plan files (R1519, R1521, R1536): `ab plan lint|archive|show|run|reflect|knowledge|prompts|init|adopt <plan_dir>` (docs/plan.md)

@@ help.precheck
class: interface
watch: [#_parser, brickyard:src/brickyard/precheck.py#main]

R2222: a few-second check of your worktree before `ab done` / `ab wait`: generated files up to date, node --check on changed .js, the commit privacy scan; it runs no tests, only names the related ones (`ab precheck [--repo DIR] [--base BRANCH] [--list]`)

@@ help.rules
class: interface
watch: [#_parser, brickyard:src/brickyard/actionrules/__init__.py#main]

R574: the just-in-time skill (rules) for one moment of work: `ab rules <topic>` (no topic: the list)

@@ none
class: interface
watch: [#foreign_to_check]

none

@@ post.other-family
class: interface
watch: [#foreign_to_check, #cross_family_origin]

Not posted: `{to}` is another plan family, not a workload of this one ({names}), and nobody claims an item for it here. Post it on that family's board: `ab --board "{other}" --as {wl} post --to <a workload of {to}, usually {to}> ...` (same ab command, only --board changed; no --parent/--after there, that board has none of your ids). Then name it in your item's explain as `{to}:<its id>` and close your item normally; when that card closes, its result is noted back on the item you hold here (R3350; --origin <id> picks another).

@@ post.unknown-workload
class: interface
watch: [#foreign_to_check]

`{to}` is not a workload in this family's Workloads spec ({names}): nobody will claim it. Cancel it (`ab cancel <id> --reason ...`) unless that workload is being added.

@@ origin.no-board
class: interface
watch: [#cross_family_origin]

--origin {given}: no board of `{wl}` at {own}

@@ origin.no-card
class: interface
watch: [#cross_family_origin]

--origin {given}: no such card on {own}

@@ needs-board
class: interface
watch: [#main, brickyard:src/brickyard/identity.py#resolve]

ab: no board (pass --board, or set AB_BOARD or AB_PLAN_DIR)

@@ needs-workload
class: interface
watch: [#main, brickyard:src/brickyard/identity.py#resolve]

ab: unknown workload (pass --as or set AB_WORKLOAD)

@@ needs-instance
class: interface
watch: [#main, brickyard:src/brickyard/identity.py#resolve]

ab: unknown instance id (pass --instance or set AB_INSTANCE)

@@ compact.off
class: interface
watch: [#main]

compaction is off (policy board_compact_after is empty); pass --after, e.g. 1d

@@ compact.said
class: interface
watch: [#main]

folded {items} item(s), moved {events} event(s) to archive/; {kept} event(s) left in board.jsonl

@@ git-error
class: interface
watch: [#main]

 (git: {error})

@@ claim.said
class: interface
watch: [#main]

claimed {id}

@@ renew.said
class: interface
watch: [#main]

renewed {id}

@@ release.said
class: interface
watch: [#main]

released {id}

@@ checklist.missing
class: interface
watch: [#main, brickyard:src/brickyard/board_base.py#is_discuss]

is missing: a Plan card always hands one in, `[]` when there is nothing to list yet

@@ explain.labelled
class:
  - wish: no line labelled like another field in conclusion or explain
  - interface: the rest
watch: [#main, brickyard:src/brickyard/board_text.py#records_in_answer]

conclusion / explain has a line labelled {labels}: {if own}pass that text in {fields} instead, without the label{end}{if no own}the details block is written by the board from the other fields{end} (R6802).

@@ explain.names
class: wish
watch: [#main, brickyard:src/brickyard/board_text.py#records_in_answer]

conclusion / explain name {n} thing(s) that only someone who has read the code can place: {names}{if more}, …{end} (R6802).

@@ done.late-notes
class:
  - wish: every note the user added is answered in explain (done / not done and why)
  - interface: the rest
watch: [#main, brickyard:src/brickyard/board_text.py#late_user_notes]

not handed in: the user added {n} note(s) to {id} after it was claimed that your result does not answer (R532). Say how you handled each one in explain, one line per note starting "note <n>: " (done / not done and why). Each is cut at 300 characters here; `ab show {id}` has the whole:
{notes}

@@ done.answer-in-note
class:
  - habit: explain points to a note instead of holding the answer; write the answer itself into explain and drop the pointer
  - interface: the rest
watch: [#main, brickyard:src/brickyard/board_text.py#answer_left_in_note]

not {cmd}: the result (any field, and the text given in earlier rounds) points to a note instead of holding the answer (R2630). The parent's children list and a Quote show only the result, never the notes. Write the answer itself into explain (shorten it if you like) and drop the pointer; one in the given text goes only with --rewrite. The note(s) it points to:
{notes}

@@ knowledge.no-entry
class: interface
watch: [#main, brickyard:src/brickyard/board_text.py#knowledge_missing]

knowledge names no entry under {fp} (R1025/R1351); "none" when the item taught nothing new. An entry reconcile marked stale does not count until it is re-checked and stamped (R2155).

@@ knowledge.empty
class: interface
watch: [#main, brickyard:src/brickyard/board_text.py#knowledge_missing]

knowledge is empty (R1025).

@@ done.tests-failed
class: interface
watch: [#main, brickyard:src/brickyard/turnaudit.py#gate]

not done: {why} (R315/R532; the full suite is run by the merge queue, not by you)

@@ no-item
class: interface
watch: [#main]

no item {id}

@@ wait.needs-commit
class: interface
watch: [#main, #dependency_waits]

--on {on} brings the item back to a fresh instance once met (R601), so the restart:<proc> next to it needs --commit <sha> (the change the restart must load), else any unrelated restart would count (R212)

@@ wait.said
class: interface
watch: [#main, #dependency_waits, brickyard:src/brickyard/board.py#Board._close_delivered]

{id} waits on {left}{if resumes}; once met it goes back to open and a fresh instance reads the results, does what is left and writes the user the final answer (R601){end}{if recheck}; once met it closes as done, and its recheck ({recheck}) starts if the wait's `recheck` field sets one{end}

@@ wait.met
class: interface
watch: [#main, #_restart_waits_now]

{id} met already: back to open, no longer yours; a fresh instance takes the next step, so do not go on with it: end your turn

@@ wait.recheck
class: interface
watch: [#main, brickyard:src/brickyard/board.py#plan_rechecks]

{id} closed: done. Its recheck ({on}) runs on as a daemon monitor (console: Monitors); once the count is reached, or at the deadline, the daemon posts a new card for a fresh worker to conclude (no card if a count: is still 0 at the deadline)

@@ wait.settled
class: interface
watch: [#main]

{id} settled: done

@@ note.said
class: interface
watch: [#main]

noted on {id}

@@ cause.said
class: interface
watch: [#main, brickyard:src/brickyard/causegate.py#refusal]

{id}: cause recorded (shown on the card with its time); its code edits are open now

@@ recheck.cancelled
class: interface
watch: [#main, brickyard:src/brickyard/board.py#Board.cancel_recheck]

{id}: recheck cancelled; noted on the card (no recheck card will be posted)

@@ merge.dropped
class: interface
watch: [#main]

{id}: merge dropped; no longer awaiting a merge (noted on the card)

@@ wait-deadline.said
class: interface
watch: [#main]

{id}: wait deadline {duration} from when it began waiting

@@ after-merge.live-already
class: interface
watch: [#main, #_hands_over, brickyard:src/brickyard/gittrack.py#merge_record, brickyard:src/brickyard/gittrack.py#task_commits]

--after-merge: nothing of this item waits for the merge queue: you do not hold it (check the id), or your worktree branch has no commit of its own for it (one whose subject names only other cards does not count). You hold it and no change of it is left to land: do that step now, then `ab done` without --after-merge (R8198)

@@ done.unnamed-entries
class:
  - habit: a review that leaves out entries it lists; write one line per listed entry
  - interface: the rest
watch: [#main, brickyard:src/brickyard/control/knowstale.py#unnamed_entries]

{id} lists {n} entr{if one}y{end}{if no one}ies{end} the result does not name: {names}. Write one line per listed entry, its name first, as written here: `<name>: keep | rewrite | delete | asked <card id> — <reason>` (R13311-1)

@@ done.commits
class: interface
watch: [#main]

 ({n} commit{s} recorded)

@@ done.awaiting-merge
class: interface
watch: [#main, brickyard:src/brickyard/board.py#Board.mark_merge]

; delivered, awaiting merge: the board marks it merged when the merge queue lands your branch{if step}, and posts your --after-merge step as a new card under it then (on a plan's branch: once the plan is live){end}

@@ done.said
class: interface
watch: [#main]

done {id}{note}

@@ cancel.said
class: interface
watch: [#main]

cancelled {id}

@@ read.said
class: interface
watch: [#main]

read {id}

@@ show.no-family
class: interface
watch: [#main]

no board for family {fam} at {other}

@@ list.waiting
class: interface
watch: [#main]

 waiting on {pending}

@@ list.nothing
class: interface
watch: [#main]

nothing

@@ proc.wait-note
class: interface
watch: [#proc_wait_note, #_proc_wait]

长进程 {what}（pid {pid}）结束后接着做：读它的结果和日志，收尾。

@@ proc.needs-identity
class: interface
watch: [#_proc]

ab: proc needs your workload and instance id (--as / --instance, or AB_WORKLOAD / AB_INSTANCE)

@@ proc.not-running
class: interface
watch: [#_proc]

ab: no running process {pid}

@@ proc.needs-keep
class: interface
watch: [#_proc]

ab: --on-exit / --log go with --keep

@@ proc.restart-needs-cmd
class: interface
watch: [#_proc]

ab: --on-exit restart needs --cmd (the command the daemon runs again)

@@ proc.restarts
class: interface
watch: [#_proc, brickyard:src/brickyard/procs.py#RESTART_MAX]

the daemon restarts it when it is gone (in {cwd}, at most {most} times an hour, then a card to {wl})

@@ proc.reported
class: interface
watch: [#_proc]

its exit is reported to {who}

@@ proc.no-host-wait
class: interface
watch: [#_proc, brickyard:src/brickyard/remote.py#proc_wait]

ab: registered here, but no proc: wait on the host: {err}

@@ proc.card-waits
class: interface
watch: [#_proc, #_proc_wait]

{held} now waits on it (proc:{pid}): when it exits, {held} goes back to open with its run time and log tail, and whoever claims it next finishes the work (R11199)

@@ proc.registered
class: interface
watch: [#_proc]

registered pid {pid} ({label}) for {wl}/{inst}{if keep}; long-running, {gone}{end}

@@ proc.not-registered
class: interface
watch: [#_proc]

ab: pid {pid} is not registered by {wl}/{inst}

@@ proc.forgot
class: interface
watch: [#_proc]

forgot pid {pid} ({label})

@@ proc.running
class: interface
watch: [#_proc]

running

@@ proc.exited
class: interface
watch: [#_proc]

exited{_}

@@ proc.keep
class: interface
watch: [#_proc]

[keep]{_}

@@ wait.user-no-card
class:
  - habit: a `user` wait without a card; post the card first, then wait on it
  - interface: the rest
watch: [#main, brickyard:src/brickyard/board_waits.py#claim_questions]

not waiting: {{id}} posted no card to the user in this claim, so a `user` wait has nothing the user can see, answer or end (R14066-1). Post the card first, then wait on it: a question (`ab post --to user --kind request --ref {{id}} --title "<one question>" --option …`, then `ab wait {{id}} --on after:<its id>`), or a step only the user can run (`ab post --to user --type unblock --parent {{id}} …`, then `ab wait {{id}} --on children`); then end your turn.

@@ prompts-only
class:
  - wish: may change only prompts and the tests about them; ask the user with a question card
  - interface: the rest
watch: [#_prompts_only, brickyard:src/brickyard/promptscope.py#outside, brickyard:src/brickyard/gittrack.py#merge_files, brickyard:src/brickyard/board.py#Board.grant]

{id} may change only prompts and the tests about them (`modify: prompts`), and its commits change {files}. Put those back (`git -C <worktree> restore --source {base}... --staged --worktree -- <file>`, commit) and hand in again. If the prompt cannot be right without them: ask the user with a question card that says what and why (`ab post --to user --kind request --needs-changes …`); an answer with Allow changes lifts this limit.

@@ repeat-question
class:
  - wish: the user is not asked the same thing twice; do not ask again
  - interface: the rest
watch: [#_repeat_question_gate, brickyard:src/brickyard/board_text.py#similar_question]

not posted: {id} ("{title}") asks nearly the same for the same card and {state}. Do not ask again: {todo}. If yours is a different question, send the same command again.

@@ repeat-question.answered
class: interface
watch: [#_repeat_question_gate]

the user already answered it: "{answer}"

@@ repeat-question.act
class: interface
watch: [#_repeat_question_gate, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.regranted]

act on that answer (if the user ticked Allow changes with it, the card is authorized and the daemon hands it to an instance with a worktree)

@@ repeat-question.open
class: interface
watch: [#_repeat_question_gate]

it is still open

@@ repeat-question.wait
class: interface
watch: [#_repeat_question_gate]

wait for that answer (`ab wait <your card> --on after:{id}`)

@@ precheck.broken
class: interface
watch: [#_precheck_gate]

(precheck could not run: {err})

@@ restart-check.broken
class: interface
watch: [#_restart_waits_now, brickyard:src/brickyard/daemon/loaded.py#check_now]

(the wait is recorded; whether the commit is already running could not be checked now, the daemon checks it itself: {err})

@@ cancel.held
class: interface
watch: [#cancel_hint, brickyard:src/brickyard/board_waits.py#waiting_on]

{nl}{n} open card(s) wait on {id} (--after) and will not start now that it is cancelled:
{rows}
Cancel each of them too. One that is still wanted: first post it again, --after a new card that does the work of {id} (without --after when it does not need that work).
