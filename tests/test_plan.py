"""brickyard/plan.py: `ab plan lint` / `ab plan archive` (R1519; moved from planning-with-files' plan_lint.py and
archive_plan.py together with their tests from test_knowledge.py)."""
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import cli  # noqa: E402
from brickyard import plan as pl  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ABX = os.path.join(REPO, 'adapters', 'claude_code', 'abx.py')


def test_lint_flags_header_size_and_budget(tmp_path):
    k = tmp_path / 'knowledge'
    k.mkdir()
    (k / 'nohead.md').write_text('just text\n', encoding='utf-8')
    (k / 'noev.md').write_text('---\ntitle: ""\n---\nbody\n', encoding='utf-8')
    (k / 'big.md').write_text('---\ntitle: big\n---\n' + 'x' * 7000, encoding='utf-8')
    (k / '_notes.md').write_text('skipped', encoding='utf-8')
    problems, total, count = pl.knowledge_lint(str(k))
    assert count == 3
    assert any(p.startswith('nohead.md: no front matter') for p in problems)
    assert 'noev.md: front matter has no title' in problems
    assert not any(p.startswith('big.md: ') and 'B >' in p for p in problems)     # R13568: no size cap
    for i in range(11):     # R2137: no whole-dir cap: ~43KB of valid entries is not a problem
        (k / f'f{i}.md').write_text(f'---\ntitle: "t{i}"\nanchor: tool:t{i}\nexpires: never\n---\n' + 'y' * 3900, encoding='utf-8')
    problems, total, _ = pl.knowledge_lint(str(k))
    assert total > 40 * 1024
    assert not any(p.startswith('knowledge/') or p.startswith('f') for p in problems)
    from brickyard import knowledge as kn     # R2137: the size the console's Cost & health panel shows
    s = kn.size(str(tmp_path))
    assert s == {'files': 14, 'bytes': total}          # counted as the lint counts (_notes.md skipped)
    assert kn.size(str(tmp_path / 'nope')) is None


def test_lint_duplicate_title_and_quoted_values(tmp_path):
    k = tmp_path / 'knowledge'
    k.mkdir()
    (k / 'a.md').write_text('---\ntitle: "x: \\"q\\""\nanchor: tool:a\nexpires: never\n---\n', encoding='utf-8')
    (k / 'b.md').write_text("---\ntitle: 'x: \"q\"'\nanchor: tool:b\nexpires: never\n---\n", encoding='utf-8')
    assert pl.front_matter((k / 'a.md').read_text(encoding='utf-8'))['title'] == 'x: "q"'
    assert pl.knowledge_lint(str(k))[0] == ['b.md: same title as a.md']


def test_lint_knowledge_cli_exit_codes(tmp_path, capsys):
    k = tmp_path / 'knowledge'
    k.mkdir()
    (k / 'ok.md').write_text('---\ntitle: "ok: colon"\nanchor: tool:git\nexpires: never\n---\nbody\n',
                             encoding='utf-8')
    assert cli.main(['plan', 'lint', '--knowledge', str(k)]) == 0
    (k / 'bad.md').write_text('no header', encoding='utf-8')
    assert cli.main(['plan', 'lint', '--knowledge', str(k)]) == 1
    assert 'bad.md: no front matter' in capsys.readouterr().out


def _knowledge_plan(tmp_path, daemon=False, bad=True):
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n'
                                           '| a | done | R1 |\n' + ('## Workloads\n' if daemon else '')
                                           + '## Phases\n', encoding='utf-8')
    (tmp_path / 'findings.md').write_text('# Findings\n### Old entry\n- Evidence: R1\n', encoding='utf-8')
    k = tmp_path / 'knowledge'
    k.mkdir()
    (k / 'good.md').write_text('---\ntitle: good\nanchor: tool:git\nexpires: never\n---\n', encoding='utf-8')
    if bad:
        (k / 'bad.md').write_text('no header', encoding='utf-8')
    return str(tmp_path)


def test_lint_plan_dir_human_output_and_exit(tmp_path, capsys):
    """The brief's step: `ab plan lint "<plan dir>"` until it reports no knowledge problem (exit 1 while one is left)."""
    plan = _knowledge_plan(tmp_path)
    assert cli.main(['plan', 'lint', plan]) == 1
    out = capsys.readouterr().out
    assert 'knowledge/ bad.md: no front matter' in out and '1 problem(s)' in out
    os.remove(os.path.join(plan, 'knowledge', 'bad.md'))
    # global options before `plan` are accepted and ignored (the brief passes --board/--as to every ab call)
    assert cli.main(['--board', str(tmp_path / '_board'), '--as', 'w', 'plan', 'lint', plan]) == 0
    assert '0 problem(s)' in capsys.readouterr().out
    assert cli.main(['plan', 'lint', plan, '--json']) == 0
    out = capsys.readouterr().out
    assert '"state_bytes"' in out and 'ledger' not in out      # R445: the Goal Ledger is no longer read


def test_warnings_use_knowledge_instead_of_findings(tmp_path):
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n'
                                           '| a | done | R1 |\n## Phases\n', encoding='utf-8')
    (tmp_path / 'findings.md').write_text('x' * (31 * 1024), encoding='utf-8')
    p = pl.parse_plan(str(tmp_path))
    assert any(w.startswith('findings.md live') for w in pl.warnings(str(tmp_path), p))
    k = tmp_path / 'knowledge'
    k.mkdir()
    (k / 'a.md').write_text('no header', encoding='utf-8')
    (k / 'b.md').write_text('no header', encoding='utf-8')
    w = pl.warnings(str(tmp_path), p)
    assert not any(x.startswith('findings.md live') for x in w)
    assert any(x.startswith('knowledge/ a.md: no front matter') and '+1 more' in x for x in w)
    assert not any(x.startswith('knowledge/') for x in pl.warnings(str(tmp_path), p, budgets=False))


def test_parse_plan_state_zone_skips_board_state_and_ledger(tmp_path):
    (tmp_path / 'task_plan.md').write_text(
        '# P\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n| a | done | — |\n| b | partial | R2 |\n'
        '## Direction\n- one\n## Workloads\n<!-- board-state x -->\n' + 'z\n' * 3000 + '<!-- /board-state -->\n'
        '## Phases\n', encoding='utf-8')
    p = pl.parse_plan(str(tmp_path))
    assert p['daemon_managed'] and p['direction_lines'] == 1 and p['state_bytes'] < 1024
    assert 'ledger' not in p and pl.warnings(str(tmp_path), p) == []     # R445: a leftover Ledger is not read


def test_plan_without_goal_ledger_has_no_format_warning(tmp_path):
    """R445 (R449 = B): no Goal Ledger is the normal shape now, not an 'old plan format'."""
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal\nx\n## Phases\n', encoding='utf-8')
    assert pl.warnings(str(tmp_path), pl.parse_plan(str(tmp_path))) == []


def test_archive_never_archives_findings_with_knowledge(tmp_path, capsys):
    plan = _knowledge_plan(tmp_path)
    before = (tmp_path / 'findings.md').read_text(encoding='utf-8')
    assert cli.main(['plan', 'archive', plan, '--invalidate', '### Old entry||expired']) == 0
    out = capsys.readouterr().out
    assert 'plan uses knowledge/, nothing archived' in out
    assert 'BUDGET: knowledge/ bad.md: no front matter' in out
    assert (tmp_path / 'findings.md').read_text(encoding='utf-8') == before
    assert not (tmp_path / 'findings_archive.md').exists()


def test_archive_moves_complete_phases_and_old_sessions(tmp_path, capsys):
    phases = ''.join(f'### Phase {n}: p{n}\n- **Status:** complete\n- [x] done\n' + 'pad\n' * 40 for n in range(1, 6))
    phases += '### Phase 6: open\n- **Status:** complete\n- [ ] still open\n'
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n'
                                           '## Phases\n' + phases, encoding='utf-8')
    sessions = ''.join(f'## Session 2026-11-{d:02d}\n' + 'log\n' * 60 for d in range(1, 7))
    (tmp_path / 'progress.md').write_text('# Progress\n' + sessions + '## Test Results\nkept\n', encoding='utf-8')
    assert cli.main(['plan', 'archive', str(tmp_path), '--threshold-kb', '0.5', '--keep', '2']) == 0
    tp = (tmp_path / 'task_plan.md').read_text(encoding='utf-8')
    assert '### Phase 1:' not in tp and '### Phase 3:' not in tp
    assert '### Phase 4:' in tp and '### Phase 5:' in tp and '### Phase 6:' in tp
    assert tp.rstrip().endswith('- Phase 3: p3') and '## Archived Phases' in tp
    assert '### Phase 1: p1' in (tmp_path / 'task_plan_archive.md').read_text(encoding='utf-8')
    pr = (tmp_path / 'progress.md').read_text(encoding='utf-8')
    assert pr.startswith('# Progress\n\n## Archived Sessions\n')
    assert '## Session 2026-11-06' in pr and '## Test Results' in pr
    assert '## Session 2026-11-01\n' not in pr
    assert '## Session 2026-11-01' in (tmp_path / 'progress_archive.md').read_text(encoding='utf-8')
    capsys.readouterr()


def test_archive_invalidates_findings_entry(tmp_path, capsys):
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal Ledger\n## Phases\n', encoding='utf-8')
    (tmp_path / 'findings.md').write_text('# Findings\n### Old entry\n- Evidence: R1\n### Keep\n- Evidence: R2\n',
                                          encoding='utf-8')
    assert cli.main(['plan', 'archive', str(tmp_path), '--invalidate', '### Old entry||superseded by Keep']) == 0
    f = (tmp_path / 'findings.md').read_text(encoding='utf-8')
    assert '### Old entry' not in f and '### Keep' in f and 'invalidated' in f
    assert 'Invalidated ' in (tmp_path / 'findings_archive.md').read_text(encoding='utf-8')
    capsys.readouterr()


def test_archive_without_task_plan_fails(tmp_path, capsys):
    assert cli.main(['plan', 'archive', str(tmp_path)]) == 1
    assert cli.main(['plan']) == 2


def test_abx_shim_runs_plan_lint_without_a_board(tmp_path):
    """The command the brief and the daemon run (`python abx.py ab plan lint|archive <dir>`) works end to end."""
    plan = _knowledge_plan(tmp_path, bad=False)
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    r = subprocess.run([sys.executable, ABX, 'ab', 'plan', 'lint', plan], capture_output=True, text=True,
                       encoding='utf-8', env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert '0 problem(s)' in r.stdout
    r = subprocess.run([sys.executable, ABX, 'ab', 'plan', 'archive', plan], capture_output=True, text=True,
                       encoding='utf-8', env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stderr
    assert 'task_plan.md' in r.stdout


# ---------------------------------------------------------------- show / run (R1521, R4844)

def _family(tmp_path, name='fam'):
    d = tmp_path / name
    d.mkdir()
    (d / 'task_plan.md').write_text(
        '# P\n## Goal\nShip the thing.\n## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n'
        '| a | done | R1 |\n| b | partial | R2 |\n| c | not started | — |\n## Direction\n- keep it small\n'
        '## Workloads\n| Workload | Kind | Executor | Desired |\n|---|---|---|---|\n'
        f'| user | long | human | running |\n| {name} | long | ai | running |\n## Phases\n', encoding='utf-8')
    k = d / 'knowledge'
    k.mkdir()
    (k / 'one.md').write_text('---\ntitle: one\n---\nbody\n', encoding='utf-8')
    (d / '_board').mkdir()
    return d


def test_show_summarises_plan(tmp_path, capsys):
    d = _family(tmp_path)
    from brickyard.board import Board
    Board(str(d / '_board')).post('request', 'fam', 'user', 't', 'b')
    assert cli.main(['plan', 'show', str(d)]) == 0
    out = capsys.readouterr().out
    assert 'daemon-managed: yes' in out
    assert 'Goal: Ship the thing.' in out
    assert 'Goal Ledger' not in out and '[partial]' not in out      # R445: a leftover Ledger is not shown
    assert 'knowledge/: 1 entries' in out
    assert 'wiki' not in out                                         # R8245: no wiki.md line
    assert 'board: 1 open' in out


def test_show_without_plan_exits_2(tmp_path, capsys):
    assert cli.main(['plan', 'show', str(tmp_path)]) == 2


def test_run_posts_one_card_to_family_workload(tmp_path, capsys):
    # R4844: `ab plan run` posts a Playbook's card once; R8245: the Wiki playbook and `ab plan wiki` are gone
    d = _family(tmp_path)
    from brickyard.board import Board
    assert cli.main(['plan', 'wiki', str(d)]) == 2
    assert cli.main(['plan', 'run', str(d), 'wiki']) == 2
    assert cli.main(['plan', 'run', str(d), 'reflect']) == 0
    assert 'posted R' in capsys.readouterr().out
    assert cli.main(['plan', 'reflect', str(d)]) == 0       # one already open: no second
    assert 'already asks' in capsys.readouterr().out
    (it,) = Board(str(d / '_board')).fold().values()
    assert it['to'] == 'fam' and 'wiki' not in it['body']
    assert cli.main(['plan', 'run', str(tmp_path), 'reflect']) == 2   # no _board
    assert cli.main(['plan', 'run', str(d), 'nope']) == 2   # no such manual skill


def test_reflect_is_on_without_policy(tmp_path, capsys):
    d = _family(tmp_path)
    assert cli.main(['plan', 'run', str(d), 'reflect']) == 0
    from brickyard.board import Board
    (it,) = Board(str(d / '_board')).fold().values()
    assert it['type'] == 'manual:reflect' and '- plan: ' in it['body'] and '/manual/' not in it['body']
    assert '{' not in it['body'].replace('{plan}', '')


# ---------------------------------------------------------------- R2154: anchor / watch / expires


def _entry(k, name, **fm):
    body = '---\n' + ''.join(f'{key}: {v}\n' for key, v in fm.items()) + '---\nbody\n'
    (k / name).write_text(body, encoding='utf-8')


def test_lint_anchor_unique_watch_may_overlap(tmp_path):
    k = tmp_path / 'knowledge'
    k.mkdir()
    _entry(k, 'a.md', title='a', anchor='brickyard:src/brickyard/ui/', watch='[brickyard:src/x.py]')
    _entry(k, 'b.md', title='b', anchor=r'Brickyard:src\brickyard\ui',watch='brickyard:src/x.py')
    _entry(k, 'c.md', title='c', anchor='brickyard:src/brickyard/plan.py',
           watch='\n  - brickyard:src/x.py\n  - brickyard:src/brickyard/ui/')
    problems = pl.knowledge_lint(str(k))[0]
    assert len(problems) == 1 and problems[0].startswith('b.md: same anchor as a.md')
    assert pl.front_matter((k / 'c.md').read_text(encoding='utf-8'))['watch'] == [
        'brickyard:src/x.py', 'brickyard:src/brickyard/ui/']


def test_lint_non_code_anchor_needs_expires_and_missing_anchor_is_a_problem(tmp_path, capsys):
    k = tmp_path / 'knowledge'
    k.mkdir()
    _entry(k, 'u.md', title='u', anchor='user:habits')
    _entry(k, 'e.md', title='e', anchor='env:windows', expires='never')
    _entry(k, 'd.md', title='d', anchor='env:python', expires='soon')
    _entry(k, 'old.md', title='old', anchor='env:shell', expires='2000-01-01')
    _entry(k, 'bad.md', title='bad', anchor='nocolon')
    _entry(k, 'none.md', title='no anchor here')
    problems = pl.knowledge_lint(str(k))[0]
    assert any(p.startswith('u.md: user: anchor needs expires') for p in problems)
    assert any(p.startswith('d.md: expires "soon"') for p in problems)
    assert any(p.startswith('bad.md: anchor "nocolon"') for p in problems)
    assert any(p.startswith('none.md: no anchor') for p in problems)     # R2156: blocking since the migration
    assert not any(p.startswith(('e.md', 'old.md')) for p in problems)
    w = pl.knowledge_warnings(str(k))
    assert not any(x.startswith('none.md') for x in w)                  # reported once, as a problem
    assert any(x.startswith('u.md: never checked') for x in w)
    assert any(x.startswith('old.md: expired 2000-01-01') for x in w)
    assert [x for x in w if x.startswith('e.md')] == [x for x in w if x.startswith('e.md: never checked')]
    assert cli.main(['plan', 'lint', '--knowledge', str(k)]) == 1
    assert 'none.md: no anchor' in capsys.readouterr().out


def test_lint_tool_anchor_needs_watch_or_expires_and_watch_needs_repo(tmp_path):
    """R6640: a tool: entry with neither, or a watch without `<repo>:`, is never marked stale."""
    k = tmp_path / 'knowledge'
    k.mkdir()
    _entry(k, 't.md', title='t', anchor='tool:ab')
    _entry(k, 'tw.md', title='tw', anchor='tool:git', watch='[brickyard:src/x.py]')
    _entry(k, 'te.md', title='te', anchor='tool:npm', expires='never')
    _entry(k, 'np.md', title='np', anchor='brickyard:src/y.py', watch='[src/z.py, brickyard:a.py]')
    _entry(k, 'op.md', title='op', anchor='脚本:kill.py', watch='[combat.py]')
    _entry(k, 'tp.md', title='tp', anchor='tool:radar', watch='[radar/a.md]')
    problems = pl.knowledge_lint(str(k))[0]
    assert [p for p in problems if p.startswith(('op.md', 'tp.md'))] == [     # R7144: hint uses the entry's own repo
        'op.md: watch "combat.py" has no <repo>: prefix (e.g. 脚本:combat.py): without it the staleness check ignores it',
        'tp.md: watch "radar/a.md" has no <repo>: prefix (e.g. <repo>:radar/a.md): without it the staleness check '
        'ignores it']
    assert [p for p in problems if p.startswith('t.md')] == [
        't.md: tool: anchor needs watch: <repo>:<path> (the code behind the tool) or expires: <YYYY-MM-DD>|never']
    assert not any(p.startswith(('tw.md', 'te.md')) for p in problems)
    assert [p for p in problems if p.startswith('np.md')] == [
        'np.md: watch "src/z.py" has no <repo>: prefix (e.g. brickyard:src/z.py): without it the staleness '
        'check ignores it']


def _anchored_plan(tmp_path):
    repo = tmp_path / 'code' / 'brickyard'
    (repo / 'src' / 'brickyard' / 'ui').mkdir(parents=True)
    plan = tmp_path / 'plan'
    k = plan / 'knowledge'
    k.mkdir(parents=True)
    git = lambda *x: subprocess.run(['git', '-C', str(plan), *x], check=True)      # noqa: E731
    git('init', '-q')
    git('config', 'user.email', 't@t')
    git('config', 'user.name', 't')
    git('commit', '-q', '--allow-empty', '-m', 'init')
    from polfile import write_policy
    write_policy(str(plan), {'worktrees': {'w': {'repo': repo.as_posix()}},
                             'code_repos': {'other': (tmp_path / 'o').as_posix()}})
    _entry(k, 'ui.md', title='ui notes', anchor='brickyard:src/brickyard/ui/')
    _entry(k, 'plan.md', title='plan notes', anchor='brickyard:src/brickyard/plan.py',
           watch='[brickyard:src/brickyard/knowledge.py]')
    _entry(k, 'cc.md', title='cc', anchor='tool:claude-code', expires='never')
    return repo, plan


def test_lint_warns_on_anchor_repo_names_nothing_maps(tmp_path):
    """R1144: a placeholder `repo:` anchor was only visible in the console's settings drawer."""
    _repo, plan = _anchored_plan(tmp_path)
    k = plan / 'knowledge'
    unm = lambda: [x for x in pl.knowledge_warnings(str(k), str(plan)) if 'which no worktree' in x]
    assert unm() == []                                   # brickyard (worktree), tool: — all fine
    # R14004: a card's knowledge worktree lies outside the plan dir: the mapping comes from plan_dir, not kdir/..
    kwt = tmp_path / 'elsewhere' / 'kwt' / 'R1' / 'knowledge'
    kwt.mkdir(parents=True)
    _entry(kwt, 'ui.md', title='ui notes', anchor='brickyard:src/brickyard/ui/')
    assert [x for x in pl.knowledge_warnings(str(kwt), str(plan)) if 'which no worktree' in x] == []
    _entry(k, 'typo.md', title='typo', anchor='repo:adapters/x.py', watch='[Other:y.py, nope:z.py]')
    w = unm()
    assert len(w) == 2 and w[0].startswith('anchors name repo "nope"') and w[1].startswith('anchors name repo "repo"')
    assert w[1].endswith('(typo.md)')
    assert pl.knowledge_lint(str(k))[0] == []            # a warning, not a commit-blocking problem


def test_knowledge_find_dir_anchor_covers_files_and_paths_map_to_repos(tmp_path):
    repo, plan = _anchored_plan(tmp_path)
    hit = lambda t: sorted(n for n, *_ in pl.find_entries(str(plan), t))
    assert hit('brickyard:src/brickyard/ui/app.js') == ['ui.md']
    assert hit('src/brickyard/ui/static/app.js') == ['ui.md']                     # kind-less relative path
    assert hit(str(repo / 'src' / 'brickyard' / 'ui' / 'views.py')) == ['ui.md']  # absolute path in the repo
    wt = tmp_path / 'code' / 'brickyard-wt-1234abcd' / 'src' / 'brickyard' / 'knowledge.py'
    assert hit(str(wt)) == ['plan.md']                                            # worktree path, via watch
    assert hit('brickyard:src/brickyard') == ['plan.md', 'ui.md']               # entries inside a dir target
    assert hit('tool:claude-code') == ['cc.md']
    assert hit('src/other.py') == []
    # R576: a `watch:` path without its repo is a path in any code repo; it used to cover every kind-less target
    _entry(plan / 'knowledge', 'bare.md', title='bare watch', anchor='brickyard:src/brickyard/codemap.py',
           watch='[src/brickyard/cli.py]')
    assert hit('src/other.py') == [] and hit('done/wait') == [] and hit('tool:claude-code') == ['cc.md']
    assert hit('src/brickyard/cli.py') == ['bare.md'] and hit('brickyard:src/brickyard/cli.py') == ['bare.md']
    (plan / 'knowledge' / 'bare.md').unlink()
    from brickyard import knowledge as kn
    assert kn.repos(str(plan))['brickyard'].endswith('brickyard')
    assert 'other' in kn.repos(str(plan))


def test_fragment_anchors_are_found_by_file_and_any_number_on_one_file(tmp_path):
    """R442: `path#symbol` stays a distinct anchor for the duplicate check, but find goes by the file.
    R13568: no cap on the entries of one file (the 5-per-file warning went)."""
    repo, plan = _anchored_plan(tmp_path)
    k = plan / 'knowledge'
    for s in ('Snapshot', 'monitors', 'settings', 'deliver', 'tick'):
        _entry(k, f'v-{s}.md', title=f'v {s}', anchor=f'brickyard:src/brickyard/daemon/core.py#{s}')
    _entry(k, 'v-colon.md', title='v colon', anchor='brickyard:src/brickyard/daemon/core.py:orphan')
    hit = lambda t: sorted(n for n, *_ in pl.find_entries(str(plan), t))
    four = ['v-Snapshot.md', 'v-colon.md', 'v-deliver.md', 'v-monitors.md', 'v-settings.md', 'v-tick.md']
    assert hit('brickyard:src/brickyard/daemon/core.py') == four
    assert hit('src/brickyard/daemon/core.py') == four
    assert hit('brickyard:src/brickyard/daemon/core.py#other') == four      # a fragment in the target: the file
    assert hit(str(repo / 'src' / 'brickyard' / 'daemon' / 'core.py')) == four
    assert hit('brickyard:src/brickyard/daemon') == four
    assert hit('brickyard:src/brickyard/plan.py') == ['plan.md']
    assert pl.knowledge_lint(str(k))[0] == []                                 # distinct fragments: no duplicate
    assert not [x for x in pl.knowledge_warnings(str(k)) if 'entries on' in x]     # 6 on one file: no warning
    _entry(k, 'z-dup.md', title='dup', anchor='Brickyard:src/brickyard/daemon/core.py#snapshot')
    assert pl.knowledge_lint(str(k))[0][0].startswith('z-dup.md: same anchor as v-Snapshot.md')


def test_entries_shaped_as_a_history_warn_before_stale_ones_and_size_never_counts(tmp_path):
    """R474: an entry is rewritten to the current state, not appended to per task. R13568: no size cap, no
    near-the-cap warning: a long entry neither warns nor blocks."""
    from brickyard import knowledge as kn
    k = tmp_path / 'knowledge'
    k.mkdir()
    fm = '---\ntitle: %s\nanchor: tool:%s\nexpires: never\n%s---\n'
    (k / 'a-stale.md').write_text(fm % ('s', 's', '') + 'R1 is cited mid-line only.\n', encoding='utf-8')
    kn.write_marks(str(tmp_path), {'stale': {'a-stale.md': {'why': '1 commit(s)', 'since': '2026-11-21',
                                                            'as_of': ''}}, 'stamp': {}})   # R11095-3: runtime
    (k / 'log.md').write_text(fm % ('l', 'l', '') + 'Now it is x.\nR12: was y.\n- R13/R14: then z.\n'
                              '2026-11-21 measured 1.7 s.\nSee R15 for more.\n', encoding='utf-8')
    (k / 'full.md').write_text(fm % ('f', 'f', '') + 'x' * 20000, encoding='utf-8')
    (k / 'ok.md').write_text(fm % ('o', 'o', '') + 'R1: one led line is provenance.\nR2: two are fine.\n',
                             encoding='utf-8')
    assert kn.history_lines((k / 'log.md').read_text(encoding='utf-8')) == 3
    w = [x for x in pl.knowledge_warnings(str(k), str(tmp_path)) if 'never checked' not in x]
    assert w[0].startswith('log.md: 3 lines start with an R id or a date')
    assert w[1].startswith('a-stale.md: stale')                          # shape warnings come first
    assert not any(x.startswith(('ok.md', 'full.md')) for x in w) and len(w) == 2
    assert pl.knowledge_lint(str(k))[0] == []                            # warnings only: nothing blocks a commit


def test_knowledge_cli_find_and_stamp(tmp_path, capsys, monkeypatch):
    repo, plan = _anchored_plan(tmp_path)
    assert cli.main(['plan', 'knowledge', 'find', str(plan), 'brickyard:src/brickyard/ui/x.js']) == 0
    out = capsys.readouterr().out
    assert 'knowledge/ui.md' in out and 'ui notes' in out and 'plan.md' not in out
    monkeypatch.setattr(pl, '_stamp_value', lambda anchor, repo_map, run=None: 'abc1234' if anchor.startswith(
        'brickyard') else '1.0 (tool)')
    from brickyard import knowledge as kn
    k = plan / 'knowledge'
    before = {p.name: p.read_bytes() for p in k.glob('*.md')}
    assert cli.main(['plan', 'knowledge', 'stamp', str(plan)]) == 0      # all anchored entries never checked
    for n, v in (('ui.md', 'abc1234'), ('plan.md', 'abc1234'), ('cc.md', '1.0 (tool)')):
        assert kn.checks(str(k))[n]['as_of'] == v
    assert not any('never checked' in w for w in pl.knowledge_warnings(str(plan / 'knowledge')))
    monkeypatch.setattr(pl, '_stamp_value', lambda anchor, repo_map, run=None: 'def5678')
    assert cli.main(['plan', 'knowledge', 'stamp', str(plan), 'knowledge/ui.md']) == 0   # explicit: restamped
    assert kn.checks(str(k))['ui.md']['as_of'] == 'def5678' and kn.checks(str(k))['plan.md']['as_of'] == 'abc1234'
    assert {p.name: p.read_bytes() for p in k.glob('*.md')} == before    # R17953: a check changes no file
    _entry(k, 'old.md', title='old', evidence='R5', anchor='tool:x', expires='never', as_of='1')
    assert any(w == 'old.md: evidence: / as_of: in the header: delete the line, git has it (who changed the entry: its '
               'commits; the last check: `ab plan knowledge stamp`)' for w in pl.knowledge_warnings(str(k)))
    assert cli.main(['plan', 'knowledge', 'stamp', str(plan), 'old']) == 0
    assert not {'evidence', 'as_of'} & set(pl.front_matter((k / 'old.md').read_text(encoding='utf-8')))
    assert kn.checks(str(k))['old.md']['ids'] == ['R5']


def test_no_archive_layer(tmp_path, capsys):
    """R13568: knowledge/archive/ is gone (an entry no one will read is deleted, git log keeps it): find and list
    have no --archive, and a file left in a subfolder is neither live nor citable."""
    from brickyard import knowledge as kn, knowhints
    _repo, plan = _anchored_plan(tmp_path)
    ad = plan / 'knowledge' / 'archive'
    ad.mkdir()
    _entry(ad, 'gone.md', title='job path removed', anchor='brickyard:src/brickyard/ui/app.js')
    assert {n for n, *_ in pl.find_entries(str(plan), 'brickyard:src/brickyard/ui/app.js')} == {'ui.md'}
    assert 'gone.md' not in {e['name'] for e in knowhints.load(str(plan))}
    assert not {'gone', 'job path removed'} & kn.names(str(plan))
    for argv in (['find', '--archive', str(plan), 'x'], ['list', str(plan), '--archive']):
        with pytest.raises(SystemExit):
            cli.main(['plan', 'knowledge', *argv])
    assert cli.main(['plan', 'knowledge', 'find', str(plan), 'brickyard:src/nothing.py']) == 0
    assert '--archive' not in capsys.readouterr().out


def test_stamp_value_uses_repo_head_else_date(tmp_path):
    class R:
        def __init__(self, rc, out):
            self.returncode, self.stdout = rc, out
    calls = []
    run = lambda args: calls.append(args) or R(0, 'a1b2c3d\n')
    assert pl._stamp_value('brickyard:src/x.py', {'brickyard': 'C:/r'}, run) == 'a1b2c3d'
    assert calls[0][:3] == ['git', '-C', 'C:/r']
    import datetime
    assert pl._stamp_value('user:habits', {}, run) == datetime.date.today().isoformat()


def test_find_cmd():
    from brickyard import knowledge as kn
    assert kn.find_cmd('python abx.py ab plan lint') == 'python abx.py ab plan knowledge'


def test_knowledge_steps_in_one_place(tmp_path):
    # R7219: the steps (find, rewrite, front matter, stamp, commit with the path) are only in the skill
    # `knowledge`; the brief, the refusal and the flush step say the one short `value-knowledge`
    from brickyard import knowledge as kn
    from brickyard.daemon import briefs
    d = str(tmp_path).replace('\\', '/')
    os.mkdir(os.path.join(d, 'knowledge'))
    p = kn.write_pointer(d, 'ab plan lint')
    for step in ('stamp', 'anchor:', 'Updating = rewriting', 'git -C'):
        assert step not in p and step in kn.write_rules(d, 'ab plan lint'), step
    f = briefs.flush_step(d, 'ab plan lint')
    assert p in f and 'stamp' not in f


def test_write_rules_and_pointer(tmp_path, capsys, monkeypatch):
    # R531: the brief gets a pointer; the rules come from `ab plan knowledge rules` (and the runtime's hook)
    from brickyard import knowledge as kn
    d = str(tmp_path).replace('\\', '/')
    assert 'findings.md' in kn.write_pointer(d, 'ab plan lint')          # no knowledge/: the findings wording
    os.mkdir(os.path.join(d, 'knowledge'))
    p = kn.write_pointer(d, 'ab plan lint')
    assert f'`ab plan knowledge near "{d}" <id> --text' in p and f'`ab plan knowledge rules "{d}"`' in p
    assert '`none` is a normal answer' in p     # R6636: none is normal, merge before adding
    r = kn.write_rules(d, 'ab plan lint')
    for s in ('Updating = rewriting', 'only adds lines', 'inside a sentence', 'No `evidence:` and no `as_of:` line', 'expires',
              f'ab plan knowledge stamp "{d}" knowledge/<file>', f'`ab plan lint "{d}"` until clean',
              f'ab plan knowledge commit "{d}" -m "R<id>: <what>" knowledge/<file>', 'No length or count limit', 'its own `repo:path#symbol` entry',
              'code_repos', 'auto-commits', 'never checked', '`file:<path>`'):   # R1218: anchor/staleness rules
        assert s in r, s
    monkeypatch.setenv('AB_PLAN_LINT', 'ab plan lint')
    assert pl.knowledge_main(['rules', d]) == 0
    assert capsys.readouterr().out.strip() == r



def test_audit_playbook_body_names_the_family(tmp_path):
    """R13016: the Audit Playbook's card body is rendered for the family: its plan and knowledge home filled in,
    no `{name}` left, and expert's audit command in it."""
    fam = tmp_path / 'somefam'
    fam.mkdir()
    body = pl.manual_body(str(fam), 'audit')
    plan = str(fam).replace('\\', '/')
    assert f'--plan {plan}' in body and f'{plan}/_runtime/audit/' in body
    assert '{' not in body and 'D:/expert/review/run.py audit <workspace>' in body
    assert '--topic' not in body      # R17989: the command ignores it; it takes the claims from the project itself


def test_autoresearch_playbook_body_runs_the_audit_without_its_paid_step(tmp_path):
    """R19422 / R19412 / R19082: the autoresearch card judges the track from a real audit, every audit command it is
    given leaves out the paid pre-screen, its result has the three parts, and nothing in it forbids fixing code."""
    fam = tmp_path / 'somefam'
    fam.mkdir()
    body = pl.manual_body(str(fam), 'autoresearch')
    plan = str(fam).replace('\\', '/')
    assert '{' not in body and f'{plan}/_runtime/audit/' in body
    cmds = [c for c in body.split('`') if 'review/run.py audit' in c]
    assert len(cmds) == 2 and all(c.endswith(' --no-screen') for c in cmds), cmds
    guide = next(c for c in body.split('`') if c.endswith('playbooks/audit/RULE.md'))
    assert os.path.isfile(guide), guide       # the audit Playbook it points to for the rest is there to be read
    parts = [body.index(f'\n{n}. {t}:') for n, t in ((1, 'Progress'), (2, 'Track'), (3, 'Next step'))]
    assert parts == sorted(parts)
    assert 'changes no code' not in body
    assert 'ab note <pending id> --text "' in body       # `ab note` refuses the text without --text
    assert 'ab list --state done --type manual:autoresearch`' in body    # a plain `ab list` prints no type


def test_autoresearch_playbook_reviews_the_whole_paper_before_it_says_ready(tmp_path):
    """R8264: a project with only finishing left was called ready to submit from the audit alone. The whole-paper
    review stands between the checkup and the proposal, a reused audit does not skip it, and the hand-in names it."""
    fam = tmp_path / 'somefam'
    fam.mkdir()
    body = pl.manual_body(str(fam), 'autoresearch')
    steps = [body.index(f'\nStep {n}, ') for n in ('2', '3', '3b', '4', '5')]
    assert steps == sorted(steps)
    audit, review, track = body[steps[0]:steps[1]], body[steps[2]:steps[3]], body[body.index('\n2. Track:'):]
    assert 'Step 3b' in audit and 'Step 3b' in track
    assert 'Only this review may say a paper is ready to submit' in review
    assert 'ready to submit' not in body.replace(review, '')      # no other step gives that verdict
    assert 'waits for the whole-paper review' in review and 'waits for the whole-paper review' in track
