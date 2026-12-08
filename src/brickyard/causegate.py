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

FIX_KEYS = (('wrong', '错的是哪个判断'), ('first', '正确答案最早在谁手里'), ('lost', '为什么没传到判断那里'),
            ('delete', '改完要删掉什么'), ('repro', '现在会失败的复现'))
NOT_FIX = 'not_a_fix'
TOOLS = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')


def clean(cause, names=True):
    """-> the cause with stripped text, only the keys of its form. Raises ValueError naming what is missing
    (`names`: as `ab cause` options, else as the keys of a checklist item's `cause`, R12148-3)."""
    c = {k: ' '.join(str(v or '').split()) for k, v in (cause or {}).items()}
    o = (lambda k: '--' + k.replace('_', '-')) if names else (lambda k: k)     # noqa: E731
    nf = c.get(NOT_FIX, '')
    given = [k for k, _ in FIX_KEYS if c.get(k)]
    if nf and given:
        raise ValueError(f'{o(NOT_FIX)} goes alone: it is either a fix (the five fields) or not; drop '
                         f'{", ".join(o(k) for k in given)} or {o(NOT_FIX)}')
    if nf:
        return {NOT_FIX: nf}
    missing = [k for k, _ in FIX_KEYS if not c.get(k)]
    if missing:
        raise ValueError(f'a cause needs all of {" ".join(o(k) for k, _ in FIX_KEYS)} (missing: '
                         f'{", ".join(o(k) for k in missing)}), or {o(NOT_FIX)} "<why it fixes nothing>"')
    return {k: c[k] for k, _ in FIX_KEYS}


# R12148-3 (authorized R12153): a Plan card's checklist item carries the cause of the change it asks for
# (result_schema: `cause`, the same form). The card posted for that item inherits it, but does not take it on
# trust: before its first code edit it runs the repro. Still failing: `ab cause <id> --confirm "<output now>"`
# records the plan's cause with that output. Not failing: the plan's premise is gone, so the card does not
# follow it: it finds the cause again and records its own five fields with `--not-reproduced "<what the repro
# shows now>"`. A plan item that is not a fix gives no repro to run: the card states --not-a-fix itself.
def planned_cause(it, items):
    """-> (item id, cause) of the checklist item card `it` was posted for (board_text.asked_item), as the
    nearest list that has it holds it: its parent's Quote chain (the authorized round that split the list, then
    the rounds it quotes), then the card the id names; (None, None) when the item or its cause is not found."""
    from .board_text import asked_item, item_rounds
    from .thread_context import rounds
    ask = asked_item(it)
    if not ask:
        return None, None
    iid = ask['id']
    p = items.get(it.get('parent')) if it.get('parent') else None
    cands = ([p] + [o for o, how in rounds(p, items) if how == 'ref']) if p else []
    named = items.get(iid.rsplit('-', 1)[0])
    if named is not None:
        cands.append(named)
    for o in cands:
        for f in reversed(item_rounds(o)):
            for c in f['checklist']:
                if c.get('id') == iid and isinstance(c.get('cause'), dict):
                    try:
                        return iid, clean(c['cause'], names=False)
                    except ValueError:
                        return None, None
    return None, None


def settle(cause, plan=None, planned=None):
    """-> the cause to store for `ab cause` (`cause`: its options, `--confirm` / `--not-reproduced` among them)
    given the card's planned cause (`plan` item id, `planned` from planned_cause). Raises ValueError."""
    c = {k: ' '.join(str(v or '').split()) for k, v in (cause or {}).items()}
    conf, nr = c.pop('confirm', ''), c.pop('not_reproduced', '')
    fix_plan = bool(planned) and not planned.get(NOT_FIX)
    if conf:
        if not fix_plan:
            raise ValueError('--confirm takes over the cause of the plan item this card was posted for, and this '
                             'card has none that is a fix: record the cause with the five fields or --not-a-fix')
        if any(c.values()):
            raise ValueError('--confirm goes alone: it records the plan\'s cause as it stands; a different cause '
                             'is the five fields with --not-reproduced')
        return dict(planned, plan=plan, confirm=conf)
    out = clean(c)
    if nr:
        if not fix_plan:
            raise ValueError('--not-reproduced says the plan item\'s repro no longer fails, and this card has no '
                             'plan item with a fix cause: drop it')
        if out.get(NOT_FIX):
            raise ValueError('--not-reproduced goes with the five fields of the cause found again, not --not-a-fix')
        return dict(out, plan=plan, not_reproduced=nr)
    if fix_plan:
        raise ValueError(f'this card carries the cause of plan item {plan}, a fix: run its repro first; still '
                         f'failing: --confirm "<its output now>" alone; not failing: the five fields of the cause '
                         f'you found again with --not-reproduced "<what the repro shows now>"')
    return out


def cause_text(cause):
    """The note the card shows, in the words recorded."""
    if cause.get(NOT_FIX):
        return f'改代码前声明：这张卡不是修错。理由：{cause[NOT_FIX]}'
    rows = '\n'.join(f'- {label}：{cause[k]}' for k, label in FIX_KEYS)
    if cause.get('confirm'):
        return (f'改代码前记下的原因（照计划条目 {cause.get("plan")} 的原因；开工前跑了它的复现，仍然失败）：\n'
                + rows + f'\n- 现在跑复现的输出：{cause["confirm"]}')
    if cause.get('not_reproduced'):
        return (f'改代码前记下的原因（计划条目 {cause.get("plan")} 的复现现在不再失败：{cause["not_reproduced"]}；'
                '所以不照原计划改，重查后的原因如下）：\n' + rows)
    return '改代码前记下的原因：\n' + rows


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


def refusal(path, board_dir, instance, family_dir=None, plan_dir=None, cwd=None):
    """-> why this code write is refused (a held card has no cause yet), or ''."""
    if not (board_dir and instance and path):
        return ''
    repo = code_target(path, board_dir, family_dir, plan_dir, cwd)
    if repo is None:
        return ''
    from .board import Board
    from .board_base import may_modify
    b = Board(board_dir)
    if not b.exists():
        return ''
    items = b.fold()
    held = held_items(items, instance)
    if not held or any(not may_modify(it) for it in held):
        return ''          # nothing held, or the modify guard refuses this write anyway
    todo = [it for it in held if not it.get('cause')]
    if not todo:
        return ''
    i = todo[0]['id']
    plan, planned = planned_cause(todo[0], items)
    if planned and not planned.get(NOT_FIX):
        return (f'[brickyard cause gate] {i} has no cause on record, so this first code edit ({path}) is refused. '
                f'Its plan item {plan} carries the cause below (R12148-3); do not take it on trust: run its repro '
                f'now, before changing any code.\n' + cause_text(planned) + '\n'
                f'Still fails as written: take the cause over, with your `ab` command form:\n'
                f'  ab cause {i} --confirm "<the repro\'s failing output now>"\n'
                f'Does not fail: the plan\'s premise is gone, so do not make the plan\'s change. Find the cause again '
                f'(read what fails now, trace it to the first judgment that is wrong) and record it:\n'
                f'  ab cause {i} --not-reproduced "<what the repro shows now>" --wrong "…" --first "…" --lost "…" '
                f'--delete "…" --repro "<a repro that fails now, and its output>"\n'
                f'If what you found changes what the user approved, ask the user (`ab post --to user`) before '
                f'changing code; nothing fails at all: there is nothing to fix, say so in the result. Then make this '
                f'edit again.')
    hint = (f' Its plan item {plan} says it is not a fix: "{planned[NOT_FIX]}".' if planned else '')
    return (f'[brickyard cause gate]{hint} {i} has no cause on record, so this first code edit ({path}) is refused '
            f'(R12148: the cause is written before the code changes, not after). Find it first; do not guess and try. '
            f'Then record it, in the card\'s language, with your `ab` command form:\n'
            f'  ab cause {i} --wrong "<which judgment gives the wrong answer, for what input>" '
            f'--first "<who first knows the right answer for sure, at which moment>" '
            f'--lost "<why that answer does not reach the judgment: never kept, deleted, replaced by a guess>" '
            f'--delete "<what this change removes: the guess, special case or fallback it makes unneeded>" '
            f'--repro "<a test or command that fails now, and its failing output>"\n'
            f'A card that fixes nothing (a new feature, a wording change the user asked for):\n'
            f'  ab cause {i} --not-a-fix "<why>"\n'
            f'The card shows it to the user word for word, with the time it was written. Then make this edit again.')


def decide(data, guard):
    """Hook input + guard {'board', 'instance', 'family_dir', 'plan_dir'} -> a deny hook output, or None."""
    if (data.get('tool_name') or '') not in TOOLS or not guard:
        return None
    ti = data.get('tool_input') or {}
    why = refusal(ti.get('file_path') or ti.get('notebook_path') or '', guard.get('board'), guard.get('instance'),
                  guard.get('family_dir'), guard.get('plan_dir'), data.get('cwd'))
    if not why:
        return None
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': why}}
