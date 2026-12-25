---
order: 75
brief: you hand in a card in a family with the Autoresearch playbook on: whether it starts one round
playbook: autoresearch
pointer: no
elsewhere: given by the hook only, and only in a family whose policy turns the Playbook `autoresearch` on
stale_if: the Playbook `autoresearch` is gone or renamed, `ab plan run` no longer posts a playbook's card (or no longer refuses a second open one), or the user changes when a round starts (R18868-2: an experiment card that gives a number or a conclusion and is the last of its batch)
watch: [brickyard:src/brickyard/actionrules/__init__.py#applies, brickyard:src/brickyard/plan.py#post_manual]
class:
  - interface: `ab plan run` and what it refuses
  - wish: when a round starts and when not (R18868-2), and that the card only starts it (R18868-3)
when: Before the worker's `ab done`, in a family whose policy turns the Playbook `autoresearch` on (runtime hook), so the last experiment card of a batch starts one round of it (R18868-2).
head: You are handing in a card in a family that runs Autoresearch. Before `ab done`
trigger:
  - PreToolUse Bash,PowerShell command (?:^|[\s/\\"'])ab(?:\s+--?[\w-]+(?:\s+(?:"[^"]*"|'[^']*'|[^\s"'-]\S*))?)*\s+done\s
---
This family runs the Playbook `autoresearch` (R18868): a project's progress, not a timer, starts a round of it. Judge whether this hand-in starts one; all three must hold:
1. This card ran an experiment or an analysis on the family's project (not a plan, a question, a tooling or prompt change, a review) and its result gives a number or a conclusion. A run that failed, is stuck or waits (`ab wait`) does not count.
2. It is the last of its batch: no other card posted with it for the same piece of work (the same parent, or the same plan card) is still open or claimed (`ab show <parent>` lists them). If one is, start nothing: the last one starts the round, and it covers the whole batch.
3. No round is open already (`ab plan run` then names the open card and posts nothing).
If they hold: right after `ab done` went through, run `ab plan run "{plan}" autoresearch --text "<this card's id>"` once (the round reads the named card first), then end your turn. Do nothing of the round yourself: its card reviews the project and proposes; a change of direction or a new experiment waits for the user's approval there.
