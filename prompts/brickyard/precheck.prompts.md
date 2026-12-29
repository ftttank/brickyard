The words precheck.py (`ab precheck`, and the refusal of `ab done` / `ab wait`) gives an instance. How this file is written: prompttext.py.
check and gate look for the word FAILED in these lines.

@@ node.missing
class: interface
watch: [#node_check]

node not installed: skipped node --check for {files}

@@ regenerate.failed
class: interface
watch: [#regenerate_stale]

regenerate: {why}; left as it was

@@ check.no-base
class: interface
watch: [#check, #plan]

ab precheck: cannot find the merge-base of HEAD and {base} in {repo} (pass --base)

@@ check.head
class: interface
watch: [#check]

precheck {repo} against {base}: {n} changed file(s)

@@ check.always
class: interface
watch: [#check, #always_tests]

  related tests, not run here (R19301): the merge train runs them once before this is live. always run (complete flows, faults that set off a rollback): {names}

@@ check.privacy-plan
class: interface
watch: [#check, #privacy_scan]

  commit privacy scan: the commits {base}'s remote branch does not have (R13151-2)

@@ check.tests
class: interface
watch: [#check]

  related test files: {tests}

@@ check.failed-last
class: interface
watch: [#check, #plan, #merge_failed]

  of these, picked only because they failed in the merge queue last time: {tests}

@@ check.node
class: interface
watch: [#check, #node_check]

  node --check: {files}

@@ check.regenerate
class: interface
watch: [#check, #regenerate_stale]

  regenerate: {files}

@@ check.stale
class: interface
watch: [#check, #regenerate_stale]

FAILED regenerate: {f} was out of date with the code; it is written again in the worktree now: commit it with your change

@@ check.node-failed
class: interface
watch: [#check, #node_check]

node --check FAILED {f}
{out}

@@ check.privacy
class: interface
watch: [#check, #privacy_scan]

commit privacy scan: {result}

@@ privacy.hit
class: interface
watch: [#check, #gate]

FAILED commit privacy: {h}

@@ check.result-failed
class: interface
watch: [#check]

precheck: FAILED

@@ check.result-ok
class: interface
watch: [#check]

precheck: ok

@@ privacy.fix
class:
  - wish: no forbidden word in a commit's message, author or content
  - interface: the rest
watch: [#check, #gate, brickyard:src/brickyard/daemon/mergequeue.py#push_scan]

FAILED commit privacy: rewrite those commits themselves (message, author, content) without the word; a fix commit on top does not help, every commit not pushed yet is scanned (knowledge: commit-privacy-test-failure)

@@ privacy.no-plan
class: interface
watch: [#privacy_scan]

skipped (no plan folder here)

@@ privacy.broken
class: interface
watch: [#privacy_scan]

could not run ({e}); the merge queue suite scans again

@@ privacy.skipped
class: interface
watch: [#privacy_scan]

skipped ({why})

@@ gate.privacy
class: interface
watch: [#gate, #privacy_scan]

not done: precheck failed in {repo} (commit privacy scan):
{hits}
{fix}

@@ gate.failed
class: interface
watch: [#gate, #check]

not done: precheck failed in {repo}; fix these, commit, and run the same command (`ab done` or `ab wait`) again:
{lines}

@@ help.repo
class: interface
watch: [#main]

the worktree to check (default: $AB_WORKTREE, else the repo around the cwd)

@@ help.base
class: interface
watch: [#main]

the branch it merges into (default: $AB_WORKTREE_BASE, else master)

@@ help.list
class: interface
watch: [#main]

only print what it would run

@@ no-repo
class: interface
watch: [#main]

ab precheck: not in a git repo (pass --repo <worktree>)
