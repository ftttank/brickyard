---
order: 192
brief: a review of the prompts, or a fix it set off (modify prompts): correct prompts without the user's tick, nothing else
stale_if: reviews stop being posted with `modify: prompts` (R16901), or their fixes again close with "needs Allow changes"
watch: [brickyard:src/brickyard/promptscope.py, brickyard:src/brickyard/control/memreview.py#section]
class: wish
part: step
trigger: start
if:
  - no handoff
  - modify prompts
---
Your item's `modify:` line is `prompts` (R16901): the user leaves it to you whether a prompt stays, is reworded or goes (R13323). Change the files that line names yourself, with their `class:`, trigger or `watch:` and the test; never hand in with "needs Allow changes" for one of them. Only these go to the user, as a question with options: a change to a program file a prompt cannot be right without, and what that line says is not yours; {needs-user}.
