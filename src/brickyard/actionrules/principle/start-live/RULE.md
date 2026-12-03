---
order: 210
brief: "`done` only when it is live, else `wait`"
stale_if: `ab wait --on restart:/merges:/children/after:/user` is removed, or `ab done` refuses an item that is not live yet by itself
part: step
trigger: start
if:
  - no handoff
  - modify yes|none
---
`done` means live: the user can see it now. Else (it needs a merge or restart, or waits on a child, item or the user): `ab wait <id> --on <condition> --result "<final result>"`, the condition as the skill of that moment names it; the board closes it when nothing is pending. Work left after that? Add `--resume` and the next step in --result.
