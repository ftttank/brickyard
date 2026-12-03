"""R1197 (R1129 = 1B + hook): commit-msg guard on task_plan.md spec sections in the knowledge repo."""
import os
import subprocess
import sys

import pytest

from brickyard.board import Board
from brickyard.control import spechook

PLAN = """# Task Plan: x

## Goal
Do the thing.

## Goal Ledger
| Item | Status | Evidence |
|---|---|---|
| a | not started | |

## Current Phase
see dashboard.md

## Direction
- rule one (R1)

## Workloads
| Workload | Kind |
|---|---|
| w | long |

## Phases
### Phase 1
"""


def edit(text, old, new):
    assert old in text
    return text.replace(old, new)


def items():
    return {
        'R10': {'id': 'R10', 'to': 'user', 'from': 'w', 'state': 'done'},     # user answered
        'R11': {'id': 'R11', 'to': 'user', 'from': 'w', 'state': 'open'},     # asked, not answered
        'R12': {'id': 'R12', 'to': 'w', 'from': 'user', 'state': 'open'},     # user wrote it
        'R13': {'id': 'R13', 'to': 'w', 'from': 'w', 'state': 'done'},        # an instance's item
    }


def test_sections_keys_and_fences():
    s = spechook.sections(PLAN + '```\n## Goal\n```\n')
    assert set(s) >= {'', 'goal', 'goal ledger', 'current phase', 'direction', 'workloads', 'phases'}
    assert '## Goal' in s['phases']                      # fenced heading stays in its section
    assert spechook.section_key('Goal Ledger (one row per need)') == 'goal ledger'
    assert spechook.section_key('Workloads') == 'workloads'


@pytest.mark.parametrize('old,new', [('Do the thing.', 'Do another thing.'),
                                     ('- rule one (R1)', '- rule one (R1)\n- rule two'),
                                     ('| w | long |', '| w | script |')])
def test_spec_sections_need_a_user_item(old, new):
    after = edit(PLAN, old, new)
    assert spechook.check(PLAN, after, 'R13: tweak', items())         # instance item only: refused
    assert spechook.check(PLAN, after, 'no ref at all', items())
    assert spechook.check(PLAN, after, 'R11 asked', items())          # asked but not answered
    assert spechook.check(PLAN, after, 'R99 unknown', items())
    assert spechook.check(PLAN, after, 'R10=B: rule', items()) is None
    assert spechook.check(PLAN, after, 'per R12 and R13', items()) is None


def test_leftover_ledger_is_an_ordinary_section():
    """R445: the Goal Ledger was dropped; changing or removing a leftover one needs no citation."""
    after = edit(PLAN, '| a | not started | |', '| a | done | R13, abc123 |')
    assert spechook.check(PLAN, after, 'ledger', items()) is None
    gone = edit(PLAN, '## Goal Ledger\n| Item | Status | Evidence |\n|---|---|---|\n| a | not started | |\n\n', '')
    assert spechook.check(PLAN, gone, 'no ref', items()) is None


def test_principles_are_an_ordinary_section():
    # R2472: nothing reads `## Principles` any more, so a change to a leftover one needs no user item
    after = PLAN.replace('## Goal\n', '## Principles\n- judge by evidence\n\n## Goal\n')
    assert spechook.check(PLAN, after, 'R13: add', items()) is None


def test_other_sections_and_comment_lines():
    after = edit(PLAN, 'see dashboard.md', 'pointer')
    assert spechook.check(PLAN, after, 'whatever', items()) is None
    goal = edit(PLAN, 'Do the thing.', 'Changed.')
    assert spechook.check(PLAN, goal, 'x\n# R10 in a comment line', items())


def test_new_file_counts_as_spec_change():
    assert spechook.check('', PLAN, 'init', items())
    assert spechook.check('', PLAN, 'init (R10)', items()) is None


def _git(repo, *a):
    subprocess.run(['git', '-C', str(repo), *a], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / 'plan'
    r.mkdir()
    _git(r, 'init', '-q', '-b', 'master')
    _git(r, 'config', 'user.email', 't@example.com')
    _git(r, 'config', 'user.name', 't')
    (r / 'task_plan.md').write_text(PLAN, encoding='utf-8', newline='\n')
    _git(r, 'add', 'task_plan.md')
    _git(r, 'commit', '-q', '--no-verify', '-m', 'init')
    b = Board(str(r / '_board'))
    b.ensure()
    q = b.post('request', 'user', 'w', 'which way?')['id']
    b.claim(q, 'user', 'u')
    b.done(q, 'u', 'B')
    mine = b.post('request', 'w', 'w', 'chore')['id']
    hook = r / '.git' / 'hooks' / 'commit-msg'
    src = os.path.join(os.path.dirname(os.path.dirname(spechook.__file__)), '..')
    hook.write_text('#!/bin/sh\nPYTHONPATH="%s" exec "%s" -m brickyard.control.spechook "$1"\n'
                    % (os.path.abspath(src).replace('\\', '/'), sys.executable.replace('\\', '/')),
                    encoding='utf-8', newline='\n')
    hook.chmod(0o755)
    return r, q, mine


def _commit(r, msg):
    return subprocess.run(['git', '-C', str(r), 'commit', '-q', '-m', msg], capture_output=True, text=True)


def test_hook_in_a_real_repo(repo):
    r, user_q, mine = repo
    p = r / 'task_plan.md'
    p.write_text(edit(PLAN, 'Do the thing.', 'Do more.'), encoding='utf-8', newline='\n')
    _git(r, 'add', 'task_plan.md')
    res = _commit(r, f'{mine}: goal')
    assert res.returncode != 0 and 'spechook' in res.stderr
    assert _commit(r, f'{user_q}=B: goal').returncode == 0
    (r / 'findings.md').write_text('x\n', encoding='utf-8')
    _git(r, 'add', 'findings.md')
    assert _commit(r, 'findings, no ref').returncode == 0
    p.write_text(edit(PLAN, 'Do the thing.', 'Do less.'), encoding='utf-8', newline='\n')   # not staged
    only = ['git', '-C', str(r), 'commit', '-q', '-m']
    assert subprocess.run(only + [f'{mine}: x', '--', 'task_plan.md'], capture_output=True).returncode != 0
    assert subprocess.run(only + [f'{user_q}: x', '--', 'task_plan.md'], capture_output=True).returncode == 0


def test_main_without_board_refuses_spec_change(tmp_path, repo):
    r, user_q, _ = repo
    (r / 'task_plan.md').write_text(edit(PLAN, '- rule one (R1)', '- rule'), encoding='utf-8', newline='\n')
    _git(r, 'add', 'task_plan.md')
    msg = tmp_path / 'msg'
    msg.write_text(f'{user_q}: x', encoding='utf-8')
    assert spechook.main([str(msg), '--repo', str(r)]) == 0
    assert spechook.main([str(msg), '--repo', str(r), '--board', str(tmp_path / 'none')]) == 1
