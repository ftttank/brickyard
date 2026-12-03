---
order: 191
brief: an item the user authorized (modify yes) to do
stale_if: items stop carrying the modify field (R3556), or done items stop showing technical choices sent to the user (R1446)
part: step
trigger: start
if:
  - no handoff
  - modify yes
---
Your item's `modify:` line is `yes`: the user authorized changing what this family maintains (R843, R3556): do it. Only these go to the user first (R1446): {needs-user}: post the options to the user (`ab post` prints how to wait). Everything else, technical choices included: decide, do it, write the choice and why in --result.
