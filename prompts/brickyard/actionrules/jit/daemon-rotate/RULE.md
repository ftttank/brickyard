---
order: 320
brief: the daemon tells a worker to hand off (rotation)
stale_if: rolling replace (rotation at a context threshold) is removed from the daemon
watch: [brickyard:src/brickyard/daemon/briefs.py#rotate_text, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.rotations, brickyard:src/brickyard/handoff.py]
class: interface
when: The daemon's message to a worker between turns, with no background command of its own still running, once it is due for rotation (its context passed the threshold, or the reason the message names); sent again, up to the policy's `rotate_attempts`, while the worker has not written its hand-off.
trigger: daemon rotate
---
[brickyard daemon] Your context is due for rotation ({why}). Rotate now (rolling replace): finish the atomic step you are on and start nothing new.
1. {flush}
2. Write the hand-off; it releases your claims for the successor: `{handoff} write{if plan} --plan-dir "{plan}"{end} --doing "<what you were in the middle of>" --next "<the single next step>" --thread "<open thread>"` (one --thread per open thread). Your successor reads only the hand-off and the cards you held (their fields and "Thread so far"), not progress.md: put in a --thread whatever it must know that no card says (e.g. "the user has not confirmed the fix of R12; do not treat it as fixed").
3. End your turn. The daemon starts your successor once the hand-off exists. Do not start any session yourself.
