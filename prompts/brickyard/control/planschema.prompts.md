The words planschema.py gives an instance. How this file is written: prompttext.py.

@@ retired.next-step
class: interface
watch: [#RETIRED, #check]

retired under the daemon: live state is `## Board state` in dashboard.md (`ab inbox --all`); remove the section

@@ check.version
class: interface
watch: [#check, #VERSION, brickyard:src/brickyard/plan.py#goal_problems]

plan format: task_plan.md declares {declared}; this brickyard knows only {version}, so the plan format is not checked

@@ check.twice
class: interface
watch: [#check, #KNOWN, brickyard:src/brickyard/plan.py#goal_problems]

`## {name}` appears {n} times (only the first is read)

@@ check.missing
class: interface
watch: [#check, #REQUIRED, brickyard:src/brickyard/plan.py#goal_problems]

no `## {name}` section

@@ check.empty-goal
class: interface
watch: [#check, brickyard:src/brickyard/plan.py#goal_problems]

`## Goal` is empty
