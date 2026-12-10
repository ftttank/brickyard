"""Per-task git bookkeeping for `ab claim` / `ab done`, so a Rewind does not depend on commit discipline (board R188).

  claim : records each tracked repo's HEAD on the claim event (`git_base`: {repo: sha}).
  done  : commits what is still uncommitted in those repos as `<id>: (auto) …`, then records the task's commits
          (`commits`: {repo: [[sha, subject], …]}) on the done event. A Rewind reverts exactly that list.

Tracked repos: the repos around the paths in $AB_REPOS (os.pathsep-separated; the daemon sets it from policy
`repos[<workload>]`). Nothing else: not the working dir's repo, so tests or a person running `ab` from a checkout
never get auto-commits. $AB_GIT=0 turns all of this off. Git failures never fail a claim or done:
they are recorded as `git_error`.

The range base..HEAD can hold other instances' commits when two instances share one checkout. Commits whose subject
names a different task id are left out (`R123:`-style ids, see ID_RE); give parallel instances their own worktrees.
"""
import os
import re
import subprocess

from .winproc import quiet_kw

ID_RE = re.compile(r'\b([RI]\d+)\b')
MAX_COMMITS = 200


def enabled():
    return os.environ.get('AB_GIT', '1').strip().lower() not in ('0', 'false', 'no', 'off')


def _git(repo, *args, check=True):
    p = subprocess.run(['git', '-C', repo] + list(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', timeout=60, **quiet_kw())
    if check and p.returncode != 0:
        raise RuntimeError(f'git {" ".join(args[:2])} in {repo}: {(p.stderr or p.stdout).strip()[:200]}')
    return p.stdout


def _key(path):
    return os.path.normcase(os.path.realpath(path))


def toplevel(path):
    """The repo root around `path`; None only when git says it is in no repo. R13020: git failing any other way
    (could not start, timed out, crashed under load) raises, so the claim records it as `git_error` instead of
    quietly tracking nothing."""
    p = subprocess.run(['git', '-C', path, 'rev-parse', '--show-toplevel'], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                       timeout=60, env=dict(os.environ, LC_ALL='C', LANGUAGE='C'), **quiet_kw())
    out = (p.stdout or '').strip()
    if p.returncode == 0 and out:
        return os.path.normpath(out)
    if 'not a git repository' in (p.stderr or '').lower():
        return None
    raise RuntimeError(f'git rev-parse --show-toplevel in {path}: exit {p.returncode}: '
                       f'{(p.stderr or p.stdout or "").strip()[:200]}')


def repos(env=None):
    """Tracked repo roots: the repos around the $AB_REPOS entries, deduplicated. Only explicit entries: never the
    repo around the working dir, so an `ab done` run from some checkout can't commit someone else's changes there."""
    env = os.environ if env is None else env
    cands = [p for p in (env.get('AB_REPOS') or '').split(os.pathsep) if p.strip()]
    out, seen = [], set()
    for c in cands:
        top = toplevel(c.strip()) if os.path.isdir(c.strip()) else None
        if top and _key(top) not in seen:
            seen.add(_key(top))
            out.append(top)
    return out


def heads(repo_list):
    """{repo: HEAD sha} for repos that have a commit; errors -> ({}, error text)."""
    out, errs = {}, []
    for r in repo_list:
        try:
            out[r] = _git(r, 'rev-parse', 'HEAD').strip()
        except Exception as e:     # no commit yet, not a repo any more, git missing
            errs.append(str(e))
    return out, '; '.join(errs) or None


def autocommit(repo, item_id, title=''):
    """Commit everything still uncommitted (tracked + untracked, .gitignore respected) as `<id>: (auto) …`.
    Returns the new sha, or None when the tree was clean."""
    if not _git(repo, 'status', '--porcelain').strip():
        return None
    _git(repo, 'add', '-A')
    subject = f'{item_id}: (auto) changes left uncommitted at ab done' + (f' ({title[:60]})' if title else '')
    _git(repo, 'commit', '-q', '-m', subject)
    return _git(repo, 'rev-parse', 'HEAD').strip()


def task_commits(repo, base, item_id):
    """[[sha, subject], …] oldest first: commits base..HEAD minus those naming another task id. If base is no longer
    an ancestor (rebased, reset), the commits on HEAD whose subject names item_id."""
    fmt = '--format=%H%x09%s'
    anc = subprocess.run(['git', '-C', repo, 'merge-base', '--is-ancestor', base, 'HEAD'], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, **quiet_kw()).returncode == 0
    if anc:
        lines = _git(repo, 'log', '--reverse', fmt, f'-{MAX_COMMITS}', f'{base}..HEAD').splitlines()
    else:
        lines = _git(repo, 'log', '--reverse', fmt, f'-{MAX_COMMITS}', '-E', f'--grep=(^|[^0-9A-Za-z]){item_id}([^0-9A-Za-z]|$)',
                     'HEAD').splitlines()
    out = []
    for ln in lines:
        sha, _, subj = ln.partition('\t')
        ids = set(ID_RE.findall(subj))
        if ids and item_id not in ids:
            continue        # another task's commit that landed in the same range
        out.append([sha, subj])
    return out


def at_claim(env=None):
    """Extra fields for the claim event."""
    if not enabled():
        return {}
    try:
        base, err = heads(repos(env))
    except Exception as e:
        return {'git_error': f'claim: {e}'[:300]}
    out = {'git_base': base} if base else {}
    if err:
        out['git_error'] = f'claim: {err}'[:300]
    return out


def shared_repos(items, item):
    """Repos of `item` that another instance's live claim also tracks: their uncommitted changes may be that
    instance's work in progress, so done must not sweep them into this task's auto-commit."""
    mine = {_key(r) for r in (item.get('git_base') or {})}
    out = set()
    for it in items.values():
        if it['id'] == item['id'] or it['state'] != 'claimed' or it.get('instance') == item.get('instance'):
            continue
        out |= {_key(r) for r in (it.get('git_base') or {})} & mine
    return out


def at_done(item, autocommit_left=True, shared=()):
    """Extra fields for the done event of `item` (a folded board item with `git_base`). `shared`: repo keys
    (shared_repos) where leftovers are not auto-committed."""
    base = (item or {}).get('git_base') or {}
    if not enabled() or not base:
        return {}
    commits, errs = {}, []
    for repo, sha in base.items():
        try:
            if autocommit_left and _key(repo) in set(shared):
                if _git(repo, 'status', '--porcelain').strip():
                    errs.append(f'{repo}: left uncommitted changes alone (another instance works in this repo)')
            elif autocommit_left:
                autocommit(repo, item['id'], item.get('title') or '')
            cs = task_commits(repo, sha, item['id'])
            if cs:
                commits[repo] = cs
        except Exception as e:
            errs.append(f'{repo}: {e}')
    out = {'commits': commits}
    if errs:
        out['git_error'] = ('done: ' + '; '.join(errs))[:300]
    return out


def merge_record(commits, env=None):
    """R8198: the done / wait event's `merge` record when this task's commits sit on the instance's own worktree
    branch ($AB_WORKTREE*, set by the daemon), which the merge queue lands later: {repo, base, branch, path,
    shas}. None when there is no worktree or no commit on it (the change is live already)."""
    env = os.environ if env is None else env
    path = (env.get('AB_WORKTREE') or '').strip()
    if not path:
        return None
    mine = _key(path)
    shas = [sha for repo, cs in (commits or {}).items() if _key(repo) == mine for sha, _ in cs]
    if not shas:
        return None
    return {'repo': env.get('AB_WORKTREE_REPO') or path, 'base': env.get('AB_WORKTREE_BASE') or 'HEAD',
            'branch': env.get('AB_WORKTREE_BRANCH'), 'path': path, 'shas': shas}


def describe(commits):
    """Lines for humans / the rewind brief."""
    lines = []
    for repo, cs in (commits or {}).items():
        for sha, subj in cs:
            lines.append(f'{repo}  {sha[:10]}  {subj}')
    return lines
