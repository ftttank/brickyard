The words inbox.py gives an instance at its checkpoints. How this file is written: prompttext.py.

@@ user-note
class:
  - wish: handle it
  - interface: the rest
watch: [#compute, brickyard:src/brickyard/cli.py#main]

  !! user note {seq} on {id} (added after it was claimed): {text} -> handle it; ab done/wait need "note {seq}: …" in explain

@@ new
class: interface
watch: [#compute]

  new {kind} {id} from {sender}: {title}{waits}

@@ new.waits
class: interface
watch: [#compute]

 (waits on {after})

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

{n} decision(s) not marked read: {ids}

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

  … {hidden} more: ab inbox --all
