---
order: 290
brief: the worktree of a branch whose merge failed
stale_if: the merge queue stops sending a failed merge back to its branch worktree
watch: [brickyard:src/brickyard/daemon/worktrees.py#brief_parts, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.repair_worktree, brickyard:src/brickyard/daemon/mergequeue.py#item_text]
class: interface
part: line
trigger: start
if:
  - worktree
  - merge-queue
  - merge-fix
---
This worktree has the commits of the branch whose merge failed ({fix-id}). Fix them here, by the steps at the end of the card (`rebase --abort` starts over; git rerere replays resolutions it has seen).
