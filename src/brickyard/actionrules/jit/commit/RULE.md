---
order: 40
brief: first code change, tests, commit
stale_if: the merge queue no longer lands and tests branches (the text then describes a gone flow), or instances no longer run the full suite or commit without an R id while it is given; its first paragraph (R2502): done items stop showing fixes for problems no record shows, hand-made code where a mature tool existed, or a guard loosened without being named (finding the cause before the change is the skill `root-cause`, R12148)
when: After the worker's first change to a file outside the plan folder, or its first `git commit` of a repo outside the plan folder (runtime hook; the command itself is git, not a text that names it, R6275).
head: You are changing code. For the tests and the commit
trigger:
  - PostToolUse Edit,Write,MultiEdit path outside-plan
  - PostToolUse Bash,PowerShell command ^git(?:\s+-C\s+(?P<dir>"[^"]*"|'[^']*'|\S+)|\s+-c\s+(?:"[^"]*"|'[^']*'|\S+)|\s+-\S+)*\s+commit\b
---
Before you write more (R2502): change only what a first-hand record shows happened (a log line, a failing test, a board item), not what theory says could; for paths, concurrency, security, conflict handling, formats and the like, use a mature tool or library or the common practice before building your own, and name it (or why none fits) in `explain`; a change that loosens a guard (an `ab` refusal or check, a hook, a permission, a safety net) is named in `explain`, and unless the user's item asks for exactly that, ask the user first.
One commit per task, message starting `R<id>: ` (Rewind reverts exactly those); if its effects cannot be undone separately, say so in `explain`. Renaming a console label, command or option: one message line per name, `rename: <old> -> <new>` (every family's notes still using the old name are then marked stale).
Tests (R11497): first change or delete the existing test that covers the behavior you changed, a new test goes into the test file of the module it tests (never a new file named after the card), and you run only those test files; never run the full suite (the merge queue does). With pytest-xdist installed run them in parallel: `python -m pytest -n auto <files>` (no `-p no:xdist`). `ab done`/`ab wait` refuse failing test runs of this turn and run the precheck themselves.
If the daemon lands your branch (your brief says "Do not merge"): its merge queue rebases the branch on the base, runs the full suite and merges it (ff-only) once 0 tests fail; a conflict or a failing test comes back as a board item. Code that a daemon or console loads at start is live only after that merge and their restart: `ab wait <id> --on restart:daemon|restart:console --commit <your sha>` (a sha the rebase rewrites still counts).
