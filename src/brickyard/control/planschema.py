"""Plan format ab/v1: the checks reconcile runs on a daemon-managed task_plan.md (R1520; docs/plan.md).

A plan is daemon-managed when its task_plan.md has a `## Workloads` table (spec.py). For such a
plan, `check(text)` returns the format problems as strings; load_spec appends them to the spec's
`errors`, so they show under "Spec problems" on the dashboard next to the Workloads problems. Like
those, they are only reported: nothing raises and task_plan.md is never rewritten.

The rules are the ones planning-with-files format v2 already states for daemon-managed plans; none
is new (see docs/plan.md for each rule's source):
- `## Goal` exists, once, and is not empty. (`## Goal Ledger` was dropped, R445 / R449 = B: progress and
  evidence live on the board and in git; a leftover section is not read and not reported.)
- `## Direction` is optional (a plan may hold still-in-force user decisions as board
  pending-user items instead); if present, it appears once (no line cap, R13568).
What the Goal / Direction lines say is checked by `ab plan lint` (control/goalcheck.py, R13580), not here:
this check also gates the console's save of task_plan.md, and the user's own wording is not refused.
- `## Next Step` is retired (live state is the board-state block in dashboard.md).
A plan may declare its version in a comment `<!-- plan-format: ab/v1 -->`; with none it is read as
v1, and an unknown version is reported once and not checked further.
"""
import re

VERSION = 'ab/v1'
PREFIX = f'plan format ({VERSION}): '
REQUIRED = ('goal',)
RETIRED = {'next step': 'retired under the daemon: live state is `## Board state` in dashboard.md '
                        '(`ab inbox --all`); remove the section'}
KNOWN = REQUIRED + ('direction', 'workloads', 'current phase', 'phases', 'archived phases', 'decisions made') + tuple(RETIRED)
_VER = re.compile(r'<!--\s*plan-format:\s*(\S+?)\s*-->', re.I)
_H2 = re.compile(r'^##\s+(.+?)\s*#*\s*$')
_COMMENT = re.compile(r'<!--.*?-->', re.S)


def _sections(text):
    """-> [(name lowercased, heading text, [body lines])] for level-2 headings outside code fences."""
    out = []
    fence = False
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith('```'):
            fence = not fence
        m = None if fence else _H2.match(s)
        if m:
            out.append((m.group(1).strip().lower(), m.group(1).strip(), []))
        elif out:
            out[-1][2].append(ln)
    return out


def _content(lines):
    """Body lines with HTML comments and blank lines dropped."""
    body = _COMMENT.sub('', '\n'.join(lines))
    return [ln for ln in body.splitlines() if ln.strip()]


def _goal_span(lines):
    """-> (start, end) line indexes of the first `## Goal` section's body (heading excluded), or None."""
    fence, start = False, None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith('```'):
            fence = not fence
        m = None if fence else _H2.match(s)
        if not m:
            continue
        if start is not None:
            return start, i
        if m.group(1).strip().lower() == 'goal':
            start = i + 1
    return None if start is None else (start, len(lines))


def goal_text(text):
    """The `## Goal` body as one line: comments and blank lines dropped, lines joined by a space ('' if none)."""
    lines = (text or '').splitlines()
    span = _goal_span(lines)
    if span is None:
        return ''
    return ' '.join(ln.strip() for ln in _content(lines[span[0]:span[1]]))


def replace_goal(text, goal):
    """R1891: `text` with the `## Goal` body replaced by `goal` (one line). The section's `<!-- -->` comments
    stay (in order, before the goal), as do its trailing blank lines and every other section. -> new text;
    ValueError when there is no `## Goal` section or `goal` is empty."""
    goal = ' '.join((goal or '').split())
    if not goal:
        raise ValueError('the Goal cannot be empty')
    nl = '\r\n' if '\r\n' in (text or '') else '\n'
    lines = (text or '').splitlines()
    span = _goal_span(lines)
    if span is None:
        raise ValueError('task_plan.md has no `## Goal` section')
    body = lines[span[0]:span[1]]
    keep, inside = [], False
    for ln in body:
        s = ln.strip()
        if inside or s.startswith('<!--'):
            keep.append(ln)
            rest = s if inside else s[4:]
            inside = '-->' not in rest
    trail = 0
    while trail < len(body) and not body[len(body) - 1 - trail].strip():
        trail += 1
    if not trail and span[1] < len(lines):
        trail = 1
    new = lines[:span[0]] + keep + [goal] + [''] * trail + lines[span[1]:]
    out = nl.join(new)
    return out + nl if (text or '').endswith(('\n', '\r')) else out


def check(text):
    """-> [problem str]; [] for a plan that follows ab/v1. Never raises."""
    text = text or ''
    m = _VER.search(text)
    if m and m.group(1).lower() != VERSION:
        return [f'plan format: task_plan.md declares {m.group(1)!r}; this brickyard knows only {VERSION}, '
                'so the plan format is not checked']
    secs = _sections(text)
    errs = []
    seen = {}
    for name, head, _ in secs:
        seen[name] = seen.get(name, 0) + 1
    for name in KNOWN:
        if seen.get(name, 0) > 1:
            errs.append(f'`## {name.title()}` appears {seen[name]} times (only the first is read)')
    for name in REQUIRED:
        if name not in seen:
            errs.append(f'no `## {name.title()}` section')
    first = {}
    for name, head, body in secs:
        first.setdefault(name, (head, body))
    if 'goal' in first and not _content(first['goal'][1]):
        errs.append('`## Goal` is empty')
    # R13568: no line cap on `## Direction` (a cap cuts rules still in force; what stays is decided line by line)
    for name, why in RETIRED.items():
        if name in first:
            errs.append(f'`## {first[name][0]}`: {why}')
    return [PREFIX + e for e in errs]
