The words core_lib.py gives an instance: how to take a user's reply, and the stop reason of an instance that ended with
its host. How this file is written: prompttext.py.

@@ reply.own-answer-allowed
class:
  - wish: do what they wrote (only the part they agreed to), no need to ask again
  - interface: the rest
watch: [#_reply_hint, #_unpicked]

the user wrote their own answer instead of an option and ticked Allow changes: do what they wrote (only the part they agreed to), no need to ask again

@@ reply.discuss
class:
  - wish: another round of discussion, not a decision; change nothing until they pick one
  - habit: respond to what they wrote, ask again with new options
  - interface: the rest
watch: [#_reply_hint, #_unpicked]

the user picked none of the options and wrote their own reply: another round of discussion, not a decision -- respond to what they wrote, ask again with new options (`ab post --to user ... --option ...`) and wait; change nothing until they pick one

@@ reply.question
class: habit
watch: [#_reply_hint, #_looks_like_question]

this reply reads like a question/pushback. If it picks one of the options, that is their decision: act on it, and answer what their note asks. Otherwise it is not a decision: answer it (continue the thread / post a follow-up), do not treat the line as settled

@@ ended-with-host
class: interface
watch: [#ended_with_host, brickyard:src/brickyard/daemon/core_lifecycle.py#LifecycleSteps.ended_while_down]

随宿主进程结束（守护进程不在时）
