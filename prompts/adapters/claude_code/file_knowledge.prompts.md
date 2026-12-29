The words file_knowledge.py gives an instance. How this file is written: src/brickyard/prompttext.py.

@@ stale-note
class:
  - habit: compare the entry with the code sentence by sentence; code not read, leave it, rely on it with care
  - interface: the rest (what the mark means, stamp and commit)
watch: [#_knowledge]

(stale): since the entry was stamped, the code it is about changed, a name it uses was renamed, or its date passed. If you read that code this turn, compare the entry with it sentence by sentence: still right, stamp it (`ab plan knowledge stamp "<plan>" knowledge/<file>`: that commits the check; nothing else to commit); wrong, rewrite it (then commit and stamp it as the knowledge rules say). Did not read that code: leave it, rely on it with care.

@@ recheck
class: interface
watch: [#recheck_lines]

[brickyard] Pending recheck on {target}: each card below changed this file and closed; the daemon will post a recheck card that judges that change by its old result. If your change makes what it counts meaningless, withdraw it (`ab recheck cancel <id> --reason "<why>"`); if it still means something but you change its premise, say so in your result (name the card):

@@ recheck.row
class: interface
watch: [#recheck_lines]

- {id} ({title}){on}: counts "{recheck}"

@@ entries
class: interface
watch: [#_knowledge]

[brickyard] Knowledge entries on {target} (files under {kd}/; each named once per instance; read the ones that fit):

@@ entries.stale-tag
class: interface
watch: [#_knowledge]

{_}{_}(stale)

@@ entries.watching
class: interface
watch: [#_knowledge]

- {name} (watches it) — {title}{tag}

@@ entries.more
class: interface
watch: [#_knowledge]

- {more} more on parts of it or watching it, not matching your task: `ab plan knowledge find "{plan}" {target}`
