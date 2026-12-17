---
order: 220
brief: acting on a user's answer
stale_if: the board links an answer to its question by itself, or done items stop showing work on an answer that names no question
watch: [brickyard:src/brickyard/board.py#Board.post, brickyard:src/brickyard/board_text.py#answer_taken, brickyard:src/brickyard/daemon/core_wakes.py#WakeSteps._orphan_replies]
class: interface
part: step
trigger: start
if:
  - answer
---
Acting on a user's answer: name the question id (`--ref <qid>` or in `explain`) or run `ab read <qid>`.
