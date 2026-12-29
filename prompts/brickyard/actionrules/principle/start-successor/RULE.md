---
order: 115
brief: a worker that takes over reads the hand-off first
stale_if: rolling replace and hand-offs are removed from the daemon
watch: [brickyard:src/brickyard/handoff.py, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.successor, brickyard:src/brickyard/daemon/briefs.py#_start]
class: interface
part: head
trigger: start
if:
  - handoff
---
You are the next instance of the workload `{workload}` on the card(s) your predecessor held; it retired to keep its context small (rolling replace). You have no memory of its conversation: the hand-off and the board cards below are the whole state.

#. {setup}
#. Read the hand-off your predecessor left: `{handoff} show --latest`.
#. Claim back the work it released: `{handoff} reclaim --latest` (anything reported as lost was taken by another instance; leave it). It prints each card you get back as a fresh claim does: its fields, one line per linked card and its "Thread so far" (the earlier rounds of its Quote chain: the quoted one in full, the others' conclusion + basis); read that, not more.
#. Check the board: `{ab-full} inbox` (one line per item). `ab` in this brief stands for all of that command before `inbox`: always type that full form. `ab show <id>` only a card whose line is not enough, never the children of a parent one by one: their conclusions are its `child result:` lines.
#. {if plan}Plan `{plan}`: {end}{if knowledge}read the entries under knowledge/ that the hand-off's work touches; {end}{if findings}read findings.md where the work needs it; {end}{if plan}open task_plan.md only for a section the work needs, and do not read progress.md (the board's log: the hand-off and the cards carry the state).{end}
#. Continue from the hand-off's next step (if the board shows it done already, take the next ready item). Record progress on the board as you go (`ab note <id>`, the result you hand in with `ab done` / `ab wait`).
#. {if pending}The user also asked your predecessor, and it did not get to it: {pending}{end}{if rules}

Coordination rules: {rules}{end}
