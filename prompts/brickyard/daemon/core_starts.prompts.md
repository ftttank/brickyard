The words core_starts.py puts on a card or in a failed start. How this file is written: prompttext.py.

@@ repair.gone
class: interface
watch: [#StartSteps.repair_worktree]

the failed branch {branch} and its commits are gone from {repo}

@@ given-back
class: interface
watch: [#StartSteps.give_back]

持有它的实例 {holder} 失联，用户批准接管：守护进程把它放回队列（{now}），由新实例接着做。

@@ given-back.gone
class: interface
watch: [#StartSteps.give_back]

持有它的实例 {holder} 的进程已经没了：守护进程把它放回队列（{now}），由新实例接着做。

@@ given-back.worktree
class: interface
watch: [#StartSteps.give_back, #StartSteps.left_work]

它留下的工作目录是 {path}（分支 {branch}），里面可能有做到一半的提交和没提交的改动。如果你的工作目录就是它，先看 `git status` 和 `git log`：能用的接着做，不能用的改掉；没有核对过的不要当成已经做完。
