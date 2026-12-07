"""Per-instance inbox: what a workload instance should see at its next checkpoint.

Level-triggered: open work for my workload is re-counted every time, but full
text is shown only for events newer than this instance's cursor, so each item
is shown in full once per instance.
"""
import json
import os

from .board import CLAIMABLE, HUMAN, _safe, addressed_to, atomic_write, delivered_to, deps_done, late_user_notes, event_text


def _cursor_path(board, instance):
    return os.path.join(board.root, 'cursors', _safe(instance))


def get_cursor(board, instance):
    try:
        with open(_cursor_path(board, instance), encoding='utf-8') as fh:
            return int(json.load(fh)['seq'])
    except (OSError, ValueError, KeyError):
        return 0


def set_cursor(board, instance, seq):
    board.ensure()
    atomic_write(_cursor_path(board, instance), json.dumps({'seq': seq}))


def _ready(it, items):
    return deps_done(it, items) and not it.get('assignee')   # R9168: a member's card is their runner's


def _line(s, n):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def compute(board, workload, instance, advance=True, max_lines=12, max_chars=1500):
    """-> (lines, stats). Renews this instance's leases (touch) as a side effect."""
    if not board.exists():
        return [], {}
    board.touch(instance)
    events = board.events()
    items = board.fold(events)
    cur = get_cursor(board, instance) if instance else 0
    new_for_me, replies = [], []
    for e in events:
        if e['seq'] <= cur:
            continue
        it = items.get(e.get('id'))
        if not it:
            continue
        if e['op'] == 'post' and addressed_to(it, workload):
            new_for_me.append(it)
        elif e['op'] in ('done', 'cancel') and it.get('from') == workload and e.get('instance') != instance:
            # R2035: the user's answer to a question goes to the instance that asked it; when that one is gone
            # the daemon hands it to exactly one instance (orphan_replies posts a request, R646/R1134). Shown
            # to every instance of the workload, two of them acted on the same answer (R1934 + R1938).
            if it.get('to') in HUMAN and it.get('poster') and it['poster'] != instance:
                continue
            # R3056: nor to the asker once the answer is handed to another taker (an item resumed on it)
            if it.get('to') in HUMAN and delivered_to(it) not in (None, f'instance:{instance}'):
                continue
            replies.append((e, it))
    open_mine = [i for i in items.values() if i['kind'] in CLAIMABLE and addressed_to(i, workload)
                 and i['state'] == 'open' and _ready(i, items)]
    claimed_by_me = [i for i in items.values() if i['state'] == 'claimed' and i['instance'] == instance]
    unread_dec = [i for i in items.values() if i['kind'] == 'decision' and addressed_to(i, workload)
                  and workload not in i['readers']]
    lines = []
    for it in claimed_by_me + [i for i in items.values() if i.get('waiting') and i.get('by') == workload]:
        for n in late_user_notes(it):     # R532: level-triggered until answered, shown first (never cut)
            lines.append(f'  !! user note {n["seq"]} on {it["id"]} (added after it was claimed): '
                         f'{_line(n["text"], 120)} -> handle it; ab done/wait need "note {n["seq"]}: …" in explain')
    for it in new_for_me:
        wait = '' if _ready(it, items) else f' (waits on {",".join(it["after"])})'
        lines.append(f'  new {it["kind"]} {it["id"]} from {it["from"]}: {_line(it["title"], 90)}{wait}')
    for e, it in replies:
        verb = 'done' if e['op'] == 'done' else 'cancelled'
        lines.append(f'  {it["id"]} {verb}: {_line((event_text(e) if e["op"] == "done" else None) or e.get("reason"), 90)}')
    summary = []
    if open_mine:
        summary.append(f'{len(open_mine)} open for {workload}: ' + ', '.join(i['id'] for i in open_mine[:8]))
    if claimed_by_me:
        summary.append('you hold ' + ', '.join(i['id'] for i in claimed_by_me[:8]))
    if unread_dec:
        summary.append(f'{len(unread_dec)} decision(s) not marked read: ' + ', '.join(i['id'] for i in unread_dec[:8]))
    out = []
    if lines or summary:
        out.append(f'[board] {workload}: ' + ('; '.join(summary) if summary else 'nothing open')
                   + ' (details: ab show <id>)')
        budget = max_chars - len(out[0])
        for ln in lines[:max_lines - 1]:
            if budget - len(ln) < 0:
                break
            out.append(ln)
            budget -= len(ln) + 1
        hidden = len(lines) - (len(out) - 1)
        if hidden > 0:
            out.append(f'  … {hidden} more: ab inbox --all')
    if advance and instance and events:
        set_cursor(board, instance, events[-1]['seq'])
    stats = {'new': len(new_for_me), 'replies': len(replies), 'open': len(open_mine),
             'held': len(claimed_by_me), 'unread_decisions': len(unread_dec),
             'new_ids': [i['id'] for i in new_for_me], 'reply_ids': [it['id'] for _, it in replies],
             'open_ids': [i['id'] for i in open_mine]}
    return out, stats
