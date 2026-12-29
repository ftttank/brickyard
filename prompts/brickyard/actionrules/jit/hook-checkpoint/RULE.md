---
order: 350
brief: a checkpoint midway through one task: its context passed the token limit
stale_if: the checkpoint hook (handoff_hook.py checkpoint_text) or the per-task token limit is removed, a long context stops costing more than a fresh instance (R299), or workers stop splitting or handing off after it (R4440)
watch: [brickyard:adapters/claude_code/handoff_hook.py#checkpoint_text, brickyard:src/brickyard/handoff.py]
class:
  - habit: when to split, carry on or hand off
  - interface: the limit, and the commands that post a part and write the hand-off
when: Put after a tool call's result by the runtime's checkpoint hook, in the middle of a turn, once when the context passes the token limit the daemon set for one task (policy `rotate_at_tokens`, 150k); said again only after the context fell back under it (compacted) and passed it once more (R4513). A runtime without that hook never gives it (the daemon's rotate message between turns still does).
trigger: hook checkpoint
---
[brickyard] Checkpoint (R4440), said once: your context is at {context-k}k tokens, past the {limit-k}k limit for one task (R299: a fresh instance is cheaper than carrying a large context). Look at what is left, then go on:
1. Parts another worker could start now (another question, another code area)? Post each with `ab post --parent <your item> …` and keep only your part.
2. Your own part: if it still needs what you have read, or it is a few steps from done, carry on and finish it (a hand-off would make the successor read the same files again). If what you read is used up and much is left: finish the step you are on, commit in your worktree, record your progress on the board (`ab note <id> --text "…"`) and any new knowledge, write the hand-off with what you found and its file:line so the successor need not read it again (`{handoff} --doing "…" --next "…" --thread "…"`; it releases your claims) and end your turn; the daemon starts a fresh successor.
