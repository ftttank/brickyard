"""R11131-1: every card writes knowledge on its own branch of the family's knowledge repository; the daemon merges
it into the repository's main checkout when the card takes effect.

The knowledge repository (`<plan folder>/.brickyard`, knowledge.knowledge_repo, R11095-1) has no merge train and no
tests. What it needed was the time a card's knowledge lands: a code card wrote knowledge at done about code that
waited for the train (or was cancelled), so knowledge described code master did not have (R11072, R11074, R11083).

- start: the card the daemon claims for an instance gets `card/<id>` and its worktree `<plan folder>/_runtime/kwt/
  <id>` (`ensure`); every card, a Plan or question card too: writing knowledge needs no permission to change code.
  The instance gets it as AB_KNOWLEDGE_HOME, which knowledge.home reads, so its brief, hooks and `ab plan
  knowledge` all name that folder. A later instance on the same card (a successor, a steal) gets the same one.
- takes effect (`plan` / `land`): a card with no code to land (no `merge` record) when it is done; a code card when
  its merge record is `merged`, which the one rule of R11095-4 sets (merging its commits into base would change
  nothing). What its worktree holds uncommitted is committed for it first. A cancelled card's branch is thrown
  away. A done card whose code still waits (pending, failed, dropped) keeps its branch.
- the main checkout has one writer, the daemon (this, reconcile, the push thread's merge with the cloud), so no
  new lock: `land` takes the repository's own base lock (knowledge.commit_lock) the push thread takes too. A merge
  that conflicts is undone and goes to the family as ONE knowledge-only card (no code permission) per card.
"""
import os

from .. import knowcheck
from .. import knowledge as kn
from . import worktrees

LAND, DROP, WAIT = 'land', 'drop', 'wait'


def ensure(plan_dir, iid, run=worktrees.git):
    """-> card `iid`'s knowledge worktree (posix), made from the repository's branch when missing (its branch
    `card/<iid>` when it is left from an earlier instance); '' without a knowledge repository. Raises RuntimeError
    when git refuses."""
    repo = kn.knowledge_repo(plan_dir)
    if not repo or not iid:
        return ''
    have = kn.card_home(plan_dir, iid)
    if have:
        return have
    path = kn.card_path(plan_dir, iid)
    br = kn.CARD_BRANCH + iid
    run(['-C', repo, 'worktree', 'prune'])      # a folder deleted by hand: git's record of it goes first
    rc, _ = run(['-C', repo, 'rev-parse', '--verify', '-q', 'refs/heads/' + br])
    args = ['worktree', 'add', path, br] if rc == 0 else ['worktree', 'add', '-b', br, path, kn.repo_branch(repo)]
    rc, out = run(['-C', repo] + args)
    if rc != 0:
        raise RuntimeError(f'git worktree add {path} failed: {out[-300:]}')
    return path


def branches(repo, run=worktrees.git):
    """-> [card id] of every `card/<id>` branch of the knowledge repository (None when git fails)."""
    rc, out = run(['-C', repo, 'for-each-ref', '--format=%(refname:short)', 'refs/heads/' + kn.CARD_BRANCH])
    if rc != 0:
        return None
    return [l.strip()[len(kn.CARD_BRANCH):] for l in out.splitlines() if l.strip().startswith(kn.CARD_BRANCH)]


def verdict(it):
    """-> LAND / DROP / WAIT for a card (its folded board item; None = not on this board: WAIT)."""
    if not it:
        return WAIT
    if it.get('state') == 'cancelled':
        return DROP
    if it.get('state') != 'done':
        return WAIT
    m = it.get('merge') or {}
    return LAND if not m or m.get('state') == 'merged' else WAIT


def plan(plan_dir, items, run=worktrees.git):
    """-> [(card id, LAND|DROP)] of the card branches whose card took effect or was cancelled."""
    repo = kn.knowledge_repo(plan_dir)
    if not repo:
        return []
    out = []
    for iid in branches(repo, run) or []:
        v = verdict(items.get(iid))
        if v != WAIT:
            out.append((iid, v))
    return out


def commit_left(path, iid, run=worktrees.git):
    """What the card's worktree holds uncommitted at done is committed for it (R11131-1). -> (ok, output)."""
    rc, out = run(['-C', path, 'status', '--porcelain'])
    if rc != 0:
        return False, out
    if not out.strip():
        return True, ''
    rc, out = run(['-C', path, 'add', '-A'])
    if rc == 0:     # R11968-3: unchecked here, the merge into the main checkout (land) checks it and refuses
        rc, out = run(['-C', path, 'commit', '-q', '--no-verify', '-m',
                       f'{iid}: knowledge left uncommitted at done, committed by the daemon (R11131-1)'])
    return rc == 0, out


def _conflicts(repo, run):
    rc, out = run(['-C', repo, 'diff', '--name-only', '--diff-filter=U'])
    return [l.strip() for l in out.splitlines() if l.strip()] if rc == 0 else []


def remove(repo, path, iid, run=worktrees.git):
    """Its worktree (with what it holds) and its branch go. -> (ok, message)."""
    return worktrees.discard({'path': path, 'repo': repo, 'branch': kn.CARD_BRANCH + iid}, run)


def land(plan_dir, iid, run=worktrees.git):
    """Merge card `iid`'s branch into the knowledge repository's checked-out branch, then remove its worktree and
    branch. -> {'status': 'landed'|'conflict'|'rejected'|'failed', 'files': [...], 'output': str}. R11968-3:
    always a merge commit (`--no-ff`), so the repository's pre-merge-commit hook (knowcheck) checks what the card
    brings even when the main checkout did not move; 'rejected' = that check refused it (files: its lines)."""
    repo = kn.knowledge_repo(plan_dir)
    path = kn.card_path(plan_dir, iid)
    br = kn.CARD_BRANCH + iid
    if os.path.isdir(path):
        ok, out = commit_left(path, iid, run)
        if not ok:
            return {'status': 'failed', 'files': [], 'output': f'commit in {path}: {out[-300:]}'}
    with kn.commit_lock(repo):
        rc, out = run(['-C', repo, 'merge', '--no-ff', '--no-edit', '-m', f'{iid}: knowledge of the card (R11131-1)',
                       br])
        if rc != 0:
            files = _conflicts(repo, run)
            run(['-C', repo, 'merge', '--abort'])
            refused = [l[len(knowcheck.MARK) + 2:] for l in out.splitlines() if l.startswith(knowcheck.MARK + ': ')]
            if not files and refused:
                return {'status': 'rejected', 'files': refused[1:] or refused, 'output': out[-1500:]}
            return {'status': 'conflict' if files else 'failed', 'files': files, 'output': out[-500:]}
    ok, msg = remove(repo, path, iid, run)
    return {'status': 'landed', 'files': [], 'output': '' if ok else msg}


def drop(plan_dir, iid, run=worktrees.git):
    """A cancelled card: its knowledge branch is thrown away. -> {'status': 'dropped'|'failed', 'output'}."""
    repo = kn.knowledge_repo(plan_dir)
    ok, msg = remove(repo, kn.card_path(plan_dir, iid), iid, run)
    return {'status': 'dropped' if ok else 'failed', 'files': [], 'output': msg}


def member_ref(ns, iid):
    """-> where a member's pushed knowledge branch of card `iid` is in the knowledge repository (gitserve: their
    namespace `ns`, their ab/<id>)."""
    return f'refs/namespaces/{ns}/refs/heads/ab/{iid}'


def take_member(plan_dir, iid, ns, sha, run=worktrees.git):
    """R12075 (R11547-1): a member hands card `iid` in with knowledge they pushed to the host's knowledge repository
    (gitserve: lands in their namespace `ns` as ab/<iid>, never on its branch). It becomes the card's `card/<iid>`
    branch, so it lands the way any card's does (plan / land: when the card takes effect, conflicts and the
    repository's check go to a knowledge card). A `card/<iid>` already there (an earlier run of the card on the
    host): the member's commit is merged into it in its worktree. -> 'taken' | 'conflict' (merge undone, the
    member's commit stays in their namespace only). ValueError: no knowledge repository, or the pushed branch is
    not at `sha`."""
    repo = kn.knowledge_repo(plan_dir)
    if not repo:
        raise ValueError('this board has no knowledge repository to take knowledge into')
    rc, got = run(['-C', repo, 'rev-parse', '--verify', '-q', member_ref(ns, iid) + '^{commit}'])
    if rc != 0 or got.strip().lower() != sha.lower():
        raise ValueError(f'the host has ab/{iid} of your knowledge clone at {got.strip()[:10] or "nothing"}, not '
                         f'{sha[:10]}: push it again (`ab done` does)')
    br = kn.CARD_BRANCH + iid
    rc, _ = run(['-C', repo, 'rev-parse', '--verify', '-q', 'refs/heads/' + br])
    if rc != 0:
        rc, out = run(['-C', repo, 'branch', br, sha])
        if rc != 0:
            raise ValueError(f'git branch {br}: {out[-300:]}')
        return 'taken'
    rc, _ = run(['-C', repo, 'merge-base', '--is-ancestor', sha, 'refs/heads/' + br])
    if rc == 0:
        return 'taken'
    path = ensure(plan_dir, iid, run)
    ok, out = commit_left(path, iid, run)
    if not ok:
        raise ValueError(f'commit in {path}: {out[-300:]}')
    rc, _ = run(['-C', path, 'merge', '--no-ff', '--no-edit', '-m', f'{iid}: knowledge the member pushed (R12075)',
                 sha])
    if rc != 0:
        run(['-C', path, 'merge', '--abort'])
        return 'conflict'
    return 'taken'


def conflict_body(repo, iid, files):
    """The knowledge-only card a conflicting merge goes to (posted once per card)."""
    return (f'卡 {iid} 的知识分支 {kn.CARD_BRANCH}{iid} 合进知识仓库 {repo} 时冲突（两张卡改了同一条知识）：'
            f'{", ".join(files) or "?"}。已撤销这次合并，{iid} 的知识暂时没进主干。\n\n'
            f'在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹）运行 '
            f'`git -C <那个文件夹> merge {kn.CARD_BRANCH}{iid}`，按两边的意思合好这些条目并提交。'
            f'你的卡 done 后 daemon 把你的分支合进主干，{kn.CARD_BRANCH}{iid} 随之合入并删除。只改知识，不碰代码。')


def member_conflict_body(iid, ns):
    """R12075: the knowledge-only card when a member's pushed knowledge of `iid` conflicts with the card/<iid> the
    host already had (take_member; posted by memberwork.done)."""
    return (f'成员交卡 {iid} 时推来的知识（知识仓库里的 {member_ref(ns, iid)}）和主机上这张卡原有的知识分支 '
            f'{kn.CARD_BRANCH}{iid} 冲突，已撤销合并，成员的那份暂时没进 {kn.CARD_BRANCH}{iid}。\n\n'
            f'在卡 {iid} 的知识工作目录（计划文件夹下 _runtime/kwt/{iid}）里运行 `git merge {member_ref(ns, iid)}`，'
            f'按两边的意思合好冲突的条目并提交；卡 {iid} 生效时 daemon 把 {kn.CARD_BRANCH}{iid} 合进知识主干。'
            f'只改知识，不碰代码。')


def rejected_body(repo, iid, problems):
    """R11968-3: the knowledge-only card a merge the repository's check refused goes to (posted once per card)."""
    lines = '\n'.join(f'- {p}' for p in problems[:20]) or '- ?'
    return (f'卡 {iid} 的知识分支 {kn.CARD_BRANCH}{iid} 合进知识仓库 {repo} 时，仓库的提交检查拒收了它'
            f'（技能文件的文件头读不出来，或知识条目不合规；R11968-3）。已撤销这次合并，{iid} 的知识暂时没进主干。'
            f'检查报的问题：\n{lines}\n\n'
            f'在你自己的知识工作目录里（brief 里写的 knowledge/ 所在的文件夹）运行 '
            f'`git -C <那个文件夹> merge {kn.CARD_BRANCH}{iid}`（同一个检查会再报一遍），改好这些文件再提交。'
            f'你的卡 done 后 daemon 把你的分支合进主干，{kn.CARD_BRANCH}{iid} 随之合入并删除。只改知识，不碰代码。')
