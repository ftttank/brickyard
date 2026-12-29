---
order: 280
brief: the worker's own git worktree
stale_if: workers stop getting their own git worktree
watch: [brickyard:src/brickyard/daemon/worktrees.py#brief_parts, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.take_worktree, brickyard:src/brickyard/modifyguard.py#outside_refusal]
class: interface
part: section
trigger: start
if:
  - worktree
---
Your own git worktree for {repo}: {worktree} (branch {branch}, from {base}). Make every code change and commit there, never in {repo} or another worktree. Use `git -C {worktree} …`. {if merge-queue}Do not merge: the daemon's merge queue does.{end}{if no merge-queue}To land work: commit, `git -C {worktree} rebase {base}`, then `git -C {repo} merge --ff-only {branch}` (if your rights allow it, else ask on the board). The daemon removes the worktree after you stop only if it is clean and merged.{end}
