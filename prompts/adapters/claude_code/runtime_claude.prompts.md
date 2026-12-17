The words runtime_claude.py gives an instance. How this file is written: src/brickyard/prompttext.py.

@@ preferences
class:
  - wish: lessons go into the plan's knowledge/, never ~/.claude memory
  - interface: the rest
watch: [#prefs_step]

The user's preferences (lessons go into the plan's knowledge/, never ~/.claude memory): {prefs}

@@ write-rule.scratch
class: interface
watch: [#write_rule]

the plan folder's `_scratch`

@@ write-rule
class:
  - habit: no throw-away scripts or `python -c`
  - interface: the rest (the forms that pass without an approval prompt)
watch: [#write_rule]

Call tools so no approval is needed (nobody can approve; other forms are refused): each `ab`/`abx.py` call is its own Bash command (no `&&`/`;`/`|`, no `cd …` or `VAR=…` in front); git as `git -C <dir> …`; tests as `python -m pytest …` in Bash; change plan files with Edit, not a shell or script; temp files in {scratch}; no throw-away scripts or `python -c`.

@@ no-host
class: interface
watch: [#ClaudeProtocol.replies]

no host: the brickyard resident supervisor does not answer {sub} requests
