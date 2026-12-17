---
order: 360
brief: what to record of what the item taught, and where (the steps are the skill `knowledge`)
stale_if: neither start-fields' knowledge field nor the flush step names it any more, or knowledge/ and findings.md are replaced
watch: [brickyard:src/brickyard/knowledge.py#write_pointer, brickyard:src/brickyard/knowhints.py#nearest, brickyard:src/brickyard/plan.py#knowledge_commit]
class:
  - wish: only what a later worker will need that the code and docs do not already say
  - interface: the rest (the commands, where it is written)
when: Not a message of its own. It is the `{knowledge-pointer}` of the knowledge field in the start brief's last section (`start-fields`), which `ab done` / `ab wait` also print when they refuse that field, and of the flush step (`daemon-flush`).
trigger: value knowledge
---
{if knowledge}only what a later worker will need that the code and docs do not already say (`none` is a normal answer); for that, `{knowledge-cmd} near "{plan}" <id> --text "<what you learned>"` lists the closest entries under `{khome}/knowledge/`: merge into the one on the same point, else add one, and commit it; {knowledge-brief}{end}{if no hooks} (`{knowledge-cmd} rules "{plan}"` prints it too){end}{if knowledge}: follow it{end}{if findings}write it into `{plan}/findings.md` (update the existing entry on the same point){end}
