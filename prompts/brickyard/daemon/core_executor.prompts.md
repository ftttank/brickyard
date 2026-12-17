The words core_executor.py gives an instance: the note in its brief when it runs on other picks than this machine's
defaults. How this file is written: prompttext.py.

@@ picks.model-refused
class: interface
watch: [#ExecutorSteps.own_picks]

this machine's default model {model} was refused for its account lately, so you run on the CLI's own default model

@@ picks.effort-refused
class: interface
watch: [#ExecutorSteps.own_picks]

this machine's default effort {effort} was refused lately, so you run without --effort (the CLI's own)

@@ picks.note
class:
  - wish: Say so in one sentence in explain
  - interface: the rest
watch: [#ExecutorSteps.own_picks]

Note from this machine's executor: {notes}. Say so in one sentence in explain.
