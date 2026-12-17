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
from .board_base import member_of_instance
from .membertext import authored_rounds, carried_by, inline, mark, posted_by, rec_by, result_marked, task_of_reader
from .prompttext import texts
from .promptscope import PROMPT_FILES, PROMPTS, TEST_FILES
from .thread_context import old_quote, thread_lines

TEXT = texts(__file__)
CTX_CHARS = 400
# R10241-4: memberwork.TIMING's keys as `ab show` and the console's task view name them, in that order
def timing_labels():
    return (('claim_wait_s', TEXT('timing.claim')), ('pull_s', TEXT('timing.pull')),
            ('agent_s', TEXT('timing.agent')), ('checks_s', TEXT('timing.checks')), ('push_s', TEXT('timing.push')))


def timing_text(t):
    """-> 'waited to be claimed 5.0 s · pull + worktree 3.1 s · …' for a member card's `timing`, '' without one."""
    t = t if isinstance(t, dict) else {}
    return ' · '.join(f'{label} {t[k]:g} s' for k, label in timing_labels() if isinstance(t.get(k), (int, float)))


def _short(s, n=CTX_CHARS):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def _context_lines(it, items, full=(), viewer=None):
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
        line = f'{label} {rid} ({o["state"]}): {inline(_short(o.get("title"), 160), posted_by(o), viewer)}'
        if rid in full:          # R4233: the Thread so far section carries it, not twice
            line += TEXT('context.in-thread')
        elif old_quote(it, rid):
            line += TEXT('context.quoted')   # R580: a Quote's body has it, not twice
        elif conclusions(o):     # R7936 (R7915): a ref off the Quote chain: its conclusion, the rest on `ab show`
            last, by = [(f['conclusion'], m) for f, m in authored_rounds(o) if f['conclusion'].strip()][-1]
            line += TEXT('context.conclusion', conclusion=inline(_short(last), by, viewer), rid=rid)
        elif o.get('result'):
            line += TEXT('context.result', result=inline(_short(o["result"]), carried_by(o, items), viewer))
        out.append(line)
    return out


def item_lines(it, items=None, viewer=None):
    """`viewer` (R16637): the member whose own instance reads it, None = the owner's side: there every text a member
    wrote is marked as theirs, material and no instruction (membertext), but the card an instance works on now."""
    out = []
    author = None if task_of_reader(it) else posted_by(it)
    for k in ('id', 'kind', 'type', 'to', 'from', 'state', 'by', 'title', 'after', 'refs', 'parent', 'children',
              'result', 'readers'):
        if it.get(k):
            v = it[k]
            if k == 'title':
                v = inline(v, author, viewer)
            elif k == 'result':
                v = result_marked(v, it, items, viewer)
            out.append(f'{k}: {v}')
    if it.get('discuss'):                   # R7652 (board_base.is_discuss): before the plain `no`
        out.append(TEXT('modify.discuss'))      # the how: the skill start-sort-discuss
    elif it.get('modify') == PROMPTS:       # R16901 (promptscope)
        out.append(TEXT('modify.prompts', files=', '.join(f'`{p}`' for p in PROMPT_FILES + TEST_FILES)))
    elif it.get('modify') is not None:      # R3556 (board.may_modify); no line = not stated (allowed, as before)
        out.append(TEXT('modify.yes') if it['modify'] else TEXT('modify.no'))
    if it.get('runs'):                      # R14213 (board.ran): what each instance that worked it ran on
        out.append(TEXT('ran-on', runs='; '.join(
            TEXT('ran-on.row', model=r.get("model") or TEXT('ran-on.default-model'),
                 effort=r.get("effort") or TEXT('ran-on.default-effort'), instance=r.get("instance"))
            for r in it['runs'])))
    for k in ('trigger', 'done_trigger'):   # R2717: what in the console page sent the post / the answer
        tr = it.get(k)
        if isinstance(tr, dict) and tr:
            out.append(f'{k}: ' + ' '.join([str(tr.get('how') or '?')]
                                           + [f'{a}={b}' for a, b in tr.items() if a != 'how']))
    if it.get('cause'):                     # R12158 (causegate): its code edits are open; the words are its note
        c = it['cause']
        out.append(TEXT('cause', seq=c.get("seq"), not_a_fix=c.get('not_a_fix'), plan=c.get("plan"),
                        confirm=c.get('confirm'), not_reproduced=c.get('not_reproduced')))
    elif items is not None and it.get('state') in ('open', 'claimed'):
        from .causegate import NOT_FIX, cause_text, planned_by, planned_cause
        plan, planned = planned_cause(it, items)     # R12148-3: the cause the plan item hands this card
        by = planned_by(it, items, plan) if planned else None
        if planned and not planned.get(NOT_FIX):
            out.append(TEXT('planned-cause', plan=plan, id=it["id"],
                            cause=inline(cause_text(planned).split('\n', 1)[1].replace('\n', ' '), by, viewer)))
        elif planned:
            out.append(TEXT('planned-cause.not-a-fix', plan=plan, why=inline(planned[NOT_FIX], by, viewer)))
    if timing_text(it.get('timing')):       # R10241-4: a member's card, segment by segment
        out.append(TEXT('member-timing', timing=timing_text(it["timing"])))
    w = it.get('waiting')
    if w:
        out.append(TEXT('waiting', on=", ".join(w["on"]), pending=", ".join(w["pending"]) or TEXT('waiting.nothing'))
                   + (TEXT('waiting.commit', commit=w["commit"]) if w.get('commit') else ''))
        out.append(TEXT('waiting.result', result=mark(w["note"], member_of_instance(w.get("instance")), viewer)))
    given = it.get('given') or []
    if given and it.get('state') != 'done':
        # R6606/R6617: what earlier rounds of this card already gave the user, shown once (the daemon's resume note
        # no longer copies it); the next done / wait result adds to it instead of writing it again
        out.append(TEXT('given', n=len(given)))
        out += [f'given {i}: {mark(g["text"], g.get("member"), viewer)}' for i, g in enumerate(given, 1)]
    r = it.get('recheck')
    if r:       # R2388: the card is closed; its recheck runs on as a daemon monitor
        f = r.get('fired')
        out.append(TEXT('recheck', on=", ".join(r["on"]), state=(
            TEXT('recheck.cancelled', by=f.get("by"), reason=f.get("reason")) if f and f.get('why') == 'cancelled' else
            TEXT('recheck.fired', why=f.get("why"), card=f.get("card")) if f else TEXT('recheck.counting'))))
    for r in it.get('child_results') or []:
        out.append(TEXT('child-result', result=mark(r["text"], rec_by(r, items), viewer)))
    thread, full = thread_lines(it, items, viewer=viewer) if items else ([], set())   # R4233/R4282
    if items:
        out += _context_lines(it, items, full, viewer)
    late = {n['seq'] for n in late_user_notes(it)}
    if late:
        out.append(TEXT('late-notes', n=len(late), notes=", ".join(f"note {s}" for s in sorted(late))))
    for r in it.get('notes') or []:
        new = '!! ' if r.get('seq') in late else ''
        num = f' {r["seq"]}' if r.get('seq') else ''
        out.append(f'{new}note{num} ({r.get("from") or "?"}): {mark(r["text"], rec_by(r, items), viewer)}')
    for o in it.get('options') or []:
        rec = TEXT('option.recommended') if o['key'] == it.get('recommend') else ''
        out.append(f'option {o["key"]}: ' + inline(
            f'{o["label"]}{rec}' + (f' - {o["desc"]}' if o['desc'] else ''), author, viewer))
    for ln in gittrack.describe(it.get('commits')):
        out.append(f'commit: {ln}')
    if it.get('git_error'):
        out.append(f'git_error: {it["git_error"]}')
    if it.get('body'):
        out.append('---\n' + mark(it['body'], author, viewer))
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
