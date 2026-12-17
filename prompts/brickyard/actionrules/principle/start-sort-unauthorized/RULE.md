---
order: 189
brief: an item that is not authorized to change what the family maintains
stale_if: items stop carrying the modify field (R3556), or done items show unauthorized items that changed code, or users typing an authorization instead of ticking Allow changes, or a to-do without a cause is no longer refused (result_schema.validate), or done unauthorized items again propose changes in `explain` with no checklist (R17266)
watch: [brickyard:src/brickyard/modifyguard.py#refusal, brickyard:src/brickyard/board_base.py#may_modify, brickyard:src/brickyard/result_schema.py#validate, brickyard:src/brickyard/actionrules/__init__.py#main]
class:
  - wish: change nothing the user has not authorized; a change is proposed only as a checklist with its root cause; what still goes to the user first
  - interface: the rest (how to hand in an answer, how the user authorizes a change)
part: step
trigger: start
if:
  - modify no
---
Your item's `modify:` line is `no`: the user has not authorized changing what this family maintains, and you have no worktree: change no code, process files, family skills; read the repo where it is. You may answer, use the project to produce results, and write its data folders and knowledge/. A question: answer it in `explain`, `ab done <id>`. A change is needed: first find its root cause as `ab rules root-cause` says (no hook shows it here, R12642), then propose it only as a `checklist` (form: `ab rules checklist`; a to-do without its `cause` is refused), its acceptance the user's ask, never in `explain` or a question card (R17955), then `ab done <id>`. The user has it made by Quoting your result with Allow changes ticked. These still go to the user first (R1446): {needs-user}.
