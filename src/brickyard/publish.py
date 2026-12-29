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
  - R3598: a repo whose CHANGELOG.md has changelog_mark() gets one more commit on base first
    (`changelog: GitHub <a>..<b> (R…)`, fast-forwarded into the checkout) with this upload's section: one line per
    commit subject, the board's `R<id>: ` dropped. It goes up in the same push (and is scanned with it).
    `--no-changelog` skips it. R13301: while Cooperate is on, the push thread sends every merge and publish has
    nothing to write; the merge train writes the section instead, once a day (daily_changelog).
`--dry-run` does all of it except the push (and prints what would go).
R15903 (the user's R13816=A): `--tag vX.Y.Z` pushes one annotated tag instead of the branch, under the same item,
repo and remote checks: it tags the remote branch's tip (what GitHub already has, so no commit goes up and there is
nothing new to scan; the message is the tag name), the name must be vX.Y.Z, a name the remote already has is
refused (never moved, never forced), a local tag of that name is reused only when it already names that commit
(a run whose push failed). Only that one ref goes up. No GitHub Release, no pyproject version bump.
R11474: the renamed public mirror (R8012, publish_mirrors.json) is gone: the code repo's origin is the public repo
itself (R11310), so `<repo>` is always one of the family's Code repos.
"""
import os
import re
import subprocess
import sys

from . import release
from .board import HUMAN, Board
from .prompttext import texts
from .winproc import quiet_kw

TEXT = texts(__file__)

CLOUD_URL = re.compile(r'^(?:https?|ssh|git)://|^[\w.-]+@[\w.-]+:')


def git(repo, *args, timeout=180, env=None, input=None):
    """-> (returncode, stdout, stderr). No terminal or credential-manager prompt: headless, it would hang."""
    e = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never', **(env or {}))
    try:
        # input goes in as utf-8 bytes: text mode on Windows would turn each \n into \r\n (file content, mktree -z)
        p = subprocess.run(['git', '-C', repo, *args], capture_output=True, timeout=timeout, env=e,
                           input=None if input is None else input.encode('utf-8'), **quiet_kw())
    except subprocess.TimeoutExpired:
        return 124, '', TEXT('git.timeout', cmd=args[0], timeout=timeout)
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
        raise Refused(TEXT('privacy.broken', err=err))
    if hits:
        raise Refused(TEXT('privacy.hits', guard=mq.PUSH_GUARD, n=len(hits), hits='\n  '.join(hits)))


def remote_branch(repo, remote, run=git):
    rc, out, _ = run(repo, 'symbolic-ref', '--short', f'refs/remotes/{remote}/HEAD')
    if rc == 0 and out.strip().startswith(remote + '/'):
        return out.strip()[len(remote) + 1:]
    rc, out, _ = run(repo, 'ls-remote', '--symref', remote, 'HEAD')
    m = re.search(r'^ref:\s+refs/heads/(\S+)\s+HEAD', out, re.M) if rc == 0 else None
    return m.group(1) if m else ''


CHANGELOG = 'CHANGELOG.md'
CHANGELOG_SUBJECT = 'changelog: '      # its own commits; never listed in a section
TASK_PREFIX = re.compile(r'^R\d+:\s*')  # the board's item id: private, means nothing on GitHub


def changelog_mark():
    return TEXT('changelog.mark')


def changelog_section(repo, rtip, ltip, run=git, today=None):
    """-> the CHANGELOG.md section for the upload rtip..ltip (R3598): its heading names the GitHub range and
    counts, then one line per commit, its subject without the board's `R<id>: ` and its short sha. '' when
    the range has no commit but changelog commits."""
    import datetime
    rc, out, err = run(repo, 'log', '--no-merges', '--reverse', '--format=%h%x09%s', f'{rtip}..{ltip}')
    if rc != 0:
        raise Refused(TEXT('changelog.failed', step='git log', err=err.strip()))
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
    """-> CHANGELOG.md with section on top (under changelog_mark()); a section already there for the same GitHub
    start (a publish whose push failed after the commit) is replaced, not doubled. None: no mark, no change."""
    if changelog_mark() not in old:
        return None
    head, _, rest = old.partition(changelog_mark())
    body = rest.lstrip('\n')
    if body.startswith('### ') and f'(GitHub `{rtip[:7]}` →' in body.split('\n', 1)[0]:
        m = re.search(r'^### ', body[4:], re.M)
        body = body[4 + m.start():] if m else ''
    return head + changelog_mark() + '\n\n' + section + ('\n' + body if body else '')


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
        raise Refused(TEXT('changelog.failed', step='hash-object', err=err.strip()))
    rc, ls, err = run(repo, 'ls-tree', '-z', ltip)
    if rc != 0:
        raise Refused(TEXT('changelog.failed', step='ls-tree', err=err.strip()))
    entries = [e for e in ls.split('\0') if e and e.split('\t', 1)[-1] != CHANGELOG]
    entries.append(f'100644 blob {blob.strip()}\t{CHANGELOG}')
    rc, tree, err = run(repo, 'mktree', '-z', input='\0'.join(entries) + '\0')
    if rc != 0:
        raise Refused(TEXT('changelog.failed', step='mktree', err=err.strip()))
    msg = f'{CHANGELOG_SUBJECT}GitHub {rtip[:7]}..{ltip[:7]} ({item_id})'
    rc, sha, err = run(repo, 'commit-tree', tree.strip(), '-p', ltip, '-m', msg)
    if rc != 0 or not sha.strip():
        raise Refused(TEXT('changelog.failed', step='commit-tree', err=err.strip()))
    return sha.strip(), section


def daily_changelog(repo, tip, run=git, today=None):
    """R13301: the merge train's changelog while Cooperate is on (the push thread pushes every merge, so `ab publish`
    never has a range to write). -> sha of one `changelog:` commit on `tip` with a section for every commit since
    CHANGELOG.md last changed (the last section, a publish's or a day's), or '' when CHANGELOG.md (with the mark)
    is missing, its newest section is already today's, or nothing new is there. One section a day at most: the
    first train of the day writes what landed since the last one."""
    import datetime
    rc, old, _ = run(repo, 'show', f'{tip}:{CHANGELOG}')
    if rc != 0 or changelog_mark() not in old:
        return ''
    day = today or datetime.date.today().isoformat()
    if old.partition(changelog_mark())[2].lstrip('\n').startswith(f'### {day} '):
        return ''
    rc, start, _ = run(repo, 'log', '-1', '--format=%H', tip, '--', CHANGELOG)
    start = start.strip()
    if rc != 0 or not start or start == tip:
        return ''
    return changelog_commit(repo, None, start, tip, 'daily', run, day)[0]


TAG_NAME = re.compile(r'^v\d+\.\d+\.\d+$')


def publish_tag(repo, name, remote, branch, rtip, tag, dry_run=False, run=git):
    """R15903: one annotated tag `tag` on rtip (the remote branch tip) pushed to remote (module doc)."""
    rc, out, err = run(repo, 'ls-remote', '--tags', remote, f'refs/tags/{tag}')
    if rc != 0:
        raise Refused(TEXT('tag.ls-remote-failed', remote=remote, err=err.strip()[-300:]))
    if out.strip():
        raise Refused(TEXT('tag.exists', remote=remote, tag=tag, sha=out.split()[0][:7]))
    rc, have, _ = run(repo, 'rev-parse', '-q', '--verify', f'refs/tags/{tag}^{{commit}}')
    have = have.strip() if rc == 0 else ''
    if have and have != rtip:
        raise Refused(TEXT('tag.local-differs', tag=tag, have=have[:7], remote=remote, branch=branch, rtip=rtip[:7]))
    what = TEXT('tag.what', name=name, tag=tag, remote=remote, branch=branch, rtip=rtip[:7])
    if dry_run:
        return TEXT('dry-run', what=what)
    if not have:
        rc, _, err = run(repo, 'tag', '-a', tag, '-m', tag, rtip)
        if rc != 0:
            raise Refused(TEXT('tag.failed', err=err.strip()[-300:]))
    rc, _, err = run(repo, 'push', remote, f'refs/tags/{tag}:refs/tags/{tag}')     # never --force / +refspec
    if rc != 0:
        raise Refused(TEXT('tag.push-failed', tag=tag, remote=remote, err=err.strip()[-600:]))
    return TEXT('pushed', what=what)


def publish(plan_dir, items, wl, inst, name, item_id, remote=None, branch=None, dry_run=False, run=git, home=None,
            changelog=True, today=None, tag=None):
    """-> a one-paragraph report of what was (or would be) pushed. Raises Refused with the reason."""
    if tag is not None and not TAG_NAME.match(tag):
        raise Refused(TEXT('tag.name', tag=f'{tag!r}'))
    it = items.get(item_id)
    if not it:
        raise Refused(TEXT('no-item', i=item_id))
    if not asked_by_user(items, item_id):
        raise Refused(TEXT('not-asked', i=item_id))
    if it.get('state') != 'claimed' or it.get('instance') not in (inst, None) or (wl and it.get('by') != wl):
        raise Refused(TEXT('not-claimed', i=item_id))
    repos = change_repos(plan_dir)
    if name not in repos:
        raise Refused(TEXT('not-our-repo', name=f'{name!r}', repos=", ".join(sorted(repos)) or "none"))
    repo, base = repos[name]
    rc, out, err = run(repo, 'remote')
    remotes = out.split() if rc == 0 else []
    if not remotes:
        raise Refused(TEXT('no-remote', name=name))
    if remote is None:
        remote = 'origin' if 'origin' in remotes else (remotes[0] if len(remotes) == 1 else None)
        if remote is None:
            raise Refused(TEXT('several-remotes', name=name, remotes=", ".join(remotes)))
    elif remote not in remotes:
        raise Refused(TEXT('no-such-remote', name=name, remote=f'{remote!r}', remotes=", ".join(remotes)))
    rc, url, _ = run(repo, 'remote', 'get-url', '--push', remote)
    url = url.strip()
    if rc != 0 or not CLOUD_URL.match(url):
        raise Refused(TEXT('not-cloud', name=name, remote=remote, url=url or "unreadable"))
    rc, _, err = run(repo, 'fetch', remote)
    if rc != 0:
        raise Refused(TEXT('fetch-failed', remote=remote, err=err.strip()[-400:]))
    branch = branch or remote_branch(repo, remote, run)
    if not branch:
        raise Refused(TEXT('no-default-branch', remote=remote))
    rc, rtip, _ = run(repo, 'rev-parse', '--verify', '-q', f'refs/remotes/{remote}/{branch}')
    rtip = rtip.strip()
    if rc != 0 or not rtip:
        raise Refused(TEXT('first-publish', remote=remote, branch=branch))
    if tag is not None:
        return publish_tag(repo, name, remote, branch, rtip, tag, dry_run, run)
    rc, ltip, err = run(repo, 'rev-parse', '--verify', f'{base}^{{commit}}')
    ltip = ltip.strip()
    if rc != 0:
        raise Refused(TEXT('no-base', base=base, err=err.strip()))
    if ltip == rtip:
        return TEXT('already-at', name=name, remote=remote, branch=branch, base=base, ltip=ltip[:7])
    if run(repo, 'merge-base', '--is-ancestor', ltip, rtip)[0] == 0:
        return TEXT('already-contains', name=name, remote=remote, branch=branch, base=base, ltip=ltip[:7])
    if run(repo, 'merge-base', '--is-ancestor', rtip, ltip)[0] != 0:
        raise Refused(TEXT('diverged', remote=remote, branch=branch, rtip=rtip[:7], base=base, ltip=ltip[:7]))
    rc, stat, _ = run(repo, 'diff', '--shortstat', rtip, ltip)
    stat = stat.strip() or TEXT('no-changes')
    sha, section = ltip, ''
    if changelog:
        # R3598: the section for this upload goes up with it (one commit on base), not one upload later
        csha, section = changelog_commit(repo, base, rtip, ltip, item_id, run, today)
        sha = csha or ltip
    privacy_scan(plan_dir, repo, f'{rtip}..{sha}', run, home)     # the changelog commit too
    what = TEXT('what', name=name, base=base, ltip=ltip[:7], remote=remote, branch=branch, rtip=rtip[:7], stat=stat)
    if sha != ltip:
        n = section.count('\n- ')
        what += TEXT('what.changelog', changelog=CHANGELOG, n=n)
        if dry_run:
            return TEXT('dry-run', what=what) + ':\n' + section
        rc, head, _ = run(repo, 'symbolic-ref', '--short', 'HEAD')
        if head.strip() != base:
            raise Refused(TEXT('not-on-base', repo=repo, base=base, changelog=CHANGELOG))
        why = release.fast_forward(repo, ltip, sha)[1]   # local base first: never ahead remotely (R21439: or taken back)
        if why:
            raise Refused(TEXT('changelog-not-taken', base=base, changelog=CHANGELOG, err=why))
        what += TEXT('what.commit', sha=sha[:7], base=base)
    if dry_run:
        return TEXT('dry-run', what=what)
    rc, _, err = run(repo, 'push', remote, f'{sha}:refs/heads/{branch}')   # never --force / +refspec
    if rc != 0:
        raise Refused(TEXT('push-failed', remote=remote, err=err.strip()[-600:]))
    return TEXT('pushed', what=what)


def main(a, who):
    """`ab publish` from cli.main: a.repo, a.item, a.remote, a.branch, a.dry_run."""
    from .boardclient import open_board
    b = open_board(who['board'])     # R14784: through the board service, as `ab`
    plan_dir = os.path.dirname(os.path.abspath(b.root))
    try:
        print(publish(plan_dir, b.fold(), who['workload'], who['instance'], a.repo, a.item, a.remote, a.branch, a.dry_run,
                      changelog=not getattr(a, 'no_changelog', False), tag=getattr(a, 'tag', None)))
    except Refused as e:
        print(f'ab publish: {e}', file=sys.stderr)
        return 4
    return 0


def add_parser(sub):
    s = sub.add_parser('publish', help=TEXT('help'))
    s.add_argument('repo', help=TEXT('help.repo'))
    s.add_argument('--item', required=True, help=TEXT('help.item'))
    s.add_argument('--remote', help=TEXT('help.remote'))
    s.add_argument('--branch', help=TEXT('help.branch'))
    s.add_argument('--dry-run', action='store_true', help=TEXT('help.dry-run'))
    s.add_argument('--no-changelog', action='store_true', help=TEXT('help.no-changelog', changelog=CHANGELOG))
    s.add_argument('--tag', metavar='vX.Y.Z', help=TEXT('help.tag'))
    return s
