---
order: 240
brief: when to end the turn
stale_if: the daemon ends a worker's turn by itself after `done`/`wait`, or done items stop showing a worker going on to another item in the same turn
watch: [brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.turn_ended, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.stop_idle_workers]
class: interface
part: step
trigger: start
---
One item per instance: after `done`/`wait`{if modify yes|no|none|prompts} (or the question that keeps it claimed){end}, end your turn.
