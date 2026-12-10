---
order: 410
brief: "Audit: review this family's own project against its goal with expert's one-command audit"
button: Audit
default: off
input: Optional: narrow or correct the topic (e.g. only one sub-module). To audit a paper or another topic, use expert's audit command directly instead.
stale_if: expert's audit command (D:/expert/review/run.py audit) is gone or its exit codes change, or no family has turned Audit on (policy manual_skills) for 90 days (R13016, R7066-1, R13195)
when: The body of the card the Audit button (or `ab plan run <plan> audit`) posts to the family's workload; off unless the family's policy `manual_skills` names `audit`.
trigger:
  - button
---
Audit asked for by the user (the console's Audit button / `ab plan run {plan} audit`, R13016) for the plan `{plan}`. It audits only this family's own project against what the family says it is for (R13195): the object is this family's code repository and this plan; the topic comes from the family's own records. A paper or any other topic is not audited here: that is expert's command run directly (or a card to the expert family). Answer in the language of the user's typed text, else of the family's knowledge.

Step 1, the object and the topic. The object: this family's code repository (`ab code map` lists it) and this plan folder `{plan}`. The topic: write it yourself in a few sentences, from `{plan}/task_plan.md`'s Goal and the entries under `{khome}/knowledge/` that state the project's positioning or claims (not the how-to entries); do not ask the user for it. Text the user typed at the end of this card only narrows or corrects that topic (e.g. one sub-module); if it names a paper or an unrelated topic instead, say in the result that the button audits only this family's project and give the direct command for the rest. Ask the user (`ab post --to user --kind request`, the repositories as options) only when the family has several code repositories and the Goal does not say which one this is about; then `ab wait` on it.

Step 2, run it. The workspace is a new, empty folder `{plan}/_runtime/audit/<YYYY-MM-DD>-<short name>/` (it holds a snapshot copy of the project: never commit it). First run:

    python D:/expert/review/run.py audit <workspace> --project <repository> --plan {plan} --title <name> --topic "<topic>"    (or --topic-file <file> for a long topic)

Every later run is only `python D:/expert/review/run.py audit <workspace>`. Exit codes: 0 the report `<workspace>/report.md` is written; 3 AI tasks wait: it lists each task file and the file each must write; do what each task says (yourself, or a subagent for a long one), then run again; 1 a check failed: read the message, fix what you gave it (a wrong path) and run again, else report the failure as the result; 2 usage: fix the arguments; 4 the OpenAlex budget is used up: hand in what is done and say the search part must be run again later with the same command. The command makes no paid model call; it only reads the project.

Hand in: the conclusion is the report's verdict in one line; explain gives the topic you used (so the user can correct it next time in the typed text), its findings in plain words (the most serious first, each with where it is in the project), what was not checked and why, and the report's path in a code block. The audit changes nothing in the project; a fix it suggests is a new card only when the user asks for it.
