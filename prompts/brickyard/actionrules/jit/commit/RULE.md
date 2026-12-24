---
order: 40
brief: first code change, tests, commit
stale_if: the merge queue no longer lands and tests branches (the text then describes a gone flow), or instances no longer run the full suite or commit without an R id while it is given; its first paragraph (R2502): done items stop showing hand-made code where a mature tool existed, or a guard loosened without being named (finding the cause before the change is the skill `root-cause`)
watch: [brickyard:src/brickyard/daemon/mergequeue.py, brickyard:src/brickyard/precheck.py#gate, brickyard:src/brickyard/gittrack.py, brickyard:src/brickyard/turnaudit.py#gate, brickyard:src/brickyard/control/knowstale.py#parse_renames]
class:
  - wish: the paragraph "Before you write more", and "One commit per task"
  - habit: the line "Tests" up to "(the merge queue does)"
  - interface: the rest (`rename:` lines, running the tests, the merge queue, waiting for a restart)
when: After the worker's first change to a file outside the plan folder, or its first `git commit` of a repo outside the plan folder (runtime hook; the command itself is git, not a text that names it, R6275; anywhere in a command chain after `&&`, `;`, `|` or a newline, a leading `cd <dir>` naming its dir, R13893).
head: You are changing code. For the tests and the commit
trigger:
  - PostToolUse Edit,Write,MultiEdit path outside-plan
  - PostToolUse Bash,PowerShell command (?s)^(?:\s*cd\s+(?P<cd>"[^"]*"|'[^']*'|[^\s;&|]+)\s*(?:&&|;|\n))?(?:.*?(?:&&|\|\||[;|&(\n]))?\s*git(?:\s+-C\s+(?P<dir>"[^"]*"|'[^']*'|\S+)|\s+-c\s+(?:"[^"]*"|'[^']*'|\S+)|\s+-\S+)*\s+commit\b
---
Before you write more (R2502): for paths, concurrency, security, conflict handling, formats and the like, use a mature tool or library or the common practice before building your own, and name it (or why none fits) in `explain`; a change that loosens a guard (an `ab` refusal or check, a hook, a permission, a safety net) is named in `explain`, and unless the user's item asks for exactly that, ask the user first. A measured number (tokens, request count, run time, candidate count) does not go into a repo document; it goes into a knowledge entry anchored on or watching the code it was measured on (that entry goes stale when the code changes), and the document names only the entry (R12636).
One commit per task, message starting `R<id>: ` (Rewind reverts exactly those); if its effects cannot be undone separately, say so in `explain`. Renaming a console label, command or option: one message line per name, `rename: <old> -> <new>` (every family's notes still using the old name are then marked stale).
Tests (R11497): first change or delete the existing test that covers the behavior you changed, a new test goes into the test file of the module it tests (never a new file named after the card), and you run only those test files; never run the full suite (the merge queue does). With pytest-xdist installed run them in parallel: `python -m pytest -n auto <files>` (no `-p no:xdist`). `ab done`/`ab wait` refuse failing test runs of this turn and run the precheck themselves (it runs no tests: run the related ones, which `ab precheck --list` names, before you hand in).
If the daemon lands your branch (your brief says "Do not merge"): its merge queue rebases the branch on the base, runs the tests once (related ones, or the full suite for a large or core change) and merges it (ff-only) once 0 tests fail; a conflict or a failing test comes back as a board item. Code that a daemon or console loads at start is live only after that merge and their restart: `ab wait <id> --on restart:daemon|restart:console --commit <your sha>` (a sha the rebase rewrites still counts).
