---
order: 400
brief: Reflect: review the records, propose what to delete, merge, then add (needs your approval)
button: Reflect
default: on
stale_if: no Reflect card in the last 5 brought a candidate the user approved (R783)
watch: [brickyard:src/brickyard/plan.py#manual_body, brickyard:src/brickyard/plan.py#post_manual, brickyard:src/brickyard/actionrules/__init__.py#rules_of]
class:
  - wish: the order delete, merge, add; at most 3 additions; evidence and scope; every candidate needs the user's approval
  - interface: the rest (what to read, where a skill lives, the cards to post)
when: The body of the card the Reflect button (or `ab plan run <plan> reflect`) posts to the family's workload; the list of the skills' `stale_if:` lines and the family's `ab-reflect card` skills are put in where it says.
trigger:
  - button
---
Reflection asked for by the user (the console's Reflect button / `ab plan run {plan} reflect`, R783) for the plan `{plan}`. Goal: a review of this project from its records, in this order (R6889): first what to delete, then what to merge, and only last what to add. Delete and merge candidates have no cap; additions are at most 3. Every candidate carries its evidence (item ids, knowledge entries, commit hashes) and names its scope: all families, or only this one. A lesson seen only in this family is this family's own unless its evidence shows other families hit it too.

Read: every entry directly under `{khome}/knowledge/` (or findings.md), the existing skills (each `{skills-src}/*/*/RULE.md` and `{family-skills}/*/*/RULE.md`: its `brief`/`when` lines and body; cite them by topic, do not copy them out), and the recent done items (`ab list --state done`).

Step 1, delete. Each skill says in its `stale_if:` line when it stops holding. For every skill listed below, check that line against knowledge/, the code and the recent done items: does it hold now (the feature it describes is gone or changed, a tool now refuses the mistake, the mistake it guards against stopped happening), or does nothing in knowledge/ or the items support the skill any more? Each such skill is a "delete" or "rewrite" candidate (a `stale_if:` too vague to check: propose a sharper one); say "no skill is stale" when none is. The skills and their `stale_if:`:
{stale-list}
{reflect-extra}

Step 2, merge. (a) In this family's own project, architecture signals in its code: the same file changed again in several bug-fix items, a fix that had to be fixed again, a few places that always change together, a stop-gap written down in knowledge/. Each is a refactor candidate naming the files and what becomes one. (b) A step that is mechanically the same every time becomes a script or code. (c) Two sentences about the same thing, in one skill or two or in knowledge/, whether they say it alike or the opposite (one forbids what the other asks for): "merge" into one sentence; a skill vague, too long, or contradicted by what actually happened: "shorten" (by topic). A signal in (a) or (b) seen fewer than two times is not proposed.

Step 3, add, only for what steps 1 and 2 leave: a lesson that shows up in at least two places (the same kind of mistake, rework, wrong guess or friction) and that no existing skill, reworded or merged, covers. At most 3, each naming the moment a tool can see and what happens there. A new rule is a Just-in-time skill given to an instance at that moment (a tool call such as a file edit, commit or background process, or an `ab post` / `ab done` / `ab wait`: the skill printed then, or a check that refuses until X is present); a rule read once at the start is forgotten by the time it applies (R1873), so a judgment no tool can see the moment of is not made a rule, and only a rule every item needs goes in the start brief, as a principle skill (`principle/start-*`). A skill is a `<kind>/<topic>/RULE.md` (kind `jit`, `principle` or `playbooks`); where it lives is its scope (R3438): one for every family is a product change, in the brickyard repo (`prompts/brickyard/actionrules/<kind>/<topic>/RULE.md`); one for this family only lives in this plan folder, `{family-skills}/<kind>/<topic>/RULE.md`, committed with the plan repo and never in the brickyard repo.

Every candidate needs the user's approval: ask with one `ab post --to user --kind request` per candidate (R5170; candidates that would change the same place go on one card together, R4770), its body the candidate with its evidence, its options approve / do not approve (never a bundle of candidates, R5106); then `ab wait <this id> --on after:<q1>,<q2>,...` on all of them (one: `--on after:<q1>`). A typed reply approves what it says it approves, no more; a doubt or question in it is answered on that card only; the others stand. Only then: post each approved candidate as one child item (`ab post --to {family} --parent <this id>`; a change to a skill for every family is a product change: post it to the board of the family that maintains brickyard) naming what goes, what becomes one, or the moment and the check or rule text, with the evidence, and wait on children. If nothing is stale or unproven, nothing repeats and nothing recurs, change nothing, ask nothing, and say so in the result.
