---
order: 71
brief: you edited a knowledge entry in the knowledge repository's main checkout instead of your card's knowledge worktree
pointer: no
elsewhere: in the skill `knowledge` (where an entry is written and how it is committed)
stale_if: instances can write the knowledge repository's main checkout directly (no card knowledge worktrees any more)
watch: [brickyard:adapters/claude_code/action_rules_hook.py#worktree_knowledge, brickyard:src/brickyard/knowledge.py#home, brickyard:src/brickyard/daemon/knowtrees.py]
class: interface
when: After the worker, which has a card knowledge worktree, edits a .md under `.brickyard/knowledge/` outside it (runtime hook).
head: You just edited a knowledge entry in the wrong copy
trigger:
  - PostToolUse Edit,Write,MultiEdit path worktree-knowledge
---
That file is not your knowledge home. The knowledge repository's main checkout has one writer, the daemon, which merges your card's knowledge branch into it when your card takes effect (R11131-1). Knowledge is written and committed only in `{khome}/knowledge/`: undo this edit there (Edit your change back; delete the file if you created it; if you already committed it, `git -C <that checkout> revert <your commit>`), make the same change in `{khome}/knowledge/<file>`, and commit it with `{knowledge-cmd} commit "{plan}" -m "R<id>: <what>" knowledge/<file>`. The rest of the steps: `{knowledge-cmd} rules "{plan}"`.
