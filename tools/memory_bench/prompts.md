The texts score.py sends (R19905). Same for every condition except the `material` part. `@@ name` starts a text.

@@ ask
你是刚接手 brickyard 这个项目的新 worker，之前的对话你都没有看过。下面问的是这个项目以前定下的一件事。

你能用的材料都在当前文件夹里：
{material}

问题：{question}

要求：
- 先查材料再回答；同一件事后来改过的，以用户最后一次定的为准。
- 只读，不改任何文件，不访问当前文件夹以外的地方，也不上网。
- 材料里查不到，就回答“不知道”，不要猜。
- 最后用一到三句话直接回答，不要复述查找过程。

@@ material_board
- repo/：代码仓库，含提交历史。
- _board/：这个项目的看板，里面是每张任务卡、用户的回答和结果。用 `ab show <卡号>`、`ab list` 读，也可以直接搜 board.jsonl。
- knowledge/：历任 worker 写下的知识条目。

@@ material_progress
- repo/：代码仓库，含提交历史。
- PROGRESS.md：历任 worker 做完每件事后记下的进度，按日期排，新的在后面，文件较长，可以搜。

@@ material_none
- repo/：代码仓库，含提交历史。

@@ unknown
不知道，材料里查不到。

@@ judge
你在给几份回答判分。问题问的是一个项目以前定下的事，标准答案来自用户的原话。只按下面的标准判，不要用你自己的看法，也不要因为写得详细或简短而加减分。

问题：{question}

标准答案的要点（每一点单独判）：
{must}

已知的错误答案（多半是后来被推翻的旧决定）：
{wrong}

回答：
{answers}

对每份回答给出：
- hit：按要点的顺序，每点一个 true 或 false。意思说到了就是 true，用词不同没关系；没提到、说得含糊到看不出是哪种做法，是 false。
- contradicts：回答把与某个要点相反的说法当作现在的决定，就是 true。把旧决定当历史提一句、同时说清后来改了，是 false。补充了标准答案里没有的细节，也是 false。
- unknown：回答说自己不知道或查不到，是 true。

只输出一个 JSON 对象，键是回答的字母，例如：
{"A": {"hit": [true, false], "contradicts": false, "unknown": false}, "B": {"hit": [true, true], "contradicts": false, "unknown": false}}
