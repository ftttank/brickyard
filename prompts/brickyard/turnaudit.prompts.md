The words turnaudit.py gives an instance. How this file is written: prompttext.py.

@@ gate.no-names
class:
  - habit: rerun it without cutting its output and fix or explain each failure
  - interface: the rest
watch: [#gate]

the full test run ({failed} failed) printed no test names; rerun it without cutting its output and fix or explain each failure

@@ gate.no-rerun
class: interface
watch: [#gate]

no later passing rerun for: {tests}

@@ gate.not-named
class: interface
watch: [#gate]

not named in the result: {tests}

@@ gate.refusal
class:
  - habit: Fix them, or rerun each by itself, name it in `changes` and say why
  - interface: the rest
watch: [#gate]

the full test run had {n} failing test(s); {why}. Fix them, or (if one is really environmental) rerun each by itself, name it in `changes` and say why.

@@ main.parallel
class: interface
watch: [#main, #parallel_report]

tool calls per assistant message, per instance and in total

@@ main.hours
class: interface
watch: [#main]

only turn files written in the last N hours

@@ main.since
class: interface
watch: [#main]

only turn files written at or after this time (epoch or ISO)

@@ main.until
class: interface
watch: [#main]

only turn files written before this time (epoch or ISO)

@@ main.by
class: interface
watch: [#main, #parallel_report]

rows per 'instance', 'model', or 'prompt:<text>' (first turn prompt has / lacks <text>)

@@ main.row
class: interface
watch: [#main, #parallel_report]

{name}  turns {turns}  calls {calls}  messages {messages}  per message {per}  max {most}  serial lookups {serial}
