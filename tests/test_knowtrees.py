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


def _member_conflict(tmp_path):
    """R9 as take_member leaves it on a conflict: the host's side on card/R9, the member's in their namespace."""
    plan, kr = _plan(tmp_path)
    _write(kr, 'a.md', '---\ntitle: A\n---\nmember side\n')
    _git('-C', kr, 'commit', '-qam', 'R9: member')
    sha = _git('-C', kr, 'rev-parse', 'HEAD')
    ref = knowtrees.member_ref('m-alice', 'R9')
    _git('-C', kr, 'update-ref', ref, sha)
    _git('-C', kr, 'reset', '-q', '--hard', 'HEAD~1')
    h9 = knowtrees.ensure(plan, 'R9')
    _write(h9, 'a.md', '---\ntitle: A\n---\nhost side\n')
    assert knowtrees.take_member(plan, 'R9', 'm-alice', sha) == 'conflict'
    return plan, kr, h9, ref


def _settle(home, ref):
    """Step 2 of the member-conflict card, with the git calls its text gives."""
    body = knowtrees.member_conflict_body('R9', 'm-alice')
    assert f'git -C <dir> diff HEAD...{ref}' in body and f'git -C <dir> show {ref}:<path>' in body
    assert '+member side' in _git('-C', home, 'diff', f'HEAD...{ref}')
    assert 'member side' in _git('-C', home, 'show', f'{ref}:knowledge/a.md')
    _write(home, 'a.md', '---\ntitle: A\n---\nhost and member side\n')
    _git('-C', home, 'add', '-A')
    _git('-C', home, 'commit', '-q', '-m', 'R11: both sides')


def test_member_conflict_is_settled_after_the_card_landed_and_its_folder_is_gone(tmp_path):
    """R17589: the card is done right after its conflict card is posted, so its folder and branch are mostly gone."""
    plan, kr, h9, ref = _member_conflict(tmp_path)
    assert knowtrees.land(plan, 'R9')['status'] == 'landed'
    assert not os.path.exists(h9) and knowtrees.branches(kr) == []
    _settle(knowtrees.ensure(plan, 'R11'), ref)
    assert knowtrees.land(plan, 'R11')['status'] == 'landed'
    assert 'host and member side' in _read(kr, 'a.md')


def test_member_conflict_is_settled_while_the_card_still_waits_for_its_code(tmp_path):
    plan, kr, _h9, ref = _member_conflict(tmp_path)
    h11 = knowtrees.ensure(plan, 'R11')
    assert 'merge card/R9' in knowtrees.member_conflict_body('R9', 'm-alice')
    _git('-C', h11, 'merge', '-q', 'card/R9')
    _settle(h11, ref)
    assert 'one' in _read(kr, 'a.md')                                      # master waits for R9 (after:R9)
    assert knowtrees.land(plan, 'R9')['status'] == 'landed'
    assert knowtrees.land(plan, 'R11')['status'] == 'landed'
    assert 'host and member side' in _read(kr, 'a.md')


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


def test_the_card_for_a_skill_file_may_change_prompts(tmp_path, monkeypatch):
    """R19094: a conflicting or refused skill file goes to a card the write guard lets fix it."""
    from types import SimpleNamespace
    from brickyard import knowcheck
    from brickyard.daemon import worktrees
    from brickyard.daemon.core import Tick
    from brickyard.promptscope import PROMPTS
    plan, kr = _plan(tmp_path)

    def skill(home, topic, text):
        p = os.path.join(home, 'skills', 'jit', topic, 'RULE.md')
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(text)
        return p

    for iid, text in (('R20', 'twenty\n'), ('R21', 'twenty-one\n')):
        skill(knowtrees.ensure(plan, iid), 'same', text)
    posts, logs = [], []
    fake = SimpleNamespace(
        dry=False, now=1000.0, git=worktrees.git, family_dir=plan, wls={'fam': {}}, changed=False,
        items={'R20': {'state': 'done'}, 'R21': {'state': 'done'}, 'R22': {'state': 'done'}},
        reg=SimpleNamespace(data={}), KNOWLEDGE_RETRY=Tick.KNOWLEDGE_RETRY,
        log=lambda what, **kw: logs.append(kw),
        board=SimpleNamespace(post=lambda *a, **kw: posts.append(kw) or {'id': f'R3{len(posts)}'}))
    Tick._knowledge_cards(fake, knowtrees, plan, kr)
    assert [kw['status'] for kw in logs] == ['landed', 'conflict']
    knowcheck.install(kr)
    skill(knowtrees.ensure(plan, 'R22'), 'bad', 'no front matter\n')
    Tick._knowledge_cards(fake, knowtrees, plan, kr)
    assert logs[-1]['status'] == 'rejected' and logs[-1]['files'][0].startswith('skills/jit/bad/RULE.md: ')
    assert [p['modify'] for p in posts] == [PROMPTS, PROMPTS]
    h = knowtrees.ensure(plan, 'R31')           # the repair card's own knowledge worktree
    monkeypatch.setenv(kn.CARD_HOME_ENV, h)
    assert modifyguard.prompt_refusal(modifyguard._norm(skill(h, 'bad', 'x')), plan, plan) == ''


def test_merge_the_repository_check_refuses_is_undone_and_names_the_problem(tmp_path):
    from brickyard import knowcheck
    plan, kr = _plan(tmp_path)
    knowcheck.install(kr)
    h = knowtrees.ensure(plan, 'R10')
    _write(h, 'bad.md', 'no front matter, left uncommitted\n')     # commit_left skips the check: the merge has it
    res = knowtrees.land(plan, 'R10')
    assert res['status'] == 'rejected', res
    assert res['files'] == ['knowledge/bad.md: no front matter (--- title/anchor ... ---)']
    assert _git('-C', kr, 'status', '--porcelain') == '' and _read(kr, 'bad.md') is None
    assert knowtrees.branches(kr) == ['R10']
    assert 'merge card/R10' in knowtrees.rejected_body(kr, 'R10', res['files'])


def test_without_knowledge_repository_nothing_is_made(tmp_path):
    plan = str(tmp_path / 'fam')
    os.makedirs(plan)
    assert knowtrees.ensure(plan, 'R1') == '' and knowtrees.plan(plan, {'R1': {'state': 'done'}}) == []
    assert kn.card_home(plan, 'R1') == '' and kn.home(plan, 'R1') == plan


OLD = '---\ntitle: A\nevidence: {ev}\nanchor: code:a.py\nkeywords: [{kw}]\nas_of: {as_of}\n---\nfirst {a}\n\n1\n2\n3\n\nlast {b}\n'


def _land_two(tmp_path, texts, migrate=False):
    """Two cards start from the same entry a.md, write texts[1] / texts[2] and land one after the other. migrate:
    main's entries lose their old header lines after both started (the upgrade of R17953)."""
    from brickyard.control import knowstale
    plan, kr = _plan(tmp_path)
    _write(kr, 'a.md', texts[0])
    _git('-C', kr, 'commit', '-q', '-am', 'R1: a')
    for i, t in (('R2', texts[1]), ('R3', texts[2])):
        h = knowtrees.ensure(plan, i)
        _write(h, 'a.md', t)
        _git('-C', h, 'commit', '-q', '-am', f'{i}: a')
    if migrate:
        assert knowstale._move_headers(os.path.join(kr, 'knowledge'), kr, {}, {'stale': {}, 'stamp': {}}, '') == 1
    return plan, kr, [knowtrees.land(plan, i)['status'] for i in ('R2', 'R3')]


def test_two_cards_on_one_entry_and_their_checks_do_not_conflict(tmp_path):
    """R17953 (the conflict of R17255): different paragraphs of one entry, and a check by each card."""
    from brickyard import knowlog
    plan, kr = _plan(tmp_path)
    new = '---\ntitle: A\nanchor: code:a.py\n---\nfirst {}\n\n1\n2\n3\n\nlast {}\n'
    _write(kr, 'a.md', new.format(0, 0))
    _git('-C', kr, 'commit', '-q', '-am', 'R1: a')
    for i, t in (('R2', new.format(2, 0)), ('R3', new.format(0, 3))):
        h = knowtrees.ensure(plan, i)
        _write(h, 'a.md', t)
        _git('-C', h, 'commit', '-q', '-am', f'{i}: a')
        assert knowlog.record(h, f'{i}: checked', [('a.md', f'sha{i}', [])])[0]
    h = knowtrees.ensure(plan, 'R4')            # a card that only checked: no file changed
    assert knowlog.record(h, 'R4: checked', [('a.md', 'shaR4', [])])[0]
    assert [knowtrees.land(plan, i)['status'] for i in ('R2', 'R3', 'R4')] == ['landed'] * 3
    assert _read(kr, 'a.md') == new.format(2, 3)
    got = knowlog.read(kr)['a.md']
    assert got['ids'] == ['R1', 'R2', 'R3'] and got['as_of'] == 'shaR4'


def test_branches_with_old_headers_land_after_main_lost_them(tmp_path):
    """R17953: both cards changed evidence, keywords (next to as_of) and as_of the old way; the check that counts is
    the one a card made, and the header does not come back."""
    from brickyard import knowlog
    o = dict(ev='[R1]', kw='x', as_of='aaa', a=0, b=0)
    texts = [OLD.format(**o), OLD.format(**{**o, 'ev': '[R1, R2]', 'kw': 'x, y', 'as_of': 'bbb', 'a': 2}),
             OLD.format(**{**o, 'ev': '[R1, R3, R30]', 'b': 3})]
    plan, kr, got = _land_two(tmp_path, texts, migrate=True)
    assert got == ['landed', 'landed']
    assert _read(kr, 'a.md') == '---\ntitle: A\nanchor: code:a.py\nkeywords: [x, y]\n---\nfirst 2\n\n1\n2\n3\n\nlast 3\n'
    r = knowlog.read(kr)['a.md']
    assert r['as_of'] == 'bbb' and set(r['ids']) == {'R1', 'R2', 'R3', 'R30'}     # R3 did not check: no 'aaa' again
    assert _git('-C', kr, 'status', '--porcelain') == '' and knowtrees.branches(kr) == []


def test_the_same_sentence_changed_by_two_cards_still_conflicts(tmp_path):
    o = dict(ev='[R1]', kw='x', as_of='aaa', a=0, b=0)
    texts = [OLD.format(**o), OLD.format(**{**o, 'a': 2}), OLD.format(**{**o, 'a': 3})]
    plan, kr, got = _land_two(tmp_path, texts, migrate=True)
    assert got == ['landed', 'conflict']
    assert 'first 2' in _read(kr, 'a.md') and _git('-C', kr, 'status', '--porcelain') == ''
    assert knowtrees.branches(kr) == ['R3']


def test_an_entry_deleted_by_a_card_goes_though_main_lost_its_old_header(tmp_path):
    from brickyard.control import knowstale
    plan, kr = _plan(tmp_path)
    text = OLD.format(ev='[R1]', kw='x', as_of='aaa', a=0, b=0)
    _write(kr, 'a.md', text)
    _git('-C', kr, 'commit', '-q', '-am', 'R1: a')
    for i in ('R2', 'R3'):
        h = knowtrees.ensure(plan, i)
        if i == 'R2':
            _git('-C', h, 'rm', '-q', 'knowledge/a.md')
        else:                                                   # this one only checked it, the old way
            _write(h, 'a.md', text.replace('aaa', 'bbb'))
        _git('-C', h, 'commit', '-q', '-am', f'{i}: a')
    assert knowstale._move_headers(os.path.join(kr, 'knowledge'), kr, {}, {'stale': {}, 'stamp': {}}, '') == 1
    assert [knowtrees.land(plan, i)['status'] for i in ('R2', 'R3')] == ['landed', 'landed']
    assert _read(kr, 'a.md') is None and _git('-C', kr, 'status', '--porcelain') == ''
