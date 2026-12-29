The words guardrails.py puts in the card for a day outside its usual range. How this file is written: prompttext.py.

@@ card.title
class: interface
watch: [#card_text]

护栏指标 {day} 越出平时范围：{over}

@@ card.title-one
class: interface
watch: [#card_text]

{label} {value}（平时上限 {upper}）

@@ card.head
class: interface
watch: [#card_text, #judge]

daemon 每天按一小套固定的护栏指标，把所有族前一天的数和之前 {days} 天里 daemon 在跑的日子比（平时上限 = 均值 + {sigma} 倍标准差，有的指标另要求至少高出均值一个固定数）。{day} 这天下面几项越出了平时范围：

@@ card.one
class: interface
watch: [#card_text, #judge]

- {label}（{name}）：{value}；平时均值 {mean}、上限 {upper}（{n_days} 天）；按族：{fam}

@@ card.rest
class: interface
watch: [#card_text]

其余指标没有判为越出：{rest}

@@ card.rest-one
class: interface
watch: [#card_text, #judge]

{label} {value}{if judged}（上限 {upper}）{end}{if no judged}（天数不够，未判断）{end}

@@ card.errors
class: interface
watch: [#card_text, #daily]

有记录没读到的族（只有没读到的那部分按没有记录算，相关的数可能偏低）：{names}

@@ card.ask
class: wish
watch: [#card_text]

请找出原因并在结果里写明三者之一：

@@ card.ask-broken
class: wish
watch: [#card_text]

1. 是那天（或前一两天）落地的某次改动弄坏的：写明是哪次提交、哪些记录为证，发修复卡或建议回退；

@@ card.ask-not-broken
class: wish
watch: [#card_text]

2. 不是坏了（那天活特别多、某个族在做特殊的事、外部原因）：写明依据，结项即可；

@@ card.ask-unknown
class: wish
watch: [#card_text]

3. 查不出：写明查了什么。

@@ card.records
class:
  - habit: 这张卡只看这一天，不是某个改动的复查
  - interface: the rest
watch: [#card_text, #SPEC_FILE, brickyard:src/brickyard/famcount.py#action_records, brickyard:src/brickyard/famcount.py#board_records]

记录在各族的 _runtime/actions.jsonl（滚动出去的在 _runtime/actions/{day}.jsonl）和 _board/board.jsonl（压缩出去的在 _board/archive/）；指标的定义在本族 .brickyard/{spec}。这张卡只看这一天，不是某个改动的复查。
