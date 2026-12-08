---
order: 45
brief: you hand in a Plan card's checklist
stale_if: the user no longer has to say "no patches / fix it at the source" about a Plan card's checklist (R11095, R11155, R11388 did, after R9975 put the rule in `commit`), or `ab done` / `ab wait` stop holding a Plan card's checklist back once (cli.py _done_gate), or the `No patches` sentence leaves the skill `commit` (its value `{no-patches}` comes from there)
elsewhere: not in the start brief: `ab done` / `ab wait` print it once, refusing that call
when: Printed by `ab done` / `ab wait` the first time a worker hands in a Plan card's (`modify: discuss`) result with a non-empty checklist. That call is refused once; the same call sent again goes through.
trigger:
  - ab-done checklist
---
not handed in yet, once (R11635): {item-id} is a Plan card and the checklist you hand in is what the next worker builds; a patch is usually decided here, not at the commit (the user still had to say it in R11095, R11155, R11388).
{no-patches}
Go through the checklist item by item: does it change the source, or add a special case, wrapper, retry, fallback or one more check downstream? If the latter, rewrite that item as the change at the source, or say in explain why the source cannot be changed. Then send the same command again: it goes through this time.
