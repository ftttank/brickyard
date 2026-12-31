# brickyard

**Long-running coding agents without a long-running agent.**

## 1. State of the art
Agent coding jobs now run for days, far beyond one context window. Two common approaches (Fig. 1):
a **long-context planner**, one long session that dispatches workers and compacts itself when full
[1, 2]; and a **planner-free loop**, fresh sessions rerunning one prompt over a growing progress file
[6, 8]. Roughly the centralised / decentralised split in multi-agent surveys [9]. Open-source control
planes [3, 4, 5] schedule well but still keep one long session per large task.

![Fig. 1](docs/figures/fig1-three-paths.svg)

*Fig. 1. Three paths: where memory lives, who plans.*

## 2. Our idea
**One round = one card.** Every request, question and follow-up is a card on a shared board. A worker
instance is started for one card and stopped once it holds no card: no LLM session outlives its card.
A worker that needs sub-tasks posts child cards and waits on them; a follow-up from the user is a new
card that quotes the old one; a worker whose context reaches a set size (150k tokens by default) writes a
hand-off and a fresh instance continues the same card. Each worker gets only its card's context: the
card, the thread it builds on, and the knowledge entries on the files it touches. All memory lives
outside sessions (board, plan files, knowledge entries anchored to code, git). Two deterministic programs,
neither an LLM, run the workers: the **daemon** decides which workers should start or stop and runs the merge
queue; the **executor** does the work on its machine: it starts, wakes, hands over and stops them.

It is Kubernetes' design applied to LLM workers (Fig. 2) [10]: workers as stateless Pods, the board as
etcd, the daemon as the reconcile loop, the executor as the kubelet, merge-queue tests as admission control.
The daemon is still one centre on one machine (it decides what runs and lands the code); it is plain code,
not a model. Where the analogy breaks we add patches; those are not the contribution.

![Fig. 2](docs/figures/fig2-arch-k8s.svg)

*Fig. 2. Our components and their Kubernetes counterparts.*

### What this design buys (PRELIMINARY)
*Numbers: snapshot of 2026-12-17, covering 2026-11-21 to 2026-12-17, from our own run logs on one machine.
They describe our use. The first same-task trials against other ways of working are under
"Against other ways of working" below: so far brickyard is not cheaper or faster there.*

- **Effectively unbounded context.** No single context has to hold the project. Long work is split into
  cards, each starting fresh with only what it needs; a card that outgrows its window is handed to a fresh
  instance. What one card learns reaches later ones through its result and through knowledge entries
  anchored to code, which are flagged for review when a change to that code touches a name they mention. The limit is what earlier cards wrote down: this
  is external memory, not a solved long-term memory.
  *Measured:* over 3,011 workers on this project, the peak context of a worker has a median of 53k tokens, and
  90% stay within 132k; the 6 longest interactive sessions on the same machine peaked at 851k to 967k (Fig. 4).
  Weak spot: of the 1,782 workers that were listed knowledge entries at the start, about 30% opened one of them.
- **Every task of a project in one framework.** Code changes, questions to the user, reviews, audits and
  follow-up checks are all cards on the project's one board, run by one daemon under one policy (daily
  budget, parallel caps, which actions must be asked first). Workers run in parallel; the merge queue
  serialises their code through the tests; the user answers everything in one console.
  *Measured:* at most 10 workers ran at once in one project and 21 across all projects on the machine. While
  anything ran, about 2.1 ran at once on average, and 6 or more only 6% of that time (this is overlap, not a
  speed-up). On this project the merge queue landed 823 commits and sent work back 166 times (105 conflicts,
  53 failed tests, 8 other).
- **Spend: meant to be lower, not so in our trial.** Each model call carries one card's context instead of a
  whole long session (Fig. 4 shows the per-call gap); scheduling is plain code and costs no tokens; a
  worker with no card is stopped; an optional daily budget limits the total.
  *Measured on the same tasks:* short chains of steps cost about 1.6 times as much as in one long session (below).
  *Simulated earlier:* replaying our logged model calls at list prices, the cards cost about 69% of the same work
  placed in one long session (95% interval 65% to 73%; 347 task threads with no parallel work, all projects).
  The simulation let the long session make as many model calls as the cards did; the trial did not bear that out.
  Cost per turn was higher when more
  ran at once: a median of $0.43 with 1 to 2 turns running, $0.71 with 6 or more (task difficulty not
  controlled; turns a worker ran by itself, woken by its own background job, are not counted).

**Against other ways of working (PRELIMINARY).** *Old tasks of this repository done again from their old starting
point, 2026-12-27 to 12-31, same model and rules for every way, two runs each, graded by the tests that landed with the original
change (the questions: asked once each, graded by a second model). Few tasks, one machine. Metrics and verdict rules were committed first; later changes to the
bench are listed in [tools/replay_bench](tools/replay_bench/README.md) and [tools/memory_bench](tools/memory_bench/README.md).*

| Trial | brickyard | Compared with | Reading |
|---|---|---|---|
| Steps that follow each other: 3 lines of 3 steps, 6 runs each | $46.1, 274 min, 13 of 18 steps right at first hand-in | One long session that may use sub-agents: $29.8, 159 min, 10 of 18. A new session per step with a progress file: $31.8, 197 min, 11 of 18 | Dearer on every line; slower than the long session. The quality difference is too small and uneven to count |
| 8 independent tasks at once, mean of 2 runs | 1 worker 31.5 min, $6.73; 4 workers 14.5 min, $6.40; 8 workers 13.6 min, $5.99 | One session with 8 sub-agents: 10.5 min, $4.68 | 4 workers are 2.2 times as fast as 1 at no extra cost, 8 hardly faster (overlapping files left 6 pieces of work). The single session was faster and cheaper. All passed everywhere |
| 30 questions on decisions at least 3 weeks old | 30 right, $0.30 each | A progress file generated from the same records: 30, $0.22 each. The code repository alone: 25, $0.19 each | Written records can be found again; the board is no better than a file. 30 against 25 is not significant (p = 0.06) |
| 8 tasks whose worker once opened a knowledge entry, 16 runs each | With the entries: 15 of 16 right at first hand-in, $1.34 on the task ($3.01 with a new board's one-time check of its entries) | Without them: 16 of 16, $1.08 | No help visible; the tasks were clear enough to do without |

*Not measured yet:* 16 workers, workers killed half way, work with long pauses between steps, a progress file kept by
hand, effects over months.

**How it does in daily use.** *Counted on 2026-12-27 from this project's own board, run logs and git. There is no
comparison group: these numbers say how our use went, not that it went better than with another setup.*

| What | Result | How it is counted |
|---|---|---|
| Rework after merge | 33 of 298 cards (11%) | Cards whose program or prompt change landed 2026-12-08 to 12-18. Reworked: within 7 days a later card repaired a fault or omission of that change. |
| Finished unattended | 160 of 184 cards (87%) | Cards the user had allowed to make changes, posted 2026-11-25 to 12-25. Unattended: done with no question to the user, permission or stop on the card or any card under it. |
| Finished after an interruption | 100 of 101 (99%) | Times a worker was cut off while holding a card, 2026-11-21 to 12-26: 62 usage limit, 24 process died, 7 network, 8 model unavailable. The other one was cancelled by the user. |
| ... and picked up again without the user | 79 of 101 (78%) | After a process death only 7 of 24: on 2026-12-07 the user had to press Stop 16 times before another worker could take the card. |

How far to trust them:
- *Rework:* an automatic rule (a later fix touched the same lines) flagged 115 cards, but reading them confirmed only
  31, so the figure comes from reading every candidate. The readers were two AI passes, not a person: the second,
  not shown the first, found 26 (9%); counting every borderline case gives 13% to 14%. Repairs after 7 days are missed.
- *Unattended:* of 30 such cards read by hand, 2 had left a step or a part undone. A follow-up the user sent as a new
  card is not counted as stepping in, nor is anything done outside the board.
- *Not measured:* whether the user was satisfied with a result, and how much work was redone after an interruption.

## 3. Why feasible
Anthropic's C-compiler run [7] (~16 parallel containers, ~2 weeks, ~2,000 cold-start sessions) already
shows stateless sessions plus external memory can carry a real project, with no planning, one goal and
no human. We keep that and add structure.

## 4. Prototype (PRELIMINARY)
![Fig. 3](docs/figures/fig3-card-tree.svg)

*Fig. 3. One real hour of the prototype developing itself (board log + git). Each session sees only its
own card; the merge queue serialises the code.*

![Fig. 4](docs/figures/fig4-context-growth.svg)

*Fig. 4. Context per model call: 3,011 one-round workers (2026-11-21 to 2026-12-17) vs. the 6 longest
interactive Claude Code sessions on the same machine.*

## References
1. Cursor, blog post on scaling long-running agents (planner/worker). https://cursor.com/blog/scaling-agents
2. Gas Town, the "Mayor" orchestrator. https://github.com/gastownhall/gastown
3. OpenAI Symphony. https://github.com/openai/symphony
4. Kelos. https://github.com/kelos-dev/kelos
5. LoopX. https://github.com/loopx-project/loopx
6. G. Huntley, the Ralph loop. https://ghuntley.com/ralph/
7. Anthropic, building a C compiler with parallel Claude sessions. https://www.anthropic.com/engineering/building-c-compiler
8. Anthropic, "Effective harnesses for long-running agents". https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents
9. Tran et al., "Multi-Agent Collaboration Mechanisms: A Survey of LLMs", arXiv:2501.06322. https://arxiv.org/abs/2501.06322
10. Kubernetes controllers and the reconcile loop. https://kubernetes.io/docs/concepts/architecture/controller/

## Quick start (no account, no agent)
Needs Python 3.11+ and git. The core uses the standard library only.
```
git clone <this repo> brickyard
cd brickyard
pip install -e .[test]

python -m brickyard.ui.demo <empty-dir>                      # builds a demo family with fake agents
python -m brickyard.ui --family-dir <empty-dir>/.planning/demo   # console on http://127.0.0.1:8765
```
The demo uses an echo runtime: no model is called and no process is started. The board alone:
```
ab --board <dir>/_board init
ab --board <dir>/_board --as docs post --to scripts --title "fix the sync script"
ab --board <dir>/_board --as scripts inbox
```
Running real agents (Claude Code) takes the steps in the Chinese section "试用" below.

## Current limits
- **Windows only in practice.** Developed and run on Windows 11. The core has POSIX branches (file locks,
  process flags), but the daemon, watchdog and resident supervisor have never been run on Linux or macOS.
- **One owner host.** The board, the daemon and the merge queue stay on one machine; the board is a local
  file and the console binds to `127.0.0.1`. Others can join as members (`src/brickyard/members.py`): the
  owner turns on Cooperate, which publishes the console through Tailscale Funnel; each member uses a
  per-person token and gets code from the host's git service (`gitserve.py`). This puts the console on
  the public internet while Cooperate is on. A member's cards run on the member's own machine, login and
  quota; no real second machine has been in use yet.
- **Claude Code is the only agent backend in daily use.** `adapters/claude_code` is the one that is
  exercised; `adapters/codex` (Codex CLI) and `adapters/acp` (any agent CLI that speaks the Agent Client
  Protocol, Gemini CLI by default) drive other vendors' own CLIs; `adapters/deepseek` runs Claude Code itself
  on DeepSeek's Anthropic-compatible endpoint (not yet run with a real DeepSeek key). The
  core contains no vendor names (a test enforces it), and
  `docs/adapters.md` describes how to add a backend.
- **The full agent loop has not been tried on a clean machine.** Nothing is installed into `~/.claude` or
  a project's settings: each Claude Code instance gets its hooks on its own process (`--settings`, from
  `adapters/claude_code/hook_entry.py`) and skills are off. What it needs is a plan folder with a board and
  the policy file (steps in "试用" below); only the maintainer's machine has run it.
- **Not on PyPI.** `adapters/` and `docs/rules.md` are outside the Python package, so use a git clone
  (`pip install -e .`), not a built wheel.
- Docs under `docs/` are written for the agents and the maintainer. Ids like `R123` in comments and commit
  subjects are items on the maintainer's own board.

## Layout
| Path | What |
|---|---|
| `src/brickyard/` | **core** — board (event log, CAS claims, leases), inbox, identity, CLI, daemon, console, resident supervisor (`resident.py`). No vendor names (enforced by a test). |
| `prompts/` | every word an instance is given, apart from the program: the shared rules and the program's texts. A running copy reads them from a prompt pack made from here (`src/brickyard/promptpack.py`), so new wording needs no restart or reinstall |
| `docs/rules.md` | neutral coordination rules loaded by every adapter |
| `adapters/<vendor>/` | runtime/injection/telemetry glue for one vendor |
| `tests/` | zero-token tests: real CLI in subprocesses + scripted fake agents |
| `metrics/` | measurement scripts (cross-session traffic per session-day) |
| `tools/mcp-gateway/` | optional: one MCP server that fronts many, to keep tool lists short |

## CLI
```
python -m brickyard [--board DIR] [--as WORKLOAD] [--instance ID] <cmd>
  init | whoami | post --to W [--kind request|decision|change|report|notice|incident] --title T [--body B] [--after R1,R2]
  list [--mine] [--state live|open|claimed|done|cancelled|all] | show ID
  claim ID [--lease 4h] | renew ID | release ID | done ID --fields-file F (the result as JSON, src/brickyard/result_schema.json) | cancel ID [--reason] | read ID
  inbox [--peek] [--all]
```
Exit codes: 0 ok, 2 usage/identity, 3 conflict (lost CAS), 4 not found/not allowed.
The installed commands `ab` (short name) and `brickyard` are the same CLI.

## Developing brickyard while it runs your boards
The maintainer works in a development checkout whose `origin` is this repo; merged work goes up with `ab publish`,
or by itself while Cooperate is on. The machine does not run the development checkout: it runs a separate
*run copy*, a local clone of the development repo with its own venv (`pip install -e`), named in
`~/.config/brickyard/config.toml`:
```
[release]
path = "<dir>/brickyard-stable"
python = "<dir>/brickyard-stable/.venv/Scripts/python.exe"
```
The run copy's checked-out branch tracks the development repo's `master` through a remote whose url is that
repo's local path (`git clone <dev checkout> brickyard-stable`). With that section, every process brickyard
starts itself (daemon restart, watchdog, console) uses the run copy, and a daemon started from another checkout
hands over to it after its first tick. Each time the merge queue lands branches on the development `master`, the
daemon fast-forwards the run copy to it in the same train (no network: it fetches from the local path) and
reinstalls only when `pyproject.toml` changed; the daemon and console notice their loaded files changed and
restart themselves. A change of `prompts/` alone is live at once, with no restart. **Merged is live.** A run copy with local changes or commits of its own is not moved: the
daemon posts a notice instead. A fast-forward that fails half way is taken back, and the next merge tries again. The old daemon has already ended when the new code starts: if that fails, the
watchdog (when installed) tries again; without
`[release]` everything runs from the checkout that started it.

## Board format
`<project>/.planning/<family>/_board/board.jsonl`, append-only, one event per line:
```
{"seq":12,"t":1763400131.2,"ts":"2026-11-17T11:22:11-06:00","op":"post","id":"R12","kind":"request","to":"scripts","from":"docs","title":"…","body":"…","after":[],"refs":[]}
{"seq":13,…,"op":"claim","id":"R12","by":"scripts","instance":"3cb73573","lease_s":14400}
{"seq":14,…,"op":"done","id":"R12","instance":"3cb73573","fields":{"conclusion":"scripts/sync.py fixed; restart the service","explain":"…","basis":[…]}}
```
A `done` event carries the result as `fields` (the JSON handed in with `--fields-file`); older events may
carry a `result` string instead.
`board.md` is a regenerated view. State is computed from the events: cards closed long ago are
folded into `snapshot.json` (their events move to `archive/`), the rest is read from the log.

## Tests
```
python -m pytest tests -n auto        # the whole suite, no model calls; drop `-n auto` without pytest-xdist
python -m pytest tests/test_board.py  # one file
```

## Changelog
See [`CHANGELOG.md`](CHANGELOG.md): one section per `ab publish` upload, or, while Cooperate pushes every merge,
one section a day (the day's first merge train writes what landed since the last section); newest first.

## License
Apache License 2.0, see `LICENSE`.

## 试用：接上 Claude Code 的完整步骤（中文）

**它怎么干活**：会话之间不互发消息，请求和结果都发到共享看板、按 workload 名字寄送。一轮 = 一张卡：
一张卡起一个实例，实例手里没有卡了就被停掉（一卡一实例，没有一直开着的 worker）；
某个 workload 积压独立的卡时并行多开实例；请求方标了 `--wait`，做事方完成后会叫醒它。
分工：守护进程（daemon）决定该起谁、停谁，并管合并队列；执行进程（executor）在本机真正启动、叫醒、交接和停止实例。两者都是普通程序，不是模型。
默认全自动：起实例、上下文到 15 万 token（rotate_at_tokens）时交接给新实例接着做同一张卡、扩缩、暂停/恢复都按你设的策略执行，只有超出策略的动作才问你。

### 1. 安装
```
git clone <this repo> brickyard            # 下文 <REPO> = 它的绝对路径
pip install -e <REPO>[test]                 # Python ≥ 3.11，核心只用标准库
```
用 Gemini 时走 ACP 适配器（`adapters/acp`）：装好 Gemini CLI（`npm i -g @google/gemini-cli`）并用它自己登录一次；
brickyard 不存凭据。已设 `AB_GEMINI_SA_FILE`（Vertex 服务账号）的，Gemini CLI 照样用它走 Vertex。

### 2. 选一个项目和计划
项目用 planning-with-files 的布局：家族顶层计划 `<project>/.planning/<family>/`，各工作线 `<project>/.planning/<family>--<workload>/`。
```
python -m brickyard --board <project>/.planning/<family>/_board init      # 建看板（只新建这个目录）
```
在 `<family>/task_plan.md` 里加一张规格表（reconcile 和守护进程都读它）：
```
## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 2 | scripts/ | 共享脚本 |
| docs    | long | ai | running | 1 |  |  |
```

### 3. 不用给自己的会话装任何东西
executor 启动的实例自带规则（启动 brief + 当下给出的 action rule）和 hook（只加在那个进程上，不动
`~/.claude` 和项目的 settings）。你自己开的交互会话不接看板 hook、也没有单独的规则文件：要交给看板的事用
`python "<REPO>/adapters/claude_code/abx.py" ab post …` 发出去，headless 实例做不了的步骤用 `/unblock` 一次做完。

### 4. 启动守护进程
```
python -m brickyard.daemon --family-dir <project>/.planning/<family> init-policy     # 写 ~/.config/brickyard/policy.json 模板（已有则不动），然后改
python -m brickyard.daemon --family-dir <project>/.planning/<family> tick --dry-run   # 只打印它会做什么
python -m brickyard.daemon --family-dir <project>/.planning/<family> run             # 一直运行；Ctrl-C 停
```
`run` 会自己把 executor 带起来，不用另外启动（策略 `owner_executor` 默认开；关掉或它没在跑时，由守护进程自己做这部分）。

`init-policy` 写进去的默认运行时是 **resident**：每个实例是一个 `claude -p --input-format stream-json`
进程，从起实例开着，到它手里的卡结束、实例被停为止（中间等子卡或等你回答时进程留着，回来接着同一个会话），由一个小 supervisor 托管，监听自己的 `127.0.0.1` 端口
（默认 47200–47299，像每个实例一个 uvicorn worker）。executor 只往端口发回合、读 `/health`；
守护进程、executor 或控制台重启不影响它们，重启后按 `_runtime/instances.json` 里记的端口和 pid 重新接上，不会重复启动；
supervisor 或 claude 进程死了，实例记为 failed，再按原规则补一个新实例。
权限默认 `acceptEdits` + 需要询问的一律拒绝，只放行看板命令（`abx.py` shim）；skill 和斜杠命令关掉。
- 资源：每个开着的实例约 200–400 MB 内存（claude 进程，外加你设置里的 MCP 服务器）+ 约 30 MB（supervisor），
  空闲时不调用模型、几乎不占 CPU；6 个实例约 1.5–4.5 GB。
- 花费上限：当天预算用完后照旧不再发回合；但 resident 模式的进程没法按回合设 `--max-budget-usd`
  （那是整个进程寿命的上限），需要的话设 `runtime.options.max_process_usd`。
- 想回到“每回合一个 `claude -p --resume` 进程”：`policy.json` 里 `runtime.options.mode` 改成 `per_turn`。
- 在终端里接着某个实例聊：先停掉它的进程（spec 里 Desired 改成 `paused` 等下一次 tick，或
  `python -m brickyard.resident stop --port <端口>`），再 `cd <workdir> && claude --resume <实例 id>`。
  同一个会话不要让两个进程同时开着。

### 5. 默认策略（`~/.config/brickyard/policy.json`，你设一次）
所有计划共用这一个文件：顶层对所有计划生效，`families.<计划文件夹名>` 里写只给某个计划的设置。计划文件夹里不再有自己的 policy.json（R4805），有也不读。
| 键 | `init-policy` 模板 | 7 个 workload 的建议值 | 含义 |
|---|---|---|---|
| `max_total` | 6 | 6 | 整个家族同时存在的实例 |
| `max_concurrent_turns` | 6 | 3 | 同时在跑的回合（花额度的是回合） |
| `usd_per_day` | 不写（没有上限） | 30 | 失控刹车，要自己加上；订阅下这个数是估算 |
| `require_approval` | spend_over_budget, over_cap, irreversible, direction, install | 同左 | 这些动作永远先问你 |
| `rotate_at_tokens` / `autostart_handoff` | 150000 / true | 150000 / true | 上下文到 15 万 token 提醒交接，交接后自动起新实例（不看模型窗口多大） |

### 6. 看状态
```
python -m brickyard.control reconcile --family-dir <project>/.planning/<family>   # 生成 <family>/dashboard.md
python -m brickyard.daemon --family-dir <project>/.planning/<family> status       # 实例（含 resident 端口）、花费、等你处理的、最近动作
```
`dashboard.md` 顶部"Waiting on you"就是要你批的；批：`python -m brickyard.daemon ... approve <id>`。

### 7. 卸载 / 回滚
1. 停守护进程（Ctrl-C），executor 约 10 分钟后自己退出。各实例的 claude 进程不随它们退出：先把 spec 里各 workload 的 Desired 改成 `paused`
   再跑一次 `tick`（当即停，不交接：手里的卡退回队列，由新实例从头做），或逐个 `python -m brickyard.resident stop --port <端口>`（端口见 `status`）。
2. 不用删 hook 或规则文件：实例的 hook 只加在它自己的进程上，`~/.claude` 和项目的 settings、`CLAUDE.md` 都没被改过。
3. 把 `<family>/_board` 改名（hook 立刻全部静默）；`_runtime/`、`decisions.jsonl` 留作记录。
项目文件和计划文件本身不会被这些步骤改动。
