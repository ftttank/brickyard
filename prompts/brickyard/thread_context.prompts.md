The words thread_context.py gives an instance. How this file is written: prompttext.py.
`{{rid}}` and the like stay `{rid}` in the text: the program fills those later, with `.format`.

@@ header
class: interface
watch: [#thread_lines, brickyard:src/brickyard/knowhints.py#split_item_text]

=== Thread so far

@@ link-note
class: interface
watch: [#link_note, #old_quote, brickyard:src/brickyard/ui/actions.py#quote, brickyard:src/brickyard/knowhints.py#split_item_text]

are under "Thread so far" in the brief

@@ typed-mark
class: interface
watch: [#asked_text, brickyard:src/brickyard/plan.py#post_manual]

(typed by the user when starting it):{_}

@@ asked.playbook
class: interface
watch: [#asked_text]

(the {topic} Playbook card: its rules are not repeated here, `ab show {i}`){if typed}
{last}{end}

@@ short.rest
class: interface
watch: [#short_with_basis]

{nl}(要点和记录：`ab show {i}`)

@@ cut
class: interface
watch: [#cut_tokens]

…
(cut: `ab show {rid}` for all of it)

@@ thread.parent-running
class: interface
watch: [#thread_lines]

(not done, so no result is shown; this card is one of its children)

@@ thread.child-results
class: interface
watch: [#thread_lines]

child results:
{rows}

@@ thread.quoted-above
class: interface
watch: [#thread_lines, #old_quote]

(quoted in full in this card's body above)

@@ thread.head
class: interface
watch: [#thread_lines]

--- {how} {i} ({state}, {sender} -> {to}{if plan}, Plan{end})

@@ thread.round
class: interface
watch: [#thread_lines]

{head}
asked:
{asked}
result:
{result}

@@ thread.no-result
class: interface
watch: [#thread_lines]

(no result yet)

@@ thread.checklist
class: interface
watch: [#thread_lines, #latest_checklist]

=== The latest checklist on the Quote chain (R8587): {src}'s, handed in with its result. Items carried on from earlier lists keep their ids; `dropped:` says what was left out. ===

@@ thread.added-note
class: interface
watch: [#thread_lines]

note {seq} ({by}): {text}

@@ thread.added-notes
class: interface
watch: [#thread_lines, #added_notes, brickyard:prompts/brickyard/actionrules/playbooks/autoresearch/RULE.md, brickyard:src/brickyard/causegate.py#planned_files]

=== Notes added to {i} after its result was handed in (R19383-3), oldest first. They are newer than its result and its to-dos: where a note replaces or changes a to-do, the card you post or the checklist you hand in for it (same id) says what the note says, not the old words; such a card takes `--touches <files it changes>`, else the board gives it the old to-do's files. A later note overrides an earlier one. ===
{rows}

@@ thread.note
class: interface
watch: [#thread_lines, #rounds]

{header} ({n} earlier round(s) this card builds on along its Quote chain{if parent}, its parent counted in{end}, oldest first: each one's ask; the quoted round's full result, the others' conclusion + basis (read in order, the bases are how it got here). Other refs: their one line above) ===

@@ split
class:
  - wish: first apply what this card's own words add, drop or change; each item left is a card of its own
  - habit: do at most one yourself
  - interface: the rest
watch: [#thread_lines, #makes_plan]

=== Making the plan (R8385): this card is authorized and Quotes {{rid}}, which was not. If {{rid}}'s result ends in numbered items to do and this card has no children for them yet, first apply what this card's own words add, drop or change, then post each item left as a card of its own (`ab post --to <workload> --parent <id> --title … --body … --touches <files it changes>`, the body the item as written; one that needs another first: `--after <that card>`); do at most one yourself, then `ab wait <id> --on children` and sum them up. No numbered items: do it as the brief says.

@@ split.list
class:
  - wish: first apply what this card's own words add, drop or change; a question still open there: ask the user first; each to-do left is a card of its own
  - habit: never an acceptance or limit; `--after` only if it cannot start without that card's output, else post it now; not the `dropped:` ones; do at most one yourself
  - interface: the rest
watch: [#thread_lines, #makes_plan, brickyard:src/brickyard/causegate.py#planned_files]

=== Making the plan (R8385): this card is authorized and Quotes {{rid}}, which was not. If this card has no children for them yet, first apply what this card's own words add, drop or change to the checklist above ({{src}}'s); a question still open there (还没定) that they do not answer: ask the user first. Then post each to-do left (待办; in an old flat list every item) as a card of its own, never an acceptance or limit (`ab post --to <workload> --parent <id> --title … --body …`, the body the item as written with its id; the board adds its acceptance, the limits and its `files`; `--touches <files it changes>` only when the list names none for it; one with `after <id>`: `--after <that item's card>` only if it cannot start without that card's output, else post it now (R8929)); not the `dropped:` ones; do at most one yourself, then `ab wait <id> --on children` and sum them up.

@@ split.several
class:
  - wish: one plan card per part when the user wants parts to go live separately or one after another; this one authorization covers them all, never ask the user for another; to-dos the user left for later get no card, name them in your result
  - interface: the rest
watch: [#thread_lines, #split_part]

{_}Except when the limits (or the user's words) want parts of it to go live separately or one after another (R16623): all cards under one card go live together, so post one plan card per part instead, all of them now, and no to-do under this card. This one authorization covers them all: never ask the user for another. Each: `ab post --to <workload> --ref {{rid}} --title … --body …`, {{rid}} the first `--ref`, no `--parent`, no `--touches`; `--after <the plan card before it>` when an order is set or it needs that part's changes (the board starts it once that plan is live). Its body: the ids only of the to-dos it does, and whatever this card's own words add, drop or change (its worker does not see this card); its brief tells it the rest. To-dos the user left for later get no card: name them in your result. Then `ab wait <id> --on after:<plan card>,after:<plan card>` with all of them: you are back when every part is live, and sum them up.

@@ split.already
class: interface
watch: [#thread_lines, #split_into]

=== Plan cards this plan is already split into (R16623): {{cards}}. They hold the to-dos their bodies name: do not post those again, under this card or as another plan card. ===

@@ split.part
class: interface
watch: [#thread_lines, #split_part]

=== One of several plans (R16623): the round the user authorized to make {{rid}}'s plan split it into plans that go live separately, and this card is one of them; it has no parent on purpose. "Each to-do left" below means only the to-dos this card's body names; the others have plan cards of their own: post none of them. ===

@@ accept
class:
  - wish: before this card closes, check the plan against the user's acceptance and limits
  - interface: the rest
watch: [#thread_lines, #acceptance_problem]

=== When all its to-dos are done (R16517): before this card closes, check the plan against the user's acceptance and limits. If this card's own words changed an acceptance or a limit, hand the changed list in as `checklist` + `dropped` with your first `ab wait`: that list is then checked. What shows only once the plan is live: `ab wait <id> --on restart:<proc> --resume --commit <sha>`, and check it then.{_}

@@ accept.part
class: interface
watch: [#thread_lines, #split_part]

This card is one of several plans: check what its own to-dos serve and every limit its changes touch; one that needs the to-dos of another part is `unverified`, its evidence naming them; the authorized card checks the whole once every part is live.{_}

@@ accept.field
class: interface
watch: [#thread_lines, #acceptance_problem]

The result gets one more key, `"acceptance"`, after `explain` (do not retell it there):{_}

@@ checklist.left-out
class:
  - habit: list each item still to do with its own id, or name it in `dropped` with why
  - interface: the rest
watch: [#checklist_missing]

leaves out {lost} of {src}'s list (the nearest one this card builds on): list each item still to do with its own id, or name it in `dropped` with why (done by which card, overturned by what)

@@ checklist.early-todos
class:
  - wish: the frame (acceptance and limits) is settled with the user first
  - interface: the rest
watch: [#early_todos]

has new to-dos ({new}) while {asks} still has an open question: the frame (acceptance and limits) is settled with the user first. Leave the new to-dos out of this round, or, when the user has already answered, replace `open` with their words in `decided`

@@ checklist.no-files
class: interface
watch: [#files_missing]

does not say in `files` which files {lost} will change

@@ checklist.too-many-todos
class:
  - wish: at most {most} to-dos a round of autoresearch
  - interface: the rest
watch: [#too_many_todos]

has {n} to-dos ({todos}); an autoresearch round proposes at most {most} (the user's limit): merge or drop to-dos until {most} are left

@@ checklist.files
class: interface
watch: [#files_text, #thread_lines]

`files` of the to-dos (for you; the user is not shown them): {rows}

@@ acceptance.no-plan
class: interface
watch: [#acceptance_problem, #plan_frame]

goes only on the card that carries out a plan whose checklist has acceptance or limits; leave it out

@@ acceptance.unknown
class: interface
watch: [#acceptance_problem]

names {odd}: no acceptance or limit of the plan ({known})

@@ acceptance.twice
class: interface
watch: [#acceptance_problem]

checks {ids} twice

@@ acceptance.still-running
class: interface
watch: [#acceptance_problem]

is checked when all the plan's to-dos are done, and {live} still runs: `ab wait {i} --on children`

@@ acceptance.not-checked
class: interface
watch: [#acceptance_problem]

has no check of {miss}

@@ acceptance.unmet
class:
  - wish: the plan is not finished and this card may not close
  - interface: the rest
watch: [#acceptance_problem]

has {bad} unmet, so the plan is not finished and this card may not close
