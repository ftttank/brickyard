The words knowtrees.py gives an instance: the knowledge-only cards, and the refusals of a member's hand-in. How this
file is written: prompttext.py.

@@ take.no-repo
class: interface
watch: [#take_member, brickyard:src/brickyard/memberwork.py#done]

this board has no knowledge repository to take knowledge into

@@ take.nothing
class: interface
watch: [#take_member, brickyard:src/brickyard/memberwork.py#done]

nothing

@@ take.not-at
class: interface
watch: [#take_member, brickyard:src/brickyard/memberwork.py#done]

the host has ab/{iid} of your knowledge clone at {got}, not {sha}: push it again (`ab done` does)

@@ take.branch-failed
class: interface
watch: [#take_member, brickyard:src/brickyard/memberwork.py#done]

the host could not make the branch {br} in its knowledge repository: {out}

@@ take.commit-failed
class: interface
watch: [#take_member, brickyard:src/brickyard/memberwork.py#done]

the host could not commit what an earlier run of this card left in its knowledge folder on the host: {out}

@@ conflict
class:
  - habit: 按两边的意思合好这些条目
  - wish: 只改知识，不碰代码
  - interface: the rest
watch: [#conflict_body, #land, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

卡 {iid} 的知识分支 {br} 合进知识仓库 {repo} 时冲突（两张卡改了同一条知识）：{files}。已撤销这次合并，{iid} 的知识暂时没进主干。

在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹）运行 `git -C <那个文件夹> merge {br}`，按两边的意思合好这些条目并提交。你的卡 done 后 daemon 把你的分支合进主干，{br} 随之合入并删除。只改知识，不碰代码。

@@ member-conflict
class:
  - habit: 按两边的意思合好冲突的条目
  - wish: 只改知识，不碰代码
  - interface: the rest
watch: [#member_conflict_body, #take_member, #land, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

成员交卡 {iid} 时推来的知识（知识仓库里的 {ref}）和主机上这张卡原有的知识分支 {br} 冲突，已撤销合并，成员的那份暂时没进 {br}。

在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹，下面写作 <dir>）做，每条 git 单独运行：
1. `git -C <dir> merge {br}`。报没有这个分支，就是它已经合进主干并删除，跳过这步。
2. `git -C <dir> diff HEAD...{ref}` 列出成员那份的改动（整个文件用 `git -C <dir> show {ref}:<path>` 看）。不要 merge {ref}，这个写法没有授权。把这些改动写进你目录里的条目，冲突的按两边的意思合好，然后提交。
3. 第 1 步合进了 {br}，就先 `ab wait` 到 `--on after:{iid}`，回来再 done：{iid} 的代码可能还没合并，它的知识不能先进主干。

你的卡 done 后 daemon 把你的分支合进主干。只改知识，不碰代码。

@@ rejected
class:
  - wish: 只改知识，不碰代码
  - interface: the rest
watch: [#rejected_body, #land, brickyard:src/brickyard/knowcheck.py#check_index, brickyard:adapters/claude_code/runtime_claude.py#builtin_rules]

卡 {iid} 的知识分支 {br} 合进知识仓库 {repo} 时，仓库的提交检查拒收了它（技能文件的文件头读不出来，或知识条目不合规）。已撤销这次合并，{iid} 的知识暂时没进主干。检查报的问题：
{lines}

在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹）运行 `git -C <那个文件夹> merge {br}`。同一个检查可能再报一遍，合并就停在未提交的状态，这是正常的；没再报也一样要改。改好上面列的文件再提交。你的卡 done 后 daemon 把你的分支合进主干，{br} 随之合入并删除。只改知识，不碰代码。
