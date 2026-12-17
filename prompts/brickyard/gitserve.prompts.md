The words gitserve.py refuses a member's push or fetch with (hook.*: its pre-receive hook). How this file is written: prompttext.py.
`$ref` is the shell variable of the hook: the ref the member pushed. Any other `$`, quote or backtick is plain text.

@@ hook.not-held
class: interface
watch: [#hook_text, #hooks_dir, #held_refs]

brickyard: you may push only refs/heads/ab/<id> of a card your runner holds now, not $ref

@@ hook.delete
class: interface
watch: [#hook_text, #hooks_dir]

brickyard: deleting $ref is not allowed

@@ push.no-card
class: interface
watch: [#serve, #held_refs]

{if machine}this executor holds no card on this board: nothing to push{end}{if no machine}only the executor that holds a card pushes, with its own machine token (this is a device's token){end}

@@ serve.off
class: interface
watch: [#serve]

cooperate is off on this board: the owner has to switch it on

@@ serve.busy
class: interface
watch: [#serve, #MAX_PROCS]

the host serves {n} git transfers at once already: try again in a minute
