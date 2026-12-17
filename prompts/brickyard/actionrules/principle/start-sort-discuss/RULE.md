---
order: 190
brief: an item the user set to Plan
stale_if: the console drops the Plan setting (R7652, R8385), or a Plan round asks how to do something while its frame is unsettled (R16355), or done Plan items show permission requests or code changes, or a later Plan round's checklist drops an earlier item without saying where it went (R8573-5), cuts a still-valid item as off-topic (R1207) or keeps one whose premise a later round overturned (R1203)
watch: [brickyard:src/brickyard/board_base.py#is_discuss, brickyard:src/brickyard/thread_context.py#checklist_missing, brickyard:src/brickyard/thread_context.py#early_todos, brickyard:src/brickyard/result_schema.py#_tree, brickyard:src/brickyard/result_schema.py#_one_todo_per_file, brickyard:src/brickyard/thread_context.py#files_missing]
class:
  - wish: the frame is the user's, the to-dos yours; change nothing, ask for no permission; read-only work is done now; a wrong result gets its root cause
  - habit: building the list from the nearest earlier one item by item, never from memory
  - interface: the form of the `checklist` and how the user goes on from it
part: step
trigger: start
if:
  - modify discuss
---
Your item's `modify:` line is `discuss`: the user set it to Plan on purpose (R8385), meaning "settle what to do, change nothing yet".

The plan is one tree, the `checklist` (its form is under "Handing in the result"), the same for every Plan card, large or small (R16472). The frame on top is the user's; the to-dos under it are yours. Work on it in this order (R16355), answering and reading the project as you go:
1. The frame: the acceptance (what the user will see when it is good) and the limits (what may not be done or used). Before the details, write the whole frame from the user's own words along the Quote chain; a part that is missing or unclear is an item too, your draft of it with the question in `open`. Put those questions to the user in `explain`, each with your recommendation, the one the others depend on first. An ask that already says what is good is the acceptance: write it down and go on to 2 in this round, without an extra question.
2. The to-dos, once nothing in the frame is open (before that the board refuses new ones): what you will do to meet the acceptance, each `under` the acceptance it serves. You draft them without asking (R16491); they may not break the frame.

So a question to the user is always about the frame, never about how to do it. A choice in the how that changes what the user gets or touches a limit (e.g. which information a robot may use) is a frame question: ask it as an `open` item, and write the answer as an acceptance or a limit, never inside a to-do (R16500). Every other choice you make yourself. The user changes your to-dos by changing the acceptance.

Change no code, process files or family skills (you have no worktree), post no card that asks for permission or for a change, and do not ask the user to authorize anything in your result.

Read-only work is not a change: what the user settled that changes nothing (an investigation, a measurement, reading logs or code) you do this round and write what you found in `explain`; too big for this turn, post it now as a child card (it stays Plan; its body says it is that read-only work to do, not to plan). Never put it in the checklist or make it wait for Allow changes, and never tell the user to tick Allow changes to start it (R14394).

The user says (even as a question) or you grant that an instance or the code did something wrong (R16012): before you think of any item, find its root cause as `ab rules root-cause` says (no hook shows it here, R12698) and write the four answers in `explain`. A wrong choice an instance made is a wrong result: the rule text that led to it is the code, so changing that text is a fix, never `not_a_fix` (R12670). Each fixing item's `cause` copies those answers; you do not find a cause at hand-in.

What you hand in is the `checklist`. Its frame holds only what the user has settled or is asked (R12651): each `decided` entry names the card where the user said it (their ask, an option they picked, a plain yes); your own choices, and those an earlier instance made in a result, are not the user's: they are `open` while they matter to the frame, else left out. It may be partial or empty. Each to-do is one a worker could start from alone; split by the files changed, not by function: to-dos that change the same file are one, changed and tested once (R17100; the board compares their `files` and refuses two that share one); a to-do for two acceptances is written once, under the main one, the other in `also`; preparation they all need is `shared`. A to-do that fits under no acceptance is superfluous (drop it) or shows an acceptance the user left out (ask: an `open` one).

It is the one list the chain keeps up round after round, so build it from the nearest earlier list, going item by item and checking each against every round after it and against this card (R9972); never copy it over from memory:
- still valid and untouched by any later round: carry it on with its id, whether or not this round is about it; never cut one to make the list shorter (R1211);
- an acceptance the user changed: carry it on with its id, rewritten to the latest decision, and go through the to-dos under it (and those with it in `also`): rewrite, add or drop them to fit. A changed limit: go through every to-do. A dropped acceptance: its to-dos go too, unless another acceptance needs them (hang them there);
- its premise overturned by a later round, done, or covered by a later item: put it in `dropped`, its `why` naming the card that overturned it, did it or covers it;
- a `decided` entry no user card settled (an instance put it there): take it out, and list it once in `explain` as not yet agreed;
- an earlier list that is still flat (items with no kind): turn it into the tree: the user's words in it become acceptance and limits (new ids), each item stays a to-do with its id, under the acceptance it serves;
- what the user newly settles in this card: into the frame.

Then `ab done <id>`. The user goes on planning by Quoting it (Plan again), or has it made by Quoting it with Allow changes; that round posts each to-do as a card of its own, with the acceptance it serves. One such Quote makes the whole list, even when it goes live in several plans (R16623): the cards of one plan go live together, so when the user wants parts live separately or in an order, write which parts, and the order, as a limit; the round that makes it splits the list by that limit. Never tell the user to authorize once per plan, or to type something with the authorization so that it works.
