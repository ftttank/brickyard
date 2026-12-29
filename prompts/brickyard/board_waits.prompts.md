The words board_waits.py gives an instance. How this file is written: prompttext.py.
`gate.*`: how far one condition of a wait is (the progress line). `for.*`: what a wait waits for (after "waits for").

@@ pattern.missing
class: interface
watch: [#count_pattern_error]

--on count:<board|actions>:<n> needs --count-pattern <regex> (what a counted record matches)

@@ pattern.long
class: interface
watch: [#count_pattern_error, brickyard:src/brickyard/board_base.py#COUNT_PATTERN_MAX]

--count-pattern is {size} chars; at most {most}

@@ pattern.invalid
class: interface
watch: [#count_pattern_error]

--count-pattern is not a valid regex: {error}

@@ gate.children
class: interface
watch: [#wait_gate]

children {met}/{total} done

@@ gate.children.unacted
class: interface
watch: [#wait_gate, #answers_not_acted_on]

; the user's answer to {questions} not acted on yet

@@ gate.card.unacted
class: interface
watch: [#wait_gate, #answers_not_acted_on]

{kind} {ref} answered, not acted on yet

@@ gate.merges
class: interface
watch: [#wait_gate]

merged {have}/{need}

@@ gate.merges.own-branch
class: interface
watch: [#wait_gate, #merges_after]

merged 0/{need} (waiting for own branch {branch} to merge)

@@ gate.merges.uncounted
class: interface
watch: [#wait_gate]

merges needed: {need} (not counted here)

@@ gate.count
class: interface
watch: [#wait_gate]

verifying: {have}/{need} {source} records match

@@ gate.count.own-branch
class: interface
watch: [#wait_gate, #own_merge_start]

verifying: 0/{need} {source} records match (waiting for own branch {branch} to merge)

@@ gate.count.unreadable
class: interface
watch: [#wait_gate]

verifying: {source} count unreadable (bad pattern?)

@@ gate.count.uncounted
class: interface
watch: [#wait_gate]

verifying: {need} {source} records to match

@@ gate.restart.then
class: interface
watch: [#wait_gate]

; {proc} restart after it merges

@@ gate.restart.merged
class: interface
watch: [#wait_gate]

merged, {proc} restart pending

@@ gate.restart.merging
class: interface
watch: [#wait_gate]

merging{then}

@@ gate.restart.queued
class: interface
watch: [#wait_gate]

queued to merge{then}

@@ gate.restart.in-plan
class: interface
watch: [#wait_gate]

merged into its plan (not live); {proc} restart after the plan goes live

@@ gate.restart.failed
class: interface
watch: [#wait_gate]

merge failed{if fix}, {fix} repairing it{end}{then}

@@ gate.restart.other
class: interface
watch: [#wait_gate]

restart {proc}: {state}

@@ gate.restart.missing
class: interface
watch: [#wait_gate]

commit not on master

@@ gate.restart.no-commit
class: interface
watch: [#wait_gate, brickyard:src/brickyard/ui/views_tasks.py#merge_status, brickyard:src/brickyard/control/dashboard.py#monitor_rows]

not known here whether its commit is merged

@@ gate.proc
class: interface
watch: [#wait_gate]

process {pid} {if exited}exited{end}{if no exited}running{end}

@@ for.what
class: interface
watch: [#waits_for]

{if branch}its branch {branch}{end}{if no branch}its commit{end}

@@ for.repair
class: interface
watch: [#waits_for]

{fix} to repair the failed merge of {what}

@@ for.repair.nobody
class: interface
watch: [#waits_for]

the failed merge of {what} to be repaired

@@ for.merging
class: interface
watch: [#waits_for]

{what} to finish merging

@@ for.merge
class: interface
watch: [#waits_for]

{what} to merge

@@ for.own-branch
class: interface
watch: [#waits_for]

its branch {branch} to merge

@@ for.own-branch.more
class: interface
watch: [#waits_for]

its branch {branch} to merge, then {more} more merges

@@ for.children
class: interface
watch: [#waits_for]

all its sub-cards to finish

@@ for.child
class: interface
watch: [#waits_for]

sub-card {ref} to finish

@@ for.after
class: interface
watch: [#waits_for]

{ref} to finish

@@ for.merges.one
class: interface
watch: [#waits_for]

one more merge

@@ for.merges
class: interface
watch: [#waits_for]

{n} more merges

@@ for.restart
class: interface
watch: [#waits_for]

{proc} restart

@@ for.count
class: interface
watch: [#waits_for]

{if branch}its branch {branch} to merge, then matching records{end}{if no branch}enough matching records{end}

@@ for.proc
class: interface
watch: [#waits_for]

process {pid} to exit

@@ for.keep
class: interface
watch: [#waits_for]

process exit

@@ answer.handed
class: interface
watch: [#check_undelivered]

the answer to {question} was already handed to {taker}

@@ wait.over
class: interface
watch: [#_still_waiting]

{card} is no longer waiting

@@ wait.newer
class: interface
watch: [#_still_waiting]

{card} is in a newer wait

@@ settled.head
class: interface
watch: [#settled_result, brickyard:src/brickyard/control/planupkeep.py#result_line, brickyard:src/brickyard/membertext.py#result_marked]

(settled by the board once {on} was met)

@@ settled.read
class: interface
watch: [#settled_result, #user_has_read, brickyard:src/brickyard/membertext.py#result_marked]

{card} 已读: {title}
