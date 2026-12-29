The words modifyguard.py refuses a file write or a git command with. How this file is written: prompttext.py.

@@ reference
class:
  - wish: a Reference repo stays whole as upstream has it, nobody writes into it
  - habit: Do not get around it with a shell command or a script
  - interface: the rest
watch: [#reference_refusal, #reference_repos]

[brickyard modify guard] this write to {path} is refused: it is inside the Reference repo {ref}, which is kept whole as upstream has it, read-only for every instance (authorized or not). Do not get around it with a shell command or a script. Put the change in your own code outside it; to change the Reference itself the user must register it as Code first.

@@ prompts.users-own
class:
  - wish: only the user decides on these files
  - interface: the rest
watch: [#prompt_refusal]

it is a config or the preferences only the user decides on (propose the change in a question card)

@@ prompts.kept
class: interface
watch: [#prompt_refusal, #maintained_paths]

it is {kept}: another family's skills, or the policy file

@@ prompts.other-code
class: interface
watch: [#prompt_refusal, "brickyard:src/brickyard/promptscope.py"]

it changes other code in {root}

@@ refusal.prompts
class:
  - wish: what goes beyond the prompts needs the user's Allow changes
  - habit: Do not get around it with a shell command or a script
  - interface: the rest
watch: [#refusal, "brickyard:src/brickyard/promptscope.py", "brickyard:src/brickyard/board.py#Board.grant"]

[brickyard modify guard] {ids} may change only prompts (`modify: prompts`: this plan's skills/; in the brickyard code {files}), so this write to {path} is refused: {where}. Do not get around it with a shell command or a script. If the prompt cannot be right without it, ask the user (`ab post --to user --kind request --needs-changes …`: the file, what, why); an answer with Allow changes lifts this limit.

@@ refusal.where-kept
class: interface
watch: [#refusal, #maintained_paths]

it is {kept}, which a family maintains (skills, policy)

@@ refusal.where-code
class: interface
watch: [#refusal, #all_code_repos, #worktree_checkout]

it is inside the code repo {repo}

@@ refusal
class:
  - wish: what a family maintains changes only with the user's authorization; a change is proposed only as a checklist with its root cause
  - habit: Do not get around it with a shell command or a script
  - interface: the rest
watch: [#refusal, "brickyard:src/brickyard/promptscope.py", "brickyard:src/brickyard/board.py#Board.grant"]

[brickyard modify guard] {ids} is not authorized to modify what this family maintains (its code, runbooks, skills, policy), so this write to {path} is refused: {where}. Outside the families' code repos, skills and policy files you may write. Do not get around it with a shell command or a script. Propose the change only as your result's `checklist`, each to-do with its root cause (`ab rules checklist` prints the form); the user has it made by Quoting the result with Allow changes ticked.

@@ git.reference
class:
  - wish: a Reference repo stays whole as upstream has it, nobody writes into it
  - habit: Do not get around it with another spelling or a script
  - interface: the rest
watch: [#git_refusal, #reference_repos, "brickyard:src/brickyard/gitcmd.py"]

[brickyard modify guard] this `git {verb}` is refused: it changes the Reference repo {ref}, which is kept whole as upstream has it, read-only for every instance (authorized or not); clone, fetch and pull are open. Do not get around it with another spelling or a script. Nothing of this command line has run.

@@ git.no-repo
class: interface
watch: [#git_refusal]

it names no repo (in a repo that is not code, and for knowledge/, write `git -C <repo> …`)

@@ git.refusal
class:
  - wish: what a family maintains changes only with the user's authorization; a change is proposed only as a checklist with its root cause
  - habit: Do not get around it with another spelling or a script
  - interface: the rest
watch: [#git_refusal, "brickyard:src/brickyard/gitcmd.py", "brickyard:src/brickyard/board.py#Board.grant"]

[brickyard modify guard] {ids} is not authorized to modify what this family maintains, so this `git {verb}` is refused: {where}. Nothing of this command line has run. Do not get around it with another spelling or a script. Propose the change only as your result's `checklist`, each to-do with its root cause (`ab rules checklist` prints the form); the user has it made by Quoting the result with Allow changes ticked.

@@ git.unknown
class: interface
watch: [#git_refusal]

[brickyard modify guard] this command changes a git repo, and whether you may do that cannot be read now ({error}). Nothing of it has run; run it again in a moment.

@@ outside.file
class:
  - wish: a worker changes code only in its own worktree (R20551)
  - habit: Do not get around it with a shell command or a script
  - interface: the rest
watch: [#outside_refusal]

[brickyard modify guard] this write to {path} is refused: it is in {if main}the main checkout {root}{end}{if no main}another worker's worktree {root}{end}, and you change code only in your own worktree {worktree}. Make the change there; code of another repo goes to its family as a card. Do not get around it with a shell command or a script. If it can only be done in that place, post it to the user (`ab post --to user --type unblock`: what, why).

@@ outside.git
class:
  - wish: a worker changes code only in its own worktree (R20551)
  - habit: Do not get around it with another spelling or a script
  - interface: the rest
watch: [#outside_git_refusal, "brickyard:src/brickyard/gitcmd.py"]

[brickyard modify guard] this `git {verb}` is refused: it changes {if main}the main checkout {root}{end}{if no main}another worker's worktree {root}{end}, and you change code only in your own worktree {worktree} (`git -C {worktree} …`). Nothing of this command line has run. Do not get around it with another spelling or a script. If it can only be done in that place, post it to the user (`ab post --to user --type unblock`: what, why).
