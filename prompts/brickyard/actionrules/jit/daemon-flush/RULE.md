---
order: 340
brief: what to write down before handing off (the flush step)
stale_if: the rotate message no longer has a flush step, or in the last 10 rotations the rotating instance wrote no board note on its held items and committed no knowledge/findings during the flush (nothing left to save)
watch: [brickyard:src/brickyard/daemon/briefs.py#flush_step, brickyard:src/brickyard/daemon/briefs.py#rotate_text, brickyard:src/brickyard/knowledge.py#write_pointer]
class: interface
when: Not a message of its own. It is step 1 (`{flush}`) of the daemon's rotate message.
trigger: daemon rotate
---
Flush: {if knowledge}new knowledge: record {knowledge-pointer}; {end}{if findings}put new findings in findings.md (update the existing entry on the same point) and {end}record your progress on the board (`ab note <id> --text "…"` on the items you hold).
