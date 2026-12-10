---
order: 410
brief: "Audit: review this family's own project or paper with expert's one-command audit"
button: Audit
default: off
input: What to audit (optional: an arXiv id, a paper text file, or a project folder and what it is about)
stale_if: expert's audit command (D:/expert/review/run.py audit) is gone or its exit codes change, or no family has turned Audit on (policy manual_skills) for 90 days (R13016, R7066-1)
when: The body of the card the Audit button (or `ab plan run <plan> audit`) posts to the family's workload; off unless the family's policy `manual_skills` names `audit`.
trigger:
  - button
---
Audit asked for by the user (the console's Audit button / `ab plan run {plan} audit`, R13016) for the plan `{plan}`. It reviews this family's own work: a paper it is about, or its own half-done project. expert's audit command does the reviewing once it is told WHAT to audit; finding that out is this card's job (R7066-1). Answer in the language of the user's typed text, else of the family's knowledge.

Step 1, find what to audit and its topic. First the text the user typed at the end of this card, if any; then this family's own records: every entry directly under `{khome}/knowledge/`, `{plan}/task_plan.md` (its goal), and the code repositories of this family (`ab code map` lists them). Work out one of:
- a paper: its arXiv id, or a page-text file (then also an id, a cutoff date YYYY-MM-DD and its title);
- a project: its code/notes folder, this plan folder `{plan}` as its plan, and a topic: a few sentences, taken from the records, on what the project claims to do.
When the records name one clear object, audit it without asking. When they name none, or several candidates that would give different reports, ask the user one question (`ab post --to user --kind request`, the candidates as options, each with the record that names it) and `ab wait` on it; an answer that still leaves the object unclear gets another such question, until it is clear. A missing topic is not a reason to ask before the checkup: see step 3.

Step 2, run it. The workspace is a new, empty folder `{plan}/_runtime/audit/<YYYY-MM-DD>-<short name>/` (it holds a snapshot copy of the project: never commit it). First run, with the arguments:

    python D:/expert/review/run.py audit <workspace> --arxiv <id>
    python D:/expert/review/run.py audit <workspace> --paper-text <file.txt> --arxiv <id>          (or --target <id> --cutoff <date> --title <title>)
    python D:/expert/review/run.py audit <workspace> --project <folder> --plan {plan} --title <name> --topic "<topic>"    (or --topic-file <file>; no topic: leave it out)

Every later run is only `python D:/expert/review/run.py audit <workspace>`. Exit codes: 0 the report `<workspace>/report.md` is written; 3 AI tasks wait: it lists each task file and the file each must write; do what each task says (yourself, or a subagent for a long one), then run again; 1 a check failed: read the message, fix what you gave it (a wrong path or id) and run again, else report the failure as the result; 2 usage: fix the arguments; 4 the OpenAlex budget is used up: hand in what is done and say the search part must be run again later with the same command. The command makes no paid model call; it only reads the project.

Step 3, a project with no topic (R13016 Q18): run the checkup without one first; the checkup needs no topic and its report says the search for prior work was skipped. Then ask the user for the topic (one question, its body the checkup's main findings and what the records said about the goal) and `ab wait` on it. With the answer: set `topic` in `<workspace>/audit.json` to it (Edit) and run the later-run command again; the checkup is not redone, only the search for prior work runs and the report is rewritten.

Hand in: the conclusion is the report's verdict in one line; explain gives its findings in plain words (the most serious first, each with where it is in the project or paper), what was not checked and why, and the report's path in a code block. The audit changes nothing in the project; a fix it suggests is a new card only when the user asks for it.
