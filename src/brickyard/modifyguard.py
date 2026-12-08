"""R3580 (R3556, user answer R3567=A): where an instance may write files while the item it works on is not
authorized to modify what its family maintains (board.may_modify is False: `modify` explicitly False).

Authorization covers the project's own way of working (code, runbooks, MCP server code, the family's
skills), not its data and output. R3905 (user answers R3821=A, R3907=A): one list only, a Code blocklist. The
user's rule is that a project's code and its output never share a repo, so the earlier Data allowlist
(`data_dirs`) is gone. An unauthorized instance may not write inside the family's code repos (policy
`worktrees.*.repo`, the ⚙ drawer's Code, and `code_repos`, its Reference); everywhere else it may write.
`knowledge/` and `_scratch/` of the plan and family folder and the board's folder stay writable even if one of
them sits inside such a repo. The runtime adapter's file-write hook (the adapter's modify_guard.py) refuses the
rest. An instance whose items are all `modify` True or not stated is not touched at all.
R3994 (user authorized R3987's proposal): the blocklist is wider than the own family's Code.
- Every family's Code (`all_code_repos`, `family_dirs`): writing another family's code is refused too.
- What a family maintains outside code (`maintained_paths`): each family folder's `skills/` (R8245: `wiki.md`
  left the list with the Wiki playbook).
- The policy file that holds authorizations, worktrees and allow rules: ~/.config/brickyard/policy.json (an
  unauthorized item must not be able to grant itself rights). R4805: there is no per-family policy.json.
`same_repo_warnings` names the family's output places (plan folder, workdirs, `repos`) that sit inside one of its
Code repos: that breaks the rule, and the console's Code section shows it.

Which item: read from the board, never from anything the worker sets. Every item this instance ever claimed
counts (the claim events in board.jsonl), not only the one it holds now, so releasing or parking the item does
not lift the restriction; the user's grant (Board.grant: `modify` becomes True) does.
"""
import os

from .board import Board
from .board_base import may_modify

OPEN_SUBDIRS = ('knowledge', '_scratch')
MAINTAINED = ('skills',)   # R3994: in each family folder, not code but maintained (R4805: no policy.json)


def _norm(p):
    """One spelling per file: absolute, links and junctions resolved, case folded where the OS folds it."""
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def inside(path, root):
    """Is `path` the folder `root` or a file under it? Both already `_norm`ed."""
    return path == root or path.startswith(root.rstrip('\\/') + os.sep)


def unauthorized_items(board_dir, instance):
    """-> ids of the items this instance claimed (now or earlier) that may not modify, oldest first."""
    if not board_dir or not instance:
        return []
    b = Board(board_dir)
    if not b.exists():
        return []
    events = b.events()
    items = b.fold(events)
    mine = []
    for e in events:
        if e.get('op') == 'claim' and e.get('instance') == instance and e.get('id') not in mine:
            mine.append(e.get('id'))
    for it in items.values():       # a claim older than the last compaction: the folded item still names it
        if it['id'] not in mine and instance in (it.get('instance'), it.get('done_instance'),
                                                 (it.get('waiting') or {}).get('instance')):
            mine.append(it['id'])
    return [i for i in mine if i in items and not may_modify(items[i])]


def code_repos(family_dir):
    """-> the family's code checkouts: policy `worktrees.*.repo` (Code) and `code_repos` values (Reference)."""
    if not family_dir:
        return []
    from .daemon.policy import read_policy_raw
    try:
        raw = read_policy_raw(family_dir)
    except Exception:
        return []
    wts = raw.get('worktrees') if isinstance(raw.get('worktrees'), dict) else {}
    crs = raw.get('code_repos') if isinstance(raw.get('code_repos'), dict) else {}
    out = ([c['repo'] for c in wts.values() if isinstance(c, dict) and isinstance(c.get('repo'), str)]
           + [v for v in crs.values() if isinstance(v, str)])
    return [r for r in out if os.path.isabs(r)]


def reference_repos(family_dir):
    """R4096 (user answer R4099=A): every family's Reference checkouts (policy `code_repos` values that are not also
    a Code repo, `worktrees.*.repo`). A Reference is kept whole, as upstream has it: no instance writes into it,
    authorized or not. Cloning it, updating it (`git pull` / `fetch`) and deleting the whole folder stay open."""
    if not family_dir:
        return []
    from .daemon.policy import read_policy_raw
    refs, code = [], set()
    for d in family_dirs(family_dir):
        try:
            raw = read_policy_raw(d)
        except Exception:
            continue
        wts = raw.get('worktrees') if isinstance(raw.get('worktrees'), dict) else {}
        crs = raw.get('code_repos') if isinstance(raw.get('code_repos'), dict) else {}
        code |= {_norm(c['repo']) for c in wts.values() if isinstance(c, dict) and isinstance(c.get('repo'), str)}
        refs += [v for v in crs.values() if isinstance(v, str) and os.path.isabs(v)]
    out, seen = [], set()
    for r in refs:
        k = _norm(r)
        if k not in code and k not in seen:
            seen.add(k)
            out.append(r)
    return out


def reference_refusal(path, family_dir=None, cwd=None):
    """R4096: -> why a file write to `path` is refused because it is inside a Reference checkout, or ''. Holds for
    every instance, whatever its item's `modify` says."""
    if not path or not family_dir:
        return ''
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    full = _norm(path)
    ref = next((r for r in reference_repos(family_dir) if inside(full, _norm(r))), None)
    if ref is None:
        return ''
    return (f'[brickyard modify guard] this write to {path} is refused: it is inside the Reference repo '
            f'{ref.replace(chr(92), "/")}, which is kept whole as upstream has it, read-only for every instance '
            f'(authorized or not). Do not get around it with a shell command or a script. Put the change in your own '
            f'code outside it; to change the Reference itself the user must register it as Code first.')


def family_dirs(family_dir):
    """R3994: every family's folder: this one, its sibling folders that hold a board (`_board`), and the names in
    the global policy's `families` section (a family folder is `<plans root>/<name>`). Folders starting with `_`
    or `.` (archive, trash) are not families."""
    if not family_dir:
        return []
    from .daemon.policy import _read_layer, global_policy_path
    fam = os.path.abspath(family_dir)
    root = os.path.dirname(fam)
    names = []
    try:
        names += sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n, '_board')))
    except OSError:
        pass
    try:
        g = _read_layer(global_policy_path()).get('families')
        names += [n for n in (g if isinstance(g, dict) else {}) if isinstance(n, str)]
    except Exception:
        pass
    out = [fam]
    for n in names:
        d = os.path.join(root, n)
        if n[:1] not in ('_', '.') and _norm(d) not in {_norm(x) for x in out}:
            out.append(d)
    return out


def all_code_repos(family_dir):
    """R3994: the code checkouts of every family (`code_repos` of each of `family_dirs`), no duplicates."""
    out, seen = [], set()
    for d in family_dirs(family_dir):
        for r in code_repos(d):
            if _norm(r) not in seen:
                seen.add(_norm(r))
                out.append(r)
    return out


def maintained_paths(family_dir, plan_dir=None):
    """R3994: what a family maintains outside its code repos, closed like code: each family folder's (and the plan
    folder's) `skills/`, plus the policy file."""
    from . import knowledge as kn
    from .daemon.policy import global_policy_path
    dirs = list(dict.fromkeys(x for x in [plan_dir] + family_dirs(family_dir) if x))
    # R9083-2: <repo>/.brickyard/skills too; R11131-1: the knowledge repository's main checkout as well as the
    # card's knowledge worktree (home() under AB_KNOWLEDGE_HOME)
    homes = list(dict.fromkeys(dirs + [h for d in dirs for h in (kn.home(d), kn.knowledge_repo(d)) if h]))
    out = [os.path.join(d, m) for d in homes for m in MAINTAINED]
    g = global_policy_path()
    return out + ([g] if g else [])


def worktree_checkout(full, family_dir):
    """-> the instance worktree folder of one of the Code repos (any family's, R3994) that `full` (already
    `_norm`ed) is in, or None (daemon.worktrees: folder `<dir>/<name>`, `{short}` in the name is the per-instance
    part)."""
    for d in family_dirs(family_dir):
        hit = _worktree_checkout_of(full, d)
        if hit:
            return hit
    return None


def _worktree_checkout_of(full, family_dir):
    from .daemon.policy import read_policy_raw
    from .daemon.worktrees import config
    try:
        wts = read_policy_raw(family_dir).get('worktrees')
    except Exception:
        return None
    for wl in (wts if isinstance(wts, dict) else {}):
        try:
            c = config({'worktrees': wts}, None, wl)
        except Exception:
            continue
        if not c:
            continue
        root = _norm(c['dir'])
        if not full.startswith(root.rstrip('\\/') + os.sep):
            continue
        first = full[len(root.rstrip('\\/')) + 1:].split(os.sep, 1)[0]
        prefix = os.path.normcase(c['name'].split('{', 1)[0])
        if prefix and first.startswith(prefix):
            return os.path.join(c['dir'], first)
    return None


def open_roots(board_dir=None, family_dir=None, plan_dir=None):
    """-> the folders an unauthorized instance may write under even inside a code repo."""
    from . import knowledge as kn
    out = []
    for d in (plan_dir, family_dir):
        if d:
            out += [os.path.join(d, s) for s in OPEN_SUBDIRS]
            ch = kn.code_home(d)    # R9083-2: knowledge/ moved into <Code repo>/.brickyard stays open
            if ch:
                out.append(os.path.join(ch, kn.KNOWLEDGE_DIR))
    if board_dir:
        out.append(board_dir)
    return out


def refusal(path, board_dir, instance, family_dir=None, plan_dir=None, cwd=None):
    """-> why a file write to `path` by `instance` is refused, or '' when it may go ahead."""
    if not path:
        return ''
    ref = reference_refusal(path, family_dir, cwd)
    if ref:
        return ref
    ids = unauthorized_items(board_dir, instance)
    if not ids:
        return ''
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    full = _norm(path)
    kept = next((m for m in maintained_paths(family_dir, plan_dir) if inside(full, _norm(m))), None)
    if kept:
        where = f'it is {kept.replace(chr(92), "/")}, which a family maintains (skills, policy)'
    else:
        repo = (next((r for r in all_code_repos(family_dir) if inside(full, _norm(r))), None)
                or worktree_checkout(full, family_dir))
        if repo is None or any(inside(full, _norm(r)) for r in open_roots(board_dir, family_dir, plan_dir)):
            return ''
        where = f'it is inside the code repo {repo.replace(chr(92), "/")}'
    return (f'[brickyard modify guard] {", ".join(ids)} is not authorized to modify what this family maintains '
            f'(its code, runbooks, skills, policy), so this write to {path} is refused: {where}. Outside the '
            f'families\' code repos, skills and policy files you may write. Do not get around it with '
            f'a shell command or a script. Put the change you would make (file, what, why) in your explain or in a '
            f'question to the user; the user authorizes it by ticking Allow changes with the answer (or on a '
            f'Quote), and an authorized worker then makes it.')


def same_repo_warnings(family_dir, plan_dir=None):
    """R3905: the family's output places that sit inside one of its code repos, which breaks "code and output
    never share a repo". -> [{'path', 'repo', 'what'}]. Output places: the plan folder (and family folder), the
    instances' working folders (policy `workdir`, `workdirs`) and the repos `ab done` commits in (policy `repos`)."""
    if not family_dir:
        return []
    from .daemon.policy import read_policy_raw
    try:
        raw = read_policy_raw(family_dir)
    except Exception:
        return []
    places = [('plan folder', d) for d in dict.fromkeys(x for x in (plan_dir, family_dir) if x)]
    if isinstance(raw.get('workdir'), str):
        places.append(('workdir', raw['workdir']))
    for k in ('workdirs', 'repos'):
        v = raw.get(k)
        for wl, p in (v.items() if isinstance(v, dict) else ()):
            for q in (p if isinstance(p, list) else [p]):
                if isinstance(q, str):
                    places.append((f'{k}.{wl}', q))
    from . import knowledge as kn
    out = []
    for what, p in places:
        if not os.path.isabs(p):
            continue
        for r in code_repos(family_dir):
            # R9083-2: <repo>/.brickyard (knowledge, skills) is maintainer material pushed with the code, not output
            if inside(_norm(p), _norm(r)) and not inside(_norm(p), _norm(os.path.join(r, kn.HOME_DIR))):
                out.append({'path': p.replace('\\', '/'), 'repo': r.replace('\\', '/'), 'what': what})
                break
    return out
