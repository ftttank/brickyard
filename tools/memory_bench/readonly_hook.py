"""R21543: what a shell command of an answering session may do: read, inside its own folder. Same rule in every condition.

    readonly_hook.py <folder>      PreToolUse hook for Bash: JSON on stdin, allow or deny on stdout

Claude Code's own rules can not say this: without it `cd repo && git log` is refused, and the history the prompt
promises could not be read. Standard library only: it starts once per command.
"""
import json
import posixpath
import re
import shlex
import sys

COMMANDS = set('cd ls pwd cat head tail grep egrep fgrep rg sed awk sort uniq wc cut tr nl tac rev comm diff find jq '
               'echo printf true false test [ file stat du basename dirname column fold seq git ab'.split())
KEYWORDS = {'for', 'while', 'if', 'do', 'done', 'then', 'else', 'elif', 'fi', '!', '{', '}', 'time'}
GIT = {'log', 'show', 'grep', 'blame', 'diff', 'status', 'rev-parse', 'rev-list', 'ls-files', 'ls-tree', 'cat-file',
       'shortlog', 'describe', 'name-rev', 'merge-base'}
WRITES = {'sed': r'-[a-zA-Z]*i|--in-place', 'find': r'-(exec|execdir|ok|okdir|delete|fprint.*|fls)$',
          'sort': r'-o|--output', 'git': r'--output|-O|--open-files-in-pager|--ext-diff|-c$|--exec-path'}
OWN_OUTPUT = re.compile(r'/\.claude/projects/[^/]*/[^/]*/tool-results/')     # a long result, saved for this session
WHY = ('This session may only read, inside its own folder: ls, cat, head, tail, grep, sed -n, awk, sort, cut, find, jq, '
       'git log|show|grep|blame|diff (also after cd), and ab show|list where there is a board. ')


def norm(p):
    p = re.sub(r'[\\/]+', '/', p).lower()
    return re.sub(r'^/([a-z])(?=/|$)', r'\1:', p)


def place(word, here):
    w = norm(word)
    return posixpath.normpath(w if re.match(r'[a-z]:', w) else posixpath.join(here, w)).rstrip('/')


def leaves(word, here, root):
    """Does this word name a place outside `root`? `here`, `root`: normal forms."""
    if re.match(r'(~|\$\{?(HOME|USERPROFILE|OLDPWD)\}?)([\\/]|$)', word):
        return True
    w = norm(word)
    if OWN_OUTPUT.search(w) and '..' not in w:
        return False
    if w == '/dev/null' or not (re.match(r'[a-z]:(/|$)', w) or re.match(r'/[a-z]', w) or '..' in w.split('/')):
        return False
    p = place(word, here)
    return p != root and not p.startswith(root + '/')


def commands(text):
    """The simple commands of a shell line, quotes respected -> [[word, ..]]; redirections are words of their own."""
    lex = shlex.shlex(text.replace('\\\n', ' '), posix=True, punctuation_chars=';|&()<>\n')
    lex.whitespace, lex.whitespace_split, lex.commenters = ' \t\r', True, ''
    out = [[]]
    for w in lex:
        if w and set(w) <= set(';|&()\n'):
            out.append([])
        else:
            out[-1].append(w)
    return [c for c in out if c]


def look(text, here, root):
    """-> (the words that name a place outside, the folder after the command). A line that can not be read: no words."""
    here, root, away = norm(here).rstrip('/'), norm(root).rstrip('/'), []
    try:
        cmds = commands(text)
    except ValueError:
        return [], here
    for c in cmds:
        c = [w for w in c if w not in KEYWORDS]
        pattern = c[0] in ('grep', 'egrep', 'fgrep', 'rg', 'sed', 'awk') if c else False
        for w in c[1:] if c else []:
            if pattern and not w.startswith('-') and not re.match(r'(~|\.\.|[A-Za-z]:|/[a-z]/)', w):
                pattern = False                       # the search text itself is no path
                continue
            if leaves(w.split('=', 1)[-1] if w.startswith('-') else w, here, root):
                away.append(w)
        if len(c) > 1 and c[0] == 'cd' and not leaves(c[1], here, root):
            here = place(c[1], here)
    return away, here


def refused(text, here, root):
    """-> why this command may not run, else None."""
    if re.search(r'`|\$\(|<\(|>\(', re.sub(r"'[^']*'", '', text)):
        return 'No command substitution.'
    try:
        cmds = commands(text)
    except ValueError as e:
        return f'Could not read the command: {e}.'
    away, _ = look(text, here, root)
    if away:
        return f'Outside the folder: {away[0]}.'
    for c in cmds:
        for i, w in enumerate(c):
            if set(w) <= set('<>') and '>' in w and (c[i + 1:i + 2] or [''])[0] != '/dev/null':
                return 'No writing to files.'
        c = [w for w in c if w not in KEYWORDS]
        if not c or c[0] == '1' or 'in' == (c[1:2] or [''])[0]:      # the 1 of 2>&1; the head of a for loop
            continue
        if c[0] not in COMMANDS:
            return f'Not allowed: {c[0]}.'
        bad = WRITES.get(c[0])
        if bad and any(re.match(bad, w) for w in c[1:]):
            return f'Not allowed with {c[0]}: an option that writes or runs something.'
        if c[0] in ('sed', 'awk') and re.search(r'system\s*\(|getline|print[^\n]*>|\bw\s+\S+$', ' '.join(c[1:])):
            return f'Not allowed in {c[0]}: writing or running something.'
        if c[0] == 'git':
            rest = c[1:]
            while rest and rest[0].startswith('-'):
                rest = rest[2:] if rest[0] == '-C' else rest[1:]
            if not rest or rest[0] not in GIT:
                return f'Not allowed: git {(rest or [""])[0]}.'
    return None


if __name__ == '__main__':
    sys.stdin.reconfigure(encoding='utf-8')
    data = json.load(sys.stdin)
    no = refused(str((data.get('tool_input') or {}).get('command') or ''), data.get('cwd') or sys.argv[1], sys.argv[1])
    print(json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse', 'permissionDecision': 'deny' if no else 'allow',
        'permissionDecisionReason': WHY + no if no else 'read only'}}))
