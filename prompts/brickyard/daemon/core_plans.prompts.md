The words core_plans.py gives an instance: how to repair a plan's branch that did not land. How this file is written:
prompttext.py.

@@ repair.how
class:
  - habit: 每个提交保留原来的标题，不要合并成一个；不要删 {br}
  - interface: the rest
watch: [#PlanSteps._repair_how, #PlanSteps.plan_done]

怎么处理：{br} 是整个 plan 的改动，plan 的卡都已做完，合进 {base} 就是上线。你的工作树从 {base} 开出，不从 {br} 开：在里面 `git -C <你的工作树> cherry-pick {base}..{br}` 把整个 plan 的提交拿过来，冲突或失败的测试在这里修好，再 ab done；合并队列把你的分支合进 {base}，整个 plan 就随它上线。
每个提交保留原来的标题，不要合并成一个：守护进程按标题核对 {br} 的提交是不是都进了 {base}，少一个就会再试合 {br}。某个提交不再需要时，用 `git commit --allow-empty` 留一个同标题的空提交，正文写明原因。
如果问题不在这些提交里（例如跑测试的环境），修好后直接 ab done，队列会重新合 {br}。不要删 {br}。
