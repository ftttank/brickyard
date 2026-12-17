---
order: 355
brief: a Write over an existing plan file is refused
stale_if: the plan write guard hook is removed, or plan files stop being edited by several instances at once (R1168, R1023)
watch: [brickyard:adapters/claude_code/plan_write_guard.py#guarded]
class: interface
when: The reason the runtime's plan write guard gives when it refuses a Write that would overwrite an existing plan file (task_plan.md, findings.md, progress.md, an entry under knowledge/). For task_plan.md and progress.md the skill `plan` follows it. A runtime without that hook never refuses the Write.
trigger: hook plan-guard
---
[brickyard plan guard] {file} already exists: Write would replace the whole file from your copy and silently drop changes other instances made since you read it. Change it with Edit instead (Edit fails loudly when its target text changed).{if plan-rules} {plan-rules}{end}
