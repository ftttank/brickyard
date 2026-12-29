The words policy.py gives an instance: the classes of action it asks the user about first. How this file is written:
prompttext.py.

@@ agent.irreversible
class: wish
watch: [#class_texts, #agent_rules, brickyard:src/brickyard/daemon/briefs.py#needs_user_text]

irreversible actions (merging to a shared main branch, deleting data or history, publishing, sending, and what your system prompt calls hard to reverse)

@@ agent.direction
class: wish
watch: [#class_texts, #agent_rules, brickyard:src/brickyard/daemon/briefs.py#needs_user_text]

changes of direction (goals, scope, the spec, cancelling a branch of work)

@@ agent.install
class: wish
watch: [#class_texts, #agent_rules, brickyard:src/brickyard/daemon/briefs.py#needs_user_text]

installing or reconfiguring tools, hooks, permissions or anything under the user's home config

@@ agent.spend
class: wish
watch: [#class_texts, #agent_rules, brickyard:src/brickyard/daemon/briefs.py#needs_user_text]

paid runs or purchases (API/GPU/cloud spend) beyond what the task states
