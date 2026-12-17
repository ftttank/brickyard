---
order: 120
brief: the runtime's setup steps (how to call tools, the user's preferences)
stale_if: the runtime needs no setup steps (no approval-free call form, no user preferences to state)
watch: [brickyard:adapters/claude_code/runtime_claude.py#write_rule, brickyard:adapters/claude_code/runtime_claude.py#prefs_step, brickyard:src/brickyard/userprefs.py#prefs_text]
class: interface
part: step
trigger: start
if:
  - no handoff
---
{setup}
