---
order: 260
brief: the item itself
stale_if: the daemon stops pre-claiming the item and printing it into the brief
part: section
trigger: start
if:
  - preclaim
---
## Your item: {item-id} (already claimed for you by the daemon)
{item}
