---
order: 250
brief: running under the daemon, and how to ask the user
stale_if: someone reads the worker's replies, or `ab post --to user` stops being how the user is asked (R574)
watch: [brickyard:src/brickyard/daemon/briefs.py#headless_rules, brickyard:src/brickyard/cli.py#_parser, brickyard:src/brickyard/board_options.py]
class:
  - wish: "Technical details are never asked"; what needs the user first
  - interface: the rest (nobody reads the replies, how the user is asked)
part: section
trigger: start
---
## Running under the brickyard daemon
- Headless: nobody reads your replies; talk only through the board and plan files. Never start, stop, resume or message other sessions (the daemon does). Time-limit any command that may not end.
- {if asks}These need the user; never do them yourself: {asks}. {end}Technical details are never asked: decide them yourself and write the reason (R13678). {if modify discuss}To ask the user: write the question with its options and your pick in your result's `explain` and hand it in; the user answers by Quoting it. No question card: nothing of yours waits half-done on the answer (R12670, R12698).{end}{if modify yes|no|none|prompts}To ask the user: `{ab} post --to user --kind request --title "<one question>" --body "<context; name the item>" --option "A|<one way to do it>|<why>" --option "B|<another way, instead of A>|<why>" --recommend A`; its output says how to go on (R574).{end}