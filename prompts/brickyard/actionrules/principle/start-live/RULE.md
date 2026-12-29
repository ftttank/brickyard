---
order: 210
brief: "`done` only when it is live, else `wait`"
stale_if: `ab wait --on restart:/children/after:/user` is removed, `ab done --after-merge` is removed, or `ab done` refuses an item that is not live yet by itself
watch: [brickyard:src/brickyard/board.py#Board.wait, brickyard:src/brickyard/board_waits.py#wait_gate, brickyard:src/brickyard/board.py#Board._after_merge, brickyard:src/brickyard/board.py#Board.settle, brickyard:src/brickyard/cli.py#dependency_waits]
class:
  - wish: `done` means the user can see it now
  - interface: the rest (`--after-merge`, `ab wait`, `--resume`)
part: step
trigger: start
if:
  - no handoff
  - modify yes|none|prompts
---
`done` means live: the user can see it now (committed code too: the merge queue lands it; a step after the merge: `--after-merge "<step>"`). Else `ab wait <id> --on <condition>` (a restart, a child, an item or the user, as the skill of that moment names it). A restart closes it (work left then? Add `--resume`); the others bring it back to a fresh instance. Its next step goes in `explain`.
