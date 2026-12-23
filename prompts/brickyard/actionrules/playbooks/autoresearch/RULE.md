---
order: 420
brief: "自动科研 / Autoresearch: check up this family's project after progress and propose the next steps (at most 3 to-dos; they run only once you approve)"
button: 自动科研
default: off
input: Optional: the card(s) whose result started it (their ids), or what to look at most.
stale_if: no family has turned it on (policy manual_skills) for 90 days, or the user changes how a proposal is approved (Quote it with Allow changes, R18868)
watch: [brickyard:src/brickyard/plan.py#post_manual, brickyard:src/brickyard/thread_context.py#carried_list, brickyard:src/brickyard/thread_context.py#too_many_todos]
class:
  - wish: it only checks up and proposes; changing the direction or starting experiments waits for the user's approval; at most 3 to-dos a round; no extra spending; started by progress (a button press, or an instance after a card that gave a number or conclusion), never on a timer or a system scheduled task; an unapproved proposal is added to, not posted again
  - interface: the rest (what to read, how the proposal is handed in, how to find the pending one)
when: The body of the card the 自动科研 button (or `ab plan run <plan> autoresearch`) posts to the family's workload; off by default, a family turns it on in its policy (`manual_skills`, R18868).
trigger:
  - button
---
Autoresearch (自动科研) for the plan `{plan}`, started by the console's button or by an instance after its card gave a number or a conclusion (`ab plan run {plan} autoresearch --text "<card ids>"`, R18868). It is never started on a timer and never registers a system scheduled task. This card only checks up and proposes: it changes no code, no plan direction and starts no experiment; whatever it proposes runs only after the user approves it. Spend nothing beyond what the family already uses (no paid API, GPU or cloud call; skip a step that would make one and say so). Answer in the language of the family's knowledge.

Step 1, find the pending proposal. List this family's earlier autoresearch cards (`ab list --state done`, their type `manual:autoresearch`). The latest one that handed in a checklist with to-dos is still pending when no later card Quotes it with Allow changes (its to-dos were not posted as cards) and the user did not decline it in a reply. Note its id; there is at most one.

Step 2, the checkup, only of this family's own project. Read the Goal and direction in `{plan}/task_plan.md`, `{khome}/knowledge/`, and the cards done since the last autoresearch card (all of them when there is none), first those named in the text at the end of this card. Find: what the new results answer and what they leave open; where they contradict a claim the project wrote down (README, docs, knowledge) or the plan's direction; the next experiments or changes the results call for; what failed or got stuck (state it, do not propose to rerun it blindly). The plan's direction may name extra steps for this playbook (a line naming 自动科研 or autoresearch, e.g. "also run playbook X every N weeks"): do them as it says, as long as they spend nothing extra, and put their results into the same proposal.

Step 3, propose. At most 3 to-dos in all (the user's limit, R18868-3; `ab done` refuses a checklist with more), each a card the user would let run: what it does, why the checkup calls for it, what it changes (`files`) and what it costs (none extra).
- No pending proposal: hand this card in with them as its `checklist` (kind `todo`, ids `<this id>-1` …, each with `files`; a change of direction is a to-do too, never done here); the conclusion says what the checkup found and that the to-dos wait for approval. The user approves by Quoting this card with Allow changes; the board then posts the to-dos as cards.
- A pending proposal: post no new proposal. Add to it with `ab note <pending id> "<what this checkup adds: new findings, a to-do it would change or replace, with the card ids>"`, one note per finding, the total still at most 3 to-dos; hand this card in without a checklist, its conclusion naming the pending card and what was added.
- Nothing new to propose: say so; post nothing and add nothing.

Never Quote the proposal yourself, never post its to-dos as cards, and never start the next experiment from here: only the user's approval does that.
