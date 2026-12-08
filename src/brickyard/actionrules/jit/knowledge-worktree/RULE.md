---
order: 71
brief: you edited a knowledge entry in another copy than your knowledge home (a code worktree's, or the knowledge repository's main checkout)
pointer: no
elsewhere: in the skill `knowledge` (where an entry is written and how it is committed)
stale_if: no `.brickyard/knowledge/` copy is left that a worker could edit by mistake (code repositories carry no knowledge and card knowledge worktrees are the only place an instance writes knowledge)
when: After the worker edits a .md under `.brickyard/knowledge/` of a checkout that is not its knowledge home (runtime hook).
head: You just edited a knowledge entry in the wrong copy
trigger:
  - PostToolUse Edit,Write,MultiEdit path worktree-knowledge
---
That file is not your knowledge home. A code worktree's copy rides your code branch and clashes at merge; the knowledge repository's main checkout has one writer, the daemon, which merges your card's knowledge branch into it when your card takes effect (R11131-1). Knowledge is written and committed only in `{khome}/knowledge/`: undo this edit (`git -C <that checkout> checkout -- .brickyard/knowledge/<file>` or `knowledge/<file>`, or delete the file if you created it; if you already committed it there, revert that commit), make the same change in `{khome}/knowledge/<file>`, and commit it with `{knowledge-cmd} commit "{plan}" -m "R<id>: <what>" knowledge/<file>`. The rest of the steps: `{knowledge-cmd} rules "{plan}"`.
