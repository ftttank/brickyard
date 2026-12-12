"""The text view of one board item: what `ab show` prints, what `ab claim` prints after claiming (R240), and what
the daemon writes into the brief of an instance it pre-claimed an item for (R240), so a fresh instance can start
work without an inbox -> claim -> show round.

`item_lines(it, items)`: the item's fields, notes, options, commits, body; with `items` (the folded board) also one
line each for its parent, its `after` dependencies and its refs (state, title, result), so the instance does not
`ab show` them one by one. `knowledge_hints(plan_dir, it)`: the few knowledge/ entries that bear on the item
(knowhints.py)."""
from . import gittrack
from . import knowledge as kn
from .board import HUMAN, ITEM_ID_RE, conclusions, late_user_notes
from .thread_context import old_quote, thread_lines

CTX_CHARS = 400
# R10241-4: memberwork.TIMING's keys as `ab show` and the console's task view name them, in that order
TIMING_LABELS = (('claim_wait_s', 'waited to be claimed'), ('pull_s', 'pull + worktree'),
                 ('agent_s', 'agent until its ab done'), ('checks_s', 'done checks'), ('push_s', 'push'))


def timing_text(t):
    """-> 'waited to be claimed 5.0 s · pull + worktree 3.1 s · …' for a member card's `timing`, '' without one."""
    t = t if isinstance(t, dict) else {}
    return ' · '.join(f'{label} {t[k]:g} s' for k, label in TIMING_LABELS if isinstance(t.get(k), (int, float)))


def _short(s, n=CTX_CHARS):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def _context_lines(it, items, full=()):
    out = []
    seen = {it['id']}
    rel = ([('parent', it['parent'])] if it.get('parent') else []) + [('after', x) for x in it.get('after') or []] \
        + [('ref', x) for x in it.get('refs') or []]
    for label, rid in rel:
        if rid in seen:
            continue
        seen.add(rid)
        o = items.get(rid)
        if not o:
            continue
        line = f'{label} {rid} ({o["state"]}): {_short(o.get("title"), 160)}'
        if rid in full:          # R4233: the Thread so far section carries it, not twice
            line += ' -> asked + result: under "Thread so far" below'
        elif old_quote(it, rid):
            line += ' -> result: quoted in full in the body below'   # R580: a Quote's body has it, not twice
        elif conclusions(o):     # R7936 (R7915): a ref off the Quote chain: its conclusion, the rest on `ab show`
            line += f' -> conclusion: {_short(conclusions(o)[-1])} (`ab show {rid}` for the rest)'
        elif o.get('result'):
            line += f' -> result: {_short(o["result"])}'
        out.append(line)
    return out


def item_lines(it, items=None):
    out = []
    for k in ('id', 'kind', 'type', 'to', 'from', 'state', 'by', 'title', 'after', 'refs', 'parent', 'children',
              'result', 'readers'):
        if it.get(k):
            out.append(f'{k}: {it[k]}')
    if it.get('discuss'):                   # R7652 (board_base.is_discuss): before the plain `no`
        out.append('modify: discuss (Plan: the user set this card to planning on purpose; talk it through and '
                   'settle the direction; change nothing this family maintains, ask for no permission; write the '
                   'settled plan in the result as numbered items to do)')   # R8385: was named Discuss only
    elif it.get('modify') is not None:      # R3556 (board.may_modify); no line = not stated (allowed, as before)
        out.append('modify: yes (the user authorized changing what this family maintains)' if it['modify'] else
                   'modify: no (not authorized to change what this family maintains: its code, runbooks, skills; '
                   'answer, use the project and write its data; a change you find is needed: propose it in '
                   'the result or a question to the user: the user authorizes it by ticking Allow changes with the answer)')
    if it.get('runs'):                      # R14213 (board.ran): what each instance that worked it ran on
        out.append('ran on: ' + '; '.join(f'{r.get("model") or "(CLI default model)"} · effort '
                                          f'{r.get("effort") or "(CLI default)"} ({r.get("instance")})'
                                          for r in it['runs']))
    for k in ('trigger', 'done_trigger'):   # R2717: what in the console page sent the post / the answer
        tr = it.get(k)
        if isinstance(tr, dict) and tr:
            out.append(f'{k}: ' + ' '.join([str(tr.get('how') or '?')]
                                           + [f'{a}={b}' for a, b in tr.items() if a != 'how']))
    if it.get('cause'):                     # R12158 (causegate): its code edits are open; the words are its note
        c = it['cause']
        out.append(f'cause: recorded in note {c.get("seq")}' + (' (not a fix)' if c.get('not_a_fix') else '')
                   + (f' (plan item {c.get("plan")}\'s, its repro run first)' if c.get('confirm') else '')
                   + (f' (plan item {c.get("plan")}\'s did not reproduce)' if c.get('not_reproduced') else ''))
    elif items is not None and it.get('state') in ('open', 'claimed'):
        from .causegate import NOT_FIX, cause_text, planned_cause
        plan, planned = planned_cause(it, items)     # R12148-3: the cause the plan item hands this card
        if planned and not planned.get(NOT_FIX):
            out.append(f'planned cause (plan item {plan}; run its repro before any code change: still failing, '
                       f'`ab cause {it["id"]} --confirm "<output>"`; not failing, do not make the plan\'s change: '
                       f'find the cause again, `ab cause {it["id"]} --not-reproduced "<output>"` with the five '
                       f'fields): ' + cause_text(planned).split('\n', 1)[1].replace('\n', ' '))
        elif planned:
            out.append(f'planned cause: plan item {plan} is not a fix: {planned[NOT_FIX]}')
    if timing_text(it.get('timing')):       # R10241-4: a member's card, segment by segment
        out.append(f'member timing: {timing_text(it["timing"])}')
    w = it.get('waiting')
    if w:
        out.append(f'waiting: on {", ".join(w["on"])}; pending {", ".join(w["pending"]) or "nothing"}'
                   + (f'; commit {w["commit"]}' if w.get('commit') else ''))
        out.append(f'waiting result: {w["note"]}')
    given = it.get('given') or []
    if given and it.get('state') != 'done':
        # R6606/R6617: what earlier rounds of this card already gave the user, shown once (the daemon's resume note
        # no longer copies it); the next done / wait result adds to it instead of writing it again
        out.append(f'given ({len(given)} earlier result(s) of this card the user has already read, oldest first; '
                   'your `ab done` / `ab wait` explain writes only what is new or changed since: the board puts '
                   'this in front of it, everywhere the result is read. The conclusion itself changed: pass '
                   '--rewrite and write the whole result):')
        out += [f'given {i}: {g["text"]}' for i, g in enumerate(given, 1)]
    r = it.get('recheck')
    if r:       # R2388: the card is closed; its recheck runs on as a daemon monitor
        f = r.get('fired')
        out.append(f'recheck: {", ".join(r["on"])}; ' + (
                   f'cancelled by {f.get("by")}: {f.get("reason")}' if f and f.get('why') == 'cancelled' else
                   f'{f.get("why")}: see {f.get("card")}' if f
                   else 'the daemon is counting; it posts a new card when met or at the deadline'))
    for r in it.get('child_results') or []:
        out.append(f'child result: {r["text"]}')
    thread, full = thread_lines(it, items) if items else ([], set())   # R4233/R4282
    if items:
        out += _context_lines(it, items, full)
    late = {n['seq'] for n in late_user_notes(it)}
    if late:
        out.append(f'!! {len(late)} user note(s) added after this item was claimed, not answered yet: '
                   f'{", ".join(f"note {s}" for s in sorted(late))}. Handle them; `ab done` / `ab wait` '
                   'need a line "note <n>: <what you did>" in explain for each.')
    for r in it.get('notes') or []:
        mark = '!! ' if r.get('seq') in late else ''
        num = f' {r["seq"]}' if r.get('seq') else ''
        out.append(f'{mark}note{num} ({r.get("from") or "?"}): {r["text"]}')
    for o in it.get('options') or []:
        rec = ' (recommended)' if o['key'] == it.get('recommend') else ''
        out.append(f'option {o["key"]}: {o["label"]}{rec}' + (f' - {o["desc"]}' if o['desc'] else ''))
    for ln in gittrack.describe(it.get('commits')):
        out.append(f'commit: {ln}')
    if it.get('git_error'):
        out.append(f'git_error: {it["git_error"]}')
    if it.get('body'):
        out.append('---\n' + it['body'])
    if thread:
        out.append('\n' + '\n\n'.join(thread))
    return out


def cites_user_answer(it, items):
    """R585: may the instance working on `it` have to act on an answer of the user? True when the item
    was parked before (a wait, child results), or names (parent / after / refs / children, or by id
    in its title, body, result or notes) an item that was addressed to the user. Decides whether the brief
    carries the rule on citing the question id."""
    if it.get('waiting') or it.get('child_results'):
        return True
    blob = ' '.join(str(it.get(k) or '') for k in ('parent', 'after', 'refs', 'children', 'title', 'body', 'result'))
    blob += ' ' + ' '.join(str(n.get('text') or '') for n in it.get('notes') or [])
    return any((items.get(r) or {}).get('to') in HUMAN for r in set(ITEM_ID_RE.findall(blob)) if r != it.get('id'))


def knowledge_hints(plan_dir, it, limit=None):
    """-> [(file name, title)] of the few knowledge entries that bear on the item (knowhints.hints: entries
    anchored on a file the item names, then entries whose words stand out), [] when none does. Never raises."""
    try:
        if not (plan_dir and kn.knowledge_dir(plan_dir)):
            return []
        from . import knowhints
        return knowhints.hints(plan_dir, it, limit or knowhints.LIMIT)
    except Exception:
        return []


def knowledge_related(plan_dir, it, items=None):
    """R3403: -> (strong, more): knowledge_hints, plus the titles of the other entries over the lower bar
    (knowhints.related). ([], []) when there are none. Never raises. items: the board's (a Quote's quoted card)."""
    try:
        if not (plan_dir and kn.knowledge_dir(plan_dir)):
            return [], []
        from . import knowhints
        return knowhints.related(plan_dir, it, items=items)
    except Exception:
        return [], []
