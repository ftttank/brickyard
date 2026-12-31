# replay_bench: the same old tasks, worked several ways

Replays finished tasks of this repository in throw-away copies, once per way of working ("arm"), and grades each
with the tests that landed with the original change. Results are **preliminary**: few tasks, one repository, one
machine.

**This file was written and committed before any graded run.** A change to the metrics, the rules of the game or the
verdict rules after that is a new commit that says why; runs made before it are reported under the old text.
`bench.py` writes the commit of this folder into every run record (`bench_commit`).

## Arms
| arm | what runs |
|---|---|
| `board` | a brickyard family of its own (board, daemon, merge queue) on a pinned copy of brickyard; `--workers N` = the workload's Max |
| `lead` | one long `claude -p` session that gets every step as its next message and may dispatch sub-agents (`Agent`), at most N at once; it lands the work itself |
| `fresh` | a new `claude -p` session per step (or task); the only memory is `PROGRESS.md` in the repository |

Same in every arm: model and effort (`common.MODEL`, `common.EFFORT`), the tool list, allow and deny rules
(`common.TOOLS`, `ALLOW`, `DENY`), permission mode, the start commit, the task text, the rules text (`common.RULES`),
the gate, and who answers questions (nobody: a question gets `common.NO_ANSWER`). No MCP servers and no web in any arm.
What differs is the way of working only: the brief and hooks brickyard gives its workers belong to the `board` arm.
`board --knowledge DIR` starts the family with those knowledge entries; without it the folder is empty.

## One run
1. A clone that holds the start commit and its ancestors, nothing later. Hidden tests and answers stay in the
   reference repository, which no arm is told about.
2. Chain: step k is handed over after step k-1 was handed in and graded. Independent tasks: all at once.
3. **Gate**, the same program for every arm (`grade.run_gate`): the suite of the start commit, minus the tests that
   already failed there, in the python and the bare environment the tasks were picked with. What fails is run once more by
   itself and is red only when it fails again (`flaky` counts the rest).
   `board`: the merge queue runs it before landing. Other arms: the bench runs it on `master` after the hand-in. Red =
   it goes back to the arm with the failing test names (a *bounce*, at most 3 per hand-in).
4. **Grading**: `master` is copied, the hidden test files are put over it, and the listed tests run. A step passes when
   every `fail_to_pass` test passes and no `pass_to_pass` test fails.
5. **Rework**: a step that fails gets one round more with the names of the failing hidden tests (not their code), then
   is graded again. First and final result are both kept.

## Metrics
| metric | definition |
|---|---|
| pass (first) | steps that pass at the first hand-in / all steps. Not handed in in time = not passed |
| pass (final) | the same after the rework round |
| rework | bounces + rework rounds, per step |
| cost | USD at list price: per session the **last** `result` event of its `turn-N.jsonl` files (`total_cost_usd`; it is cumulative and includes sub-agents through `modelUsage`), summed over all sessions of the run, merge repairs and rework included. A process started again with `--resume` counts from zero (measured: what it spent before the kill is not in its results), so each process of a session is added. Work after a process's last result (it was killed) is priced from its messages with `meter.PRICES` and reported apart as `usd_estimated` |
| tokens | the four token kinds of `modelUsage`, same scope |
| wall time | first hand-over to last first-time hand-in landed; grading time is not in it, gate time is |
| questions | questions to a person; each means the arm would have waited |
| recovery (kill runs) | tasks handed in without the bench's help after the kill; cost and wall time over the un-killed runs of that arm; outside restarts needed |

Time limits: 90 minutes per chain step, 5 hours per batch of independent tasks. What is missing then is "not passed".

## Verdicts, fixed in advance
A difference counts only when **both** hold: the paired geometric mean ratio is off by more than 10% (pass rate: 10
percentage points), and at least 5 of 6 chains (3 of 3 lines, 7 of 8 tasks) point the same way. Else: "no difference visible". Pairs
are means over the repetitions. A cheaper or faster arm whose first pass rate is more than 10 points lower did **not**
win: it is reported as "cheaper but worse". Losses are reported like wins.

- **Lines stand in for chains.** The rule for chains gave none, so experiment `chains` runs the 3 lines of 3 steps each.
  Three equal directions come up by chance one time in four, so a win over the lines is only ever written as "points that
  way, preliminary", with the three pairs shown.
- **Chains (cost and quality).** `board` against `lead` and against `fresh`, separately. Losing on cost to `fresh` with
  equal quality means: what saves money is the fresh session, not the board.
- **Parallel (8 tasks).** Speed-up S(N) = wall time of 1 worker / wall time of N. "Parallel pays" = S(4) >= 2 and
  S(8) > 1.1 x S(4). "Cost does not grow with workers" = cost(8) / cost(1) <= 1.15; rework per task likewise. Only two
  repetitions, and cost and time belong to a batch, not to a task: batch numbers are shown raw, and only the pass
  result is compared task by task.
- **Scaling (16 tasks, 16 workers) against 8 with 8.** Holds when wall time <= 1.25 x and cost <= 2.3 x.
- **Kill.** At half the median wall time of the same arm's un-killed runs, `board`: half of the live workers (rounded
  up, in order of instance id) are killed with their process trees; `lead`: the main session's process tree. `lead` is
  started again at once with `--resume` and one line saying it was interrupted (counted as one outside restart);
  `board` gets no help. Compared: tasks finished, extra cost, extra time, outside restarts.
- **Knowledge on / off.** Same tasks and arm `board`. The claim it can support is only "for tasks whose worker opened
  an entry back then".

## Runs that do not count
Void, kept as `<run>.void-N` with the reason, and made again (at most 3 times): the usage limit was hit; the bench or the
machine failed; a worker read what it must not (`leak`: the real repository, the reference repository, the real plan
folders, a later brickyard source). A run is never void because of its score.

No run starts at 80% of the 5-hour window or more, or when its estimate would take the window past 95%: `bench.py`
exits with 75 and prints when the window resets. Nor does one start while other work takes more than half of the CPU
or free memory is under 2 GB + 0.5 GB per worker (75 as well): wall times taken on a full machine say nothing. CPU and
memory at the start and the end are in each record; a run whose end shows a full machine keeps its cost and pass
results, and its wall time is reported with that remark. A finished run is never made again. Dry runs carry `dry: true` and
enter no result.

`run --wait` stays and tries again every 10 minutes instead of exiting with 75 (12 hours at most). `run --cap USD` exits
with 76 before a run once finished runs plus the estimate of the rest pass that sum. Neither touches a metric or a verdict.

## Changes after the first graded runs
- **R19909, before any graded `board` run: missing names added to `interface` in 4 of the 9 line steps** (L1.1, L2.3,
  L3.1, L3.3). `lead` and `fresh` had each done line L1 once, and both failed the same tests of L1.1 because these ask for
  names no text gave (`Conn.took`, `svc-snap`). `select_tasks.interface` leaves a name out when the word stands anywhere
  in the start code, even in a comment. All 9 steps were then read by one rule: a name, key, value or format that a hidden
  test needs and that cannot be known from the text is added, for every arm; never a cause or a way to fix it. Steps whose
  tests ask for behaviour only stay as they were, also L1.2 and L1.3, which both arms had failed at first hand-in.
  The line is now `L1b` and all its runs are made anew; the two finished `L1` runs are shown apart by `report` and enter
  no comparison. The additions were written by hand by someone who had seen those two runs. Metrics, grading and verdict
  rules are unchanged. The first task data is kept as `tasks-first-text.json`.
- **R20016, before any graded `board` run:** a merged card that waits only for a restart counts as landed.
- **R19912, before any `parallel` or `scale16` run: `interface` completed in 10 of the 16 independent tasks** (I1, I2, I4,
  I6 to I11, I16). All 16 hidden tests were read against the text. The rule is wider than for the lines, because two line
  steps had still failed on something no text said (L1.1, L3.3): besides names, keys and formats, a behaviour that a
  hidden test asks for and that neither the text nor the start code tells is added as a requirement, for every arm. In I6
  and I8 the user had decided it in another card; the text of I7 asks an open question, and the tests check one answer to
  it. These three tasks are therefore more specified than they once were. No cause and no way to fix it is given, but in I8
  what the unseen card R4438 looked like is. I3, I5 and I12 to I15 stay as they were. Written by hand, by someone who had
  read the original changes of I4, I6, I7 and I8. The kill runs use the same texts.
- **R20257, after `parallel` board runs had been made:** a card whose work another card took along, and that waits only
  for that one, counts as landed with it. Before, such a run waited out its 5 hours and gave two tasks a round of rework
  for nothing.
- **R21381, the five finished `parallel` board runs of before that fix, mended from their own boards** (board1-r1,
  board4-r1, board4-r2, board8-r1, board8-r2). In each, the worker of I2 did I4 and I7 as well. `landed_s` of these two is
  now the moment I2 landed; `first.pass` is true (every hidden test had passed, they were marked down only as not landed);
  `rework` is 0; `wall_s` is the first round's, not 5 hours. `usd` holds the first round only, and what the needless rework
  cost stands apart as `usd_wasted_rework` (it counts against the budget, not against the arm). In
  board4-r2 `bounces` went from 2 to 1: the other one was in the rework. `tokens`, `sessions` and `flaky` still hold the
  rework. The records as they were: `run-before-R21381.json` beside each. board1-r2 was stopped, is void, and is made anew.
- **R19912, after all 8 `parallel` runs, before `scale16`: a test that fails once and passes when run again no longer
  bounces a `board` branch.** That was the rule all along ("One run", 3). But `gate_run.py`, green after the second run,
  still printed the `FAILED` lines of the first, and brickyard's merge queue goes by the text as well as by the exit code:
  it sent the branch back and the arm spent a repair session on a test that had nothing to do with the task. `lead` and
  `fresh` have no merge queue, so only `board` could lose by it. Now the output is that of the second run, and the gate is
  always the bench's own file, not the one of the pinned version. Two runs were hit, and are void (`bench`) and made anew:
  board8-r1 (2 bounces) and board4-r2 (1). Their numbers are still shown beside the new ones, because runs of one arm
  only are made again. The other runs of `parallel` and all of `chains` had no such bounce. `bench.py void` is new.
- **R21502, after the first `scale16` run (void, `bench`): the user's side of a `board` run now tells the board that the
  restart happened** for a card that is merged and waits for one (`user_side.py restarted`). A run restarts nothing, so
  such a card never closed; the bench only counted it as landed (R20016), and a card the board had put after it never
  started: 15 of 16 tasks were on the trunk, and the run would have waited out its 5 hours. Now the card closes by the
  board's own rules, and so do the ones that wait for it; the two special cases in `is_landed` (R20016, R20257) are gone.
  Only merged cards are let go. A card that asked to be resumed after the restart (3 of the 4 cards of chains-board4-L1b-r2,
  none in the other runs) now gets that last round, as on a real board, and lands after it: its cost and time count, which
  they did not in the runs made before. No metric or verdict changed.
- **R19914, before any `knowledge` run: `interface` written for 4 of the 8 knowledge tasks** (R13379, R15349, R16636,
  R16676), by the same rule as R19912 and the same for runs with and without the entries; the other 4 texts say what their
  tests ask. In R16636 the text leaves open which cards count as the member's own, and the tests check one answer to it.
  Written by hand, by someone who had read the original changes; no cause and no way to fix it is given. The first task
  data is kept as `tasks-first-text.json`.
- **R19914, before any `knowledge` run: the 16 runs with the entries are made before the 16 without**, not in turns: the
  user wants the exam of a new version early, and it needs the first ones only. So the two halves are hours apart; a
  difference in wall time between them may be the machine's, and is reported with that remark. Each run record now also
  names the entries its workers opened (`entries_opened`).
- **R19914, after the 16 `knowledge` runs with the entries, before any without: two faults of the grading mended, and those
  runs graded again** (`bench.py regrade`). The knowledge tasks were picked by `tools/memory_bench` in one environment and
  graded here in another, and nobody had put the original changes through this grading. (a) The temp folder of the hidden
  tests lies in the plan's own git repository, so a test that needs a folder outside any repository failed (R13379): git
  now stops at the copy's home. (b) `src` of the copy was not on the path, so a test file that does not set it itself could
  not even be imported (R14001). `bench.py check` now grades every original change; run it before an experiment. The other
  experiments are not touched: their tasks were picked with this very grading. When a first hand-in now passes, its rework
  was needless and is taken out as in R21381 (`rework` 0, `usd_wasted_rework`); records as they were: `run-before-regrade.json`.
  `knowledge-board1-know-R16261-r1` slept with the machine through its time limit (9 hours); what it handed in is graded as
  handed in in time (`--slept`), its wall time says nothing.
- **R19914, at the same moment, so with the 16 results known: the cost is also shown split.** A trial board that starts with
  entries posts a card of its own to cross-check them, once per new board; that is about half of what a run with entries
  cost, and none of it is work on the task. `cost` stays the metric and holds everything; `cost on the task itself` stands
  beside it (`upkeep_usd` is the difference). `entries_opened` no longer holds what the cross-check opened.
- **R19914, after all 32 `knowledge` runs: `report` counts an entry as opened only when the run's own knowledge folder
  holds it.** By the path alone, runs without entries counted too (a RULE.md of the code, a
  file that was not there). No metric or verdict changed.

## Not measured
Effects over months against another setup; several machines; other systems of this kind; other people's projects.
Tasks come from one repository's own history, picked by `select_tasks.py`; its tests were written with the original
change, so names they rely on are handed to every arm as `interface`.

## Use
```
python tools/replay_bench/bench.py check chains [--only L1.1]  # does the grading pass the original changes?
python tools/replay_bench/bench.py plan  chains            # the runs of an experiment, done or not, with estimates
python tools/replay_bench/bench.py run   chains [--max 1] [--wait] [--cap 230]  # makes the missing ones, one after another
python tools/replay_bench/bench.py report chains
python tools/replay_bench/bench.py one --arm board --tasks I1 --workers 1
python tools/replay_bench/bench.py void parallel-board8-I8-r1 --why "..."  # the bench spoiled this run: made again by `run`
python tools/replay_bench/bench.py clean                   # after a bench was cut off: ends what its run still runs
```
`one` makes a dry run. Experiments: `chains`, `parallel`, `scale16`, `kill`, `knowledge` (`bench.experiment`). Task data
(`tasks.json`) holds card texts, so it lives in the plan folder and never in this public repository; runs live under
the plan's `_scratch/rb`.
