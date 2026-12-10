"""`ab publish <repo> --item <id>` (R1464, the user's R1466=A): the one way an instance pushes to a cloud remote.

The global `git push` deny stays (the runtime's deny rules cannot say "except these repos"); this command is the
fixed opening instead, and it checks everything itself:
  - the repo is one of this family's "Repos to change" (policy `worktrees.*.repo`, matched by folder name), and
    it has a cloud remote (an https/ssh/git URL, not a local path). Unlisted repos and other families' repos: no.
  - the item it runs for was posted by the user (it, or an item up its --parent chain), and the caller holds it:
    a push happens because the user asked for it on the board, never on a timer.
  - it pushes the merged base branch (`worktrees.*.base`, e.g. master), never an instance branch.
  - never a force push: a plain `git push <remote> <sha>:refs/heads/<branch>`; the remote refuses a non-fast-forward.
    Fetch first; only when the remote branch is an ancestor of base does base go up. Diverged history is refused
    (R11624: the snapshot path for a remote with no shared history is gone; origin is the public repo, R11310).
  - privacy scan (R11624): the push thread's own scan (daemon/mergequeue.py push_guard + guard_check) over the
    commits the remote lacks: push_guard.json's forbidden words plus the home folder and git user.email; a hit
    stops the push.
  - R3598: a repo whose CHANGELOG.md has CHANGELOG_MARK gets one more commit on base first
    (`changelog: GitHub <a>..<b> (R…)`, fast-forwarded into the checkout) with this upload's section: one line per
    commit subject, the board's `R<id>: ` dropped. It goes up in the same push (and is scanned with it).
    `--no-changelog` skips it. R13301: while Cooperate is on, the push thread sends every merge and publish has
    nothing to write; the merge train writes the section instead, once a day (daily_changelog).
`--dry-run` does all of it except the push (and prints what would go).
R11474: the renamed public mirror (R8012, publish_mirrors.json) is gone: the code repo's origin is the public repo
itself (R11310), so `<repo>` is always one of the family's Code repos.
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


def privacy_scan(plan_dir, repo, rng, run=git, home=None):
    """The push thread's scan (R11349) over the commits of rng; raises Refused on a hit or when it cannot run."""
    from .daemon import mergequeue as mq

    def mq_run(args, timeout=180):          # mergequeue's run: (['-C', repo, ...]) -> (rc, combined output)
        rc, out, err = run(args[1], *args[2:], timeout=timeout)
        return rc, out + err
    guard = mq.push_guard(plan_dir)
    if home:
        guard['home'] = home
    hits, err = mq.guard_check(mq_run, {'guard': guard, 'repo': repo}, rng)
    if err:
        raise Refused(f'privacy scan failed, nothing pushed: {err}')
    if hits:
        raise Refused(f'privacy scan ({mq.PUSH_GUARD} words, home path, email) found {len(hits)} hit(s), nothing '
                      'pushed:\n  ' + '\n  '.join(hits))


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


def changelog_commit(repo, base, rtip, ltip, item_id, run=git, today=None):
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


def daily_changelog(repo, tip, run=git, today=None):
    """R13301: the merge train's changelog while Cooperate is on (the push thread pushes every merge, so `ab publish`
    never has a range to write). -> sha of one `changelog:` commit on `tip` with a section for every commit since
    CHANGELOG.md last changed (the last section, a publish's or a day's), or '' when CHANGELOG.md (with the mark)
    is missing, its newest section is already today's, or nothing new is there. One section a day at most: the
    first train of the day writes what landed since the last one."""
    import datetime
    rc, old, _ = run(repo, 'show', f'{tip}:{CHANGELOG}')
    if rc != 0 or CHANGELOG_MARK not in old:
        return ''
    day = today or datetime.date.today().isoformat()
    if old.partition(CHANGELOG_MARK)[2].lstrip('\n').startswith(f'### {day} '):
        return ''
    rc, start, _ = run(repo, 'log', '-1', '--format=%H', tip, '--', CHANGELOG)
    start = start.strip()
    if rc != 0 or not start or start == tip:
        return ''
    return changelog_commit(repo, None, start, tip, 'daily', run, day)[0]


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
        raise Refused(f'{name!r} is not one of this family\'s Code repos ({", ".join(sorted(repos)) or "none"})')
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
    if ltip == rtip:
        return f'{name}: {remote}/{branch} is already at {base} ({ltip[:7]}); nothing to push'
    if run(repo, 'merge-base', '--is-ancestor', ltip, rtip)[0] == 0:
        return f'{name}: {remote}/{branch} already contains {base} ({ltip[:7]}); nothing to push'
    if run(repo, 'merge-base', '--is-ancestor', rtip, ltip)[0] != 0:
        raise Refused(f'{remote}/{branch} ({rtip[:7]}) is not an ancestor of {base} ({ltip[:7]}): the histories have '
                      'diverged; publish never forces: join them first (the push thread / Cooperate do), nothing pushed')
    rc, stat, _ = run(repo, 'diff', '--shortstat', rtip, ltip)
    stat = stat.strip() or 'no file changes'
    sha, section = ltip, ''
    if changelog:
        # R3598: the section for this upload goes up with it (one commit on base), not one upload later
        csha, section = changelog_commit(repo, base, rtip, ltip, item_id, run, today)
        sha = csha or ltip
    privacy_scan(plan_dir, repo, f'{rtip}..{sha}', run, home)     # the changelog commit too
    what = (f'{name} {base} {ltip[:7]} -> {remote}/{branch} (was {rtip[:7]}), its new commits; {stat}; '
            'privacy scan clean')
    if sha != ltip:
        n = section.count('\n- ')
        what += f'; plus a {CHANGELOG} section of {n} line(s)'
        if dry_run:
            return 'dry run, nothing pushed: would push ' + what + ':\n' + section
        rc, head, _ = run(repo, 'symbolic-ref', '--short', 'HEAD')
        if head.strip() != base:
            raise Refused(f'the checkout {repo} is not on {base}, cannot add the {CHANGELOG} commit; '
                          'nothing pushed (or pass --no-changelog)')
        rc, _, err = run(repo, 'merge', '--ff-only', '-q', sha)   # local base first: never ahead remotely
        if rc != 0:
            raise Refused(f'{base} could not take the {CHANGELOG} commit ({err.strip()[-300:]}); '
                          'nothing pushed: run ab publish again')
        what += f' (commit {sha[:7]} on {base})'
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
                       'for an item the user posted asking for it (never forced; the push thread\'s push_guard scan; '
                       '`ab publish <repo> --item <id> [--dry-run]`). The commit still only on your branch? '
                       '`ab done <id> --after-merge "ab publish <repo> --item <id>"`: the board posts that step as '
                       'a new card under it once your branch merges (R8198); never close it as "someone pushes '
                       'later" without it (R6469)')
    s.add_argument('repo', help='folder name of one of the family\'s Code repos (e.g. brickyard)')
    s.add_argument('--item', required=True, help='the item (posted by the user) that asks for the push')
    s.add_argument('--remote', help='default: origin, or the only remote')
    s.add_argument('--branch', help="the remote branch; default: the remote's default branch")
    s.add_argument('--dry-run', action='store_true', help='everything but the push')
    s.add_argument('--no-changelog', action='store_true',
                   help=f'do not add this upload\'s section to {CHANGELOG} (added by default when the repo has one)')
    return s
