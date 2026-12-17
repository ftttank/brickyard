The words goalcheck.py gives an instance. How this file is written: prompttext.py.

@@ done.row
class: interface
watch: [#done_message, #at_done]

  task_plan.md:{n} ({section}) touches {hits}: {line}{if cut}…{end}

@@ done
class:
  - habit: "Read each line against what you changed"
  - wish: "The Goal and Direction are the user's ... do not edit it; post the line and the rewrite you propose to the user"; what the line keeps and what goes into a knowledge entry
  - interface: the rest
watch: [#done_message, #at_done]

{item_id} changes code that the plan's Goal / Direction describes (R13319):
{shown}
Read each line against what you changed. The Goal and Direction are the user's (R13315): when a line no longer holds, do not edit it; post the line and the rewrite you propose to the user (`ab post --to user --kind request --parent <this card>`: how it is done now goes into a knowledge entry with an anchor, the line keeps intent and limits) and name that card in explain. When every line still holds, send the same command again.
