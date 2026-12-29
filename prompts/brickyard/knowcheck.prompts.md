The words knowcheck.py (the commit check of a knowledge repository) gives an instance. How this file is written: prompttext.py.
Every line the hook prints starts with the mark: knowtrees.land tells a refusal by it.

@@ skill.package-name
class: interface
watch: [#_skill_problems]

{rel}: `{topic}` is also a skill of the brickyard package: give the family's own skill another name

@@ skill.twice
class: interface
watch: [#_skill_problems]

{rel}: the skill `{topic}` is also at {others}: one folder per topic

@@ broken
class: interface
watch: [#main, #MARK]

{mark}: the check itself failed ({e}); not checked

@@ refused
class: interface
watch: [#main, #MARK, brickyard:src/brickyard/daemon/knowtrees.py#land, brickyard:src/brickyard/actionrules/__init__.py#load]

{mark}: {hook} refused: fix these and commit again (a knowledge entry: `ab plan knowledge rules <plan folder>`; a skill file: its front matter is described at the top of src/brickyard/actionrules/__init__.py in the brickyard repository)

@@ hook-script
class: interface
watch: [#script, #MARK, #main]

#!/bin/sh
# brickyard: knowledge repository check (R11968-3). Written by the daemon (brickyard.knowcheck.install);
# an edit here is overwritten.
PY='{py}'
SRC='{src}'
if [ ! -f "$PY" ] || [ ! -d "$SRC/brickyard" ]; then
  echo "{mark}: $PY or $SRC/brickyard is gone: not checked" >&2
  exit 0
fi
PYTHONPATH="$SRC" exec "$PY" -m brickyard.knowcheck "$(basename "$0")"{nl}
