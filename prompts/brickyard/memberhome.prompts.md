The words the pre-push hook of memberhome.py refuses a push with. How this file is written: prompttext.py.
`$remote_ref` is the shell variable of the hook: the ref being pushed to. Any other `$`, quote or backtick is plain
text.

@@ pre-push.refused
class: interface
watch: [#pre_push, #Repo.ensure]

brickyard: refusing to push $remote_ref (only refs/heads/ab/<card id>)
