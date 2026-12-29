---
order: 10
brief: before editing task_plan.md or progress.md
stale_if: task_plan.md stops needing a user decision to change (its commit check is removed), or workers may write progress.md and dashboard.md themselves
watch: [brickyard:src/brickyard/control/spechook.py#check, brickyard:src/brickyard/control/planupkeep.py#log_progress, brickyard:src/brickyard/control/dashboard.py#render, brickyard:adapters/claude_code/action_rules_hook.py#plan_file]
class:
  - wish: task_plan.md changes only on a user decision
  - interface: the rest (the commit, the files the program writes)
when: After the worker's first edit of task_plan.md or progress.md (runtime hook); also in the refusal when it tries to overwrite one of them.
head: You just changed a plan file. Check that edit against this and undo what does not fit
trigger:
  - PostToolUse Edit,Write,MultiEdit path plan-file
---
task_plan.md changes only on a user decision, committed with that card's id (`git -C {plan} commit -m "R<id>: <what>" -- task_plan.md`); progress.md and dashboard.md are written only by the program (reconcile), so do not write them: progress goes on the board (`ab note <id> --text "…"`, the result's `explain`).
