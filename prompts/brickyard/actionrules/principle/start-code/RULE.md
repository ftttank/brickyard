---
order: 180
brief: a code item starts from the code map
stale_if: `ab code map` is removed, or code items start from the right files without this step
watch: [brickyard:src/brickyard/codemap.py#main, brickyard:src/brickyard/codemap.py#render]
class: habit
part: step
trigger: start
if:
  - no handoff
---
Code item: first find the few files it touches with `ab code map` (`<repo>:<path>` to scope, `--grep <word>` to search); then read the code by line number.
