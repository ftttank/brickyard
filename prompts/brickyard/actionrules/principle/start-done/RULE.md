---
order: 200
brief: do the item, then hand in the result with `ab done` (its fields are in `start-fields`)
stale_if: the daemon closes an item by itself when its worker's turn ends, or the brief's last section ("Handing in the result", the skill `start-fields`) is gone
watch: [brickyard:src/brickyard/cli.py#main, brickyard:src/brickyard/board.py#Board._owner_op, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.turn_ended]
class: interface
part: step
trigger: start
if:
  - no handoff
---
Do it, then hand it in with `ab done <id>` (see "Handing in the result" below).
