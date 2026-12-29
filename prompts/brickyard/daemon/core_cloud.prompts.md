The words core_cloud.py puts on cards: the knowledge card goes to the family, the others to the user (an instance reads
them when the user hands the card on). How this file is written: prompttext.py.

@@ sync.main-repo
class: interface
watch: [#CloudSteps.merge_sync_done]

主仓库

@@ sync.join-tests-failed.title
class: interface
watch: [#CloudSteps.merge_sync_done]

[merge] 并入 GitHub 上的 {name} 后测试失败，没有并入

@@ sync.join-tests-failed.body
class: interface
watch: [#CloudSteps.merge_sync_done]

本地主分支和 GitHub 上的 {remote}/{name} 各有新提交。合并队列在旁边的检出里把两边合起来跑了全量测试，失败了：{failed}。主分支没动，本地的提交暂时推不上去。请在 {repo} 里手动 `git merge {remote}/{name}`、修好测试并提交；之后推送线程会照常推送。

@@ sync.conflict.title
class: interface
watch: [#CloudSteps.merge_sync_done]

[merge] 与 GitHub 上的 {name} 冲突，解决前不合并

@@ sync.conflict.body
class: interface
watch: [#CloudSteps.merge_sync_done]

合并队列把 GitHub 上的 {remote}/{name} 并入本地主分支时冲突了（别人推上去的改动和这边的改动改了同一处）：{files}。已撤销这次并入；解决前不合并，排队的分支都留在队列里。请在 {repo} 里手动 `git merge {remote}/{name}`、解决冲突并提交；之后合并队列照常合并，推送线程照常推送。

@@ sync.no-upstream.title
class: interface
watch: [#CloudSteps.merge_sync_done]

[merge] {repo} 没有 origin 远程，协作开着时不合并

@@ sync.no-upstream.body
class: interface
watch: [#CloudSteps.merge_sync_done, brickyard:src/brickyard/daemon/mergequeue.py#upstream]

协作开着，但 {repo} 找不到要同步的远程（origin 被删了）：这个仓库的合并停了，排队的分支都留在队列里。把 origin 加回来（`git -C {repo} remote add origin <云端仓库地址>`）后下一轮自动恢复合并。删 origin 时 git 会把主分支的跟踪配置一起删掉，所以云端分支和本地主分支不同名时（如云端 main、本地 master），还要运行 `git -C {repo} fetch origin` 和 `git -C {repo} branch -u origin/<云端分支> <本地主分支>`，不然会去同步云端的同名分支。关协作也要先和云端同步一次，所以没有 origin 时关不掉。

@@ push-guard.title
class: interface
watch: [#CloudSteps.push_guard_notice]

[push] {repo} 推送被隐私扫描拦下，没推到 {remote}/{name}

@@ push-guard.body
class: interface
watch: [#CloudSteps.push_guard_notice, brickyard:src/brickyard/daemon/mergequeue.py#push_scan, brickyard:src/brickyard/daemon/mergequeue.py#guard_check]

推送线程要把 {repo} 的主分支推到 {remote}/{name}，推送前扫描了云端还没有的那些提交（改动的内容、路径、提交说明、作者），找到了禁用词或私人信息（家目录路径、邮箱），这次没推。仓库自己的测试里也有这项扫描时（brickyard 就有），处理好之前排队的分支也合不进主分支。命中的地方（最多列 20 处）：
{listing}

每行是：提交号 在哪（文件、路径、提交说明或作者）: 命中的词 | 那一行。处理办法：
1. 真不该公开：改写这些还没推的本地提交把它去掉（只删在新提交里没用：旧提交照样会被推上去）。
2. 命中的是禁用词，而它其实可以公开：从计划文件夹的 {guard} 的 forbid 里删掉它，或把那个文件加进 allow（只放过文件内容，不放过路径、提交说明和作者）。家目录路径和邮箱不能这样放行，只能改写提交。
改完后推送线程会自己重扫并推送；同样的命中不会再发卡。

@@ knowledge-conflict.title
class: interface
watch: [#CloudSteps.knowledge_sync_done]

[knowledge] 知识仓库与云端 {remote}/{name} 冲突，未推送

@@ knowledge-conflict.body
class:
  - habit: 按两边的意思合并这些条目
  - wish: 只改知识，不碰代码
  - interface: the rest
watch: [#CloudSteps.knowledge_sync_done, brickyard:src/brickyard/daemon/knowtrees.py#land, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

推送线程把云端 {remote}/{name} 并入本机知识仓库 {repo} 时冲突（两边改了同一条知识）：{files}。已撤销这次并入，本机的知识提交暂时推不上去。在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹）运行 `git -C <那个文件夹> merge {remote}/{name}`，按两边的意思合并这些条目并提交。你的卡 done 后 daemon 把你的分支合进主干，推送线程随后推上去。只改知识，不碰代码。
