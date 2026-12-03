"""brickyard/planinit.py: `ab plan init` / `ab plan adopt` (R1536)."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import cli  # noqa: E402
from brickyard import planinit as pi  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.control import planschema, spec  # noqa: E402


def _read(p):
    with open(p, encoding='utf-8', newline='') as f:
        return f.read()


def _git_ok():
    try:
        return subprocess.run(['git', '--version'], capture_output=True).returncode == 0
    except OSError:
        return False


def test_init_creates_a_valid_board_family(tmp_path, capsys):
    d = tmp_path / 'myplan'
    assert cli.main(['plan', 'init', str(d), '--goal', 'Ship the thing.', '--no-git']) == 0
    text = _read(d / 'task_plan.md')
    assert planschema.check(text) == []
    s = spec.parse_spec(text)
    assert [w['name'] for w in s['workloads']] == ['myplan'] and not s['errors']
    assert s['workloads'][0]['desired'] == 0
    assert text.index('## Workloads') < text.index('## Phases')
    assert Board(str(d / '_board')).exists()
    assert (d / 'knowledge').is_dir()
    assert 'knowledge/' in _read(d / 'findings.md')
    assert '_board/' in _read(d / '.gitignore').splitlines()
    out = capsys.readouterr().out
    assert '--as myplan inbox' in out


def test_init_refuses_existing_plan(tmp_path, capsys):
    (tmp_path / 'task_plan.md').write_bytes(b'# x\n')
    assert cli.main(['plan', 'init', str(tmp_path), '--no-git']) == 1
    assert 'adopt' in capsys.readouterr().out
    assert _read(tmp_path / 'task_plan.md') == '# x\n'


def test_adopt_refuses_missing_plan(tmp_path, capsys):
    assert cli.main(['plan', 'adopt', str(tmp_path), '--no-git']) == 1
    assert not (tmp_path / '_board').exists()


def test_adopt_adds_only_missing_and_keeps_everything(tmp_path, capsys):
    old = ('# Task Plan\r\n\r\n## Goal\r\nOld goal.\r\n\r\n## Next Step\r\n- do x\r\n\r\n'
           '```\r\n## Phases\r\n```\r\n\r\n## Phases\r\n### Phase 1\r\n')
    (tmp_path / 'task_plan.md').write_bytes(old.encode('utf-8'))
    (tmp_path / 'findings.md').write_bytes(b'# Findings\n### keep me\n')
    (tmp_path / '.gitignore').write_bytes(b'node_modules/')
    assert cli.main(['plan', 'adopt', str(tmp_path), '--workload', 'w1', '--no-git']) == 0
    text = _read(tmp_path / 'task_plan.md')
    for ln in old.split('\r\n'):
        assert ln in text
    assert text.count('## Goal\r\n') == 1 and 'Old goal.' in text
    # inserted before the real Phases heading, not the fenced one; CRLF kept
    assert text.index('## Workloads') > text.index('```\r\n## Phases')
    assert text.index('## Workloads') < text.rindex('## Phases')
    assert '\n' not in text.replace('\r\n', '')
    assert [w['name'] for w in spec.parse_spec(text)['workloads']] == ['w1']
    assert _read(tmp_path / 'findings.md') == '# Findings\n### keep me\n'
    gi = _read(tmp_path / '.gitignore').splitlines()
    assert gi[0] == 'node_modules/' and '_board/' in gi
    out = capsys.readouterr().out
    assert 'note: ' in out and 'Next Step' in out        # retired section is reported, not removed


def test_adopt_is_idempotent(tmp_path, capsys):
    (tmp_path / 'task_plan.md').write_text('# P\n## Goal\ng\n', encoding='utf-8')
    assert cli.main(['plan', 'adopt', str(tmp_path), '--no-git']) == 0
    first = {f: _read(tmp_path / f) for f in ('task_plan.md', 'findings.md', '.gitignore')}
    b = Board(str(tmp_path / '_board'))
    log = _read(b.log)
    capsys.readouterr()
    assert cli.main(['plan', 'adopt', str(tmp_path), '--no-git']) == 0
    assert {f: _read(tmp_path / f) for f in first} == first
    assert _read(b.log) == log
    out = capsys.readouterr().out
    assert 'already' in out and 'added' not in out and 'created' not in out


def test_git_init_and_first_commit(tmp_path, capsys):
    if not _git_ok():
        return
    d = tmp_path / 'p'
    env_keys = ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')
    saved = {k: os.environ.get(k) for k in env_keys}
    os.environ.update({k: 'ab-test' if 'NAME' in k else 'ab@test.invalid' for k in env_keys})
    try:
        assert cli.main(['plan', 'init', str(d), '--goal', 'g']) == 0
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    r = subprocess.run(['git', '-C', str(d), 'ls-files'], capture_output=True, text=True)
    tracked = set(r.stdout.split())
    assert {'task_plan.md', 'findings.md', '.gitignore'} <= tracked
    assert not any(t.startswith('_board') for t in tracked)
    capsys.readouterr()
    # second run: already a repo, nothing committed
    assert cli.main(['plan', 'adopt', str(d)]) == 0
    assert 'already inside the work tree' in capsys.readouterr().out


def _with_git_ident(fn):
    env_keys = ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')
    saved = {k: os.environ.get(k) for k in env_keys}
    os.environ.update({k: 'ab-test' if 'NAME' in k else 'ab@test.invalid' for k in env_keys})
    try:
        return fn()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _tracked(d):
    return set(subprocess.run(['git', '-C', str(d), 'ls-files'], capture_output=True, text=True).stdout.split())


def test_adopt_commits_all_plan_md_files(tmp_path, capsys):
    """R1538: progress.md / findings_archive.md are part of the old plan's history; dashboard.md is not."""
    if not _git_ok():
        return
    for f in ('task_plan.md', 'findings.md', 'progress.md', 'findings_archive.md', 'dashboard.md'):
        (tmp_path / f).write_text('# x\n', encoding='utf-8')
    assert _with_git_ident(lambda: cli.main(['plan', 'adopt', str(tmp_path)])) == 0
    tracked = _tracked(tmp_path)
    assert {'task_plan.md', 'findings.md', 'progress.md', 'findings_archive.md', '.gitignore'} <= tracked
    assert 'dashboard.md' not in tracked


def test_rerun_adopt_commits_plan_files_left_untracked(tmp_path, capsys):
    """A dir adopted before R1538 (only task_plan/findings/.gitignore committed) gets the rest on a rerun."""
    if not _git_ok():
        return
    (tmp_path / 'task_plan.md').write_text('# x\n', encoding='utf-8')
    assert _with_git_ident(lambda: cli.main(['plan', 'adopt', str(tmp_path)])) == 0
    (tmp_path / 'progress.md').write_text('# old log\n', encoding='utf-8')
    capsys.readouterr()
    assert _with_git_ident(lambda: cli.main(['plan', 'adopt', str(tmp_path)])) == 0
    assert 'committed the untracked progress.md' in capsys.readouterr().out
    assert 'progress.md' in _tracked(tmp_path)
    assert _with_git_ident(lambda: cli.main(['plan', 'adopt', str(tmp_path)])) == 0
    assert 'all tracked' in capsys.readouterr().out


def test_adopt_inside_a_foreign_repo_commits_nothing(tmp_path, capsys):
    if not _git_ok():
        return
    subprocess.run(['git', '-C', str(tmp_path), 'init', '-q'], check=True)
    d = tmp_path / 'sub'
    d.mkdir()
    (d / 'task_plan.md').write_text('# x\n', encoding='utf-8')
    assert cli.main(['plan', 'adopt', str(d)]) == 0
    assert 'nothing committed' in capsys.readouterr().out
    assert _tracked(tmp_path) == set()
