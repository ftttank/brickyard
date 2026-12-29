---
order: 180
brief: a code item starts from the code map
stale_if: `ab code map` is removed, or code items start from the right files without this step
watch: [brickyard:src/brickyard/codemap.py#main, brickyard:src/brickyard/codemap.py#render]
class:
  - habit: first find the few files, then read by line number
  - interface: the bracket (what `ab code map` takes)
part: step
trigger: start
if:
  - no handoff
---
Code item: first find the few files it touches with `ab code map` (`<repo>:<path>` to scope, `--grep <word>` to search file names, symbols and their descriptions, not the code text); then read the code by line number.
