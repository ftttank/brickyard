---
order: 200
brief: close the item, check the result first, record what it taught
stale_if: the daemon closes an item by itself when its worker's turn ends, or the brief's last section ("Handing in the result", the skill `start-fields`) is gone
part: step
trigger: start
if:
  - no handoff
---
Do it, then hand in the result with `ab done <id>`: its fields, and what goes in each, are under "Handing in the result" at the end of this brief.
