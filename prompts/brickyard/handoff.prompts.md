The words handoff.py gives an instance (`handoff write | show | reclaim | brief`). How this file is written:
prompttext.py.

@@ needs-identity
class: interface
watch: [#write_handoff]

a hand-off needs a workload and an instance id

@@ needs-doing
class: interface
watch: [#write_handoff, #remote_main]

a hand-off needs at least --doing or --next

@@ title
class: interface
watch: [#write_handoff, #remote_main]

hand-off from {instance}: next: {next}

@@ not-a-hand-off
class: interface
watch: [#get_handoff, #remote_main, #parse]

{id} is not a hand-off

@@ shown.head
class: interface
watch: [#format_handoff]

hand-off {id} for {workload} from instance {instance}

@@ shown.next
class: interface
watch: [#format_handoff]

next step: {next}

@@ shown.thread
class: interface
watch: [#format_handoff]

open thread: {thread}

@@ shown.released
class: interface
watch: [#format_handoff, #reclaim]

released claims (reclaim them): {items}

@@ shown.moved
class: interface
watch: [#format_handoff, #remote_main, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.successor]

cards handed to the successor (reclaim prints them): {ids}

@@ shown.kept
class: interface
watch: [#format_handoff]

claims still held by the predecessor: {ids}

@@ help
class: interface
watch: [#_parser]

Hand-off records for rolling replacement.

@@ help.write
class: interface
watch: [#_parser, #write_handoff, #remote_main]

post a hand-off for my successor and release my claims for it (on a member's machine they are kept, and move to it when this turn ends)

@@ help.keep-claims
class: interface
watch: [#_parser, #write_handoff]

list my claims but don't release them

@@ help.no-ack
class: interface
watch: [#_parser, #ack]

don't mark it read

@@ help.brief
class: interface
watch: [#_parser, #successor_brief]

print a successor brief (neutral; adapters add setup steps)

@@ help.step
class: interface
watch: [#_parser, #successor_brief]

extra setup step, placed first

@@ remote.no-brief
class: interface
watch: [#remote_main]

handoff: brief is the daemon's, not a member instance's

@@ remote.needs-workload
class: interface
watch: [#remote_main]

handoff: need a workload (--as or AB_WORKLOAD)

@@ remote.posted
class: interface
watch: [#remote_main, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.successor]

{id} hand-off posted; your cards go to your successor when this turn ends: {kept}

@@ remote.no-hand-off
class: interface
watch: [#remote_main, brickyard:src/brickyard/daemon/core_executor.py#ExecutorSteps.remote_file]

handoff: no hand-off for {whose} (the executor names one only for a rotation successor)

@@ remote.this-instance
class: interface
watch: [#remote_main]

this instance

@@ none
class: interface
watch: [#main, #remote_main]

none

@@ nothing-to-reclaim
class: interface
watch: [#main, #remote_main]

nothing to reclaim

@@ needs-board
class: interface
watch: [#main, brickyard:src/brickyard/identity.py#resolve]

handoff: need a board and a workload (--board/--as, or an armed plan)

@@ no-board
class: interface
watch: [#main]

no board at {root}

@@ needs-instance
class: interface
watch: [#main, brickyard:src/brickyard/identity.py#resolve]

handoff: unknown instance id (pass --instance or set AB_INSTANCE)

@@ posted
class: interface
watch: [#main]

{id} hand-off posted; released: {released}

@@ no-hand-off
class: interface
watch: [#main, #latest_handoff]

handoff: no hand-off for {workload}
