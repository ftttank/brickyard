"""R9083-2: a family with a Code repo keeps knowledge/ and skills/ in <repo main checkout>/.brickyard/; a family
without one (or whose repo has no .brickyard/ yet) keeps them in the plan folder."""
import os
import subprocess

from brickyard import actionrules, knowhints, modifyguard
from brickyard import knowledge as kn
from polfile import write_policy

ENTRY = '---\ntitle: "Moved entry"\nevidence: R1\nanchor: "repo:src/a.py"\n---\nbody\n'


def _family(tmp_path, with_home=True):
    fam = tmp_path / 'fam'
    repo = tmp_path / 'repo'
    (fam / 'knowledge').mkdir(parents=True)
    (fam / 'knowledge' / 'old.md').write_text(ENTRY.replace('Moved', 'Old'), encoding='utf-8')
    repo.mkdir()
    write_policy(str(fam), {'worktrees': {'fam': {'repo': str(repo).replace('\\', '/'), 'base': 'master'}}})
    if with_home:
        (repo / '.brickyard' / 'knowledge').mkdir(parents=True)
        (repo / '.brickyard' / 'knowledge' / 'moved.md').write_text(ENTRY, encoding='utf-8')
    return str(fam), str(repo)


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def test_code_repo_with_brickyard_dir_is_the_home(tmp_path):
    fam, repo = _family(tmp_path)
    assert _same(kn.home(fam), os.path.join(repo, '.brickyard'))
    assert _same(kn.knowledge_dir(fam), os.path.join(repo, '.brickyard', 'knowledge'))
    assert [e['name'] for e in knowhints.load(fam)] == ['moved.md']      # list / near / find / brief hints
    assert _same(actionrules.family_skills_dir(fam), os.path.join(repo, '.brickyard', 'skills'))


def test_knowledge_repo_in_the_plan_folder_comes_first(tmp_path):
    """R11095-1: <plan folder>/.brickyard with its own git is the home, before the Code repo's .brickyard."""
    fam, repo = _family(tmp_path)
    kr = os.path.join(fam, '.brickyard')
    os.makedirs(os.path.join(kr, 'knowledge'))
    assert kn.knowledge_repo(fam) == '' and _same(kn.home(fam), os.path.join(repo, '.brickyard'))   # no .git: not it
    subprocess.run(['git', 'init', '-q', '-b', 'main', kr], check=True)
    assert _same(kn.knowledge_repo(fam), kr) and _same(kn.home(fam), kr)
    assert kn.repo_branch(kr) == 'main' and kn.repo_branch(str(tmp_path / 'none')) == 'master'
    from brickyard import planinit
    assert '.brickyard/' in planinit.GITIGNORE


def test_instance_rules_open_the_knowledge_repo(tmp_path):
    """R11254: an instance may Edit knowledge/ and run git (commit, mv, rm) in <plan folder>/.brickyard."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    'adapters', 'claude_code'))
    import runtime_claude as rc
    fam, repo = _family(tmp_path)
    kr = os.path.join(fam, '.brickyard')
    os.makedirs(kr)
    subprocess.run(['git', 'init', '-q', kr], check=True)
    env = {'AB_PLAN_DIR': fam, 'AB_FAMILY_DIR': fam}
    assert [os.path.normcase(h) for h in rc._code_homes(env)] == [os.path.normcase(kn.knowledge_repo(fam))]
    allow, _ = rc.builtin_rules(env)
    k = kn.knowledge_repo(fam)
    assert f'Bash(git -C {k} commit *)' in allow and any(r.startswith('Edit(') and '.brickyard/knowledge' in r
                                                        for r in allow)


def test_without_code_or_brickyard_dir_the_plan_folder_stays(tmp_path):
    fam, repo = _family(tmp_path, with_home=False)
    assert kn.home(fam) == fam and kn.code_home(fam) == ''
    assert _same(kn.knowledge_dir(fam), os.path.join(fam, 'knowledge'))
    other = tmp_path / 'nocode'
    (other / 'knowledge').mkdir(parents=True)
    assert kn.home(str(other)) == str(other)


def test_rules_name_the_home_for_paths_and_git(tmp_path):
    fam, repo = _family(tmp_path)
    h = kn.home(fam)
    rules = kn.write_rules(fam)
    assert f'under {h}/knowledge/' in rules and f'git -C {h} mv' in rules
    assert f'ab plan knowledge commit "{fam}" -m' in rules      # R9083-3: commits go through the base lock
    assert f'{h}/knowledge/' in kn.write_pointer(fam)


def test_modify_guard_keeps_moved_knowledge_open_and_skills_closed(tmp_path):
    fam, repo = _family(tmp_path)
    roots = [os.path.normcase(os.path.abspath(r)) for r in modifyguard.open_roots(None, fam, fam)]
    assert os.path.normcase(os.path.abspath(os.path.join(repo, '.brickyard', 'knowledge'))) in roots
    kept = [os.path.normcase(os.path.abspath(m)) for m in modifyguard.maintained_paths(fam, fam)]
    assert os.path.normcase(os.path.abspath(os.path.join(repo, '.brickyard', 'skills'))) in kept


def test_same_repo_warning_leaves_out_brickyard_dir(tmp_path):
    fam, repo = _family(tmp_path)
    write_policy(fam, {'worktrees': {'fam': {'repo': repo, 'base': 'master'}},
                       'repos': {'fam': os.path.join(repo, '.brickyard'), 'out': os.path.join(repo, 'out')}})
    ws = modifyguard.same_repo_warnings(fam, fam)
    assert [w['what'] for w in ws] == ['repos.out']


def test_knowstale_commits_in_the_home(tmp_path):
    from brickyard.control import knowstale
    fam, repo = _family(tmp_path)
    subprocess.run(['git', 'init', '-q', repo], check=True)
    for k, v in (('user.email', 't@t'), ('user.name', 't')):
        subprocess.run(['git', '-C', repo, 'config', k, v], check=True)
    h = kn.home(fam)
    subprocess.run(['git', '-C', h, 'add', 'knowledge'], check=True)
    assert knowstale._commit(h, ['knowledge/moved.md'], 'add')
    assert knowstale._tracked(h, 'knowledge/moved.md')
