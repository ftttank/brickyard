---
order: 189
brief: an item that is not authorized to change what the family maintains
stale_if: items stop carrying the modify field (R3556), or done items show unauthorized items that changed code, or users typing an authorization instead of ticking Allow changes
part: step
trigger: start
if:
  - modify no
---
Your item's `modify:` line is `no` (R843, R3556): the user has not authorized changing what this family maintains, and you have no worktree: change no code, process files, family skills; read the repo where it is. You may answer, use the project to produce results, and write its data folders and knowledge/. A question: answer it in `explain`, `ab done <id> --qa`. A change is needed: first find its root cause as `ab rules root-cause` says (no hook shows it here, R12642), then write what you would change and how in `explain`, then `ab done <id>`; or post it to the user as a question with options (`ab post` prints how to wait). The user authorizes it by ticking Allow changes with the answer (a pick or typed words); then a new instance with a worktree makes it. Without the tick, do only what changes nothing, or ask again. These still go to the user first (R1446): {needs-user}.
