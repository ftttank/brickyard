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

R16901 (R16888-7): an item with `modify: prompts` (promptscope: a review of the prompts, and the fixes it sets off)
is in between: its instance may write this plan's `skills/` and, in the engine's code repo, the prompts and tests; the
rest of every code repo, other families' skills, the policy file, the two configs and the user's preferences stay
closed (prompt_refusal).

R17510: the git commands that change a repo are judged here too, at the call (git_refusal): in a Reference for every
instance, in the code repos for an unauthorized one. Before, the adapter spelled them out as deny rules, one per repo,
verb and shell, and the agent CLI began to copy that list into every instance's context. Unlike a file write, a git
write whose answer cannot be had (the board does not answer, the policy cannot be read) is refused: the list it
replaces did not depend on either at the call.

R20551 (user answer A): a worker that has its own git worktree changes code only there, whatever its item's `modify`
says: a file write or a git change in a Code repo's main checkout or another instance's worktree is refused
(outside_refusal, outside_git_refusal). Only what is certain: no worktree, or a folder that cannot be told, lets it
through.
"""
import os
import re

from . import promptscope
from .board import Board
from .board_base import may_modify
from .gitcmd import GIT_WRITE, commands, git_call, git_writes
from .prompttext import texts

TEXT = texts(__file__)
OPEN_SUBDIRS = ('knowledge', '_scratch')
MAINTAINED = ('skills',)   # R3994: in each family folder, not code but maintained (R4805: no policy.json)


def _norm(p):
    """One spelling per file: absolute, links and junctions resolved, case folded where the OS folds it."""
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def inside(path, root):
    """Is `path` the folder `root` or a file under it? Both already `_norm`ed."""
    return path == root or path.startswith(root.rstrip('\\/') + os.sep)


def limits(board_dir, instance, remote=None):
    """-> {'unauthorized': ids of the items this instance claimed (now or earlier) that may not modify, 'prompts':
    those that may change only prompts (R16901)}, oldest first; {} when neither or unknown. R14520:
    `remote` = an AB_REMOTE file (a member's instance): the board is the host's, asked over its API (the host runs
    board_limits on its board for the file's instance); a host that cannot answer lets the write through,
    as a board that cannot be read does."""
    from . import boardclient, remote as rm
    try:
        return _ask_limits(board_dir, instance, remote)
    except (rm.RemoteError, boardclient.BoardError):   # it cannot answer: let the write through (as for no board)
        return {}


def _ask_limits(board_dir, instance, remote=None):
    """limits, but a board that cannot answer raises RemoteError / BoardError."""
    if remote:
        from . import remote as rm
        cfg = rm.load(remote)
        if not cfg:
            raise rm.RemoteError(f'cannot read {remote}', 2)
        return rm.guard_facts(cfg)
    if not board_dir or not instance:
        return {}
    from . import boardclient     # R14784: the owner's board too is asked through its board service
    return boardclient.guard(board_dir, instance)


def unauthorized_items(board_dir, instance, remote=None):
    """-> limits' 'unauthorized' ids."""
    return list(limits(board_dir, instance, remote).get('unauthorized') or [])


def board_limits(board_dir, instance):
    """limits read from the board files themselves (the board service's side: memberwork.guard_rows)."""
    none = {'unauthorized': [], 'prompts': []}
    if not board_dir or not instance:
        return none
    b = Board(board_dir)
    if not b.exists():
        return none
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
    mine = [i for i in mine if i in items]
    return {'unauthorized': [i for i in mine if not may_modify(items[i])],
            'prompts': [i for i in mine if items[i].get('modify') == promptscope.PROMPTS]}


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
    return TEXT('reference', path=path, ref=ref.replace(chr(92), "/"))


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
    from .daemon.policy import global_policy_path
    out = [os.path.join(d, m) for d in _homes([plan_dir] + family_dirs(family_dir)) for m in MAINTAINED]
    g = global_policy_path()
    return out + ([g] if g else [])


def _homes(dirs):
    """-> `dirs` (family / plan folders; None left out) and where each keeps its knowledge/ and skills/: the
    knowledge repository's main checkout as well as the card's knowledge worktree (R11131-1: home() under
    AB_KNOWLEDGE_HOME)."""
    from . import knowledge as kn
    dirs = [d for d in dirs if d]
    return list(dict.fromkeys(dirs + [h for d in dirs for h in (kn.home(d), kn.knowledge_repo(d)) if h]))


def prompt_refusal(full, family_dir, plan_dir=None, board_dir=None):
    """R16901: -> where `full` (`_norm`ed) is when an instance held to the prompts (`modify: prompts`) may not write
    there, or ''."""
    from . import userprefs
    from .daemon.policy import APPROVAL_FILE
    from .guardrails import SPEC_FILE
    from .knowledge import HOME_DIR
    own = _homes([plan_dir, family_dir])
    if any(inside(full, _norm(os.path.join(h, m))) for h in own for m in MAINTAINED):
        return ''
    users = [os.path.join(h, *sub, f) for h in own for sub in ((), (HOME_DIR,)) for f in (SPEC_FILE, APPROVAL_FILE)]
    if any(full == _norm(p) for p in users + [userprefs.path()]):
        return TEXT('prompts.users-own')
    kept = next((m for m in maintained_paths(family_dir, plan_dir) if inside(full, _norm(m))), None)
    if kept:
        return TEXT('prompts.kept', kept=kept.replace(chr(92), "/"))
    root = next((r for r in all_code_repos(family_dir) if inside(full, _norm(r))), None) \
        or worktree_checkout(full, family_dir)
    if root is None or any(inside(full, _norm(r)) for r in open_roots(board_dir, family_dir, plan_dir)):
        return ''
    if not promptscope.outside(root, [os.path.relpath(full, _norm(root))]):
        return ''
    return TEXT('prompts.other-code', root=root.replace(chr(92), "/"))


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
    out = []
    for d in (plan_dir, family_dir):
        if d:
            out += [os.path.join(d, s) for s in OPEN_SUBDIRS]
    if board_dir:
        out.append(board_dir)
    return out


def refusal(path, board_dir, instance, family_dir=None, plan_dir=None, cwd=None, remote=None):
    """-> why a file write to `path` by `instance` is refused, or '' when it may go ahead (`remote`: see
    unauthorized_items)."""
    if not path:
        return ''
    ref = reference_refusal(path, family_dir, cwd)
    if ref:
        return ref
    held = limits(board_dir, instance, remote)
    ids, prompts = list(held.get('unauthorized') or []), list(held.get('prompts') or [])
    if not ids and not prompts:
        return ''
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    full = _norm(path)
    if not ids:
        where = prompt_refusal(full, family_dir, plan_dir, board_dir)
        return where and TEXT('refusal.prompts', ids=", ".join(prompts),
                              files=", ".join(promptscope.PROMPT_FILES + promptscope.TEST_FILES),
                              path=path, where=where)
    kept = next((m for m in maintained_paths(family_dir, plan_dir) if inside(full, _norm(m))), None)
    if kept:
        where = TEXT('refusal.where-kept', kept=kept.replace(chr(92), "/"))
    else:
        repo = (next((r for r in all_code_repos(family_dir) if inside(full, _norm(r))), None)
                or worktree_checkout(full, family_dir))
        if repo is None or any(inside(full, _norm(r)) for r in open_roots(board_dir, family_dir, plan_dir)):
            return ''
        where = TEXT('refusal.where-code', repo=repo.replace(chr(92), "/"))
    return TEXT('refusal', ids=", ".join(ids), path=path, where=where)


def _git_dir(parts, cwd):
    """-> the folder `git -C <part> -C <part>` acts on, `_norm`ed ([]: the current folder)."""
    out = cwd or os.getcwd()
    for p in parts:
        if os.name == 'nt':     # Git Bash's spelling of a drive: /c/Users
            p = re.sub(r'^/([A-Za-z])(?=/|$)', r'\1:', p)
            p = p + '/' if p.endswith(':') else p
        out = os.path.join(out, os.path.expanduser(p))
    return _norm(out)


def git_refusal(command, powershell, board_dir, instance, family_dir=None, plan_dir=None, cwd=None, remote=None,
                worktrees=()):
    """R17510: -> why a shell command is refused because a git call in it (gitcmd.git_writes) changes a repo this
    instance may not change, or ''.
    - Every instance: a Reference checkout (R4096).
    - An instance that claimed an unauthorized item (R3580, R3994): every family's code repos and their worktrees,
      and the instance's own (`worktrees`: its checkout and the repo it came from); and git that names no repo.
      The plan and family folders and the knowledge repositories stay open.
    Cannot be told (board, policy): refused, the text says to try again."""
    if 'git' not in (command or '').lower():
        return ''
    try:
        calls = git_writes(command, powershell)
        if not calls:
            return ''
        if family_dir:
            from .daemon.policy import read_policy_raw
            read_policy_raw(family_dir)     # raises when the file is broken; the lists below would be empty
        refs = [(r, _norm(r)) for r in reference_repos(family_dir)]
        own = [_norm(d) for d in _homes([plan_dir, family_dir])]
        code = None
        closed = None
        for verb, dirs in calls:
            targets = [_git_dir(d, cwd) for d in dirs or [[]]]
            ref = next((r for r, k in refs if any(inside(t, k) for t in targets)), None)
            if ref:
                return TEXT('git.reference', verb=verb, ref=ref.replace(chr(92), "/"))
            if closed:
                continue
            if not dirs:
                closed = (verb, TEXT('git.no-repo'))
                continue
            if code is None:
                code = [(r, _norm(r)) for r in all_code_repos(family_dir) + [w for w in worktrees if w]]
            for t in targets:
                if any(inside(t, d) for d in own):
                    continue
                repo = next((r for r, k in code if inside(t, k)), None) or worktree_checkout(t, family_dir)
                if repo:
                    closed = (verb, TEXT('refusal.where-code', repo=repo.replace(chr(92), "/")))
                    break
        if not closed:
            return ''
        ids = list(_ask_limits(board_dir, instance, remote).get('unauthorized') or [])
    except Exception as e:
        return TEXT('git.unknown', error=f'{type(e).__name__}: {e}'[:200])
    return ids and TEXT('git.refusal', ids=", ".join(ids), verb=closed[0], where=closed[1]) or ''


def _shown(p):
    return p.replace(chr(92), "/")


def _elsewhere(full, family_dir, plan_dir, worktree):
    """R20551: -> (root, main) of the checkout `full` (`_norm`ed) is in that is not this worker's to change: a Code
    repo's main checkout (main True) or another instance's worktree (False), of any family; None when it is in
    neither, in the worker's own worktree, or in its plan / family folder or knowledge repository."""
    if any(inside(full, _norm(d)) for d in [worktree] + _homes([plan_dir, family_dir])):
        return None
    other = worktree_checkout(full, family_dir)
    if other:
        return other, False
    refs = {_norm(r) for r in reference_repos(family_dir)}
    root = next((r for r in all_code_repos(family_dir) if _norm(r) not in refs and inside(full, _norm(r))), None)
    return (root, True) if root else None


def outside_refusal(path, family_dir=None, plan_dir=None, cwd=None, worktrees=()):
    """R20551 (user answer A): -> why a file write to `path` by a worker that has its own worktree (`worktrees`: it
    and the repo it came from) is refused, or ''. Whatever its item's `modify` says. A file git ignores in a main
    checkout stays open: it is no code change and no worktree has it (a game's installed files, local config)."""
    worktree = next(iter(worktrees or ()), None)
    if not path or not worktree or not family_dir:
        return ''
    full = _norm(path if os.path.isabs(path) else os.path.join(cwd or os.getcwd(), path))
    hit = _elsewhere(full, family_dir, plan_dir, worktree)
    if not hit:
        return ''
    root, main = hit
    if main:
        from .daemon.worktrees import git
        rc, _ = git(['-C', root, 'check-ignore', '-q', '--', full], timeout=10)
        if rc != 1:         # 0: ignored; else git cannot tell: let it through, as the file guard does
            return ''
    return TEXT('outside.file', path=path, root=_shown(root), main=main, worktree=_shown(worktree))


_CD = {'cd', 'chdir', 'pushd', 'sl', 'set-location', 'push-location'}
_CD_BACK = {'popd', 'pop-location'}


def _git_places(command, powershell, cwd):
    """-> [(verb, folder)] of the git calls in `command` that change a repo, the folder `_norm`ed. Follows a plain
    `cd <dir>`; a call whose folder cannot be told for certain (a variable, a relative path after a `cd` that cannot
    be followed) is left out. The verb must match whole: `merge-base` changes nothing."""
    out, here = [], cwd or os.getcwd()
    plain = '(' not in command      # a subshell's `cd` ends with it, and commands() does not say where that is
    for w in commands(command, powershell):
        prog = w[0].lower()
        if prog in _CD or prog in _CD_BACK:
            ok = plain and prog in _CD and len(w) == 2 and w[1] != '-' and '$' not in w[1]
            here = _git_dir([w[1]], here) if ok and (here or _rooted(w[1])) else None
            continue
        call = git_call(w)
        if not call or call[0] not in GIT_WRITE:
            continue
        for d in call[1] or [[]]:
            if not any('$' in p for p in d) and (here or (d and _rooted(d[0]))):
                out.append((call[0], _git_dir(d, here)))
    return out


def _rooted(p):
    return bool(re.match(r'[/\\~]|[A-Za-z]:', p))


def outside_git_refusal(command, powershell, family_dir=None, plan_dir=None, cwd=None, worktrees=()):
    """R20551: outside_refusal for the git calls of a shell command. Open: `git merge` in the main checkout the
    worktree came from, in a family without a merge queue (there the worker lands its own branch)."""
    worktree, repo = (tuple(worktrees or ()) + (None, None))[:2]
    if not worktree or not family_dir or 'git' not in (command or '').lower():
        return ''
    for verb, folder in _git_places(command, powershell, cwd):
        hit = _elsewhere(folder, family_dir, plan_dir, worktree)
        if not hit:
            continue
        if verb == 'merge' and repo and hit[1] and inside(folder, _norm(repo)) and not _merge_queue(family_dir):
            continue
        return TEXT('outside.git', verb=verb, root=_shown(hit[0]), main=hit[1], worktree=_shown(worktree))
    return ''


def _merge_queue(family_dir):
    from .daemon.policy import DEFAULT_POLICY, read_policy_raw
    return bool(read_policy_raw(family_dir).get('merge_queue', DEFAULT_POLICY['merge_queue']))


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
    out = []
    for what, p in places:
        if not os.path.isabs(p):
            continue
        for r in code_repos(family_dir):
            if inside(_norm(p), _norm(r)):
                out.append({'path': p.replace('\\', '/'), 'repo': r.replace('\\', '/'), 'what': what})
                break
    return out
