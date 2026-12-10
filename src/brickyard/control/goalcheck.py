"""The plan's Goal / Direction lines against the work (R13319, R13315-1; R13580).

Two checks, both only point at lines: the Goal and Direction are the user's (R13315), so nothing here rewrites
task_plan.md.

1. At hand-in (`ab done`, or a wait that delivers) of a card with code commits: the Goal / Direction lines the
   change may overturn (at_done). A line is hit when
   - a code name it mentions (knowstale.entry_names) is defined on a changed line, or added / removed on balance
     (the rule knowstale.name_check uses for knowledge entries), or
   - one of its short Chinese terms (a run of TERM_MIN..TERM_MAX CJK characters between punctuation or spaces,
     e.g. 双人取严 in 逐字主张 → 双人取严 → 脚本把关) is added / removed on balance in the changed lines, or written
     in the card's own result (conclusion / explain / changes).
   Why the result text: a flow a Goal describes in prose (双人取严 above) is mostly replaced by code
   that never spells the Chinese words, so the diff alone misses it; the instance that replaced it names the
   old flow when it says what it did. The cost: a result that only mentions a goal term without changing it is
   asked once too (cli asks once per card and instance; the same call sent again goes through).
   Not caught: a change that overturns a prose line and neither the diff nor the result names any of its terms.
   Commits in repos under the plan dir itself (knowledge/, plan files) are not implementation and are left out.
2. `ab plan lint` / planschema.check: a Goal / Direction line that reads as state (how it is done now, how far
   it got: STATE_RE) belongs in a knowledge entry with an anchor; the Goal keeps intent and limits (R13319).
   stale_names: names a line mentions that none of the plan's repos has any more (lint only: it needs git).
"""
import os
import re

TERM_MIN, TERM_MAX = 4, 10
_SPLIT_RE = re.compile(r'[^一-鿿]+')
_H2_RE = re.compile(r'^##\s+(.+?)\s*#*\s*$')
_COMMENT_RE = re.compile(r'<!--.*?-->', re.S)
SECTIONS = ('goal', 'direction')
# R13319: wording that says where the work stands rather than what is wanted
STATE_RE = re.compile(r'尚未实现|尚未开始|已实现|已建好|已完成|已做完|已上线|正在做|进行中|待用户批准|已发.{0,6}卡|'
                      r'已在 ?R\d+|目前(?:已|还|只|在)|现在(?:已|还|只|在)|还没做|还差|'
                      r'\b(?:not yet (?:implemented|built|done)|in progress|already (?:built|implemented|done)|'
                      r'currently)\b', re.I)


def plan_lines(text):
    """-> [(section, 1-based line number, line)] of the content lines of the first `## Goal` and `## Direction`
    sections: HTML comments, blank lines and fenced code left out."""
    out, sec, seen, fence = [], None, set(), False
    body = _COMMENT_RE.sub(lambda m: '\n' * m.group(0).count('\n'), (text or '').replace('\r\n', '\n'))
    for i, ln in enumerate(body.split('\n'), 1):
        s = ln.strip()
        if s.startswith('```'):
            fence = not fence
            continue
        m = None if fence else _H2_RE.match(s)
        if m:
            name = m.group(1).strip().lower()
            sec = name if name in SECTIONS and name not in seen else None
            seen.add(name)
            continue
        if sec and s and not fence:
            out.append((sec, i, s))
    return out


def terms(line):
    """The short Chinese terms of a line: CJK runs of TERM_MIN..TERM_MAX characters between punctuation, spaces
    and Latin text (a longer run is a sentence, not a name)."""
    return sorted({t for t in _SPLIT_RE.split(line or '') if TERM_MIN <= len(t) <= TERM_MAX})


def names(line):
    from .knowstale import entry_names
    return entry_names(line)


def changed_lines(repo, shas):
    """-> [(path, '+'|'-', line)] of the commits' added / removed lines (tests, comments, imports, blanks left
    out, as knowstale does), or None when git fails."""
    from .knowstale import _git, _is_test, _skip_line
    rows = []
    for sha in shas:
        rc, out = _git(['show', '-U0', '--no-color', '--no-ext-diff', '--format=', sha], repo)
        if rc != 0:
            return None
        path, hunk = '', False
        for ln in out.splitlines():
            if ln.startswith('diff --git '):
                path, hunk = ln.rsplit(' b/', 1)[-1], False
            elif ln.startswith('@@'):
                hunk = True
            elif hunk and ln[:1] in ('+', '-') and not _is_test(path) and not _skip_line(path, ln[1:]):
                rows.append((path, ln[0], ln[1:]))
    return rows


def _net(rows, rx):
    return sum(len(rx.findall(ln)) * (1 if sign == '+' else -1) for _, sign, ln in rows)


def line_hits(line, rows, result_text):
    """-> the names / terms of a Goal or Direction line the change touches (see the module doc)."""
    from .knowstale import _defines
    hit = []
    for n in names(line):
        rx = re.compile(r'(?<![\w-])' + re.escape(n) + r'(?![\w])')
        if any(rx.search(ln) and _defines(ln, n) for *_, ln in rows) or _net(rows, rx):
            hit.append(n)
    for t in terms(line):
        if t in (result_text or '') or _net(rows, re.compile(re.escape(t))):
            hit.append(t)
    return hit


def _under(path, root):
    p, r = (os.path.normcase(os.path.abspath(x)).rstrip('\\/') for x in (path, root))
    return p == r or p.startswith(r + os.sep)


def at_done(fam_dir, item, fields):
    """-> [(section, line number, line, [hits])] of the plan's Goal / Direction lines this card's code commits
    (since its claim, gittrack.task_commits) may overturn; [] when it has none or nothing is hit."""
    from .. import gittrack
    if not fam_dir:
        return []
    try:
        with open(os.path.join(fam_dir, 'task_plan.md'), encoding='utf-8') as fh:
            gl = plan_lines(fh.read())
    except OSError:
        return []
    if not gl:
        return []
    rows = []
    for repo, base in ((item or {}).get('git_base') or {}).items():
        if _under(repo, fam_dir):
            continue
        try:
            shas = [sha for sha, _ in gittrack.task_commits(repo, base, item['id'])]
        except Exception:
            continue
        rows += (changed_lines(repo, shas) if shas else None) or []
    if not rows:
        return []
    f = fields or {}
    text = '\n'.join(str(f.get(k) or '') for k in ('conclusion', 'explain', 'changes'))
    out = []
    for sec, n, ln in gl:
        h = line_hits(ln, rows, text)
        if h:
            out.append((sec, n, ln, h))
    return out


def done_message(item_id, hits):
    shown = '\n'.join(f'  task_plan.md:{n} ({sec.title()}) touches {", ".join(h[:6])}: {ln[:160]}'
                      + ('…' if len(ln) > 160 else '') for sec, n, ln, h in hits[:6])
    return (f'{item_id} changes code that the plan\'s Goal / Direction describes (R13319):\n{shown}\n'
            'Read each line against what you changed. The Goal and Direction are the user\'s (R13315): when a '
            'line no longer holds, do not edit it; post the line and the rewrite you propose to the user (`ab post '
            '--to user --kind request --parent <this card>`: how it is done now goes into a knowledge entry with '
            'an anchor, the line keeps intent and limits) and name that card in explain. When every line still '
            'holds, send the same command again.')


def state_lines(text):
    """-> [(section, line number, the state words)] of Goal / Direction lines that read as state (STATE_RE)."""
    out = []
    for sec, n, ln in plan_lines(text):
        found = sorted({m.group(0) for m in STATE_RE.finditer(ln)})
        if found:
            out.append((sec, n, found))
    return out


def stale_names(text, repo_map, git=None):
    """-> [(section, line number, [names])]: code names a Goal / Direction line mentions that no repo of the plan
    has at HEAD (whole word, `git grep -w`). [] when the plan maps no repo; a repo git can't read keeps the name."""
    from .knowstale import _git
    if not repo_map:
        return []

    def found(name):
        for root in repo_map.values():
            rc, _ = (git or _git)(['grep', '-q', '-w', '-F', '-e', name, 'HEAD', '--', '.'], root)
            if rc != 1:      # 0 found; anything else: git can't tell -> keep it
                return True
        return False

    out = []
    for sec, n, ln in plan_lines(text):
        gone = [x for x in names(ln) if not found(x)]
        if gone:
            out.append((sec, n, gone))
    return out
