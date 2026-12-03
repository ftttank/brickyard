"""R1891: the console's editable Goal line — planschema.goal_text / replace_goal and actions.set_goal, which
commits task_plan.md past the spechook (R1129) by citing a done item from the user that records the edit."""
import os
import subprocess
import sys

import pytest

from brickyard.board import Board
from brickyard.control import planschema, spechook
from brickyard.control.common import ControlError, UsageError
from brickyard.ui import actions

PLAN = ('# P\n\n## Principles\n- p\n\n## Goal\n<!-- Goal: one line\n  (R1888) -->\nFirst line.\nsecond line.\n\n'
        '## Workloads\n| Workload | Kind | Executor | Desired | Max | Owns | Notes |\n'
        '|---|---|---|---|---|---|---|\n| w | resident | ai | running | 1 | x | |\n')


def test_goal_text_joins_lines_without_comments():
    assert planschema.goal_text(PLAN) == 'First line. second line.'
    assert planschema.goal_text('# P\n## Goal Ledger\nx\n') == ''


def test_replace_goal_keeps_comment_and_other_sections():
    new = planschema.replace_goal(PLAN, 'One\nsentence.  ')
    assert new == PLAN.replace('First line.\nsecond line.\n', 'One sentence.\n')
    assert planschema.goal_text(new) == 'One sentence.'


def test_replace_goal_last_section_crlf_and_fence():
    t = '# P\r\n```\r\n## Goal\r\n```\r\n## Goal\r\nold'
    assert planschema.replace_goal(t, 'new') == '# P\r\n```\r\n## Goal\r\n```\r\n## Goal\r\nnew'


def test_replace_goal_refuses_empty_or_missing():
    with pytest.raises(ValueError):
        planschema.replace_goal(PLAN, ' \n ')
    with pytest.raises(ValueError):
        planschema.replace_goal('# P\n## Workloads\n', 'x')


def _git(repo, *a):
    return subprocess.run(['git', '-C', str(repo), *a], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def fam(tmp_path):
    r = tmp_path / 'fam'
    r.mkdir()
    _git(r, 'init', '-q', '-b', 'master')
    _git(r, 'config', 'user.email', 't@example.com')
    _git(r, 'config', 'user.name', 't')
    (r / 'task_plan.md').write_text(PLAN, encoding='utf-8', newline='\n')
    _git(r, 'add', 'task_plan.md')
    _git(r, 'commit', '-q', '--no-verify', '-m', 'init')
    Board(str(r / '_board')).ensure()
    hook = r / '.git' / 'hooks' / 'commit-msg'
    src = os.path.join(os.path.dirname(os.path.dirname(spechook.__file__)), '..')
    hook.write_text('#!/bin/sh\nPYTHONPATH="%s" exec "%s" -m brickyard.control.spechook "$1"\n'
                    % (os.path.abspath(src).replace('\\', '/'), sys.executable.replace('\\', '/')),
                    encoding='utf-8', newline='\n')
    hook.chmod(0o755)
    return r


def test_set_goal_commits_past_the_spechook(fam):
    res = actions.set_goal(str(fam), 'A new goal.')
    assert res['changed'] and res['commit']
    assert _git(fam, 'log', '-1', '--format=%s').strip() == f'{res["id"]}: console: user edited Goal'
    assert _git(fam, 'status', '--porcelain', '--', 'task_plan.md') == ''
    assert planschema.goal_text((fam / 'task_plan.md').read_text(encoding='utf-8')) == 'A new goal.'
    it = Board(str(fam / '_board')).fold()[res['id']]
    assert (it['from'], it['state']) == ('user', 'done') and 'A new goal.' in it['result']
    again = actions.set_goal(str(fam), 'A new goal.')
    assert not again['changed'] and again['id'] is None


def test_set_goal_refused_commit_restores_file(fam):
    hook = fam / '.git' / 'hooks' / 'commit-msg'
    hook.write_text('#!/bin/sh\necho no >&2\nexit 1\n', encoding='utf-8', newline='\n')
    with pytest.raises(ControlError):
        actions.set_goal(str(fam), 'Other goal.')
    assert (fam / 'task_plan.md').read_text(encoding='utf-8') == PLAN
    assert _git(fam, 'status', '--porcelain', '--', 'task_plan.md') == ''


def test_set_goal_empty_is_refused(fam):
    with pytest.raises(UsageError):
        actions.set_goal(str(fam), '\n ')
