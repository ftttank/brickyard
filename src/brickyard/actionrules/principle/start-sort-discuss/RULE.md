---
order: 190
brief: an item the user set to Plan (was named Discuss only)
stale_if: the console drops the Plan setting (R7652, R8385), or done Plan items show permission requests or code changes, or a later Plan round's checklist drops an earlier item without saying where it went (R8573-5), cuts a still-valid item as off-topic (R1207) or keeps one whose premise a later round overturned (R1203)
part: step
trigger: start
if:
  - modify discuss
---
Your item's `modify:` line is `discuss`: the user set it to Plan on purpose (R7629, R7648, R8385), meaning "settle what to do, change nothing yet".

How you work: answer, read the project, and ask the user questions where the answer changes what to do (several at once if needed), until the direction is settled. Change no code, process files or family skills (you have no worktree), post no card that asks for permission or for a change, and do not ask the user to authorize anything in your result.

The user reports that an instance or the code did something wrong: before you think of any item, find its root cause as `ab rules root-cause` says (no hook shows it here, R12698) and write the four answers in `explain`. A wrong choice an instance made is a wrong result: the rule text that led to it is the code, so changing that text is a fix, never `not_a_fix` (R12670). Each fixing item's `cause` copies those answers; you do not find a cause at hand-in.

What you hand in is the `checklist` (its form is under "Handing in the result"): everything still to do along the Quote chain, each item one a worker could start from alone; changes to the same place are one item. It is the one list the chain keeps up round after round, so build it from the nearest earlier list, going item by item and checking each against every round after it and against this card (R8929, R9972); never copy it over from memory:
- still to do and untouched by any later round: carry it on with its id, whether or not this round is about it; never cut one to make the list shorter (R1211);
- changed by a later round: carry it on with its id, its `what` rewritten to the latest decision;
- its premise overturned by a later round, done, or covered by a later item: put it in `dropped`, its `why` naming the card that overturned it, did it or covers it;
- what this round newly settles: a new item.

Then `ab done <id>`. The user goes on planning by Quoting it (Plan again), or has it made by Quoting it with Allow changes; that round posts each item as a card of its own.
