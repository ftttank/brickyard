---
order: 71
brief: you edited a knowledge entry in your worktree's copy instead of the main checkout's
pointer: no
elsewhere: in the skill `knowledge` (where an entry is written and how it is committed)
stale_if: the knowledge home moves out of the Code repo (no `.brickyard/` copy rides a branch any more), or `ab done` refuses a branch that carries `.brickyard/knowledge/` changes, so the mistake cannot land
when: After the worker edits a .md under `.brickyard/knowledge/` of a checkout that is not the knowledge home (its own worktree) (runtime hook).
head: You just edited a knowledge entry in the wrong copy
trigger:
  - PostToolUse Edit,Write,MultiEdit path worktree-knowledge
---
That file is your worktree's copy of the knowledge: an edit there rides your branch with the code, lands only when the merge train takes the branch, and clashes with every entry edit that reached master first. Knowledge is written and committed only in `{khome}/knowledge/` (master): undo this edit in the worktree (`git -C <worktree> checkout -- .brickyard/knowledge/<file>`, or delete the file if you created it; if you already committed it there, `git -C <worktree> revert` it or drop it from your commit), make the same change in `{khome}/knowledge/<file>`, and commit it with `{knowledge-cmd} commit "{plan}" -m "R<id>: <what>" knowledge/<file>`. The rest of the steps: `{knowledge-cmd} rules "{plan}"`.
