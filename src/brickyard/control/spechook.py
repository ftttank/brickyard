"""commit-msg hook for a plan family's knowledge repo (R1129 = 1B + hook, R1197).

Instances change the spec in task_plan.md themselves once the user decided on the board, and commit straight
to the knowledge repo's master; git log is the decision history, a revert is `git revert`. This hook is the
guard ("what can be intercepted must not rely on memory"):

- a commit whose staged task_plan.md changes `## Goal`, `## Direction` or `## Workloads` must
  cite, in its message, an item the user answered (to=user and done) or wrote (from=user);
- any other change (findings.md, other sections) needs nothing. (`## Goal Ledger` was dropped, R445, and
  `## Principles`, R2472: a leftover one is an ordinary section, so removing it needs no citation.)

Installed as `.git/hooks/commit-msg` of the knowledge repo:  exec python -m brickyard.control.spechook "$1"
Git runs hooks from the top of the work tree, so the repo is the cwd and the board is `<repo>/_board`.
"""
import argparse
import os
import re
import subprocess
import sys

from ..board import Board
from ..winproc import quiet_kw

PLAN = 'task_plan.md'
USER_KEYS = ('goal', 'direction', 'workloads')
_H2 = re.compile(r'^##\s+(.+?)\s*#*\s*$')
_REF = re.compile(r'\bR(\d+)\b')


def section_key(title):
    """`Goal (…)` -> 'goal'; `Goal Ledger` -> 'goal ledger' (not the Goal); others -> lower-cased words."""
    words = re.sub(r'\([^)]*\)', ' ', title).lower()
    words = re.sub(r'[^a-z0-9 ]', ' ', words).split()
    if words[:2] == ['goal', 'ledger']:
        return 'goal ledger'
    if words and words[0] in USER_KEYS:
        return words[0]
    return ' '.join(words)


def sections(text):
    """-> {key: body text} of the level-2 sections (fenced code is not a heading). Text before the first
    `##` is keyed ''."""
    out, key, buf, fence = {}, '', [], False
    for ln in (text or '').splitlines():
        if ln.strip().startswith('```'):
            fence = not fence
        m = None if fence else _H2.match(ln)
        if m:
            out[key] = out.get(key, '') + '\n'.join(buf)
            key, buf = section_key(m.group(1)), []
        else:
            buf.append(ln.rstrip())
    out[key] = out.get(key, '') + '\n'.join(buf)
    return {k: v.strip() for k, v in out.items()}


def changed_sections(old, new):
    a, b = sections(old), sections(new)
    return {k for k in set(a) | set(b) if a.get(k) != b.get(k)}


def refs(message):
    """Item ids cited in a commit message (git's `#` comment lines ignored)."""
    body = '\n'.join(ln for ln in message.splitlines() if not ln.startswith('#'))
    return ['R' + n for n in dict.fromkeys(_REF.findall(body))]


def user_decided(item):
    return item.get('from') == 'user' or (item.get('to') == 'user' and item.get('state') == 'done')


def check(old, new, message, items):
    """-> None if the commit may go in, else the reason it may not."""
    changed = changed_sections(old, new)
    need_user = sorted(changed & set(USER_KEYS))
    if not need_user:
        return None
    cited = refs(message)
    known = [r for r in cited if r in items]
    if any(user_decided(items[r]) for r in known):
        return None
    what = ', '.join(f'## {k.capitalize()}' for k in need_user)
    return (f'{PLAN}: this commit changes {what}, which only changes on the user\'s call (R1129). Cite in the '
            f'message an item the user answered or wrote (cited: {", ".join(cited) or "none"}'
            f'{"; none of them is a user decision" if known else ""}).')


def _git(repo, *args):
    r = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, encoding='utf-8',
                       stdin=subprocess.DEVNULL, **quiet_kw())
    return r.returncode, r.stdout


def staged_plan(repo):
    """-> (old, new) task_plan.md text, or None when the commit does not touch it."""
    code, out = _git(repo, 'diff', '--cached', '--name-only', '--', PLAN)
    if code != 0 or not out.strip():
        return None
    code, old = _git(repo, 'show', f'HEAD:{PLAN}')
    if code != 0:
        old = ''
    code, new = _git(repo, 'show', f':{PLAN}')
    if code != 0:
        new = ''          # deleted
    return old, new


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m brickyard.control.spechook', description=__doc__.split('\n')[0])
    ap.add_argument('msgfile')
    ap.add_argument('--repo', default='.')
    ap.add_argument('--board', default=None, help='default: <repo>/_board')
    a = ap.parse_args(argv)
    repo = os.path.abspath(a.repo)
    pair = staged_plan(repo)
    if pair is None:
        return 0
    with open(a.msgfile, encoding='utf-8', errors='replace') as fh:
        message = fh.read()
    board = Board(a.board or os.path.join(repo, '_board'))
    items = board.fold() if board.exists() else {}
    why = check(pair[0], pair[1], message, items)
    if why is None:
        return 0
    if not board.exists():
        why += f' (no board at {board.root})'
    print(f'commit refused by brickyard spechook: {why}', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
