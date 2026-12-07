"""R9911 (R9902 step 2, its hook form per R9907): a closed card's recheck waits days for its count while later cards
may change the same files; nothing withdraws it but a hand `ab recheck cancel` (R9897), and the recheck card later
judges the old change by its old result (R9670). So a worker that reads or edits a file one of those still pending
rechecks' commits touched is told, in the file hook, which card's recheck
hangs on it and what it counts: then it can withdraw it, or say in its result that it changed its premise.
(The runtime adapter's file hook, file_knowledge.py, reads the map.)

The daemon writes the map when it starts an instance (save, from preclaim), so the hook only reads one JSON file:
`<runtime>/knowledge-hook/<instance>.rechecks.json` = {'repos': {name: checkout}, 'files': {'<repo>:<path>':
[{'id', 'title', 'recheck', 'on'}]}}. The files a commit touched come from `git show --name-only` in the repo's
checkout (a worktree's commits share its object store), cached per sha in `commit-files.json` next to it (a commit
never changes). Never raises: no map, no hint.
"""
import json
import os
import subprocess

from .board_text import item_rounds, recheck_set
from .knowhints import HOOK_STATE

CACHE = 'commit-files.json'
TEXT_MAX = 300          # characters of the recheck field shown per card


def recheck_text(it):
    """-> the recheck field of `it`'s latest round that names one (one line, cut to TEXT_MAX), else ''."""
    for f in reversed(item_rounds(it)):
        if recheck_set(f):
            v = ' '.join(str(f.get('recheck') or '').split())
            return v if len(v) <= TEXT_MAX else v[:TEXT_MAX - 1] + '…'
    return ''


def pending(items, skip=()):
    """-> the closed cards whose recheck is still to fire, have a recheck field and recorded commits, oldest
    first; `skip`: ids left out (the instance's own item)."""
    out = []
    for it in items.values():
        r = it.get('recheck')
        if (it.get('state') == 'done' and r and not r.get('fired') and it['id'] not in skip
                and it.get('commits') and recheck_text(it)):
            out.append(it)
    return sorted(out, key=lambda i: i.get('seq') or 0)


def _show(root, sha):
    """-> the paths commit `sha` touched (repo-relative, '/'), or None when git cannot tell."""
    from .gittrack import quiet_kw
    try:
        p = subprocess.run(['git', '-C', root, 'show', '--no-renames', '--name-only', '--format=', sha],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           encoding='utf-8', errors='replace', timeout=20, **quiet_kw())
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]


def _load(path):
    try:
        with open(path, encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _dump(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def file_map(items, repo_map, cache, skip=()):
    """-> {'<repo>:<path>': [{'id', 'title', 'recheck', 'on'}]} for the pending rechecks (pending()). `cache`
    ({sha: [paths]}) is read and filled in place. A commit in a repo not in `repo_map` (by its checkout or a
    `<repo>-wt-*` worktree of it) or one git cannot show is left out."""
    from . import knowledge as kn
    out = {}
    for it in pending(items, skip):
        row = {'id': it['id'], 'title': (it.get('title') or '')[:120], 'recheck': recheck_text(it),
               'on': list((it.get('recheck') or {}).get('on') or [])}
        for repo, cs in (it.get('commits') or {}).items():
            name = kn.path_to_anchor(os.path.join(repo, 'x'), repo_map).partition(':')[0]
            root = repo_map.get(name)
            if not root:
                continue
            for c in cs or ():
                sha = c[0] if isinstance(c, (list, tuple)) and c else c
                if not isinstance(sha, str) or not sha:
                    continue
                if sha not in cache:
                    got = _show(root, sha)
                    if got is None:
                        continue        # unknown here now; ask again next time
                    cache[sha] = got
                for rel in cache[sha]:
                    lst = out.setdefault(kn.norm_anchor(f'{name}:{rel}'), [])
                    if all(x['id'] != row['id'] for x in lst):
                        lst.append(row)
    return out


def path(runtime_dir, instance):
    inst = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in instance)[:100]
    return os.path.join(runtime_dir, HOOK_STATE, f'{inst}.rechecks.json')


def save(runtime_dir, instance, plan_dir, items, item_id=None):
    """Write the instance's map (file_map) for the file hook; none to write (no pending recheck on a known file)
    -> no file. Never raises."""
    try:
        from . import knowledge as kn
        p = path(runtime_dir, instance)
        if os.path.exists(p):
            os.remove(p)
        if not pending(items, (item_id,)):
            return
        repo_map = kn.repos(plan_dir)
        cpath = os.path.join(runtime_dir, HOOK_STATE, CACHE)
        cache = _load(cpath)
        n = len(cache)
        files = file_map(items, repo_map, cache, (item_id,))
        if len(cache) != n:
            _dump(cpath, cache)
        if files:
            _dump(p, {'item': item_id, 'repos': repo_map, 'files': files})
    except Exception:
        pass
