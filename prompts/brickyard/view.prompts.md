The words view.py writes into board.md. How this file is written: prompttext.py.

@@ title
class: interface
watch: [#render_md]

# Board

@@ generated
class: interface
watch: [#render_md]

<!-- generated from board.jsonl at {at}; do not edit, use the `ab` CLI -->

@@ open
class: interface
watch: [#render_md]

## Open work ({n})

@@ open.columns
class: interface
watch: [#render_md]

| id | to | from | state | title | since |

@@ claimed-by
class: interface
watch: [#render_md]

claimed by {by}

@@ lease-expired
class: interface
watch: [#render_md]

open (lease expired)

@@ recent
class: interface
watch: [#render_md]

## Recent decisions / changes / notices

@@ recent.columns
class: interface
watch: [#render_md]

| id | kind | to | from | title | read by | at |

@@ closed
class: interface
watch: [#render_md]

## Recently closed

@@ closed.columns
class: interface
watch: [#render_md]

| id | to | state | result |
