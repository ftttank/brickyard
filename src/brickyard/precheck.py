"""`ab precheck` (R2222): a few-second check an instance runs in its own worktree before `ab done` / `ab wait`,
so a branch that would fail the merge queue's full suite (about 4 minutes a round) is caught before it is queued.

It runs, in one pytest call:
  1. GUARDS: the tests that scan the whole repo (vendor names in core and ui, no detached-process flag). These broke
     most merge rounds (merge_failed log, 11-18..11-19: 5 of 8 named failures were test_core_has_no_vendor_names,
     1 test_no_detached_process_anywhere), because a change anywhere can break them;
  2. the test files for what changed against the base (merge-base of HEAD and --base, plus uncommitted and
     untracked files): tests/test_<stem>.py, and every test file that imports the module or names the file;
     an actionrules/**/RULE.md also brings the start-brief tests (BRIEF_TESTS, tests/test_briefs_*);
and before that `node --check` on each changed .js file (skipped with a note when node is not installed).
Exit 1 when anything fails, 2 when the repo or base cannot be read, else 0 (also when the tests did not finish within
the time limit and showed no failure so far, R8424: not recorded as a pass; the merge queue's full suite decides)."""
import os
import re
import shutil
import subprocess
import sys

from .winproc import quiet_kw

GUARDS = ('tests/test_board.py::BoardTests::test_core_has_no_vendor_names',
          'tests/test_ui.py::MiscTest::test_ui_has_no_vendor_names',
          'tests/test_console_ux.py::NoWindowTest::test_no_detached_process_anywhere')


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


def _test_files(repo):
    d = os.path.join(repo, 'tests')
    if not os.path.isdir(d):
        return {}
    out = {}
    for f in sorted(os.listdir(d)):
        if f.endswith('.py'):
            with open(os.path.join(d, f), encoding='utf-8', errors='replace') as fh:
                out['tests/' + f] = fh.read()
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


SPLIT_FACADES = ('src/brickyard/ui/views.py',)   # R3058: split into views_*.py, re-exported by views.py

BRIEF_TESTS = ('tests/test_brief_baseline.py', 'tests/test_action_rules.py', 'tests/test_handoff.py')


def _brief_tests(tests):
    """R2551: the tests that check the composed start brief sentence by sentence. A RULE.md does not name them, so the
    name-based mapping missed them and a skill edit passed here but failed the merge queue (R2429)."""
    return {t for t in tests if t in BRIEF_TESTS or re.fullmatch(r'tests/test_briefs_\w+\.py', t)}


def tests_for(rel, tests):
    """The test files (repo-relative) that cover the changed file `rel`."""
    name = rel.rsplit('/', 1)[-1]
    if rel.startswith('src/brickyard/actionrules/') and name == 'RULE.md':
        return {t for t, src in tests.items() if name in src} | _brief_tests(tests)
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


def node_check(repo, js_files):
    """-> (problems, note). Each problem is (path, output)."""
    if not js_files:
        return [], ''
    node = shutil.which('node')
    if not node:
        return [], 'node not installed: skipped node --check for ' + ', '.join(js_files)
    bad = []
    for f in js_files:
        p = subprocess.run([node, '--check', os.path.join(repo, f)], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', stdin=subprocess.DEVNULL, **quiet_kw())
        if p.returncode != 0:
            bad.append((f, (p.stderr or p.stdout).strip()))
    return bad, ''


def plan(repo, base):
    """-> dict(files, js, tests, guards) or None when the base cannot be resolved."""
    files = changed_files(repo, base)
    if files is None:
        return None
    tests = _test_files(repo)
    picked = set()
    for f in files:
        picked |= tests_for(f, tests)
    guards = [g for g in GUARDS if g.split('::', 1)[0] in tests and g.split('::', 1)[0] not in picked]
    return {'files': files, 'js': [f for f in files if f.endswith('.js')], 'tests': sorted(picked),
            'guards': guards}


def run_pytest(repo, targets, timeout=600):
    from .daemon.mergequeue import default_test_cmd, run_tests
    return run_tests(default_test_cmd() + list(targets), repo, timeout=timeout)


def fingerprint(repo):
    """HEAD plus the uncommitted state: a precheck that passed on the same fingerprint need not run again (R240:
    `ab done` runs it, and an instance that already ran it by hand pays only once)."""
    import hashlib
    rc, head = _git(repo, 'rev-parse', 'HEAD')
    if rc != 0:
        return None
    _, st = _git(repo, 'status', '--porcelain', '--untracked-files=all')
    _, diff = _git(repo, 'diff', 'HEAD')
    return hashlib.sha1((head + st + diff).encode('utf-8', 'replace')).hexdigest()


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


def check(repo, base, list_only=False):
    """-> (exit code, output lines). 2 when the base cannot be resolved; records a pass (see fingerprint)."""
    pl = plan(repo, base)
    if pl is None:
        return 2, [f'ab precheck: cannot find the merge-base of HEAD and {base} in {repo} (pass --base)']
    targets = pl['guards'] + pl['tests']
    out = [f'precheck {repo} against {base}: {len(pl["files"])} changed file(s)',
           '  guards: ' + (', '.join(g.rsplit('::', 1)[-1] for g in pl['guards']) or '-'),
           '  tests:  ' + (' '.join(pl['tests']) or '-'),
           '  node --check: ' + (' '.join(pl['js']) or '-')]
    if list_only:
        return 0, out
    failed = False
    bad, note = node_check(repo, pl['js'])
    if note:
        out.append(note)
    for f, o in bad:
        failed = True
        out.append(f'node --check FAILED {f}\n{o}')
    unfinished = False
    if targets:
        rc, o = run_pytest(repo, targets)
        lines = o.rstrip().splitlines()
        named = [x for x in lines if x.startswith(('FAILED', 'ERROR'))]
        if rc == TIMED_OUT and not named and not any(_progress_failed(x) for x in lines):
            # R8424: the limit only bounds how long `ab done` waits. A big change (board.py, daemon/core.py) picks
            # 50+ test files, more than the limit on a slow machine, and not finishing is not a failure: the merge
            # queue runs the full suite before it lands anything. Not recorded as a pass either.
            unfinished = True
            out += lines[-3:] + ['precheck: not finished in time and no failure seen so far; '
                                 'the merge queue runs the full suite before it merges']
        else:
            out += lines if rc != 0 else named + lines[-1:]
            failed = failed or rc != 0
    if not unfinished:
        out.append('precheck: FAILED' if failed else 'precheck: ok')
    if not failed and not unfinished:
        _record_ok(repo)
    return (1 if failed else 0), out


TIMED_OUT = 124   # mergequeue.run_tests' return code when the run hit its timeout

_PROGRESS = re.compile(r'^[.sxXFE]+(\s+\[\s*\d+%\])?$')


def _progress_failed(line):
    """A pytest -q progress line ('..F.s  [ 40%]') with a failure or error in it: on a timeout the FAILED lines of
    the summary never print, only these."""
    s = line.strip()
    return bool(_PROGRESS.match(s)) and ('F' in s.split('[')[0] or 'E' in s.split('[')[0])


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
    if not changed_files(repo, base) or passed_already(repo):
        return None
    rc, lines = check(repo, base)
    if rc != 1:
        return None   # 2: the base cannot be read; the merge queue will say more than a refusal here could
    bad = [x for x in lines if 'FAILED' in x or x.startswith('ERROR')] or lines[-12:]
    return ('not done: precheck failed in ' + repo + ' (R2222/R240: `ab done` runs it for you; fix these, commit, '
            'and run `ab done` again):\n' + '\n'.join(bad[:40]))


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog='ab precheck', description=__doc__.split('\n\n')[0])
    p.add_argument('--repo', help='the worktree to check (default: $AB_WORKTREE, else the repo around the cwd)')
    p.add_argument('--base', help='the branch it merges into (default: $AB_WORKTREE_BASE, else master)')
    p.add_argument('--list', action='store_true', help='only print what it would run')
    a = p.parse_args(argv)
    repo = repo_root(a.repo or os.environ.get('AB_WORKTREE') or os.getcwd())
    if not repo:
        print('ab precheck: not in a git repo (pass --repo <worktree>)', file=sys.stderr)
        return 2
    base = a.base or os.environ.get('AB_WORKTREE_BASE') or 'master'
    rc, lines = check(repo, base, list_only=a.list)
    print('\n'.join(lines), file=sys.stderr if rc == 2 else sys.stdout)
    return rc


if __name__ == '__main__':
    sys.exit(main())
