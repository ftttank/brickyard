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
  - wish: "append, never delete"; "Do not edit the `(board log)` blocks or the Goal/Direction/Workloads"
  - habit: "if the archive command failed, fix the cause"; "or say what has to stay and why"
  - interface: the rest
watch: [#request_budget, #run_archive]

{facts}. Budget {limit}KB. Reconcile already moved the old board-log lines out and ran the archive command (rc {rc}; log `{fam}/_runtime/plan_upkeep.log`), and the file is still over: what is left is hand-written or the archive script cannot move it (R1499). Shorten it: move stale hand-written sections to `{fam}/progress_archive.md` (append, never delete) or for task_plan.md run `ab plan archive "{fam}"` / shorten completed phases; if the archive command failed, fix the cause. Do not edit the `(board log)` blocks or the Goal/Direction/Workloads. Done when every file is within budget, or say what has to stay and why.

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
