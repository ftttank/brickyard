The words result_schema.py gives an instance. How this file is written: prompttext.py.

@@ check.the-file
class: interface
watch: [#_check]

(the file)

@@ check.type
class: interface
watch: [#_check]

must be a JSON {type}, not {given}

@@ check.missing
class: interface
watch: [#_check, #validate]

is missing

@@ check.no-field
class: interface
watch: [#_check]

is no field of the result (fields: {fields})

@@ check.too-few
class: interface
watch: [#_check]

has {n} item(s), at least {least}

@@ check.too-many
class: interface
watch: [#_check]

has {n} items, at most {most}

@@ check.empty
class: interface
watch: [#_check]

is empty

@@ check.too-long
class: interface
watch: [#_check]

is {n} characters long, at most {most}

@@ check.pattern
class: interface
watch: [#_check]

"{given}" does not match {pattern}

@@ checklist.twice
class: interface
watch: [#validate]

{i} is listed twice

@@ checklist.after-no-todo
class: interface
watch: [#validate]

{i} is not a to-do of this checklist

@@ tree.only-todo
class: interface
watch: [#_tree]

goes only on a to-do; {i} is of kind {kind}

@@ tree.no-words
class: interface
watch: [#_tree]

{i} has neither `decided` (the user's own words, with their card) nor `open` (the question to the user)

@@ tree.no-card
class: interface
watch: [#_tree]

names no card where the user said it, e.g. `(R413)`

@@ tree.not-on-todo
class: interface
watch: [#_tree]

goes on an acceptance or a limit, not on a to-do

@@ tree.no-under
class: interface
watch: [#_tree]

is missing: the acceptance this to-do serves, or "shared"

@@ tree.shared-for-none
class: interface
watch: [#_tree]

is "shared", but the list has no acceptance it prepares

@@ tree.under-unknown
class: interface
watch: [#_tree]

{under} is not an acceptance of this checklist

@@ tree.also-unknown
class: interface
watch: [#_tree]

{i} is not another acceptance of this checklist

@@ tree.also-on-shared
class: interface
watch: [#_tree]

a shared to-do serves every acceptance already

@@ files.same
class:
  - wish: make them one to-do
  - interface: the rest
watch: [#_one_todo_per_file, brickyard:src/brickyard/board_overlap.py#same_file]

{i} changes the same file as {other} ({paths}): make them one to-do

@@ recheck.no-number
class:
  - wish: the expected result is a number
  - interface: the rest
watch: [#validate, brickyard:src/brickyard/board_text.py#recheck_no_number]

has no number in its expected part: without one the recheck cannot fail. Write `expected <n>` (`预期 <n>`), or set none: `none (<why>)` (`不设（<理由>）`)

@@ read.cannot
class: interface
watch: [#read]

cannot read {path}: {why}

@@ read.not-json
class: interface
watch: [#read]

{path} is not JSON: {why} at line {line} column {column}

@@ schema.title
class: interface
watch: [#schema, brickyard:src/brickyard/cli.py#_read_fields_file]

The result of one round, handed in with `ab done <id> --fields-file <path>` / `ab wait <id> --on <condition> --fields-file <path>` (R9109-2)

@@ schema.description
class: interface
watch: [#schema, #brief_lines, #validate, #read, brickyard:src/brickyard/cli.py#_read_fields_file]

The one definition of a result's fields: their keys and order (board_text.RESULT_FIELDS follows it), what is checked (result_schema.validate) and what the brief says of each (result_schema.brief_lines: `x-brief`, shown when `x-show` holds; `x-when` says when the field is needed; `x-refused` is added when that field is refused).

@@ field.always
class: interface
watch: [#brief_lines]

always

@@ field.conclusion.brief
class:
  - wish: the answer in one sentence
  - interface: the rest
watch: [#brief_lines, brickyard:src/brickyard/board_text.py#conclusion_problem, brickyard:src/brickyard/itemview.py#_context_lines]

the answer in one sentence (one line, at most 200 chars); a parent, a card that only names yours and the console's rows show only this line.

@@ field.explain.name
class: interface
watch: [#brief_lines]

阐述

@@ field.explain.brief
class:
  - wish: for the user to read, only what no other field holds, each thing the item asked, in plain words until it is clear; where you did it another way, a choice you made for them and why, what the user does next; nothing retold, also from older cards outside the Quote chain; going back to an old way says why it was changed then and whether that problem is solved now (R19287, R19292); no file and function names, commit ids or test lists in it
  - habit: not just a pointer; checked from first-hand records; a number says what it counts, a small sample is "preliminary"
  - interface: where a record goes instead, a path or command in a fenced code block
watch: [#brief_lines, brickyard:src/brickyard/board_text.py#body_repeats_problem, brickyard:src/brickyard/board_text.py#records_in_answer]

for the user to read: each thing the item asked, the answer itself in plain words (not just a pointer) until it is clear (checked from first-hand records: commit, result file, child results); what is missing, where you did it another way or read the user's words narrower or wider, a choice you made for them and why; what the user does next. A number says what it counts, a small sample is "preliminary". Not retold: this card's conclusion, basis and to-do list, what an older card told (before raising a cost or problem, search the board, open the hits; name the id, write what is new). Back to an old way: why it was changed then, is that solved now. No records (refused): file and function names, commit ids, test lists go in `from` or `changes`; what the user is to open or type: in a fenced code block.

@@ field.explain.refused
class: interface
watch: [#brief_lines, brickyard:src/brickyard/board_text.py#records_in_answer]

A record is a line labelled sources / recheck / knowledge / commits / tests, or the name of a file, a function or a commit that the card's own words do not use: say what the thing is or does, and put its name in `changes` (you changed it) or a basis item's `from` (you read it).

@@ field.acceptance.when
class: interface
watch: [#brief_lines]

the card that carries out a plan, when it closes

@@ field.acceptance.brief
class:
  - wish: the user's acceptance and limits checked one by one, all of them, before the user judges them; `evidence` in plain words, with its numbers
  - habit: check each yourself on the real thing; a to-do card that says done is no evidence; what you could check now is never `unverified`
  - interface: the rest
watch: [#brief_lines, #_check, brickyard:src/brickyard/result_schema.json, brickyard:src/brickyard/thread_context.py#acceptance_problem, brickyard:src/brickyard/thread_context.py#thread_lines]

the user's acceptance and limits checked one by one (R16517), before the user judges them: one `{"id", "state", "evidence"}` for each acceptance and each limit of the plan's checklist, all of them. Check each yourself against its `decided` words, on the real thing (run it, open it, count it); a to-do card that says done is no evidence. `state`: `met`; `unmet`; `unverified`: it cannot be checked yet, or the user's words on this card left its to-dos for later. `evidence` (at most 300 chars, plain words, the user reads it): what you did and saw, with its numbers; for `unverified` why not yet and what will show it. What you could check now is never `unverified`.

@@ field.acceptance.refused
class:
  - wish: only when the acceptance itself would have to change, ask the user
  - interface: the rest
watch: [#brief_lines, brickyard:src/brickyard/thread_context.py#acceptance_problem, brickyard:src/brickyard/causegate.py#frame_text]

An `unmet` one means the plan is not finished: post what is still to do under it as a card (`ab post --parent <this card>`, the body starting `<acceptance id> | <what to do>`; the board adds the acceptance and the limits), `ab wait <id> --on children`, and check again when it comes back. Only when the acceptance itself cannot be met as it stands, so the user would have to change it: ask the user (`ab post --to user`) and `ab wait <id> --on after:<its id>`.

@@ field.basis.brief
class:
  - wish: what this round adds to or overturns in the cards it builds on, with their ids; an overturned conclusion's other copies in knowledge and plan files fixed too (R18357-4: namo-physical-layer:R1234 left an old findings line standing)
  - habit: a premise, not what you did; a design question: look first and name it; the current state: what you read now, not an old conclusion; never "given 1"
  - interface: the rest
watch: [#brief_lines, #_check, brickyard:src/brickyard/result_schema.json]

the facts the conclusion rests on, each `{"fact", "from"}` (at most 6 of 250 chars). `fact`: a premise, number or assumption (not what you did), as what this round adds to or overturns in the cards it builds on, with their ids (`"overturns": "<id>"` for one it overturns, another family's id in `fact` only: fix its other copies in the plan's notes, named in `changes`). `from`: a card id, file:line, commit, log, link or tool name (a design question: look first and name it; the current state: what you read now, not an old conclusion); never "given 1". No fact (e.g. relaying the user): `[{"fact": "none (<why>)", "from": "none"}]`.

@@ field.basis.refused
class: interface
watch: [#brief_lines, #_check, brickyard:src/brickyard/result_schema.json]

Too many or too long: keep the facts the conclusion would not hold without, one per entry; what you did goes in `changes`.

@@ field.checklist.when
class: interface
watch: [#brief_lines]

a Plan card: always; any other card that proposes a change it may not make (R17955)

@@ field.checklist.brief
class:
  - wish: the way of a to-do is chosen against the common practice and a simpler way, and the user sees that comparison (R19387-1); the plan as one tree, the frame on top is the user's (their own words, a Quote alone is not a yes, what is unanswered is `open`); two to-dos that share a file are one; `what` is one sentence without steps, files, functions or tests
  - habit: `after` only for one that cannot start without those to-dos' output; `cause` from the four answers found before listing items
  - interface: the rest
watch: [#brief_lines, #_tree, #_one_todo_per_file, brickyard:src/brickyard/thread_context.py#checklist_missing, brickyard:src/brickyard/thread_context.py#early_todos, brickyard:src/brickyard/thread_context.py#files_missing, brickyard:src/brickyard/causegate.py#clean, brickyard:src/brickyard/causegate.py#planned_cause]

the plan as one tree (R16513), a flat array whose order is the reading order. The frame on top is the user's: `{"id", "kind": "acceptance", "what", "decided", "open"}`, what the user will see when it is good, and `"kind": "limit"` (same keys), what no to-do may break. `decided`: the user's own words or picks behind it, one per entry (at most 80 chars), each ending with the card where the user said it in brackets, e.g. `(R413)`; a Quote alone is not a yes (R12651). `open`: the question to the user that is still unanswered, when the item or a part of it is only your draft. Each needs `decided` or `open` (or both); a later round that changes a choice replaces that entry. Before you write a to-do (R19387): look up how others usually do it (a mature tool or library, the common practice) and think of one simpler way than your first; take the simplest that meets the acceptance, and tell the user in `explain`, in a line or two, what others do, the simpler way, and why you chose this one. Below hang your to-dos: `{"id", "kind": "todo", "what", "under", "files", "cause"}`. `under`: the id of the one acceptance it mainly serves, or `"shared"` for preparation they all need; `"also": [<ids>]` the other acceptances it serves (written once). `what` (every kind) is one sentence (at most 100 chars); steps, files, functions and tests are in none: the card that does the to-do decides those (R12662). `files` (R17100, a to-do only, not shown to the user): the files it changes, as you found them in the code: an array of repo paths, e.g. `["src/app/server.py"]` (`<repo>:<path>` outside the family's main repo), without tests and docs that only follow the change; `[]`: it changes no file. Two to-dos that share a file are refused: they are one to-do, changed and tested once. `cause` (R12148-3, a to-do only): one that fixes code that gives a wrong result: `{"wrong": which judgment is wrong, for what input, "first": who first knows the right answer for sure, at which moment, "lost": why it does not reach the judgment, "delete": what the fix removes, "repro": a command or test that fails now and its failing output}`, copied from the four answers you found before listing items; any other (a new ability): `{"not_a_fix": why}`. The card that does it inherits it and runs the repro before changing code. Plus `"after": [<to-do ids>]` only for one that cannot start without those to-dos' output (one where only the check or one part waits: two items, R8929). The id is `R<this card>-<n>` for a new item of any kind, the earlier id for one carried on. Nothing known yet: `[]`.

@@ field.checklist.refused
class:
  - wish: what the user settled is an acceptance or a limit; the same file is one to-do; apart only when the user wants the two to go live apart
  - habit: a to-do that fits under no acceptance is superfluous; never leave a file out to get past this
  - interface: the rest
watch: [#brief_lines, #_tree, #_one_todo_per_file, brickyard:src/brickyard/thread_context.py#checklist_missing]

A `what` over 100 chars holds choices or steps: move each choice of the user to a `decided` entry of the acceptance or limit it belongs to and delete the steps; a `decided` entry over 80 chars holds more than one choice: split it. A to-do has no `decided`: what the user settled is an acceptance or a limit (an old flat list: turn its `decided` entries into those, and keep the item's id on the to-do). A to-do that fits under no acceptance is superfluous (drop it), or the user left out an acceptance (add it with `open`). A `cause` is all five of wrong / first / lost / delete / repro, or `not_a_fix` alone. Two to-dos with the same file: keep one id, let its `what` say both, put the other acceptance in `also` and both causes in its `cause` (one is a fix: the five fields), and drop the other to-do (an id of an earlier list: in `dropped`, covered by the one kept); never leave a file out to get past this. Only when the user wants the two to go live apart: the limit with those words of theirs names both to-dos' ids.

@@ field.dropped.when
class: interface
watch: [#brief_lines]

a card with a `checklist`

@@ field.dropped.brief
class: interface
watch: [#brief_lines, brickyard:src/brickyard/thread_context.py#checklist_missing]

each item of the earlier list not carried on in `checklist`: `{"id", "why"}`, the why naming the card that did it, overturned its premise or covers it; `[]` when none.

@@ field.changes.when
class: interface
watch: [#brief_lines]

a change

@@ field.changes.brief
class: interface
watch: [#brief_lines, brickyard:src/brickyard/turnaudit.py#gate]

the commit ids, the files and functions changed, the tests run and what they showed.

@@ field.recheck.when
class: interface
watch: [#brief_lines]

a recheck you set

@@ field.recheck.brief
class: interface
watch: [#brief_lines, brickyard:src/brickyard/board_text.py#recheck_no_number, brickyard:src/brickyard/board_base.py#RECHECK_NONE_RE]

`<what is counted, where> | now <n> | expected <n> | when <merges or days>`, or `none (<why>)`.

@@ field.knowledge.brief
class:
  - wish: record what the item taught
  - interface: the rest
watch: [#brief_lines, brickyard:src/brickyard/board_text.py#knowledge_missing]

the knowledge entry you added or changed (its file name without .md, or its title), or `none`. Record what the item taught: {knowledge-pointer}.
