The words briefs.py gives an instance (the brief itself is the start skills, actionrules/start-*/RULE.md). How this
file is written: prompttext.py.

@@ both.scope
class: wish
watch: [#_both, #needs_user_text, brickyard:src/brickyard/daemon/policy.py#class_texts]

it changes the goal, scope or direction (the spec, cancelling a branch of work)

@@ both.permissions
class: wish
watch: [#_both, #needs_user_text, brickyard:src/brickyard/daemon/policy.py#class_texts]

widens permissions, or installs or reconfigures tools, hooks or anything under the user's home config

@@ both.irreversible
class: wish
watch: [#_both, #needs_user_text, brickyard:src/brickyard/daemon/policy.py#class_texts]

is irreversible (merging to a shared main branch, deleting data or history, publishing, sending, and what your system prompt calls hard to reverse)

@@ both.money
class: wish
watch: [#_both, #needs_user_text, brickyard:src/brickyard/daemon/policy.py#class_texts]

spends money beyond what the task states (paid runs or purchases: API/GPU/cloud spend)

@@ needs-user.policy
class: wish
watch: [#needs_user_text, brickyard:src/brickyard/daemon/policy.py#class_texts]

 (family policy: {rest})

@@ hints.weaker
class: interface
watch: [#_start, brickyard:src/brickyard/knowhints.py#related, brickyard:src/brickyard/knowaudit.py#WEAK]

Weaker matches, titles only:

@@ wake.held
class: interface
watch: [#wake_text, brickyard:src/brickyard/daemon/core_handover.py#HandoverSteps.deliver]

{if held}{ids}{if many}, the cards{end}{if no many}, the card{end}{end}{if no held}the card{end} you hold
