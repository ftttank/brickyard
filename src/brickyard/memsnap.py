"""Periodic git snapshots of agent memory directories (R1172, user decision R1124 = B+b).

One local repository at `root` (the adapter's projects folder, set in its runtime) versions every `<project>/memory/` folder under
it and nothing else: conversation transcripts and everything else in the project folders stay out. The daemon runs
`snapshot()` itself (policy memory_snapshot_every), so neither instances nor interactive sessions have to remember to
commit, and no instance needs git rights on the home config.

What it does, and only this: `git init` (first time) + the .gitignore below, `git add -A`, a check that every staged
path is `.gitignore` or `<dir>/memory/...`, then `git commit -m "memory snapshot <date>"`. If any staged path is
anything else the index is reset and nothing is committed. No remote, no push, memory files are never modified.
"""
import os
import re
import subprocess
import time

from .winproc import quiet_kw

# Ignore everything at the top, re-include the project folders, ignore everything inside them, re-include memory/.
# Git never descends into an ignored folder, so transcripts are not even scanned.
GITIGNORE = ('# brickyard memory snapshots (R1172): only <project>/memory/** is versioned\n'
             '/*\n'
             '!/.gitignore\n'
             '!/*/\n'
             '/*/*\n'
             '!/*/memory/\n')
ALLOWED_RE = re.compile(r'^(\.gitignore|[^/]+/memory/.+)$')
GIT_ENV_DROP = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY', 'GIT_COMMON_DIR',
                'GIT_NAMESPACE', 'GIT_PREFIX')
IDENT = ['-c', 'user.name=brickyard memory snapshot', '-c', 'user.email=brickyard@localhost']


class SnapshotError(Exception):
    pass


def _git(root, *args, check=True):
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV_DROP}
    p = subprocess.run(['git', '-C', root] + list(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', timeout=120, env=env,
                       **quiet_kw())
    if check and p.returncode != 0:
        raise SnapshotError(f'git {" ".join(args[:2])}: {(p.stderr or p.stdout).strip()[:300]}')
    return p


def _same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def fingerprint(root):
    """R14207 (R14145-2): a digest of what a snapshot would version (<root>/*/memory/**: each file's path, size and
    mtime), read with stat only; the daemon skips the snapshot (and its git runs) while it is unchanged. '' when
    root is missing."""
    import hashlib
    if not os.path.isdir(root):
        return ''
    h = hashlib.sha1()
    try:
        projects = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return ''
    for p in projects:
        if p.name.startswith('.') or not p.is_dir():
            continue
        mem = os.path.join(p.path, 'memory')
        for d, dirs, files in os.walk(mem):
            dirs.sort()
            for f in sorted(files):
                fp = os.path.join(d, f)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                h.update(f'{os.path.relpath(fp, root)}\0{st.st_size}\0{st.st_mtime_ns}\n'.encode('utf-8', 'replace'))
    return h.hexdigest()


def snapshot(root, now=None):
    """One snapshot of `root`. Returns {'status': 'missing'|'unchanged'|'committed'|'refused', ...}; raises
    SnapshotError when git fails. 'refused' = something other than memory files got staged: index reset."""
    if not os.path.isdir(root):
        return {'status': 'missing', 'root': root}
    created = False
    if not os.path.isdir(os.path.join(root, '.git')):
        # never fall through to an enclosing repository: our own repo at root or nothing
        _git(root, 'init', '-q')
        created = True
    top = _git(root, 'rev-parse', '--show-toplevel').stdout.strip()
    if not _same(top, root):
        raise SnapshotError(f'{root} resolves to repository {top}, not its own')
    gi = os.path.join(root, '.gitignore')
    if not os.path.exists(gi):
        with open(gi, 'w', encoding='utf-8', newline='\n') as f:
            f.write(GITIGNORE)
    _git(root, 'add', '-A')
    staged = [s for s in _git(root, '-c', 'core.quotepath=false', 'diff', '--cached', '--name-only')
              .stdout.splitlines() if s.strip()]
    if not staged:
        return {'status': 'unchanged', 'root': root, 'created': created}
    bad = [s for s in staged if not ALLOWED_RE.match(s)]
    if bad:
        has_head = _git(root, 'rev-parse', '--verify', '-q', 'HEAD', check=False).returncode == 0
        if has_head:
            _git(root, 'reset', '-q')
        else:
            _git(root, 'read-tree', '--empty')
        return {'status': 'refused', 'root': root, 'bad': bad[:20], 'n_bad': len(bad), 'n': len(staged)}
    label = time.strftime('%Y-%m-%d %H:%M', time.localtime(now if now is not None else time.time()))
    _git(root, *IDENT, 'commit', '-q', '-m', f'memory snapshot {label}')
    sha = _git(root, 'rev-parse', '--short', 'HEAD').stdout.strip()
    return {'status': 'committed', 'root': root, 'created': created, 'n': len(staged), 'sha': sha}
