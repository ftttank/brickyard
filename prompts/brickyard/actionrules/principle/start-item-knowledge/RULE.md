---
order: 270
brief: knowledge entries that may bear on the item
stale_if: the hints `knowledge find` gives stop bearing on the items (workers read none of them), or knowledge/ is replaced
watch: [brickyard:src/brickyard/knowhints.py#hints, brickyard:src/brickyard/knowhints.py#related]
class: interface
part: section
trigger: start
if:
  - preclaim
  - hints
---
Knowledge entries that may bear on it, best first (read the ones that fit; files under `{khome}/knowledge/`; every entry's title: `{ab} plan knowledge list "{plan}"`):
{hints}
