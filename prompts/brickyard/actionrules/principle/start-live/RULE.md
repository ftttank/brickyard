---
order: 210
brief: "`done` only when it is live, else `wait`"
stale_if: `ab wait --on restart:/children/after:/user` is removed, `ab done --after-merge` is removed, or `ab done` refuses an item that is not live yet by itself
watch: [brickyard:src/brickyard/board.py#Board.wait, brickyard:src/brickyard/board_waits.py#wait_gate, brickyard:src/brickyard/board.py#Board._after_merge]
class:
  - wish: `done` means the user can see it now
  - interface: the rest (`--after-merge`, `ab wait`, `--resume`)
part: step
trigger: start
if:
  - no handoff
  - modify yes|none|prompts
---
`done` means live: the user can see it now (committed code too: the merge queue lands it; a step after the merge: `--after-merge "<step>"`). Else (it waits on a restart, a child, item or the user): `ab wait <id> --on <condition>`, the condition as the skill of that moment names it; the board closes it when nothing is pending. Work left after that? Add `--resume`, the next step in `explain`.
