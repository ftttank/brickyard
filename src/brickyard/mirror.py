"""`ab publish <mirror> --item <id>` (R8012, the user's R8002=A): push a renamed copy of a Code repo's base to a
public repo that shares none of its history (R7973: the project published under another name).

The mirror is set in the plan folder, `publish_mirrors.json` (it names private words, so it stays out of the code):
  {"<name>": {"source": "<Code repo folder name>", "url": "https://github.com/o/r.git", "branch": "main",
              "replace": [["old", "new"], ...],   # in that order, in every text file's bytes and in every path
              "edits": [{"path": "...", "old": "...", "new": "..."}],   # after replace: the target's own wording
              "keep": ["LICENSE"],                # these paths are taken from the target's tip as they are
              "forbid": ["old", ...],             # case-insensitive: none may be left in any path or text file
              "exclude": ["dir/", "file"],        # source paths (a trailing / = the folder) left out of the mirror
              "allow": ["file"],                  # mirrored files the forbid scan skips (deliberate old-name code)
              # .brickyard/ (the repo's private board/knowledge, R9083-1) is always excluded; any left -> refused
              "author": "Name <noreply address>", "message": "Sync with upstream {sha}"}}
What it does, all with plumbing in the source repo (no checkout or index of it is touched):
fetch the target branch into refs/ab-mirror/<name>/<branch>; read base's tree; replace in paths and text files
(a file with a NUL byte is binary, left as is); apply the edits (an edit whose old text is gone refuses: the
source changed, fix the config); take the keep paths from the target; write the tree with a throw-away index.
Same tree as the target -> nothing to push. Else scan it (home path and email as `ab publish`, plus every forbid
word in paths and text), make one commit on the target tip with the config's author, and push it plainly (never
forced; the remote refuses a non-fast-forward). The first upload of a branch stays the user's, by hand.
"""
import json
import os
import subprocess
import tempfile

from .publish import CLOUD_URL, Refused, change_repos, git, private_patterns, scan_tree
from .winproc import quiet_kw

CONFIG = 'publish_mirrors.json'
# R9083-1: the private board/knowledge folder a Code repo may hold; never mirrored, whatever the config says.
PRIVATE_DIR = '.brickyard'
ALWAYS_EXCLUDE = (PRIVATE_DIR + '/',)


def mirrors(plan_dir):
    """-> {name: config} from the plan folder's publish_mirrors.json ({} when there is none)."""
    p = os.path.join(plan_dir, CONFIG)
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, encoding='utf-8') as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        raise Refused(f'{CONFIG}: cannot read it ({e})')
    return cfg if isinstance(cfg, dict) else {}


def git_bytes(repo, *args, input=None, timeout=180):
    """git with bytes in and out (file contents)."""
    e = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never')
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, timeout=timeout, env=e, input=input,
                       **quiet_kw())
    return p.returncode, p.stdout, p.stderr.decode('utf-8', 'replace')


def rename(text, pairs):
    for old, new in pairs:
        text = text.replace(old, new)
    return text


def ls_tree(repo, rev, run=git):
    """-> [(mode, type, sha, path)] of every entry under rev."""
    rc, out, err = run(repo, 'ls-tree', '-r', '-z', '--full-tree', rev)
    if rc != 0:
        raise Refused(f'ls-tree {rev} failed: {err.strip()}')
    rows = []
    for e in out.split('\0'):
        if e:
            meta, path = e.split('\t', 1)
            mode, typ, sha = meta.split()
            rows.append((mode, typ, sha, path))
    return rows


def read_blobs(repo, shas):
    """-> {sha: bytes} via one cat-file --batch."""
    shas = list(dict.fromkeys(shas))
    if not shas:
        return {}
    rc, out, err = git_bytes(repo, 'cat-file', '--batch', input=('\n'.join(shas) + '\n').encode())
    if rc != 0:
        raise Refused(f'cat-file failed: {err.strip()}')
    blobs, i = {}, 0
    for sha in shas:
        nl = out.index(b'\n', i)
        head = out[i:nl].split()
        size = int(head[2])
        blobs[sha] = out[nl + 1:nl + 1 + size]
        i = nl + 1 + size + 1
    return blobs


def write_blobs(repo, contents, tmp):
    """-> [sha] of contents (bytes), written as blobs with one hash-object call, no filters."""
    if not contents:
        return []
    paths = []
    for n, data in enumerate(contents):
        p = os.path.join(tmp, f'b{n}')
        with open(p, 'wb') as fh:
            fh.write(data)
        paths.append(p)
    rc, out, err = git_bytes(repo, 'hash-object', '-w', '--no-filters', '--stdin-paths',
                             input=('\n'.join(paths) + '\n').encode('utf-8'))
    if rc != 0:
        raise Refused(f'hash-object failed: {err.strip()}')
    shas = out.decode().split()
    if len(shas) != len(contents):
        raise Refused('hash-object gave the wrong number of blobs')
    return shas


def build_tree(repo, ltip, rtip, cfg, run=git):
    """-> the sha of the mirrored tree of ltip (see the module doc)."""
    pairs = [(a, b) for a, b in cfg.get('replace') or []]
    bpairs = [(a.encode('utf-8'), b.encode('utf-8')) for a, b in pairs]
    keep = set(cfg.get('keep') or [])
    exclude = list(ALWAYS_EXCLUDE) + list(cfg.get('exclude') or [])
    edits = {}
    for e in cfg.get('edits') or []:
        edits.setdefault(e['path'], []).append((e['old'], e['new']))
    src = ls_tree(repo, ltip, run)
    blobs = read_blobs(repo, [sha for mode, typ, sha, _ in src if typ == 'blob'])
    rows, changed = [], []                     # rows: [mode, sha or None, path]; changed: (row index, bytes)
    for mode, typ, sha, path in src:
        if any(path == e or (e.endswith('/') and path.startswith(e)) for e in exclude):
            continue
        new_path = rename(path, pairs)
        if new_path in keep:
            continue
        if typ == 'blob':
            data = blobs[sha]
            new = data if b'\0' in data[:8000] else rename(data, bpairs)
            for old, rep in edits.pop(new_path, []):
                text = new.decode('utf-8')
                if old not in text:
                    raise Refused(f'mirror edit for {new_path}: {old!r} is no longer in the source; '
                                  f'update {CONFIG}. Nothing pushed')
                new = text.replace(old, rep).encode('utf-8')
            if new != data:
                changed.append((len(rows), new))
        rows.append([mode, sha, new_path])
    if edits:
        raise Refused(f'mirror edit for a file not in the source: {sorted(edits)}; update {CONFIG}. Nothing pushed')
    if keep:
        rows += [[mode, sha, path] for mode, typ, sha, path in ls_tree(repo, rtip, run) if path in keep]
    with tempfile.TemporaryDirectory() as tmp:
        for (i, _), sha in zip(changed, write_blobs(repo, [d for _, d in changed], tmp)):
            rows[i][1] = sha
        idx = os.path.join(tmp, 'index')
        info = ''.join(f'{m} {s}\t{p}\0' for m, s, p in rows)
        rc, _, err = run(repo, 'update-index', '-z', '--index-info', input=info, env={'GIT_INDEX_FILE': idx})
        if rc != 0:
            raise Refused(f'update-index failed: {err.strip()}')
        rc, tree, err = run(repo, 'write-tree', env={'GIT_INDEX_FILE': idx})
        if rc != 0:
            raise Refused(f'write-tree failed: {err.strip()}')
    return tree.strip()


def scan_forbidden(repo, tree, words, run=git, allow=()):
    """-> up to 20 hits of the forbid words (case-insensitive) in the tree's paths and text files; the files in
    allow (mirrored paths) are not scanned."""
    if not words:
        return []
    low = [w.lower() for w in words]
    hits = [f'path: {p}' for _, _, _, p in ls_tree(repo, tree, run)
            if p not in allow and any(w in p.lower() for w in low)]
    return (hits + scan_tree(repo, tree, words, run, skip=allow))[:20]


def private_paths(repo, tree, run=git):
    """-> up to 20 paths of the tree inside a .brickyard/ folder (at any depth): R9083-1, they must not go public."""
    return [p for _, _, _, p in ls_tree(repo, tree, run) if PRIVATE_DIR in p.split('/')[:-1]][:20]


def publish_mirror(plan_dir, name, cfg, item_id, dry_run=False, run=git, home=None):
    """-> a one-paragraph report. The item checks are done by publish.publish before it calls this."""
    source = cfg.get('source')
    repos = change_repos(plan_dir)
    if source not in repos:
        raise Refused(f'mirror {name}: its source {source!r} is not one of this family\'s Code repos')
    repo, base = repos[source]
    url, branch = cfg.get('url') or '', cfg.get('branch') or 'main'
    if not CLOUD_URL.match(url):
        raise Refused(f'mirror {name}: url is not a cloud URL ({url or "none"})')
    ref = f'refs/ab-mirror/{name}/{branch}'
    rc, _, err = run(repo, 'fetch', '-q', url, f'+refs/heads/{branch}:{ref}')
    if rc != 0:
        raise Refused(f'git fetch {url} {branch} failed (the first upload of a branch is the user\'s, by hand): '
                      f'{err.strip()[-400:]}')
    rtip = run(repo, 'rev-parse', '--verify', ref)[1].strip()
    rc, ltip, err = run(repo, 'rev-parse', '--verify', f'{base}^{{commit}}')
    ltip = ltip.strip()
    if rc != 0:
        raise Refused(f'no local {base} in {source}: {err.strip()}')
    tree = build_tree(repo, ltip, rtip, cfg, run)
    left = private_paths(repo, tree, run)
    if left:
        raise Refused(f'mirror {name}: the mirrored tree still has {PRIVATE_DIR}/ files (private, never public), '
                      'nothing pushed:\n  ' + '\n  '.join(left))
    if tree == run(repo, 'rev-parse', f'{rtip}^{{tree}}')[1].strip():
        return f'{name}: {url} {branch} already has the files of {source} {base} ({ltip[:7]}) renamed; nothing to push'
    hits = scan_tree(repo, tree, private_patterns(repo, home, run), run)
    if hits:
        raise Refused(f'privacy scan found {len(hits)}+ hit(s) of the home path / email, nothing pushed:\n  '
                      + '\n  '.join(hits))
    hits = scan_forbidden(repo, tree, cfg.get('forbid') or [], run, allow=tuple(cfg.get('allow') or ()))
    if hits:
        raise Refused(f'{len(hits)}+ forbidden word(s) left after renaming, nothing pushed:\n  ' + '\n  '.join(hits))
    stat = run(repo, 'diff', '--shortstat', rtip, tree)[1].strip() or 'no file changes'
    who = cfg.get('author') or ''
    if '<' not in who:
        raise Refused(f'mirror {name}: author must be "Name <email>" (a noreply address)')
    nm, em = who.split('<', 1)
    env = {'GIT_AUTHOR_NAME': nm.strip(), 'GIT_AUTHOR_EMAIL': em.strip(' >'),
           'GIT_COMMITTER_NAME': nm.strip(), 'GIT_COMMITTER_EMAIL': em.strip(' >')}
    msg = (cfg.get('message') or 'Sync with upstream {sha}').format(sha=ltip[:7])
    rc, sha, err = run(repo, 'commit-tree', tree, '-p', rtip, '-m', msg, env=env)
    sha = sha.strip()
    if rc != 0 or not sha:
        raise Refused(f'commit-tree failed: {err.strip()}')
    what = (f'{source} {base} {ltip[:7]} renamed -> {url} {branch} (was {rtip[:7]}), one commit {sha[:7]} '
            f'"{msg}"; {stat}; privacy and forbidden-word scans clean')
    if dry_run:
        files = run(repo, 'diff', '--name-status', rtip, tree)[1].splitlines()
        return ('dry run, nothing pushed: would push ' + what + ':\n  ' + '\n  '.join(files[:40])
                + (f'\n  … and {len(files) - 40} more' if len(files) > 40 else ''))
    rc, _, err = run(repo, 'push', url, f'{sha}:refs/heads/{branch}')   # never --force / +refspec
    if rc != 0:
        raise Refused(f'git push failed (not forced; nothing changed on {url}): {err.strip()[-600:]}')
    run(repo, 'update-ref', ref, sha)
    return 'pushed ' + what
