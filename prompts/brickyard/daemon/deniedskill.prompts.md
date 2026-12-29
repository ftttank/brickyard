The words deniedskill.py writes into a family's `denied` skill. How this file is written: prompttext.py.

@@ chain
class:
  - habit: 拆成每段一个单独的调用；不要 `cd` 再跑；环境变量不要写在命令前面
  - interface: the rest
watch: [#text_of, brickyard:src/brickyard/turnaudit.py#denial_key, brickyard:src/brickyard/daemon/worktrees.py#tools]

命令串联（`a && b`、`a; b`、`cd … && …`、`VAR=… cmd`）在后台被权限拒绝过：整串按一次调用判，其中一段不放行，整串都不执行。拆成每段一个单独的调用；git 用 `git -C <dir> …`，不要 `cd` 再跑；环境变量不要写在命令前面。

@@ head
class: interface
watch: [#compose, brickyard:src/brickyard/daemon/core_console.py#ConsoleSteps.denied_skill]

---
order: 35
brief: you are about to run a kind of shell call the permission check refused before
stale_if: the daemon stops writing refused kinds of calls here (daemon/deniedskill.py), or instances run with a mode that refuses nothing (bypassPermissions), or the action-rules hook no longer fires on Bash/PowerShell commands
watch: [brickyard:src/brickyard/daemon/deniedskill.py, brickyard:src/brickyard/daemon/core_console.py#ConsoleSteps.denied_skill]
class:
  - wish: whose job a refused step is (合并归 merge queue；删除、push 是故意不放的边界；两条规定打架就发问题卡)
  - habit: what to do instead of the refused call, and not to retry it another way
  - interface: the rest
when: Just before a Bash/PowerShell call of a kind the permission check refused 2+ times in this family (runtime hook, context only, once per instance and line). The daemon adds a line the first time a kind reaches 2 and commits it to the family's knowledge repository; delete a line and its paragraph to drop it.
head: Calls like this one were refused by the permission check before; nobody can approve them headless
each: trigger
trigger:{nl}

@@ known.git-merge
class:
  - wish: 合并归 daemon 的 merge queue 管，别自己合
  - interface: the rest
watch: [#known, #text_of, brickyard:src/brickyard/turnaudit.py#denial_key, brickyard:src/brickyard/daemon/worktrees.py#tools, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

`git … merge` 在代码 worktree 里会被权限拒绝：合并归 daemon 的 merge queue 管，别自己合。把改动提交在自己的分支上，然后 `ab done`（合并后才能做的事用 `--after-merge` 写上）；要用别的分支的改动，等它先合进你分支的基线（brief 里 from 后面那个），merge queue 会把你的分支 rebase 上去。知识冲突卡让你在自己的知识工作目录里运行的 `merge card/<id>` 或 `merge origin/<分支>` 是放行的，照卡做。

@@ known.git-checkout
class:
  - habit: 撤回自己的改动用 Edit 改回去，或 `git revert` 自己的提交
  - interface: the rest
watch: [#known, #text_of, brickyard:src/brickyard/turnaudit.py#denial_key, brickyard:src/brickyard/daemon/worktrees.py#tools]

`git … checkout -- <文件>` 在共享计划仓库里会被权限拒绝（R5987）：它会把别的实例没提交的改动一起覆盖掉。看旧版本用 `git -C <dir> show <rev>:<path>`；撤回自己的改动用 Edit 改回去，或 `git revert` 自己的提交。

@@ example
class: interface
watch: [#text_of]

；例：`{example}`

@@ refused
class: interface
watch: [#text_of]

`{call}` 这类调用在后台被权限拒绝过 {n} 次{ex}。

@@ refused.reasons
class:
  - habit: 这不是缺授权；别换个工具重试
  - wish: 两条规定打架，发问题卡问用户
  - interface: the rest
watch: [#text_of]

被拒理由（自动审查给的类别）：{reasons}。这不是缺授权：先找出是本族哪条规定或任务里的哪句话让它这样判；如果这一步正是另一条规定要你做的，就是两条规定打架，发问题卡问用户，别换个工具重试。

@@ refused.no-reason
class:
  - habit: 别重试，也别换个样子绕过去
  - wish: 先想这一步该不该由你做（合并归 merge queue；删除、push 这类是故意不放的边界）
  - interface: the rest
watch: [#text_of]

别重试，也别换个样子绕过去。先想这一步该不该由你做（合并归 merge queue；删除、push 这类是故意不放的边界）；能拆成已经授权的单条调用就拆；确实缺授权，用 `ab post --to user --type unblock` 或发问题卡问用户。
