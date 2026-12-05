"""`ab publish <repo> --item <id>` (R1464, the user's R1466=A): the one way an instance pushes to a cloud remote.

The global `git push` deny stays (the runtime's deny rules cannot say "except these repos"); this command is the
fixed opening instead, and it checks everything itself:
  - the repo is one of this family's "Repos to change" (policy `worktrees.*.repo`, matched by folder name), and
    it has a cloud remote (an https/ssh/git URL, not a local path). Unlisted repos and other families' repos: no.
  - the item it runs for was posted by the user (it, or an item up its --parent chain), and the caller holds it:
    a push happens because the user asked for it on the board, never on a timer.
  - it pushes the merged base branch (`worktrees.*.base`, e.g. master), never an instance branch.
  - never a force push: a plain `git push <remote> <sha>:refs/heads/<branch>`; the remote refuses a non-fast-forward.
  - R1450's flow: fetch; if the remote branch is an ancestor of base, push base (its new commits' added lines are
    scanned); else (the remote is a squashed snapshot with no shared history, as GitHub brickyard was until R1906
    moved local master onto it) one new commit
    with base's tree on top of the remote tip (`commit-tree`), so local history never goes up; that tree is scanned.
  - privacy scan: the home folder path (all its spellings) and the repo's git user.email; a hit stops the push.
  - R3598: in the history flow, a repo whose CHANGELOG.md has CHANGELOG_MARK gets one more commit on base first
    (`changelog: GitHub <a>..<b> (R…)`, fast-forwarded into the checkout) with this upload's section: one line per
    commit subject, the board's `R<id>: ` dropped. It goes up in the same push. `--no-changelog` skips it.
`--dry-run` does all of it except the push (and prints what would go).
R8012: `<repo>` may also name a mirror in the plan's publish_mirrors.json (a renamed public copy with its own
history, e.g. brickyard): mirror.py builds and pushes that, after the same item checks.
"""
import os
import re
import subprocess
import sys

from .board import HUMAN, Board
from .winproc import quiet_kw

CLOUD_URL = re.compile(r'^(?:https?|ssh|git)://|^[\w.-]+@[\w.-]+:')


def git(repo, *args, timeout=180, env=None, input=None):
    """-> (returncode, stdout, stderr). No terminal or credential-manager prompt: headless, it would hang."""
    e = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', **(env or {}))
    try:
        # input goes in as utf-8 bytes: text mode on Windows would turn each \n into \r\n (file content, mktree -z)
        p = subprocess.run(['git', '-C', repo, *args], capture_output=True, timeout=timeout, env=e,
                           input=None if input is None else input.encode('utf-8'), **quiet_kw())
    except subprocess.TimeoutExpired:
        return 124, '', f'git {args[0]} timed out after {timeout}s'
    dec = lambda b: b.decode('utf-8', 'replace').replace('\r\n', '\n')   # noqa: E731  (as text mode did)
    return p.returncode, dec(p.stdout), dec(p.stderr)


class Refused(Exception):
    pass


def change_repos(plan_dir):
    """-> {folder name: (checkout, base)} of the family's Repos to change (policy worktrees)."""
    from .daemon.policy import read_policy_raw
    try:
        wts = read_policy_raw(plan_dir).get('worktrees') or {}
    except Exception:
        return {}
    out = {}
    for c in wts.values() if isinstance(wts, dict) else ():
        if isinstance(c, dict) and c.get('repo'):
            out[os.path.basename(os.path.normpath(c['repo']))] = (os.path.abspath(c['repo']), c.get('base') or 'master')
    return out


def asked_by_user(items, item_id):
    """The item, or one up its --parent chain, was posted by the user."""
    seen, cur = set(), item_id
    while cur and cur not in seen:
        seen.add(cur)
        it = items.get(cur) or {}
        if it.get('from') in HUMAN:
            return True
        cur = it.get('parent')
    return False


def private_patterns(repo, home=None, run=git):
    """Strings that must not go up: the home folder (Windows, forward-slash, escaped, Git Bash forms) and email."""
    h = os.path.normpath(home or os.path.expanduser('~'))
    pats = {h, h.replace('\\', '/'), h.replace('\\', '\\\\')}
    m = re.match(r'^([A-Za-z]):[\\/](.*)$', h)
    if m:
        pats.add('/' + m.group(1).lower() + '/' + m.group(2).replace('\\', '/'))
    rc, out, _ = run(repo, 'config', 'user.email')
    if rc == 0 and out.strip():
        pats.add(out.strip())
    return sorted(p for p in pats if len(p) >= 6)


def scan_tree(repo, rev, pats, run=git, skip=()):
    """-> up to 20 'file:line: text' hits of the patterns in rev's tracked files, the files in skip left out."""
    args = ['grep', '-I', '-n', '-i', '-F']
    for p in pats:
        args += ['-e', p]
    args.append(rev)
    if skip:
        args += ['--', '.'] + [f':(exclude,literal){p}' for p in skip]
    rc, out, err = run(repo, *args)
    if rc not in (0, 1):
        raise Refused(f'privacy scan failed: {err.strip()}')
    return out.splitlines()[:20]


def scan_added(repo, rng, pats, run=git):
    """-> up to 20 added lines in the commits of rng that contain a pattern."""
    rc, out, err = run(repo, 'log', '-p', '--format=commit %h', rng)
    if rc != 0:
        raise Refused(f'privacy scan failed: {err.strip()}')
    low = [p.lower() for p in pats]
    hits, commit = [], ''
    for ln in out.splitlines():
        if ln.startswith('commit '):
            commit = ln[7:]
        elif ln.startswith('+') and not ln.startswith('+++') and any(p in ln.lower() for p in low):
            hits.append(f'{commit}: {ln[:200]}')
    return hits[:20]


def remote_branch(repo, remote, run=git):
    rc, out, _ = run(repo, 'symbolic-ref', '--short', f'refs/remotes/{remote}/HEAD')
    if rc == 0 and out.strip().startswith(remote + '/'):
        return out.strip()[len(remote) + 1:]
    rc, out, _ = run(repo, 'ls-remote', '--symref', remote, 'HEAD')
    m = re.search(r'^ref:\s+refs/heads/(\S+)\s+HEAD', out, re.M) if rc == 0 else None
    return m.group(1) if m else ''


CHANGELOG = 'CHANGELOG.md'
CHANGELOG_MARK = '<!-- ab publish adds the newest section below this line -->'
CHANGELOG_SUBJECT = 'changelog: '      # its own commits; never listed in a section
TASK_PREFIX = re.compile(r'^R\d+:\s*')  # the board's item id: private, means nothing on GitHub


def changelog_section(repo, rtip, ltip, run=git, today=None):
    """-> the CHANGELOG.md section for the upload rtip..ltip (R3598): its heading names the GitHub range and
    counts, then one line per commit, its subject without the board's `R<id>: ` and its short sha. '' when
    the range has no commit but changelog commits."""
    import datetime
    rc, out, err = run(repo, 'log', '--no-merges', '--reverse', '--format=%h%x09%s', f'{rtip}..{ltip}')
    if rc != 0:
        raise Refused(f'changelog: git log failed: {err.strip()}')
    lines = []
    for ln in out.splitlines():
        sha, _, subj = ln.partition('\t')
        if not subj.startswith(CHANGELOG_SUBJECT):
            lines.append(f'- {TASK_PREFIX.sub("", subj).strip()} (`{sha}`)')
    if not lines:
        return ''
    stat = run(repo, 'diff', '--shortstat', rtip, ltip)[1]
    f, a, d = (int((re.search(rf'(\d+) {w}', stat) or [0, 0])[1]) for w in ('file', 'insertion', 'deletion'))
    day = today or datetime.date.today().isoformat()
    return (f'### {day} (GitHub `{rtip[:7]}` → `{ltip[:7]}`; {len(lines)} commits, {f} files, +{a} / −{d} lines)\n'
            + '\n'.join(lines) + '\n')


def changelog_text(old, section, rtip):
    """-> CHANGELOG.md with section on top (under CHANGELOG_MARK); a section already there for the same GitHub
    start (a publish whose push failed after the commit) is replaced, not doubled. None: no mark, no change."""
    if CHANGELOG_MARK not in old:
        return None
    head, _, rest = old.partition(CHANGELOG_MARK)
    body = rest.lstrip('\n')
    if body.startswith('### ') and f'(GitHub `{rtip[:7]}` →' in body.split('\n', 1)[0]:
        m = re.search(r'^### ', body[4:], re.M)
        body = body[4 + m.start():] if m else ''
    return head + CHANGELOG_MARK + '\n\n' + section + ('\n' + body if body else '')


def changelog_commit(repo, base, rtip, ltip, item_id, pats, run=git, today=None):
    """-> (sha, section) of one commit on ltip that adds this upload's section to CHANGELOG.md, or ('', '')
    when the repo has no CHANGELOG.md with the mark at ltip or nothing to list. Built with hash-object +
    mktree + commit-tree, so no checkout or index is touched; CHANGELOG.md sits at the repo root."""
    rc, old, _ = run(repo, 'show', f'{ltip}:{CHANGELOG}')
    if rc != 0:
        return '', ''
    section = changelog_section(repo, rtip, ltip, run, today)
    new = changelog_text(old, section, rtip) if section else None
    if not new or new == old:
        return '', ''
    hits = [p for p in pats if p.lower() in section.lower()]
    if hits:
        raise Refused(f'privacy scan found the home path / email in the changelog section, nothing pushed: {hits}')
    rc, blob, err = run(repo, 'hash-object', '-w', '--stdin', input=new)
    if rc != 0:
        raise Refused(f'changelog: hash-object failed: {err.strip()}')
    rc, ls, err = run(repo, 'ls-tree', '-z', ltip)
    if rc != 0:
        raise Refused(f'changelog: ls-tree failed: {err.strip()}')
    entries = [e for e in ls.split('\0') if e and e.split('\t', 1)[-1] != CHANGELOG]
    entries.append(f'100644 blob {blob.strip()}\t{CHANGELOG}')
    rc, tree, err = run(repo, 'mktree', '-z', input='\0'.join(entries) + '\0')
    if rc != 0:
        raise Refused(f'changelog: mktree failed: {err.strip()}')
    msg = f'{CHANGELOG_SUBJECT}GitHub {rtip[:7]}..{ltip[:7]} ({item_id})'
    rc, sha, err = run(repo, 'commit-tree', tree.strip(), '-p', ltip, '-m', msg)
    if rc != 0 or not sha.strip():
        raise Refused(f'changelog: commit-tree failed: {err.strip()}')
    return sha.strip(), section


def publish(plan_dir, items, wl, inst, name, item_id, remote=None, branch=None, dry_run=False, run=git, home=None,
            changelog=True, today=None):
    """-> a one-paragraph report of what was (or would be) pushed. Raises Refused with the reason."""
    it = items.get(item_id)
    if not it:
        raise Refused(f'{item_id}: no such item')
    if not asked_by_user(items, item_id):
        raise Refused(f'{item_id} was not posted by the user (nor any item up its --parent chain): publish only '
                      'when the user asked for a push on the board')
    if it.get('state') != 'claimed' or it.get('instance') not in (inst, None) or (wl and it.get('by') != wl):
        raise Refused(f'{item_id} is not claimed by you')
    repos = change_repos(plan_dir)
    if name not in repos:
        from .mirror import mirrors, publish_mirror     # R8012: a renamed public copy (plan publish_mirrors.json)
        ms = mirrors(plan_dir)
        if name in ms:
            return publish_mirror(plan_dir, name, ms[name], item_id, dry_run, run, home)
        raise Refused(f'{name!r} is not one of this family\'s Code repos nor mirrors '
                      f'({", ".join(sorted(repos) + sorted(ms)) or "none"})')
    repo, base = repos[name]
    rc, out, err = run(repo, 'remote')
    remotes = out.split() if rc == 0 else []
    if not remotes:
        raise Refused(f'{name} has no remote: nothing to publish to')
    if remote is None:
        remote = 'origin' if 'origin' in remotes else (remotes[0] if len(remotes) == 1 else None)
        if remote is None:
            raise Refused(f'{name} has several remotes ({", ".join(remotes)}): pass --remote')
    elif remote not in remotes:
        raise Refused(f'{name} has no remote {remote!r} ({", ".join(remotes)})')
    rc, url, _ = run(repo, 'remote', 'get-url', '--push', remote)
    url = url.strip()
    if rc != 0 or not CLOUD_URL.match(url):
        raise Refused(f'{name} remote {remote} is not a cloud URL ({url or "unreadable"})')
    rc, _, err = run(repo, 'fetch', remote)
    if rc != 0:
        raise Refused(f'git fetch {remote} failed: {err.strip()[-400:]}')
    branch = branch or remote_branch(repo, remote, run)
    if not branch:
        raise Refused(f'cannot tell {remote}\'s default branch: pass --branch')
    rc, rtip, _ = run(repo, 'rev-parse', '--verify', '-q', f'refs/remotes/{remote}/{branch}')
    rtip = rtip.strip()
    if rc != 0 or not rtip:
        raise Refused(f'{remote}/{branch} does not exist: the first publish of a branch is the user\'s, by hand')
    rc, ltip, err = run(repo, 'rev-parse', '--verify', f'{base}^{{commit}}')
    ltip = ltip.strip()
    if rc != 0:
        raise Refused(f'no local {base}: {err.strip()}')
    pats = private_patterns(repo, home, run)
    if ltip == rtip:
        return f'{name}: {remote}/{branch} is already at {base} ({ltip[:7]}); nothing to push'
    if run(repo, 'merge-base', '--is-ancestor', rtip, ltip)[0] == 0:
        mode, sha = 'history', ltip
        hits = scan_added(repo, f'{rtip}..{ltip}', pats, run)
    elif run(repo, 'merge-base', '--is-ancestor', ltip, rtip)[0] == 0:
        return f'{name}: {remote}/{branch} already contains {base} ({ltip[:7]}); nothing to push'
    else:
        if run(repo, 'rev-parse', f'{ltip}^{{tree}}')[1].strip() == run(repo, 'rev-parse', f'{rtip}^{{tree}}')[1].strip():
            return f'{name}: {remote}/{branch} already has the same files as {base} ({ltip[:7]}); nothing to push'
        mode = 'snapshot'
        hits = scan_tree(repo, ltip, pats, run)
        sha = ''
    if hits:
        raise Refused(f'privacy scan found {len(hits)}+ hit(s) of the home path / email, nothing pushed:\n  '
                      + '\n  '.join(hits))
    rc, stat, _ = run(repo, 'diff', '--shortstat', rtip, ltip)
    stat = stat.strip() or 'no file changes'
    if mode == 'snapshot':
        msg = f'sync {branch} with local {base} ({ltip[:7]}, {item_id})'
        rc, sha, err = run(repo, 'commit-tree', f'{ltip}^{{tree}}', '-p', rtip, '-m', msg)
        sha = sha.strip()
        if rc != 0 or not sha:
            raise Refused(f'commit-tree failed: {err.strip()}')
    what = (f'{name} {base} {ltip[:7]} -> {remote}/{branch} (was {rtip[:7]}), '
            + ('its new commits' if mode == 'history' else f'one snapshot commit {sha[:7]} without local history')
            + f'; {stat}; privacy scan clean')
    if mode == 'history' and changelog:
        # R3598: the section for this upload goes up with it (one commit on base), not one upload later
        csha, section = changelog_commit(repo, base, rtip, ltip, item_id, pats, run, today)
        if csha:
            n = section.count('\n- ')
            what += f'; plus a {CHANGELOG} section of {n} line(s)'
            if dry_run:
                return 'dry run, nothing pushed: would push ' + what + ':\n' + section
            rc, head, _ = run(repo, 'symbolic-ref', '--short', 'HEAD')
            if head.strip() != base:
                raise Refused(f'the checkout {repo} is not on {base}, cannot add the {CHANGELOG} commit; '
                              'nothing pushed (or pass --no-changelog)')
            rc, _, err = run(repo, 'merge', '--ff-only', '-q', csha)   # local base first: never ahead remotely
            if rc != 0:
                raise Refused(f'{base} could not take the {CHANGELOG} commit ({err.strip()[-300:]}); '
                              'nothing pushed: run ab publish again')
            sha, what = csha, what + f' (commit {csha[:7]} on {base})'
    if dry_run:
        return 'dry run, nothing pushed: would push ' + what
    rc, _, err = run(repo, 'push', remote, f'{sha}:refs/heads/{branch}')   # never --force / +refspec
    if rc != 0:
        raise Refused(f'git push failed (not forced; nothing changed on {remote}): {err.strip()[-600:]}')
    return 'pushed ' + what


def main(a, who):
    """`ab publish` from cli.main: a.repo, a.item, a.remote, a.branch, a.dry_run."""
    b = Board(who['board'])
    plan_dir = os.path.dirname(os.path.abspath(b.root))
    try:
        print(publish(plan_dir, b.fold(), who['workload'], who['instance'], a.repo, a.item, a.remote, a.branch, a.dry_run,
                      changelog=not getattr(a, 'no_changelog', False)))
    except Refused as e:
        print(f'ab publish: {e}', file=sys.stderr)
        return 4
    return 0


def add_parser(sub):
    s = sub.add_parser('publish', help='R1464: push a Repos-to-change repo\'s merged base to its cloud remote, only '
                       'for an item the user posted asking for it (never forced; privacy-scanned; '
                       '`ab publish <repo> --item <id> [--dry-run]`). The commit still only on your branch? '
                       '`ab done <id> --after-merge "ab publish <repo> --item <id>"`: the board posts that step as '
                       'a new card under it once your branch merges (R8198); never close it as "someone pushes '
                       'later" without it (R6469)')
    s.add_argument('repo', help='folder name of one of the family\'s Code repos (e.g. brickyard), or a mirror '
                   'named in the plan\'s publish_mirrors.json (a renamed public copy, R8012)')
    s.add_argument('--item', required=True, help='the item (posted by the user) that asks for the push')
    s.add_argument('--remote', help='default: origin, or the only remote')
    s.add_argument('--branch', help="the remote branch; default: the remote's default branch")
    s.add_argument('--dry-run', action='store_true', help='everything but the push')
    s.add_argument('--no-changelog', action='store_true',
                   help=f'do not add this upload\'s section to {CHANGELOG} (added by default when the repo has one)')
    return s
