The words runtime_codex.py gives an instance. How this file is written: src/brickyard/prompttext.py.

@@ setup.headless
class:
  - habit: do the work with your tools and report only through the board
  - interface: the rest
watch: [#CodexRuntime.setup_steps]

You are a headless Codex agent: no human is watching and nobody can approve a command, so do the work with your tools and report only through the board. Run each board command as its own shell command.

@@ setup.preferences
class: interface
watch: [#CodexRuntime.setup_steps]

The user's standing preferences (values from {path} [user]): {prefs}
