"""Rewind = a mechanical `git revert` of a finished task's recorded commits; no agent (board R2051, R2040, R2054).

What the console's Rewind button does (actions.rewind -> start()):
  1. the commits `ab done` recorded for the task and its sub-items (gittrack `commits`) whose content is in base
     (worktrees.content_in, R11095-4b: the merge queue's rebase gives them new shas, the change stays the same);
  2. each is reverted, newest first, without touching any checkout: `git merge-tree --write-tree
     --merge-base=<C> <cur> <C>^` (git >= 2.38) computes the result; a clean one becomes a commit (commit-tree);
  3. clean: the revert commits go on branch `rewind/<id>` and the daemon's merge queue lands it like any branch
     (rebase, full suite, ff-only; candidates()/finish()); conflict: nothing changes, the conflicting lines are
     listed mechanically (file, line range in the current file, which later commit/item last changed them:
     `git blame`), as a warning under the console's Alerts block (top of Sessions & processes) that the user marks read (alerts()).
     A conflict or red tests in the queue end the same way. Nothing is redone: the user opens a new task for that.
Effects outside git (board items, sent mail, published things) are not undone; the result says so.
State: `_runtime/rewinds.json` {key: entry}; key = item id.
"""
import json
import os
import re

from .daemon import worktrees
from .daemon.registry import runtime_dir
from .lock import FileLock

FILE = 'rewinds.json'
ACTIVE = ('queued', 'merging')
FAILED = ('conflict', 'tests_failed', 'merge_failed', 'failed')
CONFLICT_MAX = 20          # conflict blocks listed per rewind
OUTSIDE_GIT = 'git 以外的效果（看板卡片、已发的邮件、已发布的东西）不在撤销范围内。'


# ------------------------------------------------------------------ state
def path(fdir):
    return os.path.join(runtime_dir(fdir), FILE)


def load(fdir):
    try:
        with open(path(fdir), encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def update(fdir, key, **fields):
    """Merge `fields` into entry `key` (created when missing) under a file lock. -> the entry."""
    p = path(fdir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with FileLock(p + '.lock', timeout=10):
        d = load(fdir)
        e = dict(d.get(key) or {}, **fields)
        d[key] = e
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(d, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    return e


# ------------------------------------------------------------------ git
def _ok(run, args):
    rc, out = run(args)
    return out.strip() if rc == 0 else None


def repo_cfgs(pol):
    """-> {normcase main repo: worktree config} for every workload with `worktrees` (the merge queue's repos)."""
    out = {}
    for wl in ((pol or {}).get('worktrees') or {}):
        c = worktrees.config(pol, {}, wl)
        if c:
            out.setdefault(os.path.normcase(os.path.normpath(c['repo'])), c)
    return out


def main_repo(p, cfgs, run=worktrees.git):
    """-> the main checkout a recorded repo path (often an instance worktree, maybe removed by now) belongs to."""
    if os.path.isdir(p):
        common = _ok(run, ['-C', p, 'rev-parse', '--path-format=absolute', '--git-common-dir'])
        if common:
            top = os.path.normpath(os.path.dirname(common) if os.path.basename(common) == '.git' else common)
            return top
    name = os.path.basename(os.path.normpath(p)).lower()
    for c in cfgs.values():        # a removed worktree: named after its repo (config `name`, default <repo>-wt-…)
        if name.startswith(os.path.basename(c['repo']).lower()):
            return os.path.normpath(c['repo'])
    return None


def on_base(repo, base, sha, run=worktrees.git):
    """-> the full sha of `sha` (recorded in a worktree) when its content is in base (R11095-4b,
    worktrees.content_in: the merge queue's rebase gave it a new sha, the change is the same), else None (it never
    landed, or git has pruned it). Reverting the recorded commit undoes the same change as its rebased copy."""
    full = _ok(run, ['-C', repo, 'rev-parse', '--verify', '-q', sha + '^{commit}'])
    return full if full and worktrees.content_in(repo, base, full, run) is True else None


def by_subject(item_id, cfgs, run=worktrees.git):
    """R2708: {main repo: [[sha, subject]]} of the commits on base whose subject starts `<id>:` (the commit rule),
    for an item with no recorded commits: one delivered by `ab wait` before waits recorded them (e.g. R2683).
    A Rewind's own revert commits (`<id>: Revert "…"`) are not the task's work and are left out."""
    out = {}
    pat = f'^{re.escape(item_id)}:'
    for c in cfgs.values():
        repo, base = os.path.normpath(c['repo']), c.get('base') or 'master'
        rc, txt = run(['-C', repo, 'log', base, '--format=%H%x09%s', '-200', '-E', f'--grep={pat}'])
        cs = [ln.split('\t', 1) for ln in (txt.splitlines() if rc == 0 else []) if '\t' in ln]
        cs = [[s, subj] for s, subj in cs if subj.startswith(item_id + ':') and
              not subj.startswith(f'{item_id}: Revert "')]
        if cs:
            out[repo] = cs[::-1]
    return out


def collect(tree, cfgs, run=worktrees.git):
    """-> ({main repo: [(sha on base, subject, item id)]}, notes) for the items of `tree` (recorded commits)."""
    by, notes, seen = {}, [], set()
    for x in tree:
        for rp, cs in (x.get('commits') or by_subject(x['id'], cfgs, run)).items():
            repo = main_repo(rp, cfgs, run)
            if not repo:
                notes.append(f'{x["id"]}: 找不到 {rp} 属于哪个仓库，它的 {len(cs)} 个提交没撤')
                continue
            cfg = cfgs.get(os.path.normcase(repo))
            base = (cfg or {}).get('base') or 'master'
            for sha, subj in cs:
                full = on_base(repo, base, sha, run)
                if not full:
                    notes.append(f'{x["id"]}: {sha[:10]}「{subj}」的改动不在 {base} 上（没合入过，或提交已被 git 清理），跳过')
                elif full not in seen:
                    seen.add(full)
                    by.setdefault(repo, []).append((full, subj, x['id']))
    return by, notes


def newest_first(repo, base, commits, run=worktrees.git):
    """Order (sha, subject, item) tuples by their place on base, newest first (topological: dates can tie); the
    ones not on base itself (recorded before the merge queue's rebase, R11095-4b) after them, newest commit first."""
    parents = [p for p in (_ok(run, ['-C', repo, 'rev-parse', '--verify', '-q', c[0] + '^1']) for c in commits) if p]
    mb = _ok(run, ['-C', repo, 'merge-base', '--octopus'] + parents) if parents else None
    out = _ok(run, ['-C', repo, 'rev-list', '--topo-order', base] + ([f'^{mb}'] if mb else []))
    pos = {s: i for i, s in enumerate((out or '').split())}

    def when(sha):
        t = _ok(run, ['-C', repo, 'show', '-s', '--format=%ct', sha])
        return int(t) if t and t.isdigit() else 0
    order = sorted(enumerate(commits), key=lambda ic: (pos[ic[1][0]], 0, 0) if ic[1][0] in pos
                   else (len(pos), -when(ic[1][0]), -ic[0]))      # a tie: recorded later = newer
    return [c for _, c in order]


def blocks(text):
    """Conflict blocks of a file with merge markers: [(first, last, ours lines)], line numbers in the file as it is
    on `cur` (the ours side; an empty ours side gives first = last + 1 = the line it sits before)."""
    out, n, mode, start, ours = [], 0, None, 0, []
    for ln in text.splitlines():
        if ln.startswith('<<<<<<< ') or ln == '<<<<<<<':
            mode, start, ours = 'ours', n + 1, []
        elif mode and (ln.startswith('||||||| ') or ln == '|||||||'):
            mode = 'base'
        elif mode and ln == '=======':
            mode = 'theirs'
        elif mode and (ln.startswith('>>>>>>> ') or ln == '>>>>>>>'):
            out.append((start, start + len(ours) - 1, ours))
            mode = None
        elif mode == 'ours':
            n += 1
            ours.append(ln)
        elif mode is None:
            n += 1
    return out


def blame(repo, rev, f, first, last, run=worktrees.git):
    """-> [(sha, subject)] of the commits that last changed lines first..last of f at rev."""
    if last < first:
        first = last = max(first - 1, 1)
    rc, out = run(['-C', repo, 'blame', '--line-porcelain', '-L', f'{first},{last}', rev, '--', f])
    if rc != 0:
        return []
    res, sha = [], None
    for ln in out.splitlines():
        m = re.match(r'^([0-9a-f]{40}) \d+ \d+', ln)
        if m:
            sha = m.group(1)
        elif ln.startswith('summary ') and sha and sha not in [s for s, _ in res]:
            res.append((sha, ln[8:].strip()))
    return res


def conflicts(repo, cur, tree, files, run=worktrees.git):
    """-> [{file, first, last, by: [(sha, subject)]}] for the conflict blocks merge-tree wrote into `tree`."""
    out = []
    for f in files:
        rc, text = run(['-C', repo, 'cat-file', '-p', f'{tree}:{f}'])
        bl = blocks(text) if rc == 0 else []
        if not bl:     # binary / delete-modify / rename: the file as a whole
            out.append({'file': f, 'first': None, 'last': None, 'by': []})
        for first, last, _ in bl:
            out.append({'file': f, 'first': first, 'last': last, 'by': blame(repo, cur, f, first, last, run)})
            if len(out) >= CONFLICT_MAX:
                return out
    return out


def revert(repo, base, commits, key, run=worktrees.git):
    """Revert `commits` (newest first) on top of base without a checkout. -> dict: ok + tip (the last revert
    commit) | ok False + commit (the one that conflicts) + conflicts | ok False + error."""
    cur = _ok(run, ['-C', repo, 'rev-parse', '--verify', '-q', base + '^{commit}'])
    if not cur:
        return {'ok': False, 'error': f'{repo} 没有分支 {base}'}
    for sha, subj, item in commits:
        parent = _ok(run, ['-C', repo, 'rev-parse', '--verify', '-q', sha + '^1'])
        if not parent:
            return {'ok': False, 'error': f'{sha[:10]} 没有父提交，不能撤'}
        rc, out = run(['-C', repo, '-c', 'merge.conflictStyle=merge', 'merge-tree', '--write-tree', '--name-only',
                       f'--merge-base={sha}', cur, parent], timeout=120)
        lines = out.splitlines()
        tree = lines[0].strip() if lines else ''
        if rc not in (0, 1) or not re.fullmatch(r'[0-9a-f]{40,64}', tree):
            return {'ok': False, 'error': f'git merge-tree 失败：{out[-300:]}'}
        if rc == 1:
            files = []
            for ln in lines[1:]:
                if not ln.strip():
                    break
                if ln not in files:
                    files.append(ln)
            return {'ok': False, 'commit': sha, 'subject': subj, 'item': item,
                    'conflicts': conflicts(repo, cur, tree, files, run)}
        msg = f'{key}: Revert "{subj}"\n\nThis reverts commit {sha} ({item}), by the console\'s Rewind.'
        new = _ok(run, ['-C', repo, 'commit-tree', tree, '-p', cur, '-m', msg])
        if not new:
            return {'ok': False, 'error': f'git commit-tree 失败（{sha[:10]}）'}
        cur = new
    return {'ok': True, 'tip': cur}


def conflict_text(res):
    """The warning's text: which lines, mechanically (no AI reading)."""
    head = f'撤 {res["commit"][:10]}「{res.get("subject") or ""}」（{res.get("item") or "?"}）时冲突，什么都没改：'
    rows = []
    for c in res.get('conflicts') or []:
        where = (f'{c["file"]} 第 {c["first"]}–{c["last"]} 行' if c['first'] and c['last'] >= c['first']
                 else f'{c["file"]} 第 {c["first"]} 行前' if c['first'] else f'{c["file"]}（整个文件）')
        by = '；'.join(f'{s[:10]} {subj}' for s, subj in c['by'][:3])
        rows.append(f'- {where}' + (f'（后来改它的：{by}）' if by else ''))
    return head + '\n' + ('\n'.join(rows) or '- （git 没列出具体文件）')


# ------------------------------------------------------------------ console: start a rewind
def start(fdir, key, tree, pol, run=worktrees.git, now=None):
    """Try to revert the commits of `tree` (the task first, then its sub-items). -> the saved entry (state queued
    | conflict | failed). Raises ValueError when there is nothing it could revert."""
    import time
    now = now or time.time()
    cfgs = repo_cfgs(pol)
    by, notes = collect(tree, cfgs, run)
    if not by:
        raise ValueError('没有找到 ' + key + ' 记录下、已合入的提交，程序没法撤' + ('：' + '；'.join(notes) if notes else ''))
    if len(by) > 1:
        raise ValueError(f'{key} 的提交分在 {len(by)} 个仓库里（{", ".join(by)}），程序只撤单个仓库的；要撤请开新卡')
    repo, commits = next(iter(by.items()))
    cfg = cfgs.get(os.path.normcase(repo))
    base = (cfg or {}).get('base') or 'master'
    commits = newest_first(repo, base, commits, run)
    entry = {'id': key, 't': now, 'repo': worktrees._posix(repo), 'base': base, 'read': False,
             'commits': [[s, subj, it] for s, subj, it in commits], 'notes': notes}
    res = revert(repo, base, commits, key, run)
    if not res['ok']:
        if res.get('error'):
            return update(fdir, key, **entry, state='failed', message=res['error'])
        return update(fdir, key, **entry, state='conflict', message=conflict_text(res), conflicts=res['conflicts'])
    if not cfg or not (pol or {}).get('merge_queue'):
        return update(fdir, key, **entry, state='failed',
                      message=f'{repo} 不归合并队列管（policy merge_queue / worktrees），程序不直接改它；要撤请开新卡')
    branch = f'rewind/{key}'
    rc, out = run(['-C', repo, 'branch', '-f', branch, res['tip']])
    if rc != 0:
        return update(fdir, key, **entry, state='failed', message=f'git branch {branch} 失败：{out[-200:]}')
    return update(fdir, key, **entry, state='queued', branch=branch, tip=res['tip'],
                  message=f'没有冲突：{len(commits)} 个提交的撤销已放进合并队列（分支 {branch}），全量测试通过就合入 {base}。')


# ------------------------------------------------------------------ daemon: through the merge queue
def candidates(fdir, pol, run=worktrees.git):
    """-> [(key, info)] of queued rewinds, each with a worktree (created here) for the merge queue."""
    cfgs = repo_cfgs(pol)
    out = []
    for key, e in sorted(load(fdir).items(), key=lambda kv: kv[1].get('t') or 0):
        if e.get('state') != 'queued':
            continue
        cfg = cfgs.get(os.path.normcase(os.path.normpath(e['repo'])))
        if not cfg:
            update(fdir, key, state='failed', message=f'{e["repo"]} 不在合并队列里了')
            continue
        p = worktrees._posix(os.path.join(cfg['dir'], f'{os.path.basename(cfg["repo"])}-rewind-{key}'))
        if not os.path.isdir(p):
            rc, o = run(['-C', cfg['repo'], 'worktree', 'add', p, e['branch']])
            if rc != 0:
                update(fdir, key, state='failed', message=f'git worktree add 失败：{o[-200:]}')
                continue
        out.append((key, {'path': p, 'branch': e['branch'], 'base': e['base'], 'repo': worktrees._posix(cfg['repo']),
                          'test': cfg.get('test'), 'test_timeout': cfg.get('test_timeout')}))
    return out


def _cleanup(e, info, run):
    if info and os.path.isdir(info.get('path') or ''):
        run(['-C', info['repo'], 'worktree', 'remove', '--force', info['path']])
    if e.get('branch'):
        run(['-C', e.get('repo') or info.get('repo'), 'branch', '-D', e['branch']])


def finish(fdir, key, info, res, run=worktrees.git):
    """The merge queue's result for rewind `key`. -> the entry."""
    e = load(fdir).get(key) or {}
    st = res.get('status')
    if st in ('requeued', 'base_broken'):     # R8890: base itself fails tests: not this revert's fault, it waits
        return update(fdir, key, state='queued')
    if st == 'merged':
        _cleanup(e, info, run)
        return update(fdir, key, state='merged', commit=res.get('commit'), read=False,
                      message=f'已撤销：合入 {e.get("base")} 为 {str(res.get("commit"))[:10]}。' + OUTSIDE_GIT)
    if st == 'conflict':      # base moved since the dry run: list the lines against the new base
        commits = [tuple(c) for c in e.get('commits') or []]
        again = revert(e['repo'], e['base'], commits, key, run) if commits else {}
        msg = (conflict_text(again) if again.get('conflicts') is not None else
               f'合并队列 rebase 时冲突：{", ".join(res.get("files") or [])}')
        _cleanup(e, info, run)
        return update(fdir, key, state='conflict', read=False, message=msg, conflicts=again.get('conflicts') or [])
    if st == 'tests_failed':
        names = res.get('failed_names') or []
        _cleanup(e, info, run)
        return update(fdir, key, state='tests_failed', read=False,
                      message='撤销后全量测试没过，没合入：\n' + ('\n'.join(f'- {n}' for n in names[:10]) or
                                                     (res.get('output') or '')[-500:]))
    _cleanup(e, info, run)
    return update(fdir, key, state='merge_failed' if st == 'merge_failed' else 'failed', read=False,
                  message=f'合并队列没合入（{st}）：{(res.get("output") or "")[-300:]}')


def recover(fdir, running, run=worktrees.git, alive=lambda e: False):
    """Rewinds marked merging whose train is gone (daemon restart): merged when the tip is on base, else queued.
    `alive(entry)`: another live daemon process runs its train (a `tick` beside `run`): left alone."""
    for key, e in load(fdir).items():
        if e.get('state') != 'merging' or key in running or alive(e):
            continue
        tip = e.get('tip')
        if tip and run(['-C', e['repo'], 'merge-base', '--is-ancestor', tip, e['base']])[0] == 0:
            finish(fdir, key, None, {'status': 'merged', 'commit': tip}, run)
        else:
            update(fdir, key, state='queued')


# ------------------------------------------------------------------ console: what to show
TITLES = {'conflict': '{id} 撤不了：有冲突', 'tests_failed': '{id} 撤销后测试没过，没合入',
          'merge_failed': '{id} 撤销没合入', 'failed': '{id} 撤不了', 'merged': '{id} 已撤销'}


def alerts(fdir):
    """Unread finished rewinds for the console's Alerts block: failures warn, a landed one is info."""
    out = []
    for key, e in load(fdir).items():
        st = e.get('state')
        if e.get('read') or st not in TITLES:
            continue
        reason = e.get('message') or ''
        if st in FAILED:
            reason += '\n还想撤的话，开一张新卡。'
        if e.get('notes'):
            reason += '\n' + '\n'.join('- ' + n for n in e['notes'])
        out.append({'level': 'info' if st == 'merged' else 'warn', 'id': f'rewind:{key}',
                    'title': TITLES[st].format(id=key), 'reason': reason, 't': e.get('t'),
                    'actions': ['rewind_read'], 'rewind': key})
    return out


def status(fdir):
    """-> {item id: state} for the task cards (queued / merging show there while it runs)."""
    return {k: e.get('state') for k, e in load(fdir).items()}


def mark_read(fdir, key):
    if key not in load(fdir):
        raise KeyError(key)
    return update(fdir, key, read=True)
