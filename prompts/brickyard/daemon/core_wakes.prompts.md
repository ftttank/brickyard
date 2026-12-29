The words core_wakes.py gives an instance: what it is woken for, the user's answers handed on to a card, and long-running
processes that ended. How this file is written: prompttext.py.

@@ wake.reply
class: interface
watch: [#WakeSteps.wakes]

reply: {id} ({title}) {verb}: {ans}

@@ wake.question-hint
class: habit
watch: [#WakeSteps.wakes, brickyard:src/brickyard/daemon/core_lib.py#_looks_like_question]

 -- reads like a question/pushback, not a decision: answer it, do not treat the line as settled

@@ wake.note-on-question
class: interface
watch: [#WakeSteps.wakes]

user note {seq} on your question {id} ({title}; first 300 characters, `ab show {id}` has the whole): {text}

@@ wake.note-on-held
class:
  - wish: handle it, and answer it in explain
  - interface: the rest
watch: [#WakeSteps.wakes, brickyard:src/brickyard/board_text.py#late_user_notes]

user note {seq} on {id} you hold ({title}; first 300 characters, `ab show {id}` has the whole): {text} -- handle it; ab done/wait need "note {seq}: <what you did>" in explain

@@ answer.none
class: interface
watch: [#WakeSteps._orphan_replies]

(none)

@@ answer.waited-on
class: interface
watch: [#WakeSteps._orphan_replies]

the question this item waited on

@@ answer.after-close
class: interface
watch: [#WakeSteps._orphan_replies]

a question about this item, answered after the item was closed

@@ answer.note
class:
  - habit: do not ask it again
  - interface: the rest
watch: [#WakeSteps._orphan_replies, brickyard:src/brickyard/daemon/core_lib.py#_reply_hint]

The user {verb} {id} ({title}), {which}, with:

{ans}

Continue this item from that answer{if no hint} (do not ask it again){end}; `ab read {id}` and name {id} in your explain.{if hint} Note (R2904/R2994): {hint}.{end}

@@ answer.also
class: interface
watch: [#WakeSteps._orphan_replies]

The user {if answered}answered{end}{if no answered}cancelled{end} {id} ({title}) with:

{ans}

Act on it with the rest; `ab read {id}`.

@@ answer.card.title
class: interface
watch: [#WakeSteps._orphan_replies]

你对 {id} 的回复：{ans}

@@ answer.card.empty
class: interface
watch: [#WakeSteps._orphan_replies]

(空)

@@ answer.card
class:
  - habit: if it is a question/pushback, answer it
  - wish: say what you changed
  - interface: the rest
watch: [#WakeSteps._orphan_replies, brickyard:src/brickyard/daemon/core_lib.py#_reply_hint]

The user {verb} {id} ({title}) with:

{ans}

Read {id} (`ab show {id}`) for what was asked. {if plan}It was a question reconcile asked about the whole plan. {end}{if no hint}Act on the answer (or, if it is a question/pushback, answer it and say what you changed).{end}{if hint}Act on it as the note below says.{end} Then `ab read {id}` and name {id} in your explain.{if hint}

Note (R2904/R2994): {hint}.{end}

@@ proc.gone-unregistered
class: interface
watch: [#WakeSteps.kept_scan]

进程 pid {pid} 已结束（{now} 发现；它没有用 `ab proc add` 登记，没有运行时长和日志）。

@@ proc.unknown
class: interface
watch: [#WakeSteps.kept_scan]

unknown

@@ proc.ended
class: interface
watch: [#WakeSteps.kept_scan]

长进程 `{label}`（pid {pid}）已结束：跑了 {ran}（自 {since}），{now} 发现；守护进程不是它的父进程，不知道退出码。

@@ proc.ended.cmd
class: interface
watch: [#WakeSteps.kept_scan]

{nl}命令：`{cmd}`

@@ proc.ended.tail
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{log} 最后几行：
```
{tail}
```

@@ proc.ended.no-tail
class: interface
watch: [#WakeSteps.kept_scan]

{nl}日志 {log} 为空或读不了。

@@ proc.restart.no-cmd
class: interface
watch: [#WakeSteps.kept_scan]

no command was recorded

@@ proc.restart.too-often
class: interface
watch: [#WakeSteps.kept_scan]

it was already restarted {n} times in the last {window}

@@ proc.restart.failed
class: interface
watch: [#WakeSteps.kept_scan]

running `{cmd}` failed: {error}

@@ proc.not-restarted
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{nl}It was registered with `--on-exit restart`, but the daemon did not restart it: {why}.

@@ proc.card.title
class: interface
watch: [#WakeSteps.kept_scan]

long-running process stopped: {label}

@@ proc.card
class: interface
watch: [#WakeSteps.kept_scan]

The long-running process `{label}` (pid {pid}, registered by {wl}/{inst} with `ab proc add --keep`) is no longer running. It ran {ran} (since {since}); noticed {now}. The daemon is not its parent, so the exit code is unknown.

@@ proc.card.cmd
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{nl}Command: `{cmd}`

@@ proc.card.tail
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{nl}Last lines of {log}:
```
{tail}
```

@@ proc.card.no-tail
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{nl}Its log {log} is empty or unreadable.

@@ proc.card.no-log
class: interface
watch: [#WakeSteps.kept_scan]

{nl}{nl}No log was registered (`ab proc add --keep --log <file>` next time).

@@ proc.card.todo
class:
  - habit: Find out why it stopped (its log, the command)
  - wish: if it needs the user (e.g. it stopped on purpose), ask them
  - interface: the rest
watch: [#WakeSteps.kept_scan]

{if user}Decide whether it should run again; if so, start it and register it again with `ab proc add --keep`.{end}{if no user}Find out why it stopped (its log, the command), start it again if it is still needed and re-register it with `ab proc add --keep` (the same --on-exit / --log); if it needs the user (e.g. it stopped on purpose), ask them.{end}
