The words the host gives a member's instance over its API (memberwork.py). How this file is written: prompttext.py.
`this host speaks api <n>` in api.other is matched by memberhome.API_REFUSED_RE (R10306-3): keep those words.

@@ item.none
class: interface
watch: [#_item]

no card {item_id} on this board

@@ revoked
class: interface
watch: [#free_gone]

原来做这张卡的执行端已被作废，卡放回队列，由同一成员的其他执行端接着做。那台机器上没有推送的改动不在这里。

@@ held.not
class: interface
watch: [#_held, "brickyard:src/brickyard/remote.py#COMMANDS"]

{id} is not claimed by {instance} ({state}, {holder}): nothing was recorded. A claim whose lease ran out goes back to open; the executor claims the card again, `ab` on a member's machine cannot

@@ fields.no-object
class: interface
watch: [#done, #wait]

is not an object

@@ fields.bad
class: interface
watch: [#done, #wait, "brickyard:src/brickyard/result_schema.py#validate"]

fields: {field} {why}

@@ done.conclusion
class: interface
watch: [#done, "brickyard:src/brickyard/board_text.py#conclusion_problem"]

conclusion {why}

@@ done.basis
class: interface
watch: [#done, "brickyard:src/brickyard/board_text.py#basis_problem"]

basis {why}

@@ done.knowledge-delivery
class: interface
watch: [#done]

knowledge_delivery: {branch: ab/{id}, commit: <the full sha you pushed>}

@@ done.knowledge
class: interface
watch: [#done, "brickyard:src/brickyard/daemon/knowtrees.py#take_member"]

knowledge: {e}

@@ done.knowledge-conflict
class: interface
watch: [#done, "brickyard:src/brickyard/daemon/knowtrees.py#member_conflict_body"]

[knowledge] 成员交卡 {id} 的知识和主机原有的冲突

@@ show.scope
class: interface
watch: [#show, #in_scope]

{id} is not in your scope: an executor reads only its member's cards (those assigned to them or posted by their instances, and their children); they can read the others in their console

@@ delivery.no-code
class: interface
watch: [#delivery_of, #no_code]

{id}: {no_code} Hand the card in without a branch.

@@ delivery.branch
class: interface
watch: [#delivery_of, #BRANCH_RE]

branch: the card branch you pushed, ab/<card id> (ab/<card id>-<suffix> allowed)

@@ delivery.other-card
class: interface
watch: [#delivery_of]

branch {branch} is not {id}'s (ab/{id})

@@ delivery.commit
class: interface
watch: [#delivery_of, #SHA_RE]

commit: the full 40-character sha at the tip of that branch

@@ no-code
class: interface
watch: [#no_code, #delivery_of, "brickyard:src/brickyard/gitserve.py#serve"]

the owner of this board has not turned on "may contribute code" for you: questions, opinions and knowledge are welcome, code is not taken.

@@ merge.no-repo
class: interface
watch: [#merge_record, #card_base]

{id} goes to {to}, which has no code repo on this board: hand it in without branch and commit

@@ post.parent
class: interface
watch: [#_post_parent]

parent {id} is not your card: a member posts only under a card assigned to them or posted by their instances (name the card you hold, or leave the parent out)

@@ post.type
class: interface
watch: [#post, #POST_TYPES]

type: one of {types} (or none)

@@ post.no-card
class: interface
watch: [#post, "brickyard:src/brickyard/remote.py#COMMANDS"]

{instance} holds no card (handed in, waiting, or its lease ran out), and only an instance that holds one posts: post before `ab done` / `ab wait`. The executor gives out the cards; there is no claiming one here

@@ post.kind
class: interface
watch: [#post, #POST_KINDS]

kind: one of {kinds}

@@ post.to
class: interface
watch: [#post]

to: a workload or user

@@ post.ids
class: interface
watch: [#post]

{k}: a list of card ids

@@ post.options
class: interface
watch: [#post]

options: a list of {key, label, desc}

@@ scoped
class: interface
watch: [#_scoped, #in_scope]

{id} is not in your scope: a member notes / reads only the cards assigned to them or posted by their instances, and their children

@@ wait.on
class: interface
watch: [#wait]

on: a list of wait conditions (child:<id>, after:<id>, children, user, ...)

@@ wait.restart
class: interface
watch: [#wait, "brickyard:src/brickyard/remote.py#wait"]

on: {restarts} waits for your change to be live, so the wait hands the change in: delivery {branch: ab/{id} pushed to the host, commit: its full sha} (the member `ab wait` sends it itself)

@@ wait.no-question
class:
  - habit: a `user` wait without a question; post it first, then wait on it
  - interface: the rest
watch: [#wait, "brickyard:src/brickyard/board_waits.py#claim_questions"]

not waiting: no card to the user posted in this claim names {id}, so a `user` wait has nothing the user can answer: post the question first (`ab post --to user --ref {id} …`), then wait on after:<its id>

@@ wait.deadline
class: interface
watch: [#wait]

deadline_s: whole seconds > 0

@@ wait.commit
class: interface
watch: [#wait, #SHA_RE]

commit: a full 40-character sha

@@ note.text
class: interface
watch: [#note]

text: the line to add

@@ cause.form
class: interface
watch: [#cause]

cause: an object of the `ab cause` fields (strings)

@@ restart.owner
class: interface
watch: [#resolve_restart]

the owner's restart: waits are met by the host daemon's own restart settling

@@ restart.head
class: interface
watch: [#resolve_restart]

head: the full sha of the code your executor started on

@@ restart.not-waiting
class: interface
watch: [#resolve_restart]

{id} is not waiting on {key} ({state})

@@ restart.not-yours
class: interface
watch: [#resolve_restart, "brickyard:src/brickyard/board_base.py#runs_for"]

{id} waits for {instance}, not one of this executor's instances: its {key} is met by the daemon or executor that runs {instance}

@@ restart.pending
class: interface
watch: [#resolve_restart, "brickyard:src/brickyard/daemon/loaded.py#restart_target"]

its branch has not landed yet

@@ restart.without
class: interface
watch: [#resolve_restart, "brickyard:src/brickyard/daemon/loaded.py#card_loaded"]

{head} does not have its change

@@ restart.unplaced
class: interface
watch: [#resolve_restart, "brickyard:src/brickyard/daemon/loaded.py#card_loaded"]

the host cannot place it (no landed commit, or a sha its repo does not have)

@@ restart.over
class: interface
watch: [#resolve_restart]

{id} is no longer in that wait

@@ api.other
class: interface
watch: [#check_api, brickyard:src/brickyard/memberhome.py#API_REFUSED_RE]

client api {got}, this host speaks api {api} (server version {version}): update brickyard on the side with the lower number
