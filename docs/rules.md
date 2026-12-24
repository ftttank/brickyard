# Coordination rules (vendor-neutral)

These rules apply to every agent instance working in a family that has a board
(`.planning/<family>/_board/`). Adapters load them at start and surface the
inbox each turn; nothing here depends on a particular model or tool vendor.

## Addressing
- Work and information go to **workload names** (`scripts`, `female`, the family
  name for the top plan, or `*` for everyone), never to a specific session. The
  item survives when nobody of that workload is online or an instance is replaced.

## What goes on the board
| You want to… | Do | Not |
|---|---|---|
| ask another workload to do something | `ab post --to <wl> --title … [--body …]` (kind request) | a direct message |
| tell others you already changed something that affects their work | `ab post --to <wl or *> --kind changed` (an FYI: nobody works it; for work use kind request) | a direct message "FYI" |
| record a decision others must follow | `ab post --to * --kind decision`; readers run `ab read <id>` | repeating it in chat |
| report progress / a finished analysis | `ab post --kind report` with a pointer to the file | pasting it into a message |
| flag an anomaly | `ab post --kind incident` | waking someone |
| answer a request | `ab done <id> --fields-file <json>` (conclusion, explain, basis, …: result_schema.json) | an acknowledgement message |
| hand on, half done, merged but not loaded yet | `ab wait <id> --on restart:<proc>\|children\|child:<id>\|after:<id>\|merges:<n>\|user --fields-file <json>` | `done` before it is live |

- No acknowledgements, no "got it", no FYI wakes. The poster sees your `done`
  result in its own inbox at its next turn.
- `done` means live: the user can see the change now. Anything not live yet waits (`ab wait`) and stays in the console's Active with
  what it is stuck on; the board settles it to done when the restart happens. A wait on children (or `child:` / `after:`) is never
  settled by the board: when they finish the item goes back to open and a fresh instance writes the final answer (R601).
  A part handed on or split off is posted with `--parent <id>`: the parent waits for it and shows its result.
- Correcting an item: `ab cancel <id> --reason …` and post a new one.

## Taking work
- Check your inbox (shown automatically each turn; `ab inbox --all` for everything).
- Before working on a request: `ab claim <id>`. Exit code 3 = someone else has it; leave it.
  There is no time estimate (R4440 removed `claim --eta` and `ab eta`): every item is supervised by one
  threshold at AI pace (policy `eta_default`, 10m, R2787: most items finish in 1-7 minutes) — short Q&A / small
  edits finish well inside it and never draw attention. A checkpoint (skill `hook-checkpoint`) is put after a
  tool call once when your context passes `rotate_at_tokens` (R6530: not on time any more): post the parts
  another worker could start now with `--parent`; carry on with your own part while it still needs what you
  read; hand off only when what you read is used up. It is said once. The
  console marks an item far past the threshold, with no activity from you, as possibly stuck.
- Your activity keeps the claim alive; if you stop, the lease expires and the
  item goes back to open. Can't finish? `ab release <id>`.
- Items with unmet `--after` dependencies are listed as waiting; don't start them.

## Finding code before you read it (R2802)
- On an item that changes or investigates code, the first step before reading files is to locate the few files
  it touches, rather than grep-and-Read your way in. `ab code map [<repo>:<path|dir>] [--grep <word>]` prints a
  live, generated map of the code — never hand-written, never stored in knowledge/ (which would go stale):
  - no argument: an overview of the repo's source tree, one line per file (path, line count, the first sentence
    of the module docstring / top comment / title). The whole of a repo is a few KB.
  - a directory: that directory's overview (recursive).
  - a file, or `--grep <word>`: the matching files' overview lines plus their top-level `class`/`def` with line
    numbers and each docstring's first sentence. `--grep` keeps only files/symbols whose path, name or docstring
    contains the word.
  Repo names and paths reuse the knowledge anchors' repo map (`policy.json` `code_repos`/`worktrees`); inside a git
  worktree it reads the worktree's code. It needs no board. Then, for each file the map points at, consult that
  file's knowledge (`ab plan knowledge find <plan dir> <repo>:<path>`) and read the specific code by line number.

## Direct messages: only when the target must act now
- Use the runtime's direct message only if waiting for the target's next turn
  would cause harm (a live process is doing damage, the user is blocked on it).
  Post the same thing to the board too so it's on record.

## Background processes
- A process you start and leave running past your turn (dev server, watcher, long job) must be registered:
  `ab proc add --pid <pid> --label "<what it is>" [--cmd "<command>"]`; `ab proc rm --pid <pid>` once it has
  ended or you stopped it; `ab proc list` shows yours. The console lists it under your session and flags it
  as orphaned if you end while it still runs. R1688: one meant to outlive you (a guard, a monitor) gets
  `--keep [--log <file>] [--on-exit user|<workload>]`: listed per workload as long-running, never orphaned;
  once it is gone the daemon posts one card to `--on-exit` (default: your workload) with how long it ran and
  the log's last lines (the daemon is not its parent: no exit code), and forgets the entry. R1709:
  `--on-exit restart` (needs `--cmd`; the current directory is recorded) makes the daemon run the command
  again, detached, output appended to `--log`, and register the new pid with the same fields; at most 3
  restarts an hour per entry, after that the card goes to your workload. Stop what you started before you end, unless it is meant to
  outlive you (then say so in your hand-off).

## Starting other instances
- After starting a helper instance whose result you don't need this turn,
  detach from it so you aren't woken at each of its turn ends.
- A helper reports through the board (`report` / `done`), not by messaging you.

## The user
- The user may talk to any instance. Anything from that conversation that
  affects other workloads or shared resources must be posted to the board.
  Scheduling changes (start/stop/scale) go to the spec, not to chat.

## Why the rules are what they are
The rule texts (the daemon's start brief = the principle skills
`prompts/brickyard/actionrules/principle/start-*/RULE.md`, `adapters/*/rules_*.md`) keep one line and a board id
per rule; the reasons and history live here (R3180).
- Three kinds of skill, three folders (R4844): `actionrules/jit/` (given at a moment: a hook, `ab post` /
  `ab done`, a message sent mid-run), `actionrules/principle/` (the start brief, `trigger: start`),
  `actionrules/playbooks/` (Playbooks, `trigger: button`: a row of the console's Playbooks menu / `ab plan run
  <plan> <topic>` posts one card whose body is the playbook; Reflect is one (Wiki went in R8245); `default: off` = only in
  a family whose policy `manual_skills` names it). load() refuses a skill in the wrong folder.
  R18887: a jit skill of the package that belongs to a playbook says so with `playbook: <topic>` and is given only
  in a family where that playbook has a button (`actionrules.applies`): `jit/autoresearch-launch`, the reminder
  before `ab done` that the last experiment card of a batch starts a round of `autoresearch`, so families with
  that playbook off never see it.
  R4979 (user answer R5003=C): "manual skill" was renamed Playbook because workers asked for one wrote a Claude
  Code SKILL.md under ~/.claude/skills; a folder still named `manual/` is read as `playbooks/`. The start
  skill `start-playbooks` that said so in every brief was removed in R6275 (the user's pick, R6329). Internal names (`manual_skills`, `/api/manual`,
  card type `manual:<topic>`) kept so existing policies and cards still work.
- Adding a headless rule: one needed only while doing one thing goes into an `actionrules` topic
  (one folder `prompts/brickyard/actionrules/jit/<topic>/RULE.md`: brief words, class, moment, trigger, text;
  `tests/test_action_rules.py`); one every item needs is a start skill (a folder `principle/start-<name>` with
  `trigger: start`; without `no handoff` in its `if:` rotation successors get it too) with its marker in
  `briefs.headless_must` (`tests/test_briefs.py` checks start_brief and
  peer_brief); never only in a .md file. Keep it short: a rule the tools already enforce (`ab done`/`ab wait`
  refusals, the permission layer) gets at most one clause; a rule for some items goes in only when the claimed
  item needs it (an `if:` on a fact, e.g. `modify no`: the item's `modify:` line, R3556, where
  `no` = not authorized to change what the family maintains, so no worktree and the `start-sort-unauthorized`
  step; `yes` = authorized, the `start-sort-change` step (do it); `none` = no such line (an old item, or the
  item is not known yet), the same `start-sort-change` step: every new card carries the field, R8894; `prompts` =
  a knowledge review or a fix it set off, the `start-sort-prompts` step: correct prompts and their tests only, R16901);
  `ab` is spelled out in full once in the head. Full
  wording of tool-call rules is the adapter's (`runtime_claude.write_rule`).
- A skill only one plan family needs (R3436/R3438) is not a product change: it goes in that family's plan
  folder, `<family dir>/skills/<kind>/<topic>/RULE.md` (same format, committed with the plan repo, next to
  knowledge/), and only that family gets it; where it sits is its scope, so the package has no `families:`
  key (load() refuses it) and names no family. Every place that gives skills (the hook, `ab post` / `ab done`,
  the start brief, the Reflect card, `ab rules`, the plan guard) reads `actionrules.rules_of(<family dir>)`.
  Why: each family's project must stand without ab, and a family must not have to edit the product to change
  its own skills, nor see another family's.
- Single source (R3173, R3177, R3180): headless instances follow the brief, and only point at the rules files, so a
  rule that lived only in `rules_claude.md` (e.g. R2642) went unseen and the two copies drifted. Now the brief
  holds every headless rule (`briefs.headless_must`, checked by `tests/test_briefs.py`). R111: the
  brief no longer points at any rules file (the rare-case items carry their how-to in their body; `ab proc add`
  is `actionrules.PROC_RULE`, shown when a background process starts, R574), and `rules_claude.md` is gone. R1305: `rules_interactive.md`
  (board rules, ingress, Jobs, 85% rotation for interactive sessions) is gone too, with the two hooks meant to
  deliver it (`ab_inbox.py`, the `--hook` half of `handoff_hook.py`): they were never installed, so a session
  only got the file by reading it unprompted, and the daemon does the fan-out and the rotation. An interactive
  session is for talking with the user and the `/unblock` sweep; there is no rules file of any kind now.
- Parallel tool calls (R1422): one item measured 238 s for 63 tool calls, each in its own message; most of the
  time was model time between calls. R6228 dropped the brief line: Claude Code's and Codex's own system prompts
  say it, and the vertex tool loop cannot run calls in parallel. That was measured wrong: opus instances fell
  from ~1.6 to ~1.4 calls per message and lone lookups sent one after another rose from 10-11% to 15-16% of
  messages (R6694), so R6750 put the parallel half back for runtimes with `parallel_calls` (claude_code) only
  (start skill `start-parallel`, `if: parallel`); the no-re-Read half stays out. Check with
  `turnaudit parallel --by model` and `--by prompt:"in ONE message"`, opus rows only.
- Code map first (R2802): R2492 spent 23 of 41 turns grepping and reading, then found a ready knowledge entry on
  the file it was editing.
- Work plans fan out (R53): a course-family instance laid every plan out as a serial chain, waited for "go", and its
  R82 promise to parallelise was lost because each instance starts fresh; the family's policy cap (default
  max_per_workload 1, now 6) also silently overrode the spec's Max 6. The brief now says a plan's independent
  steps go out together as sibling items.
- Parallel siblings (R2642): the daemon runs peer instances at once, so independent parts posted without `--after`
  go ready together and fan out. Two habits defeated that: chaining parts with `--after` when the later one did
  not read the earlier one's output, and doing one independent part yourself before posting the rest (a whole
  turn run serially).
- Splitting big items (R913, user chose R917=A): a fresh instance per part keeps every context short; small
  parts stay in the task because a fresh start costs more than they do.
- Follow-ups carry `--parent` (R1987): the user deals with the task card only (one progress line, Rewind undoes
  the sub-items too), so the task is done once all it set off is done.
- What needs the user (R1446): the user does not want technical questions; only goal/scope, permissions/hooks/home
  config, irreversible steps and spending go to them. A decision question is a card to the user, and the item itself
  waits on it (`--on after:<q>`), not as a child (R886), because a child's answer does not settle the parent.
  `ab wait --on user` on an item that posted no card to the user in this claim is refused (R14066-1): nothing
  would show, answer or end that wait.
- Knowledge first for current state (R2721): the thread context `ab show` injects is a snapshot at that moment and
  never updated; knowledge/ is maintained. Questions about "why did we decide X" are answered from the cards.
- Done means live (R300) and auto restart (R397): the user judges by what they can see; the merge queue and the
  daemon merge and restart by themselves, so a result never asks the user to merge or restart.
- Ways of calling (R423): headless instances have nobody to approve a prompt; a refused call kind that repeats
  (2+ denials) is not asked about since R6087 (the user's answer R6065 was nearly always "rewrite"): the daemon
  writes it into the family's Just-in-time skill `skills/jit/denied/RULE.md` (daemon.md, turn audit).
- Unblock items: classifier denials (`rm -rf`, worktree remove, `~/.claude/` writes, anything needing a screen)
  are refused for good headless; the user chose one manual `/unblock` sweep over a resident interactive session
  per family.
- Tests (R532, R19301): the merge queue tests each batch once, at low priority; per-instance full runs
  multiplied CPU load. `ab precheck` (R2222) runs no tests: generated files, `node --check`, the privacy scan.
