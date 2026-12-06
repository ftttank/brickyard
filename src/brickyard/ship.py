"""`ab ship --item <id>` (R8728, R8698-3): publish and upgrade this machine in one step.

This machine runs a separate copy of brickyard, the run copy (R8726: a plain clone of the public repo with its own
venv and an editable install, named in the user config's [release] section: path, python, remote, branch). The
dev repo is where changes are made and merged; a merge there no longer restarts anything, because the daemons and
the console import their code from the run copy and go stale only when files they loaded there change
(daemon/loaded.py). `ab ship` is how merged work reaches them:

  1. `ab publish <mirror>`: the mirror in the plan's publish_mirrors.json whose url and branch are [release]
     remote / branch (or --mirror), with all of publish's checks (an item the user asked for, held by the caller;
     privacy and forbidden-word scans; never forced).
  2. move the run copy to the remote branch's tip: fetch, then a fast-forward only merge (local changes or a
     diverged run copy: refused, nothing moved). Afterwards the run copy's HEAD is the public tip.
  3. reinstall (`<python> -m pip install -e <path>`) only when pyproject.toml changed: the editable install
     already serves the new code; a reinstall is for new dependencies or entry points (and on Windows it can
     fail while ab.exe is running, so it is not done for nothing).
  4. restart: nothing to do here. The files the pull changed are newer than the running processes, so each
     daemon restarts itself and the console (policy auto_restart, deferred while turns run, autorestart.hold),
     or asks the user when auto_restart is off. Only processes that loaded a changed file restart.

The run copy's commits are the mirror's "Sync with upstream <dev sha>" commits, so a `restart:<proc>` wait that
names a dev commit is checked against that dev sha (loaded.commit_loaded, `upstream`).
`--dry-run`: the publish dry run, and where the run copy is against the remote tip; nothing moves.
"""
import os
import subprocess
import sys

from .board import Board
from .publish import Refused, git
from .winproc import quiet_kw

PIP_TIMEOUT = 600


def release_config(cfg=None):
    """-> the user config's [release] section, checked: {path, python, remote, branch}."""
    if cfg is None:
        from .identity import load_config
        cfg = load_config()
    r = (cfg or {}).get('release')
    if not isinstance(r, dict) or not r.get('path') or not r.get('remote'):
        raise Refused('no [release] section with path and remote in the user config (~/.config/brickyard/config.toml): '
                      'there is no run copy to move')
    if not os.path.isdir(os.path.join(r['path'], '.git')):
        raise Refused(f'the run copy {r["path"]} is not a git clone')
    return dict(r, branch=r.get('branch') or 'main')


def _norm_url(u):
    u = (u or '').strip().rstrip('/')
    return (u[:-4] if u.endswith('.git') else u).lower()


def pick_mirror(plan_dir, rel, name=None):
    """-> the name of the mirror in publish_mirrors.json that pushes to the run copy's remote and branch."""
    from .mirror import mirrors
    ms = mirrors(plan_dir)
    if name:
        if name not in ms:
            raise Refused(f'no mirror {name!r} in publish_mirrors.json ({", ".join(sorted(ms)) or "none"})')
        return name
    hits = [n for n, c in sorted(ms.items()) if isinstance(c, dict) and _norm_url(c.get('url')) == _norm_url(rel['remote'])
            and (c.get('branch') or 'main') == rel['branch']]
    if len(hits) != 1:
        raise Refused(f'{len(hits)} mirrors in publish_mirrors.json push to {rel["remote"]} {rel["branch"]} '
                      f'({", ".join(hits) or "none"}): pass --mirror')
    return hits[0]


def _pip_install(python, path):
    """-> (ok, last lines of output). With the `test` extras (R8802): the daemon runs from the run copy, and the
    merge queue runs the full suite with the daemon's Python, so that venv needs pytest (and xdist)."""
    try:
        p = subprocess.run([python, '-m', 'pip', 'install', '-q', '-e', path + '[test]'], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=PIP_TIMEOUT, stdin=subprocess.DEVNULL,
                           **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        return False, repr(e)
    return p.returncode == 0, (p.stdout + p.stderr).strip()[-600:]


def advance(rel, dry_run=False, run=git, pip=_pip_install):
    """Move the run copy to the remote branch's tip (fast-forward only). -> one-paragraph report."""
    path, remote, branch = rel['path'], rel['remote'], rel['branch']
    rc, old, err = run(path, 'rev-parse', 'HEAD')
    old = old.strip()
    if rc != 0 or not old:
        raise Refused(f'run copy {path}: no HEAD ({err.strip()})')
    rc, out, err = run(path, 'fetch', '-q', remote, f'refs/heads/{branch}')
    if rc != 0:
        raise Refused(f'run copy {path}: git fetch {remote} {branch} failed: {err.strip()[-400:]}')
    tip = run(path, 'rev-parse', 'FETCH_HEAD')[1].strip()
    if not tip:
        raise Refused(f'run copy {path}: cannot read the fetched tip of {branch}')
    if tip == old:
        return f'run copy {path} is already at {remote} {branch} ({old[:7]}); nothing restarts'
    if run(path, 'merge-base', '--is-ancestor', old, tip)[0] != 0:
        raise Refused(f'run copy {path} ({old[:7]}) is not behind {branch} ({tip[:7]}): it has its own commits or the '
                      'remote was rewritten; not moved, sort it out by hand')
    rc, head, _ = run(path, 'symbolic-ref', '--short', 'HEAD')
    if rc != 0 or head.strip() != branch:
        raise Refused(f'run copy {path} is not on {branch} ({head.strip() or "detached"}); not moved')
    dirty = run(path, 'status', '--porcelain', '--untracked-files=no')[1].strip()
    if dirty:
        raise Refused(f'run copy {path} has local changes, not moved:\n  ' + '\n  '.join(dirty.splitlines()[:10]))
    files = [f for f in run(path, 'diff', '--name-only', old, tip)[1].splitlines() if f.strip()]
    if dry_run:
        return f'run copy {path} would move {old[:7]} -> {tip[:7]} ({len(files)} files changed)'
    rc, _, err = run(path, 'merge', '--ff-only', '-q', tip)
    new = run(path, 'rev-parse', 'HEAD')[1].strip()
    if rc != 0 or new != tip:
        raise Refused(f'run copy {path}: fast-forward to {tip[:7]} failed ({err.strip()[-300:]}); it is at {new[:7]}')
    out = f'run copy {path} moved {old[:7]} -> {new[:7]} ({len(files)} files changed)'
    if 'pyproject.toml' in files:
        ok, log = pip(rel.get('python') or sys.executable, path)
        out += ('; pyproject.toml changed, reinstalled' if ok else
                f'; pyproject.toml changed but the reinstall FAILED (the code is live anyway; run by hand: '
                f'{rel.get("python") or "python"} -m pip install -e "{path}[test]"): {log}')
    return out + ('; the daemons and the console that loaded a changed file restart themselves (policy auto_restart, '
                  'after running turns end; with it off the daemon asks you)')


def ship(plan_dir, items, wl, inst, item_id, mirror=None, dry_run=False, changelog=True, cfg=None, run=git, home=None,
         pip=_pip_install):
    """-> the report of both steps. Raises Refused (from either step; a refused publish moves nothing)."""
    from .publish import publish
    rel = release_config(cfg)
    name = pick_mirror(plan_dir, rel, mirror)
    pub = publish(plan_dir, items, wl, inst, name, item_id, dry_run=dry_run, run=run, home=home, changelog=changelog)
    return pub + '\n' + advance(rel, dry_run=dry_run, run=run, pip=pip)


def main(a, who):
    b = Board(who['board'])
    plan_dir = os.path.dirname(os.path.abspath(b.root))
    try:
        print(ship(plan_dir, b.fold(), who['workload'], who['instance'], a.item, a.mirror, a.dry_run,
                   changelog=not a.no_changelog))
    except Refused as e:
        print(f'ab ship: {e}', file=sys.stderr)
        return 4
    return 0


def add_parser(sub):
    s = sub.add_parser('ship', help='R8728: publish and upgrade this machine in one step: `ab publish` the mirror '
                       'that feeds the run copy ([release] in the user config), then fast-forward the run copy to it '
                       '(reinstall when pyproject.toml changed); the daemons and the console restart themselves. A '
                       'merge into the dev repo restarts nothing: this is how it goes live (`ab ship --item <id> '
                       '[--dry-run]`)')
    s.add_argument('--item', required=True, help='the item (posted by the user) that asks for the release')
    s.add_argument('--mirror', help='the mirror in publish_mirrors.json (default: the one whose url is [release] remote)')
    s.add_argument('--dry-run', action='store_true', help='the publish dry run and where the run copy would move')
    s.add_argument('--no-changelog', action='store_true', help='passed on to ab publish')
    return s
