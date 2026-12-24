# Plan format `ab/v1` (daemon-managed task_plan.md)

A plan is **daemon-managed** when its `task_plan.md` has a `## Workloads` table ([control.md](control.md),
"Spec: the Workloads table"). Like a resource object in a controller, it has a fixed shape, and
reconcile checks that shape every tick (R1520, under R1517). This page is that shape, version
`ab/v1`. Nothing here is a new rule: each comes from planning-with-files format v2 (its `SKILL.md`,
"Plan file lifecycle") or from decisions recorded in [daemon.md](daemon.md), cited per row.

## Version

- A plan may declare `<!-- plan-format: ab/v1 -->` anywhere in task_plan.md. No declaration = `ab/v1`.
- Any other version is reported once under "Spec problems" and the format is not checked further
  (a newer plan read by an older brickyard).

## Sections

Level-2 headings (`## Name`), matched case-insensitively; headings inside ``` fences don't count.
Sections not listed are allowed and not checked (Parent Plan, Sub-plans, Key Questions, Errors
Encountered, Notes, …).

| Section | Required | Written by | Shape / rule | Source |
|---|---|---|---|---|
| `## Goal` | yes | a user-decided item only | not empty (HTML comments don't count); intent and limits only: `ab plan lint` reports a Goal / Direction line that reads as state or names code no plan repo has, and `ab done` asks once when a card's commits or result touch a line's names or terms (control/goalcheck.py, R13580) | SKILL.md State zone; task_plan commit-msg hook (R1129, installed by R17650) |
| `## Goal Ledger` | dropped (R445 / R449 = B) | nobody | not read, not required, not reported: progress and evidence are the board and git log; acceptance criteria that matter go in `## Goal` | was SKILL.md "Goal Ledger" |
| `## Direction` | no (optional: still-in-force decisions may live as board pending-user items instead; `planschema.REQUIRED` is Goal only) | a user-decided item only, citing it | if present, once; rules still in force that need judgment; no line cap (R13568) | SKILL.md State zone (R718); R1002 |
| `## Workloads` | yes (defines daemon-managed) | the user | see control.md | control.md |
| `## Current Phase` | no | — | only a pointer to `## Board state` in dashboard.md | R1129 |
| `## Phases`, `## Archived Phases` | no | history: instances don't add phases; the archiver moves old ones out | not checked | SKILL.md (daemon-managed: instances don't touch phases) |
| `## Decisions Made` | no | nobody (retired, R1002/R1162) | old rows stay as history; not checked | knowledge `mature-core-design-on-trial` |
| `## Next Step` | **retired** | — | reported if present: live state is the board-state block in dashboard.md / `ab inbox --all` | SKILL.md State zone, Rule 4 |

Each known section once: a second `## Goal` (etc.) is reported, and only the first is read.

## Generated, not in task_plan.md

| What | Where | Written by |
|---|---|---|
| board state (in progress / waiting / ready / blocked) | `dashboard.md` `## Board state` | reconcile (R369, R1129; a leftover block in task_plan.md is replaced by a pointer once, `control/planstate.py`) |
| done-item log | the board (`ab list --state done`, kept 600 + `_board/archive`); optionally also `progress.md` `## Session YYYY-MM-DD (board log)` when `plan_log` is on | board is the source; reconcile mirrors to progress.md only with `plan_log=1` (off by default since R2312, R727); instances never write progress.md |
| budgets / archiving | `*_archive.md` | reconcile runs `plan_archive_cmd` (control.md, plan-file budgets) |
| knowledge | `knowledge/<slug>.md` | instances, one entry per file, linted before commit (SKILL.md "Knowledge directory") |
| knowledge upkeep cards | the board: `knowledge-review` (one keep / rewrite / delete pass: entries that are stale, written or changed, or listed and never opened, `control/knowstale.py`; R13573: also goal / direction lines, rules, the user's preferences and the two configs written or changed, `control/memreview.py`; R16904: also the program's prompts, and any rule or prompt whose code changed (named in its `watch:`); R17242: the words a program file gives an instance are in `<file>.prompts.md` next to it, `prompttext.py`, each section with its `class:` and `watch:`, and `tests/test_promptscan.py` fails on a sentence written in the program unless `tests/not_prompts.json` or a `# not-prompt:` comment says who else reads it; what a review may change goes by the `class:` each names, `promptclass.py`; a new model calls nothing up, R19327): the one way knowledge shrinks; no archive layer, condense card or size / count cap (R13568) | reconcile |

## Manual mode: a board family without a daemon (R1536)

Any plan dir can be a board family, daemon or not (R1522). Make one with:

```
ab plan init  <dir> [--goal TEXT] [--workload NAME]   # a new plan
ab plan adopt <dir> [--workload NAME]                 # a plan that already has task_plan.md
```

Both are idempotent and never delete or rewrite existing text (`brickyard/planinit.py`). They add
what is missing: `_board/`; `## Goal` / `## Direction` / `## Workloads` in task_plan.md
(inserted before `## Phases`); `knowledge/` and, if absent, a findings.md pointing to it; the runtime
lines in `.gitignore`; and `git init` + a first commit of the plan files, unless the dir is already in a
work tree (then nothing is committed). A plan folder that is a repository of its own also gets the commit check on
Goal / Direction / Workloads (`control/spechook.py`, R17650); a starting daemon writes it again, for its family and
the ones beside it, where it is missing or differs. What they cannot fix without deleting text, such as a leftover
`## Next Step`, is printed as `note:`; edit it by hand. `--no-git` skips the git step.

The Workloads row is `<workload> | long | ai | paused | 6` (Max 6, R49; workload = the dir name unless `--workload`).
Paused means nobody starts instances: you, in an ordinary session, are the instance. Every command takes
`--board <dir>/_board --as <workload>` (or set `AB_BOARD` / `AB_WORKLOAD` once):

| Step | Command | Note |
|---|---|---|
| see the work | `ab inbox` (`ab inbox --all` for everything) | what is open for `<workload>` |
| add work | `ab post --to <workload> --title … --body …` | one item per thing to do; `--after <id>` for order |
| take one | `ab claim <id>` | exit 3 = someone else has it |
| finish | `ab done <id> --fields-file <json>` | knowledge first: `knowledge/<slug>.md`, `ab plan lint <dir>`, `git add` + `git commit -- knowledge/<slug>.md` |
| ask the user | `ab post --to user --kind request …`, then `ab wait <id> --on after:<question id>` (a bare `--on user` with no card is refused, R14066-1) | the answer arrives in `ab inbox` |
| keep files lean | `ab plan lint <dir>`, `ab plan archive <dir>` | what reconcile would run under a daemon |

Without a daemon nothing writes dashboard.md; the board itself is the record (the progress.md board log is
off by default anyway, R2312). To hand the plan to the daemon later, set the row's Desired to `running` (or leave it paused:
a paused workload with ready items is still started) and start a daemon with `--family-dir <dir>`.

## Commands: `ab plan` (R1519, R1521)

A daemon-managed plan is handled through `ab`, like a resource through its controller's CLI. They need no
board unless noted, and take the plan dir as their argument.

| Command | Does | Replaces |
|---|---|---|
| `ab plan show <dir>` | read-only summary: Goal, knowledge/ size, the board's open items, warnings | `/pln-open`'s resume summary |
| `ab plan lint <dir>` | knowledge/ admission check (front matter, anchors; no size or count cap, R13568) + warnings; exit 1 on a knowledge problem | `plan_lint.py` |
| `ab plan prompts <dir> [--text] [--repo <checkout>]` | everything besides knowledge/ that the review goes through: rules, the program's prompts, goal lines, configs, each with the code it depends on; `--text` prints each one's text (R16904) | — |
| `ab plan knowledge find <dir> <path\|anchor>` | entries whose `anchor:` or `watch:` covers the path (a directory anchor covers its files) or lies under it; run before writing knowledge, update the hit instead of adding (R2154) | — |
| `ab plan knowledge hints <dir> <id>... [--scores]` | the entries a start brief lists for these board items (`brickyard/knowhints.py`: the entry anchored on a file the item names, and entries sharing rare words with it, Chinese by character pairs; an entry's `keywords:` adds words its title lacks). `--scores`: the 6 best with score and shared words (R576); `+` lines are the brief's weaker matches, titles only, as many as clear `knowhints.RELATED_MIN` (R3403) | — |
| `ab plan knowledge near <dir> [<id>] [--text "<what you learned>"]` | before recording what an item taught (R6636, Mem0's ADD/UPDATE/NOOP): the 1-3 existing entries closest to the finding and the item (`knowhints.nearest`, same scoring as `hints` without its bar), then the choice: merge into one / add a new entry / `--knowledge none`. `ab done` prints the same list when it refuses a result whose `--knowledge` field names no entry | — |
| `ab plan knowledge list <dir>` | every entry's file name and title (the catalogue the start brief points at, R3403) | — |
| `ab plan knowledge stamp <dir> [<file>...]` | records that the entry holds for the code as it is now (anchor repo's HEAD, `tool:` version, else today) as a commit of its own that changes no file (`brickyard/knowlog.py`, R17953); no file = every anchored entry never checked. The header has no `evidence:` / `as_of:`: who changed an entry and its last check are read from git. Repo names map to checkouts via policy.json `code_repos`, else each `worktrees.*.repo` basename. Lint: anchor unique (watch may overlap), `user:`/`env:` need `expires: <date\|never>`, a missing anchor is a problem (R2156; no check yet and a past `expires` only warn) | — |
| `ab plan archive <dir>` | move old phases / sessions out to `*_archive.md` (reconcile runs it too) | `archive_plan.py`, `/pln-end` step 4 |
| `ab plan init <dir>`, `ab plan adopt <dir>` | make a dir a board family (see Manual mode above, R1536) | `/pln-open` new plan |
| `ab plan run <dir> <topic>` (`ab plan reflect <dir>` the same; `ab plan wiki` went in R8245) | posts the card of a Playbook (R4979; was "manual skill": `actionrules/playbooks/<topic>/RULE.md`, or the family's `skills/playbooks/`, old `skills/manual/` still read, R4844) to the family's workload, its body the skill; needs the board; none if one is open; a skill with `default: off` only where policy `manual_skills` turns it on | `/pln-end` step 4b |

Not carried over, because the board already does it for a daemon-managed plan:

| pln step | Why not needed |
|---|---|
| `/pln-open` locate / arm hooks / notify sessions | the daemon starts each instance with a brief naming the plan; the board is the only channel between instances |
| `/pln-open` new plan or sub-plan | a new plan is `ab plan init` (R1536); a part of the work is a board item with `--parent`, not a sub-plan |
| `/pln-end` flush / untrack / notify | an instance records knowledge before `ab done`/`ab wait`, writes a hand-off when it rotates; reconcile writes progress.md and dashboard.md |
| `/pln-end` auto-commit | instances commit their own files with the path (knowledge/, task_plan.md); a blanket `git add -A` would take another instance's half-done file |
| `/pln-merge` | no sub-plans: child items close into their parent item; deleting a plan folder stays a user decision |

## How it is checked

`control/planschema.py` `check(text)`; `spec.load_spec` appends its problems (prefixed
`plan format (ab/v1): `) to the spec's `errors` for a daemon-managed plan, so they show under
"Spec problems" in dashboard.md and in the console, next to the Workloads problems. Like those they
are only reported: nothing raises, no proposal is made from them, and task_plan.md is never written.
Budgets (size of the state zone, of the whole file) stay with reconcile's plan-file budgets, not here.
