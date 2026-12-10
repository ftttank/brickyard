"""R11095-1: a family's knowledge/ and skills/ are in its knowledge repository, <plan folder>/.brickyard with its own
git; a family without one keeps them in the plan folder. R11095-2: a Code repository never holds knowledge, so its
.brickyard/ (if any) is neither the home nor left open to an unauthorized instance."""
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
    (repo / '.brickyard' / 'knowledge').mkdir(parents=True)       # an old Code-repo copy: never read
    (repo / '.brickyard' / 'knowledge' / 'stray.md').write_text(ENTRY, encoding='utf-8')
    write_policy(str(fam), {'worktrees': {'fam': {'repo': str(repo).replace('\\', '/'), 'base': 'master'}}})
    if with_home:
        kr = fam / '.brickyard'
        (kr / 'knowledge').mkdir(parents=True)
        (kr / 'knowledge' / 'moved.md').write_text(ENTRY, encoding='utf-8')
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(kr)], check=True)
    return str(fam), str(repo)


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def test_knowledge_repo_in_the_plan_folder_is_the_home(tmp_path):
    fam, repo = _family(tmp_path)
    kr = os.path.join(fam, '.brickyard')
    assert _same(kn.knowledge_repo(fam), kr) and _same(kn.home(fam), kr)
    assert _same(kn.knowledge_dir(fam), os.path.join(kr, 'knowledge'))
    assert [e['name'] for e in knowhints.load(fam)] == ['moved.md']      # list / near / find / brief hints
    assert _same(actionrules.family_skills_dir(fam), os.path.join(kr, 'skills'))
    assert kn.repo_branch(kr) == 'main' and kn.repo_branch(str(tmp_path / 'none')) == 'master'
    from brickyard import planinit
    assert '.brickyard/' in planinit.GITIGNORE


def test_without_a_knowledge_repo_the_plan_folder_stays(tmp_path):
    """No <plan folder>/.brickyard git: the plan folder, never the Code repo's .brickyard (R11095-2)."""
    fam, repo = _family(tmp_path, with_home=False)
    os.makedirs(os.path.join(fam, '.brickyard', 'knowledge'))           # no .git: not a knowledge repository
    assert kn.knowledge_repo(fam) == '' and kn.home(fam) == fam
    assert _same(kn.knowledge_dir(fam), os.path.join(fam, 'knowledge'))
    other = tmp_path / 'nocode'
    (other / 'knowledge').mkdir(parents=True)
    assert kn.home(str(other)) == str(other)


def test_instance_rules_open_the_knowledge_repo(tmp_path):
    """R11254: an instance may Edit knowledge/ and run git (commit, mv, rm) in <plan folder>/.brickyard."""
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    'adapters', 'claude_code'))
    import runtime_claude as rc
    fam, repo = _family(tmp_path)
    env = {'AB_PLAN_DIR': fam, 'AB_FAMILY_DIR': fam}
    assert [os.path.normcase(h) for h in rc._knowledge_repos(env)] == [os.path.normcase(kn.knowledge_repo(fam))]
    allow, _ = rc.builtin_rules(env)
    k = kn.knowledge_repo(fam)
    assert f'Bash(git -C {k} commit *)' in allow and any(r.startswith('Edit(') and '.brickyard/knowledge' in r
                                                        for r in allow)
    assert not any(f'git -C {repo.replace(os.sep, "/")}/.brickyard' in r for r in allow)


def test_rules_name_the_home_for_paths_and_git(tmp_path):
    fam, repo = _family(tmp_path)
    h = kn.home(fam)
    rules = kn.write_rules(fam)
    assert f'under {h}/knowledge/' in rules and f'git -C {h} rm' in rules   # R13568: delete, no archive
    assert f'ab plan knowledge commit "{fam}" -m' in rules      # commits go through the knowledge repo's lock
    assert f'{h}/knowledge/' in kn.write_pointer(fam)


def test_modify_guard_closes_the_code_repos_brickyard_dir(tmp_path):
    """R11095-2: the Code repo's .brickyard/ is code like the rest of the repo, not an open knowledge folder."""
    fam, repo = _family(tmp_path)
    roots = [os.path.normcase(os.path.abspath(r)) for r in modifyguard.open_roots(None, fam, fam)]
    assert os.path.normcase(os.path.abspath(os.path.join(repo, '.brickyard', 'knowledge'))) not in roots
    kept = [os.path.normcase(os.path.abspath(m)) for m in modifyguard.maintained_paths(fam, fam)]
    assert os.path.normcase(os.path.abspath(os.path.join(fam, '.brickyard', 'skills'))) in kept


def test_same_repo_warning_counts_a_brickyard_dir_in_the_code_repo(tmp_path):
    fam, repo = _family(tmp_path)
    write_policy(fam, {'worktrees': {'fam': {'repo': repo, 'base': 'master'}},
                       'repos': {'fam': os.path.join(repo, '.brickyard'), 'out': os.path.join(repo, 'out')}})
    ws = modifyguard.same_repo_warnings(fam, fam)
    assert sorted(w['what'] for w in ws) == ['repos.fam', 'repos.out']


def test_knowstale_commits_in_the_home(tmp_path):
    from brickyard.control import knowstale
    fam, repo = _family(tmp_path)
    h = kn.home(fam)
    for k, v in (('user.email', 't@t'), ('user.name', 't')):
        subprocess.run(['git', '-C', h, 'config', k, v], check=True)
    subprocess.run(['git', '-C', h, 'add', 'knowledge'], check=True)
    assert knowstale._commit(h, ['knowledge/moved.md'], 'add')
    assert knowstale._git(['ls-files', '--error-unmatch', '--', 'knowledge/moved.md'], h)[0] == 0


def test_denied_skill_commits_in_the_knowledge_repo(tmp_path):
    """R11627: the plan folder is a git repo of its own that ignores .brickyard/; the commit goes to the home."""
    from brickyard.daemon import deniedskill
    fam, repo = _family(tmp_path)
    subprocess.run(['git', 'init', '-q', '-b', 'master', fam], check=True)
    h = kn.home(fam)
    for d in (fam, h):
        for k, v in (('user.email', 't@t'), ('user.name', 't')):
            subprocess.run(['git', '-C', d, 'config', k, v], check=True)
    assert deniedskill.add(fam, [('(?i)^git rebase', 'para')]) == ['(?i)^git rebase']
    sha, err = deniedskill.commit(fam, 'denied skill: test')
    assert err is None and sha
    out = subprocess.run(['git', '-C', h, 'ls-files', 'skills/jit/denied/RULE.md'], capture_output=True, text=True)
    assert out.stdout.strip() == 'skills/jit/denied/RULE.md'
