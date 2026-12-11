"""`ab code map` (R2802): the live code map generator."""
import os

import pytest

from brickyard import codemap


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / 'myrepo'
    (r / 'src' / 'pkg').mkdir(parents=True)
    (r / 'src' / 'pkg' / 'core.py').write_text(
        '"""Core module. The engine room.\n\nMore detail here that should be dropped."""\n'
        'import os\n\n\n'
        'def alpha(a, b):\n    """Do alpha things."""\n    return a + b\n\n\n'
        'class Bucket:\n    """A bucket of stuff."""\n    def method(self):\n        pass\n',
        encoding='utf-8')
    (r / 'src' / 'pkg' / 'util.js').write_text(
        '// Utility helpers for the UI.\n'
        'export function render(x) { return x; }\n'
        'class Widget {}\n', encoding='utf-8')
    (r / 'docs').mkdir()
    (r / 'docs' / 'guide.md').write_text('# The Guide\n\nHow to use it.\n', encoding='utf-8')
    (r / 'src' / 'pkg' / '__pycache__').mkdir()
    (r / 'src' / 'pkg' / '__pycache__' / 'x.py').write_text('skip me', encoding='utf-8')
    return r


def rmap(repo):
    return {'myrepo': str(repo)}


# ---- overview ----

def test_overview_defaults_to_src(repo):
    text, code = codemap.render(rmap(repo))
    assert code == 0
    assert 'src/pkg/core.py' in text
    assert 'Core module.' in text                           # the module docstring's first sentence
    assert 'engine room' not in text                        # later sentences dropped
    assert 'More detail here' not in text                   # the rest of the paragraph is dropped
    assert '__pycache__' not in text                        # noise dir skipped
    assert 'guide.md' not in text                            # overview defaults to src/, not docs/


def test_overview_has_line_counts(repo):
    text, _ = codemap.render(rmap(repo))
    line = next(l for l in text.splitlines() if l.startswith('src/pkg/core.py'))
    assert 'L' in line.split()[1]


def test_overview_omits_symbols(repo):
    text, _ = codemap.render(rmap(repo))
    assert 'def alpha' not in text                           # overview is one line per file, no symbols


# ---- file detail ----

def test_file_detail_lists_symbols(repo):
    text, code = codemap.render(rmap(repo), target='myrepo:src/pkg/core.py')
    assert code == 0
    assert 'def alpha(a, b)' in text
    assert 'Do alpha things.' in text
    assert 'class Bucket' in text
    assert '7: def alpha' in text                            # line number of the def


def test_js_file_detail(repo):
    text, code = codemap.render(rmap(repo), target='myrepo:src/pkg/util.js')
    assert code == 0
    assert 'Utility helpers' in text
    assert 'def render' in text                              # js function -> def
    assert 'class Widget' in text


def test_md_title(repo):
    text, _ = codemap.render(rmap(repo), target='myrepo:docs')
    assert 'The Guide' in text


# ---- grep ----

def test_grep_filters_and_shows_symbols(repo):
    text, code = codemap.render(rmap(repo), target='myrepo:src', grep='bucket')
    assert code == 0
    assert 'class Bucket' in text
    assert 'def alpha' not in text                           # alpha does not match 'bucket'
    assert 'util.js' not in text                             # util.js has no 'bucket'


def test_grep_matches_docstring(repo):
    text, _ = codemap.render(rmap(repo), target='myrepo:src', grep='alpha things')
    assert 'def alpha' in text


# ---- directory target ----

def test_directory_target(repo):
    text, code = codemap.render(rmap(repo), target='myrepo:docs')
    assert code == 0
    assert 'guide.md' in text
    assert 'core.py' not in text                             # scoped to docs/


# ---- errors / edge cases ----

def test_no_repos():
    text, code = codemap.render({})
    assert code == 2
    assert 'no code repos' in text


def test_unknown_repo(repo):
    text, code = codemap.render(rmap(repo), target='nope:x')
    assert code == 2
    assert 'unknown repo' in text


def test_missing_path(repo):
    text, code = codemap.render(rmap(repo), target='myrepo:does/not/exist')
    assert code == 2
    assert 'does not exist' in text


def test_bare_path_uses_default_repo(repo):
    text, code = codemap.render(rmap(repo), target='src/pkg/core.py')
    assert code == 0
    assert 'def alpha' in text


def test_multiple_repos_need_a_name(repo, tmp_path):
    other = tmp_path / 'other'
    (other / 'src').mkdir(parents=True)
    text, code = codemap.render({'myrepo': str(repo), 'other': str(other)})
    assert code == 2
    assert 'name a repo' in text


# ---- helpers ----

def test_first_sentence_truncates():
    assert codemap._first_sentence('one. two.') == 'one.'
    long = 'x' * 300
    assert codemap._first_sentence(long).endswith('…')
    assert len(codemap._first_sentence(long)) <= codemap.DESC_MAX


def test_symbol_blocks_keys_nested_defs_by_dotted_path():
    """R14001: 'B.m' is B's method even when an earlier class A has an m; bare 'm' stays the first one."""
    src = ('class A:\n    def m(self):\n        return 1\n\n\n'
           'class B:\n    def m(self):\n        return 2\n\n    class Inner:\n        def m(self):\n            return 4\n')
    b = codemap.symbol_blocks('x.py', src)
    assert 'return 1' in b['A.m'] and 'return 1' in b['m']
    assert 'return 2' in b['B.m'] and 'return 4' not in b['B.m']
    assert 'return 4' in b['B.Inner.m']


def test_symbols_bad_syntax_no_crash(tmp_path):
    assert codemap._symbols('x.py', 'def (') == []


# ---- env resolution ----

def test_worktree_override(repo, tmp_path, monkeypatch):
    wt = tmp_path / 'myrepo-wt-abc'
    (wt / 'src').mkdir(parents=True)
    (wt / 'src' / 'only.py').write_text('"""Only in the worktree."""\n', encoding='utf-8')
    pol = tmp_path / 'plan'
    pol.mkdir()
    from polfile import write_policy
    write_policy(str(pol), {'code_repos': {'myrepo': str(repo)}})
    monkeypatch.setenv('AB_WORKTREE', str(wt))
    monkeypatch.setenv('AB_WORKTREE_REPO', str(repo))
    m = codemap.repo_map(str(pol))
    assert os.path.normcase(m['myrepo']) == os.path.normcase(str(wt))
    text, code = codemap.render(m)
    assert 'only.py' in text                                 # reads the worktree, not the base repo


def test_resolve_plan_dir_env(monkeypatch, tmp_path):
    monkeypatch.delenv('AB_PLAN_DIR', raising=False)
    monkeypatch.delenv('AB_FAMILY_DIR', raising=False)
    monkeypatch.setenv('AB_BOARD', str(tmp_path / 'fam' / '_board'))
    assert codemap.resolve_plan_dir() == os.path.normpath(str(tmp_path / 'fam'))
    monkeypatch.setenv('AB_PLAN_DIR', str(tmp_path / 'p'))
    assert codemap.resolve_plan_dir() == str(tmp_path / 'p')
    assert codemap.resolve_plan_dir('explicit') == 'explicit'


def test_cli_routing(repo, capsys, monkeypatch):
    from brickyard import cli
    monkeypatch.setenv('AB_PLAN_DIR', str(repo.parent / 'none'))
    monkeypatch.setenv('AB_WORKTREE', str(repo))
    monkeypatch.setenv('AB_WORKTREE_REPO', str(repo))
    rc = cli.main(['code', 'map', 'myrepo:src/pkg/core.py'])
    out = capsys.readouterr().out
    assert rc == 0
    assert 'def alpha' in out
