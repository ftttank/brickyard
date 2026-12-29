The words knowaudit.py (`ab plan knowledge audit`) gives an instance. How this file is written: prompttext.py.

@@ group
class: interface
watch: [#report, #split]

{label}: {n} instances

@@ group.span
class: interface
watch: [#report]

 (first {first} .. last {last})

@@ source
class: interface
watch: [#report, #summarize]

  {src} listed {listed} ({per}/instance, {having} instances); opened/edited {used} = precision {precision}

@@ hook
class: interface
watch: [#report, #summarize]

    hook anchored {a_listed}, opened/edited {a_used} = {a_share}; watching {w_listed}, opened/edited {w_used} = {w_share}

@@ hook.fresh
class: interface
watch: [#report, #summarize]

    not in the brief: anchored {a_listed}, opened/edited {a_used} = {a_share}; watching {w_listed}, opened/edited {w_used} = {w_share}

@@ hook.symbol
class: interface
watch: [#report, #summarize]

    anchored on a symbol {y_listed}, opened/edited {y_used} = {y_share} (not in the brief: {y_fresh}, opened/edited {y_fresh_used}); on the file {f_listed}, opened/edited {f_used} = {f_share} (not in the brief: {f_fresh}, opened/edited {f_fresh_used})

@@ touched
class: interface
watch: [#report, #summarize]

  touched {n} entries in {instances} instances (edited {edited}, of which {created} new: left out of the touched count); listed before touched {listed} = recall {recall}

@@ touched.first-by
class: interface
watch: [#report, #summarize]

    listed first by: strong {strong}, weak {weak}, hook anchored {hook}, hook watching {hook_watch}

@@ consulted
class: interface
watch: [#report, #summarize, #consulted]

  consulted (read for reference: never edited, or read before its first code edit) {n} in {instances} instances, listed before {listed} = recall {recall}; write-back only (edited, not consulted) {writeback}

@@ consulted.share
class: interface
watch: [#report, #summarize, #consulted]

    consulted / listed: {shares}

@@ finds
class: interface
watch: [#report, #summarize]

  knowledge find/list calls {finds} ({fpi}/instance, {finding} instances); searches of knowledge/ (Grep tool, shell grep) {greps} ({gpi}/instance, {grepping} instances)

@@ per-item
class: interface
watch: [#report, #summarize, #by_item]

  per item ({items} items, {per} instances/item; an entry counts when any instance on the item opened or edited it): strong {s_used}/{s_listed} = {s_share}, weak {w_used}/{w_listed} = {w_share}; consulted: strong {s_consulted}/{s_listed} = {s_consult_share}, weak {w_consulted}/{w_listed} = {w_consult_share}
