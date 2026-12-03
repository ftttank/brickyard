---
order: 170
brief: split an item that is big or has parts that stand alone
stale_if: done items stop showing one worker doing parts in a row that others could have started (R913), or the daemon splits items by itself
part: step
trigger: start
if:
  - no handoff
---
More than one turn of work (over ~1h), or parts another worker could start now (another question or code area)? Post the other parts as cards (`ab post --to {workload} --parent <id> --title … --body …`; its output says how to go on) first and do yours as they run (R913). A step that needs what you just read and fits this turn is not a part: do it (R2235).
