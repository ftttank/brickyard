"""Is a commit loaded by a running daemon / console? (board R331)

`ab wait --on restart:<proc> --commit <sha>` waits until the process runs code that contains <sha>. That is
a question about the commit, not about when the wait was posted: the restart often comes first (the daemon
proposes it as soon as the code changes) and the wait after. A process loaded the commit when <sha> is an
ancestor of the HEAD it started from:

  - the HEAD it recorded at start (`head` in _runtime/daemon.json / console.json, written since R331), else
  - the HEAD at its start time, read from the reflog of the checked-out branch of the repo it imports from
    (a ff-only merge into master is a reflog entry with its time).

Every answer is True / False / None (cannot tell: no git, unknown sha, reflog too short). R12137: for a card the
sha asked about is the commit its branch landed as (the merge record's `landed`), see card_loaded; on None the
board keeps the wait and the console lists it as "cannot tell"; only a wait with no commit and no merge record
falls back to comparing the wait's time with the process start. R19678: a commit landed in a repo the process does
not run (another Code repo, e.g. a card that also changed a settings file) is no ancestor of anything it runs: once
landed there, the wait is met by a start after it was posted (other_repo_landed).
"""
import os
import posixpath
import re
import sys

from ..procs import pid_alive, proc_ctime, CTIME_SLACK, same_process  # noqa: F401  (re-exported)

PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # src/brickyard
SHA_RE = re.compile(r'\b[0-9a-f]{7,40}\b')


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
    """The family's Code repos (policy worktrees): where wait_repo finds the repo a run copy (release.py) follows."""
    try:
        from ..publish import change_repos
        return [r for r, _b in change_repos(family_dir).values()]
    except Exception:
        return []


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
# The prompts are none of them (R18242): they are looked up in the prompt pack when used (promptpack.py), so a merge of
# words alone makes no process stale, and a `restart:` wait on it is met at once (_untouched).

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


# R12137 (R12122-2..4): whether a process loaded a card's change is plain git ancestry, never a guess by content.
# The commit asked about is the one the merge queue landed the card as (its merge record's `landed`, R12135),
# else the shas the wait names. Gone: the trial merge of a pre-rebase sha into the start HEAD (it said "not
# loaded" forever once base changed the same lines again: R11190), the look-up of that old sha in other Code repos
# (R11392), and "commit lost -> back to open". A card whose branch was given up is released by its 'dropped'
# merge record (Board.release_dropped_waits); one nothing exact can be said about is listed as unknown.

def _ancestor(sha, heads, repos, run):
    """-> True when `sha` is an ancestor of one of `heads`, False when it is of none, judged in the first of `repos`
    that has both; None when no repo has `sha` and a head (an unknown sha)."""
    seen = False
    for h in heads:
        for r in dict.fromkeys(x for x in repos if x):
            rc, _ = run(['-C', r, 'merge-base', '--is-ancestor', sha, h])
            if rc == 0:
                return True
            if rc == 1:
                seen = True
                break
    return False if seen else None


def _dev_head(repo, head, run):
    """A run copy built as a mirror commit (R9163): 'Sync with upstream <dev sha>' -> the dev sha, else None."""
    rc, subj = run(['-C', repo, 'log', '-1', '--format=%s', head])
    m = _SYNC_RE.search(subj.strip()) if rc == 0 else None
    return m.group(1) if m else None


def _untouched(rec, head, disk, repo, run, pkg):
    """R2134: nothing between the start HEAD and the checked-out `disk` HEAD touched a file the process loaded
    (`modules`): e.g. only ui/static/ (read per request) or docs/ changed. That process never goes stale, so it
    runs the disk HEAD in effect. Anything unknown -> False."""
    mods = rec.get('modules')
    if not isinstance(mods, list) or not mods:
        return False
    rc, out = run(['-C', repo, 'diff', '--name-only', head, disk])
    if rc != 0:
        return False
    prefix = os.path.relpath(os.path.abspath(pkg), os.path.abspath(repo)).replace(os.sep, '/')
    prefix = '' if prefix == '.' else prefix.rstrip('/') + '/'
    loaded = {posixpath.normpath(prefix + str(m)) for m in mods}   # R4408: '../../adapters/..'
    return not any(f.strip() in loaded for f in out.splitlines())


def start_heads(rec, repo, run, pkg=PKG_DIR):
    """-> the commits the process of `rec` runs in effect: the HEAD it started from (recorded, else from the reflog
    at its start), the checked-out HEAD too when nothing between touched a file it loaded (R2134), and for each the
    dev sha a mirror-built run copy names. [] when none is known."""
    head = rec.get('head')
    if not head and repo and started(rec):
        head = head_at(started(rec), repo, run)
    if not head or not repo:
        return []
    heads = [head]
    disk = current_head(repo, run)
    if disk and disk != head and _untouched(rec, head, disk, repo, run, pkg):
        heads.append(disk)
    return heads + [d for d in (_dev_head(repo, h, run) for h in heads) if d]


def commit_loaded(commit, rec, repo=None, run=None, pkg=PKG_DIR, repos=()):
    """-> True when every sha named in `commit` is an ancestor of the code the process of `rec` runs
    (start_heads), False when one is not, None when that can't be told (no sha, no head, a sha no repo has).
    Judged in `repos` (where the shas were made: the card's merge repo, its commit repos), then the process's."""
    run = run or _git
    shas = SHA_RE.findall(str(commit or '').lower())
    if not shas or not rec:
        return None
    repo = repo or repo_root(run=run)
    heads = start_heads(rec, repo, run, pkg)
    if not heads:
        return None
    return _every([_ancestor(s, heads, list(repos) + [repo], run) for s in shas])


def _every(verdicts):
    """-> False when one is False, else None when one can't be told, else True."""
    if any(v is False for v in verdicts):
        return False
    return None if None in verdicts else True


def _holds(repo, obj, run):
    """-> True / False: `repo` has `obj` (`<sha>^{commit}` or `<rev>:<path>`: git exits 128 when it is missing);
    None when git did not answer (worktrees.git gives 1 on a timeout)."""
    rc, _ = run(['-C', repo, 'cat-file', '-e', obj])
    return True if rc == 0 else False if rc == 128 else None


def _not_run(repo, heads, run, pkg):
    """R19678: the process that runs `heads` does not run `repo`: a readable repo with none of those commits and no
    copy of the package (a clone or mirror of the process's own code that lacks its HEAD stays "can't tell")."""
    if not current_head(repo, run):
        return False
    own = f'HEAD:src/{os.path.basename(os.path.abspath(pkg))}/__init__.py'
    return all(_holds(repo, o, run) is False for o in [f'{h}^{{commit}}' for h in heads] + [own])


def restart_target(it):
    """-> (kind, shas): what a card's `restart:*` wait is checked by.
      'landed'   its merge record names the commit base landed it as (R12135): the one sha asked about
      'pending'  its branch has not landed yet (merge record pending / failed): not loaded, unless the shas the wait
                 names are (a commit the wait was pointed at by hand, R12132)
      'dropped'  its branch will never land as recorded: the wait is released (Board.release_dropped_waits)
      'nolanded' merged, but no landed commit on record (an old record, or its content got in another way): the
                 shas the wait names decide when they are loaded, else it can't be told
      'commit'   no merge record (a commit made outside a worktree): the shas the wait names
      None       neither a merge record nor a commit: the board's time rule (posted before the start)"""
    m = it.get('merge') or {}
    shas = SHA_RE.findall(str((it.get('waiting') or {}).get('commit') or '').lower())
    st = m.get('state')
    if m.get('landed') and st == 'merged':
        return 'landed', [str(m['landed']).lower()]
    if st in ('pending', 'failed', 'dropped'):
        return st if st == 'dropped' else 'pending', shas
    if st == 'merged':
        return 'nolanded', shas
    return ('commit', shas) if shas else (None, [])


def card_repos(it):
    """The repos a card's shas were made in: its merge record's, then those of its recorded commits."""
    return [x for x in [(it.get('merge') or {}).get('repo')] + list((it.get('commits') or {}).keys()) if x]


def other_repo_landed(it, rec, repo=None, run=None, pkg=PKG_DIR):
    """R19678: the change of card `it` was made in a repo the process of `rec` does not run (_not_run), so ancestry
    can't answer (commit_loaded: None). -> True: it is landed there (by its merge record; a commit without one: on
    that repo's checked-out branch); False: not on that branch yet; None: no such repo, or a sha none has."""
    run = run or _git
    kind, shas = restart_target(it)
    repo = repo or repo_root(run=run)
    heads = start_heads(rec, repo, run, pkg) if rec else []
    if kind not in ('landed', 'nolanded', 'commit') or not heads:
        return None
    repos = list(dict.fromkeys(card_repos(it)))
    others = [r for r in repos if _not_run(r, heads, run, pkg)]
    if kind == 'nolanded':          # merged by its record: no sha needed
        return True if (it.get('merge') or {}).get('repo') in others else None
    verdicts = []
    for s in shas:
        home = next((r for r in others if _holds(r, f'{s}^{{commit}}', run)), None)
        if home is None:
            verdicts.append(_ancestor(s, heads, repos + [repo], run))
        else:
            verdicts.append(kind == 'landed' or _ancestor(s, ['HEAD'], [home], run))
    return _every(verdicts)


def card_loaded(it, rec, repo=None, run=None, pkg=PKG_DIR):
    """R12137: -> True / False / None (can't tell): the process of `rec` runs the change of card `it` (see
    restart_target). None only for 'nolanded' / 'commit' cards git can't place, and for a card with nothing to
    check (None kind). R19678: landed in a repo the process does not run: True once it started after the wait."""
    kind, shas = restart_target(it)
    if kind is None or not rec:
        return None
    if kind == 'dropped':
        return False
    v = commit_loaded(' '.join(shas), rec, repo=repo, run=run, pkg=pkg, repos=card_repos(it)) if shas else None
    if v is None and kind != 'pending':
        there, start = other_repo_landed(it, rec, repo=repo, run=run, pkg=pkg), started(rec)
        t = (it.get('waiting') or {}).get('t')
        if there is not None:
            return False if not there else start >= t if start and t else None
    if kind in ('landed', 'commit'):
        return v
    if kind == 'pending':
        return v is True
    return True if v is True else None             # 'nolanded'


def running(rec):
    """The recorded process still runs (same pid and creation time)."""
    return bool(rec) and same_process(rec.get('pid'), rec.get('ctime'), rec.get('exe'))   # R1196


def check_now(family_dir, board=None, run=None, alive=running, repo=None):
    """Meet `restart:<proc>` waits whose commit the running daemon / console already loaded (board R331, at
    `ab wait` time: no need to wait for the next tick or another restart). -> {proc: n met}."""
    from . import console, selfrestart
    if board is None:       # R14985: through the board service (the service passes its own Board)
        from .boardport import owner_port
        board = owner_port(family_dir)
    b = board
    out = {}
    for proc, mod in (('daemon', selfrestart), ('console', console)):
        rec = mod.read_record(family_dir)
        recs = [rec]
        if proc == 'daemon' and rec:
            # R14811: and the owner executor, when one runs (headclock.plan_restart_waits)
            from . import ownerexec
            xrec = ownerexec.read_record(family_dir)
            if xrec and ownerexec.running(family_dir):
                recs.append(xrec)
        if all(r and started(r) and alive(r) for r in recs):
            def both(it, recs=recs):
                vs = [card_loaded(it, r, repo=repo, run=run) for r in recs]
                return False if False in vs else (True if all(v is True for v in vs) else None)
            n = b.resolve_restarts(proc, min(started(r) for r in recs), loaded=both)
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
