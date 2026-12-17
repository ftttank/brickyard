---
order: 310
brief: the daemon wakes an idle worker
stale_if: the daemon stops waking idle workers by message for an answer or user note on the card they hold, or the resume after a plan-usage limit (every such wake starts a fresh instance instead)
watch: [brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.deliver, brickyard:src/brickyard/daemon/briefs.py#wake_text, brickyard:src/brickyard/daemon/core_wakes.py#WakeSteps.wakes, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.limit_resumes, brickyard:src/brickyard/daemon]
class: interface
when: The daemon's message to an idle worker when something on the board is for the card it holds (an answer to its question, a user note, the resume after a usage limit), however long it sat idle. New ready work wakes nobody: a fresh instance takes it; a note for a card no live worker holds wakes nobody either.
trigger: daemon wake
---
[brickyard daemon] New for {held}:{wake-lines}
Go on with that card (it is still claimed for you): when it is finished, `ab done` or `ab wait` it as usual, then end your turn.
