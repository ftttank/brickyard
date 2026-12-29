The words `ab` gives an instance on a member's machine (remote.py). How this file is written: prompttext.py.

@@ file.none
class: interface
watch: [#_read]

{env}={path}: no such file (the runner writes it when it starts a worker)

@@ file.unreadable
class: interface
watch: [#_read]

{env}={path}: cannot be read as JSON ({e})

@@ file.no-object
class: interface
watch: [#_read]

{env}={path}: not a JSON object

@@ file.missing
class: interface
watch: [#_read, #NEEDS]

{env}={path}: missing {missing}

@@ call.refused
class: interface
watch: [#call]

host board ({url}) refused {path}: {status} {msg}

@@ call.unreachable
class: interface
watch: [#call]

cannot reach the host board at {url} ({why}): the owner's machine may be off or its Funnel closed; try again later

@@ main.not-here
class: interface
watch: [#main, #COMMANDS, #LOCAL]

`ab {what}` is not available on a member's machine: the board is on the owner's machine; here `ab {commands}` reach it over its API, `ab {local}` run on this machine and `ab plan knowledge` reads your clone. To hand on part of the work, `ab post --to <family> --parent <id> ...`; to wait for something, `ab wait <id> --on ...`

@@ main.error
class: interface
watch: [#main]

ab: {e}

@@ note.child
class: interface
watch: [#_run]

note --child (a hand-made post-back of a cross-family card) is the owner's: a member's board reaches one family

@@ note.ok
class: interface
watch: [#_run]

noted on {id}

@@ read.ok
class: interface
watch: [#_run]

read {id}

@@ cause.ok
class: interface
watch: [#_run, "brickyard:src/brickyard/causegate.py#refusal"]

{id}: cause recorded (shown on the card with its time); its code edits are open now

@@ wait.rewrite
class: interface
watch: [#wait, "brickyard:src/brickyard/board_text.py#compose_result"]

not waiting: --rewrite is not on the member API. Run it again without --rewrite: the board keeps what earlier rounds of this card gave in front, so the fields file holds only what is new; say in `explain` which earlier part no longer holds

@@ wait.bad-duration
class: interface
watch: [#wait, "brickyard:src/brickyard/cli.py#_dur"]

bad duration {given} (use e.g. 5m, 40m, 2h)

@@ wait.no-commit
class: interface
watch: [#wait, #delivery]

not waiting: {item_id} has no commit past master in your worktree, so no restart can load a change of it: `ab done` (or wait on something else)

@@ wait.on
class: interface
watch: [#wait]

{item_id} waits on {left}

@@ wait.met
class: interface
watch: [#wait, "brickyard:src/brickyard/memberwork.py#wait"]

{item_id} met already: back to open, no longer yours; a fresh instance takes the next step, so do not go on with it: end your turn

@@ wait.settled
class: interface
watch: [#wait]

{item_id} settled: {state}

@@ checks.fields-file
class: interface
watch: [#_checks, "brickyard:src/brickyard/result_schema.py#read"]

refused: --fields-file: {e}

@@ checks.field
class: interface
watch: [#_checks, "brickyard:src/brickyard/result_schema.py#validate"]

refused: {field} {why} (R9109-2)

@@ checks.conclusion
class: interface
watch: [#_checks, "brickyard:src/brickyard/board_text.py#conclusion_problem"]

refused: conclusion {why} (R6927)

@@ checks.labels
class:
  - wish: each kind of text is in its own field, not in conclusion or explain
  - interface: the rest
watch: [#_checks, "brickyard:src/brickyard/board_text.py#records_in_answer"]

refused: conclusion / explain has a line labelled {labels}: put that text in its own field, without the label (sources go in basis[].from; a [details] line is just left out) (R6802)

@@ checks.names
class:
  - wish: conclusion and explain name nothing that only someone who has read the code can place
  - interface: the rest
watch: [#_checks, "brickyard:src/brickyard/board_text.py#records_in_answer"]

refused: conclusion / explain name {n} thing(s) that only someone who has read the code can place: {names} (R6802): they go in basis[].from or changes

@@ checks.repeats
class: interface
watch: [#_checks, "brickyard:src/brickyard/board_text.py#body_repeats_problem"]

refused: explain {why} (R8590)

@@ checks.knowledge
class: interface
watch: [#_checks, "brickyard:src/brickyard/board_text.py#knowledge_missing"]

refused: knowledge names no entry under {folder} (your clone); "none" when the item taught nothing new (R1025)

@@ delivery.uncommitted
class: interface
watch: [#delivery]

refused: {wt} has uncommitted changes: commit them (`R{n}: ...`) first

@@ delivery.bad-id
class: interface
watch: [#delivery]

bad card id {item_id}

@@ knowledge.commit
class: interface
watch: [#knowledge_delivery]

{item_id}: knowledge left uncommitted at done, committed by ab done

@@ done.taken
class: interface
watch: [#done, "brickyard:src/brickyard/daemon/knowtrees.py#take_member"]

the host merges it into the knowledge repository when the card takes effect

@@ done.conflict
class: interface
watch: [#done, "brickyard:src/brickyard/daemon/knowtrees.py#take_member"]

it conflicts with what the host had for this card: the host posted a card to merge it

@@ done.ok
class: interface
watch: [#done]

done {item_id}

@@ done.delivered
class: interface
watch: [#done, #delivery]

 (delivered {branch} at {sha}: the host's merge queue fetches it)

@@ done.knowledge
class: interface
watch: [#done, #knowledge_delivery]

 (knowledge {sha}: {took})
