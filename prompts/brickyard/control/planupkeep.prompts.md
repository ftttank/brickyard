The words planupkeep.py gives an instance. How this file is written: prompttext.py.

@@ index-note
class: interface
watch: [#compact_index, brickyard:src/brickyard/control/planupkeep.py#run_archive]

Moved to `progress_archive.md` (not read on resume; grep it when you need this history). One line per month: first … last date archived.

@@ budget.fact
class: interface
watch: [#request_budget, #_section_sizes]

{file} is {kb}KB; largest sections: {sections}

@@ budget
class:
  - wish: "append, never delete"; "Do not edit progress.md (its `(board log)` blocks included) or the Goal/Direction/Workloads"
  - habit: "If the command failed, fix the cause"; "or say what has to stay and why"
  - interface: the rest
watch: [#request_budget, #run_archive, brickyard:src/brickyard/plan.py#archive_main, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

{facts}. Budget {limit}KB. Reconcile already moved the old board-log lines out and ran the archive command (rc {rc}; log `{fam}/_runtime/plan_upkeep.log`), and that was not enough (R1499). If the command failed, fix the cause. If it ran, it kept the 3 newest completed phases and up to 3 of the newest dated sessions: `ab plan archive "{fam}" --keep 1` moves more of them out. Still over: in task_plan.md, shorten completed phases and move stale sections to `{fam}/task_plan_archive.md` (append, never delete). Do not edit progress.md (its `(board log)` blocks included) or the Goal/Direction/Workloads. Done when every file is within budget, or say what has to stay and why.

@@ budget.title
class: interface
watch: [#request_budget]

{files} still over {limit}KB after archiving

@@ trim
class:
  - habit: "Merge entries on the same point instead of keeping both"; "say which entries you kept and why"
  - wish: "Do not touch task_plan.md"
  - interface: the rest
watch: [#request_trim]

findings.md is {kb}KB, over the {limit}KB budget (reconcile checks it every tick; R727). Read `{path}`; for each `###` entry whose `Keep while:` no longer holds, or that another entry supersedes, move it out with the plan archiver: `ab plan archive "{family}" --invalidate "<exact ### heading line>||<reason>"` (one --invalidate per entry; the script appends it to findings_archive.md with the reason, never deletes). Merge entries on the same point instead of keeping both. Do not touch task_plan.md. Done when findings.md is under the budget, or when nothing more can go: say which entries you kept and why.

@@ trim.title
class: interface
watch: [#request_trim]

findings.md over budget ({kb}KB > {limit}KB): archive stale entries
