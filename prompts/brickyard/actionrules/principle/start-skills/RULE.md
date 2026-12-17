---
order: 230
brief: the Just-in-time skills a runtime without the hook could miss, by name
stale_if: every runtime installs the hooks, so no skill can be missed (R1853)
watch: [brickyard:src/brickyard/actionrules/__init__.py#pointer, brickyard:adapters/claude_code/action_rules_hook.py#decide]
class: interface
part: step
trigger: start
if: no hooks
---
Just-in-time skills for these moments are shown when you get there; where nothing showed them, `ab rules <topic>` prints them: {skills}.
