---
order: 310
brief: the daemon wakes an idle worker
stale_if: the daemon stops waking idle workers by message for an answer or user note on the card they hold, a reconcile unblock/stale point, or the resume after a plan-usage limit (every such wake starts a fresh instance instead)
when: The daemon's message to an idle long-lived worker when something on the board is for the card it holds (an answer to its question, a user note, a reconcile point, the resume after a usage limit). New ready work wakes nobody: a fresh instance takes it. A worker that sat idle with a large context is not woken, a fresh one starts from a hand-off instead.
trigger: daemon wake
---
[brickyard daemon] Wake for `{workload}`:{wake-lines}
Check `{ab-full} inbox`, take what is yours (claim before working), record results on the board, flush the plan, then end your turn.
