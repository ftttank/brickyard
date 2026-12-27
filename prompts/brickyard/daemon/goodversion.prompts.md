The words of a machine that went back to its last good version (daemon/goodversion.py, rollback.py): the repair card an
instance works on, the notice and the question to the user. How this file is written: prompttext.py.

@@ repair.title
class: interface
watch: [#Watch.repair]

修复：电脑 {name} 在新版 {bad} 上出错，已自动退回 {good}

@@ repair.body
class: interface
watch: [#Watch.repair, #Watch.settle, brickyard:src/brickyard/rollback.py#failed]

电脑 {name} 上的 {proc} 在 brickyard 新版 {bad} 上一直出错，已自动退回上一个好版本 {good}，正用旧版干活。这张卡的修复合并之后，它才会再试新版。

报的错（末尾部分）：

```
{error}
```

两个版本之间的提交，毛病多半在其中：

```
{commits}
```

怎么做：
1. 从最新的代码开始改，不要从旧版改。先照这台电脑的情况把毛病重现出来；重现不出来就写明试过什么，不要猜着改。
2. 改正那个毛病，或者撤掉引起它的提交。如果查明不是代码的问题，就不改代码，写明原因后交卷；交卷后那台电脑会再试一次最新版。
3. 重现毛病的那条测试要留下（引起过自动退回的毛病，测试一律留下），并确认同一处以前留下的这类测试仍然通过，免得修好这台又弄坏另一台。
4. 修复放在这张卡自己的提交里，不要拆成子卡：那台电脑看的是这张卡有没有合并。

@@ notice.title
class: interface
watch: [#Watch.report]

电脑 {name}：新版出错，已自动退回上一个好版本

@@ notice.body
class: interface
watch: [#Watch.report]

{proc} 在新版 {bad} 上一直出错，这台电脑已换回 {good}，继续干活。别的电脑不受影响。

已自动发出修复卡 {item}。修复合并之前，这台电脑一直用旧版，这段时间合并的其他改动在它上面也不会生效；合并后它会自己再试新版。

报的错（末尾部分）：

```
{error}
```

@@ ask.title
class: interface
watch: [#Watch.report]

电脑 {name} 退回了旧版 {good}，{if still}但旧版也出错{end}{if no still}同一个毛病又出现了{end}：接下来怎么办？

@@ ask.body
class: interface
watch: [#Watch.report, #Watch.settle]

{proc} 在新版 {bad} 上一直出错，这台电脑已换回 {good}。{if still}换回之后它仍然出错，多半不是新版的问题。{end}{if no still}这台电脑以前因为同一个毛病退回过一次，上次的修复没有修好。{end}为免反复花额度，没有自动发修复卡。你回答之前，它一直用旧版。

新版上报的错（末尾部分）：

```
{error}
```
{if still}
换回旧版后报的错：

```
{still}
```
{end}

@@ ask.repair
class: interface
watch: [#Watch.report]

派一张卡再修

@@ ask.repair.why
class: interface
watch: [#Watch.report]

让实例重新查原因；修复合并后这台电脑再试新版

@@ ask.retry
class: interface
watch: [#Watch.report]

不修，现在就再试最新版

@@ ask.retry.why
class: interface
watch: [#Watch.report]

适合毛病出在电脑本身而且已经好了的情况；还坏会再退回来

@@ ticks.title
class: interface
watch: [#Watch.tick_failed]

{proc} 还开着，但连续几轮都出错，派不了活

@@ ticks.body
class: interface
watch: [#Watch.tick_failed]

已连续 {n} 轮整轮出错。这个版本以前正常干过活，或者没有更早的好版本可换，所以没有自动退回。程序还在运行，会继续重试。

报的错（末尾部分）：

```
{error}
```
