# memory_bench: does the long-term memory help?

Material and scoring for two small tests of a family's board and knowledge entries. The runs are made elsewhere
(`tools/replay_bench` for the tasks). Results are **preliminary**: 30 questions and 8 tasks, one project.

**This file, `prompts.md` and `score.py` were committed before any answer or task run existed.** A later change to a
rule is a commit of its own that says why; answers made before it are reported under the old rule.

The questions, answer key and tasks hold the user's words and card texts, so they live in the plan folder
(`outputs/memory-bench/`) and never here: this repository is public.

## Test 1: does a new worker know what was decided weeks ago?
30 questions about decisions at least 21 days old, each answered once by a fresh session in each of three folders:

| condition | what the folder holds |
|---|---|
| `board` | the repository, the board (every event) and the knowledge entries |
| `progress` | the repository and one `PROGRESS.md` |
| `none` | the repository only |

All three are frozen at `pools.FREEZE`, before this test was made. The repository, with its history, is in all three,
because a real worker always has it; so `none` is not zero, and only what a condition adds to it counts. Same model,
effort, read-only tools and prompt (`prompts.md`; only the list of materials differs), no web.

**How `PROGRESS.md` is made** (`conditions.py`). One line per finished card and per answer of the user, in order of
time, from the same records and period as the board: what the user wrote (first 600 characters), what they were asked
(600), the result's conclusion or opening (300). Cards the program posts to itself are left out. It is made to be a
strong opponent: a real progress file is shorter and leaves out more. It is searched, not read whole, like the board.

### Drawing
1. Pool: every card the user typed and every question they answered, at least 21 days before the freeze.
2. Order: by a hash of a fixed seed and the card id. Nobody picks.
3. Walk from the top and take a card when all hold: the user's words settle how brickyard behaves or is set up (a
   choice, a number, a name, a removal; not a question, a complaint, a one-off action, or the wording of a working
   principle); the answer follows from the user's words, or from the proposal they accepted (several accepted at once:
   the first); it can be asked without giving the answer away; it is not private correspondence; no taken question asks
   the same matter.
4. Stop at 30. Whether a knowledge entry covers the decision is **not** looked at. Every card passed over is listed
   with its reason in `walk.md`.
5. The answer is the **latest** decision before the freeze, the user's own words with card id and date. A card that says
   only "Authorized" stands for the proposal it quotes. A replaced decision goes into the known wrong answers.
6. The question names no card id: that would help only the board.

### Scoring (`score.py`)
- A judge model other than the one that answered sees one question, its key and the three answers in random order, not
  which condition gave which. It marks each point as said or not, and whether the answer contradicts the key.
- `right`: every point said, nothing contradicted. `unknown`: says it does not know, no point said. Else `wrong`. No half
  marks; the share of points is only reported beside.
- Before the real answers the judge must pass `calibrate` (90 made-up answers of known verdict): at least 86 right. If
  not, the judge prompt is changed and calibrated again **before** it sees a real answer.
- Reported: right / wrong / unknown per condition, the same for the replaced decisions, cost per question.
- "A is better than B" only when an exact two-sided sign test over the questions that just one of them got right gives
  p < 0.05 (6 to 0, 8 to 1, 10 to 2). Else "no difference visible". `board` against `progress` is the main comparison;
  losing it is reported as plainly as winning.

## Test 2: do tasks go worse without the knowledge entries?
8 old tasks, arm `board` of `replay_bench`, with and without the entries, twice each.

### Drawing (`pools.py tasks`, then `check`)
From the cards whose worker opened an entry back then, in the seeded order, the first 8 that pass:
- exactly one commit on the main branch; claimed after the knowledge repository began; not a merge, recheck or playbook card;
- the text does not build on an earlier card; at most 250 changed lines outside `tests/`, some of them code;
- at least one entry it opened existed when it was first claimed, and no entry of that moment names the card;
- a changed test counts as fair only when every name it uses is in the start code or the task text; at least one fair
  test, and no fewer fair than unfair ones;
- on the start code a fair test fails, on the landed code it passes (both run);
- read by hand last, before the tests are run: the text says what is wanted without another card it sends you to; the
  graded tests check the main thing asked; and they demand no wording, markup, file or field name that the text and the
  start code do not give (a message's exact words, for one). The reason for every task passed over is in `walk.md`.

Knowledge: all entries as committed at the moment of the first claim, so nothing the task itself wrote later. Start code:
the parent of the commit that landed. The worker is not told which entries were opened.

### Scoring
As `replay_bench` grades and compares: pass at the first hand-in, pass after one rework round, rework, cost, time, and its
rule for when a difference counts (7 of 8 tasks the same way and more than 10%). Also reported: whether the worker
opened an entry at all; if it did not, that pair says nothing about the entries.

What this can support is "for tasks whose worker opened an entry", never "for all tasks".

## Use
```
python tools/memory_bench/conditions.py --plan <plan> --repo <repo> --out <dir>
python tools/memory_bench/score.py ask       --questions Q.jsonl --out prompts.jsonl
python tools/memory_bench/score.py calibrate --questions Q.jsonl --out answers.jsonl
python tools/memory_bench/score.py judge     --questions Q.jsonl --answers A.jsonl --out J.jsonl
python tools/memory_bench/score.py tally     --questions Q.jsonl --prompts J.jsonl --verdicts V.jsonl
python tools/memory_bench/run_questions.py setup --repo <repo>      then dry, calibrate, answer, judge, report
python tools/memory_bench/pools.py export    --repo <repo> --pool <checked> --take <ids> --out tasks.json
```
Read the board copy with `AB_BOARD_TRANSPORT=inproc`, so that `ab` reads the copy itself and starts no board service.

`run_questions.py` runs Test 1 (its docstring says how; it goes on where it stopped). A session may read inside its own
folder only: `readonly_hook.py` decides for the shell, Claude Code for the rest; what named another place is counted.
