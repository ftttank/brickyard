The words memreview.py gives an instance: the part of a review card for the memory that is not knowledge/, and what
`ab plan lint` says of a family's own rules. How this file is written: prompttext.py.
knowstale._LISTED_RE reads `section.row` back from the card (`- memory: <name>: `): keep that form.

@@ code-moved
class: interface
watch: [#code_moved]

{n} commit(s) on {files} since the last pass: first {sha} {day} "{subject}"

@@ model-new
class: interface
watch: [#model_new, #look_models, #MODEL_DAYS]

{new} (in use in the last {days} days: {use}{if unread}; not known for {unread}, whose board did not answer{end})

@@ unwatched.no-class
class: interface
watch: [#unwatched, brickyard:src/brickyard/promptclass.py]

skills/{n}: no `class:` line: say whether it is `interface` (how the program is used), `wish` (what the user requires) or `habit` (a mistake models make), one `- <class>: <part>` line each for a mixed text; without it every new model calls all of it up for review

@@ unwatched.no-watch
class: interface
watch: [#unwatched, #watch_of]

skills/{n}: no `watch:` line: name the code it depends on (`watch: [<repo>:<path>#<symbol>]`, or `watch: none (<why>)`), else a change of that code never calls it up for review

@@ unwatched.no-repo
class: interface
watch: [#unwatched, #ENGINE]

skills/{n}: watch "{x}" names no repo of this family (`<repo>:<path>`, or `{engine}:<path>` for brickyard's own code): it is never checked

@@ why
class: interface
watch: [#rows, brickyard:src/brickyard/control/memreview.py#units]

written or changed since the last pass

@@ why.code
class: interface
watch: [#rows, #code_moved]

its text did not change, the code it depends on did: {moved}

@@ why.code-too
class: interface
watch: [#rows, #code_moved]

its code changed too: {moved}

@@ why.model
class: interface
watch: [#rows, #model_new]

a model runs that did not run before: {models}

@@ why.no-watch
class: interface
watch: [#rows]

; it has no `watch:` line: add one that names the code it depends on

@@ why.class
class: interface
watch: [#rows, brickyard:src/brickyard/promptclass.py#words]

; class: {classes}

@@ why.class-not-said
class: interface
watch: [#rows]

; class: not said

@@ why.no-class
class: interface
watch: [#rows]

; it has no `class:` line: add one

@@ why.stale-if
class: interface
watch: [#rows]

; stale_if: {stale_if}

@@ row.plan-lines
class:
  - wish: "the user decides"
  - interface: the rest
watch: [#rows, #plan_lines]

{n} Goal / Direction line{if many}s{end} {why} (the user decides; {path}):
{quoted}

@@ row.skill
class: interface
watch: [#rows]

this plan's rule, {why} ({path}, the repository of knowledge/: change it in place)

@@ row.actionrule
class: interface
watch: [#rows]

a rule every family shares, {why} (brickyard code {path}: a change is a card to brickyard)

@@ row.program
class: interface
watch: [#rows, #is_program]

a prompt the program puts together, {why} (brickyard code: a change is a card to brickyard)

@@ row.prefs
class:
  - wish: "the user decides"
  - interface: the rest
watch: [#rows, #PREFS]

the user's preferences ([user] of {path}), {why} (the user decides)

@@ row.config
class:
  - wish: "the user decides"
  - interface: the rest
watch: [#rows, #files]

this family's config, {why} ({path}; the user decides)

@@ section.row
class: interface
watch: [#section, brickyard:src/brickyard/control/knowstale.py#listed_entries]

- memory: {n}: {what}

@@ section
class:
  - wish: what stays and what goes (a sentence stays only when a clear moment calls on it and nothing else says it; what the user just wrote is kept; a misfiring or repeated rule is deleted without a question; a `habit` goes only when no model in use needs it; a `wish` keeps its meaning); an important requirement only words hold up: ask the user whether to make it a check; the goal, the direction, the preferences and the two configs: only the user decides
  - habit: "sentence by sentence"; look at what changed and check each sentence against the code as it is now; "not sure ... -> keep it"; "without emphasis or urging"; "not what the user was asked already"; "Keep the words meanwhile"
  - interface: the rest (what called it up, the `watch:` and `class:` lines, the commands, the cards to brickyard, the result's lines)
watch: [#section, brickyard:src/brickyard/promptclass.py, brickyard:src/brickyard/promptscope.py]

Other memory to go through, keep / rewrite / delete (R13573: the same pass, for the goal, direction, rules, the prompts the program puts together, preferences and configs; called up because their text or the code they depend on changed, or a model runs that did not run before):

{lines}

Go through each one unit by unit (a rule one by one, a goal/direction line one by one, a config entry by entry), sentence by sentence: a sentence stays only when there is a clear moment that calls on it and nothing else already says it. A line or rule the user just wrote or answered (git log names a user item) is kept. Then:
- called up by its code: look at what changed (`git -C <repo> log -p <the commit named>^.. -- <path>`), then check each sentence against the code as it is now, and its `stale_if` first: the condition is met -> delete the rule; the condition itself names something that is gone -> correct it. `watch:` names the wrong code -> correct that line.
- called up by a new model (R17209): by the class of each part, which its row names. `habit` (it makes up for a mistake models make): for every model the row says is in use, not only the new one, ask whether it would still make that mistake without the sentence; delete it only when none would; not sure, or a board did not answer -> keep it. `wish` (what the user requires): the meaning stays as it is; look only whether fewer words, without emphasis or urging, say the same. `interface` (how the program is used): not looked at for a model. No class given: judge which one each sentence is, then the same.
- no `class:` line in a rule: add it. `class: interface`, `class: wish` or `class: habit`; a text of several classes has under `class:` one line `  - <class>: <which part>` for each.
- an important requirement that only words hold up (nothing in the program refuses or checks it when an instance does not follow it), and a program could tell for certain that it was broken: ask the user whether to make it a check in the program, one question card per requirement (`ab post --to user --kind request --needs-changes`): what is required, what happens now when it is ignored, what the check would look at and refuse; options: make the check / leave it as words. Not when a program can only guess, and not what the user was asked already (`ab list` has the cards). Keep the words meanwhile and name the card in that memory's line of the result.
- a rule (skills/, actionrules/) or a program prompt (`<file>.prompts.md#<section>`; `ab plan prompts <plan> --text` prints each): it misfires (fires at moments it does not fit) or repeats another rule, the code or docs -> delete it (or the sentence) yourself, no question to the user (R13323, R13340); a rule with no clear moment that calls on it -> rewrite it to name that moment, or ask the user with delete as your pick. How often a rule fired or was followed is not recorded (R13373): judge by its text and trigger. A plan rule: change skills/ and commit it with `ab plan knowledge commit`; a shared rule or a program prompt (brickyard code): post one card per rule or prompt, `ab post --to brickyard --parent <id> --title ... --body ...` (what is wrong, the new text or trigger, the test): it carries this card's `modify: prompts`, so its worker changes the rule, its trigger and the tests itself and the merge queue lands it. A program prompt is a section of a text file next to its program file, with its own `class:` and `watch:` lines; that card may change those files, never a program file.
- a goal / direction line, the preferences, guardrails.json or approval.json: only the user decides (R13315; dropping an approval class widens permissions): out of date or of no use -> one question card to the user (`ab post --to user --kind request`) with each line and the rewrite or delete you propose; change nothing yourself. A goal/direction line that says how it is done now or how far it got belongs in a knowledge entry with an anchor: propose moving it.
In the result write one line per listed memory, its name first (`task_plan.md`, `skills/<k>/<t>`, `actionrules/<k>/<t>`, `<file>.prompts.md#<section>`, `user-prefs`, `guardrails.json`, `approval.json`): `<name>: keep | rewrite | delete | asked <card id> — <reason>`.
