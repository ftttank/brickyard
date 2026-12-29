The words planinit.py (`ab plan init` / `ab plan adopt`) writes into a new plan, which an instance reads there. How this file is written: prompttext.py.

@@ manual-note
class: interface
watch: [#manual_note, #workloads_row, #setup, brickyard:src/brickyard/daemon/power.py#_drop_manual_note]

manual mode (ab plan adopt, R1536): no daemon; sessions run ab inbox/claim/done as this workload

@@ findings-pointer
class: interface
watch: [#setup, brickyard:src/brickyard/plan.py#knowledge_lint]

# Findings
Kept in `knowledge/` (one file per entry, front matter `title:` and `anchor:`). Check with `ab plan lint <plan_dir>` before committing.{nl}

@@ blank.goal
class:
  - wish: written from a user-decided item
  - interface: the rest
watch: [#_sections_blank]

<!-- one paragraph: what done looks like (written from a user-decided item) -->{nl}

@@ blank.direction
class:
  - wish: each citing its item
  - interface: the rest
watch: [#_sections_blank]

<!-- rules still in force that need judgment, each citing its item -->{nl}
