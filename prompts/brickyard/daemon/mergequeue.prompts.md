The words mergequeue.py gives an instance: the [merge] cards and the lines it adds to a test run's output. How this file
is written: prompttext.py.

@@ run.timeout
class: interface
watch: [#run_tests]

{nl}[merge queue] test run timed out after {timeout}s

@@ run.not-started
class: interface
watch: [#run_tests]

[merge queue] could not run {cmd}: {error}

@@ run.no-pytest
class: interface
watch: [#run_tests]

{nl}[merge queue] the suite's Python has no pytest; the branch is not at fault. Install the test extras into it: {python} -m pip install -e "<its checkout>[test]"

@@ output.cut
class: interface
watch: [#failure_text]

{nl}…（中间略，完整输出见文件）…{nl}

@@ output.tail
class: interface
watch: [#_output_text]

{nl}{nl}输出末尾：
```
{out}
```{nl}{nl}

@@ output.failure
class: interface
watch: [#_output_text, #failure_text, #save_output]

{nl}{nl}失败详情（测试名、断言、报错）：
```
{out}
```
{if file}完整输出（含逐条耗时表）：
```
{file}
```
{end}{nl}

@@ side.item
class: interface
watch: [#_side_text]

  {id}「{title}」{if result} 结果：{result}{end}{if no result}（还没有结果）{end}

@@ side.none
class: interface
watch: [#_side_text]

- （git 没找到改过这些文件的提交）

@@ base.title
class: interface
watch: [#base_item_text]

[merge] {base} 本身测试不过（合并队列暂停）：{if names}{some}{if more} …{end}{end}{if no names}退出码 {code}{end}

@@ base.no-names
class: interface
watch: [#base_item_text]

（没解析出测试名，整套测试在它上面就失败，看下面的输出）

@@ base.body
class:
  - wish: 把要装什么交给用户
  - interface: the rest
watch: [#base_item_text]

合并队列给 {branch} 等分支跑全量测试失败后，把失败的测试单独在 {base}（{sha}，不带任何分支）上又跑了一次，还是失败：坏的是 {base} 本身或跑测试的环境（解释器、依赖），不是这些分支。所以分支都没有退回、也不会各发一张卡，它们留在队列里：{base} 有新提交、或这张卡关掉后自动重试（R8890）。

在 {base} 上也失败的测试：
{names}{output}怎么处理：在你自己的 worktree 里查原因。代码问题：修好、提交、ab done，修复分支合入后其余分支自动重排；环境问题（如解释器缺包，实例里 pip install 会被拒）：用 ab post --to user --type unblock --parent <本卡> 把要装什么交给用户，再 ab wait <本卡> --on children；环境修好后 ab done 这张卡，队列就重试。仓库：{repo}，基线：{base}。

@@ after.title
class: interface
watch: [#base_item_text]

[merge] {base} 上线后补跑的全量没过：{if names}{some}{if more} …{end}{end}{if no names}退出码 {code}{end}

@@ after.body
class: interface
watch: [#base_item_text, #after_suite, #full_before]

有关测试不到一半、又没动核心部分的改动，相关测试通过就先上线，全量在后台补跑（R19224）。这次在 {base}（{sha}）上补跑没过，改动已经在用，尽快修。

失败的测试：
{names}

上次全量通过之后上线的提交（问题多半在其中一个，新的在前）：
{commits}{output}怎么处理：在你自己的 worktree 里跑上面失败的测试，看是哪个提交引起的，修好、提交、ab done；全量由合并队列或下一次补跑来跑，不用自己跑。仓库：{repo}，基线：{base}。

@@ item.conflict.title
class: interface
watch: [#item_text]

[merge] {br} 和 {base} 冲突：{files}

@@ item.conflict.see-body
class: interface
watch: [#item_text]

见正文

@@ item.conflict.no-files
class: interface
watch: [#item_text]

（git 没列出）

@@ item.conflict.what
class: interface
watch: [#item_text]

合并队列把 {br}（{name} 的工作，{n} 个提交）rebase 到 {base} 时冲突，已 rebase --abort，分支原样保留。

冲突文件：
{files}

@@ item.conflict.sides
class: interface
watch: [#item_text, #_side_text]

{nl}{nl}对方（分叉点之后已先落在 {base} 上、改过这些文件的提交）：
{theirs}

本方（{br} 上改过这些文件的提交）：
{ours}

@@ item.conflict.how
class:
  - habit: 动手前先判断是哪一种冲突，并把判断和理由写进 explain；保留对方的效果，不要只取自己一边；解完用 `git range-diff` 对照两边
  - wish: 先落地的为准；两边目的本身矛盾时不许自己选，交给用户
  - interface: the rest
watch: [#item_text]

{nl}{nl}动手前先判断是哪一种冲突（R1151），并把判断和理由写进 explain（阐述）：
1) 两边目的不矛盾，只是改到同一段代码：先落地的为准。保留对方的效果，在它之上重做本方的意图，不要只取自己一边；解完用 `git range-diff` 对照两边，确认对方的改动还在。
2) 两边目的本身矛盾（一个要 X，另一个要非 X），不存在同时满足两边的代码：不许自己选。用 ab post --to user --kind request 把两边的条目和目的并排列出、给出选项，然后 ab wait <本卡> --on after:<问题卡>。
若判定本方提交和对方已落地的是同一件事，用 rebase --skip 丢掉本方提交，再照常 ab done。

@@ item.tests.title
class: interface
watch: [#item_text]

[merge] {br} {if quick}快速轮测试没过：{end}{if no quick}{if rest}剩余全量测试没过：{end}{if no rest}全量测试没过：{end}{end}{if names}{some}{if more} …{end}{end}{if no names}退出码 {code}{end}

@@ item.tests.no-names
class: interface
watch: [#item_text]

（没解析出测试名，看下面的输出）

@@ item.tests.what
class: interface
watch: [#item_text]

合并队列把 {br}（{name} 的工作）rebase 到 {base} 后{if quick}先跑了快速轮（按预检的挑法选出的测试：守卫测试、改动文件对应的测试、上次失败的测试），失败在快速轮里，没再跑全量（R9754-3）{end}{if no quick}{if rest}快速轮通过后跑了剩余全量（快速轮和同一份代码上已通过的测试不再跑，R13200），失败在剩余全量里{end}{if no rest}跑了全量测试，没有 0 失败{end}{end}（失败不复跑，R11189），所以没合并；分支已恢复成原来的提交。{if stack}
这一批里它叠在 {under} 之上（那些已经通过并合并），二分查到是它让测试失败。{end}

失败的测试：
{names}

@@ item.tests.how
class:
  - habit: 修的时候只跑上面失败的测试和你改的文件对应的测试，不要跑全量
  - interface: the rest
watch: [#item_text]

{nl}{nl}修的时候只跑上面失败的测试和你改的文件对应的测试，不要跑全量：全量由合并队列跑（R9754-3）。

@@ item.refused.title
class: interface
watch: [#item_text]

[merge] {br} ff-only 合并被拒

@@ item.refused.what
class: interface
watch: [#item_text]

合并队列把 {br}（{name} 的工作）rebase 并测试通过后，ff-only 合并进 {base} 被拒。

@@ item.how
class: interface
watch: [#item_text]

怎么处理：简报里给你的工作树（下面写作 <wt>）已经带着这个分支的全部提交，不用再复制。在里面 `git -C <wt> rebase {base}`，冲突就改文件、`git -C <wt> add <文件>`、`git -C <wt> rebase --continue`；测试没过就修好再 commit；跑相关测试文件后 ab done，合并队列会再合并，合进去后工作树自动删掉。
本卡和原卡共用一份合并记录（R16438）：你的分支合进去，原卡就同时记成已合并；取消本卡，原卡的改动就不合了。
分支：{br}，worktree：{path}，实例：{name}（{id}）。

@@ queue.waits
class: interface
watch: [#test_turn.__enter__, #test_turn._take]

[test queue] another test run on this machine{if who} ({who}){end} has the cores; this one starts when it ends (R15512)

@@ queue.waited
class: interface
watch: [#_waited_line]

{nl}[test queue] waited {s}s for another test run on this machine (R15512)

@@ regen.not-removed
class: interface
watch: [#regen_file, brickyard:src/brickyard/precheck.py#regenerate_stale]

could not remove {f}: {why}

@@ regen.not-written
class: interface
watch: [#regen_file, brickyard:src/brickyard/precheck.py#regenerate_stale]

{cmd} did not write {f} (exit {rc}): {out}

@@ regen.markers
class: interface
watch: [#regen_file, brickyard:src/brickyard/precheck.py#regenerate_stale]

{f} still has conflict markers after {cmd}
