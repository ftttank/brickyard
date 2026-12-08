"""R11968-3: the knowledge repository's commit hooks (brickyard.knowcheck) refuse a skill file whose front matter
cannot be read and a knowledge entry that breaks the entry rules, in the main checkout and in a card's worktree."""
import os
import subprocess

from brickyard import knowcheck
from brickyard.daemon import knowtrees

GOOD_ENTRY = '---\ntitle: {t}\nevidence: R1\nanchor: brickyard:src/{t}.py\n---\nbody\n'
GOOD_SKILL = '---\nbrief: b\nwhen: w\ntrigger: PreToolUse Bash command git\n---\nbody\n'
BAD_SKILL = '---\nbrief: b\nwhen: w\ntrigger: PreToolUse Bash command git\nbody without the closing line\n'


def _git(*a):
    return subprocess.run(['git'] + list(a), capture_output=True, text=True)


def _repo(tmp_path):
    plan = str(tmp_path / 'fam')
    kr = os.path.join(plan, '.brickyard')
    os.makedirs(os.path.join(kr, 'knowledge'))
    _git('init', '-q', '-b', 'master', kr)
    for k, v in (('user.email', 't@t'), ('user.name', 't')):
        _git('-C', kr, 'config', k, v)
    _put(kr, 'knowledge/old.md', 'an entry that was already wrong before the hook\n')
    _git('-C', kr, 'add', '-A')
    assert _git('-C', kr, 'commit', '-q', '-m', 'init').returncode == 0
    assert knowcheck.install(kr) is True
    assert knowcheck.install(kr) is False                   # written once, then left alone
    return plan, kr


def _put(root, rel, text):
    p = os.path.join(root, *rel.split('/'))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)


def _commit(root, rel, text):
    _put(root, rel, text)
    _git('-C', root, 'add', '--', rel)
    return _git('-C', root, 'commit', '-q', '-m', 'x')


def test_main_checkout_refuses_a_skill_without_readable_front_matter(tmp_path):
    _plan, kr = _repo(tmp_path)
    p = _commit(kr, 'skills/jit/mine/RULE.md', BAD_SKILL)
    assert p.returncode != 0 and 'skills/jit/mine/RULE.md: no front matter' in p.stderr
    assert knowcheck.MARK in p.stderr
    _put(kr, 'skills/jit/mine/RULE.md', GOOD_SKILL)
    _git('-C', kr, 'add', '-A', 'skills')
    assert _git('-C', kr, 'commit', '-q', '-m', 'x').returncode == 0
    p = _commit(kr, 'skills/jit/commit/RULE.md', GOOD_SKILL)    # a brickyard package skill's name
    assert p.returncode != 0 and 'also a skill of the brickyard package' in p.stderr


def test_card_worktree_refuses_a_bad_entry_and_an_untouched_old_one_blocks_nothing(tmp_path):
    plan, kr = _repo(tmp_path)
    h = knowtrees.ensure(plan, 'R1')
    p = _commit(h, 'knowledge/new.md', '---\ntitle: New\n---\nno evidence, no anchor\n')
    assert p.returncode != 0
    assert 'knowledge/new.md: front matter has no evidence' in p.stderr and 'old.md' not in p.stderr
    assert _commit(h, 'knowledge/new.md', GOOD_ENTRY.format(t='new')).returncode == 0
    p = _commit(h, 'knowledge/twin.md', GOOD_ENTRY.format(t='new').replace('title: new', 'title: other'))
    assert p.returncode != 0 and 'same anchor as new.md' in p.stderr
    _git('-C', h, 'reset', '-q')                            # the refused file stays staged: unstage it
    assert _commit(h, 'notes.txt', 'not checked\n').returncode == 0


def test_hook_passes_with_a_note_when_the_checker_is_gone(tmp_path):
    _plan, kr = _repo(tmp_path)
    knowcheck.install(kr, src=str(tmp_path / 'nowhere'))
    p = _commit(kr, 'knowledge/new.md', 'bad\n')
    assert p.returncode == 0 and 'not checked' in p.stderr
