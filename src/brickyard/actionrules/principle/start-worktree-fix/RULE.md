---
order: 290
brief: the worktree of a branch whose merge failed
stale_if: the merge queue stops sending a failed merge back to its branch worktree
part: line
trigger: start
if:
  - worktree
  - merge-queue
  - merge-fix
---
This is the worktree of the branch whose merge failed ({fix-id}); its commits are still on it. Fix it here, do not cherry-pick it into another worktree: `git -C {worktree} rebase {base}`; for each conflict edit the files, `git -C {worktree} add <file>`, `git -C {worktree} rebase --continue` (`--abort` starts over; git rerere replays resolutions it has seen); failed tests: fix and commit. Run the affected test files, then `ab done` (the queue lands this branch again).
