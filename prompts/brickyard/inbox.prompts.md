The words inbox.py gives an instance at its checkpoints. How this file is written: prompttext.py.

@@ user-note
class:
  - wish: handle it
  - interface: the rest
watch: [#compute, brickyard:src/brickyard/cli.py#main, brickyard:src/brickyard/board_text.py#late_user_notes]

  !! user note {seq} on {id} (added after it was claimed): {text} -> handle it; ab done/wait need "note {seq}: …" in explain

@@ new
class: interface
watch: [#compute]

  new {kind} {id} from {sender}: {title}{waits}

@@ new.waits
class: interface
watch: [#compute]

{if after} (waits on {after}){end}{if no after} (a member's card: not yours to claim){end}

@@ summary.open
class: interface
watch: [#compute]

{n} open for {workload}: {ids}

@@ summary.held
class: interface
watch: [#compute]

you hold {ids}

@@ summary.unread
class: interface
watch: [#compute]

{n} decision(s) not marked read (`ab read <id>` marks one): {ids}

@@ head
class: interface
watch: [#compute]

[board] {workload}: {summary} (details: ab show <id>)

@@ head.nothing
class: interface
watch: [#compute]

nothing open

@@ more
class: interface
watch: [#compute]

  … {hidden} more, cut here: `ab list --mine` has every card to you that is still open or claimed
