The words itemview.py gives an instance (`ab show`, `ab claim`, the brief). How this file is written: prompttext.py.

@@ context.in-thread
class: interface
watch: [#_context_lines, brickyard:src/brickyard/thread_context.py#thread_lines]

 -> under "Thread so far" below

@@ context.quoted
class: interface
watch: [#_context_lines, brickyard:src/brickyard/thread_context.py#old_quote]

 -> result: quoted in full in the body below

@@ context.conclusion
class: interface
watch: [#_context_lines]

 -> conclusion: {conclusion} (`ab show {rid}` for the rest)

@@ context.result
class: interface
watch: [#_context_lines]

 -> result: {result}

@@ modify.discuss
class: wish
watch: [#item_lines, brickyard:src/brickyard/board_base.py#is_discuss]

modify: discuss (the user set this card to Plan: change nothing this family maintains)

@@ modify.prompts
class:
  - wish: no other code, not the goal, direction, preferences, guardrails.json or approval.json
  - interface: the rest
watch: [#item_lines, brickyard:src/brickyard/promptscope.py, brickyard:src/brickyard/modifyguard.py#prompt_refusal]

modify: prompts (you may change the prompts instances read, their triggers and the tests about them, with no tick of the user's: this plan's skills/, and in the brickyard code {files}; no other code, not the goal, direction, preferences, guardrails.json or approval.json)

@@ modify.yes
class: interface
watch: [#item_lines, brickyard:src/brickyard/board_base.py#may_modify]

modify: yes (the user authorized changing what this family maintains)

@@ modify.no
class: wish
watch: [#item_lines, brickyard:src/brickyard/board_base.py#may_modify]

modify: no (not authorized to change what this family maintains: its code, runbooks, skills)

@@ ran-on
class: interface
watch: [#item_lines]

ran on: {runs}

@@ ran-on.row
class: interface
watch: [#item_lines]

{model} · effort {effort} ({instance})

@@ ran-on.default-model
class: interface
watch: [#item_lines]

(CLI default model)

@@ ran-on.default-effort
class: interface
watch: [#item_lines]

(CLI default)

@@ cause
class: interface
watch: [#item_lines, brickyard:src/brickyard/causegate.py#settle]

cause: recorded in note {seq}{if not_a_fix} (not a fix){end}{if confirm} (plan item {plan}'s, its repro run first){end}{if not_reproduced} (plan item {plan}'s did not reproduce){end}

@@ planned-cause
class:
  - habit: run its repro before any code change; not failing, do not make the plan's change: find the cause again
  - interface: the rest
watch: [#item_lines, brickyard:src/brickyard/causegate.py#planned_cause, brickyard:src/brickyard/causegate.py#settle]

planned cause (plan item {plan}; run its repro before any code change: still failing, `ab cause {id} --confirm "<output>"`; not failing, do not make the plan's change: find the cause again, `ab cause {id} --not-reproduced "<output>"` with the five fields): {cause}

@@ planned-cause.not-a-fix
class: interface
watch: [#item_lines, brickyard:src/brickyard/causegate.py#planned_cause]

planned cause: plan item {plan} is not a fix: {why}

@@ member-timing
class: interface
watch: [#item_lines, #timing_text]

member timing: {timing}

@@ waiting
class: interface
watch: [#item_lines]

waiting: on {on}; pending {pending}

@@ waiting.nothing
class: interface
watch: [#item_lines]

nothing

@@ waiting.commit
class: interface
watch: [#item_lines]

; commit {commit}

@@ waiting.result
class: interface
watch: [#item_lines]

waiting result: {result}

@@ given
class:
  - wish: your explain writes only what is new or changed since
  - interface: the rest
watch: [#item_lines, brickyard:src/brickyard/cli.py#_parser, brickyard:src/brickyard/board_text.py#full_answer, brickyard:src/brickyard/board_text.py#compose_result]

given ({n} earlier result(s) of this card the user has already read, oldest first; your `ab done` / `ab wait` explain writes only what is new or changed since: the board puts this in front of it, everywhere the result is read. The conclusion itself changed: pass --rewrite and write the whole result):

@@ recheck
class: interface
watch: [#item_lines]

recheck: {on}; {state}

@@ recheck.cancelled
class: interface
watch: [#item_lines]

cancelled by {by}: {reason}

@@ recheck.fired
class: interface
watch: [#item_lines, brickyard:src/brickyard/board.py#Board.apply_rechecks]

{why}: {if card}see {card}{end}{if no card}no card was posted{end}

@@ recheck.counting
class: interface
watch: [#item_lines, brickyard:src/brickyard/board.py#plan_rechecks]

the daemon is counting; it posts a new card when met or at the deadline (none if nothing it counts has happened by then)

@@ child-result
class: interface
watch: [#item_lines]

child result: {result}

@@ late-notes
class:
  - wish: Handle them
  - interface: the rest
watch: [#item_lines, brickyard:src/brickyard/cli.py#main, brickyard:src/brickyard/board_text.py#late_user_notes]

!! {n} user note(s) added after this item was claimed, not answered yet: {notes}. Handle them; `ab done` / `ab wait` need a line "note <n>: <what you did>" in explain for each.

@@ option.recommended
class: interface
watch: [#item_lines]

 (recommended)

@@ timing.claim
class: interface
watch: [#timing_labels, #timing_text, brickyard:src/brickyard/memberwork.py#timing_of]

waited to be claimed

@@ timing.pull
class: interface
watch: [#timing_labels, #timing_text, brickyard:src/brickyard/remote.py#done, brickyard:src/brickyard/daemon/core_executor.py#ExecutorSteps.remote_file]

pull + worktree

@@ timing.agent
class: interface
watch: [#timing_labels, #timing_text, brickyard:src/brickyard/remote.py#done, brickyard:src/brickyard/daemon/core_executor.py#ExecutorSteps.remote_file]

agent until its ab done

@@ timing.checks
class: interface
watch: [#timing_labels, #timing_text, brickyard:src/brickyard/remote.py#done]

done checks

@@ timing.push
class: interface
watch: [#timing_labels, #timing_text, brickyard:src/brickyard/remote.py#done]

push
