---
order: 60
brief: you post parts of a task
stale_if: `ab post` sets the parent itself, or done items stop showing parts posted without --parent or one after another where siblings would do (R1987, R2642)
watch: [brickyard:src/brickyard/cli.py#split_hint, brickyard:src/brickyard/board_overlap.py, brickyard:src/brickyard/cli.py#dependency_waits]
class:
  - habit: independent parts go out together as siblings
  - interface: the rest (`--parent`, `--after`, `--touches`, what to wait on)
when: Printed by `ab post` right after a worker posts a task, the one line that fits it. The first part of a task (`--parent`): the rules in full. A later part: one line. A task without `--parent` from a worker that holds an item: a reminder; a plan card split off an authorized one, where that is right: how to wait for it.
trigger:
  - ab-post part
---
{if first-part}{new-id} is a part of {parent-id}. Independent parts go out together as siblings (R2642), `--after <part id>` only when one reads another's output. Name the files each part changes with `--touches <path,…>`: the board merges parts that change the same file into one card (R13176); cards of different plans it only puts one after the other (R16676). Every item you post for a task (a follow-up, a fix for another workload, the steps of a plan you laid out) takes `--parent <id>` (R1987). When all parts are out: `ab wait <id> --on children` on the item you hold, then end your turn (R913); it comes back when they are done, for the final answer to the user (R601).{end}
{if later-part}{new-id} is part {part-n} of {parent-id}. When all parts are out: `ab wait {parent-id} --on children`, then end your turn.{end}
{if own-plan}{new-id} is a plan of its own, split from {held}: no --parent is right, it goes live separately (R16623). When all the plan cards are out: `ab wait {held} --on after:<plan card>,after:<plan card>` with every one, then end your turn.{end}
{if no-parent}{new-id} has no --parent, and you hold {held}: if it comes from that item (a part of it, a follow-up, a fix for another workload), cancel it and post it again with `--parent <id>` (R1987).{end}
