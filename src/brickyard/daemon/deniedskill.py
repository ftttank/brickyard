"""R6087 (user answer R6065 = C): a kind of shell call the permission check refused 2+ times is no longer put to
the user as a question. Nearly every answer was "rewrite" (chained commands, or deliberate boundaries such as a
merge in a worktree), and an answer reached no later instance. Instead the daemon writes the kind of call and how to
do it instead into the family's own Just-in-time skill `<family dir>/skills/jit/denied/RULE.md`, one
`PreToolUse Bash,PowerShell command <pattern>` trigger line and one paragraph per kind (`each: trigger`), and
commits that file to the family's plan repo (the user sees it in git and can delete a line). The runtime's
action-rules hook then gives that paragraph just before the next instance runs the same kind of call.

The few cases where a grant is really missing are no longer asked by the daemon: the instance that cannot go on
asks with `--type unblock` or a question card.
"""
import os
import re
import subprocess

from .. import promptclass
from ..control.common import atomic_write
from ..frontmatter import front_matter
from ..prompttext import texts
from ..winproc import quiet_kw

TEXT = texts(__file__)

TOPIC = 'denied'
SHELLS = 'Bash,PowerShell'
CHAIN_KEY = 'Bash: chained command'
# a chaining operator before any quote (so `--result "a; b"` is not one), or a VAR=… prefix
CHAIN_PATTERN = r'^[^"\'\n]*?(?:&&|\|\||;)|^\s*[A-Za-z_]\w*=\S'
CHAIN_RE = re.compile(CHAIN_PATTERN)
CLASS_RE = re.compile(r'^class:.*\n(?:[ \t]+- .*\n)*', re.M)     # the `class:` line and its list


def rule_path(family_dir):
    from .. import knowledge as kn      # R9083-2: the family's skills/ sit in its knowledge home
    return os.path.join(kn.home(family_dir), 'skills', 'jit', TOPIC, 'RULE.md')


def chained(text):
    return bool(CHAIN_RE.search(text or ''))


# R6364 (user answer R6366 = A): the program the call runs, at the start of the command (a path and `.exe` allowed,
# PowerShell's `& "…"` too), then its options (`-C <dir>` / `-c <config>` take their argument), then the first
# word after them: the same two words turnaudit.denial_key makes the kind of. A word that only shows up in an
# argument (`git commit -m "… merge …"`, `ab post --body "… git checkout …"`) is no such call.
PROGRAM = r'(?i)^(?:&\s*)?["\']?(?:[^\s"\']*[/\\])?{h}(?:\.exe)?["\']?'
OPTIONS = r'(?:\s+-[Cc]\s+(?:"[^"]*"|\'[^\']*\'|\S+)|\s+-(?![Cc]\s)\S+)*'


def pattern_of(key):
    """`Bash: git merge` -> a regex for the same kind of call (the program word first, then the next word after
    its options), or None for a key that names no shell command (Edit, Write: no command to match)."""
    if key == CHAIN_KEY:
        return CHAIN_PATTERN
    tool, _, words = key.partition(': ')
    if tool not in ('Bash', 'PowerShell') or not words.strip():
        return None
    head, _, nxt = words.strip().partition(' ')
    prog = PROGRAM.replace('{h}', re.escape(head))
    if not nxt:
        return prog + r'(?:\s|$)'
    return prog + OPTIONS + r'\s+["\']?(?:[^\s"\']*[/\\])?' + re.escape(nxt) + r'(?=[\s"\']|$)'


def granted_forms(key, rules):
    """The allow rules (`Bash(<body>)`) whose body is the same kind of call as `key`: the kind is allowed in
    those forms, so a refusal of it was about the form, not the kind. R8247: such a kind gets no line (a line
    keyed on the program, e.g. `python abx.py`, fires on every granted call too and says the opposite of the
    brief)."""
    from ..turnaudit import denial_key
    tool = key.partition(': ')[0]
    out = []
    for r in rules or ():
        if r.startswith(tool + '(') and r.endswith(')') and denial_key(tool, r[len(tool) + 1:-1]) == key:
            out.append(r[len(tool) + 1:-1])
    return out


# kinds refused on purpose whose way instead is known (the user answered rewrite on them before R6087)
def known():
    return {
        'Bash: git merge': TEXT('known.git-merge'),
        'Bash: git checkout': TEXT('known.git-checkout'),
    }


def text_of(key, k):
    """The paragraph for one refused kind: what was refused (count, one example) and what to do instead. A kind
    with a granted form is not written at all (R8247, the daemon checks granted_forms first)."""
    if key == CHAIN_KEY:
        return TEXT('chain')
    if key in known():
        return known()[key]
    ex = ''
    if k.get('examples'):
        ex = TEXT('example', example=k['examples'][0].split(': ', 1)[-1].replace('`', "'").replace('\n', ' ')[:160])
    what = TEXT('refused', call=key.split(": ", 1)[-1], n=k.get("n", 2), ex=ex)
    if k.get('reasons'):    # R7619: the classifier said why; a rule of the family's own may be what refused it
        return what + TEXT('refused.reasons', reasons='、'.join(k['reasons'][:3]))
    return what + TEXT('refused.no-reason')


def read(family_dir):
    """-> (trigger patterns, paragraphs) of the family's denied skill; ([], []) when there is none."""
    try:
        with open(rule_path(family_dir), encoding='utf-8') as fh:
            raw = fh.read()
    except OSError:
        return [], []
    fm = front_matter(raw) or {}
    trig = fm.get('trigger') or []
    pats = [t.split(None, 3)[3].strip() for t in ([trig] if isinstance(trig, str) else trig)
            if len(t.split(None, 3)) == 4]
    lines = raw.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), 0)
    body = '\n'.join(lines[end + 1:])
    return pats, [b.strip() for b in re.split(r'\n[ \t]*\n', body) if b.strip()]


def own_class(family_dir):
    """R17493: the `class:` lines a family put in its file itself, kept when a kind is added; '' when there are none,
    they do not parse, or they say `interface` alone (what this file wrote before, which kept it out of the review)."""
    try:
        with open(rule_path(family_dir), encoding='utf-8') as fh:
            raw = fh.read()
    except OSError:
        return ''
    cls = promptclass.read((front_matter(raw) or {}).get('class'))
    m = CLASS_RE.search(raw) if cls and promptclass.needs_review(cls) else None
    return m.group() if m else ''


def compose(pats, paras, cls=''):
    head = CLASS_RE.sub(lambda m: cls, TEXT('head'), count=1) if cls else TEXT('head')
    return (head + ''.join(f'  - PreToolUse {SHELLS} command {p}\n' for p in pats) + '---\n'
            + '\n\n'.join(paras) + '\n')


def add(family_dir, entries):
    """Add (pattern, paragraph) pairs whose pattern is not in the file yet. -> the patterns added."""
    pats, paras = read(family_dir)
    if len(pats) != len(paras):      # edited by hand into a shape the hook would refuse: leave it as it is
        raise ValueError(f'{rule_path(family_dir)}: {len(pats)} trigger lines but {len(paras)} paragraphs')
    new = []
    for p, t in entries:
        if p and p not in pats:
            pats.append(p)
            paras.append(t)
            new.append(p)
    if new:
        os.makedirs(os.path.dirname(rule_path(family_dir)), exist_ok=True)
        atomic_write(rule_path(family_dir), compose(pats, paras, own_class(family_dir)))
    return new


def _git(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace', timeout=60, **quiet_kw())
    if p.returncode != 0:
        raise RuntimeError(f'git {" ".join(args[:2])}: {(p.stderr or p.stdout).strip()[:200]}')
    return p.stdout


def commit(family_dir, message):
    """Commit the skill file alone. -> (sha or None, error or None). Not a repo / a refusal is returned: the file
    already took effect (the hook reads it from disk). R11627: git runs in the file's own folder, so the commit
    lands in the repository that holds it (the knowledge repository <plan folder>/.brickyard since R11254, whose
    files the plan folder's git does not track: run there, every commit failed and the kind stayed `uncommitted`)."""
    repo, name = os.path.split(rule_path(family_dir))
    try:
        _git(repo, 'add', '--', name)
        _git(repo, 'commit', '-q', '-m', message, '--', name)
        return _git(repo, 'rev-parse', 'HEAD').strip(), None
    except Exception as e:
        return None, str(e)
