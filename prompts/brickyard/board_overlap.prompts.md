The words board_overlap.py gives an instance. How this file is written: prompttext.py.

@@ fold.head
class: interface
watch: [#fold_body]

--- {card} merged into this card (R13176: it changes the same {files}): {title}

@@ fold.note
class: interface
watch: [#fold_note]

merged into {target}: both change {files}, so {target} does both (R13176); this card closes when {target} is done and landed; its result is on {target}.

@@ hint.merged
class: interface
watch: [#overlap_hint, #fold_into, brickyard:src/brickyard/board.py#Board.cancel]

{card} changes the same {files} as {target}, which has not started: it is merged into {target} (its ask is appended to {target}'s body, R13176) and closes when {target} is done and landed. Nothing to do for it; if it belongs to your task, wait on it as on any part. Wrong merge (it does not change those files): cancel it, post it again with `--touches <its files>`, and say so on {target}, whose body keeps the ask: `ab note {target} --text "leave out the part from {card}: <new id> does it"`.

@@ hint.waits
class: interface
watch: [#overlap_hint, #placement]

{card} changes the same {files} as {others}, already started or of another plan (each plan goes live on its own, so they are not merged): it waits (--after) until that has landed, then starts on top of it (R13183, R16676).
