"""Which brickyard copy this machine runs (R8698-2).

The machine-wide config (~/.config/brickyard/config.toml) may name a run copy in `[release]`:

    [release]
    path = ".../code/brickyard-stable"              # a clone of the published repo
    python = ".../brickyard-stable/.venv/Scripts/python.exe"   # its own venv: pip install -e ".[test]"
                                                     # (the merge queue runs the suite with this Python)

Then every process brickyard starts on its own -- the child a launcher starts again on a restart (launcher.py), the
watchdog's (re)starts, the watchdog scheduled task -- runs that copy, not the checkout the starting
process happens to be loaded from (the private dev repo, where changes are made and merged). Without the
section, or when its python is missing, everything stays as it was: the current interpreter and source.

The global file is read directly, not $AB_CONFIG: that one is an adapter's identity config for agent sessions.

R9157: merged = live. The run copy is a clone of the local development repo (no GitHub in between): its checked-out
branch tracks a remote whose url is that repo's local path (e.g. `main` tracks `origin/master`, origin = the dev
checkout). After a merge train lands that repo's branch, the daemon calls follow() inside the train: fetch from the
local path, take the prompt pack of the new commit (promptpack.before_program, R18242: before the program files move, so that no
process finds a program newer than its words; one that fails its check moves neither), fast-forward the run copy
(refused, and reported, when it has local changes or its own commits), and `pip install -e` only when pyproject.toml
changed. Words alone are live with the pack. The processes that loaded a changed file then go stale and restart
themselves (auto_restart). The old `remote` / `branch` keys of [release] are ignored. The dev checkout's own origin
is the public GitHub repo (R11310); pushing there (push thread or `ab publish`) is unrelated to what runs here.
"""
import os
import subprocess
import sys

from . import confdir, promptpack, rollback

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the src/ this code is loaded from
ENV = 'AB_RELEASE'   # 'off' = no run copy (the test suite sets it); a path = read [release] from that toml file


def _section(path=None):
    env = os.environ.get(ENV)
    if path is None and env == 'off':
        return {}
    p = path or env or confdir.config_path('config.toml')
    if not (tomllib and os.path.isfile(p)):
        return {}
    try:
        with open(p, 'rb') as fh:
            sec = tomllib.load(fh).get('release')
    except (OSError, ValueError):
        return {}
    return sec if isinstance(sec, dict) else {}


def target(path=None, isfile=os.path.isfile):
    """-> {'path', 'python', 'src'} of the configured run copy, or None (no [release], or its python is gone)."""
    sec = _section(path)
    root, py = sec.get('path'), sec.get('python')
    if not (isinstance(root, str) and isinstance(py, str) and root and py and isfile(py)):
        return None
    return {'path': os.path.normpath(root), 'python': os.path.normpath(py),
            'src': os.path.normpath(os.path.join(root, 'src'))}


def python(gui=False, path=None, isfile=os.path.isfile):
    """The interpreter to start brickyard processes with: the run copy's (pythonw.exe next to it when `gui`
    and it exists), else this one."""
    t = target(path, isfile)
    exe = t['python'] if t else sys.executable
    if gui:
        w = os.path.join(os.path.dirname(exe), 'pythonw.exe')
        if os.name == 'nt' and isfile(w):
            return w
    return exe


def src_dir(path=None, isfile=os.path.isfile):
    t = target(path, isfile)
    return t['src'] if t else SRC_DIR


def retarget(rec, path=None, isfile=os.path.isfile):
    """A start record ({argv, pythonpath, ...}: daemon.json / console.json) -> a copy that runs the run copy.
    Only `python[w] -m brickyard...` argvs are touched; the window kind (python / pythonw) is kept. Unchanged
    when there is no run copy."""
    t = target(path, isfile)
    argv = list((rec or {}).get('argv') or [])
    if not t or len(argv) < 3 or argv[1] != '-m' or not str(argv[2]).startswith('brickyard'):
        return rec
    gui = os.path.basename(str(argv[0])).lower().startswith('pythonw')
    w = os.path.join(os.path.dirname(t['python']), 'pythonw.exe')
    argv[0] = w if gui and isfile(w) else t['python']
    out = dict(rec, argv=argv, pythonpath=t['src'])
    # `python -m` puts the working directory first on sys.path: a cwd that holds a brickyard package (records
    # started from the dev checkout's src/) would load that copy whatever the interpreter
    cwd = rec.get('cwd')
    if cwd and isfile(os.path.join(cwd, 'brickyard', '__init__.py')):
        out['cwd'] = t['src']
    return out


# ---------------------------------------------------------------- merged = live (R9157)
PIP_TIMEOUT = 600
FOLLOW_TIMEOUT = 120
PROBLEMS = ('dirty', 'diverged', 'detached', 'fetch_failed', 'prompts_failed', 'error')   # the run copy was not moved: tell the user


def _git(args, cwd=None, timeout=60):
    from .daemon.worktrees import git
    return git(args, cwd=cwd, timeout=timeout)


def _same_dir(a, b):
    return os.path.normcase(os.path.normpath(os.path.abspath(a))) == os.path.normcase(os.path.normpath(os.path.abspath(b)))


def source(path, run=_git):
    """-> {'local', 'remote', 'branch', 'repo'}: the branch the run copy at `path` has checked out (`local`) tracks
    `branch` on `remote`, whose url is the local directory `repo`. None when it tracks nothing, or a remote that is
    not a local directory (a GitHub clone: nothing follows it automatically)."""
    rc, cur = run(['-C', path, 'symbolic-ref', '--short', '-q', 'HEAD'])
    cur = cur.strip()
    if rc != 0 or not cur:
        return None
    rc, remote = run(['-C', path, 'config', '--get', f'branch.{cur}.remote'])
    rc2, ref = run(['-C', path, 'config', '--get', f'branch.{cur}.merge'])
    remote, ref = remote.strip(), ref.strip()
    if rc or rc2 or not remote or not ref or remote == '.':
        return None
    rc, url = run(['-C', path, 'remote', 'get-url', remote])
    url = url.strip()
    if rc != 0 or not url or not os.path.isdir(url):
        return None
    branch = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
    return {'local': cur, 'remote': remote, 'branch': branch, 'repo': os.path.normpath(url)}


def detached_from(path, repo, base, run=_git):
    """R18489: the run copy's HEAD is detached, so source() sees no branch. -> the name of a local branch of it that
    still tracks `base` of the local directory `repo` (the branch it should be on: it would follow this merge), or
    None (HEAD is on a branch, or nothing of it follows that repo and branch)."""
    rc, _ = run(['-C', path, 'symbolic-ref', '-q', 'HEAD'])
    if rc == 0:
        return None
    rc, refs = run(['-C', path, 'for-each-ref', '--format=%(refname:short)%09%(upstream:remotename)%09'
                    '%(upstream:remoteref)', 'refs/heads'])
    if rc != 0:
        return None
    for line in refs.splitlines():
        local, remote, ref = (line.split('\t') + ['', ''])[:3]
        if not remote or remote == '.' or ref.strip() != f'refs/heads/{base}':
            continue
        rc, url = run(['-C', path, 'remote', 'get-url', remote])
        url = url.strip()
        if rc == 0 and url and os.path.isdir(url) and _same_dir(url, repo):
            return local.strip()
    return None


def pip_install(python, path):
    """-> (ok, last lines of output). With the `test` extras (R8802): the merge queue runs the full suite with the
    daemon's Python, so the run copy's venv needs pytest (and xdist)."""
    try:
        from .winproc import quiet_kw
        p = subprocess.run([python, '-m', 'pip', 'install', '-q', '-e', path + '[test]'], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=PIP_TIMEOUT, stdin=subprocess.DEVNULL,
                           **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        return False, repr(e)
    return p.returncode == 0, (p.stdout + p.stderr).strip()[-600:]


def _names(path, args, run):
    """-> the set of file names `git diff <args>` lists, or None when it fails."""
    rc, out = run(['-C', path, 'diff', '--name-only', '--no-renames', '-z'] + args)
    return {n for n in out.split('\0') if n} if rc == 0 else None


def undo_half(path, old, tip, index, there, run=_git):
    """R21429: `merge --ff-only` from `old` to `tip` failed and HEAD is still `old`: take back what it had already
    written (git changes the files and the index before the branch), else the next one takes that for the user's
    changes and is refused for good. Only a file that is exactly as `tip` has it, or is gone, is put back: anything
    else is somebody's edit and stays (the next follow() reports it). `there`: the files changed here before the
    merge, and those new in `tip` that lay untracked; they stay too. `index`: the tree of the index before the merge
    (R21439: what the user had staged stays staged). -> what went wrong, or None."""
    added, gone = (_names(path, [f'--diff-filter={k}', old, tip], run) for k in 'AD')
    if added is None or gone is None:
        return 'cannot compare the two versions'
    rc, msg = run(['-C', path, 'read-tree', tip])       # the index only: which files are not as `tip` has them
    others = _names(path, [], run) if rc == 0 else None
    rc2, msg2 = run(['-C', path, 'read-tree', index])
    changed = _names(path, [], run) if rc2 == 0 else None
    if others is None or changed is None:
        return (msg if rc else msg2)[-300:] or 'cannot compare the files'
    bad = []
    for f in sorted(added - others - set(there)):
        full = os.path.join(path, f)
        try:
            if os.path.lexists(full):
                os.remove(full)
            folder = os.path.dirname(full)
            while not _same_dir(folder, path) and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)
        except OSError as e:
            bad.append(f'{f}: {e}')
    back = sorted(f for f in changed - set(there)
                  if not os.path.lexists(os.path.join(path, f)) or f not in others | gone)
    for i in range(0, len(back), 100):      # a Windows command line has a length limit
        rc, msg = run(['-C', path, 'checkout-index', '-f', '-q', '--'] + back[i:i + 100])
        if rc != 0:
            bad.append(msg[-200:])
    return '; '.join(bad)[:300] or None


def fast_forward(path, old, tip, run=_git, command=('merge', '--ff-only', '-q'), timeout=FOLLOW_TIMEOUT):
    """git `command` `tip` in the checkout at `path`, whose HEAD is `old`. -> (HEAD afterwards, None when it is `tip`,
    else what went wrong). A half-done one is taken back (undo_half). R21434: a member's clones move with it too
    (memberhome.move). R21439: and the main checkout (mergequeue._ff, publish), where the user may have staged changes."""
    rc, index = run(['-C', path, 'write-tree'])
    if rc != 0:             # e.g. a conflict still open there: git would refuse too, and it could not be put back
        return old, f'fast-forward to {tip[:7]} failed: {index[:400]}'
    new_files, edited, staged = (_names(path, a, run) for a in (['--diff-filter=A', old, tip], [old], ['--cached', old]))
    there = [f for f in new_files or () if os.path.lexists(os.path.join(path, f))]
    there += (edited or set()) | (staged or set())
    rc, msg = run(['-C', path, *command, tip], timeout=timeout)
    new = run(['-C', path, 'rev-parse', 'HEAD'])[1].strip()
    if rc == 0 and new == tip:
        return new, None
    why, left = f'fast-forward to {tip[:7]} failed: {msg[:400]}', None
    if new == old:
        left = ('cannot tell what was changed here before' if None in (new_files, edited, staged) else
                undo_half(path, old, tip, index.strip(), there, run))
    return new, why + (f'\nits half-done changes could not be taken back: {left}' if left else '')


def follow(repo, base, run=_git, pip=pip_install, cfg_path=None, isfile=os.path.isfile):
    """A merge train just landed `base` of `repo`: move the run copy there when it follows that repo and branch.
    -> None when there is no run copy or it follows something else; else {'status', 'path', 'old', 'new', 'files',
    'pip', 'output'}: status same | moved | one of PROBLEMS (nothing moved) | pinned (nor here: R19954, it went back
    from a bad version, rollback.py). Only local git: the fetch reads the repo's directory."""
    t = target(cfg_path, isfile)
    if not t or not os.path.exists(os.path.join(t['path'], '.git')):
        return None
    path = t['path']
    src = source(path, run)
    if not src:
        local = detached_from(path, repo, base, run)
        if not local:
            return None
        head = run(['-C', path, 'rev-parse', 'HEAD'])[1].strip()       # R18489: not moved, and the user is told
        return {'path': path, 'branch': base, 'files': 0, 'pip': None, 'status': 'detached', 'old': head,
                'output': f'HEAD detached at {head[:7]}; branch {local} tracks {base}'}
    if not _same_dir(src['repo'], repo) or src['branch'] != base:
        return None
    out = {'path': path, 'branch': base, 'files': 0, 'pip': None}
    rc, old = run(['-C', path, 'rev-parse', 'HEAD'])
    old = old.strip()
    if rc != 0 or not old:
        return dict(out, status='error', output=f'no HEAD: {old[-300:]}')
    out['old'] = old
    if rollback.pinned(path):       # R19954: this machine went back to its good version until the repair has merged
        return dict(out, status='pinned', new=old)
    track = f'refs/remotes/{src["remote"]}/{base}'
    rc, msg = run(['-C', path, 'fetch', '-q', src['remote'], f'+refs/heads/{base}:{track}'], timeout=FOLLOW_TIMEOUT)
    if rc != 0:
        return dict(out, status='fetch_failed', output=msg[-400:])
    rc, tip = run(['-C', path, 'rev-parse', track])
    tip = tip.strip()
    if rc != 0 or not tip:
        return dict(out, status='error', output=f'cannot read {track} after the fetch')
    out['new'] = tip
    if tip == old:
        return dict(out, status='same')
    rc, dirty = run(['-C', path, 'status', '--porcelain', '--untracked-files=no'])
    if rc != 0 or dirty.strip():
        return dict(out, status='dirty', output='\n'.join(dirty.strip().splitlines()[:10]))
    if run(['-C', path, 'merge-base', '--is-ancestor', old, tip])[0] != 0:
        rc, own = run(['-C', path, 'log', '--oneline', '-n5', f'{tip}..{old}'])
        return dict(out, status='diverged', output=own.strip()[-400:])
    rc, names = run(['-C', path, 'diff', '--name-only', old, tip])
    files = [f.strip() for f in names.splitlines() if f.strip()] if rc == 0 else []
    try:
        out['prompts'] = promptpack.before_program(path, tip)
    except promptpack.PackError as e:
        return dict(out, status='prompts_failed', output=str(e)[-400:])
    new, why = fast_forward(path, old, tip, run)
    if why:
        return dict(out, status='error', new=new, output=why)
    out.update(status='moved', files=len(files))
    if 'pyproject.toml' in files:
        ok, log = pip(t['python'], path)
        out.update(pip='ok' if ok else 'failed', output=None if ok else log)
    return out
