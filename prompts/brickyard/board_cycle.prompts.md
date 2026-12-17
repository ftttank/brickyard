The words board_cycle.py gives an instance. How this file is written: prompttext.py.

@@ refuse.post
class: interface
watch: [#refuse_post]

refused (R15489): this card would wait on itself: {path} (each waits on the next: --after, a child of it, its `ab wait`, or the plan it goes live with), so none of them could ever finish. Leave out the --after that closes it, or post the card under another parent (a step for after your own card has landed: `ab done --after-merge "<the step>"`)

@@ refuse.wait
class: interface
watch: [#refuse_wait]

refused (R15489): {card} would wait on itself: {path} (each waits on the next: --after, a child of it, its `ab wait`, or the plan it goes live with), so none of them could ever finish. Wait only on what does not wait on {card}, or cancel the card in the cycle that is not needed
