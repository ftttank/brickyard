"""Is a commit loaded by a running daemon / console? (board R331)

`ab wait --on restart:<proc> --commit <sha>` waits until the process runs code that contains <sha>. That is
a question about the commit, not about when the wait was posted: the restart often comes first (the daemon
proposes it as soon as the code changes) and the wait after. A process loaded the commit when <sha> is an
ancestor of the HEAD it started from:

  - the HEAD it recorded at start (`head` in _runtime/daemon.json / console.json, written since R331), else
  - the HEAD at its start time, read from the reflog of the checked-out branch of the repo it imports from
    (a ff-only merge into master is a reflog entry with its time).

Every answer is True / False / None (cannot tell: no git, unknown sha, reflog too short); on None the board
falls back to comparing the wait's time with the process start.
"""
import os
import posixpath
import re
import sys

from ..procs import pid_alive, proc_ctime, CTIME_SLACK, same_process  # noqa: F401  (re-exported)

PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # src/brickyard
SHA_RE = re.compile(r'\b[0-9a-f]{7,40}\b')
# R5063 (user answer R5067=A): actionrules/__init__.py reads every RULE.md under actionrules/ once, at import
# (actionrules.RULES), so a process that imported it loaded those files too, and sees one added later only after
# a restart. One entry in `modules` stands for all of them, the ones there now and the ones added later.
RULES_PY = 'actionrules/__init__.py'
RULES_DIR, RULES_NAME = 'actionrules', 'RULE.md'
RULES_ENTRY = f'{RULES_DIR}/**/{RULES_NAME}'


def _rule_md_files(pkg):
    """-> [(relative path, mtime)] of every RULE.md under <pkg>/actionrules/."""
    out = []
    for d, dirs, files in os.walk(os.path.join(pkg, RULES_DIR)):
        dirs[:] = [x for x in dirs if x != '__pycache__']
        if RULES_NAME in files:
            p = os.path.join(d, RULES_NAME)
            try:
                out.append((os.path.relpath(p, pkg).replace(os.sep, '/'), os.path.getmtime(p)))
            except OSError:
                pass
    return out


def _is_rule_md(rel):
    """`rel` (relative to the package, '/'-separated) is a RULE.md under actionrules/."""
    return rel.startswith(RULES_DIR + '/') and rel.endswith('/' + RULES_NAME)


def _git(args, cwd=None):
    from .worktrees import git
    return git(args, cwd=cwd, timeout=20)


def repo_root(start=PKG_DIR, run=None):
    rc, out = (run or _git)(['-C', start, 'rev-parse', '--show-toplevel'])
    return out.strip() if rc == 0 and out.strip() else None


def current_head(start=PKG_DIR, run=None):
    """-> the full sha the code on disk is checked out at (None outside git)."""
    rc, out = (run or _git)(['-C', start, 'rev-parse', 'HEAD'])
    out = out.strip()
    return out if rc == 0 and re.fullmatch(r'[0-9a-f]{40}', out) else None


def dev_repos(family_dir):
    """The family's Code repos (policy worktrees), where a dev sha named in a restart wait is looked up when the
    process runs a run copy (release.py) that does not have it yet."""
    try:
        from ..publish import change_repos
        return [r for r, _b in change_repos(family_dir).values()]
    except Exception:
        return []


def with_dev(rec, family_dir):
    """-> rec plus `dev_repos` for commit_loaded."""
    return dict(rec, dev_repos=dev_repos(family_dir)) if rec else rec


def head_at(t, repo, run=None, limit=500):
    """-> the sha the checked-out branch of `repo` pointed at at time `t` (newest reflog entry not after t)."""
    run = run or _git
    rc, ref = run(['-C', repo, 'symbolic-ref', '-q', 'HEAD'])
    ref = ref.strip() if rc == 0 and ref.strip() else 'HEAD'
    rc, out = run(['-C', repo, 'reflog', 'show', '--date=unix', '--format=%H %gd', '-n', str(limit), ref])
    if rc != 0:
        return None
    for line in out.splitlines():                          # newest first
        m = re.match(r'([0-9a-f]{40}) \S*@\{(\d+)\}', line.strip())
        if m and int(m.group(2)) <= t:
            return m.group(1)
    return None


def started(rec):
    return (rec or {}).get('ctime') or (rec or {}).get('started_t')


# ---------------------------------------------------------------- which code a process loaded (R397)
# Each process records the brickyard .py files it imported (`modules` in daemon.json / console.json, paths
# relative to src/brickyard, '/'-separated) and refreshes the list when it imports more. It is stale only when
# one of those files changed after it started: a merge that touched only ui/ restarts only the console.

def adapters_dir(pkg=PKG_DIR):
    """R4408: the repo's adapters/ folder next to src/<pkg> (the daemon imports its runtime from there, e.g.
    adapters/<vendor>/runtime_<vendor>.py), or None when `pkg` is not laid out as <repo>/src/<pkg>."""
    pkg = os.path.abspath(pkg)
    src = os.path.dirname(pkg)
    if os.path.basename(src) != 'src':
        return None
    d = os.path.join(os.path.dirname(src), 'adapters')
    return d if os.path.isdir(d) else None


def loaded_files(pkg=PKG_DIR, modules=None):
    """-> sorted relative paths of the brickyard .py files imported by this process. R4408: files under the
    repo's adapters/ count too (as '../../adapters/...'): before, a merge that changed only the runtime adapter
    never made the daemon stale and met its `restart:daemon` waits although the old adapter code still ran."""
    roots = [os.path.normcase(os.path.abspath(pkg)) + os.sep]
    ad = adapters_dir(pkg)
    if ad:
        roots.append(os.path.normcase(ad) + os.sep)
    out = set()
    for m in list((sys.modules if modules is None else modules).values()):
        f = getattr(m, '__file__', None)
        if not f or not f.endswith('.py'):
            continue
        f = os.path.abspath(f)
        if os.path.normcase(f).startswith(tuple(roots)):
            out.add(os.path.relpath(f, pkg).replace(os.sep, '/'))
    if RULES_PY in out:
        out.add(RULES_ENTRY)                               # R5063: the RULE.md files it read at import
    return sorted(out)


def changed_files(rec, pkg=PKG_DIR):
    """-> [(relative path, mtime)] of the files the process of `rec` loaded that changed after it started,
    newest first; None when `rec` has no module list (a process from before R397: the caller looks at the
    whole tree instead)."""
    mods = (rec or {}).get('modules')
    start = started(rec)
    if not isinstance(mods, list) or not start:
        return None
    out = []
    for rel in mods:
        if rel == RULES_ENTRY:                             # R5063: any RULE.md changed or added since start
            out.extend((r, m) for r, m in _rule_md_files(pkg) if m > start + 1)
            continue
        try:
            m = os.path.getmtime(os.path.join(pkg, *str(rel).split('/')))
        except OSError:
            continue                                       # deleted: nothing newer to load from it
        if m > start + 1:
            out.append((rel, m))
    return sorted(out, key=lambda x: -x[1])


def refresh_modules(rec, write, pkg=PKG_DIR, modules=None):
    """Add the files imported since the record was written (lazy imports) and rewrite it via `write(rec)`.
    -> True when the list grew. Files loaded late count from the process start, which can only cause one
    extra restart, never a missed one."""
    if rec is None:
        return False
    now = loaded_files(pkg, modules)
    have = set(rec.get('modules') or ())
    if set(now) <= have:
        return False
    rec['modules'] = sorted(have | set(now))
    write(rec)
    return True


def newest_change(pkg=PKG_DIR):
    """-> newest mtime of any brickyard .py file (ui/ and the repo's adapters/ included): when the last merge
    touched the code."""
    best = 0.0
    walks = [os.walk(pkg)] + ([os.walk(adapters_dir(pkg))] if adapters_dir(pkg) else [])
    for d, dirs, files in (x for w in walks for x in w):
        dirs[:] = [x for x in dirs if x != '__pycache__']
        for f in files:
            if f.endswith('.py'):
                try:
                    best = max(best, os.path.getmtime(os.path.join(d, f)))
                except OSError:
                    pass
    for _r, m in _rule_md_files(pkg):                      # R5063: a RULE.md merge is a code change too
        best = max(best, m)
    return best


def commits_since(rec, files, pkg=PKG_DIR, run=None, limit=20):
    """-> ['<sha> <subject>', ...]: the commits after the process's start HEAD that touched `files` (empty when
    git can't tell)."""
    head = (rec or {}).get('head')
    if not head or not files:
        return []
    run = run or _git
    rc, out = run(['-C', pkg, 'log', '--no-merges', f'-n{limit}', '--format=%h %s', f'{head}..HEAD', '--']
                  + [os.path.join(pkg, *f.split('/')) for f in files])
    return [x.strip()[:120] for x in out.splitlines() if x.strip()] if rc == 0 else []


def commit_loaded(commit, rec, repo=None, run=None, pkg=PKG_DIR):
    """-> True when every sha named in `commit` is in the code the process of `rec` started with, False when
    one is not, None when that can't be told.
    R2134: a sha merged after the start still counts when it is on the checked-out HEAD and nothing between the
    start HEAD and it touched a file the process loaded (`modules`): e.g. a commit that changed only ui/static/
    (read from disk on every request) or docs/. That process never goes stale for it, so it is never restarted,
    and the wait would hang forever.
    R11095-4b: "in the code it started with" is by content (worktrees.content_in on the start HEAD), so a sha the
    merge queue's rebase rewrote, or a change redone in another commit, counts without a record of new shas."""
    from .worktrees import content_in
    run = run or _git
    shas = SHA_RE.findall(str(commit or '').lower())
    if not shas or not rec:
        return None
    repo = repo or repo_root(run=run)
    head = rec.get('head')
    if not head and repo and started(rec):
        head = head_at(started(rec), repo, run)
    if not head or not repo:
        return None
    verdict = True
    for sha in shas:
        look = repo
        rc, _ = run(['-C', look, 'merge-base', '--is-ancestor', sha, head])    # the plain case, no merge needed
        if rc not in (0, 1):                               # the run copy lacks `sha`: judge it where it is
            look = _knows_both(sha, head, rec, run)
            if look is None:
                return None                                # no repo knows both (a sha of another project): can't tell
            rc, _ = run(['-C', look, 'merge-base', '--is-ancestor', sha, head])
        if rc != 0 and content_in(look, head, sha, run) is not True \
                and not _untouched_since(sha, rec, repo, run, pkg, look):
            verdict = False
    return verdict


def _knows_both(sha, head, rec, run):
    """R11392: a Code repo of the family that has both `sha` and the start `head`, where a sha the run copy lacks is
    judged (a run copy follows that repo, so its HEADs are there; the card's sha may be a pre-rebase branch commit
    only the Code repo has). Same rule as in the run copy, by content: before (R9157), such a sha was always 'not
    loaded', which hung every wait naming a rebased branch commit once R11209 dropped the old->new sha record.
    None when no Code repo has both."""
    for r in rec.get('dev_repos') or ():
        if all(run(['-C', r, 'cat-file', '-e', f'{s}^{{commit}}'])[0] == 0 for s in (sha, head)):
            return r
    return None


def _untouched_since(sha, rec, repo, run, pkg, look=None):
    """`sha`'s content is on disk (in the checked-out HEAD of `repo`, R11095-4b) and its own change touches none of
    the files in rec['modules'] -> True. `look`: the repo that has `sha` (R11392: a Code repo when the run copy
    `repo` lacks it). Anything unknown -> False."""
    from .worktrees import content_in
    mods = rec.get('modules')
    if not isinstance(mods, list) or not mods:
        return False
    look = look or repo
    disk = current_head(repo, run) if look != repo else 'HEAD'
    if not disk:
        return False
    rc, _ = run(['-C', look, 'merge-base', '--is-ancestor', sha, disk])
    if rc != 0 and content_in(look, disk, sha, run) is not True:
        return False
    rc, out = run(['-C', look, 'diff', '--name-only', sha + '^', sha])
    if rc != 0:
        return False
    prefix = os.path.relpath(os.path.abspath(pkg), os.path.abspath(repo)).replace(os.sep, '/')
    prefix = '' if prefix == '.' else prefix.rstrip('/') + '/'
    loaded = {posixpath.normpath(prefix + str(m)) for m in mods if m != RULES_ENTRY}   # R4408: '../../adapters/..'
    rules = RULES_ENTRY in mods

    def hit(f):
        if f in loaded:
            return True
        # R5063: a RULE.md under actionrules/ (added, changed or deleted) when the process read them at import
        return rules and f.startswith(prefix) and _is_rule_md(f[len(prefix):])
    return not any(hit(f.strip()) for f in out.splitlines() if f.strip())


def running(rec):
    """The recorded process still runs (same pid and creation time)."""
    return bool(rec) and same_process(rec.get('pid'), rec.get('ctime'), rec.get('exe'))   # R1196


def check_now(family_dir, board=None, run=None, alive=running, repo=None):
    """Meet `restart:<proc>` waits whose commit the running daemon / console already loaded (board R331, at
    `ab wait` time: no need to wait for the next tick or another restart). -> {proc: n met}."""
    from ..board import Board
    from ..control.common import paths
    from . import console, selfrestart
    b = board or Board(paths(family_dir)['board'])
    out = {}
    for proc, mod in (('daemon', selfrestart), ('console', console)):
        rec = with_dev(mod.read_record(family_dir), family_dir)   # R8728: dev shas vs a run copy
        if rec and started(rec) and alive(rec):
            n = b.resolve_restarts(proc, started(rec), loaded=lambda c, rec=rec: commit_loaded(c, rec, repo=repo, run=run))
            if n:
                out[proc] = n
    return out


_SYNC_RE = re.compile(r'^Sync with upstream ([0-9a-f]{7,40})\s*$')   # a run copy built as a mirror commit


def wait_repo(family_dir, start=PKG_DIR, run=None):
    """R9163: the repo where the shas named in `restart:*` waits are checked for 'on base / lost' (Tick.wait_commits):
    the family Code repo the running code comes from, i.e. the one that has its HEAD (a run copy cloned from it) or,
    for a mirror-built run copy, the dev sha in its 'Sync with upstream <sha>' message. Before, the daemon on the
    mirror-built run copy looked dev shas up in the run copy, never found them, and released every such waiting card
    back to open as 'commit lost'. Not a run copy and no Code repo has it: the repo it runs from. A mirror-built run
    copy whose dev repo is not found -> None (can't tell: check nothing, release nothing)."""
    run = run or _git
    repo = repo_root(start, run)
    head = repo and current_head(start, run)
    if not head:
        return repo
    rc, subj = run(['-C', start, 'log', '-1', '--format=%s', head])
    m = _SYNC_RE.search(subj.strip()) if rc == 0 else None
    want = m.group(1) if m else head
    for d in dev_repos(family_dir):
        if run(['-C', d, 'cat-file', '-e', f'{want}^{{commit}}'])[0] == 0:
            return d
    return None if m else repo
