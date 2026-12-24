"""Console read side, part of ui.views (R3058): the Tasks tab (task cards, threads, stages), ETA grading,
wait / merge / restart status of a card, queue lines, and the question helpers the cards share."""
import time

from .. import famcount, members, plans
from ..board import (LIVE, WaitFacts, answer_taken, awaiting_merge, dep_word, followups, has_read, links, merge_holds,
                     merges_after, own_merge_start, unmet_deps, wait_deadline_at as _deadline_at, wait_gate)
from ..board_base import host_member, reader_of, runner_of
from ..board_text import conclusions, event_fields, event_text, event_view, legacy_fields, result_view
from ..itemview import timing_text


def _conclusion(it):
    """R6927: the newest one-line conclusion of `it`'s result (None: it has none; the console shows it whole)."""
    cs = conclusions(it)
    return cs[-1] if cs else None
from ..daemon.console import OPTIONS as RESTART_OPTIONS, TYPE as RESTART_CONSOLE
from ..daemon.selfrestart import OPTIONS as RESTART_DAEMON_OPTIONS, TYPE as RESTART_DAEMON
from . import router
from .views_snapshot import UI_INSTANCE, USER, _clip, daemon_down, terminated


# ---------------------------------------------------------------- tasks
def full_text(it):
    """What the user typed: the body when it already starts with the title, else title + body."""
    body = it.get('body') or ''
    title = it['title'].rstrip('…')
    return body if body.startswith(title) else (it['title'] + ('\n' + body if body else ''))


QUOTE_MARK = '\n\nQuoting R'   # where the block a Quote added under the user's own words starts (actions.quote)
QUOTE_ROUNDS = 6                # R1154: the card draws the quoted task plus up to 5 rounds before it (the instance
                                # gets the whole thread within a token budget: thread_context.py, R4233)


def own_text(it):
    """What the user wrote in a task, without the quote block a Quote added under it."""
    body = it.get('body') or it['title']
    return body.split(QUOTE_MARK, 1)[0].strip()


def quote_rounds(snap, it, hops=QUOTE_ROUNDS):
    """R1764: the rounds a Quote task builds on, oldest first, read live from the board along the refs chain
    (the user's own tasks only), each in full: what was asked (its own text) and what came back. The console
    draws them as the same ask / answer bubbles as a task's thread; the text the Quote put into the body (cut,
    newest first) stays for the instance (`ab show`) and is not drawn (R232). [] when `it` is not a Quote."""
    if QUOTE_MARK not in (it.get('body') or ''):
        return []
    out, seen, cur = [], {it['id']}, it
    for _ in range(hops):
        prev = next((snap.items.get(r) for r in (cur.get('refs') or []) if r in snap.items), None)
        if not prev or prev['id'] in seen or prev['kind'] != 'request' or prev.get('from') != USER:
            break
        seen.add(prev['id'])
        w = prev.get('waiting') if prev['state'] == 'claimed' else None
        res = (w or {}).get('note') if prev['state'] == 'claimed' else prev.get('result')
        out.append({'id': prev['id'], 'title': prev['title'], 'state': prev['state'], 'waiting': bool(w),
                    't': prev['t'], 'asked': _clip(own_text(prev), 6000), 'result': _clip(res, 6000) if res else None,
                    'rounds': result_view(prev)})   # R9109-4
        cur = prev
    return out[::-1]


def authorized_quotes(items):
    """R10271 (R10238-2): quoted task id -> the Quotes of it sent with Allow changes (modify True), not cancelled,
    oldest first: [{'id', 'state'}]. The console's Quote box of that card warns before the user authorizes it
    again (only a warning, never a block: R10205). A Quote is a user request whose body has QUOTE_MARK; what it
    quotes is its first ref on the board (quote_rounds walks the same link)."""
    out = {}
    for i in sorted(items.values(), key=lambda i: i['seq']):
        if (i['kind'] != 'request' or i.get('from') != USER or i.get('modify') is not True
                or i['state'] == 'cancelled' or QUOTE_MARK not in (i.get('body') or '')):
            continue
        q = next((r for r in i.get('refs') or [] if r in items), None)
        if q:
            out.setdefault(q, []).append({'id': i['id'], 'state': i['state']})
    return out


def _route_info(snap, it, chosen_from=None):
    if chosen_from:
        return {'how': 'chosen', 'reason': f'you picked `{it["to"]}` for unrouted {chosen_from}'}
    r = router.route(full_text(it), snap.spec, snap.known, fallback=snap.family)
    kept = it.get('route') or {}   # what the router decided at submit
    if snap.is_unrouted(it):
        return {'how': 'unrouted',
                'reason': kept.get('reason') or r['reason'],
                'candidates': r['candidates'] or [w['name'] for w in router.targets(snap.spec)]}
    if kept.get('how'):
        return {'how': kept['how'], 'reason': kept.get('reason') or ''}
    if r['workload'] == it['to']:
        return {'how': r['how'], 'reason': r['reason']}
    return {'how': 'chosen', 'reason': f'sent to `{it["to"]}` (picked in the console)'}


# R611: the Tasks tab's disjoint categories, in the order the dropdown shows them
# R2063: 'unread' (a result to read) folded into needs_you: both are something you have to look at
# R2064: no Cancelled bucket: a read cancelled card folds into Done (still on the board, never deleted)
# R2085: Needs you sits between Waiting and Done, the order a task goes through
# R2086: Queued / Working / Waiting merged into one In progress bucket (all "the agents have it, nothing for me
# to do"); which of the three a card is shows as its `stage` badge, and orders the bucket
BUCKETS = ('in_progress', 'needs_you', 'done')
STAGES = ('working', 'waiting', 'queued')   # in_progress's sub-states, in the order the bucket lists them
FINISHED_READ = ('done',)
# a page / bucket name an older console may still send
OLD_PAGES = {'cancelled': 'done', 'queued': 'in_progress', 'working': 'in_progress', 'waiting': 'in_progress'}


def task_stage(c):
    """Which one stage a task card is in (first match wins):
    needs_you = unrouted (you pick the workload) or an open question to you;
                also done or cancelled with the result not marked read yet (the card's `unread` flag tells which)
    queued    = routed, nobody has claimed it yet
    working   = claimed and being worked on, or you answered and the asker has not acted on it yet
    waiting   = finished its part, waiting on a restart / handed-on children / another item
    done      = finished (done or cancelled) and read"""
    # R2492: "needs you" means there is genuinely something for you to act on now -> unrouted, or an OPEN question
    # to you (open_questions). A bare `--on user` wait does NOT by itself keep the card here: once you have answered
    # the question (so open_questions == 0), acting on that answer is the agent's turn, not yours, so the card drops
    # to its claimed+waiting stage (In progress) -- the same place a child-question answered-but-not-acted-on lands
    # (pending_waits files that under `user:<id>`, never bare `user`). Before R2492 a stale bare `user` pending pinned
    # a card in Needs you forever after you answered (e.g. a triage card that asked an A/B/C and got its answer).
    w = c.get('waiting') or {}
    if c['unrouted'] or c['open_questions']:
        return 'needs_you'
    if c['state'] == 'open':
        return 'queued'
    if c['state'] == 'claimed':
        return 'waiting' if w else 'working'
    if c.get('merge'):            # R8198: delivered, its branch not merged yet: not live, nothing for you yet
        return 'waiting'
    if c['followups'] or (c['state'] == 'done' and (c.get('progress') or {}).get('live')):
        return 'working'
    if c['unread']:
        return 'needs_you'
    return 'done'


def task_bucket(c):
    """Which one tab a task card belongs to: its stage, with queued / working / waiting as in_progress (R2086)."""
    s = task_stage(c)
    return 'in_progress' if s in STAGES else s


DONE_PAGE = 30   # R1036: finished-and-read cards sent per page, per bucket


def sender(it):
    """R10270: who sent a user request: the member's name (trigger.member, set by the server, R8369), '' for the
    host's owner (a card without a member name is the owner's, R10238)."""
    tr = it.get('trigger')
    return (tr.get('member') or '') if isinstance(tr, dict) else ''


def task_people(items, it):
    """R10270 (R10238-3): whose thread a task is, for the console's Mine / All switch: the sender of the task and of
    every user request up its Quote chain (first ref, as quote_rounds walks) and parent links. Daemon sub-cards and
    questions are not tasks: they show inside their task card, so they follow its people. A member's Quote of the
    owner's card is both of theirs (each waits on it)."""
    out, seen, cur = {sender(it)}, {it['id']}, it
    while True:
        nxt = None
        for r in [cur.get('parent')] + list(cur.get('refs') or [])[:1]:
            p = items.get(r) if r else None
            if p and p['id'] not in seen and p['kind'] == 'request' and p.get('from') == USER:
                nxt = p
                break
        if not nxt:
            return sorted(out)
        seen.add(nxt['id'])
        out.add(sender(nxt))
        cur = nxt


def people_counts(light):
    """R10270: per person, how many tasks of each bucket the Mine setting shows: their threads plus every Needs-you
    card (questions are still answered as the single user, so Mine never hides one, R10238)."""
    everyone = {p for x in light for p in x[4]['people']}
    out = {p: {b: 0 for b in BUCKETS} for p in everyone}
    for x in light:
        c = x[4]
        for p in (everyone if c['bucket'] == 'needs_you' else c['people']):
            out[p][c['bucket']] += 1
    return out


def tasks(snap, page=None, offset=0, limit=DONE_PAGE, reader=USER, joined=None, *, counts_only=False):
    """The Tasks column. Every task is bucketed (task_bucket) from a light card first; full cards (timeline,
    thread, route, ...) are built only for what is sent (R1036: the board keeps growing, Done never shrinks).
    page=None: all live cards + the newest `limit` cards of each finished bucket (Done), with
    `more` = how many of each are left. page='done' (old 'cancelled' = 'done'): only that bucket's cards
    [offset:offset+limit] (GET /api/tasks?page=done&offset=30), for the console's 'more' button.
    R10192: unread / Done are `reader`'s own (the owner 'user', a member 'member:<name>' who joined at
    `joined`: board_base.has_read). counts_only stops after bucketing, before rendering any full cards."""
    items = snap.items
    user_tasks = [i for i in items.values() if i['kind'] == 'request' and i.get('from') == USER]
    task_ids = {i['id'] for i in user_tasks}
    # a routed copy of an unrouted task refers back to it; the old one folds into the new card
    successor_of = {}
    for i in user_tasks:
        for r in i.get('refs') or []:
            old = items.get(r)
            if old and snap.is_unrouted(old) and old['state'] == 'cancelled':
                successor_of[r] = i['id']
    # R5289: which task card a record shows on is board_text.host_tasks (snap.hosts), the one rule for every kind
    # of record (questions and follow-ups up their links, R2146/R4463; others up their links, else the task ids
    # their text names, R2524). R4497: no held_by fallback (cli.py fills a question's refs since R1130).
    linked = {}
    for it in sorted(items.values(), key=lambda i: i['seq']):
        if it['id'] in task_ids:
            continue
        for tid in sorted(snap.hosts(it)):
            if tid in task_ids:
                linked.setdefault(tid, []).append(it)
    from .. import rewind
    rewinds = rewind.status(snap.fdir)     # R2051: queued / merging / merged / conflict … of a console Rewind
    authorized = authorized_quotes(items)   # R10271: shown in the Quote box before a second authorized Quote
    light = []
    for it in sorted(user_tasks, key=lambda i: -i['seq']):
        if it['id'] in successor_of:
            continue
        chosen_from = next((r for r in it.get('refs') or [] if successor_of.get(r) == it['id']), None)
        mine = linked.get(it['id'], []) + linked.get(chosen_from, [])
        light.append((it, chosen_from, mine) + _light_card(snap, it, mine, rewinds, authorized, reader, joined))
    counts = {b: sum(1 for x in light if x[4]['bucket'] == b) for b in BUCKETS}
    if counts_only:
        return {'counts': counts}
    qlines = queue_lines(snap)
    status_by = {s['instance']: s for s in snap.statuses}
    finished = {b: [x for x in light if x[4]['bucket'] == b] for b in FINISHED_READ}
    offset, limit = max(0, int(offset or 0)), max(1, int(limit or DONE_PAGE))

    def full(x):
        return _task_card(snap, *x, qlines=qlines, status_by=status_by, reader=reader, joined=joined)

    if page is not None:
        page = OLD_PAGES.get(page, page)
        if page not in FINISHED_READ:
            raise ValueError(f'page must be one of {", ".join(FINISHED_READ)}')
        sel = finished[page][offset:offset + limit]
        return {'page': page, 'offset': offset, 'limit': limit, 'counts': counts,
                'more': max(0, len(finished[page]) - offset - len(sel)), 'tasks': [full(x) for x in sel]}
    first = {x[4]['id'] for b in FINISHED_READ for x in finished[b][:limit]}
    # R2063: in needs_you, what wants an answer comes before a result to read; R2086: in in_progress, working
    # first, then waiting, then queued (stable: newest first within each)
    rank = {s: i for i, s in enumerate(STAGES)}
    live = [full(x) for x in sorted((x for x in light if x[4]['bucket'] not in FINISHED_READ),
                                    key=lambda x: (rank.get(x[4]['stage'], len(STAGES)),
                                                   x[4]['bucket'] == 'needs_you' and x[4]['unread']))]
    # R15720 (R15706-2): a finished-and-read card is sent folded only (folded_card); its full card comes from
    # /api/card when the page expands it, so every /api/state read stops carrying their whole threads
    rest = [folded_card(x[0], x[4]) for x in light if x[4]['id'] in first]
    return {'live': len(live), 'total': len(light), 'unread': sum(1 for x in light if x[4]['unread']),
            'counts': counts, 'people_counts': people_counts(light), 'limit': limit, 'more': {b: max(0, len(finished[b]) - limit) for b in FINISHED_READ},
            'tasks': live + rest}


def folded_card(it, light):
    """R15720 (R15706-2): a Done card as /api/state sends it: the light card plus what its folded row draws (title,
    badges, `id · N ago`, the member who sent it). `lite` tells the page to fetch the full card (GET /api/card) when
    the user expands it; `updated_seq` tells it when the card it fetched is out of date. Before, each of the up to
    DONE_PAGE Done cards came in full (thread, rounds, quoted rounds): ~1.86MB of a ~1.96MB state, rebuilt and
    parsed on every read though the page draws them folded."""
    tr = it.get('trigger')
    return dict(light, title=it['title'], to=it['to'], t=it['t'], updated_seq=it['updated'], lite=True,
                modify=it.get('modify'), discuss=bool(it.get('discuss')),
                trigger={'member': tr['member']} if isinstance(tr, dict) and tr.get('member') else None)


def _asked(q, reader):
    """R16744: does question box `q` wait for `reader`? One asked for a card this computer works for a member names who
    answers (`asks`): that member (for the owner it is then no Needs you), or the owner alone. A member who is gone
    answers no more: the owner's. One that names nobody waits for everyone, as before."""
    who = q.get('asks')
    if not who:
        return True
    return reader == USER if who == members.OWNER else reader == reader_of(who)


def _light_card(snap, it, mine, rewinds, authorized, reader=USER, joined=None, own=True):
    """One light task card (tasks buckets it; _task_card adds the rest) and the question boxes among `mine` (the
    records it hosts). -> (questions, card). `own` False (R13079: a card the drawer opens that is not one of the
    user's tasks): unread only for a notice / report to the user, the one kind of them Mark read takes."""
    items = snap.items
    questions = []
    for x in mine:
        if snap.is_question(x):
            q = _question(snap, x)
            q['followup'] = awaiting_followup(snap, x)
            q['replies'] = question_replies(snap, x)
            questions.append(q)
    unread = (it['state'] in ('done', 'cancelled') if own
              else it['kind'] in ('notice', 'report') and it.get('to') in snap.human) and not has_read(it, reader, joined)
    c = {'id': it['id'], 'state': it['state'],
         'unrouted': own and snap.is_unrouted(it) and it['state'] in ('open', 'claimed'),
         'open_questions': sum(1 for q in questions if q['state'] in ('open', 'claimed') and _asked(q, reader)),
         # you answered, the asker has not acted on it yet: the task is still open from your side (board R202)
         'followups': [{'id': q['id'], 'from': q['from']} for q in questions if q['followup']],
         'waiting': _waiting(snap, it),
         'merge': awaiting_merge(it),      # R8198: 'pending' / 'failed' (delivered, awaiting merge) or None
         'in_plan': plans.merged_into(it, plan_memo(snap)),   # R16254: merged into its plan's branch, not live
         'unread': unread,
         'rewind': rewinds.get(it['id']),
         'assignee': runner_of(it),   # R9168: a member's card: waits for their runner, not this daemon
         'host_for': host_member(it),      # R16744: a member's card this computer works for them
         'authorized_quotes': authorized.get(it['id'], []),   # R10271
         'people': task_people(items, it),                    # R10270: the Mine / All switch
         'progress': _progress(followups(items, it, cands=mine), plan_memo(snap))}
    c['stage'] = task_stage(c)
    c['bucket'] = task_bucket(c)
    return questions, c


def plan_memo(snap):
    """R16254: {(repo, plan id): its plan branch still there} for one snapshot (plans.merged_into / pending_line)."""
    m = getattr(snap, '_plan_memo', None)
    if m is None:
        m = {}
        try:
            snap._plan_memo = m
        except AttributeError:
            pass
    return m


def _sub_status(s, memo=None):
    """R2537: one sub-item's completion status, at a glance: done / cancelled / needs_you (it asked the user
    and waits for an answer) / waiting (on a restart, a merge, another item) / working / queued.
    R16254: in_plan = done, merged into its plan's branch, which has not gone live yet."""
    st = s['state']
    am = awaiting_merge(s)        # R8198: delivered, its branch not merged yet
    if am:
        return 'merge_failed' if am == 'failed' else 'awaiting_merge'
    if st == 'done' and plans.merged_into(s, memo):
        return 'in_plan'
    if st in ('done', 'cancelled'):
        return st
    w = s.get('waiting') or {}
    if w:
        # a pending `user:<id>` (or bare `user`) means it is blocked on the user, not on another dependency
        if any(str(p).split(' ', 1)[0].split(':', 1)[0] == 'user' for p in (w.get('pending') or [])):
            return 'needs_you'
        return 'waiting'
    return 'working' if st == 'claimed' else 'queued'


def _progress(subs, memo=None):
    """R1987/R2537: the progress of a task with sub-items (children / follow-ups): how many are done, and each
    one's status so every sub-item's completion shows at a glance (not just the live ones). None without
    sub-items. `live` kept for the stage logic (a done task is still Working while a follow-up runs)."""
    if not subs:
        return None
    fin = [s for s in subs if s['state'] in ('done', 'cancelled')]
    return {'done': len(fin), 'total': len(subs),
            'items': [{'id': s['id'], 'to': s['to'], 'status': _sub_status(s, memo)} for s in subs],
            'live': [{'id': s['id'], 'to': s['to'], 'state': 'waiting' if s.get('waiting') else s['state']}
                     for s in subs if s['state'] in LIVE]}


def _task_card(snap, it, chosen_from, mine, questions, light, qlines, status_by, reader=USER, joined=None):
    """One full task card (tasks): the light card's fields plus timeline, thread, route, claim, children."""
    items = snap.items
    timeline = []
    plan = plans.plan_id((it.get('merge') or {}).get('base'))
    for e in snap.item_events(it['id']):
        if e['op'] == 'post':
            continue
        who = e.get('by') or ''
        inst = e.get('instance')
        label = {'claim': f'claimed by `{who}`', 'release': 'released (back in the queue)', 'reopen': "reopened with the user's answer",
                 'renew': 'lease renewed', 'done': 'done (settled by the board)' if e.get('settled') else 'done',
                 'cancel': 'cancelled', 'read': f'read by `{who}`',
                 'wait': f'waiting on {", ".join(e.get("on") or [])}', 'resolve': f'{e.get("on")} met',
                 # R8198: the board's mark when the delivered branch landed (or its merge failed)
                 'merge': (f'merge failed (repair {e.get("fix")})' if e.get('state') == 'failed' else
                           # R8746: given up on (ab merge drop, or its repair card cancelled)
                           f'merge dropped: {_clip(e.get("reason"), 200)}'
                           + (f' (superseded by {e["superseded_by"]})' if e.get('superseded_by') else '')
                           if e.get('state') == 'dropped' else
                           # R16254: a plan's card lands in the plan's branch, not in base
                           (f'merged into plan {plan}' if plan else 'merged into the base') + (f'; after-merge step posted as {e["followup"]}'
                                                     if e.get('followup') else '')),
                 'note': f'note: {_clip(e.get("text"), 300)}' if not e.get('child') else f'result of {e["child"]}: {_clip(e.get("text"), 600)}',
                 }.get(e['op'], e['op'])
        timeline.append({'t': e['t'], 'op': e['op'], 'text': label, 'instance': inst,
                         'instance_name': snap.inst_names.get(inst)})
    if it.get('expired_from'):
        timeline.append({'t': it.get('claim_t') or it['t'], 'op': 'expired',
                         'text': f'lease of `{it["expired_from"]}` expired; back in the queue'})
    notes = []
    # R962: a reply to your answer shows in the question box you answered in, not as a separate item too
    replied = {r['id'] for q in questions for r in q['replies']}
    for x in mine:
        if snap.is_question(x) or x['id'] in replied:
            continue
        par = x.get('parent')
        if par and par != it['id'] and recheck_card(items.get(par) or {}) == x['id']:
            continue   # R5289: a sub-card's recheck: its conclusion is here already, as the note Board._deliver_result copied
        if x['kind'] != 'request' or x.get('from') != USER:
            notes.append({'id': x['id'], 'kind': x['kind'], 'from': x.get('from'), 'to': x['to'],
                          'title': x['title'], 'body': _clip(x.get('body'), 600), 't': x['t'],
                          'state': x['state'], 'result': x.get('result'), 'rounds': result_view(x)})
    children = [{'id': c, 'to': items[c]['to'], 'state': items[c]['state'], 'title': items[c]['title'],
                 'status': _sub_status(items[c], plan_memo(snap)),  # R2537: done / working / needs_you / waiting / queued
                 # R2282: a question to the user; its result is the user's own answer, not an instance's
                 'asks_user': items[c].get('kind') == 'request' and items[c]['to'] in ('user', 'human'),
                 # R5473: a cancelled question's result is the cancel reason, not your answer
                 'cancelled_by': _canceller(items[c]) if items[c]['state'] == 'cancelled' else None,
                 'waiting': (items[c].get('waiting') or {}).get('pending'), 'eta': eta_card(snap, items[c]),
                 'recheck': c == recheck_card(it),   # R4121: shown as "recheck conclusion", result open
                 'assignee': runner_of(items[c]),   # R9168
                 'result': _clip(items[c].get('result'), 3000), 'rounds': result_view(items[c]),   # R9109-4
                 'conclusion': _conclusion(items[c])} for c in it.get('children') or [] if c in items]
    thread = task_thread(snap, it, notes, questions, children=[c['id'] for c in children],
                         hosted=[x['id'] for x in mine if not snap.is_question(x)])
    quoted = quote_rounds(snap, it)
    claim = None
    if it['state'] == 'claimed' and not it.get('waiting'):
        st = status_by.get(it['instance']) or {}
        claim = {'by': it['by'], 'instance': it['instance'], 'instance_name': snap.inst_names.get(it['instance']),
                 'since': it['claim_t'], 'lease_until': it.get('lease_until'), 'status_note': st.get('note'),
                 'status_state': st.get('state'), 'context_pct': st.get('context_pct'),
                 # R8254: the daemon's status of the instance (registry.instance_status), shown as is
                 'activity': (snap.reg.instances.get(it['instance']) or {}).get('status'),
                 'eta': eta_card(snap, it)}
    return dict(light, **{
        'title': it['title'], 'text': full_text(it), 'to': it['to'],
        'quoted': quoted, 'own_text': own_text(it) if quoted else None,
        'type': it.get('type'),
        'modify': it.get('modify'),      # R3556: True / False / None (not stated), board.may_modify
        'discuss': bool(it.get('discuss')),   # R7652: Discuss only (modify is False with it)
        'model': it.get('model'), 'effort': it.get('effort'), 'trigger': it.get('trigger'),   # R2717: what in the page sent it
        # R14213 (board.ran): what each instance that worked it actually ran on
        'runs': [{k: r.get(k) for k in ('instance', 'model', 'effort')} for r in it.get('runs') or []],
        'wait': it.get('wait'), 't': it['t'], 'updated_seq': it['updated'],
        'route': _route_info(snap, it, chosen_from), 'claim': claim, 'result': it.get('result'),
        'rounds': result_view(it),       # R9109-4: what the page draws of the result
        'timeline': timeline, 'notes': notes, 'questions': questions, 'thread': thread,
        'superseded': chosen_from, 'commits': gittrack_lines(it),
        'merge_info': _merge_info(it, plan_memo(snap)),   # R8198: the branch, the repair item, the --after-merge step and card
        # R16254 (R16191): a plan card whose changes are not live yet: the cards it waits on (plans.pending_line)
        'plan': plans.pending_line(items, it['id'], on=bool((snap.dpol or {}).get('plan_branches')),
                                   memo=plan_memo(snap)),
        'queue': qlines.get(it['id']) if it['state'] == 'open' and not snap.is_unrouted(it) else None,
        'children': children,
        'read': has_read(it, reader, joined),
    })



def _merge_info(it, memo=None):
    """R8198: where a done card's branch stands, for its card: {state pending|failed|merged, branch, fix,
    after_merge, followup}; None when it was done with nothing to merge."""
    m = it.get('merge')
    if not m:
        return None
    return {'state': m.get('state'), 'branch': m.get('branch'), 'fix': m.get('fix'),
            'plan': plans.plan_id(m.get('base')),    # R16254: it lands in this plan's branch, not in base
            'in_plan': plans.merged_into(it, memo),  # R16254: merged there, the plan not live yet
            'after_merge': it.get('after_merge'), 'followup': m.get('followup'),
            'reason': m.get('reason'), 'superseded_by': m.get('superseded_by')}     # R8746: state dropped


def recheck_card(it):
    """R4121: the id of the recheck card the board posted for this done card (R2388/R3464), else None."""
    return ((it.get('recheck') or {}).get('fired') or {}).get('card')


def _foreign_results(snap, item_id, kids):
    """R4121: the results another family posted back onto card `item_id` (a `note --child family:Rnn`; a child
    not in its `kids`), as thread entries kind='xresult'."""
    out = []
    for e in snap.item_events(item_id):
        if e['op'] == 'note' and e.get('child') and e['child'] not in kids:
            fam, _, cid = str(e['child']).rpartition(':')
            out.append({'t': e['t'], 'who': 'agent', 'kind': 'xresult', 'seq': e['seq'], 'by': e.get('by'),
                        'family': fam or None, 'id': cid, 'text': _clip(e.get('text'), 6000),
                        'rounds': [legacy_fields(e.get('text'))]})   # R9109-4: another board's result text
    return out


def task_thread(snap, it, notes, questions, children=(), hosted=()):
    """R654: one task's rounds as a conversation instead of one flat list. Entries, oldest first:
    who=user   your notes on the task (each one starts a new round);
    who=agent  an instance's notes, its wait (with the result it will finish with), its done result,
               and items it posted that name the task (children excepted: see who=child);
    who=child  R2917: a sub-item (`children`, ids) at the time it was posted, so the card reads as one
               timeline instead of a separate "handed on" list above it; the card's `children` holds its row.
               A child that is a question to you is not repeated: its question box (who=question) stands for it;
    who=question  a question to you (rendered as the question box, answer included), after the reply the
               instance wrote alongside it (R742, _question_slot);
    who=system the bookkeeping in between (claim, lease renewals, release, read, resolve, expiry), one
               line per run of them (`events`), so it no longer interleaves with the conversation.
    Notes the board adds for a child's result (`note --child`) are left out: the children line has them,
    and so does a settled done, which shows as a system line instead of repeating them all.
    R4121 (user, R4123): except a result posted back by another family (`child` 'family:Rnn', not in
    `children`): nothing else shows it, so it is a message, kind='xresult', at the time it arrived.
    The recheck card (R3464, the done card's recheck.fired.card) sits at the time its conclusion came in.
    R5289: `hosted` = the cards host_tasks hangs on this task: another family's result posted back onto one of them
    (a sub-card that asked that family) shows here too, `on` naming the card it arrived on."""
    human = set(snap.human) | {USER}
    kids = set(children)
    raw = _foreign_results(snap, it['id'], kids)
    # R5923: a result Board._deliver_result already carried up here (a note with `relay`) shows once, as that note
    relayed = {e.get('relay') for e in snap.item_events(it['id']) if e['op'] == 'note' and e.get('relay')}
    for h in hosted:
        if h != it['id']:
            raw += [dict(x, on=h) for x in _foreign_results(snap, h, set((snap.items.get(h) or {}).get('children') or ()))
                    if (f'{x["family"]}:{x["id"]}' if x['family'] else x['id']) not in relayed]
    given, wait_note = 0, ''        # R6617: wait results the board took back (Board.fold `given`) so far
    for e in snap.item_events(it['id']):
        op = e['op']
        if op in ('wait', 'done') and e.get('rewrite'):
            given = 0
        if op == 'wait':
            wait_note = (event_text(e, 'note') or '').strip()
        elif op == 'release' and e.get('drop_wait') and wait_note:
            given, wait_note = given + 1, ''
        elif op in ('reopen', 'reask'):
            given, wait_note = 0, ''
        if op == 'post' or (op == 'note' and e.get('child')):
            continue
        inst = e.get('instance')
        who_inst = snap.inst_names.get(inst) or inst
        if op == 'note':
            user = e.get('by') in human
            raw.append({'t': e['t'], 'who': 'user' if user else 'agent', 'kind': 'note', 'seq': e['seq'],
                        'by': e.get('by'), 'instance': None if user else who_inst, 'text': _clip(e.get('text'), 4000)})
        elif op == 'wait':
            # R8918: seq = the message's fixed id on the console page (msgKey), as for a note
            raw.append({'t': e['t'], 'who': 'agent', 'kind': 'wait', 'seq': e['seq'], 'by': e.get('by'), 'instance': who_inst,
                        'on': list(e.get('on') or []), 'commit': e.get('commit'), 'text': _clip(event_text(e, 'note'), 4000),
                        'conclusion': event_fields(e, 'note')['conclusion'] or None,     # R9109-3
                        'rounds': event_view(e, 'note', it)})   # R9109-4
        elif op == 'done' and not e.get('settled'):
            # R6617: the event holds only what this round added; `given` = how many earlier results above it
            # continues (the console shows one folded line for them instead of the text again)
            raw.append({'t': e['t'], 'who': 'agent', 'kind': 'done', 'seq': e['seq'], 'by': e.get('by'), 'instance': who_inst,
                        'text': _clip(event_text(e), 6000), 'given': given, 'conclusion': event_fields(e)['conclusion'] or None,
                        'rounds': event_view(e, 'result', it)})   # R9109-4
            if timing_text(e.get('timing')):     # R10241-4: a member's card, segment by segment
                raw.append({'t': e['t'], 'who': 'system', 'op': 'timing',
                            'text': f'member timing: {timing_text(e["timing"])}'})
        else:
            label = {'claim': f'claimed by {e.get("by") or ""}'.strip() + (f' ({who_inst})' if who_inst else ''),
                     'release': 'released (back in the queue)', 'renew': 'lease renewed', 'reopen': "reopened with the user's answer",
                     'read': f'read by {e.get("by") or ""}'.strip(), 'resolve': f'{e.get("on")} met',
                     'cancel': 'cancelled' + (f': {_clip(e.get("reason"), 200)}' if e.get('reason') else ''),
                     'done': (f'done: delivered; its recheck ({", ".join(e["recheck"].get("on") or [])}) runs on as a '
                              f'monitor' if e.get('recheck') else   # R2388
                              f'done: the board settled it once {", ".join((it.get("waited") or {}).get("on") or []) or "its waits"} were met'),
                     'recheck_fired': ('recheck dropped: the result has no recheck line, no card posted (R2735)'
                                       if e.get('why') == 'no_line' else
                                       'recheck closed: the counted event never happened before its deadline, '
                                       'no card posted (R12172)' if e.get('why') == 'no_event' else
                                       f'recheck {e.get("why") or "due"}: {e.get("card") or "a new card"} posted'),
                     }.get(op, op)
            raw.append({'t': e['t'], 'who': 'system', 'op': op, 'text': label, 'resume': bool(e.get('drop_wait'))})
    if it.get('expired_from'):
        raw.append({'t': it.get('claim_t') or it['t'], 'who': 'system', 'op': 'expired',
                    'text': f'lease of {it["expired_from"]} expired; back in the queue'})
    for n in notes:
        o = snap.items.get(n['id']) or {}
        if o.get('parent') == it['id']:
            continue
        raw.append({'t': n['t'], 'who': 'agent', 'kind': 'item', 'id': n['id'], 'item_kind': n['kind'],
                    'by': n['from'], 'to': n['to'], 'title': n['title'], 'text': n['body'], 'state': n['state'],
                    'result': _clip(n.get('result'), 1500), 'rounds': n.get('rounds')})
    qids = {q['id'] for q in questions}
    rc = recheck_card(it)
    for c in children:
        o = snap.items.get(c)
        if o and c not in qids:
            # R4121: the recheck's conclusion reads where it arrived, not where the card was posted
            t = (o.get('closed_t') or o['t']) if c == rc and o['state'] == 'done' else o['t']
            raw.append({'t': t, 'who': 'child', 'id': c})
    for x in raw:
        x['k'] = x['t']
    for q in questions:
        raw.append({'t': q['t'], 'k': _question_slot(snap, q, raw), 'who': 'question', 'id': q['id']})
    raw.sort(key=lambda x: x['k'])
    for x in raw:
        x.pop('k', None)
    # R1197: the board taking a wait back (release with drop_wait: a resume wait met, a deadline lapsed, a user
    # wait answered) also starts a round, so a task that went wait -> resume several times folds its earlier runs
    out, rnd, resumed = [], 1, False
    for x in raw:
        if x['who'] == 'system':
            resumed = resumed or x.pop('resume', False)
            if out and out[-1]['who'] == 'system':
                out[-1]['events'].append(x)
                out[-1]['t_end'] = x['t']
            else:
                out.append({'who': 'system', 't': x['t'], 't_end': x['t'], 'round': rnd, 'events': [x]})
            continue
        if x['who'] == 'user':
            rnd += 1
            resumed = False
        elif resumed:
            rnd += 1
            resumed = False
            x['resumed'] = True
        x['round'] = rnd
        out.append(x)
    for s in out:
        if s['who'] == 'system':
            s['text'] = _system_line(s['events'])
    return out


def _question_slot(snap, q, raw):
    """R742: where a question to you sits in the thread. An instance posts its question first and writes its
    reply (note / wait / done) right after, so by time the question came before the answer it asks about.
    Read order is reply, then question: the question moves after the instance's messages written after it,
    up to when you answered it or wrote your next note (what comes after that stays after it).
    R2177: a cancelled question is closed too (cancel bounds it like done), and a question never crosses into a
    later round: the board taking a wait back (release with drop_wait) bounds it. Without these, a question a
    sub-item posted and cancelled seconds later sat after the last message of the parent's resumed round,
    unfolded, below the final result."""
    bound = float('inf')
    for e in snap.item_events(q['id']):
        if e['op'] in ('done', 'cancel'):
            bound = e['t']
            break
    bound = min([bound] + [x['t'] for x in raw if x['t'] > q['t'] and (
        x['who'] == 'user' or (x['who'] == 'system' and x.get('resume')))])
    later = [x['t'] for x in raw if x['who'] == 'agent' and q['t'] <= x['t'] < bound]
    return max(later) + 1e-6 if later else q['t']


def _system_line(events):
    """claim, renew ×5, read -> 'claimed by x · lease renewed ×5 · read by user' (repeats folded)."""
    parts = []
    for e in events:
        if parts and parts[-1][0] == e['text']:
            parts[-1][1] += 1
        else:
            parts.append([e['text'], 1])
    return ' · '.join(t + (f' ×{n}' if n > 1 else '') for t, n in parts)


def last_activity(snap, inst):
    """R652: newest sign of life of instance `inst`: its board writes (any `ab` call touches alive/), its status
    file, its turn start / end in the registry, and the runtime's newest turn output. None = nothing known."""
    if not inst:
        return None
    acts = getattr(snap, '_last_act', None)
    if acts is None:
        acts = {}
        for e in snap.events:
            i = e.get('instance')
            if i:
                acts[i] = max(acts.get(i, 0), e.get('t') or 0)
        try:
            from ..board import _safe as board_safe
            for name, t in snap.board_files().alive().items():
                acts[('alive', name)] = t
            snap._board_safe = board_safe
        except Exception:
            snap._board_safe = None
        snap._last_act = acts
    ts = [acts.get(inst)]
    if getattr(snap, '_board_safe', None):
        ts.append(acts.get(('alive', snap._board_safe(inst))))
    ts.append((snap.status_by.get(inst) or {}).get('t'))
    r = snap.reg.instances.get(inst) or {}
    turn = r.get('turn') or {}
    ts += [turn.get('started_t'), turn.get('ended_t')]
    if snap.runtime is not None and r.get('handle'):
        try:
            ts.append(snap.runtime.last_output_t(r['handle']))
        except Exception:
            pass
    ts = [t for t in ts if t]
    return max(ts) if ts else None


def eta_of(snap, it):
    """R652: the item's estimate vs elapsed time, graded ok / over / slow / stuck (eta.grade), or None."""
    if it.get('state') != 'claimed' or it.get('waiting'):
        return None    # R15797: before settings(), which eta_alerts would otherwise run for every card
    from ..eta import grade, held, settings, start_t
    d, factor, quiet = settings(snap.dpol)
    data = snap.reg.data
    if held(snap.reg.instances.get(it.get('instance')), data, snap.now):
        return None   # R7217: held by a plan usage limit: no time counts, no slow/stuck alert
    return grade(dict(it, claim_t=start_t(it, data)), snap.now, last_activity(snap, it.get('instance')), d, factor,
                 quiet)


def eta_card(snap, it):
    """R1236: eta_of for the console state, without the two numbers that move with the clock (elapsed_s,
    quiet_s): the page counts them itself from `claim_t` and `last_t`. Nothing in the state may be a
    "seconds since / until now" (tests/test_ui.py test_state_has_no_clock_numbers)."""
    g = eta_of(snap, it)
    if g is None:
        return None
    from ..eta import start_t   # R7217: counted from the resume after a plan-limit hold
    return dict({k: v for k, v in g.items() if k not in ('elapsed_s', 'quiet_s')}, claim_t=start_t(it, snap.reg.data))


def eta_alerts(snap):
    """R652: claimed items far past their estimate. stuck (nothing from the instance for eta_quiet) -> warn,
    counted in Waiting on you, with Attach / Stop of the instance; slow (past it, but still active) -> info.
    R11095-6: this red alert is the only thing a stuck item gets (no daemon check card, no question)."""
    from ..eta import fmt
    out = []
    for it in sorted(snap.items.values(), key=lambda i: i['seq']):
        g = eta_of(snap, it)
        if not g or g['level'] not in ('stuck', 'slow'):
            continue
        inst = it.get('instance')
        name = snap.inst_names.get(inst) or inst
        est = f'expected {fmt(g["eta_s"])}'
        if g['level'] == 'stuck':
            title = f'{it["id"]} may be stuck: {est}, {fmt(g["elapsed_s"])} elapsed, `{name}` silent for {fmt(g["quiet_s"])}'
            reason = (f'{it["to"]}: {_clip(it["title"], 120)}. Over {g["limit_s"] / max(g["eta_s"], 1):.0f}x its estimate, '
                      f'no output or board activity for {fmt(g["quiet_s"])}. Attach to look; Stop if it is stuck '
                      '(its items go back to the queue).')
            level = 'warn'
        else:
            title = f'{it["id"]} slower than estimated: {est}, {fmt(g["elapsed_s"])} elapsed, `{name}` still active'
            reason = (f'{it["to"]}: {_clip(it["title"], 120)}. Last activity {fmt(g["quiet_s"])} ago; '
                      'still working.')
            level = 'info'
        out.append({'level': level, 'id': f'eta:{it["id"]}', 'title': title, 'reason': reason, 't': it['claim_t'],
                    'item': it['id'], 'instance': inst, 'instance_name': name,
                    'attachable': inst in snap.reg.instances,
                    'stoppable': (snap.reg.instances.get(inst) or {}).get('state') not in (None, 'stopping', 'stopped',
                                                                                         'failed')})
    return out


def _waiting(snap, it):
    """Where a not-yet-live item is stuck (board R300): what it waits on, what is still pending, the merged
    commit, the result it will finish with."""
    w = it.get('waiting')
    if not w or it['state'] != 'claimed':
        return None
    pending = []
    held_by = {h['id']: h for h in merge_holds(snap.items, it, snap.now)}
    for p in w.get('pending') or []:
        on = p.split(' ', 1)[0]
        kind, _, ref = on.partition(':')
        text = {'restart': f'restart of the {ref} (merged code is loaded only then)',
                'child': f'handed on: {ref}', 'after': f'queued after {ref}',
                'user': f'acting on your answer to {ref}' if ref else 'your answer'}.get(kind, p)
        if kind == 'user' and ref and p.endswith('(answered, not acted on)'):
            # R2988: an answered question pinning the card is named as such, not shown as a plain wait
            text = f'your answer to {ref} is in, but no worker has acted on it yet'
        o = snap.items.get(ref) if kind in ('child', 'after', 'user') and ref else None
        if o is not None:
            text += f' ({o["state"]}, {o["to"]}: {_clip(o["title"], 80)})'
        why = None
        if kind == 'restart' and merge_status(snap, it) == 'failed':   # R13204: the repair card holds it now
            fix = (it.get('merge') or {}).get('fix')
            why = (f'merge failed; repair card {fix} has it, restart after that merges' if fix
                   else 'merge failed; restart after it is repaired and merged')
        elif kind == 'restart' and merge_status(snap, it) not in ('missing', 'unknown'):   # R818: when the restart happens
            why = restart_when(snap, it, ref)
            if merge_status(snap, it) == 'merging':   # the merge train in flight (proc=None: no hold part)
                why = '；'.join(x for x in (restart_why(snap, None), why) if x)
        elif kind == 'child' and ref:     # R1963: a child stuck on a commit that is not on master
            why = lost_child_why(snap, ref)
        held = held_by.get(ref) if kind in ('child', 'after') else None
        if held:                           # R9806: held 2h+ by a card whose branch has not merged: red
            why = '; '.join(x for x in (_hold_line(snap, held), why) if x)
        pending.append({'on': on, 'text': text, 'why': why, 'held': bool(held)})
    return {'since': w['t'], 'on': w['on'], 'pending': pending,
            'deadline_at': wait_deadline_at(snap, w),      # R2353: when it goes back to open by itself
            'commit': w.get('commit'), 'result': w.get('note'),
            'by': it.get('by'), 'missing': _wait_set(snap, 'missing', it), 'merge': merge_status(snap, it),
            'unknown': _wait_set(snap, 'unknown', it) or None}     # R12137: why it cannot be told (red)


def _hold_line(snap, h):
    """R9806: one line on an awaiting-merge card holding another (merge_holds entry)."""
    o = snap.items.get(h['id']) or {}
    br = (o.get('merge') or {}).get('branch') or '?'
    st = 'its merge failed' if h['state'] == 'failed' else 'its branch is not merged'
    return (f'held {_mins(snap.now - h["since"])} by {h["id"]}: {st} ({br}); the daemon settles a stale record '
            f'by itself, else `ab merge drop {h["id"]} --reason …`')


def merge_hold_text(snap, it):
    """R9806: the red line of a card held 2h+ by awaiting-merge cards (merge_holds), or None."""
    hs = merge_holds(snap.items, it, snap.now)
    return '; '.join(_hold_line(snap, h) for h in hs) or None


def lost_child_why(snap, cid, depth=0):
    """R1963: why a parent waiting on child `cid` is stuck when the cause sits below it: `cid` (or a child of
    it, a few levels down) waits on a restart whose commit is not on master (merge_status 'missing') -> one
    line, else None. Without it the parent only said 'waiting on children' while the child card was red."""
    o = snap.items.get(cid)
    w = (o or {}).get('waiting')
    if not (w and o['state'] == 'claimed') or depth > 4:
        return None
    if merge_status(snap, o) == 'missing':
        shas = ', '.join(s[:7] for s in _wait_set(snap, 'missing', o)) or str(w.get('commit'))[:7]
        return (f'{cid} waits on commit {shas}, which is not on master (dropped or never merged); '
                'if it is on no branch the daemon releases it back to open')
    for p in w.get('pending') or []:
        kind, _, ref = p.split(' ', 1)[0].partition(':')
        if kind == 'child' and ref:
            sub = lost_child_why(snap, ref, depth + 1)
            if sub:
                return sub
    return None


def _wait_set(snap, key, it):
    f = getattr(snap, 'wait_missing', None)
    return (f(key) if f else {}).get(it['id']) or []


def merge_status(snap, it):
    """R747: where the commit a waiting item names stands -> merged (on master) | merging (its branch is in the
    running merge train) | failed (R13204: the merge queue failed it and posted a repair card, merge.fix) |
    queued (not on master yet: the merge queue takes it once its instance is idle) | missing (never landed, see
    R579) | unknown (R12137) | in_plan (R16254: in its plan's branch, which is not in master yet) | None (no commit,
    or the daemon has not checked it yet)."""
    w = it.get('waiting') or {}
    m = it.get('merge') or {}
    if not (w.get('commit') or m):
        return None
    if plans.merged_into(it, plan_memo(snap)):     # first: not on master is as it should be, not 'missing'
        return 'in_plan'
    if _wait_set(snap, 'unknown', it):     # R12137: nothing exact can be said: listed, never guessed
        return 'unknown'
    if _wait_set(snap, 'missing', it):
        return 'missing'
    unmerged = _wait_set(snap, 'unmerged', it)
    if _wait_set(snap, 'merged', it) and not unmerged:
        return 'merged'
    # R13204: in the running train = its branch is one the registry records as merging (a parked card has no
    # instance of its own any more: the fold clears it on `ab wait`, so the instance's own record is only a fallback)
    reg = getattr(snap, 'reg', None)
    if reg is not None:
        own = reg.instances.get(w.get('instance') or it.get('instance')) or {}
        if own.get('merging') or (m.get('branch') and any(
                (r.get('merging') or {}).get('branch') == m['branch'] for r in reg.instances.values())):
            return 'merging'
    if m.get('state') == 'failed':          # R13204: not "queued": a repair card (merge.fix) has it now
        return 'failed'
    return 'queued' if unmerged else None


def restart_state(snap):
    """R610: why merged code is not live yet, from what the daemon records each tick: the merge queue's
    branches in flight (registry `merging`) and the auto-restart holds of the console (registry
    `restart_hold`) and the daemon (daemon_restart.json). Computed once per snapshot."""
    if getattr(snap, '_restart', None) is None:
        merging = [{'branch': m.get('branch'), 'since': m.get('t'), 'workload': r.get('workload')}
                   for r in snap.reg.instances.values() for m in [r.get('merging')] if m and not m.get('into')]
        holds = dict(snap.reg.data.get('restart_hold') or {})
        try:
            from ..daemon.selfrestart import restart_hold
            holds['daemon'] = restart_hold(snap.fdir)
        except Exception:
            holds['daemon'] = None
        rnd = snap.reg.data.get('merge_round')
        snap._restart = {'merging': sorted(merging, key=lambda m: m['since'] or 0),
                         'console': holds.get('console'), 'daemon': holds.get('daemon'),
                         'round': rnd if isinstance(rnd, dict) and rnd.get('cadence') else None}
    return snap._restart


def _hm(t):
    return time.strftime('%H:%M', time.localtime(t))


def next_round(snap, queued=False, brief=False):
    """R837 (policy merge_cadence): -> one line on when the next merge-queue round (tests -> merge -> restart
    what went stale) runs, or None with the cadence off. `queued`: said of a branch not in the running train.
    R11462 `brief`: only when, to follow "no merge running · next " in the Daemon card's summary ("at 01:50
    (every 30m)"), without repeating "next merge round" or the restart that is said of a waiting card."""
    st = restart_state(snap)
    rnd = st.get('round')
    if not rnd:
        return None
    if st['merging']:
        if queued:
            return 'queued for the next merge round (after this one and its restarts), restart after it'
        return 'merge round running, restart right after it merges'
    wait = rnd.get('wait')
    if wait in ('console', 'daemon'):
        who = 'console' if wait == 'console' else 'daemon'
        late = f', by {_hm(rnd["latest"])} at the latest' if rnd.get('latest') else ''
        if brief:
            return f'after the {who} restarts{late}'
        return f'restarting {who} first, then the next merge round{late}'
    nxt = rnd.get('next')
    if not nxt or nxt <= snap.now:
        return 'on the next tick' if brief else 'next merge round on the next tick, restart after it'
    every = f'(every {_mins(rnd.get("cadence") or 0)})'
    if brief:
        return f'at {_hm(nxt)} {every}'
    return f'next merge round at {_hm(nxt)} {every}, restart after it'


def _mins(s):
    return f'{max(0, s) / 60:.0f}m' if s >= 60 else f'{max(0, s):.0f}s'


def restart_why(snap, proc, merging=True):
    """-> one line on why the restart of `proc` (console / daemon) has not happened yet, or None."""
    st = restart_state(snap)
    bits = []
    if merging and st['merging']:
        m = st['merging'][0]
        more = f' +{len(st["merging"]) - 1} more' if len(st['merging']) > 1 else ''
        bits.append(f'merging ({m["branch"]}{more}, {_mins(snap.now - (m["since"] or snap.now))}; '
                    'goes into master once its tests pass)')
    h = st.get(proc)
    if isinstance(h, dict):
        eta = h.get('eta')
        at = time.strftime('%H:%M', time.localtime(eta)) if eta else None
        if h.get('why') == 'quiet':
            latest = h.get('latest')
            cap = (f'; later merges push it back, {time.strftime("%H:%M", time.localtime(latest))} at the latest'
                   if latest and latest > (eta or 0) else '')
            bits.append(f'auto-restart at {at}: code quiet for {_mins(h.get("quiet") or 0)}'
                        f' (last change {_mins(snap.now - (h.get("changed_t") or snap.now))} ago{cap})')
        elif h.get('why') == 'turns':
            bits.append(f'auto-restart after {h.get("turns")} running turns finish' + (f' (by {at})' if at else ''))
        elif h.get('why') == 'merge':   # R826
            bits.append(f'auto-restart after the merge run finishes ({_mins(snap.now - (h.get("started_t") or snap.now))}'
                        ' so far; no new merge starts meanwhile)')
    return '; '.join(bits) or None


def restart_when(snap, it, proc):
    """R818: when the restart a waiting item (`ab wait --on restart:<proc>`) needs will happen, in one line:
    the auto-restart hold (restart_why: 'auto-restart at HH:MM …') once its commit is merged, 'timer starts after
    merge' before, 'restart on the next tick' when nothing holds it any more."""
    ms = merge_status(snap, it)
    if ms == 'in_plan':        # R16254: no restart loads it before the whole plan is in master
        return f'after plan {plans.plan_id(it["merge"]["base"])} goes live'
    if ms in ('queued', 'merging'):
        return next_round(snap, queued=ms == 'queued') or 'timer starts after merge'
    return restart_why(snap, proc, merging=False) or (proc == 'console' and _console_who(snap)) or 'restart on the next tick'


def _console_who(snap):
    """R60: the truth when 'restart on the next tick' would not be: no console runs, or the shared console's home
    is a sibling family whose daemon (not this family's) restarts it. -> one line, or None."""
    try:
        import os
        from ..daemon import console
        rec = console.find_record(snap.fdir)
        if not rec or not console.is_running(rec):
            return 'no console running: settles once one starts'
        if not rec.get('home'):
            return None
        who = console.restarter(snap.fdir, rec)
        if who is None:
            return f'no daemon running to restart the console (it lives in family {os.path.basename(rec["home"])})'
        if os.path.normcase(who) != os.path.normcase(os.path.abspath(snap.fdir)):
            return f'the {os.path.basename(who)} family\'s daemon restarts the shared console on its next tick'
    except Exception:
        return None
    return None


def gittrack_lines(it):
    from ..gittrack import describe
    return describe(it.get('commits'))


def question_options(x):
    """-> (options, recommended key). A restart-console / restart-daemon request without options gets
    approve / reject."""
    opts = x.get('options') or []
    if not opts and x.get('type') == RESTART_CONSOLE:
        return RESTART_OPTIONS, 'approve'
    if not opts and x.get('type') == RESTART_DAEMON:
        return RESTART_DAEMON_OPTIONS, 'approve'
    return opts, x.get('recommend')


def awaiting_followup(snap, q):
    """An answered question whose asker has not acted on the answer yet (board R202). Acted on = the asker's
    workload took it: board_text.answer_taken, the same test the daemon's orphan_replies uses (R5289; I4962 had to
    fix each copy once). R168: with the snapshot's indexes instead of a scan of the whole board per question."""
    if q['state'] != 'done' or not q.get('from'):
        return False
    answered = max((e['t'] for e in snap.item_events(q['id']) if e['op'] == 'done'), default=q['t'])
    return not answer_taken(snap.items, q, answered=answered, ended=snap.ended(), named_by=snap.named_by,
                            result_naming=snap.result_naming, index=snap.answer_index())   # R15797


def question_replies(snap, q):
    """R962: what was done with your answer to question q, so it shows in the question box you answered in
    ("在哪问在哪答"). A reply = an item the asker (or the daemon forwarding the answer to a fresh instance when the
    asker had stopped, daemon.core.orphan_replies) posted after the answer, naming q. Your own tasks and further
    questions to you are left out: they have their own card / box."""
    if q['state'] not in ('done', 'cancelled') or not q.get('from'):
        return []
    answered = max((e['t'] for e in snap.item_events(q['id']) if e['op'] in ('done', 'cancel')), default=q['t'])
    out = []
    for it in snap.named_by(q['id']):   # R168: seq order, only the items that name q
        if (it.get('from') not in (q['from'], 'daemon') or it['t'] < answered
                or (it['kind'] == 'request' and it.get('from') == USER) or snap.is_question(it)):
            continue
        out.append({'id': it['id'], 'to': it['to'], 'state': it['state'], 'title': it['title'],
                    'by': it.get('by'), 'waiting': (it.get('waiting') or {}).get('pending'),
                    'result': _clip(it.get('result') or (it.get('waiting') or {}).get('note'), 3000),
                    'rounds': result_view(it)})   # R9109-4
    return out


def _canceller(x):
    """R5473: who cancelled a question card: you (the console), the daemon, or else the instance that asked."""
    by = x.get('cancel_by')
    return USER if by == UI_INSTANCE else 'daemon' if by == 'daemon' else (x.get('from') or by or '?')


def _question(snap, x):
    opts, rec = question_options(x)
    # R5473: a cancel writes its reason into result; only a done card's result is your answer, a cancelled one's
    # is the canceller's reason (it showed as "you · answer" under R5442)
    gone = x['state'] == 'cancelled'
    return {'id': x['id'], 'kind': x['kind'], 'from': x.get('from'), 'to': x['to'], 'title': x['title'],
            'body': x.get('body') or '', 't': x['t'], 'state': x['state'],
            'answer': x.get('result') if x['state'] == 'done' else None,
            'cancelled': {'by': _canceller(x), 'reason': x.get('result') or '', 't': x.get('closed_t')} if gone else None,
            'answered_t': x.get('closed_t') if x['state'] == 'done' else None,
            'refs': sorted(snap.mentions(x)), 'type': x.get('type'),
            'options': opts, 'recommend': rec,
            # R16744: whose answer it wants (_asked); one asked of a member who was revoked since is the owner's
            'asks': members.OWNER if x.get('asks') and x['asks'] not in members.people(snap.fdir) else x.get('asks'),
            'discuss': bool(x.get('discuss')),   # R7652: asked for a Discuss only card: no Allow changes switch
            'needs_changes': bool(x.get('needs_changes')) and not x.get('discuss')}   # R14079: mark Allow changes



def queue_lines(snap):
    """Ready-but-unclaimed and dep-waiting items -> one live status line each (R465): since when it waits, how many
    of its workload's ready items are ahead of it, and why nothing takes it now. Computed per snapshot, never
    stored, so the age and the reason are current every time the console renders.
    R2658: what the daemon decides at a start (turn slots and the daily budget, both counted over all
    families, the plan usage limit, over_cap, require_approval) is not guessed here: the daemon writes its
    reason per workload every tick (registry `not_started`, daemon.core.Tick.no_start) and this shows it.
    Only what stops a start before the daemon gets to decide stays here: no daemon ticking, a workload
    paused or missing in the spec, and the caps reconcile applies before it proposes a start."""
    pol = snap.dpol or {}
    family = []
    down = daemon_down(snap)
    if down:
        family.append('the family is terminated (press Start)' if terminated(snap) else down)
    noted = {} if down else snap.reg.data.get('not_started') or {}
    active = snap.reg.active()
    cap = pol.get('max_total')
    if cap is not None and len(active) >= cap:
        family.append(f'family at max_total {len(active)}/{cap}')
    stuck = {p['subject']: p['summary'] for p in snap.saved.get('proposals', [])
             if p['kind'] == 'unowned' and p['state'] == 'open'}
    out = {}
    execs = None        # R14501: members.executor_state, read at the first member card
    for w in snap.view['workloads']:
        if w['name'] in snap.human:
            continue
        mine = list(family)
        if noted.get(w['name']):
            mine = [noted[w['name']]]   # the daemon's own reason from its last tick
        elif not w['in_spec']:
            mine.append(f'`{w["name"]}` is not a workload of this family')
        elif w['desired'] == 0:
            mine.append(f'`{w["name"]}` is paused (Desired 0)')
        else:
            per = w['max']
            have = sum(1 for r in active if r['workload'] == w['name'])
            if per is not None and have >= per:
                mine.append(f'`{w["name"]}` at its max {have}/{per}')
        first = 'the daemon starts an instance at its next tick'   # R5216: no idle instance is woken for it
        for n, it in enumerate(w['ready']):
            why = list(mine) or (['behind earlier items'] if n else [first])
            # R7240: since it last went (back) to open, not since it was posted (a clarify card re-queues per answer)
            out[it['id']] = {'since': it.get('queued_t') or it['t'], 'ahead': n, 'why': why,
                             'stuck': stuck.get(it['id'])}
        for it in w['waiting']:
            deps = unmet_deps(it, snap.items)
            out[it['id']] = {'since': it['t'], 'ahead': None, 'why': [_after_text(snap, it, deps)],
                             'stuck': merge_hold_text(snap, it)}   # R9806: red when an unmerged card holds it 2h+
        for it in w.get('members') or []:   # R9168: never this daemon's; only the member's runner takes it
            if it['state'] != 'open':
                continue
            deps = unmet_deps(it, snap.items)
            if execs is None:
                execs = members.executor_state(snap.fdir, snap.now)
            # R14501: red when that member's executor is not reaching the board (or never has): why nobody takes it
            gone = None if deps else members.executor_text(it['assignee'], execs.get(it['assignee']), snap.now)
            if it['assignee'] not in execs:      # R16744: revoked: no executor of theirs will ever take it
                gone = (f'{it["assignee"]} is no longer a member: nobody works this card. Cancel it, or post your own '
                        'card if you want it done')
            out[it['id']] = {'since': it.get('queued_t') or it['t'], 'ahead': None, 'member': it['assignee'],
                             'why': [f'waiting for {it["assignee"]}\'s runner'] + ([_after_text(snap, it, deps)] if deps else []),
                             'executor': (execs.get(it['assignee']) or {'state': 'gone'}).get('state'), 'stuck': gone}
    return out



_MERGE_LABEL = {'merged': 'merged', 'merging': 'merging', 'queued': 'queued to merge', 'missing': 'commit not in master',
                'unknown': 'cannot tell', 'in_plan': 'merged into plan, not live'}


def _plan_hold(p):
    """R16674: ' (done, live once plan R5 lands)' of a pending entry whose card is closed but its plan not live."""
    return ' ' + p.partition(' ')[2] if 'live once plan' in p else ''


def _after_text(snap, it, deps):
    """'after R5, R6 (done, live once plan R6 lands)': the --after cards still holding `it`."""
    return 'after ' + ', '.join(d + _plan_hold(f'{d} ({dep_word(snap.items.get(d), it, snap.items)})') for d in deps)


def wait_short(snap, it):
    """R767: one short line on what a claimed-but-waiting item (`ab wait`) waits on, e.g.
    'restart daemon (commit 319553e, merging)' / 'child R727'. No session is needed for it."""
    w = it.get('waiting') or {}
    bits = []
    for p in w.get('pending') or []:
        kind, _, ref = p.split(' ', 1)[0].partition(':')
        if kind == 'restart':
            m = merge_status(snap, it)
            extra = [f'commit {str(w["commit"])[:7]}'] if w.get('commit') else []
            if m == 'failed':     # R13204: which card repairs it; no restart time until that lands
                fix = (it.get('merge') or {}).get('fix')
                extra.append(f'merge failed, {fix} repairing it' if fix else 'merge failed')
            elif m in _MERGE_LABEL:
                extra.append(_MERGE_LABEL[m])
            if m not in ('missing', 'unknown', 'failed'):   # R818: when it will restart (a missing commit never makes it live)
                extra.append(restart_when(snap, it, ref))
            bits.append(f'restart {ref}' + (f' ({", ".join(extra)})' if extra else ''))
        elif kind == 'child':
            lost = lost_child_why(snap, ref)    # R1963: the parent card names a child stuck on a lost commit
            bits.append(f'child {ref}' + (' (its commit is not on master)' if lost else _plan_hold(p)))
        elif kind == 'after':
            bits.append(f'after {ref}' + _plan_hold(p))
        elif kind == 'user' and ref and p.endswith('(answered, not acted on)'):
            bits.append(f'answer to {ref} not acted on yet')   # R2988: name the question that holds it
        elif kind == 'user':
            bits.append('your answer')
        else:
            bits.append(p)
    return '; '.join(bits) or 'waiting (' + ', '.join(w.get('on') or []) + ')'


def wait_facts(snap):
    """R2667: the facts the console judges waits with — board.WaitFacts over this snapshot (cached action log,
    registry, board events, merge status, policy wait_deadline_default). The rules themselves are
    board.wait_gate / card_waits, the same ones the daemon runs."""
    f = getattr(snap, '_wait_facts', None)
    if f is not None:
        return f
    reg = getattr(snap, 'reg', None)

    def merges(t, inst=None):    # R2577: from the waiting instance's own merge on
        return merges_after(snap.actions(), t, inst, reg.instances if reg is not None else None,
               getattr(snap, 'items', None))

    # R12171: every family's records, as the daemon counts them (famcount); the own family from this snapshot.
    # R15792: the other families' records and counts are kept COUNT_EVERY as the daemon's run loop keeps them (their
    # changes ring nothing here), the own family's counts are carried and only its new records matched (own_tail):
    # fetching every board and matching every record per Monitors row was 0.9 s of each /api/state build
    from ..daemon.clocks import COUNT_EVERY
    fams = famcount.Families(getattr(snap, 'fdir', None), own_board=lambda s: snap.events,
                             own_actions=lambda s: snap.actions(), keep_s=COUNT_EVERY,
                             now=getattr(snap, 'now', None) or time.time(), own_tail=True)

    def count(source, pattern, t, card=None):     # raises on a bad pattern: wait_gate shows it as unreadable
        return fams.count(source, pattern, t, None, card)['total']
    def own_start(t, inst=None):  # R10675: count: gates too
        return own_merge_start(snap.actions(), t, inst, reg.instances if reg is not None else None,
               getattr(snap, 'items', None))
    f = WaitFacts(merges, count, lambda it: merge_status(snap, it),
                  (getattr(snap, 'dpol', None) or {}).get('wait_deadline_default'), own_start)
    try:
        snap._wait_facts = f
    except AttributeError:
        pass
    return f


def gate_progress(snap, it, on):
    """R2889: machine-decidable progress of one wait condition on a parked card -> {text, done, total},
    or None for a condition only a person can meet (`user`), which no monitor tracks. A thin wrapper of
    board.wait_gate (R2667). English only (R435)."""
    w = it.get('waiting') or it.get('recheck') or {}     # R2388: a closed card's recheck counts the same way
    g = wait_gate(getattr(snap, 'items', {}), it, on, w, wait_facts(snap))
    return None if g['text'] is None else {'text': g['text'], 'done': g['done'], 'total': g['total']}


def wait_deadline_at(snap, w):
    """R2885/R2353: when a wait is released back to open if still unmet (epoch), or None (board.wait_deadline_at,
    the rule the daemon's resolve_expired_waits / fire_rechecks use)."""
    return _deadline_at(w, wait_facts(snap).default_deadline_s)


# ---------------------------------------------------------------- one card, any card (R4160)
CARD_TEXT_MAX = 20000   # per text field; a result longer than this is cut (the board keeps it whole)
CARD_LINKS_MAX = 30     # rows per related list


def _card_row(o, with_result=False):
    w = o.get('waiting') if o['state'] == 'claimed' else None
    row = {'id': o['id'], 'kind': o['kind'], 'from': o.get('from'), 'to': o.get('to'), 'state': o['state'],
           'waiting': bool(w), 'title': o.get('title') or '', 't': o.get('t')}
    tr = o.get('trigger')
    member = tr.get('member') if isinstance(tr, dict) else None
    if member:
        row['member'] = member      # R8649: a member sent it (R8369); the drawer shows "by <name>"
    if with_result:
        res = (w or {}).get('note') if w else o.get('result')
        row['result'] = _clip(res, CARD_TEXT_MAX) if res else None
        row['conclusion'] = _conclusion(o)      # R6927
        row['rounds'] = result_view(o)          # R9109-4: what the drawer draws of it
    return row


def card_task(snap, it, reader=USER, joined=None):
    """R13079 (R13069-2): `it` as the full card the Tasks column draws (_task_card), for the drawer: the user wanted
    a card opened by its id to look like that card expanded in Tasks (earlier rounds folded, quoted rounds folded,
    the Quote / Mark read / Rewind row), not every round, note and related card spread out at once. One of the
    user's tasks gets the records it hosts as in tasks(); any other card (one an agent posted, a notice) the same
    layout with what it has: its own thread and children; `own` False tells the page it takes no Quote / Rewind."""
    from .. import rewind
    items = snap.items
    own = it['kind'] == 'request' and it.get('from') == USER
    chosen_from, mine = None, []
    if own:
        chosen_from = next((r for r in it.get('refs') or [] if (items.get(r) or {}).get('state') == 'cancelled'
                            and snap.is_unrouted(items[r])), None)
        hosts = {it['id'], chosen_from} - {None}
        mine = [x for x in sorted(items.values(), key=lambda i: i['seq'])
                if x['id'] != it['id'] and hosts & set(snap.hosts(x))]
    rew = rewind.status(snap.fdir) if own else {}
    questions, light = _light_card(snap, it, mine, rew, authorized_quotes(items) if own else {}, reader, joined, own)
    card = _task_card(snap, it, chosen_from, mine, questions, light, qlines=queue_lines(snap),
                      status_by={s['instance']: s for s in snap.statuses}, reader=reader, joined=joined)
    card.update(own=own, kind=it['kind'], parent=it.get('parent'))
    if not own:
        card['route'] = {'how': f'posted by {it.get("from") or "?"}', 'reason': ''}
    return card


def card_view(snap, item_id, reader=USER, joined=None):
    """R4160: any card on this board by id (GET /api/card?id=R477), for the console's card drawer: the user
    could not see a card an agent posted to itself (R477, behind notice N479) since the Tasks column lists only
    the user's own requests. R13079: `task` = the card as Tasks draws it expanded (card_task); a notice / report
    adds `names`, the cards it points to with their results (its 'see R477' shows R477's conclusion under it).
    None when the board has no such id."""
    it = snap.items.get(item_id)
    if it is None:
        return None
    out = _card_row(it)
    out['task'] = card_task(snap, it, reader, joined)
    if it['kind'] not in ('request', 'incident'):
        named = [snap.items[i] for i in sorted(snap.mentions(it), key=lambda i: snap.items[i]['seq'])
                 if i in snap.items]
        out['names'] = [_card_row(o, with_result=True) for o in named[:CARD_LINKS_MAX]]
    return out


TITLE_MAX = 120     # chars of one title (the page cuts it shorter beside the id; this is the hover text)
TITLES_MAX = 300    # ids per request (app.js REF_BATCH)


def card_titles(snap, ids):
    """R6841: {id: title} for the ids that are cards of this board (GET /api/titles?ids=R1,R2): the console
    puts a named card's title next to its id in a result. Any card, an archived one too (the snapshot keeps
    every folded item): /api/state lists only the user's tasks, most ids a result names are not in it. An
    id the board does not have, or a card without a title, is left out."""
    out = {}
    for i in ids[:TITLES_MAX]:
        it = snap.items.get(i)
        title = ' '.join(str((it or {}).get('title') or '').split())
        if title:
            out[i] = _clip(title, TITLE_MAX)
    return {'titles': out}


