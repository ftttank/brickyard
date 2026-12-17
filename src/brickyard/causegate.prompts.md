The words causegate.py gives an instance. How this file is written: prompttext.py.

@@ key.wrong
class: interface
watch: [#fix_keys, #clean]

错的是哪个判断

@@ key.first
class: interface
watch: [#fix_keys, #clean]

正确答案最早在谁手里

@@ key.lost
class: interface
watch: [#fix_keys, #clean]

为什么没传到判断那里

@@ key.delete
class: interface
watch: [#fix_keys, #clean]

改完要删掉什么

@@ key.repro
class: interface
watch: [#fix_keys, #clean]

现在会失败的复现

@@ clean.alone
class: interface
watch: [#clean]

{not_fix} goes alone: it is either a fix (the five fields) or not; drop {given} or {not_fix}

@@ clean.missing
class: interface
watch: [#clean]

a cause needs all of {keys} (missing: {missing}), or {not_fix} "<why it fixes nothing>"

@@ frame.member
class: interface
watch: [#frame_text]

{nl}{nl}这张卡要做的事所在的清单写了这些验收和限制：{nl}

@@ frame.user
class: wish
watch: [#frame_text]

{nl}{nl}这张卡为下面的验收而做，做法不能违背它们和限制（用户定的）：{nl}

@@ settle.confirm-no-plan
class: interface
watch: [#settle, #planned_cause]

--confirm takes over the cause of the plan item this card does, and this card has none that is a fix: record the cause with the five fields or --not-a-fix

@@ settle.confirm-alone
class: interface
watch: [#settle]

--confirm goes alone: it records the plan's cause as it stands; a different cause is the five fields with --not-reproduced

@@ settle.not-reproduced-no-plan
class: interface
watch: [#settle, #planned_cause]

--not-reproduced says the plan item's repro no longer fails, and this card has no plan item with a fix cause: drop it

@@ settle.not-reproduced-not-a-fix
class: interface
watch: [#settle]

--not-reproduced goes with the five fields of the cause found again, not --not-a-fix

@@ settle.run-the-repro
class:
  - habit: run its repro first
  - interface: the rest
watch: [#settle]

this card carries the cause of plan item {plan}, a fix: run its repro first; still failing: --confirm "<its output now>" alone; not failing: the five fields of the cause you found again with --not-reproduced "<what the repro shows now>"

@@ cause.not-a-fix
class: interface
watch: [#cause_text]

改代码前声明：这张卡不是修错。理由：{why}

@@ cause.confirmed
class: interface
watch: [#cause_text]

改代码前记下的原因（照计划条目 {plan} 的原因；开工前跑了它的复现，仍然失败）：
{rows}
- 现在跑复现的输出：{output}

@@ cause.found-again
class: interface
watch: [#cause_text]

改代码前记下的原因（计划条目 {plan} 的复现现在不再失败：{output}；所以不照原计划改，重查后的原因如下）：
{rows}

@@ cause.plain
class: interface
watch: [#cause_text]

改代码前记下的原因：
{rows}

@@ refusal.planned
class:
  - habit: do not take it on trust, run the repro before changing code; Not failing: do not make the plan's change, find the cause again
  - wish: what the user approved changes: ask the user first
  - interface: the rest
watch: [#refusal, #settle]

[brickyard cause gate] {i} has no cause on record, so this first code edit ({path}) is refused. Its plan item {plan} carries the cause below (R12148-3); do not take it on trust: run its repro now, before changing any code.
{cause}
Still fails as written: take the cause over, with your `ab` command form:
  ab cause {i} --confirm "<the repro's failing output now>"
Does not fail: the plan's premise is gone, so do not make the plan's change. Find the cause again (read what fails now, trace it to the first judgment that is wrong) and record it:
  ab cause {i} --not-reproduced "<what the repro shows now>" --wrong "…" --first "…" --lost "…" --delete "…" --repro "<a repro that fails now, and its output>"
If what you found changes what the user approved, ask the user (`ab post --to user`) before changing code; nothing fails at all: there is nothing to fix, say so in the result. Then make this edit again.

@@ refusal.plan-no-fix
class: interface
watch: [#refusal]

 Its plan item {plan} says it is not a fix: "{why}".

@@ refusal
class:
  - wish: the cause is written before the code changes
  - interface: the rest
watch: [#refusal, #clean, brickyard:src/brickyard/board.py#Board.record_cause]

[brickyard cause gate]{hint} {i} has no cause on record, so this first code edit ({path}) is refused (R12148: the cause is written before the code changes). Record it, in the card's language, with your `ab` command form:
  ab cause {i} --wrong "<which judgment gives the wrong answer, for what input>" --first "<who first knows the right answer for sure, at which moment>" --lost "<why that answer does not reach the judgment: never kept, deleted, replaced by a guess>" --delete "<what this change removes: the guess, special case or fallback it makes unneeded>" --repro "<a test or command that fails now, and its failing output>"
A card that fixes nothing (a new feature, a wording change the user asked for):
  ab cause {i} --not-a-fix "<why>"
The card shows it to the user word for word, with the time it was written. Then make this edit again.
