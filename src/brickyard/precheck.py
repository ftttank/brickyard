"""`ab precheck` (R2222): a few-second check an instance runs in its own worktree before `ab done` / `ab wait`,
so a branch that would fail the merge queue's full suite (about 4 minutes a round) is caught before it is queued.

It runs, in one pytest call:
  1. GUARDS: the tests that scan the whole repo (vendor names in core and ui, no detached-process flag, and R19032-2:
     no text for an instance written in the program, none read at import). These broke
     most merge rounds (merge_failed log, 11-18..11-19: 5 of 8 named failures were test_core_has_no_vendor_names,
     1 test_no_detached_process_anywhere), because a change anywhere can break them;
  2. the test files for what changed against the base (merge-base of HEAD and --base, plus uncommitted and
     untracked files): tests/test_<stem>.py, and every test file that imports the module or names the file;
     a <file>.prompts.md (prompttext.py) is taken as its <file>.py, with tests/test_promptscan.py;
     an actionrules/**/RULE.md also brings the start-brief tests (BRIEF_TESTS, tests/test_briefs_*);
  3. R9754-3: the files of the tests the merge queue last saw fail on this branch (merge_failed());
  4. R13151-2: the commit privacy scan (privacy_scan: the push thread's scan of the commits not pushed yet), run
     directly and every time, also when the tests passed on this state already (a commit message is not content);
The merge queue runs the same selection on the whole train before its full suite (mergequeue.quick).
and before that `node --check` on each changed .js file (skipped with a note when node is not installed).
First of all (R11634) the files the repo makes from its code (`[tool.brickyard.regenerate]` in pyproject.toml)
are made again in the worktree; one that changed fails the precheck at once, left rewritten for the instance to commit.
When the picked test files are at least half of them, only the changed files' own tests run here (pytest_targets):
such a branch waits for one full suite before it is live, the train's, and no second one here (R19224).
The tests run until they are done, no limit on the whole run (R15465-2); a hanging test is stopped by the per-test
limit and fails the run. Exit 1 when anything fails, 2 when the repo or base cannot be read, else 0."""
import os
import re
import shutil
import subprocess
import sys

from .promptscope import RULES_DIR
from .prompttext import EXT, program_rel, texts
from .winproc import quiet_kw

TEXT = texts(__file__)
GUARDS = ('tests/test_board.py::BoardTests::test_core_has_no_vendor_names',
          'tests/test_ui.py::MiscTest::test_ui_has_no_vendor_names',
          'tests/test_console_ux.py::NoWindowTest::test_no_detached_process_anywhere',
          'tests/test_promptscan.py::NotInTheProgram::test_no_text_for_an_instance_is_written_in_the_program',
          'tests/test_promptscan.py::ReadWhenUsed::test_no_text_is_taken_at_import')


def _git(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', stdin=subprocess.DEVNULL, **quiet_kw())
    return p.returncode, p.stdout


def repo_root(path):
    rc, out = _git(path, 'rev-parse', '--show-toplevel')
    return out.strip() if rc == 0 and out.strip() else None


def changed_files(repo, base):
    """Repo-relative posix paths that differ from the merge-base with `base` (committed, uncommitted, untracked),
    existing files only. None when the base cannot be resolved."""
    rc, mb = _git(repo, 'merge-base', 'HEAD', base)
    if rc != 0 or not mb.strip():
        return None
    files = set()
    for args in (('diff', '--name-only', mb.strip()), ('ls-files', '--others', '--exclude-standard')):
        _, out = _git(repo, *args)
        files.update(x.strip() for x in out.splitlines() if x.strip())
    return sorted(f for f in files if os.path.isfile(os.path.join(repo, f)))


def gone_files(repo, base):
    """R19224: the changed paths changed_files() leaves out: deleted or renamed away (or a name git had to quote)."""
    rc, mb = _git(repo, 'merge-base', 'HEAD', base)
    if rc != 0 or not mb.strip():
        return []
    _, out = _git(repo, 'diff', '--name-only', '--no-renames', mb.strip())
    return sorted(f for f in {x.strip() for x in out.splitlines()} if f and not os.path.isfile(os.path.join(repo, f)))


def _test_files(repo):
    """{'tests/<sub>/<f>.py': source} for every .py under tests/, subdirectories too (R13868-6: the merge queue's
    rest after its quick stage is these, so a file left out here never ran there); __pycache__ and dot dirs skipped."""
    d = os.path.join(repo, 'tests')
    out = {}
    for root, dirs, names in os.walk(d):
        dirs[:] = sorted(x for x in dirs if x != '__pycache__' and not x.startswith('.'))
        rel = os.path.relpath(root, repo).replace(os.sep, '/')
        for f in sorted(names):
            if f.endswith('.py'):
                with open(os.path.join(root, f), encoding='utf-8', errors='replace') as fh:
                    out[rel + '/' + f] = fh.read()
    return out


def _module_patterns(rel):
    """src/brickyard/daemon/core.py -> regexes that find an import of brickyard.daemon.core in a test file."""
    parts = rel[len('src/'):-len('.py')].split('/')
    if parts[-1] == '__init__':
        parts = parts[:-1]
    if not parts:
        return []
    dotted, parent, stem = '.'.join(parts), '.'.join(parts[:-1]), parts[-1]
    pats = [r'\b' + re.escape(dotted) + r'\b']
    if parent:
        pats.append(r'from\s+' + re.escape(parent) + r'\s+import\s+[^\n]*\b' + re.escape(stem) + r'\b')
    return [re.compile(p) for p in pats]


SPLIT_FACADES = ('src/brickyard/ui/views.py',     # R3058: split into views_*.py, re-exported by views.py
                 'src/brickyard/daemon/core.py')  # R11632: Tick's steps split into core_*.py mixins

BRIEF_TESTS = ('tests/test_briefs.py', 'tests/test_action_rules.py', 'tests/test_handoff.py')


def _brief_tests(tests):
    """R2551: the tests that check the composed start brief sentence by sentence. A RULE.md does not name them, so the
    name-based mapping missed them and a skill edit passed here but failed the merge queue (R2429)."""
    return {t for t in tests if t in BRIEF_TESTS}


def tests_for(rel, tests):
    """The test files (repo-relative) that cover the changed file `rel`."""
    name = rel.rsplit('/', 1)[-1]
    if rel.startswith(RULES_DIR + '/') and name == 'RULE.md':
        return {t for t, src in tests.items() if name in src} | _brief_tests(tests)
    if name.endswith(EXT):      # R17242: the words of a program file: what covers that file, and the checks of the form
        return tests_for(program_rel(rel) + '.py', tests) | {t for t in tests if t == 'tests/test_promptscan.py'}
    if rel.startswith('tests/'):
        if name.startswith('test_') and rel in tests:
            return {rel}
        stem = name[:-3] if name.endswith('.py') else name     # a helper (fake_*.py): the tests that use it
        return {t for t, src in tests.items() if t != rel and re.search(r'\b' + re.escape(stem) + r'\b', src)}
    hit = set()
    if rel.endswith('.py'):
        own = f'tests/test_{name[:-3]}.py'
        if own in tests:
            hit.add(own)
        if rel.startswith('src/'):
            pats = _module_patterns(rel)
            hit |= {t for t, src in tests.items() if any(p.search(src) for p in pats)}
        for facade in SPLIT_FACADES:   # R3058: tests import the facade, not the <stem>_*.py parts it re-exports
            if rel != facade and rel.startswith(facade[:-len('.py')] + '_'):
                hit |= tests_for(facade, tests)
    else:
        hit |= {t for t, src in tests.items() if name in src}
        if not hit and '/ui/' in rel:   # R3058: test_ui.py was split into test_ui_*.py by console area
            hit |= {t for t in tests if re.fullmatch(r'tests/test_ui(_\w+)?\.py', t)}
    return hit


def own_tests(rel, tests):
    """R19224: the few test files that are the changed file's own: itself, tests/test_<stem>.py, else its package's
    (daemon/core_x.py: tests/test_daemon.py). What still runs when tests_for picks half the suite."""
    name = rel.rsplit('/', 1)[-1]
    if name == 'RULE.md' and rel.startswith(RULES_DIR + '/'):
        return _brief_tests(tests)
    if name.endswith(EXT):
        return own_tests(program_rel(rel) + '.py', tests) | {t for t in tests if t == 'tests/test_promptscan.py'}
    if rel.startswith('tests/'):
        return {rel} & set(tests) if name.startswith('test_') else set()
    if not name.endswith('.py'):
        return tests_for(rel, tests)
    for stem in (name[:-3], rel.split('/')[-2] if '/' in rel else ''):
        if f'tests/test_{stem}.py' in tests:
            return {f'tests/test_{stem}.py'}
    return set()


def node_check(repo, js_files):
    """-> (problems, note). Each problem is (path, output)."""
    if not js_files:
        return [], ''
    node = shutil.which('node')
    if not node:
        return [], TEXT('node.missing', files=', '.join(js_files))
    bad = []
    for f in js_files:
        p = subprocess.run([node, '--check', os.path.join(repo, f)], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', stdin=subprocess.DEVNULL, **quiet_kw())
        if p.returncode != 0:
            bad.append((f, (p.stderr or p.stdout).strip()))
    return bad, ''


def plan(repo, base):
    """-> dict(files, js, tests, guards, failed, test_files: all of them) or None when the base cannot be resolved.
    R19224: also `gone` (gone_files), `untested` (changed files no test covers) and `own` (own_tests). `failed` (R9754-3): the
    test files of the tests the merge queue last saw fail on this worktree's branch (merge_failed()), so the
    instance fixing a `[merge] … 全量测试没过` card is checked on exactly those, not the full suite."""
    files = changed_files(repo, base)
    if files is None:
        return None
    tests = _test_files(repo)
    picked, own, untested = set(), set(), []
    for f in files:
        hit = tests_for(f, tests)
        picked |= hit
        own |= own_tests(f, tests)
        untested += [] if hit else [f]
    failed = sorted({n.split('::', 1)[0] for n in merge_failed(repo)} & set(tests) - picked)
    picked |= set(failed)
    guards = [g for g in GUARDS if g.split('::', 1)[0] in tests and g.split('::', 1)[0] not in picked]
    return {'files': files, 'js': [f for f in files if f.endswith('.js')], 'tests': sorted(picked),
            'guards': guards, 'failed': failed, 'test_files': sorted(tests), 'own': sorted(own),
            'gone': gone_files(repo, base), 'untested': untested}


MERGE_FAILED_FILE = 'ab-merge-failed.json'


def _merge_failed_file(repo):
    f = _ok_file(repo)
    return os.path.join(os.path.dirname(f), MERGE_FAILED_FILE) if f else None


def merge_failed(repo):
    """R9754-3 -> the test ids (pytest node ids) the merge queue last saw fail on this worktree's branch, [] when
    none. Kept in the worktree's own git dir (record_merge_failed), so the instance that takes the `[merge]` card
    over in the same worktree, and the next train, see them."""
    import json
    f = _merge_failed_file(repo)
    try:
        with open(f, encoding='utf-8') as fh:
            rec = json.load(fh)
    except (OSError, TypeError, ValueError):
        return []
    names = rec.get('names') if isinstance(rec, dict) else None
    return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []


def record_merge_failed(repo, names):
    """R9754-3: the merge queue handed the branch back for these failed tests (node ids). Replaces the last record."""
    import json
    f = _merge_failed_file(repo)
    if not f or not names:
        return False
    try:
        with open(f + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump({'names': sorted(set(names))}, fh)
        os.replace(f + '.tmp', f)
    except OSError:
        return False
    return True


def run_pytest(repo, targets):
    """R15465-2: no limit on the whole run, it runs until the selected tests are done: a cut-off run said nothing about
    the tests it never reached (R8424 let it through). A hanging test is stopped and named by the per-test limit
    (run_tests' brickyard.testlimit, R15510), which ends the run as a failure."""
    from .daemon.mergequeue import default_test_cmd, run_tests
    return run_tests(default_test_cmd() + list(targets), repo, timeout=None)


def pytest_targets(pl):
    """-> (targets, narrowed). The guards and the picked test files. R19224 (in place of R15465-2, which ran every test
    file here): when the picked files are at least mergequeue.QUICK_SHARE of all test files (a change to board.py), only
    narrow_targets. The train runs the full suite on what it lands, before it is live; run here too, it was the second
    one as soon as base had moved or the card landed in a plan's branch first."""
    from .daemon.mergequeue import QUICK_SHARE
    if pl['tests'] and len(pl['tests']) >= QUICK_SHARE * len(pl['test_files']):
        return narrow_targets(pl), True
    return pl['guards'] + pl['tests'], False


def narrow_targets(pl, more=()):
    """R19224: the guards, the changed files' own tests and the tests that last failed in the queue (`more`: those of
    the other branches of a train)."""
    files = set(pl['own']) | set(pl['failed']) | set(more)
    every = set(pl['test_files'])
    return ([g for g in GUARDS if g.split('::', 1)[0] in every and g.split('::', 1)[0] not in files]
            + sorted(files & every))


def _read_text(p):
    try:
        with open(p, encoding='utf-8', errors='replace') as fh:   # universal newlines: a CRLF checkout is the same
            return fh.read()
    except OSError:
        return None


def regenerate_stale(repo):
    """R11634: make every file `[tool.brickyard.regenerate]` declares (the brief baseline, docs/daemon.md's
    settings table) again from this worktree's code, with the merge queue's own code (mergequeue.regen_file).
    -> (changed, notes): the files that came out different, left rewritten in the worktree for the instance to
    commit; notes on a generator that could not write its file (the old file is put back, nothing refused: the
    tests that compare against it still run)."""
    from .daemon import mergequeue as mq
    keep = mq.regen_keep(repo)
    changed, notes = [], []
    for f, cmd in sorted(mq.regen_config(repo).items()):
        p = os.path.join(repo, f)
        try:
            with open(p, 'rb') as fh:
                raw = fh.read()
        except OSError:
            raw = None
        why = mq.regen_file(repo, f, cmd, f in keep)
        if why:
            notes.append(TEXT('regenerate.failed', why=why.splitlines()[0][:300]))
            if raw is not None:
                with open(p, 'wb') as fh:
                    fh.write(raw)
            continue
        if _read_text(p) != (None if raw is None else raw.decode('utf-8', 'replace').replace('\r\n', '\n')):
            changed.append(f)
        elif raw is not None:
            with open(p, 'wb') as fh:        # the same text: keep the file's own bytes (line endings)
                fh.write(raw)
    return changed, notes


def fingerprint(repo):
    """The content of the working tree (tracked + untracked, not ignored) as a git tree id: a precheck or a pytest
    run that passed on the same fingerprint need not run again (R240, R9588). R10301: by content, not by commit
    (it was HEAD + status + diff), so tests run before `git commit` still count after it. Built in a copy of the
    worktree's index (its stat cache spares hashing every file again) under GIT_INDEX_FILE, so the real index is
    not touched. None when it cannot be computed (then nothing is skipped)."""
    import shutil as _sh
    rc, gd = _git(repo, 'rev-parse', '--absolute-git-dir')
    gd = gd.strip()
    if rc != 0 or not gd:
        return None
    tmp = os.path.join(gd, f'ab-fp-index-{os.getpid()}')
    env = dict(os.environ, GIT_INDEX_FILE=tmp)
    try:
        if os.path.isfile(os.path.join(gd, 'index')):
            # R11113: copy2 keeps the index's mtime; with copyfile the copy is newer than a file edited in the same
            # second as the last index write, so git trusts the stale stat cache (racy git) and misses the edit
            _sh.copy2(os.path.join(gd, 'index'), tmp)
        kw = dict(capture_output=True, text=True, encoding='utf-8', errors='replace', stdin=subprocess.DEVNULL,
                  env=env, **quiet_kw())
        if subprocess.run(['git', '-C', repo, 'add', '-A'], **kw).returncode != 0:
            return None
        p = subprocess.run(['git', '-C', repo, 'write-tree'], **kw)
        return (p.stdout.strip() or None) if p.returncode == 0 else None
    except OSError:
        return None
    finally:
        for f in (tmp, tmp + '.lock'):
            try:
                os.remove(f)
            except OSError:
                pass


def _ok_file(repo):
    rc, gd = _git(repo, 'rev-parse', '--absolute-git-dir')
    return os.path.join(gd.strip(), 'ab-precheck-ok') if rc == 0 and gd.strip() else None


def passed_already(repo):
    fp, f = fingerprint(repo), _ok_file(repo)
    if not fp or not f:
        return False
    try:
        with open(f, encoding='utf-8') as fh:
            return fh.read().strip() == fp
    except OSError:
        return False


def _record_ok(repo):
    fp, f = fingerprint(repo), _ok_file(repo)
    if fp and f:
        try:
            with open(f, 'w', encoding='utf-8') as fh:
                fh.write(fp)
        except OSError:
            pass


RUNS_DIR = 'ab-pytest-ok'
RUNS_KEEP = 200


def _runs_file(repo, fp):
    """R19224: the record of content `fp`, in the git dir all worktrees of the repo share: a plan's branch is tested in
    a worktree made for its train, and its content is often exactly what its last card's train just tested."""
    rc, gd = _git(repo, 'rev-parse', '--git-common-dir')
    return os.path.join(repo, gd.strip(), RUNS_DIR, fp + '.json') if fp and rc == 0 and gd.strip() else None


def _prune_runs(d):
    old = sorted((os.path.join(d, f) for f in os.listdir(d)), key=os.path.getmtime)[:-RUNS_KEEP]
    for f in old:
        os.remove(f)


def _read_runs(repo, fp):
    import json
    f = _runs_file(repo, fp)
    try:
        with open(f, encoding='utf-8') as fh:
            rec = json.load(fh)
        return rec if isinstance(rec, dict) else {}
    except (OSError, TypeError, ValueError):
        return {}


def record_run(repo, fp_start, files, nodes):
    """R9588: tests/conftest.py calls this at the end of a pytest session in this worktree that passed with
    nothing filtered out (-k/-m/--lf/--deselect): `files` are the test files that ran whole, `nodes` the test ids
    that ran (both repo-relative, '/'). Kept only when the state did not change during the run (`fp_start` is the
    fingerprint at the start); runs on the same state add up, a new state starts over."""
    import json
    fp = fingerprint(repo)
    f = _runs_file(repo, fp)
    if not fp or fp != fp_start or not f:
        return False
    rec = _read_runs(repo, fp)
    if rec.get('fingerprint') != fp:
        rec = {'fingerprint': fp, 'files': [], 'nodes': []}
    rec['files'] = sorted(set(rec.get('files') or []) | set(files))
    rec['nodes'] = sorted(set(rec.get('nodes') or []) | set(nodes))
    try:
        os.makedirs(os.path.dirname(f), exist_ok=True)
        tmp = f'{f}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(rec, fh)
        os.replace(tmp, f)
    except OSError:
        return False
    try:
        _prune_runs(os.path.dirname(f))
    except OSError:         # another run removed one meanwhile
        pass
    return True


def covered_already(repo, targets):
    """R9588: True when every pytest target (a test file, or a test id like the GUARDS) already passed in a pytest
    run on exactly this state (fingerprint) of the worktree, so `ab done` need not run it again."""
    fp = fingerprint(repo)
    rec = _read_runs(repo, fp)
    if not targets or not fp or rec.get('fingerprint') != fp:
        return False
    files, nodes = set(rec.get('files') or []), set(rec.get('nodes') or [])
    # a helper the plan lists as a target (tests/conftest.py, tests/polfile.py) holds no tests: nothing to cover
    return all(t.split('::', 1)[0] in files or t in nodes or not t.rsplit('/', 1)[-1].startswith('test_')
               for t in targets)


def passed_on_this_state(repo):
    """R13200: -> (files, nodes) that passed in pytest runs on exactly this state (fingerprint), in any worktree of
    the repo (record_run), (set(), set()) when the record is of another state or there is none. The merge queue skips them."""
    fp = fingerprint(repo)
    rec = _read_runs(repo, fp)
    if not fp or rec.get('fingerprint') != fp:
        return set(), set()
    return set(rec.get('files') or []), set(rec.get('nodes') or [])


def check(repo, base, list_only=False, env=None):
    """-> (exit code, output lines). 2 when the base cannot be resolved; records a pass (see fingerprint). `env`:
    gate's, so the privacy scan finds the same plan folder gate was given (R13232), else os.environ."""
    pl = plan(repo, base)
    if pl is None:
        return 2, [TEXT('check.no-base', base=base, repo=repo)]
    targets, whole = pytest_targets(pl)
    out = [TEXT('check.head', repo=repo, base=base, n=len(pl["files"])),
           TEXT('check.guards', names=', '.join(g.rsplit('::', 1)[-1] for g in pl['guards']) or '-'),
           TEXT('check.privacy-plan', base=base),
           TEXT('check.tests', tests=' '.join(pl['tests']) or '-'),
           *([TEXT('check.whole', picked=len(pl["tests"]), all=len(pl["test_files"]))] if whole else []),
           TEXT('check.failed-last', tests=' '.join(pl['failed']) or '-'),
           TEXT('check.node', files=' '.join(pl['js']) or '-')]
    from .daemon.mergequeue import regen_config
    regen = sorted(regen_config(repo))
    out.append(TEXT('check.regenerate', files=' '.join(regen) or '-'))
    if list_only:
        return 0, out
    if regen:
        stale, notes = regenerate_stale(repo)
        out += notes
        if stale:
            # R11634: found here, not after the merge queue's full suite (R10878, R10879); the instance commits
            return 1, out + [TEXT('check.stale', f=f) for f in stale] + [TEXT('check.result-failed')]
    failed = False
    bad, note = node_check(repo, pl['js'])
    if note:
        out.append(note)
    for f, o in bad:
        failed = True
        out.append(TEXT('check.node-failed', f=f, out=o))
    hits, note = privacy_scan(repo, base, env)
    out.append(TEXT('check.privacy', result=note or 'FAILED'))
    if hits:
        failed = True
        out += [TEXT('privacy.hit', h=h) for h in hits] + [TEXT('privacy.fix')]
    if targets and covered_already(repo, targets):
        # R9588: the instance just ran these tests on this exact HEAD + uncommitted state and they passed
        # (tests/conftest.py recorded it); running them again only made `ab done` take minutes.
        out.append(TEXT('check.covered'))
    elif targets:
        rc, o = run_pytest(repo, targets)
        lines = o.rstrip().splitlines()
        named = [x for x in lines if x.startswith(('FAILED', 'ERROR'))]
        out += lines if rc != 0 else named + lines[-1:]
        failed = failed or rc != 0
    out.append(TEXT('check.result-failed') if failed else TEXT('check.result-ok'))
    if not failed:
        _record_ok(repo)
    return (1 if failed else 0), out


def privacy_scan(repo, base, env=None):
    """R13151-2: the push thread's privacy scan (mergequeue.unpushed_scan, the same one tests/test_commit_privacy.py
    runs in the merge queue's suite) over this worktree's commits the remote branch does not have, so a forbidden
    word is refused at `ab done` (seconds), not after a full-suite round (R13113). Run directly, never through the
    pass record: the fingerprint is the tree's content, and a commit message is not in it. -> (hits, note); note is
    '' when there are hits, else 'ok' or why nothing was scanned (no plan folder, no remote branch)."""
    env = os.environ if env is None else env
    plan_dir = env.get('AB_FAMILY_DIR') or env.get('BRICKYARD_GUARD_DIR')
    if not plan_dir or not os.path.isdir(plan_dir):
        return [], TEXT('privacy.no-plan')
    from .daemon import mergequeue, worktrees
    try:
        hits, err, skip = mergequeue.unpushed_scan(worktrees.git, repo, plan_dir, base)
    except Exception as e:   # noqa: BLE001 - a scan that cannot run leaves it to the merge queue's suite
        return [], TEXT('privacy.broken', e=e)
    if skip:
        return [], TEXT('privacy.skipped', why=skip)
    if err:
        return [], TEXT('privacy.broken', e=err)
    return list(hits), '' if hits else 'ok'


def gate(env=None):
    """R240: the precheck `ab done` (and `ab wait` on restart:/merges:) runs by itself. -> None when it passes or
    does not apply (no AB_WORKTREE, nothing changed against the base, already passed on this state, or inside a
    pytest run, where it would recurse into the suite), else the refusal text with the failing lines."""
    env = os.environ if env is None else env
    wt = env.get('AB_WORKTREE')
    if not wt or env.get('PYTEST_CURRENT_TEST'):
        return None
    repo = repo_root(wt)
    if not repo:
        return None
    base = env.get('AB_WORKTREE_BASE') or 'master'
    if not changed_files(repo, base):
        return None
    if passed_already(repo):
        # R13151-2: a pass on this content does not cover a commit made or reworded after it
        hits, _ = privacy_scan(repo, base, env)
        if not hits:
            return None
        return TEXT('gate.privacy', repo=repo, hits='\n'.join(TEXT('privacy.hit', h=h) for h in hits[:40]),
                    fix=TEXT('privacy.fix'))
    rc, lines = check(repo, base, env=env)
    if rc != 1:
        return None   # 2: the base cannot be read; the merge queue will say more than a refusal here could
    bad = [x for x in lines if 'FAILED' in x or x.startswith('ERROR')] or lines[-12:]
    return TEXT('gate.failed', repo=repo, lines='\n'.join(bad[:40]))


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog='ab precheck', description=__doc__.split('\n\n')[0])
    p.add_argument('--repo', help=TEXT('help.repo'))
    p.add_argument('--base', help=TEXT('help.base'))
    p.add_argument('--list', action='store_true', help=TEXT('help.list'))
    a = p.parse_args(argv)
    repo = repo_root(a.repo or os.environ.get('AB_WORKTREE') or os.getcwd())
    if not repo:
        print(TEXT('no-repo'), file=sys.stderr)
        return 2
    base = a.base or os.environ.get('AB_WORKTREE_BASE') or 'master'
    rc, lines = check(repo, base, list_only=a.list)
    print('\n'.join(lines), file=sys.stderr if rc == 2 else sys.stdout)
    return rc


if __name__ == '__main__':
    sys.exit(main())
