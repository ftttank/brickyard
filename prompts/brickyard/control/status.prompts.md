The words status.py gives an instance. How this file is written: prompttext.py.

@@ status.no-id
class: interface
watch: [#write_status]

status needs a workload and an instance id

@@ status.state
class: interface
watch: [#write_status, #STATES]

state must be one of {states}

@@ status.context-pct
class: interface
watch: [#write_status]

context-pct must be 0..100
