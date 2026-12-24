---
order: 420
brief: "自动科研 / Autoresearch: how far this family's project is, whether it is on the right track (by an audit), what to do next (at most 3 to-dos; they run only once you approve); wrong code it finds it fixes itself"
button: 自动科研
default: off
input: Optional, may stay empty: the card(s) whose result started it (their ids), or what to look at most.
stale_if: no family has turned it on (policy manual_skills) for 90 days, or the user changes how a proposal is approved (Quote it with Allow changes, R18868), or expert's audit loses `--no-screen` or makes another paid call (R19422)
watch: [brickyard:src/brickyard/plan.py#post_manual, brickyard:src/brickyard/thread_context.py#carried_list, brickyard:src/brickyard/thread_context.py#too_many_todos]
class:
  - wish: every result has three parts (progress, track, next step), also with nothing typed and no paper draft (R19412, R19443); the track is judged from an audit, and the result names which one and what it found (R19422); wrong code of the family's own project is fixed by the card itself (R19082); changing the direction or starting experiments waits for the user's approval; at most 3 to-dos a round; no extra spending; started by progress (a button press, or an instance after a card that gave a number or conclusion), never on a timer or a system scheduled task; an unapproved proposal is added to, not posted again
  - habit: a serious audit finding is checked at its source before it is repeated
  - interface: the rest (what to read, when an audit is reused, how the proposal is handed in, how to find the pending one)
when: The body of the card the 自动科研 button (or `ab plan run <plan> autoresearch`) posts to the family's workload; off by default, a family turns it on in its policy (`manual_skills`, R18868).
trigger:
  - button
---
Autoresearch (自动科研) for the plan `{plan}`, started by the console's button or by an instance after its card gave a number or a conclusion (`ab plan run {plan} autoresearch --text "<card ids>"`, R18868). It is never started on a timer and never registers a system scheduled task. It answers three questions about this family's own project: how far it is, whether it is on the right track, what to do next. A new direction, a new experiment and extra spending only go into the proposal and wait for the user's approval; wrong code it finds it fixes itself (step 4). Spend nothing beyond what the family already uses (no paid API, GPU or cloud call): leave out the paid step alone, not the work around it, and say so. No text at the end of this card means the whole project; never ask the user what to look at. Answer in the language of the family's knowledge.

Step 1, find the pending proposal. List this family's earlier autoresearch cards (`ab list --state done`, their type `manual:autoresearch`). The latest one that handed in a checklist with to-dos is still pending when no later card Quotes it with Allow changes (its to-dos were not posted as cards) and the user did not decline it in a reply. Note its id; there is at most one.

Step 2, the audit (R19422): the track is judged from an audit of the project, not from the cards alone.
- Reuse the last one when nothing changed: the newest folder in `{plan}/_runtime/audit/` that has a `report.md` and covers the whole project, if the main branch has no commit after the one it read (`sources.repo.commit` in its `snapshot/manifest.json`) and the user has not changed the Goal or direction since.
- Else run a new one now, as steps 1 and 2 of the Playbook `audit` say (`{skills-src}/playbooks/audit/RULE.md`: the workspace, the later runs, the exit codes), with `--no-screen` on every run, the later ones too: it leaves out the one paid call. First run: `python D:/expert/review/run.py audit <workspace> --project <repository> --plan {plan} --title <name> --no-screen`; later: `python D:/expert/review/run.py audit <workspace> --no-screen`. Several repositories and the Goal does not say which: take the one the latest cards worked on and say so, instead of asking.
- It needs no paper draft: it takes the claims from whatever is written. With only an idea and a plan, it mainly shows whether others have done it; with results, also whether the conclusions hold and code and notes agree; with a draft, also whether its statements and numbers match the results.
- It cannot run or finish (nothing written down yet, no repository, a check that keeps failing, the search budget used up): go on without it, and write in the track part what is missing and what therefore cannot be judged.

Step 3, the checkup. Read the Goal and direction in `{plan}/task_plan.md` (where the user set a later goal on a card, that one holds), `{khome}/knowledge/`, and the cards done since the last autoresearch card (all of them when there is none), first those named in the text at the end of this card. Find what the new results answer and leave open, what failed or got stuck (state it, do not propose to rerun it blindly), and what the audit does not judge: how far the goal still is, whether the recent work moves it forward or is lost in details, whether the time is enough. The plan's direction may name extra steps for this playbook (a line naming 自动科研 or autoresearch, e.g. "also run playbook X every N weeks"): do them as it says, as long as they spend nothing extra, and use their results here.
The audit has one AI judge and has been wrong before: read the source of a serious finding yourself before you repeat it or call the project off track; one that does not hold, say so.

Step 4, fix wrong code. Code of this family's own project that the audit or the checkup shows to be wrong, and that you confirmed in the source: fix it in this card, with a test, in your worktree; it goes through the usual merge (R19082). Name in the track part each written result the error may have changed; one that the fixed code recomputes from data already there, correct where it is written, with the old number and the new one in your result. Not a fix, so a to-do: a change of method or direction, and running an experiment again.

Step 5, the proposal. At most 3 to-dos in all (the user's limit, R18868-3; `ab done` refuses a checklist with more), each a card the user would let run: what it does, why the audit or the checkup calls for it, what it changes (`files`) and what it costs (none extra). Off track: the first one brings it back.
- No pending proposal: hand this card in with them as its `checklist` (kind `todo`, ids `<this id>-1` …, each with `files`; a change of direction is a to-do too). The user approves by Quoting this card with Allow changes; the board then posts the to-dos as cards.
- A pending proposal: post no new proposal. Add to it with `ab note <pending id> --text "<what this round adds: new findings, a to-do it would change or replace, with the card ids>"`, one note per finding, the total still at most 3 to-dos; hand this card in without a checklist.
- Nothing new to propose: post nothing and add nothing.
Do not Quote the proposal or post its to-dos as cards yourself.

Hand in: the conclusion says in one line how far it is, whether it is on track, and what waits for approval (on which card). `explain` always has these three parts, in this order, each under its own heading, also when a proposal is pending, nothing is new or the audit could not run:
1. Progress: against the goal, what is done and what is still missing.
2. Track: first one verdict (on track / partly off / off track / cannot be judged yet), then why: which audit it rests on (its date, new this round or reused, the report's path in a code block) and what it found, the most serious first; then what you judged yourself (step 3); what cannot be judged and which material is missing; the code you fixed.
3. Next step: the at most 3 to-dos that hold now, written out in full here even when they stand on the pending card, and which card the user Quotes to start them; none: say so and why.
