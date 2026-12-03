---
order: 193
brief: an item the worker sorts itself (no modify line, or the item is not known yet)
stale_if: the last 30 items posted by the user all carry the modify field, or done items stop showing items mis-sorted (R843, R1446)
part: step
trigger: start
if:
  - no handoff
  - modify none
---
Before you act, sort the item (R843): (a) a question: answer it in --result, change no code, `ab done <id> --qa`{if knowledge}; take a current state or settled fact from knowledge/ (`knowledge find`), not from the thread context `ab show` injects (may be stale){end}; asked why something is stuck or not done: also post a card (`--parent <id>`) that fixes the cause and shows it on the console; (b) it needs the user's decision, and only these do (R1446): {needs-user}: post the options to the user (`ab post` prints how to wait); (c) everything else, technical choices included: decide, do it, write the choice and why in --result.
