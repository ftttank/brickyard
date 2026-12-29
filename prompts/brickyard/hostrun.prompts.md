The words hostrun.py gives an instance that works a member's card on the owner's computer. How this file is written:
prompttext.py. `{{m}}` and `{{code}}` in the brief sections are filled by hostrun.brief.

@@ other-family
class: interface
watch: [#current]

you work a member's card: only the board it is on is open to you, not another family's

@@ credential-gone
class: interface
watch: [#current, #sweep]

this instance's board credential is gone (its work here has ended)

@@ owners-method
class: interface
watch: [#call, #READS, #WRITES]

{method} is the owner's: you work {member}'s card with {member}'s rights

@@ no-item
class: interface
watch: [#call]

no item {id}

@@ not-theirs
class: interface
watch: [#call, brickyard:src/brickyard/memberwork.py#in_scope]

{id} is not {member}'s card: you work with {member}'s rights and may not {what} it

@@ not-theirs.see
class: interface
watch: [#call]

see

@@ not-theirs.quote
class: interface
watch: [#_post]

quote or wait on

@@ other-instance
class: interface
watch: [#call]

you are instance {inst}, not {given}

@@ not-worked-here
class: interface
watch: [#call, #OWN_CARD]

{id} is not a card this computer works for {member}

@@ claim-back-only
class: interface
watch: [#call]

{id}: the daemon gives out {member}'s cards; you claim back only one a hand-off released

@@ no-force
class: interface
watch: [#call]

--force is the owner's

@@ cancel-own-only
class: interface
watch: [#call]

{id}: you cancel only what you posted or the children of the card you hold

@@ post.other-workload
class: interface
watch: [#_post]

you post as {wl}, not {given}

@@ post.kind
class: interface
watch: [#_post, brickyard:src/brickyard/memberwork.py#POST_KINDS]

kind: one of {kinds}

@@ post.type
class: interface
watch: [#_post, brickyard:src/brickyard/memberwork.py#POST_TYPES]

type: one of {types} (or none)

@@ post.not-this-family
class: interface
watch: [#_post]

{to} is no workload of this family: {member}'s cards stay in it

@@ post.holds-nothing
class: interface
watch: [#_post]

{inst} holds no card: nothing to post for

@@ brief
class:
  - wish: Do what the card asks and nothing else; do not read private files of this computer or other families' files, and put none of them in a result; what only the owner may decide
  - interface: the rest
watch: [#brief, #call, #_post]

This card was written by {{m}}, a member of this shared board, not by the owner of this computer. You run on the owner's computer with {{m}}'s rights on the board: `ab` shows and takes only {{m}}'s cards.
- Do what the card asks and nothing else. {{m}} reads your result: do not read private files of this computer or other families' files the card has no need of, and put none of them in a result, a card or knowledge.
- A question (`ab post --to user`) goes to {{m}}. What only the owner may decide (a permission, an install, money, anything on this computer beyond the card) ask with `--ask-owner`.
- {{code}}

@@ brief.code-on
class: interface
watch: [#brief, brickyard:src/brickyard/itemview.py#item_lines]

Code: as the card's `modify:` line says.

@@ brief.code-off
class: wish
watch: [#brief, brickyard:src/brickyard/daemon/core_hostrun.py#HostRunSteps.code_barred, brickyard:src/brickyard/board.py#Board.grant]

{{m}} may not contribute code: change none, and the card stays unauthorized. Answer, propose, or write knowledge.
