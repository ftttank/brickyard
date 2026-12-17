The words famcount.py puts in a recheck card. How this file is written: prompttext.py.

@@ head
class: interface
watch: [#before_after_text, #before_after]

daemon 已从所有族的记录里数好（{if board}看板{end}{if no board}运行记录 actions{end}，正则 `{pattern}`，改前改后各 {span}，按族分列）：

@@ before
class: interface
watch: [#before_after_text]

改前

@@ after
class: interface
watch: [#before_after_text]

改后

@@ row
class: interface
watch: [#before_after_text]

- {word}（{since} ~ {until}）：合计 {total}；{parts}

@@ row.zero
class: interface
watch: [#before_after_text]

；其余 {zero} 个族两段都是 0

@@ row.errors
class: interface
watch: [#before_after_text]

；读不到：{names}（按 0 计）
