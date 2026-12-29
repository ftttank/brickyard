The words board.py gives an instance. How this file is written: prompttext.py.

@@ handed-off
class: interface
watch: [#_refuse_handed_off]

{card}: instance {instance} has handed off ({notice}) and may not claim or renew any more; its successor goes on with the work

@@ post.kind
class: interface
watch: [#Board.post, brickyard:src/brickyard/board_base.py#KINDS]

unknown kind {kind}; one of {kinds}

@@ post.missing
class: interface
watch: [#Board.post]

post needs --to and --title

@@ post.no-parent
class: interface
watch: [#Board.post]

no parent item {parent}

@@ post.option-keys
class: interface
watch: [#Board.post]

options need distinct non-empty keys

@@ post.recommend
class: interface
watch: [#Board.post]

--recommend {key} is not one of the option keys

@@ grant.closed
class: interface
watch: [#Board.grant]

{card} is {state}; authorize a live item (a finished one: a new task)

@@ assign.kind
class: interface
watch: [#Board.assign]

{card} is not a card a worker takes; only those are assigned

@@ assign.closed
class: interface
watch: [#Board.assign]

{card} is {state}; only a live card is assigned

@@ assign.repair
class: interface
watch: [#Board.assign]

{card} repairs the merge of {repaired}: the failed branch is on the owner's machine, so it stays with the owner's daemon

@@ assign.own
class:
  - wish: it stays theirs
  - interface: the rest
watch: [#Board.assign]

{card} is {member}'s own card: it stays theirs (post your own card to do it here)

@@ assign.worked
class: interface
watch: [#Board.assign]

{card} is being worked by {instance}; assign it once that claim ends

@@ claim.kind
class: interface
watch: [#Board.claim]

{card} is a {kind}; only {kinds} can be claimed

@@ claim.to
class: interface
watch: [#Board.claim]

{card} is addressed to {to}, not {by}

@@ claim.holder
class: interface
watch: [#Board.claim]

{_}by {by} ({instance})

@@ claim.state
class: interface
watch: [#Board.claim]

{card} is {state}{holder}, expected {expect}

@@ claim.host-run
class: interface
watch: [#Board.claim]

{card} is {member}'s card, worked by the owner's computer for them: only the instance its daemon starts for {member} claims it

@@ claim.member
class: interface
watch: [#Board.claim]

{card} is {member}'s card: only their runner claims it

@@ op.closed
class: interface
watch: [#Board._owner_op]

{card} is already {state}

@@ op.not-claimed
class: interface
watch: [#Board._owner_op]

{card} is {state}, not claimed

@@ op.not-yours
class: interface
watch: [#Board._owner_op]

{card} is not claimed by this instance ({state}, {instance})

@@ done.children
class: interface
watch: [#Board._owner_op]

{card} has live child items ({children}); `ab wait {card} --on children --fields-file <path>` (what is left in explain) keeps it in Active until they are done; it then comes back to a fresh instance for the final answer (R601)

@@ done.followups
class: interface
watch: [#Board._owner_op]

{card} has live follow-ups you posted for it ({followups}); `ab wait {card} {gates} --fields-file <path>` keeps it in Active until they are done (next time post them with --parent {card})

@@ wait.unclaimed
class: interface
watch: [#Board._owner_op]

{card} is {state}; claim it before `ab wait`

@@ result.recheck
class: interface
watch: [#Board._deliver_result]

复查 {target} 的结论（{label}）：{result}

@@ result.relayed
class: interface
watch: [#Board._deliver_result]

{label} {verb}（结果在 {target} 上）: {result}

@@ wait.on
class: interface
watch: [#Board.wait, brickyard:src/brickyard/board_base.py#WAIT_RE]

--on takes restart:<proc> | child:<id> | after:<id> | merges:<n> | count:board|actions:<n> | proc:<pid> | children | user (got {given})

@@ wait.pattern-alone
class: interface
watch: [#Board.wait]

--count-pattern goes with exactly one --on count:<board|actions>:<n> (got {given})

@@ wait.count-deadline
class: interface
watch: [#Board.wait, #plan_rechecks]

--on count:… needs --deadline <dur> (e.g. 3d): if the count is not reached by then, a new card for a fresh instance concludes from what was counted (nothing counted at all: the recheck ends with no card)

@@ wait.merges-deadline
class: interface
watch: [#Board.wait, #plan_rechecks]

--on merges:<n> needs --deadline <dur> (e.g. 3d): merges can be rare, so without one the recheck can wait for weeks; at the deadline a new card concludes from what was counted (R2353)

@@ wait.recheck-mixed
class: interface
watch: [#Board.wait, #Board._close_delivered, brickyard:src/brickyard/board_waits.py#_holds_card]

--on merges:/count: (a recheck: the card closes at once and the daemon posts a new card when the data is in) cannot sit next to children / child: / after: / proc: / user: wait on those first; when the card comes back, `ab wait` it on the recheck gate (R2388)

@@ wait.resume-merges
class: interface
watch: [#Board.wait, #Board._after_merge]

--resume does not go with --on merges:<n> (R8198): merges: only counts merges for a recheck. For a step that can run only once your branch is merged: `ab done <id> --after-merge "<the step>" …`; the board posts it as a new card under this one when the branch lands

@@ wait.resume-commit
class: interface
watch: [#Board.wait]

--resume with --on restart:<proc> needs --commit <sha> (the change the restart must load), else any unrelated restart would wake it (R212)

@@ wait.met
class: interface
watch: [#Board._refuse_met_resume]

not waiting: {on} is already met, so this wait would put {card} back to open for a fresh instance while you go on with it too (two workers on one card, R8286). {card} stays yours: {if asked}read the answers ({answers}) {end}{if no asked}read their results {end}and do the next step now, in this turn; then `ab done`, or `ab wait` on what is still pending.

@@ wait.met.answer
class: interface
watch: [#Board._refuse_met_resume]

`ab show {question}`

@@ cause.refused
class: interface
watch: [#Board.record_cause]

not recorded: {why}

@@ cause.not-yours
class: interface
watch: [#Board.record_cause]

{card} is not a card you are working on ({state}); its holder records its cause

@@ wait.expired
class:
  - wish: 由领取的实例用手头数据出结论，数据不够则说明原因或回问用户
  - interface: the rest
watch: [#Board.resolve_expired_waits]

因到期放出 (wait deadline {after} reached; still unmet: {unmet}). 由领取的实例用手头数据出结论，数据不够则说明原因或回问用户。

@@ wait.branch-dropped
class:
  - habit: 先查主分支上是否已有别的提交做了同样的事
  - interface: the rest
watch: [#Board.release_dropped_waits, #Board.fold]

这张卡的分支 {branch} 已放弃合并（{why}），所以 {pending} 永远等不到，已放回 open。接手的实例：先查主分支上是否已有别的提交做了同样的事（git log --grep、看代码），有就 done 并写明是哪个提交；没有就重做（上次 wait 的结论见 given）。

@@ settle.unfolded
class: interface
watch: [#Board.settle]

{target}（这张卡并进去的那张）被取消了，这张退回自己做

@@ settle.taken
class: interface
watch: [#Board.settle, brickyard:src/brickyard/board_waits.py#check_undelivered]

{nl}（R3056：用户对 {question} 的回答已交给 {taker} 接手，这里不要再按它做、也不要再问用户。）

@@ settle.met
class:
  - wish: 没有剩下的活也要把读到的结果和最终结论写给用户（只写 given 之外新增的）
  - habit: 先读它们各自的结果
  - interface: the rest
watch: [#Board.settle]

{on} 已满足，已放回，接着做（上次 wait 的结论见 given）{taken}{if cards}
（R601：先读它们各自的结果；没有剩下的活也要把读到的结果和最终结论写给用户（只写 given 之外新增的），再 done）{end}

@@ delivered.deadline
class: interface
watch: [#Board._close_delivered]

或 {after} 到期

@@ delivered.recheck
class: interface
watch: [#Board._close_delivered, #plan_rechecks]

（卡已关闭。复查 {gates} 由 daemon 接着数，控制台 Monitors 可见；够数{deadline}时自动开一张新卡给新 worker 下结论；count: 到期时一次也没数到，就直接结项、不开卡。）

@@ delivered.no-recheck
class: interface
watch: [#Board._close_delivered, brickyard:src/brickyard/board_text.py#recheck_set]

（卡已关闭：已交付。结果的 recheck 字段没有写复查，所以不设复查。）

@@ after-merge.title
class: interface
watch: [#Board._after_merge]

合并后 {card}: {step}

@@ after-merge.body
class: interface
watch: [#Board._after_merge, #Board._deliver_result, "brickyard:src/brickyard/thread_context.py#quoted_ref"]

{card} 的分支已合进主分支。交卡时写明合并后要做的事：
{step}

照这件事做完再 done。本卡是 {card} 的子卡，结论会自动贴回 {card}。

@@ drop.reason
class: interface
watch: [#Board.drop_merge]

ab merge drop needs --reason: why this branch will not be merged

@@ drop.not-awaiting
class: interface
watch: [#Board.drop_merge]

{card} is not awaiting a merge{if known} (its merge is {state}){end}

@@ drop.by
class: interface
watch: [#Board.drop_merge]

--by {card}: no such item

@@ drop.note
class: interface
watch: [#Board.drop_merge]

不再等合并（分支 {branch} 不合了）：{reason}{if by}；由 {by} 取代{end}；操作：{who}。

@@ recheck-cancel.reason
class: interface
watch: [#Board.cancel_recheck]

ab recheck cancel needs --reason: why the recheck no longer means anything

@@ recheck-cancel.none
class: interface
watch: [#Board.cancel_recheck]

{card} has no recheck (only a closed card with a 复查/recheck gate has one)

@@ recheck-cancel.over
class: interface
watch: [#Board.cancel_recheck]

{card}'s recheck is already over: {why}{see}

@@ recheck-cancel.over.see
class: interface
watch: [#Board.cancel_recheck]

, see {card}

@@ recheck-cancel.note
class: interface
watch: [#Board.cancel_recheck]

复查已撤（{gates}）：{reason}；撤的人：{who}。不再开复查卡。

@@ wait.not-on-user
class: interface
watch: [#Board.release_user_wait]

{card} is not a claimed item waiting on user

@@ recheck.no-event
class: interface
watch: [#plan_rechecks]

复查到期（{after}）：{gates} 等的事件一次也没出现，没有可判断的数据，daemon 已直接结项，没有派人。

@@ recheck.expired
class: interface
watch: [#plan_rechecks]

到期（{after}）仍未够数：{unmet}，按已有的数下结论

@@ recheck.counted
class: interface
watch: [#plan_rechecks]

{gates} 已够数

@@ recheck.again
class:
  - habit: 是后者时推荐项不能是接着补
  - wish: 若仍没达到，问题卡里还要写明：前几次各改了什么，这次是新找到的原因，还是同一个做法又漏了新的例子
  - interface: the rest
watch: [#plan_rechecks]

{nl}这是第 {n} 次复查（前面的复查卡：{earlier}）。若仍没达到，问题卡里还要写明：前几次各改了什么，这次是新找到的原因，还是同一个做法又漏了新的例子（补写法、补名单那类）；是后者时推荐项不能是接着补。

@@ recheck.how.no-figures
class: interface
watch: [#plan_rechecks, brickyard:src/brickyard/daemon/core_waits.py#WaitSteps._gate_waits]

{measured}{nl}

@@ recheck.how.figures
class:
  - habit: 直接拿它对照预期下结论，不要再手数；只有你认为这个正则数错了东西时，才写明错在哪、再另数
  - interface: the rest
watch: [#plan_rechecks, brickyard:src/brickyard/famcount.py]

改前改后的数 daemon 已按原结果的计数正则、同样长的时间窗，从所有族的看板或运行记录里数好（见下），直接拿它对照原结果“复查:”/“recheck:”那一行的预期下结论，不要再手数；只有你认为这个正则数错了东西时，才写明错在哪、再另数。
{measured}{nl}

@@ recheck.how.by-hand
class:
  - habit: 从一手记录数改前和改后各一次，两段时间一样长
  - interface: the rest
watch: [#plan_rechecks, #Board.compact, brickyard:src/brickyard/daemon/registry.py#Registry.roll_actions, brickyard:src/brickyard/daemon/core_waits.py#WaitSteps._gate_waits]

daemon 没数出改前改后的数（这条复查是 merges: 门、没有计数正则，或记录读不到）：按下面原结果里“复查:”/“recheck:”那一行，从一手记录（所有族的 _board/board.jsonl 和 _runtime/actions.jsonl，加上旧记录移去的 _board/archive/*.jsonl 和 _runtime/actions/*.jsonl；git log）数改前和改后各一次，两段时间一样长。{nl}

@@ recheck.title
class: interface
watch: [#plan_rechecks]

复查 {card}: {title}

@@ recheck.body
class:
  - wish: 没达到时，不论第几次，都先问用户 … 用户选了才照选的做
  - habit: 同期有别的改动落地，前后对比只算初步；量不出来（说明原因）
  - interface: the rest
watch: [#plan_rechecks, #Board.apply_rechecks, #Board._deliver_result]

{card} 的改动早已交付，那张卡已关闭；这张卡是它留下的复查：{state}。
{how}在本卡结果里写明三者之一：达到；没达到；量不出来（说明原因）。没达到时，不论第几次，都先问用户：不要自己改代码、回退，也不要发修复卡（只加测量的也算）；用 ab post --to user --kind request 发一张问题卡，写清差多少、原因查到哪一步（量到的还是猜的），选项写几种改法，以及退回那次提交、接受现状，并给出推荐；本卡等它的回答，用户选了才照选的做。同期有别的改动落地，前后对比只算初步。本卡是 {card} 的子卡，结论会自动贴回 {card}、让它对用户变回未读。{again}

{card}（{title}）的原结果：
{result}

@@ result.no-board
class: interface
watch: [#Board._deliver_result]

no board at {path}

@@ wait-deadline.not-waiting
class: interface
watch: [#Board.wait_deadline]

{id} is not waiting
