---
order: 35
brief: before the first code change: root cause first
stale_if: the hook no longer gives it before the worker's first change to a file outside the plan folder (PreToolUse), or the cause gate (`ab cause`, causegate.py) is removed (then step 2 and the not-a-fix line name a command that is gone), or the user still has to say "no patches / fix it at the source" or "still wrong" a third time on one card after it is given (R9975, R12148)
watch: [brickyard:src/brickyard/causegate.py, brickyard:adapters/claude_code/action_rules_hook.py#outside_plan]
class:
  - wish: no fix without its root cause, fixed at the source; the line "Stop line"; in 1, which reproductions stay as tests (the user in R19916, R19945)
  - habit: 3, 4 and the list of thoughts after "Stop and go back to step 1"
  - interface: `ab cause` and what the gate asks for
when: Before the worker's first change to a file outside the plan folder (runtime hook), so the cause is found before the code is touched, not written up after (R12148). Adapted from the systematic-debugging skill of obra/superpowers; step 4 from Anthropic's prompting best practices.
head: You are about to change code. Before this edit
trigger:
  - PreToolUse Edit,Write,MultiEdit path outside-plan
---
Root cause first (R12148): no fix without a root-cause investigation. If this change fixes something that is wrong (a bug, a failing test, a user's "still wrong"), do these in order, and do not edit until the step before is done:
1. Read what failed, in full (the error, the log line, the board item), and reproduce it: a command, or a temporary test in the repo's tests folder, that fails now. A fix without a failing reproduction is a guess. After the fix run it again; once it passes, delete the temporary test before the commit (R19888-5). Only the reproduction of a fault that set off an automatic rollback is committed and stays. An existing test that expected the wrong behavior is corrected.
2. Trace back to the source: from the wrong value, ask where it came from, then where that came from, up to the first place that decided wrong; fix it there, not where the symptom shows. Record what you found with `ab cause` (which judgment was wrong, who first knew the right answer, why it did not reach the judgment, what the fix lets you delete, the reproduction); the cause gate refuses the edit until then. If the source cannot be changed (it is in someone else's system), say that the change is a patch and why; the user decides.
3. One hypothesis at a time: "I think X because Y", then the smallest change that tests it. If it does not hold, undo it and go back to step 1; never stack another fix on top.
4. The solution is right for every valid input, not only the case at hand: no special case or hard-coded value to make a test pass. If a test itself is wrong, say so instead of working around it.
Stop and go back to step 1 when you catch yourself thinking: "quick fix for now, look into it later"; "just try changing X and see"; "it's probably X, let me fix that"; "add one more check / fallback / retry / special case so it cannot happen"; "I don't fully understand it, but this might work"; "one more fix attempt" after one already failed. "No root cause found" is almost always an investigation not finished.
Stop line: when the user says the same thing is still wrong for the second time, do not change code again: go back to step 1 with what both rounds missed, or ask the user (`ab post --to user`) whether the design itself should change.
Not a fix (a new feature, a rename, a text the user asked for): `ab cause <id> --not-a-fix "<why>"`; steps 1-3 do not apply, step 4 does.
