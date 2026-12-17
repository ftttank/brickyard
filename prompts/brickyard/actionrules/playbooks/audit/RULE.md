---
order: 410
brief: "Audit: review this family's own project against its own written claims with expert's one-command audit"
button: Audit
default: on
input: Optional: one sub-module (its folder) to audit only that. To audit a paper or another topic, use expert's audit command directly instead.
stale_if: expert's audit command (D:/expert/review/run.py audit) is gone, or its options or exit codes change (R13016)
watch: [brickyard:src/brickyard/plan.py#post_manual]
class:
  - wish: it audits only this family's own project and changes nothing in it; what the result tells the user
  - interface: the rest (the workspace, the command, its exit codes)
when: The body of the card the Audit button (or `ab plan run <plan> audit`) posts to the family's workload; on for every family by default (R13232).
trigger:
  - button
---
Audit asked for by the user (the console's Audit button / `ab plan run {plan} audit`, R13016) for the plan `{plan}`. It audits only this family's own project (R13195): the object is this family's code repository and this plan, and what is checked is the claims the project itself has written down (README, docs, results, knowledge notes), which the command's first AI task takes from it; there is no topic to write. A paper or any other topic is not audited here: that is expert's command run directly (or a card to the expert family). Answer in the language of the user's typed text, else of the family's knowledge.

Step 1, the object: this family's code repository (`ab code map` lists it) and this plan folder `{plan}`. Text the user typed at the end of this card only narrows it: for one sub-module, give that folder as `--project`. If it names a paper or an unrelated topic instead, say in the result that the button audits only this family's project and give the direct command for the rest. Ask the user (`ab post --to user --kind request`, the repositories as options) only when the family has several code repositories and the Goal in `{plan}/task_plan.md` does not say which one this is about; then `ab wait` on it.

Step 2, run it. The workspace is a new, empty folder `{plan}/_runtime/audit/<YYYY-MM-DD>-<short name>/` (it holds a snapshot copy of the project: never commit it). First run:

    python D:/expert/review/run.py audit <workspace> --project <repository> --plan {plan} --title <name>

Every later run is only `python D:/expert/review/run.py audit <workspace>`. Exit codes: 0 the report `<workspace>/report.md` is written; 3 AI tasks wait: it lists each task file and the file each must write; do what each task says (yourself, or a subagent for a long one), then run again; 1 a check failed: read the message, fix what you gave it (a wrong path) and run again, else report the failure as the result; 2 usage: fix the arguments; 4 the OpenAlex budget is used up: hand in what is done and say the search part must be run again later with the same command. The command only reads the project. Its one paid model call is the pre-screen of the papers it found (made when a TYPESAFE_API_KEY can be read); its `pre-screen:` line prints the cost: name it in explain.

Hand in: the conclusion is the report's verdict in one line; explain gives what was audited, its findings in plain words (the most serious first, each with where it is in the project), what was not checked and why, and the report's path in a code block. The audit changes nothing in the project; a fix it suggests is a new card only when the user asks for it.
