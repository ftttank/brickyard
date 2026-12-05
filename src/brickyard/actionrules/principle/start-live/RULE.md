---
order: 210
brief: "`done` only when it is live, else `wait`"
stale_if: `ab wait --on restart:/children/after:/user` is removed, `ab done --after-merge` is removed, or `ab done` refuses an item that is not live yet by itself
part: step
trigger: start
if:
  - no handoff
  - modify yes|none
---
`done` means live: the user can see it now (committed code too: the merge queue lands it; a step after the merge: `--after-merge "<step>"`). Else (it waits on a restart, a child, item or the user): `ab wait <id> --on <condition> --result "<final result>"`, the condition as the skill of that moment names it; the board closes it when nothing is pending. Work left after that? Add `--resume`, the next step in --result.
