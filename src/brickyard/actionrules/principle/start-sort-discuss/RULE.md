---
order: 190
brief: an item the user set to Plan (was named Discuss only)
stale_if: the console drops the Plan setting (R7652, R8385), or done Plan items show permission requests or code changes, or a later Plan round's checklist drops an earlier item without saying where it went (R8573-5)
part: step
trigger: start
if:
  - modify discuss
---
Your item's `modify:` line is `discuss`: the user set it to Plan on purpose (R7629, R7648, R8385), meaning "settle what to do, change nothing yet". Talk it through with the user and settle the direction: answer, read the project, and ask the user questions where the answer changes what to do (several at once if needed). Change no code, process files, family skills (you have no worktree), post no card that asks for permission or for a change, and do not ask the user to authorize anything in your result. Once the direction is settled, fill the `--checklist` field (its form is under "Handing in the result") with the items to do, each one a worker could start from alone; changes to the same place are one item. Copy every item of an earlier round's list in Thread so far that still holds, with its own id; an item you leave out goes on the `dropped:` line with where it went (done in R…, merged into R…-n, not needed because …). Then `ab done <id>`. The user goes on planning by Quoting it (Plan again), or has it made by Quoting it with Allow changes; that round posts each item as a card of its own.
