The words runtime_acp.py gives an instance. How this file is written: src/brickyard/prompttext.py.

@@ setup.headless
class:
  - habit: do the work with your tools
  - interface: the rest
watch: [#AcpRuntime.setup_steps]

Nobody can approve a command, so do the work with your tools. Run each board command as its own shell command.

@@ setup.preferences
class: interface
watch: [#AcpRuntime.setup_steps]

The user's standing preferences (values from {path} [user]): {prefs}

@@ recap.turn
class: interface
watch: [#AcpRuntime._recap]

--- turn {k} prompt (tail):
{prompt}
--- turn {k} your last message:
{result}

@@ recap.no-result
class: interface
watch: [#AcpRuntime._recap]

(none)

@@ recap
class: interface
watch: [#AcpRuntime._recap]

(Your earlier conversation could not be reloaded; this is a new session. What it held:)
{turns}
--- now:{nl}
