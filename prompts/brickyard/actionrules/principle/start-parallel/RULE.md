---
order: 140
brief: tool calls that do not depend on each other go in one message (runtimes whose `parallel_calls` is set: the two Claude runtimes)
stale_if: instances of the runtime send independent calls in one message untold: turnaudit parallel --by prompt:"in ONE message" shows no gap (R6750)
watch: [brickyard:src/brickyard/daemon/briefs.py#start_parts, brickyard:adapters/claude_code/runtime_claude.py]
class: habit
part: step
trigger: start
if: parallel
---
Put tool calls that do not depend on each other in ONE message so they run in parallel (R6750).
