---
order: 271
brief: what to do with a listed knowledge entry marked stale (check on use)
stale_if: listed entries no longer carry the stale tag, or a stale mark is cleared some other way than stamping
watch: [brickyard:src/brickyard/knowledge.py#stale_mark, brickyard:src/brickyard/knowhints.py#hints, brickyard:src/brickyard/plan.py#knowledge_stamp]
class: interface
part: section
trigger: start
if:
  - preclaim
  - stale-hints
---
An entry above marked `(stale)` had a commit on its anchor since it was stamped; about half of them are still right. If this turn you read the code it is anchored on, compare the entry with it sentence by sentence: still right, stamp it (`{ab} plan knowledge stamp "{plan}" knowledge/<file>`: it commits the check, nothing else to commit); wrong, rewrite it, then commit and stamp it as the knowledge rules say. Did not read that code: leave it, and rely on it with care.
