The words spechook.py gives an instance (the commit-msg hook prints them). How this file is written: prompttext.py.

@@ check
class:
  - wish: "which only changes on the user's call"
  - interface: the rest
watch: [#check, #USER_KEYS, #user_decided]

{plan}: this commit changes {what}, which only changes on the user's call (R1129). Cite in the message the item in which the user decided this, one they answered or wrote (cited: {cited}{if known}; none of them is a user decision{end}).

@@ check.none-cited
class: interface
watch: [#check, #refs]

none

@@ main.no-board-answer
class: interface
watch: [#main]

commit refused by brickyard spechook: cannot read the board: {e}

@@ main.no-board
class: interface
watch: [#main]

 (no board at {root})

@@ main.refused
class: interface
watch: [#main, #check]

commit refused by brickyard spechook: {why}

@@ hook-script
class: interface
watch: [#install, #main]

#!/bin/sh
# brickyard: check on the plan's Goal / Direction / Workloads (R1129, R17650). Written by the daemon
# (brickyard.control.spechook.install); an edit here is overwritten.
PY='{py}'
SRC='{src}'
if [ ! -f "$PY" ] || [ ! -d "$SRC/brickyard" ]; then
  echo "brickyard spechook: $PY or $SRC/brickyard is gone: not checked" >&2
  exit 0
fi
PYTHONPATH="$SRC" exec "$PY" -m brickyard.control.spechook "$1"{nl}
