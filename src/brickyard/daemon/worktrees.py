"""One git worktree per instance (board R257 / R261).

Instances of one workload used to share a single worktree, so one instance's uncommitted edits could end up in
another's commit (and in its Rewind). With `worktrees` in policy.json the daemon gives every instance its own:

    "worktrees": {"<workload>": {"repo": "C:/…/brickyard",      # the main checkout (required)
                                 "base": "master",                # branch to start from and merge into
                                 "dir": "C:/…/code",              # where worktrees go (default: next to repo)
                                 "name": "brickyard-wt-{short}", # folder name ({short} = first 8 of the id)
                                 "branch": "{workload}/{short}"}} # branch name

- start: `git worktree add -b <branch> <path> <base>`. A rotation successor takes over its predecessor's
  worktree (the hand-off may name uncommitted work there) instead of getting a new one.
- the instance gets: its path as an extra dir and git rights there (status, diff, log, show, add, commit,
  rebase <base> and its --continue/--abort/--skip, reset --hard <rev>), env AB_WORKTREE / AB_WORKTREE_BRANCH / AB_WORKTREE_BASE /
  AB_WORKTREE_REPO (+ GIT_EDITOR=true: `rebase --continue` must not wait for an editor nobody sees), AB_REPOS =
  its worktree (R188 per-task commit tracking), and one paragraph in its brief.
- a failed merge (R769): the instance that takes the [merge] item gets the failed branch's worktree when its
  owner has ended (core.take_worktree), rebases it onto base there and fixes it, like a GitHub merge queue /
  bors / GitLab merge train: one branch, no redo in a second worktree that the first one is left behind by.
  `rerere.enabled` is set on the repo then, so a resolved conflict is replayed when it comes back.
  Its owner still there (or the worktree gone): a worktree of its own, whose branch starts from the failed
  branch's tip, not from base (core_starts.repair_next, R16438): landing the repair lands the card it repairs.
- end (stopped / failed, not handed to a successor): removed (`worktree remove` + `branch -D`) only when its
  branch's content is in base (content_in, R11095-4) and it has no uncommitted changes, or every card its
  instance worked on is settled: done and merged, or cancelled (R12436; then uncommitted changes go with it,
  saved first as a patch under _runtime/patches for PATCH_KEEP_DAYS); otherwise kept, and the user is told.
The daemon itself runs the git commands: an instance can't (`git worktree` is outside its tools).

R14569 (R14531-1): a member's executor (Tick.executor) names a worktree after its CARD, not its instance, as the
runner did: the host's git service and the remote `ab done` take only `ab/<card id>`. card_create makes
`<card_dir>/<id>` on branch `ab/<id>` once the card is claimed (start: the worktree a stopped run left, else the
local branch, else the `origin/ab/<id>` an earlier run pushed, else origin/<base>); at the instance's end it goes
(card_drop) only when the card is done or cancelled, else it stays for the next run of the same card. The key `*`
of `worktrees` is every workload's (the executor does not know the host's workload names in advance):
    "worktrees": {"*": {"repo": "<home>/repo", "dir": "<home>/wt", "base": "main"}}
(`dir` default <repo's folder>/wt; `base` default origin's default branch; a base origin has becomes origin/<base>).
R16255 (R16179-1d): a card of plan P (the host's items reply names it, memberwork.items_view) starts from
`origin/plan/<P>` instead, when the clone has it (the host's git service shows it, gitserve.refresh_plans), else
from card_base as before; its info's `base` (AB_WORKTREE_BASE, the AB_REMOTE file, `ab done`'s base..HEAD) follows.
"""
import os
import subprocess
import sys

from ..winproc import quiet_kw

GIT_TOOLS = ('status*', 'diff*', 'log*', 'show*', 'add *', 'commit *', 'rebase {base}', 'rebase --continue',
             'rebase --abort', 'rebase --skip', 'branch --show-current',
             'cherry-pick *',   # cherry-pick: redo a branch the merge queue could not land (R373)
             'reset --hard *', 'reset -q --hard *')   # R2608 (user allowed in R2604): only in its own worktree


def _posix(p):
    return p.replace('\\', '/') if p else p


def config(pol, raw, wl):
    """-> the workload's worktree config with defaults filled in, or None. `raw` = policy.json as read."""
    allw = (pol or {}).get('worktrees') or (raw or {}).get('worktrees') or {}
    c = (allw.get(wl) or allw.get(ANY)) if isinstance(allw, dict) else None
    if not isinstance(c, dict) or not c.get('repo'):
        return None
    repo = os.path.abspath(c['repo'])
    return {'repo': repo, 'base': c.get('base') or 'master', 'dir': os.path.abspath(c.get('dir') or os.path.dirname(repo)),
            'name': c.get('name') or (os.path.basename(repo) + '-wt-{short}'),
            'branch': c.get('branch') or '{workload}/{short}',
            'test': c.get('test'), 'test_timeout': c.get('test_timeout'),   # merge queue's full suite (R373)
            # R14569: a card worktree's folder and start (card_create)
            'card_dir': os.path.abspath(c.get('dir') or os.path.join(os.path.dirname(repo), 'wt')),
            'card_base': c.get('base')}


ANY = '*'               # R14569: the `worktrees` key of every workload (a member's executor)
CARD_BRANCH = 'ab/'     # R14569: a card worktree's branch: ab/<card id> (gitserve and remote.delivery take only it)


def _has(repo, ref, run):
    rc, _ = run(['-C', repo, 'rev-parse', '--verify', '--quiet', ref + '^{commit}'])
    return rc == 0


def card_base(cfg, run=None):
    """R14569 -> what a card worktree starts from and is compared with: the config's base (origin/<base> when origin
    has that branch), else origin's default branch (refs/remotes/origin/HEAD), else origin/master, else the
    config's base as it is."""
    run = run or git
    repo, want = cfg['repo'], cfg.get('card_base')
    if want:
        return want if want.startswith('origin/') or not _has(repo, f'refs/remotes/origin/{want}', run) \
            else f'origin/{want}'
    rc, out = run(['-C', repo, 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD'])
    if rc == 0 and out.strip().startswith('origin/') and _has(repo, out.strip(), run):
        return out.strip()
    return 'origin/master' if _has(repo, 'refs/remotes/origin/master', run) else cfg['base']


def card_path(cfg, iid):
    return _posix(os.path.join(cfg['card_dir'], iid))


def card_start(cfg, plan=None, run=None):
    """R16255 -> what a card worktree of plan `plan` (None: of none) starts from and is compared with:
    origin/plan/<plan> when the clone has it, else card_base."""
    run = run or git
    if plan:
        ref = 'origin/plan/' + plan
        if _has(cfg['repo'], 'refs/remotes/' + ref, run):
            return ref
    return card_base(cfg, run)


def card_create(cfg, iid, run=None, plan=None):
    """R14569 (memberhome.Repo.worktree's rule) -> the worktree info of card `iid` ({path, branch: ab/<iid>, base,
    repo, card}): the one a stopped run left (still on ab/<iid>), else made from the local branch ab/<iid>, else from
    origin/ab/<iid> (an earlier run pushed it), else from card_start (R16255: the plan's branch for a card of
    `plan`). Raises RuntimeError when git refuses."""
    run = run or git
    repo, branch, path = cfg['repo'], CARD_BRANCH + iid, card_path(cfg, iid)
    info = {'path': path, 'branch': branch, 'base': card_start(cfg, plan, run), 'repo': _posix(repo), 'card': iid}
    if plan:
        info['plan'] = plan
    if os.path.isdir(path) and not is_shell(path):
        rc, out = run(['-C', path, 'rev-parse', '--abbrev-ref', 'HEAD'])
        if rc == 0 and out.strip() == branch:
            return info
    run(['-C', repo, 'worktree', 'prune'])      # a folder deleted by hand: git's record of it goes first
    if is_shell(path):                           # what an interrupted remove left: nothing of git's in it
        try:
            _rm_tree(path)
        except OSError as e:
            raise RuntimeError(f'cannot clear the leftover folder {path}: {e}') from None
    os.makedirs(cfg['card_dir'], exist_ok=True)
    if _has(repo, f'refs/heads/{branch}', run):
        args = ['worktree', 'add', path, branch]
    else:
        pushed = f'refs/remotes/origin/{branch}'
        args = ['worktree', 'add', '--no-track', '-b', branch, path,
                f'origin/{branch}' if _has(repo, pushed, run) else info['base']]
    rc, out = add(repo, path, args[2:], run)
    if rc != 0:
        raise RuntimeError(f'git worktree add {path} failed: {out[-300:]}')
    return info


def card_drop(info, run=None, patch_dir=None):
    """R14569: card `info['card']` is done (the host has its pushed ab/<id>) or cancelled: its worktree and local
    branch go (uncommitted changes saved to `patch_dir` first). -> (removed, message)."""
    return discard(info, run or git, patch_dir=patch_dir)


def stray_keys(pol, workloads):
    """R7391: -> sorted `worktrees` keys that name no workload of the family. config() looks a worktree up by
    workload name only, so a key written as the repo name (expert-family's `expert`, game-family's `game`) gave
    every instance no worktree, without a word: the daemon and the console warn with this instead."""
    allw = (pol or {}).get('worktrees')
    if not isinstance(allw, dict):
        return []
    names = set(workloads or ())
    return sorted(k for k, c in allw.items()
                  if k not in names and k != ANY and isinstance(c, dict) and c.get('repo'))


def git(args, cwd=None, timeout=60, env=None):
    """-> (returncode, combined output). `env` (R16255): the whole environment of the git process (a fetch from
    the host's git service carries the member token, gitserve.auth_env)."""
    try:
        p = subprocess.run(['git'] + list(args), cwd=cwd, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, stdin=subprocess.DEVNULL, env=env, **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return p.returncode, (p.stdout + p.stderr).strip()


TREE_TIMEOUT = 300      # R19654-4: seconds for `worktree add` / `remove`: 20,000+ files take over 60 on a busy machine
INITIALIZING = 'initializing'   # the lock reason git gives a worktree while `worktree add` still fills it


def add(repo, path, args, run=git):
    """R19654-4: `git worktree add <args>`, which makes `path`. -> (returncode, output). When it fails (a git killed
    at the timeout leaves the folder, locked as INITIALIZING, and the new branch), what this call made is taken back:
    only a folder that was not there before, and the branch of `-b` only when it was not."""
    branch = args[args.index('-b') + 1] if '-b' in args else None
    new_path = not os.path.lexists(path)
    new_branch = bool(branch) and not _has(repo, f'refs/heads/{branch}', run)
    rc, out = run(['-C', repo, 'worktree', 'add'] + list(args), timeout=TREE_TIMEOUT)
    if rc != 0 and new_path:
        # twice --force: git removes a locked worktree only so
        run(['-C', repo, 'worktree', 'remove', '--force', '--force', path], timeout=TREE_TIMEOUT)
        if is_shell(path):
            try:
                _rm_tree(path)
            except OSError as e:
                out += f' (its folder stays: {e})'
        run(['-C', repo, 'worktree', 'prune'])
        if new_branch and _has(repo, f'refs/heads/{branch}', run):
            run(['-C', repo, 'branch', '-D', branch])
    return rc, out


def drop_empty_dir(cfg):
    """R19654-4: delete the workload's own worktree folder (`dir` in policy.json, not the repo's parent) once nothing
    is in it; `git worktree add` makes it again. -> True when it was deleted."""
    same = lambda a, b: os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))
    if same(cfg['dir'], os.path.dirname(cfg['repo'])):
        return False
    try:
        os.rmdir(cfg['dir'])        # refuses a folder with anything in it
        return True
    except OSError:
        return False


def create(cfg, inst, wl, run=git, start=None):
    """-> worktree info dict. Raises RuntimeError when git refuses. `start` (R16438): the commit the branch starts
    from instead of base (a repair card: the failed branch's tip), kept in the info."""
    short = inst.replace('-', '')[:8]
    path = os.path.join(cfg['dir'], cfg['name'].format(short=short, workload=wl))
    branch = cfg['branch'].format(short=short, workload=wl)
    rc, out = add(cfg['repo'], path, ['-b', branch, path, start or cfg['base']], run)
    if rc != 0:
        raise RuntimeError(f'git worktree add {path} failed: {out[-300:]}')
    info = {'path': _posix(path), 'branch': branch, 'base': cfg['base'], 'repo': _posix(cfg['repo'])}
    return dict(info, start=start) if start else info


def env(info):
    return {'AB_WORKTREE': info['path'], 'AB_WORKTREE_BRANCH': info['branch'], 'AB_WORKTREE_BASE': info['base'],
            'AB_WORKTREE_REPO': info['repo'], 'GIT_EDITOR': 'true'}


def enable_rerere(repo, run=git):
    """R769: `git rerere` on for the repo (its .git/config; worktrees share it): a conflict resolved once in a
    rebase is recorded and replayed when the same conflict comes back (the merge queue's next rebase). -> ok."""
    rc, _ = run(['-C', repo, 'config', 'rerere.enabled', 'true'])
    return rc == 0


def tools(info):
    """Tool rules for the instance (the reference adapter's permission-rule syntax; other adapters may ignore them)."""
    return [f'Bash(git -C {info["path"]} {t.format(base=info["base"])})' for t in GIT_TOOLS]


BRIEF_SKILLS = ('start-worktree', 'start-worktree-fix')


def brief_parts(info, merge_queue=False, fix=None):
    """R2049: (facts, values) of the worktree for the start skills (actionrules.FACTS / VALUES). `fix` (R769): the
    [merge] item's id when the worktree is that of a branch the merge queue could not land."""
    return ({'worktree': True, 'merge-queue': bool(merge_queue), 'merge-fix': bool(fix)},
            {'repo': info['repo'], 'worktree': info['path'], 'branch': info['branch'], 'base': info['base'],
             'fix-id': fix})


def brief_note(info, merge_queue=False, fix=None, family=None):
    """The worktree paragraph of a brief: the start skills BRIEF_SKILLS (how the queue works is the Just-in-time
    skill `commit`, at the first change: R574). start_brief has it among the other start skills; this gives
    it alone (the tests hold its words through it)."""
    from .. import actionrules
    facts, values = brief_parts(info, merge_queue, fix)
    return actionrules.compose(facts, values, family, skills=BRIEF_SKILLS)


PATCH_KEEP_DAYS = 30   # R12436: how long a saved patch of dropped uncommitted changes is kept


def save_patch(info, dest, run=git, now=None):
    """R12436: before uncommitted changes are deleted with their worktree, keep them as a patch file in `dest`
    (untracked files too: `add -A`, then `diff --cached --binary HEAD`; `git apply --index <file>` on the same base
    brings them back). Patches older than PATCH_KEEP_DAYS in `dest` are pruned here. -> (path, None) or
    (None, why): the caller keeps the worktree when nothing could be saved."""
    import time
    now = now or time.time()
    path = info['path']
    try:
        os.makedirs(dest, exist_ok=True)
        for f in os.listdir(dest):
            p = os.path.join(dest, f)
            if f.endswith('.patch') and os.path.getmtime(p) < now - PATCH_KEEP_DAYS * 86400:
                os.remove(p)
    except OSError as e:
        return None, f'patch folder {dest}: {e}'
    rc, out = run(['-C', path, 'add', '-A'])
    if rc != 0:
        return None, f'git add -A failed: {out[-200:]}'
    name = (info.get('branch') or os.path.basename(path)).replace('/', '-').replace('\\', '-')
    out_file = _posix(os.path.join(dest, f'{name}-{time.strftime("%Y%m%d-%H%M%S", time.localtime(now))}.patch'))
    rc, out = run(['-C', path, 'diff', '--cached', '--binary', f'--output={out_file}', 'HEAD'])
    if rc != 0 or not os.path.isfile(out_file):
        return None, f'git diff failed: {out[-200:]}'
    return out_file, None


def release(info, run=git, dirty_ok=False, patch_dir=None):
    """At the end of an instance. -> (removed, message). Removed when its branch's content is in base
    (content_in). Uncommitted changes keep it, unless `dirty_ok` (R11095-4: the caller knows the card the
    instance worked on is done and merged, so what a crashed instance left uncommitted is of no use: it goes;
    R12436: or every card it worked on was cancelled). With `patch_dir`, those changes are saved there first
    (save_patch); when that fails the worktree is kept."""
    path, repo = info['path'], info['repo']
    if not os.path.isdir(path):
        return True, f'worktree {path} is already gone'
    if is_shell(path):
        return drop_shell(info, run)
    rc, out = run(['-C', path, 'status', '--porcelain'])
    if rc != 0:
        return False, f'kept worktree {path}: git status failed: {out[-200:]}'
    dirty = len(out.strip().splitlines()) if out.strip() else 0
    if dirty and not dirty_ok:
        return False, f'kept worktree {path}: {dirty} uncommitted change(s) on {info["branch"]}'
    if not in_base(info, run) and not untouched(info, run):
        return False, f'kept worktree {path}: branch {info["branch"]} has commits not merged into {info["base"]}'
    saved = ''
    if dirty and patch_dir:
        patch, why = save_patch(info, patch_dir, run)
        if not patch:
            return False, f'kept worktree {path}: {dirty} uncommitted change(s), patch not saved: {why}'
        saved = f', saved as {patch}'
    rc, out = run(['-C', repo, 'worktree', 'remove'] + (['--force'] if dirty else []) + [path])
    if rc != 0:
        return False, f'kept worktree {path}: git worktree remove failed: {out[-200:]}'
    rc, out = run(['-C', repo, 'branch', '-D', info['branch']])     # its content is in base (content_in)
    tail = '' if rc == 0 else f' (branch {info["branch"]} not deleted: {out[-120:]})'
    what = f'{dirty} uncommitted change(s) dropped{saved}' if dirty else 'clean'
    return True, f'removed worktree {path} ({what}, its content in {info["base"]}){tail}'


RETRYABLE = ('git worktree remove failed', 'could not delete the empty folder', 'could not delete the leftover folder')


def retryable(msg):
    """R5430: a keep that may go away by itself (Windows: a process still had the folder open), so the daemon
    tries the release again a few ticks later (core.release_retries)."""
    return any(s in (msg or '') for s in RETRYABLE)


def is_shell(path):
    """R5430 / R8527: the folder is there but has no `.git`. A live worktree always has its `.git` file, so this
    is what a `git worktree remove` that Windows stopped half-way leaves: git deleted its `.git` file and its own
    record of the worktree, then Permission denied stopped it, either at the outer folder (empty) or among the
    files (R8520: game-family, 2584 tracked files left). `git status` fails in it (no repo there)."""
    try:
        return bool(path) and os.path.isdir(path) and not os.path.lexists(os.path.join(path, '.git'))
    except OSError:
        return False


def _rm_tree(path):
    """Delete a folder and what is in it; read-only files too (Windows: clear the flag and try again)."""
    import shutil
    import stat

    def again(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=again)
    else:
        shutil.rmtree(path, onerror=again)


def registered(repo, path, run=git):
    """-> True/False: git lists `path` as one of repo's worktrees; None when git could not tell."""
    rc, out = run(['-C', repo, 'worktree', 'list', '--porcelain'])
    if rc != 0:
        return None
    want = os.path.normcase(os.path.normpath(path))
    return any(os.path.normcase(os.path.normpath(l[len('worktree '):].strip())) == want
               for l in out.splitlines() if l.startswith('worktree '))


def listed(repo, run=git):
    """-> [(path, branch)] of repo's worktrees that are on a branch (the main checkout excluded); [] when git
    cannot list them."""
    rc, out = run(['-C', repo, 'worktree', 'list', '--porcelain'])
    if rc != 0:
        return []
    rows, cur, main = [], None, None
    for line in out.splitlines():
        if line.startswith('worktree '):
            cur = line[len('worktree '):].strip()
            main = main or cur
        elif line.startswith('branch refs/heads/') and cur and cur != main:
            rows.append((cur, line[len('branch refs/heads/'):].strip()))
    return rows


def named_like(cfg, wl, path, branch):
    """R12496: -> True when `path` and `branch` are what create() makes for some instance of `wl` under `cfg`
    (folder in cfg['dir'] named cfg['name'], branch cfg['branch'], {short} = 8 hex digits, the same in both)."""
    import re

    def pat(tmpl):
        parts = re.split(r'(\{short\}|\{workload\})', tmpl)
        return ''.join('(?P<s>[0-9a-f]{8})' if p == '{short}' and i == parts.index('{short}')
                       else '(?P=s)' if p == '{short}' else re.escape(wl) if p == '{workload}' else re.escape(p)
                       for i, p in enumerate(parts))
    if '{short}' not in cfg['name'] or '{short}' not in cfg['branch']:
        return False
    if os.path.normcase(os.path.normpath(os.path.dirname(path))) != os.path.normcase(os.path.normpath(cfg['dir'])):
        return False
    mn = re.fullmatch(pat(cfg['name']), os.path.basename(os.path.normpath(path)))
    mb = re.fullmatch(pat(cfg['branch']), branch or '')
    return bool(mn and mb and mn.group('s') == mb.group('s'))


def drop_shell(info, run=git):
    """R5430: release what an interrupted `worktree remove` left (is_shell): `worktree prune` (git's record of a
    worktree whose files are gone), delete the empty folder, delete the branch when its changes are in base.
    -> (removed, message); a branch with commits not in base keeps it (the user decides, as release does)."""
    path, repo = info['path'], info['repo']
    try:
        empty = not os.listdir(path)
    except OSError:
        empty = False
    what = 'empty folder' if empty else 'folder without .git'
    run(['-C', repo, 'worktree', 'prune'])
    reg = registered(repo, path, run)
    if reg is not False:
        why = 'git still lists it' if reg else 'git worktree list failed'
        return False, f'kept worktree {path}: {what}, {why}'
    if not in_base(info, run):
        rc, _ = run(['-C', repo, 'rev-parse', '--verify', '--quiet', 'refs/heads/' + info['branch']])
        if rc == 0:
            return False, (f'kept worktree {path}: {what}, but branch {info["branch"]} has commits not '
                           f'merged into {info["base"]}')
        if not empty:   # R8527: files left and no branch to show they are in base: the user decides
            return False, f'kept worktree {path}: {what}, and branch {info["branch"]} is gone'
    try:
        if empty:
            os.rmdir(path)
        else:
            _rm_tree(path)   # R8527: what git had left of the half-done remove: tracked files, all in base
    except OSError as e:
        kind = 'empty' if empty else 'leftover'
        return False, f'kept worktree {path}: could not delete the {kind} folder: {e}'
    rc, out = run(['-C', repo, 'branch', '-D', info['branch']])
    tail = '' if rc == 0 else f' (branch {info["branch"]} not deleted: {out[-120:]})'
    return True, f'removed worktree {path} (a {what} left by an earlier remove; branch in {info["base"]}){tail}'


def discard(info, run=git, patch_dir=None):
    """R3292: the user chose to throw away a cancelled task's branch: remove its worktree (uncommitted changes
    too) and delete the branch. -> (removed, message). R12436: uncommitted changes are saved to `patch_dir` first
    (the branch's commits are not: the user chose to drop them)."""
    path, repo = info['path'], info['repo']
    if patch_dir and os.path.isdir(path) and not is_shell(path):
        rc, out = run(['-C', path, 'status', '--porcelain'])
        if rc == 0 and out.strip():
            patch, why = save_patch(info, patch_dir, run)
            if not patch:
                return False, f'kept worktree {path}: patch of its uncommitted changes not saved: {why}'
    if is_shell(path):
        # R18386-3: what an interrupted remove left (no .git): once git no longer lists it, `worktree remove`
        # can only fail ("is not a working tree"); the folder itself goes, the user chose to drop it all.
        run(['-C', repo, 'worktree', 'prune'])
        if registered(repo, path, run) is False:
            try:
                _rm_tree(path)
            except OSError as e:
                return False, f'could not delete the leftover folder {path}: {e}'
    if os.path.isdir(path):
        rc, out = run(['-C', repo, 'worktree', 'remove', '--force', path])
        if rc != 0:
            return False, f'could not remove worktree {path}: {out[-200:]}'
    rc, out = run(['-C', repo, 'branch', '-D', info['branch']])
    tail = '' if rc == 0 else f' (branch {info["branch"]} not deleted: {out[-120:]})'
    return True, f'discarded worktree {path} and branch {info["branch"]}{tail}'


def content_in(repo, base, ref, run=git):
    """R11095-4: THE rule for "is it merged": merging `ref` into `base` would change nothing. `git merge-tree
    --write-tree base ref` merges in memory; no conflict and a tree equal to base's tree -> True. It holds however
    the change got there (fast-forward, the train's rebase, a cherry-pick with a conflict fixed, another card that
    made the same change, a squash), so no record of rewritten shas, twins or item ids is needed. False: merging
    would change something or conflicts (also the accepted miss: base changed the same lines again after the
    change landed). None: git cannot tell (an unknown ref, e.g. a commit pruned since)."""
    rc, _ = run(['-C', repo, 'rev-parse', '--verify', '-q', f'{ref}^{{commit}}'])
    if rc != 0:
        return None
    rc, out = run(['-C', repo, 'merge-tree', '--write-tree', base, ref])
    if rc == 1:
        return False                  # conflicts: merging is not a no-op
    if rc != 0 or not out.strip():
        return None
    rc, tree = run(['-C', repo, 'rev-parse', f'{base}^{{tree}}'])
    if rc != 0:
        return None
    return out.split()[0] == tree.strip()


def untouched(info, run=git):
    """R16438: a repair card's branch with nothing on it but the failed branch it started from."""
    rc, out = run(['-C', info['repo'], 'rev-parse', '--verify', '-q', info['branch']])
    return bool(info.get('start')) and rc == 0 and out.strip() == info['start']


def in_base(info, run=git):
    """The branch's content is in base (content_in): nothing of it is left to merge."""
    return content_in(info['repo'], info['base'], info['branch'], run) is True
