"""R11131-1: every card writes knowledge on its own branch of the knowledge repository; the daemon merges it into
the repository's main checkout when the card takes effect (daemon/knowtrees.py)."""
import os
import subprocess

from brickyard import knowledge as kn
from brickyard import modifyguard
from brickyard.daemon import knowtrees


def _git(*a, cwd=None):
    p = subprocess.run(['git'] + list(a), cwd=cwd, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout.strip()


def _plan(tmp_path):
    plan = str(tmp_path / 'fam')
    kr = os.path.join(plan, '.brickyard')
    os.makedirs(os.path.join(kr, 'knowledge'))
    _git('init', '-q', '-b', 'master', kr)
    for k, v in (('user.email', 't@t'), ('user.name', 't')):
        _git('-C', kr, 'config', k, v)
    with open(os.path.join(kr, 'knowledge', 'a.md'), 'w', encoding='utf-8') as fh:
        fh.write('---\ntitle: A\n---\none\n')
    _git('-C', kr, 'add', '-A')
    _git('-C', kr, 'commit', '-q', '-m', 'init')
    return plan, kr


def _write(home, name, text):
    with open(os.path.join(home, 'knowledge', name), 'w', encoding='utf-8') as fh:
        fh.write(text)


def _read(kr, name):
    p = os.path.join(kr, 'knowledge', name)
    return open(p, encoding='utf-8').read() if os.path.exists(p) else None


def test_card_worktree_is_the_home_of_its_instance_only_for_its_plan(tmp_path, monkeypatch):
    plan, kr = _plan(tmp_path)
    assert knowtrees.ensure(plan, 'R1') == kn.card_path(plan, 'R1')
    assert knowtrees.ensure(plan, 'R1') == kn.card_path(plan, 'R1')      # made once
    assert kn.home(plan, 'R1') == kn.card_path(plan, 'R1')
    assert os.path.normcase(kn.home(plan)) == os.path.normcase(kr.replace('\\', '/'))
    monkeypatch.setenv(kn.CARD_HOME_ENV, kn.card_path(plan, 'R1'))
    assert kn.home(plan) == kn.card_path(plan, 'R1')
    other = str(tmp_path / 'other')
    os.makedirs(other)
    assert kn.home(other) == other              # another family's knowledge is not this card's folder
    assert knowtrees.branches(kr) == ['R1']
    kept = [os.path.normcase(os.path.abspath(m)) for m in modifyguard.maintained_paths(plan, plan)]
    for h in (kr, kn.card_path(plan, 'R1')):    # skills/ closed in the main checkout and in the card's copy
        assert os.path.normcase(os.path.abspath(os.path.join(h, 'skills'))) in kept


def test_verdict_follows_the_card_and_its_code_merge():
    assert knowtrees.verdict(None) == knowtrees.WAIT
    assert knowtrees.verdict({'state': 'claimed'}) == knowtrees.WAIT
    assert knowtrees.verdict({'state': 'done'}) == knowtrees.LAND                      # no code to land
    assert knowtrees.verdict({'state': 'done', 'merge': {'state': 'pending'}}) == knowtrees.WAIT
    assert knowtrees.verdict({'state': 'done', 'merge': {'state': 'dropped'}}) == knowtrees.WAIT
    assert knowtrees.verdict({'state': 'done', 'merge': {'state': 'merged'}}) == knowtrees.LAND
    assert knowtrees.verdict({'state': 'cancelled'}) == knowtrees.DROP


def test_done_card_lands_with_what_it_left_uncommitted_and_its_branch_goes(tmp_path):
    plan, kr = _plan(tmp_path)
    h = knowtrees.ensure(plan, 'R2')
    _write(h, 'b.md', '---\ntitle: B\n---\ncommitted\n')
    _git('-C', h, 'add', '-A')
    _git('-C', h, 'commit', '-q', '-m', 'R2: b')
    _write(h, 'c.md', '---\ntitle: C\n---\nleft uncommitted\n')
    assert _read(kr, 'b.md') is None                                    # not in the main checkout before
    items = {'R2': {'state': 'done', 'merge': {'state': 'pending'}}}
    assert knowtrees.plan(plan, items) == []                            # its code still waits
    items['R2']['merge']['state'] = 'merged'
    assert knowtrees.plan(plan, items) == [('R2', knowtrees.LAND)]
    res = knowtrees.land(plan, 'R2')
    assert res['status'] == 'landed', res
    assert 'committed' in _read(kr, 'b.md') and 'left uncommitted' in _read(kr, 'c.md')
    assert not os.path.exists(h) and knowtrees.branches(kr) == []
    assert knowtrees.plan(plan, items) == []


def test_member_knowledge_becomes_the_card_branch(tmp_path):
    """R12075: a member's pushed ab/<id> (their namespace) becomes card/<id>; into an existing one it is merged;
    a conflict is undone; a sha that is not what they pushed is refused."""
    import pytest
    plan, kr = _plan(tmp_path)
    base = _git('-C', kr, 'rev-parse', 'HEAD')

    def pushed(iid, name, text):
        _git('-C', kr, 'checkout', '-q', '--detach', base)
        _write(kr, name, text)
        _git('-C', kr, 'add', '-A')
        _git('-C', kr, 'commit', '-q', '-m', f'{iid}: member')
        sha = _git('-C', kr, 'rev-parse', 'HEAD')
        _git('-C', kr, 'update-ref', knowtrees.member_ref('m-alice', iid), sha)
        _git('-C', kr, 'checkout', '-q', 'master')
        return sha

    s7 = pushed('R7', 'm.md', 'member\n')
    with pytest.raises(ValueError):
        knowtrees.take_member(plan, 'R7', 'm-alice', base)
    with pytest.raises(ValueError):
        knowtrees.take_member(plan, 'R7', 'm-bob', s7)                      # another member's place: nothing there
    assert knowtrees.take_member(plan, 'R7', 'm-alice', s7) == 'taken'
    assert _git('-C', kr, 'rev-parse', 'card/R7') == s7 and knowtrees.branches(kr) == ['R7']
    assert knowtrees.take_member(plan, 'R7', 'm-alice', s7) == 'taken'     # again: already in
    h8 = knowtrees.ensure(plan, 'R8')                                      # the host had worked R8 before
    _write(h8, 'h.md', 'host\n')
    assert knowtrees.take_member(plan, 'R8', 'm-alice', pushed('R8', 'm8.md', 'member\n')) == 'taken'
    assert _read(h8, 'h.md') == 'host\n' and _read(h8, 'm8.md') == 'member\n'
    h9 = knowtrees.ensure(plan, 'R9')
    _write(h9, 'a.md', 'host side\n')
    assert knowtrees.take_member(plan, 'R9', 'm-alice', pushed('R9', 'a.md', 'member side\n')) == 'conflict'
    assert _git('-C', h9, 'status', '--porcelain') == '' and _read(h9, 'a.md') == 'host side\n'
    assert knowtrees.member_ref('m-alice', 'R9') in knowtrees.member_conflict_body('R9', 'm-alice')
    assert _read(kr, 'm.md') is None                                       # nothing reached master


def test_cancelled_card_branch_is_thrown_away(tmp_path):
    plan, kr = _plan(tmp_path)
    h = knowtrees.ensure(plan, 'R3')
    _write(h, 'x.md', 'about code that never landed\n')
    assert knowtrees.plan(plan, {'R3': {'state': 'cancelled'}}) == [('R3', knowtrees.DROP)]
    assert knowtrees.drop(plan, 'R3')['status'] == 'dropped'
    assert _read(kr, 'x.md') is None and not os.path.exists(h) and knowtrees.branches(kr) == []


def test_conflict_is_undone_and_a_later_merge_through_another_card_lands_it(tmp_path):
    plan, kr = _plan(tmp_path)
    for iid, text in (('R4', 'four\n'), ('R5', 'five\n')):
        h = knowtrees.ensure(plan, iid)
        _write(h, 'a.md', '---\ntitle: A\n---\n' + text)
    assert knowtrees.land(plan, 'R4')['status'] == 'landed'
    res = knowtrees.land(plan, 'R5')
    assert res['status'] == 'conflict' and res['files'] == ['knowledge/a.md']
    assert _git('-C', kr, 'status', '--porcelain') == ''                # the merge was undone
    assert 'four' in _read(kr, 'a.md') and knowtrees.branches(kr) == ['R5']
    assert 'merge card/R5' in knowtrees.conflict_body(kr, 'R5', res['files'])
    h6 = knowtrees.ensure(plan, 'R6')                                   # the knowledge-only card that settles it
    p = subprocess.run(['git', '-C', h6, 'merge', 'card/R5'], capture_output=True, text=True)
    assert p.returncode != 0
    _write(h6, 'a.md', '---\ntitle: A\n---\nfour and five\n')
    _git('-C', h6, 'add', '-A')
    _git('-C', h6, 'commit', '-q', '--no-edit')
    assert knowtrees.land(plan, 'R6')['status'] == 'landed'
    assert knowtrees.land(plan, 'R5')['status'] == 'landed'             # already in: nothing left to merge
    assert 'four and five' in _read(kr, 'a.md') and knowtrees.branches(kr) == []


def test_tick_lands_done_cards_and_posts_one_knowledge_only_card_per_conflict(tmp_path):
    from types import SimpleNamespace
    from brickyard.daemon import worktrees
    from brickyard.daemon.core import Tick
    plan, kr = _plan(tmp_path)
    for iid, text in (('R7', 'seven\n'), ('R8', 'eight\n')):
        _write(knowtrees.ensure(plan, iid), 'a.md', '---\ntitle: A\n---\n' + text)
    posts, logs = [], []
    fake = SimpleNamespace(
        dry=False, now=1000.0, git=worktrees.git, family_dir=plan, wls={'fam': {}}, changed=False,
        items={'R7': {'state': 'done'}, 'R8': {'state': 'done', 'merge': {'state': 'merged'}}},
        reg=SimpleNamespace(data={}), KNOWLEDGE_RETRY=Tick.KNOWLEDGE_RETRY,
        log=lambda what, **kw: logs.append((what, kw)),
        board=SimpleNamespace(post=lambda *a, **kw: posts.append((a, kw)) or {'id': 'R9'}))
    Tick._knowledge_cards(fake, knowtrees, plan, kr)
    assert [kw['status'] for _w, kw in logs] == ['landed', 'conflict']
    assert len(posts) == 1 and posts[0][1]['modify'] is False and posts[0][0][1] == 'fam'
    assert fake.reg.data['knowledge_cards']['R8']['item'] == 'R9'
    fake.now += 10 * Tick.KNOWLEDGE_RETRY
    Tick._knowledge_cards(fake, knowtrees, plan, kr)       # head unmoved: not tried again, no second card
    assert len(logs) == 2 and len(posts) == 1


def test_merge_the_repository_check_refuses_is_undone_and_names_the_problem(tmp_path):
    from brickyard import knowcheck
    plan, kr = _plan(tmp_path)
    knowcheck.install(kr)
    h = knowtrees.ensure(plan, 'R10')
    _write(h, 'bad.md', 'no front matter, left uncommitted\n')     # commit_left skips the check: the merge has it
    res = knowtrees.land(plan, 'R10')
    assert res['status'] == 'rejected', res
    assert res['files'] == ['knowledge/bad.md: no front matter (--- title/evidence ... ---)']
    assert _git('-C', kr, 'status', '--porcelain') == '' and _read(kr, 'bad.md') is None
    assert knowtrees.branches(kr) == ['R10']
    assert 'merge card/R10' in knowtrees.rejected_body(kr, 'R10', res['files'])


def test_without_knowledge_repository_nothing_is_made(tmp_path):
    plan = str(tmp_path / 'fam')
    os.makedirs(plan)
    assert knowtrees.ensure(plan, 'R1') == '' and knowtrees.plan(plan, {'R1': {'state': 'done'}}) == []
    assert kn.card_home(plan, 'R1') == '' and kn.home(plan, 'R1') == plan
