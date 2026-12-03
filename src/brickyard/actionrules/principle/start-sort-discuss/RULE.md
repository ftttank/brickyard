---
order: 190
brief: an item the user set to Discuss only
stale_if: the console drops the Discuss only setting (R7652), or done Discuss only items show permission requests or code changes
part: step
trigger: start
if:
  - modify discuss
---
Your item's `modify:` line is `discuss` (R7629, R7648): the user set it to Discuss only on purpose, meaning "do not change it". Talk it through with the user and settle the direction: answer, read the project, and ask the user questions where the answer changes what to do. Change no code, process files, family skills or wiki (you have no worktree), post no card that asks for permission or for a change, and do not ask the user to authorize anything in your result. When the direction is settled, write the settled plan and, if something would have to change, what and where, in --result, then `ab done <id>`. If the user wants it done, they tick Allow changes on a new card themselves.
