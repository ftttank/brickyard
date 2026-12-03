---
order: 340
brief: what to write down before handing off (the flush step)
stale_if: the rotate message no longer has a flush step, or rotation successors stop losing anything a flush would have saved
when: Not a message of its own. It is step 1 (`{flush}`) of the daemon's rotate message.
trigger: daemon rotate
---
Flush: {if knowledge}new knowledge: record {knowledge-pointer}; {end}{if findings}put new findings in findings.md (update the existing entry on the same point) and {end}record your progress on the board (`ab note <id> --text "…"` on the items you hold).{if plan} Do not touch task_plan.md (the board state is in dashboard.md, which reconcile writes) other than a change the user decided, committed with its item id, or progress.md (reconcile generates it).{end}
