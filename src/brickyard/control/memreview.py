"""R13573 (R13311-1 / R13315-1, R13359): the memory that is not knowledge/ goes through the same keep / rewrite /
delete review as the entries (knowstale.review_body), called up when it is written or changed.

The units, each with a text hash (units):
    task_plan.md   one unit per content line of `## Goal` and `## Direction` (the goal and direction the user set)
    skills/<k>/<t> this plan's own rules (<knowledge home>/skills/<k>/<t>/RULE.md, ui/memory.py's 'skills' kind)
    actionrules/<k>/<t>  the rules every family shares: brickyard code (src/brickyard/actionrules); only in the
                   family whose mapped repos hold that folder (the one that maintains the engine), so one review
                   per change, not one per family
    guardrails.json, approval.json  the family's two configs (<plan>/.brickyard/)
    user-prefs     the `[user]` section of the user's config.toml (userprefs.path()): one file for the machine,
                   so it goes with actionrules to the engine family
A unit whose hash differs from the one last seen (knowstale.written_entries over state 'mem_seen') is listed in the
next review; the first pass only records the hashes (R13376 went through the stock); what a review listed is taken
as seen once that review is over, so its own change calls up no new one.

Who decides (the review's text, section): rules by misfiring, duplication and whether there is a clear moment that
calls on them; a misfiring or duplicate rule (or sentence of one) is deleted by the reviewer without asking
(R13323, R13340 as changed in R13373), no record of a rule's effect is kept; a plan rule is changed in place (same
repository as knowledge/), a shared rule through a card to the brickyard workload (engine code, merge queue). The
goal, the direction and the preferences only the user decides (R13315); the two configs too (dropping an approval
class widens permissions, R1446; a guardrail is a number the user watches): the reviewer asks the user in one
question card. A goal/direction line is listed by its text, not its line number (lines move)."""
import hashlib
import os
import re

from .common import paths

SECTIONS = ('goal', 'direction')
PREFS = 'user-prefs'
_USER_SEC_RE = re.compile(r'^\s*\[user\]\s*$(.*?)(?=^\s*\[|\Z)', re.M | re.S)


def _sig(text):
    return hashlib.sha1((text or '').replace('\r\n', '\n').encode('utf-8')).hexdigest()[:16]


def _read(p):
    try:
        with open(p, encoding='utf-8', errors='replace', newline='') as fh:
            return fh.read()
    except OSError:
        return None


def plan_lines(text):
    """-> the content lines (stripped; comments and blank lines dropped) of the Goal and Direction sections."""
    from .planschema import _content, _sections
    out = []
    for name, _, body in _sections(text or ''):
        if name in SECTIONS:
            out += [ln.strip() for ln in _content(body) if ln.strip()]
    return out


def engine_repo(repo_map):
    """-> the mapped repo that holds brickyard's shared rules (src/brickyard/actionrules), or ''."""
    for k in sorted(repo_map or {}):
        root = repo_map[k]
        if root and os.path.isdir(os.path.join(root, 'src', 'brickyard', 'actionrules')):
            return root
    return ''


def _rule_dirs(base):
    """-> [(k/t, RULE.md path)] of a skills folder (<base>/<k>/<t>/RULE.md)."""
    out = []
    try:
        kinds = sorted(os.listdir(base))
    except OSError:
        return out
    for k in kinds:
        try:
            topics = sorted(os.listdir(os.path.join(base, k)))
        except OSError:
            continue
        for t in topics:
            p = os.path.join(base, k, t, 'RULE.md')
            if os.path.isfile(p):
                out.append((f'{k}/{t}', p))
    return out


def files(family, repo_map):
    """-> {unit name or 'task_plan.md': path} of every file a unit is read from (prefs: the config.toml)."""
    from .. import knowledge as kn
    from ..daemon.policy import APPROVAL_FILE
    from ..guardrails import spec_path
    out = {'task_plan.md': paths(family)['plan'], 'guardrails.json': spec_path(family),
           'approval.json': os.path.join(family, kn.HOME_DIR, APPROVAL_FILE)}
    out.update({f'skills/{n}': p for n, p in _rule_dirs(os.path.join(kn.home(family), 'skills'))})
    eng = engine_repo(repo_map)
    if eng:
        from .. import userprefs
        out.update({f'actionrules/{n}': p
                    for n, p in _rule_dirs(os.path.join(eng, 'src', 'brickyard', 'actionrules'))})
        out[PREFS] = userprefs.path()
    return out


def units(family, repo_map):
    """-> ({unit: text hash}, {unit: goal/direction line text}). A task_plan.md line is the unit
    'task_plan.md#<hash of the line>'; a missing file is no unit."""
    sigs, lines = {}, {}
    for n, p in files(family, repo_map).items():
        text = _read(p)
        if text is None:
            continue
        if n == 'task_plan.md':
            for ln in plan_lines(text):
                s = _sig(ln)
                sigs[f'task_plan.md#{s}'] = s
                lines[f'task_plan.md#{s}'] = ln
        elif n == PREFS:
            m = _USER_SEC_RE.search(text)
            if m and m.group(1).strip():
                sigs[n] = _sig(m.group(1).strip())
        else:
            sigs[n] = _sig(text)
    return sigs, lines


def fingerprint(family, repo_map):
    """-> a hash of the unit files' paths, sizes and mtimes (os.stat only), for knowstale.gate_key: an edit of
    task_plan.md or config.toml moves no HEAD."""
    h = hashlib.sha1()
    for n, p in sorted(files(family, repo_map).items()):
        try:
            s = os.stat(p)
        except OSError:
            continue
        h.update(f'{n}|{s.st_size}|{s.st_mtime_ns}\n'.encode('utf-8'))
    return h.hexdigest()[:16]


WHY = 'written or changed since the last pass'


def rows(names, lines, family, repo_map):
    """-> [(listed name, row text)] of the review's memory part, one row per file (the goal/direction lines of
    task_plan.md go under one row, each quoted)."""
    fs = files(family, repo_map)
    out = []
    plan = [lines[n] for n in names if n.startswith('task_plan.md#') and n in lines]
    if plan:
        quoted = '\n'.join(f'    > {ln}' for ln in plan)
        out.append(('task_plan.md', f'{len(plan)} Goal / Direction line{"s" if len(plan) > 1 else ""} {WHY} '
                                    f'(the user decides; {fs["task_plan.md"]}):\n{quoted}'))
    for n in names:
        if n.startswith('task_plan.md#'):
            continue
        p = fs.get(n, '').replace('\\', '/')
        if n.startswith('skills/'):
            what = f'this plan\'s rule, {WHY} ({p}, the repository of knowledge/: change it in place)'
        elif n.startswith('actionrules/'):
            what = f'a rule every family shares, {WHY} (brickyard code {p}: a change is a card to brickyard)'
        elif n == PREFS:
            what = f'the user\'s preferences ([user] of {p}), {WHY} (the user decides)'
        else:
            what = f'this family\'s config, {WHY} ({p}; the user decides)'
        out.append((n, what))
    return out


def section(mem_rows):
    """The review's part for the memory that is not knowledge/ (mem_rows: rows())."""
    lines = '\n'.join(f'- memory: {n}: {what}' for n, what in mem_rows)
    return (f'Other memory to go through, keep / rewrite / delete (R13573: the same pass, for the goal, direction, '
            f'rules, preferences and configs; called up because their text changed):\n\n{lines}\n\n'
            'Go through each one unit by unit (a rule one by one, a goal/direction line one by one, a config entry by '
            'entry), sentence by sentence, as above: a sentence stays only when there is a clear moment that calls '
            'on it and nothing else already says it. A line or rule the user just wrote or answered (git log names '
            'a user item) is kept. Then:\n'
            '- a rule (skills/, actionrules/): it misfires (fires at moments it does not fit) or repeats another '
            'rule, the code or docs -> delete it (or the sentence) yourself, no question to the user (R13323, '
            'R13340); a rule with no clear moment that calls on it -> rewrite it to name that moment, or ask the '
            'user with delete as your pick. No record of how often a rule fired or was followed. A plan rule: '
            'change skills/ and commit it with `ab plan knowledge commit`; a shared rule (actionrules/, brickyard '
            'code): this card changes no code, post the change as a card: `ab post --to brickyard --parent <id> '
            '--title ... --body ...`.\n'
            '- a goal / direction line, the preferences, guardrails.json or approval.json: only the user decides '
            '(R13315; dropping an approval class widens permissions): out of date or of no use -> one question card '
            'to the user (`ab post --to user --kind request`) with each line and the rewrite or delete you propose; '
            'change nothing yourself. A goal/direction line that says how it is done now or how far it got belongs '
            'in a knowledge entry with an anchor: propose moving it.\n'
            'In the result write one line per listed memory, its name first (`task_plan.md`, `skills/<k>/<t>`, '
            '`actionrules/<k>/<t>`, `user-prefs`, `guardrails.json`, `approval.json`): '
            '`<name>: keep | rewrite | delete | asked <card id> — <reason>`.')
