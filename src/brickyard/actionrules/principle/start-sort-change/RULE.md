---
order: 191
brief: an item the user authorized (modify yes) to do; an item with no modify line counts the same (R8894)
stale_if: items stop carrying the modify field (R3556), or done items stop showing technical choices sent to the user (R1446)
watch: [brickyard:src/brickyard/daemon/briefs.py#needs_user_text, brickyard:src/brickyard/daemon/briefs.py#_both, brickyard:src/brickyard/board_base.py#may_modify]
class: wish
part: step
trigger: start
if:
  - no handoff
  - modify yes|none
---
Your item's `modify:` line is `yes` (no line: the same, R8894): you may change what this family maintains. Only these go to the user first (R1446): {needs-user}: post the options to the user. Everything else: do it.
