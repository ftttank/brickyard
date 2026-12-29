The words core_merges.py puts on cards: the knowledge cards go to the family, a returned delivery to the member's
instance, the run copy's notice to the user (an instance reads it when the user hands the card on). How this file is
written: prompttext.py.

@@ release.why.dirty
class: interface
watch: [#MergeSteps.release_follow_done]

运行版里有未提交的改动；在运行版目录里清掉这些改动（git status）后，下一趟合并会自动快进

@@ release.why.diverged
class: interface
watch: [#MergeSteps.release_follow_done]

运行版有开发 master 里没有的提交（分叉了）；在运行版目录里去掉多出的提交（git log）后，下一趟合并会自动快进

@@ release.why.detached
class: interface
watch: [#MergeSteps.release_follow_done]

运行版不在跟踪的分支上；在运行版目录里切回跟踪的分支（git switch，分支名见下面的输出）后，下一趟合并会自动快进

@@ release.why.fetch-failed
class: interface
watch: [#MergeSteps.release_follow_done]

从本机开发仓库取 master 失败（原因见下面的输出）；下一趟合并会再试

@@ release.why.prompts
class: interface
watch: [#MergeSteps.release_follow_done]

新的提示词包没通过检查（原因见下面的输出），新合并的提示词没有生效；要修的是 prompts/ 里的文件：合入修好的提交后，下一趟合并会自动取包

@@ release.why.error
class: interface
watch: [#MergeSteps.release_follow_done]

运行版前移时出错（原因见下面的输出）；下一趟合并会再试

@@ release.pip.title
class: interface
watch: [#MergeSteps.release_follow_done]

[release] 运行版已前移，但 pip install -e 失败

@@ release.pip.body
class: interface
watch: [#MergeSteps.release_follow_done]

合并列车落地后运行版 {path} 已快进到 {new}，pyproject.toml 变了，但重新安装失败（代码已换成新版，新依赖/入口没装上）。请手动运行（运行版 python 的路径是 ~/.config/brickyard/config.toml 里 [release] 的 python）：

"<运行版 python>" -m pip install -e "{path}[test]"

{output}

@@ release.behind.title
class: interface
watch: [#MergeSteps.release_follow_done]

[release] 运行版没跟上开发 master：合并的改动还没生效

@@ release.behind.body
class: interface
watch: [#MergeSteps.release_follow_done]

合并列车落地了 {branch}，但 {path} 没有前移或没有用上新的提示词：{why}。

{output}

@@ knowledge.conflict.title
class: interface
watch: [#MergeSteps._knowledge_cards]

[knowledge] 卡 {iid} 的知识合进知识主干时冲突

@@ knowledge.rejected.title
class: interface
watch: [#MergeSteps._knowledge_cards]

[knowledge] 卡 {iid} 的知识没通过知识仓库的提交检查

@@ return.missing
class: interface
watch: [#delivery_return_text, "brickyard:src/brickyard/remote.py#delivery"]

主机上没有你推的分支 {br}：在这张卡的工作树里确认改动已提交，再 `ab done`（它会把 {br} 推到主机）

@@ return.other-commit
class: interface
watch: [#delivery_return_text, brickyard:src/brickyard/remote.py#delivery]

主机上 {br} 的最新提交是 {got}，不是交卡时写的 {sha}：交卡后分支又被推过。把要交的改动都提交在这张卡的工作树里，再 ab done 一次（它自己推分支、写提交号），之后不要再推 {br}

@@ return.no-files
class: interface
watch: [#delivery_return_text]

git 没列出文件

@@ return.conflict
class: interface
watch: [#delivery_return_text, "brickyard:src/brickyard/remote.py#delivery"]

{br} 变基到 {base} 时冲突（{files}）：在这张卡的工作树里 `git rebase origin/{base}`，解决冲突，再 `ab done`（它会把 {br} 推到主机）

@@ return.exit-code
class: interface
watch: [#delivery_return_text]

退出码 {code}

@@ return.tests-failed
class: interface
watch: [#delivery_return_text, brickyard:src/brickyard/remote.py#delivery]

{br} 变基到 {base} 后测试没过（{names}）：修好、提交，再 ab done（它自己推分支）

@@ return.member
class: interface
watch: [#delivery_return_text]

成员

@@ return
class: interface
watch: [#delivery_return_text]

合并队列没合 {br}（{sha}），卡退回给 {member}：{what}。{if show}
{if failed}失败详情{end}{if no failed}输出末尾{end}：
```
{tail}
```{end}
