"""R12158 (R12148-2, the user authorized R12153): a card's first code edit is refused until the card has its cause
on record. Why: telling workers "fix the cause, no patches" failed six times (R9975, R11095, R11155, R11388, R12122,
R12130): a worker edits first and writes a cause afterwards, if at all. So the cause has to exist before the first
edit, and the board keeps when it was written, so the user can set it against the commits.

A cause is one of two forms (`ab cause <id> ...`, Board.record_cause):
- a fix: the judgment that is wrong (`wrong`), who first held the right answer and when (`first`), why it did not
  reach the judgment (`lost`), what the change deletes (`delete`), and a reproduction that fails now (`repro`);
- not a fix (`not_a_fix`): why this card adds or changes something rather than fixing a wrong result. The console
  shows it word for word, like the fix form.
It is written as a note on the card (so the console's thread shows it at its time, next to the done result) that
also carries the fields (`cause`); Board.fold keeps the last one as the item's `cause`.

The gate (decide, a part of the adapter's hook_entry for Write / Edit / MultiEdit / NotebookEdit): a write inside
a family's code repo or one of its worktrees (modifyguard's list) by an instance that holds a card with no `cause`
is denied, with the command to record it. Not gated: writes outside code repos (plan, knowledge, _scratch, board,
data), an instance that holds no card, a card that may not modify (the modify guard refuses that write already),
and a file written by a shell command (the hook never sees those paths, as for the modify guard). A gate that
breaks lets the call through, like the other guards.

R12148-3: a Plan card's checklist items carry a cause in this form; the card posted for an item inherits it
(planned_cause, settle: see there).
"""
import os

from .prompttext import texts

TEXT = texts(__file__)


def fix_keys():
    """-> ((key, its label), ...) of a cause."""
    return (('wrong', TEXT('key.wrong')), ('first', TEXT('key.first')), ('lost', TEXT('key.lost')),
            ('delete', TEXT('key.delete')), ('repro', TEXT('key.repro')))


NOT_FIX = 'not_a_fix'
TOOLS = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')


def clean(cause, names=True):
    """-> the cause with stripped text, only the keys of its form. Raises ValueError naming what is missing
    (`names`: as `ab cause` options, else as the keys of a checklist item's `cause`, R12148-3)."""
    c = {k: ' '.join(str(v or '').split()) for k, v in (cause or {}).items()}
    o = (lambda k: '--' + k.replace('_', '-')) if names else (lambda k: k)     # noqa: E731
    nf = c.get(NOT_FIX, '')
    given = [k for k, _ in fix_keys() if c.get(k)]
    if nf and given:
        raise ValueError(TEXT('clean.alone', not_fix=o(NOT_FIX), given=", ".join(o(k) for k in given)))
    if nf:
        return {NOT_FIX: nf}
    missing = [k for k, _ in fix_keys() if not c.get(k)]
    if missing:
        raise ValueError(TEXT('clean.missing', keys=" ".join(o(k) for k, _ in fix_keys()),
                              missing=", ".join(o(k) for k in missing), not_fix=o(NOT_FIX)))
    return {k: c[k] for k, _ in fix_keys()}


# R12148-3 (authorized R12153): a Plan card's checklist item carries the cause of the change it asks for
# (result_schema: `cause`, the same form). The card posted for that item inherits it, but does not take it on
# trust: before its first code edit it runs the repro. Still failing: `ab cause <id> --confirm "<output now>"`
# records the plan's cause with that output. Not failing: the plan's premise is gone, so the card does not
# follow it: it finds the cause again and records its own five fields with `--not-reproduced "<what the repro
# shows now>"`. A plan item that is not a fix gives no repro to run: the card states --not-a-fix itself.
# R17955: the same for the authorized card itself, when it does a to-do of the list it Quotes (own_todo).
def plan_lists(it, items, iid):
    """-> the checklists (nearest first) that hold item `iid`, for card `it` posted from a plan: those of its
    parent's Quote chain (the authorized round that split the list, then the rounds it quotes), then of its own
    when it carries out the plan it Quotes, then of the card the id names. Each as (the list's items, the item, the
    member who wrote that list or None: R16637)."""
    from .membertext import authored_rounds
    from .thread_context import makes_plan, rounds
    p = items.get(it.get('parent')) if it.get('parent') else None
    cands = []
    own = it.get('id') and makes_plan(it, rounds(it, items, limit=1))      # no id: Board.post is still posting it
    for x in (p, it if own else None):
        cands += ([x] + [o for o, how in rounds(x, items) if how == 'ref']) if x else []
    named = items.get(iid.rsplit('-', 1)[0])
    if named is not None:
        cands.append(named)
    for o in cands:
        for f, member in reversed(authored_rounds(o)):
            for c in f['checklist']:
                if c.get('id') == iid:
                    yield f['checklist'], c, member


def frame_text(it, items):
    """R16513 (R16381-1: a posted card carries the acceptance its to-do hangs under) -> what Board.post adds to the
    body of card `it`: the acceptance its to-dos serve (a shared one: every acceptance) and all limits, with the
    user's words, so whoever works or reads the card sees what it must meet. '' when it names no item of a tree."""
    from .board_text import asked_items, in_frame, item_text
    from .membertext import mark
    want, by = {}, None
    for ask in asked_items(it):
        lst, c, member = next(plan_lists(it, items, ask['id']), (None, None, None))
        if not c or not (c.get('under') or in_frame(c)):
            continue
        # R16517: a card for what an unmet acceptance still needs names that acceptance itself, no to-do
        serves = {c['id']} if in_frame(c) else {c['under'], *(c.get('also') or ())}
        for x in lst:
            if in_frame(x) and (x['kind'] == 'limit' or x['id'] in serves or 'shared' in serves):
                want[x['id']] = x
                by = by or member
    if not want:
        return ''
    rows = [ln for k in ('limit', 'acceptance') for x in want.values() if x['kind'] == k for ln in item_text(x)]
    if by:      # R16637: a member's list says what the user decided in the member's words
        return TEXT('frame.member') + mark('\n'.join(rows), by)
    return TEXT('frame.user') + '\n'.join(rows)


def planned_files(it, items):
    """R17100-6: -> the `files` the plan's list records for the to-dos card `it` is posted for, as Board.post takes them
    for its `touches` (board_overlap); None when it names no to-do, or one whose list has none recorded."""
    from .board_overlap import norm
    from .board_text import asked_items
    out, asked = [], asked_items(it)
    for ask in asked:
        c = next((c for _, c, _m in plan_lists(it, items, ask['id'])), {})
        if 'files' not in c:
            return None
        out += [norm(p) for p in c['files']]
    return list(dict.fromkeys(out)) if asked else None


def own_todo(it, items):
    """R17955: -> the id of the to-do the authorized card `it` does itself: the one to-do of the list it carries out
    (thread_context.carried_list) that no card under it was posted for. None when several are left (which one is its
    own cannot be told yet), none is, or its to-dos went to plan cards of their own (split_into / split_part)."""
    from .board_text import asked_items, in_frame
    from .thread_context import carried_list, rounds, split_into, split_part
    todos = [c['id'] for c in carried_list(it, items) if not in_frame(c)]
    if not todos or split_part(it, rounds(it, items, limit=1)) or split_into(it, items):
        return None
    posted = {a['id'] for o in items.values() if o.get('parent') == it['id'] and o.get('state') != 'cancelled'
              for a in asked_items(o)}
    left = [i for i in todos if i not in posted]
    return left[0] if len(left) == 1 else None


def planned_cause(it, items):
    """-> (item id, cause) of the checklist item card `it` was posted for (board_text.asked_item), else of the one it
    does itself (own_todo), as the nearest list that has it holds it (plan_lists); (None, None) when the item or its
    cause is not found."""
    from .board_text import asked_item
    ask = asked_item(it)
    iid = ask['id'] if ask else own_todo(it, items)
    if not iid:
        return None, None
    for _, c, _member in plan_lists(it, items, iid):
        if isinstance(c.get('cause'), dict):
            try:
                return iid, clean(c['cause'], names=False)
            except ValueError:
                return None, None
    return None, None


def planned_by(it, items, iid):
    """R16637: -> the member who wrote the cause planned_cause gives card `it` for item `iid`, or None."""
    return next((m for _, c, m in plan_lists(it, items, iid) if isinstance(c.get('cause'), dict)), None)


def settle(cause, plan=None, planned=None, named=True):
    """-> the cause to store for `ab cause` (`cause`: its options, `--confirm` / `--not-reproduced` among them)
    given the card's planned cause (`plan` item id, `planned` from planned_cause). `named`: the card's own text names
    that item; not so (own_todo worked it out, R17955), the user's words may ask for something else that fixes
    nothing, so `not_a_fix` stands. Raises ValueError."""
    c = {k: ' '.join(str(v or '').split()) for k, v in (cause or {}).items()}
    conf, nr = c.pop('confirm', ''), c.pop('not_reproduced', '')
    fix_plan = bool(planned) and not planned.get(NOT_FIX)
    if conf:
        if not fix_plan:
            raise ValueError(TEXT('settle.confirm-no-plan'))
        if any(c.values()):
            raise ValueError(TEXT('settle.confirm-alone'))
        return dict(planned, plan=plan, confirm=conf)
    out = clean(c)
    if nr:
        if not fix_plan:
            raise ValueError(TEXT('settle.not-reproduced-no-plan'))
        if out.get(NOT_FIX):
            raise ValueError(TEXT('settle.not-reproduced-not-a-fix'))
        return dict(out, plan=plan, not_reproduced=nr)
    if fix_plan and (named or not out.get(NOT_FIX)):
        raise ValueError(TEXT('settle.run-the-repro', plan=plan))
    return out


def cause_text(cause):
    """The note the card shows, in the words recorded."""
    if cause.get(NOT_FIX):
        return TEXT('cause.not-a-fix', why=cause[NOT_FIX])
    rows = '\n'.join(f'- {label}：{cause[k]}' for k, label in fix_keys())
    if cause.get('confirm'):
        return TEXT('cause.confirmed', plan=cause.get("plan"), rows=rows, output=cause["confirm"])
    if cause.get('not_reproduced'):
        return TEXT('cause.found-again', plan=cause.get("plan"), output=cause["not_reproduced"], rows=rows)
    return TEXT('cause.plain', rows=rows)


def held_items(items, instance):
    """-> the cards `instance` is working on now (claimed by it, not parked in a wait), oldest first."""
    return sorted((it for it in items.values() if it.get('state') == 'claimed' and it.get('instance') == instance
                   and not it.get('waiting')), key=lambda it: it.get('seq') or 0)


def code_target(path, board_dir, family_dir=None, plan_dir=None, cwd=None):
    """-> the code repo or worktree `path` is in (modifyguard's list: every family's Code and their instance
    worktrees), or None; the open folders inside one (knowledge, _scratch, board) are not code."""
    from . import modifyguard as mg
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(cwd or os.getcwd(), path)
    full = mg._norm(path)
    repo = (next((r for r in mg.all_code_repos(family_dir) if mg.inside(full, mg._norm(r))), None)
            or mg.worktree_checkout(full, family_dir))
    if repo is None or any(mg.inside(full, mg._norm(r)) for r in mg.open_roots(board_dir, family_dir, plan_dir)):
        return None
    return repo


def held_facts(board_dir, instance, remote=None):
    """-> [{id, modify, cause, plan, planned}] of the cards `instance` works on now (held_items), oldest first;
    `planned` (planned_cause) only where no cause is on record. R14520: `remote` = an AB_REMOTE file (a member's
    instance): the host answers from its board (memberwork.guard builds the same rows); a host that cannot answer
    gives [] (the gate lets the write through, as for a board that cannot be read)."""
    if remote:
        from . import remote as rm
        cfg = rm.load(remote)
        if cfg:
            try:
                return list(rm.guard_facts(cfg).get('held') or [])
            except rm.RemoteError:
                return []
    if not (board_dir and instance):
        return []
    from . import boardclient     # R14784: the owner's board too is asked through its board service
    try:
        return list(boardclient.guard(board_dir, instance).get('held') or [])
    except boardclient.BoardError:    # no service, or it cannot answer: let the write through (as for no board)
        return []


def board_held_facts(board_dir, instance):
    """held_facts read from the board files themselves (the board service's side: memberwork.guard_rows)."""
    from .board import Board
    from .board_base import may_modify
    if not (board_dir and instance):
        return []
    b = Board(board_dir)
    if not b.exists():
        return []
    items = b.fold()
    out = []
    for it in held_items(items, instance):
        plan, planned = planned_cause(it, items) if not it.get('cause') else (None, None)
        out.append({'id': it['id'], 'modify': may_modify(it), 'cause': bool(it.get('cause')), 'plan': plan,
                    'planned': planned})
    return out


def refusal(path, board_dir, instance, family_dir=None, plan_dir=None, cwd=None, remote=None):
    """-> why this code write is refused (a held card has no cause yet), or ''."""
    if not ((board_dir or remote) and instance and path):
        return ''
    repo = code_target(path, board_dir, family_dir, plan_dir, cwd)
    if repo is None:
        return ''
    held = held_facts(board_dir, instance, remote)
    if not held or any(not h['modify'] for h in held):
        return ''          # nothing held, or the modify guard refuses this write anyway
    todo = [h for h in held if not h['cause']]
    if not todo:
        return ''
    i, plan, planned = todo[0]['id'], todo[0].get('plan'), todo[0].get('planned')
    if planned and not planned.get(NOT_FIX):
        return TEXT('refusal.planned', i=i, path=path, plan=plan, cause=cause_text(planned))
    hint = (TEXT('refusal.plan-no-fix', plan=plan, why=planned[NOT_FIX]) if planned else '')
    return TEXT('refusal', hint=hint, i=i, path=path)


def decide(data, guard):
    """Hook input + guard {'board', 'instance', 'family_dir', 'plan_dir', 'remote'?} -> a deny hook output, or
    None."""
    if (data.get('tool_name') or '') not in TOOLS or not guard:
        return None
    ti = data.get('tool_input') or {}
    why = refusal(ti.get('file_path') or ti.get('notebook_path') or '', guard.get('board'), guard.get('instance'),
                  guard.get('family_dir'), guard.get('plan_dir'), data.get('cwd'), guard.get('remote'))
    if not why:
        return None
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': why}}
