"""R3433: `ab plan knowledge audit` reads instance transcripts and says whether the listed knowledge entries
(start brief strong / weaker lists, file hook) were opened. Transcripts here are minimal Claude Code jsonl."""
import json
import os

from brickyard import knowaudit
from brickyard.plan import knowledge_main


def _plan(tmp_path):
    plan = tmp_path / 'plans' / 'fam'
    kd = plan / 'knowledge'
    kd.mkdir(parents=True)
    (kd / 'merge-train.md').write_text('---\ntitle: 合并列车失败时二分\nanchor: brickyard:src/x.py\n---\n合并 二分\n',
                                       encoding='utf-8')
    (kd / 'hints.md').write_text('---\ntitle: knowledge hints matching\n---\nhints matching body\n', encoding='utf-8')
    return plan


def _brief(plan, item='R7', new=True, strong=(), weak=()):
    p = str(plan).replace('\\', '/')
    head = ('Knowledge entries that may bear on it, best first (read the ones that fit; files under '
            f'`{p}/knowledge/`; every entry\'s title: `ab plan knowledge list "{p}"`):' if new else
            f'Knowledge entries that may bear on it (read the ones that fit; files under `{p}/knowledge/`):')
    lines = [f'- {n} — t' for n in strong] + (['Weaker matches, titles only:'] if weak else []) + \
            [f'- {n} — t' for n in weak]
    return (f'You are an instance of `fam`, started by the brickyard daemon. `ab` ... --board "{p}/_board"\n'
            f'## Your item: {item}\n\nid: {item}\ntitle: x\n---\nbody quotes \'{knowaudit.HEAD}\' here\n\n'
            + head + '\n' + '\n'.join(lines) + '\n\nYour own git worktree ...')


def _use(name, **inp):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': name, 'input': inp}]}}


def _write(path, events):
    path.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n', encoding='utf-8')


def _session(tmp_path, plan, name, brief, rest, ts='2026-11-25T09:00:00Z'):
    tdir = tmp_path / 'tr'
    tdir.mkdir(exist_ok=True)
    _write(tdir / f'{name}.jsonl', [{'type': 'custom-title'},
                                    {'type': 'user', 'timestamp': ts, 'message': {'content': brief}}] + rest)
    return tdir


def test_parse_lists_reads_edits_and_finds(tmp_path):
    plan = _plan(tmp_path)
    kd = str(plan / 'knowledge')
    hook = {'type': 'attachment', 'attachment': {'type': 'hook_additional_context', 'content': [
        '[brickyard] Knowledge entries on brickyard:src/x.py (files under ...):\n- merge-train.md — 合并']}}
    tdir = _session(tmp_path, plan, 'a', _brief(plan, strong=['hints.md'], weak=['other.md']), [
        _use('Read', file_path=os.path.join(kd, 'hints.md')),
        _use('Bash', command='python abx.py ab plan knowledge find "p" brickyard:src/x.py'),
        _use('Read', file_path='C:/elsewhere/src/x.py'), hook,
        _use('Bash', command=f'cat "{kd}/merge-train.md"'),
        _use('Edit', file_path=os.path.join(kd, 'merge-train.md')),
        _use('Write', file_path=os.path.join(kd, 'brand-new.md')),
    ])
    r = knowaudit.parse(str(tdir / 'a.jsonl'), str(plan))
    assert r['item'] == 'R7' and r['new']
    assert r['strong'] == ['hints.md'] and r['weak'] == ['other.md'] and r['hook'] == ['merge-train.md']
    assert r['read'] == ['hints.md', 'merge-train.md'] and r['edited'] == ['merge-train.md', 'brand-new.md']
    assert r['created'] == ['brand-new.md'] and r['finds'] == 1
    assert r['touched_listed'] == ['hints.md', 'merge-train.md'] and r['touched_unlisted'] == []
    s = knowaudit.summarize([r])
    assert s['strong']['precision'] == 1.0 and s['weak']['precision'] == 0.0 and s['hook']['used'] == 1
    assert s['recall'] == 1.0 and s['created'] == 1


def test_read_before_hook_is_unlisted_and_other_plans_skipped(tmp_path):
    plan = _plan(tmp_path)
    kd = str(plan / 'knowledge')
    tdir = _session(tmp_path, plan, 'a', _brief(plan, new=False), [_use('Read', file_path=f'{kd}/merge-train.md')],
                    ts='2026-11-24T00:00:00Z')
    _session(tmp_path, plan, 'b', 'started by the brickyard daemon for C:/other/plan', [])
    recs = knowaudit.collect(str(plan), str(tdir))
    assert len(recs) == 1 and not recs[0]['new'] and recs[0]['touched_unlisted'] == ['merge-train.md']
    before, after = knowaudit.split(recs)
    assert len(before) == 1 and after == []
    assert knowaudit.split(recs, since='2026-11-23T00:00:00Z') == ([], recs)
    # R5542: an offset is honored (00:00Z is 2026-11-23T18:00-06:00), not compared as a string
    assert knowaudit.split(recs, since='2026-11-23T18:00:00-06:00') == ([], recs)
    assert knowaudit.split(recs, since='2026-11-23T18:00:01-06:00') == (recs, [])


def test_item_first_message_since_r4334(tmp_path):
    """R5542: the start rules moved to the system prompt (R4334); the first message is the item. It counts when
    it carries the plan path (knowledge list) or the daemon wrote this session's hook score file."""
    plan = _plan(tmp_path)
    p = str(plan).replace('\\', '/')
    item = '## Your item: R9 (already claimed for you by the daemon)\n\nid: R9\ntitle: x\n---\nbody\n'
    with_path = item + ('\nKnowledge entries that may bear on it, best first (files under '
                        f'`{p}/knowledge/`):\n- hints.md — t\n')
    tdir = _session(tmp_path, plan, 'a', with_path, [])
    _session(tmp_path, plan, 'b', item, [])            # no plan path, but a score file below
    _session(tmp_path, plan, 'c', item, [])            # no plan path, no score file: another plan's
    _session(tmp_path, plan, 'd', 'hello', [])         # not a daemon instance
    (plan / '_runtime' / 'knowledge-hook').mkdir(parents=True)
    (plan / '_runtime' / 'knowledge-hook' / 'b.scores.json').write_text('{}', encoding='utf-8')
    recs = knowaudit.collect(str(plan), str(tdir))
    assert sorted(r['file'] for r in recs) == ['a.jsonl', 'b.jsonl']
    a = [r for r in recs if r['file'] == 'a.jsonl'][0]
    assert a['item'] == 'R9' and a['strong'] == ['hints.md'] and a['new']


def test_cli_audit_and_replay(tmp_path, capsys):
    plan = _plan(tmp_path)
    kd = str(plan / 'knowledge')
    tdir = _session(tmp_path, plan, 'a', _brief(plan, new=False), [_use('Read', file_path=f'{kd}/merge-train.md')])
    recs = knowaudit.collect(str(plan), str(tdir))
    items = {'R7': {'id': 'R7', 'title': '合并列车失败时怎么二分', 'body': '合并列车 二分 失败'}}
    out = knowaudit.replay(str(plan), recs, [(0.0, 0)], items=items)
    assert out[0]['instances'] == 1 and out[0]['touched'] == 1
    assert out[0]['recall_both'] == 1.0
    assert knowledge_main(['audit', str(plan), '--transcripts', str(tdir)]) == 0
    text = capsys.readouterr().out
    assert 'before: 1 instances' in text and 'recall 0%' in text


def test_by_item_merges_the_instances_of_one_item():
    # R5559: a successor on the same item sees the same list and need not reopen it
    rec = lambda t, item, read: {'time': t, 'item': item, 'strong': ['a.md', 'b.md'], 'weak': [], 'hook': [],  # noqa
                                 'read': read, 'edited': [], 'touched_listed': [], 'touched_unlisted': [],
                                 'created': [], 'finds': 0}
    recs = [rec('2', 'R1', []), rec('1', 'R1', ['a.md']), rec('3', 'R2', ['b.md']), rec('4', None, ['a.md'])]
    assert knowaudit.summarize(recs)['strong']['precision'] == 3 / 8
    m = knowaudit.by_item(recs)
    assert [r['item'] for r in m] == ['R1', 'R2'] and m[0]['read'] == ['a.md']
    assert knowaudit.summarize(m)['strong']['precision'] == 2 / 4
    assert recs[0]['read'] == []          # the records themselves are not changed


def test_r4423_hook_split_and_replay(tmp_path):
    plan = _plan(tmp_path)
    kd = plan / 'knowledge'
    (kd / 'sym.md').write_text('---\ntitle: 符号\nanchor: brickyard:src/x.py#f\n---\nb\n', encoding='utf-8')
    (kd / 'w.md').write_text('---\ntitle: 观察\nanchor: brickyard:src/y.py\nwatch: [brickyard:src/x.py]\n---\nb\n',
                             encoding='utf-8')
    hook = {'type': 'attachment', 'attachment': {'type': 'hook_additional_context', 'content': [
        '[brickyard] Knowledge entries on brickyard:src/x.py (files under ...):\n- merge-train.md — 合并\n'
        '- sym.md — 符号\n- w.md (watches it) — 观察']}}
    tdir = _session(tmp_path, plan, 'a', _brief(plan, strong=['hints.md']), [
        hook, _use('Read', file_path=str(kd / 'w.md')), _use('Read', file_path=str(kd / 'merge-train.md'))])
    r = knowaudit.parse(str(tdir / 'a.jsonl'), str(plan))
    assert r['hook'] == ['merge-train.md', 'sym.md', 'w.md'] and r['hook_watch'] == ['w.md']
    assert r['touched_by'] == {'w.md': 'hook_watch', 'merge-train.md': 'hook'}
    anchors = knowaudit.anchors(str(plan))
    s = knowaudit.summarize([r], anchors)
    assert (s['hook_anchor']['listed'], s['hook_anchor']['used']) == (2, 1)
    assert (s['hook_watch']['listed'], s['hook_watch']['used']) == (1, 1)
    assert (s['hook_symbol']['listed'], s['hook_file']['used']) == (1, 1)
    assert s['touched_first_by'] == {'strong': 0, 'weak': 0, 'hook': 1, 'hook_watch': 1}
    items = {'R7': {'id': 'R7', 'title': 'x', 'body': 'y'}}
    full, drop = knowaudit.replay_hook(str(plan), [r], (0.0, None), anchors, items=items)
    assert (full['listed'], full['used'], full['hit']) == (3, 2, 2)
    assert (drop['listed'], drop['used'], drop['hit'], drop['touched']) == (1, 1, 1, 2)   # w.md, sym.md dropped


def test_r5548_hook_cost_from_score_files(tmp_path, capsys):
    """R5548: an entry opened unlisted after the instance opened a code file it is anchored on a symbol of or
    watches, with a score under the bar, counts as hidden by the bar; a lower bar would have caught it."""
    plan = _plan(tmp_path)
    kd = plan / 'knowledge'
    (kd / 'sym.md').write_text('---\ntitle: 符号\nanchor: brickyard:src/x.py#f\n---\nb\n', encoding='utf-8')
    (kd / 'w.md').write_text('---\ntitle: 观察\nanchor: brickyard:src/y.py\nwatch: [brickyard:src/x.py]\n---\nb\n',
                             encoding='utf-8')
    code = str(tmp_path / 'brickyard-wt-1234' / 'src' / 'x.py')
    rest = [_use('Read', file_path=str(kd / 'hints.md')),          # before any code file: no link
            _use('Read', file_path=code),
            _use('Read', file_path=str(kd / 'sym.md')), _use('Read', file_path=str(kd / 'w.md')),
            _use('Read', file_path=str(kd / 'merge-train.md'))]
    tdir = _session(tmp_path, plan, 'a', _brief(plan), rest)
    _session(tmp_path, plan, 'b', _brief(plan), rest)                 # no score file
    sd = plan / '_runtime' / 'knowledge-hook'
    sd.mkdir(parents=True)
    (sd / 'a.scores.json').write_text(json.dumps({'scores': {'sym.md': 0.12, 'w.md': 0.03}}), encoding='utf-8')
    recs = sorted(knowaudit.collect(str(plan), str(tdir)), key=lambda r: r['file'])
    assert recs[0]['code'] == [[code, 2]] and recs[0]['touch_step'] == {'hints.md': 1, 'sym.md': 3, 'w.md': 4,
                                                                        'merge-train.md': 5}
    c = knowaudit.hook_cost(str(plan), recs, 0.15, mins=(0.10, 0.0),
                            repo_map={'brickyard': str(tmp_path / 'brickyard')})
    assert c['with_scores'] == 1 and c['touched'] == 8 and c['hit'] == 0
    assert c['unlisted'] == {'below': 2, 'over': 0, 'whole': 2, 'none': 2, 'no_scores': 2}
    assert sorted(n for _i, n, _k, _s in c['below_names']) == ['sym.md', 'w.md']
    assert c['extra'][0.10] == {'listed': 1, 'used': 1, 'caught': 1}
    assert c['extra'][0.0] == {'listed': 2, 'used': 2, 'caught': 2}
    assert knowledge_main(['audit', str(plan), '--transcripts', str(tdir), '--since', '2026-01-01T00:00:00Z',
                           '--hook-cost']) == 0
    assert 'hidden by the bar' in capsys.readouterr().out


def _call(cid, name, **inp):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': cid, 'name': name, 'input': inp}]}}


def _result(cid, text):
    return {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': cid, 'content': text}]}}


def test_r5626_grep_tool_and_consulted_vs_writeback(tmp_path, capsys):
    """R5626: the Grep tool on one entry, or in content mode, reads the entries its result shows; a files-list
    search counts as a search; a call logged twice counts once; reads split into consulted and write-back."""
    plan = _plan(tmp_path)
    kd = str(plan / 'knowledge').replace('\\', '/')
    (plan / 'knowledge' / 'c.md').write_text('---\ntitle: c\n---\nc\n', encoding='utf-8')
    (plan / 'knowledge' / 'd.md').write_text('---\ntitle: d\n---\nd\n', encoding='utf-8')
    g1 = _call('t1', 'Grep', pattern='x', path=kd, output_mode='content')
    rest = [
        g1, g1,                                                    # logged twice: one call
        _result('t1', 'fam\\knowledge\\hints.md:3:x\nother\\knowledge\\c.md:1:x'),   # another plan's c.md: no
        _call('t2', 'Grep', pattern='x', path=kd),                 # files_with_matches: a search, no read
        _result('t2', 'fam\\knowledge\\c.md'),
        _call('t3', 'Grep', pattern='x', path=f'{kd}/merge-train.md', output_mode='count'),   # one entry: read
        _call('t4', 'Grep', pattern='x', output_mode='content'),   # wider path, hit this plan's entry: read+search
        _result('t4', f'{kd}/c.md:2:x\nsrc/y.py:1:x'),
        _call('t5', 'Bash', command=f'grep -rl foo "{kd}"'),       # shell search of the dir
        _call('t6', 'Edit', file_path=str(tmp_path / 'repo' / 'src' / 'x.py')),     # its own work starts
        _call('t7', 'Read', file_path=f'{kd}/d.md'), _call('t8', 'Edit', file_path=f'{kd}/d.md'),  # write-back
        _call('t9', 'Edit', file_path=f'{kd}/merge-train.md'),     # read before code edit, then updated
    ]
    tdir = _session(tmp_path, plan, 'a', _brief(plan, strong=['hints.md', 'd.md'], weak=['c.md']), rest)
    r = knowaudit.parse(str(tdir / 'a.jsonl'), str(plan))
    assert r['read'] == ['hints.md', 'merge-train.md', 'c.md', 'd.md']
    assert r['greps'] == 4 and r['finds'] == 0
    assert r['code_edit'] == 6 and r['read_step']['hints.md'] == 1
    assert r['consulted'] == ['hints.md', 'merge-train.md', 'c.md']
    s = knowaudit.summarize([r])
    assert (s['consulted'], s['writeback']) == (3, 1)
    assert (s['strong']['consulted'], s['strong']['used'], s['weak']['consulted']) == (1, 2, 1)
    assert knowledge_main(['audit', str(plan), '--transcripts', str(tdir), '--per-instance']) == 0
    out = capsys.readouterr().out
    assert 'write-back only (edited, not consulted) 1' in out and 'searches of knowledge/' in out


def test_r5626_no_code_edit_read_then_edit_is_writeback():
    rec = {'read': ['a.md', 'b.md'], 'edited': ['a.md'], 'created': [], 'read_step': {'a.md': 1, 'b.md': 2},
           'code_edit': None}
    assert knowaudit.consulted(rec) == ['b.md']
    assert knowaudit.consulted(dict(rec, code_edit=5)) == ['a.md', 'b.md']
    assert knowaudit.consulted(dict(rec, code_edit=1)) == ['b.md']


def test_r6642_usage_window_and_cache(tmp_path, monkeypatch):
    """usage: listed / used per instance in the window, cached per transcript (size+mtime), budget stops parsing."""
    import time as _t
    plan = _plan(tmp_path)
    kd = str(plan / 'knowledge')
    now = _t.time()
    ts = _t.strftime('%Y-%m-%dT%H:%M:%SZ', _t.gmtime(now - 3600))
    tdir = _session(tmp_path, plan, 'a', _brief(plan, item='R1', strong=['hints.md', 'merge-train.md']),
                    [_use('Read', file_path=os.path.join(kd, 'hints.md'))], ts=ts)
    _session(tmp_path, plan, 'old', _brief(plan, item='R2', strong=['hints.md']), [], ts='2020-01-01T00:00:00Z')
    os.utime(tdir / 'old.jsonl', (now - 40 * 86400, now - 40 * 86400))      # last written before the window
    cache = str(tmp_path / 'cache.json')
    recs, complete = knowaudit.usage(str(plan), now, 30, tdir=str(tdir), cache_path=cache)
    assert complete and [(r['item'], r['listed'], r['used']) for r in recs] == \
        [('R1', ['hints.md', 'merge-train.md'], ['hints.md'])]
    monkeypatch.setattr(knowaudit, 'parse', lambda *a: (_ for _ in ()).throw(AssertionError('parsed again')))
    assert knowaudit.usage(str(plan), now, 30, tdir=str(tdir), cache_path=cache, budget=0)[0] == recs  # cached
    _session(tmp_path, plan, 'b', _brief(plan, item='R3'), [], ts=ts)
    assert knowaudit.usage(str(plan), now, 30, tdir=str(tdir), cache_path=cache, budget=-1)[1] is False
    assert knowaudit.usage(str(plan), now, 30, tdir=str(tmp_path / 'none'), cache_path=cache) == ([], False)


def test_transcripts_dir_slug():
    d = knowaudit.transcripts_dir('C:/Users/u/brickyard-plans/brickyard', root='/r/projects')
    assert d.replace('\\', '/').endswith('/r/projects/C--Users-u-brickyard-plans')
