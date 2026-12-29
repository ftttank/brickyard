The words core_handover.py gives an instance: what a successor reads in the hand-off the daemon writes, and why an
instance is told to rotate. How this file is written: prompttext.py.

@@ rotate.over-threshold
class: interface
watch: [#HandoverSteps.over_threshold, brickyard:src/brickyard/daemon/briefs.py#rotate_text]

context {used}k tokens >= {limit}k

@@ rotate.large
class: interface
watch: [#HandoverSteps.rotations, brickyard:src/brickyard/daemon/briefs.py#rotate_text]

its context is large

@@ granted.line
class:
  - wish: make the change {id} asks for or proposed
  - interface: the rest
watch: [#HandoverSteps.granted_line, #HandoverSteps.deliver, #HandoverSteps.authorizations, #HandoverSteps.hand_on, brickyard:src/brickyard/daemon/core_starts.py#StartSteps.regranted]

the user authorized {{id}} (`modify: yes`): you have a worktree, your predecessor had none and changed nothing; make the change {{id}} asks for or proposed

@@ granted.why
class: interface
watch: [#HandoverSteps.deliver, #HandoverSteps.authorizations, #HandoverSteps.hand_on]

{id} was authorized to modify and the instance that held it has no worktree

@@ granted.not-woken
class: interface
watch: [#HandoverSteps.deliver, #HandoverSteps.hand_on]

its item was authorized after it started without a worktree, so it was not woken

@@ granted.note
class: interface
watch: [#HandoverSteps.authorizations, #HandoverSteps.hand_on]

its item was authorized after it started without a worktree

@@ hand-on.doing
class: interface
watch: [#HandoverSteps.hand_on]

(written by the daemon: {note})

@@ hand-on.next
class: interface
watch: [#HandoverSteps.hand_on, brickyard:src/brickyard/handoff.py#reclaim, brickyard:src/brickyard/handoff.py#format_handoff]

{if held}continue the card(s) `handoff reclaim` prints (their notes and thread carry the state) as the open threads say{end}{if no held}handle the open threads: the wake your predecessor would have got{end}
