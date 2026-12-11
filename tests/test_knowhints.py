"""R576: which knowledge entries a start brief lists for an item (brickyard.knowhints). The items are real
board items (title and body as posted; long quoted results shortened), the entries carry the real entries' front
matter and a few lines of their body."""
from brickyard import knowhints
from brickyard.itemview import knowledge_hints, knowledge_related

ENTRIES = {
    'brief-composition': (
        'title: 无头实例开工提示词（brief）由哪些代码拼成、篇幅上限与加规则的准则\n'
        'anchor: brickyard:src/brickyard/daemon/briefs.py#peer_brief\n'
        'evidence: R136 盘点；R381 精简；R531 knowledge 写法移出 brief；R542 盘点 brief 之外的注入\n'
        'watch: [brickyard:adapters/claude_code/runtime_claude.py, brickyard:src/brickyard/knowledge.py]\n'
        'keywords: [开工说明, 冷启动, 提示词, 注入, 瘦身, cold start, system prompt]\n',
        '拼装顺序（`peer_brief`：新实例，无 hand-off）：开头一句、runtime 的 `setup_steps`、分类步、`_peer_tail`，'
        '最后是 `preclaim_section`（item 全文 + knowledge 提示）。\n'
        '篇幅：item 段之前约 7.2k 字，`test_brief_stays_short` 把它卡在 7,300 字以内。\n'
        '只在做某个动作时才用得上的，brief 留一句指针，正文在动作发生时由 hook 给。\n'),
    'brief-question-options': (
        'title: Question buttons appear only with --option; the daemon brief\'s post template carries it\n'
        'anchor: brickyard:src/brickyard/daemon/briefs.py#headless_rules\n'
        'evidence: R2100\n',
        'A question posted without `--option` shows a free-text box in the console, with it one button each.\n'),
    'ab-code-map': (
        'title: ab code map：命令实时生成的代码地图（不手写、不进 knowledge）\n'
        'anchor: brickyard:src/brickyard/codemap.py\n'
        'watch: [src/brickyard/cli.py, src/brickyard/daemon/briefs.py, docs/rules.md]\n'
        'evidence: R2802\n',
        '`ab code map` 现场扫描仓库，列出每个文件的行数、首行说明和顶层符号；`--grep <word>` 按词搜索。\n'),
    'mcp-gateway': (
        'title: Lazy MCP 网关：本体、状态文件、board 实例如何接入\n'
        'anchor: brickyard:adapters/claude_code/mcp_gateway.py\n'
        'watch: [adapters/claude_code/runtime_claude.py, src/brickyard/ui/views.py]\n'
        'evidence: R3000\n',
        '网关把后端 MCP 服务器的工具名汇总成一份清单，实例启动时通过 `--mcp-config` 接入，约 200 个网关工具名。\n'),
    'merge-train-bisect': (
        'title: 合并列车失败时只用失败测试二分、剔除坏分支后其余当场重验\n'
        'anchor: brickyard:src/brickyard/daemon/mergequeue.py#bisect\n'
        'watch: [src/brickyard/daemon/core.py]\n'
        'evidence: R2500\n',
        '一列车多个分支一起跑全量测试；失败时只重跑失败的测试做二分，找到坏分支后剔除。\n'),
    'plan-usage-percent': (
        'title: daemon 头部 "plan N%" 的来源与为何各任务族/桌面版不一致\n'
        'anchor: brickyard:src/brickyard/daemon/registry.py#plan_usage_current\n'
        'watch: [adapters/claude_code/runtime_claude.py, src/brickyard/daemon/core.py]\n'
        'evidence: R3203; R478\n'
        'keywords: [额度, 用量, 限额, 账号, usage limit]\n',
        '数值不是 brickyard 自己算的：CLI 在 stream-json 里发 `rate_limit_event`，adapter 取最大的那个窗口。\n'),
    'worker-accounts': (
        'title: "Worker accounts (R478): switching Claude accounts in the settings drawer, plan figures per account"\n'
        'anchor: brickyard:src/brickyard/accounts.py\n'
        'evidence: R478 commit 890aa71\n'
        'keywords: [账号, 切换账号, 多账号, 额度, 订阅, 登录]\n',
        '- Accounts are one file for every family: `~/.config/brickyard/accounts.json`.\n'
        '- An adapter opts in with manifest `"accounts": true`; a switch needs no daemon restart.\n'),
    'resident-start-timeout': (
        'title: 实例 "failed: start failed: resident process did not report a port within 30s" 的含义与排查\n'
        'anchor: brickyard:adapters/claude_code/resident.py\n'
        'evidence: R501\n',
        'resident 进程绑上端口后写 resident.json；daemon 等这个文件，超时就报 start failed。\n'),
}

R542 = {'id': 'R542', 'title': '还有哪些东西也是，不应该一股脑注入到冷启动中的？',
        'body': '还有哪些东西也是，不应该一股脑注入到冷启动中的？\n\n'
                'Quoting R531 (或者把和编写knowledge相关的内容变成hook，只有真正要写的时候才弹给worker，'
                '而不是全都堆到冷启动的提示词里？), its result:\n'
                '> 可以，已经按这个思路改了（提交 ed2693b，分支 brickyard/6980f74f）。合并并重启 daemon 之后启动的实例生效。\n'
                '> 1. 开工说明里关于写 knowledge 的那一大句（front matter 怎么写、stamp、lint、commit 等）删掉了，只留一句指针。\n'
                '> 2. 新加一个 hook（knowledge_rules_hook.py）：实例第一次用 Edit/Write 改到计划目录 knowledge/ 下的 .md 时弹给它。\n'
                '> - ab done 拒绝时给的说明、轮换/暂停时的 flush 说明没有动。\n\n'
                'Earlier in this thread (newest first; open an item with `ab show` for all of it):\n'
                '- R474 (done), the user asked:\n  > 你提到的这些问题都修一下\n  result:\n'
                '  > 控制台 UI 相关的 10 条知识已整理完：锚在 views.py 上 3 条、app.js 上 3 条；合并列车、MCP 网关、plan 用量…\n'}
R558 = {'id': 'R558', 'title': '把你上面提到的应该做的东西整理一下，然后开工',
        'body': '把你上面提到的应该做的东西整理一下，然后开工\n\n'
                'Quoting R552 (哦，那其实就是skill。我之前不是说过skill对这套架构也过时了吗，现在看来就是很多架构内部怎么运作的'
                'skill应该和架构融为一体，而不是这种模块化的调用skill，是这样吧), its result:\n'
                '> 基本是这样，但要分开说：过时的是 skill 的“调用方式”，不是它背后的思路。这次只是回答，没有改代码，也没有发任务。\n'
                '> 所以你的结论成立：讲“这套架构内部怎么运作”的规则，应该做进架构里（开工说明、命令的输出和报错、hook），'
                '不该做成一个等实例来调用的 skill。\n'
                '> - daemon 启动的实例已经不加载 planning-with-files 这个 skill 了，规则改由开工说明和 hook 给。\n'}
R576 = {'id': 'R576', 'title': '修开工说明里“可能相关的知识条目”提示的匹配',
        'body': '问题：开工说明末尾的“Knowledge entries that may bear on it”提示不准。例子：R542 是一条问“开工说明里还有什么'
                '不该一股脑注入”的任务，提示列了 8 条，大多无关（MCP 网关、合并二分、plan 用量等），真正相关的 '
                'brief-composition.md 反而没列。R558 也一样：列了 ab-code-map、mcp-gateway、merge-train-bisect、'
                'plan-usage-percent 等 8 条，没有 brief-composition。\n\n要做：\n'
                '- 找到这段提示是怎么选条目的（从 daemon/briefs.py 的拼装处查起），弄清为什么会选出无关条目、漏掉相关条目，'
                '然后修匹配。只修匹配，不删这个提示。\n- 宁可少列：没有够相关的条目时少列或不列，不要凑满 8 条。\n'
                '- 中文任务对英文标题/英文锚点的条目怎么匹配要考虑到。\n'}
R478 = {'id': 'R478', 'title': '能不能让右上角设置里选择worker来源的地方支持从两个claude账号切换？plan额度也要跟着账号走',
        'body': '能不能让右上角设置里选择worker来源的地方支持从两个claude账号切换？plan额度也要跟着账号走'}
R474 = {'id': 'R474', 'title': '你提到的这些问题都修一下', 'body': '你提到的这些问题都修一下'}


def _plan(tmp_path, entries=ENTRIES):
    kd = tmp_path / 'knowledge'
    kd.mkdir()
    for slug, (fm, body) in entries.items():
        (kd / f'{slug}.md').write_text(f'---\n{fm}---\n{body}', encoding='utf-8')
    return str(tmp_path)


def _names(plan, it):
    return [n[:-3] for n, _t in knowledge_hints(plan, it)]


def test_cold_start_question_lists_the_brief_entry_only(tmp_path):
    # R542 got 8 entries (every one with a repo-less `watch:` path) and not this one
    assert _names(_plan(tmp_path), R542) == ['brief-composition']


def test_item_whose_topic_is_only_in_the_quoted_result(tmp_path):
    assert _names(_plan(tmp_path), R558) == ['brief-composition']


def test_item_naming_a_file_lists_the_entry_about_it_not_its_watchers(tmp_path):
    # `daemon/briefs.py` is the last segments of brief-composition's anchor; ab-code-map only watches the file,
    # brief-question-options is anchored on it but shares nothing else with the item
    assert _names(_plan(tmp_path), R576) == ['brief-composition']


def test_chinese_item_finds_an_english_entry_by_its_keywords(tmp_path):
    plan = _plan(tmp_path)
    assert _names(plan, R478) == ['worker-accounts', 'plan-usage-percent']
    bare = dict(ENTRIES, **{'worker-accounts': (ENTRIES['worker-accounts'][0].replace(
        'keywords: [账号, 切换账号, 多账号, 额度, 订阅, 登录]\n', ''), ENTRIES['worker-accounts'][1])})
    (tmp_path / 'b').mkdir()
    assert 'worker-accounts' not in _names(_plan(tmp_path / 'b', bare), R478)


def test_nothing_stands_out_lists_nothing(tmp_path):
    plan = _plan(tmp_path)
    assert _names(plan, R474) == []
    assert _names(plan, {'id': 'R1', 'title': 'done/wait 和 children/after 的写法', 'body': 'Edit/Write ./x ~/.claude'}) == []
    assert knowledge_hints(None, R542) == [] and knowledge_hints(str(tmp_path / 'none'), R542) == []


def test_many_equal_candidates_list_nothing(tmp_path):
    entries = {f'console-part-{i}': (f'title: Console part {i} layout\nanchor: brickyard:src/ui/p{i}.py\nevidence: R{i}\n',
                                     f'The console part {i} shows cards.\n') for i in range(100, 112)}
    it = {'id': 'R9', 'title': 'knowledge: 12 stale entries to review',
          'body': '\n'.join(f'- console-part-{i}.md (brickyard:src/ui/p{i}.py): console part layout'
                            for i in range(100, 112))}
    assert _names(_plan(tmp_path, entries), it) == []


def test_related_adds_weaker_matches_over_an_absolute_bar(tmp_path):
    # R3403: the brief also lists, by title, every other entry over RELATED_MIN (a dynamic count, capped)
    plan = _plan(tmp_path)
    for it in (R542, R558, R576, R478, R474):
        strong, more = knowledge_related(plan, it)
        assert strong == knowledge_hints(plan, it)
        assert not {n for n, _t in strong} & {n for n, _t in more} and len(more) <= knowhints.RELATED_MAX
        rows = {r['name']: r for r in knowhints.score(plan, it)}
        for n, _t in more:
            r = rows[n]
            assert r['score'] >= knowhints.RELATED_MIN and len(r['shared']) >= knowhints.RELATED_TERMS
            assert r['head'] >= knowhints.RELATED_HEAD or r['named']
    assert knowledge_related(plan, R474) == ([], [])          # nothing stands out: still nothing
    assert knowledge_related(None, R542) == ([], [])


def test_related_lists_what_a_flat_item_would_have_hidden(tmp_path):
    # many equal candidates: the strong list stays empty (FLAT), the weaker list shows them, at most RELATED_MAX
    entries = {f'merge-queue-{i}': (f'title: Merge queue timing note {i} rebase\nanchor: brickyard:src/m{i}.py\n',
                                    'The merge queue rebases branches and runs the suite.\n') for i in range(12)}
    entries.update({f'other-{i}': (f'title: Console colour {i}\nanchor: brickyard:src/c{i}.py\n', 'css\n')
                    for i in range(30)})
    it = {'id': 'R9', 'title': 'merge queue timing: rebase slow', 'body': 'merge queue timing rebase'}
    strong, more = knowledge_related(_plan(tmp_path, entries), it)
    assert strong == [] and len(more) == knowhints.RELATED_MAX
    assert all(n.startswith('merge-queue-') for n, _t in more)


def test_related_tags_an_entry_whose_stale_mark_still_holds(tmp_path):
    # R13998-1 (check on use): the worker is told which listed entry went stale; a re-stamp (new as_of) clears it
    from brickyard import knowledge as kn
    plan = _plan(tmp_path)
    kn.write_marks(plan, {'stale': {'brief-composition.md': {'why': 'x', 'since': '2026-12-01', 'as_of': ''},
                                    'ab-code-map.md': {'why': 'x', 'since': '2026-12-01', 'as_of': 'old'}},
                          'stamp': {}})
    strong, _more = knowledge_related(plan, R542)
    assert strong == [(n, t + knowhints.STALE_TAG) for n, t in knowledge_hints(plan, R542)]
    _s, more = knowledge_related(plan, R576)
    assert all(not t.endswith(knowhints.STALE_TAG) for n, t in more if n == 'ab-code-map.md')


def test_terms_and_item_text():
    t = knowhints.terms('开工说明的 peer_brief 在 daemon/briefs.py，不是 R542')
    assert {'开工', '工说', '说明', 'peer', 'brief', 'daemon', 'briefs', 'r542'} <= t
    assert not t & {'明的', '不是', 'py', '在'}                # pairs with a function character, short words
    title, own, quoted = knowhints.split_item_text(R542)
    assert own.strip() == title and quoted.lstrip().startswith('Quoting R531') and 'R474' not in quoted
    assert len(quoted) <= knowhints.QUOTE_CHARS


# R5559: a Quote since R4233 writes only a link; its boilerplate must not be scored, the quoted card's own words are
R5407 = {'id': 'R5407', 'title': '把默认状态都改成合上',
         'body': '把默认状态都改成合上\n\nQuoting R5399 (但现在根本没有等待合并的进程): its ask and result, and the '
                 'rounds before it, are under "Thread so far" in the brief / `ab show`.'}


def test_quote_link_scores_the_quoted_card_not_the_link(tmp_path):
    title, own, quoted = knowhints.split_item_text(R5407)
    assert own.strip() == title and quoted == '但现在根本没有等待合并的进程'
    assert not knowhints.terms(quoted) & {'thread', 'rounds', 'show', 'under', 'result', 'brief', 'quoting'}
    items = {'R5399': {'id': 'R5399', 'title': '但现在根本没有等待合并的进程', 'state': 'done',
                       'result': '合并列车第一趟失败，失败测试二分后剔除坏分支'}}
    _t, _o, quoted = knowhints.split_item_text(R5407, items)
    assert quoted.startswith('但现在根本没有等待合并的进程\n合并列车第一趟失败')
    plan = _plan(tmp_path)
    shared = {r['name']: r['shared'] for r in knowhints.score(plan, R5407, items=items)}
    assert '合并' in shared['merge-train-bisect.md'] and '二分' in shared['merge-train-bisect.md']
    bare = {r['name']: r['shared'] for r in knowhints.score(plan, R5407)}     # without the board: the title only
    assert '二分' not in bare.get('merge-train-bisect.md', [])


ETA = {
    'eta-sizing': (
        'title: Keep ETAs realistic — most skills-setup items finish in minutes, not 30m\n'
        'anchor: user:habits\nexpires: never\nevidence: User R2495 flagged that claimed ETAs are too conservative\n',
        'Guidance for picking `--eta` at claim time:\n- A question / discussion item: ~2–5m.\n'
        '- A small UI or behavior tweak (one or two files, a flag, a label): ~10–20m.\n'
        'Re-estimate with `ab eta <id> <more>` only if it turns out bigger. Over-padding defeats the stuck-item '
        'detection the console relies on.\n'),
    'eta-unified-threshold': (
        'title: "ETA: no estimate needed at claim; one 30m default threshold supervises, slow/stuck get an alert"\n'
        'anchor: brickyard:src/brickyard/eta.py\nevidence: R2538\n',
        '- No estimate is required at claim. An item claimed without `--eta` is supervised by one tolerant '
        'threshold, policy `eta_default` (30m): short Q&A / small edits finish well inside it and never draw a flag.\n'
        '- Grades: `over` = past the estimate; `slow`; `stuck` = past 2x and silent.\n'),
    'stale-tool': (
        'title: ETA claim estimate habits, old\nanchor: tool:ab\n', 'claim eta estimate stuck small\n'),
}


def test_cross_pairs_finds_the_code_entry_contradicting_a_user_entry(tmp_path):
    # R1491 / R1476: eta-sizing (user:habits, never stale) contradicted eta-unified-threshold unseen
    from brickyard import knowledge as kn
    plan = _plan(tmp_path, {**ENTRIES, **ETA})
    kn.write_marks(plan, {'stale': {'stale-tool.md': {'why': 'x', 'since': '2026-11-21', 'as_of': ''}},
                          'stamp': {}})      # R11095-3: reconcile's mark is runtime state
    pairs = {e['name']: [c['name'] for c, _s, _sh in hits] for e, hits in knowhints.cross_pairs(plan)}
    assert pairs['eta-sizing.md'][0] == 'eta-unified-threshold.md'
    assert 'stale-tool.md' not in pairs                       # a stale entry is under review already
    assert all(not n.startswith(('eta-sizing', 'stale-tool')) for hits in pairs.values() for n in hits)  # code side only
    assert len(pairs['eta-sizing.md']) <= knowhints.PAIR_TOP


def test_cross_pairs_scores_each_entry_once(tmp_path, monkeypatch):
    # R4043: the back score of a code entry was recomputed for every user/env/tool entry whose pool held it
    plan = _plan(tmp_path, {**ENTRIES, **ETA, 'eta-habit2': (
        'title: ETA claim estimate habit again\nanchor: user:habits\nexpires: never\n',
        'Claim eta estimate small minutes stuck threshold.\n')})
    want = knowhints.cross_pairs(plan)
    real, items = knowhints.score, []

    def spy(plan_dir, it, entries=None):
        items.append(it['title'])
        return real(plan_dir, it, entries)
    monkeypatch.setattr(knowhints, 'score', spy)
    got = knowhints.cross_pairs(plan)
    assert [(e['name'], [(c['name'], s) for c, s, _ in h]) for e, h in got] == \
        [(e['name'], [(c['name'], s) for c, s, _ in h]) for e, h in want]
    assert len(items) == len(set(items))


def test_nearest_shows_merge_candidates_by_what_was_learned(tmp_path, capsys):
    # R6636 (Mem0's ADD / UPDATE / NOOP): before writing, the closest entries for the finding itself, no hints() bar
    from brickyard import plan as pl
    plan = _plan(tmp_path)
    rows = knowhints.nearest(plan, None, '开工说明 peer_brief 在 daemon/briefs.py 里拼出来')
    assert rows and rows[0]['name'] == 'brief-composition.md' and len(rows) <= knowhints.NEAR_TOP
    assert all(r['score'] >= knowhints.NEAR_MIN for r in rows)
    t = knowhints.nearest_text(plan, None, '开工说明 peer_brief 在 daemon/briefs.py 里拼出来')
    assert 'knowledge/brief-composition.md' in t and '`--knowledge none`' in t and 'normal answer' in t
    assert 'No existing entry is close' in knowhints.nearest_text(plan, None, 'zebra quokka xylophone')
    assert knowhints.nearest_text(str(tmp_path / 'none'), None, 'x') == ''
    assert pl.knowledge_main(['near', plan, '--text', '开工说明 peer_brief 在 daemon/briefs.py 里拼出来']) == 0
    assert 'knowledge/brief-composition.md' in capsys.readouterr().out
    assert pl.knowledge_main(['near', plan]) == 1      # neither an item nor a text
