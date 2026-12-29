"""What the console shows and what a wait waits on: wait gates, count:/merges: progress, settled results; split
out of board.py (R3063), which re-exports every name."""
import json
import re

from .board_base import COUNT_BOARD_FIELDS, COUNT_PATTERN_MAX, COUNT_TEXT_MAX, HUMAN, ITEM_ID_RE, RECHECK_GATES, Conflict, _get
from .board_text import answer_taken, delivered_to, followups, links  # noqa: F401  (delivered_to: re-exported)
from .plans import holds_outside, in_plan_branch, parked, plan_id, plan_of
from .prompttext import texts

TEXT = texts(__file__)


def shown_items(items, keep, hops=4):
    """R83: of the finished items `keep`, the ones the console shows: the user's tasks, and items that hang on a
    user task in `keep` or on a live item — through parent / refs / after or an id their title or body names,
    up to `hops` steps (a superset of what ui.views.tasks links to a card, so nothing shown is dropped)."""
    def task(i):
        it = items[i]
        return it['kind'] == 'request' and it.get('from') in HUMAN

    def live(i):
        return items[i]['state'] not in ('done', 'cancelled')

    tasks = {i for i in keep if task(i)}
    out = set(tasks)
    for i in keep - tasks:
        seen, todo, hit = {i}, [i], False
        for _ in range(hops):
            nxt = []
            for j in todo:
                o = items[j]
                for k in links(o) | set(ITEM_ID_RE.findall((o.get('title') or '') + '\n' + (o.get('body') or ''))):
                    if k in seen or k not in items:
                        continue
                    if k in tasks or live(k):
                        hit = True
                        break
                    seen.add(k)
                    if not task(k):       # a user task that folds is a dead end, not a way to another card
                        nxt.append(k)
                if hit:
                    break
            if hit or not nxt:
                break
            todo = nxt
        if hit:
            out.add(i)
    return out


def awaiting_merge(it):
    """R8198: 'pending' / 'failed' while a done card's branch is not on the base yet (Board.mark_merge), else
    None (merged, nothing to merge, or not done)."""
    st = (it.get('merge') or {}).get('state')
    return st if it.get('state') == 'done' and st in ('pending', 'failed') else None


def merge_tracked(it):
    """R12137: the card's merge record is the daemon's to mark (merged with its landed commit / failed /
    dropped): a done card's, and a card still waiting (`ab wait` with its branch recorded, e.g. on a restart),
    whose restart wait is judged by the commit its branch landed as."""
    return bool(it.get('merge')) and (it.get('state') == 'done'
                                      or (it.get('state') == 'claimed' and bool(it.get('waiting'))))


def count_pattern_error(pattern):
    """R2323: why `pattern` cannot drive a count: gate (missing, too long, not a regex) -> str, or None if ok."""
    if not pattern:
        return TEXT('pattern.missing')
    if len(pattern) > COUNT_PATTERN_MAX:
        return TEXT('pattern.long', size=len(pattern), most=COUNT_PATTERN_MAX)
    try:
        re.compile(pattern)
    except re.error as e:
        return TEXT('pattern.invalid', error=e)
    return None


def count_record_text(source, rec):
    """R2323: the text a count: gate searches in one record. `board`: an event's title/body/result/text/
    reason; `actions`: the whole action-log line as JSON (e.g. match `"action": "daemon_restart"`). Clipped
    to COUNT_TEXT_MAX so a backtracking pattern stays bounded."""
    if source == 'board':
        # R2376: also `op=<op>` and, for a wait, `on=<conditions>`, so adoption of a wait form is countable
        # (e.g. `on=.*count:` = cards parked on a count gate); R2323 could not count its own review without it.
        head = [f'op={rec["op"]}'] if rec.get('op') else []
        if rec.get('on'):
            head.append('on=' + ' '.join(map(str, rec['on'])))
        if rec.get('op') == 'done' and rec.get('result') is None and isinstance(rec.get('fields'), dict):
            from .board_text import fields_text      # R9109-1: a done round stored as fields alone
            rec = dict(rec, result=fields_text(rec['fields']))
        txt = '\n'.join(head + [str(rec[k]) for k in COUNT_BOARD_FIELDS if rec.get(k)])
    else:
        txt = json.dumps(rec, ensure_ascii=False, sort_keys=True)
    return txt[:COUNT_TEXT_MAX]


START_ACTIONS = ('merged', 'plan_landed')    # the action-log records merges_after / own_merge_start look at


def merges_after(actions, t, inst=None, instances=None, items=None):
    """R2577: progress of a `merges:<n>` gate -> (merges counted, branch still to land or None).
    `merges:<n>` means "n merges once this change is live": when the waiting instance `inst` has its own
    worktree branch, the count starts at that branch's own 'merged' record (it counts as the first), and is 0
    while the branch has not landed yet (its worktree not released, no 'merged' for it after `t`) — another
    branch merging first used to fire the recheck before the change was on base (R2570). No own branch (no
    worktree, released with nothing to land, instance unknown / old record): every merge after `t` counts.
    A branch of a plan (R16994): from the merge that brought the plan into base, see own_merge_start.
    `actions`: the daemon action log; `instances`: registry instance records by id. Registry-only, no git."""
    merged = [a for a in actions if a.get('action') == 'merged' and (a.get('t') or 0) > (t or 0)]
    start, branch = own_merge_start(actions, t, inst, instances, items)
    if branch:
        return 0, branch
    return sum(1 for a in merged if (a.get('t') or 0) >= start), None


def _plan_live_t(actions, t, pid):
    """R16994: when plan `pid`'s branch first went into base at or after `t`, else None. Its own train logs 'merged'
    with `plan`; a landing by its repair card's branch, or one found in base later, only 'plan_landed', some ticks
    after the 'merged' record with the same commit that brought it in: that record's time then."""
    t = t or 0
    lands = [a for a in actions if a.get('action') in START_ACTIONS and a.get('plan') == pid and (a.get('t') or 0) >= t]
    if not lands:
        return None
    first = min(lands, key=lambda a: a.get('t') or 0)
    return min([first.get('t') or 0] + [a.get('t') or 0 for a in actions if first.get('commit')
                                        and a.get('action') == 'merged' and a.get('commit') == first['commit']
                                        and (a.get('t') or 0) >= t])


def own_merge_start(actions, t, inst=None, instances=None, items=None):
    """R2577/R10675: where a recheck gate of the waiting instance `inst` starts counting -> (start t, branch still
    to land or None). Its own worktree branch merged after `t`: that 'merged' record's time; not landed yet (worktree
    not released): (t, branch) -- the gate counts nothing until it lands; no own branch / unknown instance: (t, None).
    merges: counts merges from it (merges_after); count: counts records after it, so a count:actions recheck is
    not met by old code's records while its change sits in the merge queue (R10671: R10652 counted the watchdog's
    old-code kills).
    R16994 (R16669): a worktree made from a plan's branch lands there, which is not live: the start is the plan's
    landing in base (_plan_live_t), and until then the branch still to land is the plan's. With nothing of its own
    to land (a plan card's closing round), the plan is still to land while a card of `items` (the board's cards)
    has its change in, or on the way to, the plan's branch; without `items` that case counts from `t`."""
    rec = (instances or {}).get(inst) if inst else None
    if not rec:
        return t, None
    own = [a.get('t') or 0 for a in actions
           if a.get('action') == 'merged' and a.get('instance') == inst and (a.get('t') or 0) > (t or 0)]
    wt = rec.get('worktree') or {}
    if not own and wt and not rec.get('worktree_released'):
        return t, wt.get('branch') or '?'
    since = min(own) if own else t
    base = wt.get('base')
    pid = plan_id(base)
    if not pid:
        return since, None
    live = _plan_live_t(actions, since, pid)
    if live is not None:
        return live, None
    if own or any((i.get('merge') or {}).get('base') == base
                  and i['merge'].get('state') in ('pending', 'failed', 'merged') for i in (items or {}).values()):
        return t, base
    return t, None


ECHO_CONTEXT = 30      # R9295: chars of same-line context around a match compared with the card's own result


def _own_ids(records, card):
    """R9295: the waiting card and the cards posted under it (its recheck card, their children), in order."""
    own = {card}
    for r in records:
        if r.get('op') == 'post' and r.get('id') and r.get('parent') in own:
            own.add(r['id'])
    return own


def _is_echo(txt, rx, own_text):
    """R9295: every match of `rx` in `txt` sits in a copy of the waiting card's own result: the match with up to
    ECHO_CONTEXT chars on its line around it (quote marks '> ' dropped) occurs verbatim in `own_text`. A match
    with no context to compare (a bare title) is never an echo."""
    hits = list(rx.finditer(txt))
    for m in hits:
        s, e = m.span()
        ls = txt.rfind('\n', 0, s) + 1
        ls += re.match(r'(?:> ?)*', txt[ls:s]).end()
        le = txt.find('\n', e)
        le = len(txt) if le < 0 else le
        win = txt[max(ls, s - ECHO_CONTEXT):min(le, e + ECHO_CONTEXT)]
        if len(win) - (e - s) < 10 or win not in own_text:
            return False
    return bool(hits)


def echo_key(records, card):
    """R9295: what count_since judges a board record's echo of the waiting `card` by -> (frozenset of the card and
    the cards posted under it, the text of its own done / wait records). R15792: famcount.tail_count keeps a carried
    count only while this is unchanged."""
    own = _own_ids(records, card)
    return frozenset(own), '\n'.join(count_record_text('board', r) for r in records
                                     if r.get('id') == card and r.get('op') in ('done', 'wait'))


def count_since(source, records, pattern, t, card=None, until=None):
    """R2323: how many `records` of `source` newer than `t` (and, R12171, not newer than `until`) match `pattern`
    (the count: gate's progress; the daemon and the console both use it, over every family through
    famcount.Families). Raises re.error on a bad pattern; the caller logs it.
    R9295: `card` = the waiting card. On the board its own result names what it counts (the recheck line), so
    its echoes are not counted: records of the card and the cards posted under it (its recheck card), notes
    '<id> done: …' relaying them, and any record whose every match lies in a verbatim copy of the card's result
    (a merge or review card quoting it). R6642's count:board:3 was met by its own done + note + 1 real card."""
    rx = re.compile(pattern)
    recs = [r for r in records if (r.get('t') or 0) > (t or 0) and (until is None or (r.get('t') or 0) <= until)]
    if not card or source != 'board':
        return sum(1 for r in recs if rx.search(count_record_text(source, r)))
    own, own_text = echo_key(records, card)
    relay = tuple(f'{i} done:' for i in own)
    n = 0
    for r in recs:
        if r.get('id') in own or str(r.get('text') or '').startswith(relay):
            continue
        txt = count_record_text(source, r)
        if rx.search(txt) and not (own_text and _is_echo(txt, rx, own_text)):
            n += 1
    return n


# ---------------------------------------------------------------- what a card waits on (R2667)
# One rule set for "what is this card waiting on, and is it met". The board's fold (pending_waits), the daemon's
# judgements (fire_rechecks, resolve_expired_waits; daemon/core gate_waits / deadline_waits) and
# the console (ui/views gate_progress, _waiting, wait_short, monitors) all go through card_waits / wait_gate.

def split_recheck(on):
    """R17724 (the user, R17627): the conditions of an `ab wait` -> (what the card still waits for, the merges: /
    count: ones: its recheck once it is delivered). Board's replay stores the two apart (`waiting.on`,
    `waiting.recheck`), for a wait written today and one already in the log alike, so whoever reads a wait sees only
    unfinished work. While both sat in one list each reader had to know the difference; plans.parked did not, and a
    plan waited for a count that starts only once the plan is live (R17235)."""
    on = list(on or ())
    return [x for x in on if not x.startswith(RECHECK_GATES)], [x for x in on if x.startswith(RECHECK_GATES)]


def live_parts(items, it):
    """What keeps `ab done` from closing card `it`: -> (ids of its live children, ids of the live follow-ups of a
    user's task posted without --parent, R1987)."""
    return ([c for c in it['children'] if items[c]['state'] in ('open', 'claimed')],
            [o['id'] for o in followups(items, it) if o['state'] in ('open', 'claimed') and not o.get('parent')])


class WaitFacts:
    """What a wait's judgement needs from outside the board file. Each part is optional; a gate whose fact is
    missing is judged from the stored state only (`resolved`).
    - merges_since(t, inst) -> merges counted (int) or (count, own branch still to land | None) (merges_after)
    - count_since(source, pattern, t, card) -> matching records not echoing the waiting `card`'s own result
      (R9295); may raise on a bad pattern (shown as `error`)
    - merge_status(it) -> where a restart wait's commit stands: merged | merging | queued | missing | None
    - default_deadline_s: policy wait_deadline_default (only for a wait with a merges: gate)
    - own_start(t, inst) -> (t a count: gate counts from, own branch still to land | None) (own_merge_start);
      None counts from the wait's own time"""

    def __init__(self, merges_since=None, count_since=None, merge_status=None, default_deadline_s=None,
                 own_start=None):
        self.merges_since, self.count_since = merges_since, count_since
        self.merge_status, self.default_deadline_s = merge_status, default_deadline_s
        self.own_start = own_start

    def merges(self, t, inst):
        if self.merges_since is None:
            return None
        r = self.merges_since(t, inst)
        return r if isinstance(r, tuple) else (r, None)


def dep_met(o, it, items, human=HUMAN):
    """R7525 = A: does the --after dependency `o` (an item, or None when missing) let its card start? Done, or a
    question to the user that was cancelled: cancelling a question means nobody waits for the answer any more.
    A cancelled task card still holds its card (cancelling a task often means what follows is not wanted
    either); `ab cancel` lists the cards it holds (waiting_on).
    R9554: a done card whose branch is not on the base yet (awaiting merge / merge failed) still holds it: the
    next card starts from master and would not see the change (R6307 merged the earlier branch in as its base).
    Merged, dropped, or nothing to merge lets it go, as for a children wait (R8973).
    R16253: merged into a plan's branch is not on base. A card of the same plan as the dependent card `it` starts
    from that branch, so it goes as soon as `o` is merged there (also while `o` waits on the restart that only the
    whole plan's landing can bring); any other card waits for the landing, also when only a card under `o` has
    changes in the plan (R16674: a plan card itself mostly has none; plans.holds_outside)."""
    if not o:
        return False
    if o.get('state') == 'done':
        return not awaiting_merge(o) and not holds_outside(items, o, it)
    if o.get('state') == 'cancelled':
        return o.get('to') in human
    pid = in_plan_branch(o)
    return bool(pid) and plan_of(items, it['id']) == pid and parked(items, o)


def dep_word(o, it, items):
    """R9554: how the dependency `o` (--after, after:, child:) of card `it` stands, for a pending entry or a progress
    line: its state, 'missing', 'awaiting merge' / 'merge failed' for a done card whose branch has not landed, or
    (R16674) the plan whose landing `it` waits for. Like MERGE_WORDS these are state words the program matches
    (ui/views_tasks.py looks for `live once plan`), so they stay here, not in the text file."""
    if not o:
        return 'missing'
    am = awaiting_merge(o)
    if am:
        return MERGE_WORDS[am]
    pid = holds_outside(items, o, it) if o['state'] == 'done' or in_plan_branch(o) else None
    if pid:
        return f'{"merged" if in_plan_branch(o) else "done"}, live once plan {pid} lands'     # not-prompt: a mark
    return o['state']


MERGE_HOLD_ALERT_S = 7200     # R9806: a card held this long by an awaiting-merge card is shown red


def merge_holds(items, it, now, alert_s=MERGE_HOLD_ALERT_S):
    """R9806 (R9754-1): the awaiting-merge (or merge-failed) cards holding `it` for at least `alert_s` ->
    [{'id', 'state': 'pending'|'failed', 'since'}]: its --after deps while it is open, the child:/after: refs of
    its wait while it waits. `since` = when the hold began (the later of the dep's done and `it` queuing / waiting)."""
    if it.get('state') == 'open':
        refs, t0 = list(it.get('after') or []), it.get('queued_t') or it.get('t') or 0
    elif it.get('state') == 'claimed' and it.get('waiting'):
        w = it['waiting']
        refs = [p.split(' ', 1)[0].partition(':')[2] for p in w.get('pending') or []
                if p.split(' ', 1)[0].partition(':')[0] in ('child', 'after')]
        t0 = w.get('t') or 0
    else:
        return []
    out = []
    for r in dict.fromkeys(refs):
        o = items.get(r)
        am = awaiting_merge(o) if o else None
        since = max(t0, (o or {}).get('closed_t') or 0)
        if am and now - since >= alert_s:
            out.append({'id': r, 'state': am, 'since': since})
    return out


def deps_done(it, items, human=HUMAN):
    """An open card posted with --after may start once every dependency is met (dep_met)."""
    return all(dep_met(items.get(d), it, items, human) for d in it.get('after') or [])


def unmet_deps(it, items, human=HUMAN):
    """The --after ids of `it` that still hold it (dep_met false), in order."""
    return [d for d in it.get('after') or [] if not dep_met(items.get(d), it, items, human)]


def waiting_on(items, dep_id, human=HUMAN):
    """R7525: the open cards still held by `dep_id` through --after (what `ab cancel` lists)."""
    return [i for i in sorted(items.values(), key=lambda i: i['seq'])
            if i['state'] == 'open' and dep_id in (i.get('after') or []) and not dep_met(items.get(dep_id), i, items, human)]


def wait_deadline_s(w, default_deadline_s=None):
    """R2885/R2353: how long a wait (or a recheck) may stay unmet: its own deadline_s, else the policy default but
    only when it has a `merges:` gate (user/restart/children never lapse without an explicit one), else None."""
    dl = w.get('deadline_s')
    if dl is None and default_deadline_s and any(o.startswith('merges:') for o in w.get('on') or []):
        dl = int(default_deadline_s)
    return dl


def wait_deadline_at(w, default_deadline_s=None):
    """-> when the wait expires (epoch), or None."""
    dl = wait_deadline_s(w, default_deadline_s)
    return None if dl is None else (w.get('t') or 0) + dl


MERGE_WORDS = {'pending': 'awaiting merge', 'failed': 'merge failed'}


def child_pending(items, parent, cid, label):
    """What item `cid` still holds of `parent`'s child:/children wait -> one pending entry, or None.
    Open/claimed/missing; done but its branch not on the base yet (R8973: awaiting merge or merge failed --
    R8191 counts a card finished only once merged; R8869 summed up R8894 while its branch was unmerged), or it
    only in the branch of a plan `parent` is not part of (R16674: holds_outside);
    or a user question answered but not acted on yet (R886). `label`: how the entry names the child."""
    o = items.get(cid)
    if o is None or o['state'] in ('open', 'claimed'):
        return f'{label} ({o["state"] if o else "missing"})'
    if awaiting_merge(o) or (o['state'] == 'done' and holds_outside(items, o, parent)):
        return f'{label} ({dep_word(o, parent, items)})'
    if unread_answer(o, parent, items):
        # ui/views_tasks.py and answers_not_acted_on look for these very words
        return f'user:{cid} (answered, not acted on)'    # not-prompt: a mark the program matches, as `child:<id> (open)`
    return None


def child_blocks(items, parent, cid):
    """Does item `cid` still hold `parent`'s child:/children wait? (child_pending)"""
    return child_pending(items, parent, cid, f'child:{cid}') is not None


def wait_gate(items, it, on, w, facts=None):
    """One condition `on` of the wait or recheck `w` on card `it` ->
    {on, kind, ref, resolved, met, pending, text, done, total, branch, error}:
    resolved = a stored resolve event met it; met = it is met now (live count where the facts allow);
    pending = the entries it puts in the fold's waiting.pending (stored state only, e.g. 'child:R12 (claimed)');
    text/done/total = the progress line and bar (English, R435; text None for `user`: only a person meets it);
    branch = the card's own branch a merges:/count: gate waits on before it counts (R2577), or a restart: gate
    before the restart can load it; merge = R13204: a restart: gate's merge step while its branch is not on
    master, {status: queued|merging|failed, fix: the repair card of a failed merge}, else None; error = a
    count: gate whose pattern could not be run."""
    facts = facts or WaitFacts()
    kind, _, ref = on.partition(':')
    resolved = on in (w.get('resolved') or {})
    g = {'on': on, 'kind': kind, 'ref': ref, 'resolved': resolved, 'met': resolved, 'pending': [],
         'text': None, 'done': 0, 'total': 1, 'branch': None, 'merge': None, 'error': None}
    if on == 'children':
        kids = it.get('children') or []
        for c in kids:
            p = child_pending(items, it, c, f'child:{c}')
            if p:
                g['pending'].append(p)
        met = sum(1 for c in kids if not child_blocks(items, it, c))
        text = TEXT('gate.children', met=met, total=len(kids))
        unacted = answers_not_acted_on(g['pending'])
        if unacted:   # R2988: say which answer holds it, not just 'waiting on children'
            text += TEXT('gate.children.unacted', questions=", ".join(unacted))
        g.update(met=not g['pending'], done=met, total=len(kids), text=text)
    elif kind in ('child', 'after'):
        o = items.get(ref)
        if kind == 'child':
            p = child_pending(items, it, ref, on)
            if p:
                g['pending'].append(p)
        # an after: gate is met by a cancelled card too; both kinds wait for the card's merge (R8973 child:, R9554
        # after:: the resumed card goes on from the base) and its plan's landing (R16674), a child: one also for an
        # answer to be acted on
        elif not (o and (o['state'] == 'cancelled' or o['state'] == 'done' and dep_met(o, it, items))):
            g['pending'].append(f'{on} ({dep_word(o, it, items)})')
        met = not g['pending']
        text = f'{kind} {ref} {"done" if met else dep_word(o, it, items)}'
        if answers_not_acted_on(g['pending']):   # R2988
            text = TEXT('gate.card.unacted', kind=kind, ref=ref)
        g.update(met=met, done=int(met), text=text)
    else:
        if not resolved:
            g['pending'].append(on)
        if kind == 'merges':
            need = int(ref)
            m = facts.merges(w.get('t'), w.get('instance'))
            if m is not None:
                have, branch = m
                g['met'] = resolved or have >= need
                g.update(total=need, branch=branch)
                if branch:      # R2577: the count starts once the card's own change is on base
                    g.update(done=0, text=TEXT('gate.merges.own-branch', need=need, branch=branch))
                else:
                    have = min(need, have)
                    g.update(done=have, text=TEXT('gate.merges', have=have, need=need))
            else:
                g.update(total=need, text=TEXT('gate.merges.uncounted', need=need))
        elif kind == 'count':      # R2323: code delivered, collecting acceptance data
            source, _, need = ref.partition(':')
            need = int(need)
            g['total'] = need
            t0, branch = facts.own_start(w.get('t'), w.get('instance')) if facts.own_start else (w.get('t'), None)
            if branch and facts.count_since is not None:    # R10675: like merges: (R2577), once the change is live
                g.update(branch=branch, text=TEXT('gate.count.own-branch', need=need, source=source, branch=branch))
            elif facts.count_since is not None:
                try:
                    have = facts.count_since(source, w.get('count_pattern'), t0, it.get('id'))
                except Exception as e:
                    g.update(error=repr(e)[:200], text=TEXT('gate.count.unreadable', source=source))
                else:
                    g['met'] = resolved or have >= need
                    have = min(need, have)
                    g.update(done=have, text=TEXT('gate.count', have=have, need=need, source=source))
            else:
                g['text'] = TEXT('gate.count.uncounted', need=need, source=source)
        elif kind == 'restart':
            # R13204: until its branch is on master the card waits on a merge step, not on the restart: say which
            # (queued / merging / failed and the repair card), and name the restart only as what follows
            m = facts.merge_status(it) if facts.merge_status else None
            rec = it.get('merge') or {}
            fix = rec.get('fix') if m == 'failed' else None
            then = TEXT('gate.restart.then', proc=ref)
            text = {'merged': TEXT('gate.restart.merged', proc=ref),
                    'merging': TEXT('gate.restart.merging', then=then), 'queued': TEXT('gate.restart.queued', then=then),
                    'in_plan': TEXT('gate.restart.in-plan', proc=ref),   # R16254
                    'failed': TEXT('gate.restart.failed', fix=fix, then=then),
                    }.get(m) or TEXT('gate.restart.other', proc=ref, state={
                        'missing': TEXT('gate.restart.missing'), None: TEXT('gate.restart.no-commit')}.get(m, str(m)))
            if m in ('queued', 'merging', 'failed'):
                g.update(branch=rec.get('branch'), merge={'status': m, 'fix': fix})
            g.update(done=1 if m == 'merged' else 0, text=text)
        elif kind == 'proc':       # R11199: met by the daemon once the pid is gone (Board.resolve_proc)
            g.update(done=int(resolved), text=TEXT('gate.proc', pid=ref, exited=resolved))
        else:                     # `user` (or an unknown form): only a person meets it
            g.update(total=0)
    return g


def card_waits(items, it, facts=None):
    """R2667: everything card `it` is waiting on, one dict per condition (wait_gate's fields) plus
    stage    'paused' (claimed, `ab wait`), 'recheck' (closed card's unfired recheck, R2388) or
             'not started' (open card whose --after dependency is not done);
    since    when the wait started (the card's post time for 'not started');
    deadline_at / on_expiry  when it gives up and what happens then ('release': back to open; 'recheck': a
             recheck card is posted; None: never).
    A card waiting on nothing -> []. A ready card nobody claimed and kept processes are not card conditions:
    the console derives those from the queue view and the process registry."""
    facts = facts or WaitFacts()
    if it['state'] == 'claimed' and it.get('waiting'):
        w, stage, expiry = it['waiting'], 'paused', 'release'
    elif it['state'] == 'done' and it.get('recheck') and not it['recheck'].get('fired'):
        w, stage, expiry = it['recheck'], 'recheck', 'recheck'
    elif it['state'] == 'open' and it.get('after') and not deps_done(it, items):
        out = []
        for dep in it['after']:
            o = items.get(dep)
            met = dep_met(o, it, items)
            out.append({'on': f'after:{dep}', 'kind': 'after', 'ref': dep, 'resolved': False, 'met': met,
                        'pending': [] if met else [f'after:{dep} ({dep_word(o, it, items)})'],
                        'text': f'{dep} {dep_word(o, it, items)}', 'done': int(met), 'total': 1,
                        'branch': None, 'error': None, 'stage': 'not started', 'since': it.get('t'),
                        'deadline_at': None, 'on_expiry': None})
        return out
    else:
        return []
    at = wait_deadline_at(w, facts.default_deadline_s)
    out = []
    for on in w['on']:
        g = wait_gate(items, it, on, w, facts)
        g.update(stage=stage, since=w.get('t'), deadline_at=at, on_expiry=expiry if at is not None else None)
        out.append(g)
    return out


def waits_for(on, own=None, merge=None):
    """R2541: one plain 'waits for …' phrase per condition, the same wording whether the card is paused
    (`ab wait`) or not started yet (posted with --after). The console's Monitors and dashboard.md (R2668) show it
    as their first column. R2575: `own` = the card's own branch a `merges:`/`count:` gate waits on before it counts.
    R13204: `merge` = a restart: gate's merge step (wait_gate 'merge'): until the branch is on master the phrase
    names that step; the restart only once merged."""
    kind, _, ref = on.partition(':')
    if kind == 'restart' and merge:
        br = TEXT('for.what', branch=own)
        if merge['status'] == 'failed':
            return (TEXT('for.repair', fix=merge["fix"], what=br) if merge.get('fix')
                    else TEXT('for.repair.nobody', what=br))
        return TEXT('for.merging', what=br) if merge['status'] == 'merging' else TEXT('for.merge', what=br)
    if kind == 'merges' and own:
        return TEXT('for.own-branch', branch=own) if ref == '1' else TEXT('for.own-branch.more', branch=own,
                                                                          more=int(ref) - 1)
    if on == 'children':
        return TEXT('for.children')
    if kind == 'child':
        return TEXT('for.child', ref=ref)
    if kind == 'after':
        return TEXT('for.after', ref=ref)
    if kind == 'merges':
        return TEXT('for.merges.one') if ref == '1' else TEXT('for.merges', n=ref)
    if kind == 'restart':
        return TEXT('for.restart', proc=ref)
    if kind == 'count':      # R10675: count: also waits for its own branch first
        return TEXT('for.count', branch=own)
    if kind == 'proc':
        return TEXT('for.proc', pid=ref)
    if on == 'keep':
        return TEXT('for.keep')
    return on


def pending_waits(items, it):
    """-> the waits of `it` not met yet, e.g. 'restart:daemon', 'child:R12 (claimed)' (stored state only)."""
    w = it['waiting']
    out = [p for on in w['on'] for p in wait_gate(items, it, on, w)['pending']]
    if not out and w.get('recheck'):      # delivered, but a card with live parts is not closed: it waits for them
        kids, more = live_parts(items, it)
        out = [f'child:{c} ({items[c]["state"]})' for c in kids] + [f'after:{o} ({items[o]["state"]})' for o in more]
    return out


def claim_questions(items, it):
    """The cards to the user (questions, refused steps handed over with --type unblock) posted during `it`'s current
    claim and asked for it (board_text.question_owner, an id only in the text counted like the daemon does, R5644)
    -- what a `user` wait waits on: core.user_waits releases the card once all are answered and read. R14066-1: none
    -> nothing would show, answer or release that wait, so `ab wait --on user` refuses it."""
    from .board_base import CLAIMABLE
    from .board_text import question_owner
    t0, iid = it.get('claim_t') or 0, it['id']

    def names(q):
        ids = set(q.get('refs') or []) | set(q.get('after') or []) | {q.get('parent')}
        return iid in ids or iid in ITEM_ID_RE.findall(f'{q.get("title") or ""}\n{q.get("body") or ""}')
    return [q for q in items.values()
            if q.get('to') in HUMAN and q.get('kind') in CLAIMABLE and q['id'] != iid
            and (q.get('t') or 0) >= t0 and names(q)
            and iid in question_owner(items, q, mentions=True, scan=False)]


def woken_by_answers(items, w):
    """R2988: the questions to the user, answered, named by the after:/child: gates of the met wait `w` —
    the answers a resumed instance is shown and acts on."""
    out = []
    for x in w.get('on') or []:
        kind, _, ref = x.partition(':')
        o = items.get(ref) if kind in ('after', 'child') else None
        if o is not None and o.get('to') in HUMAN and o['state'] in ('done', 'cancelled'):
            out.append(ref)
    return out


def answers_not_acted_on(pending):
    """R2988: the question ids a wait's pending list holds as 'answered, not acted on'."""
    return [p.split(' ', 1)[0].partition(':')[2] for p in pending or [] if p.endswith('(answered, not acted on)')]


def unread_answer(child, parent, items):
    """R886: `child` is a question to the user, answered (done / cancelled), whose answer the parent's workload
    has not taken yet (board_text.answer_taken, facts only: read by it, or the item it was handed to closed). The
    answer may call for work (an option pick), so the parent must not settle on it: it stays waiting until an
    instance acts on the answer (`ab done` the parent or the card holding the answer, or `ab read` the question)."""
    if not (child.get('to') in HUMAN and child['state'] in ('done', 'cancelled')):
        return False
    return not parent.get('by') or not answer_taken(items, child, parent['by'])


class _Already(Exception):
    """hand_over: the answer is already handed to that same taker (nothing to write)."""


def _mark_delivered(items, owned, snap, qid, to, via, e):
    """Fold helper (R3056): record on question `qid` that event `e` of another card handed its answer to `to`."""
    if qid not in items:
        return
    if qid in snap and qid not in owned:     # own a copy before writing (as fold does for its own events)
        items[qid] = dict(json.loads(json.dumps(snap[qid])), children=items[qid].get('children') or [])
        owned.add(qid)
    items[qid].update(delivered_to={'to': to, 'via': via, 't': e['t']}, updated=e['seq'])   # R21363: see Board._replay own


def check_undelivered(items, qids, to, retake=False):
    """R3056 CAS check (under the board lock): each answer in `qids` is not handed to anyone yet, or already to
    `to`. A user's answer goes to exactly one taker; every delivery route (daemon wakes / orphan_replies /
    user_waits, the board's settle of a resume wait) writes through this. `retake`: an earlier hand-over to an
    instance (not an item) may be replaced — that instance is gone without resuming the item (user_waits)."""
    for q in qids or ():
        cur = delivered_to(items.get(q))
        if cur and cur != to and not (retake and cur.startswith('instance:')):
            raise Conflict(TEXT('answer.handed', question=q, taker=cur))


def _holds_card(on):
    """R2388: a wait condition that means the card's own work is not finished (other items, or the user)."""
    return on in ('children', 'user') or on.startswith(('child:', 'after:', 'proc:'))


def _still_waiting(items, item_id, wait_t=None):
    """Check for a resume release: the item is still claimed and waiting (no one released / finished it).
    R13890: `wait_t` (the time of the wait the caller read) also requires it to be that same wait, not a
    newer one it was parked in after being resumed."""
    it = _get(items, item_id)
    if not (it['state'] == 'claimed' and it.get('waiting')):
        raise Conflict(TEXT('wait.over', card=item_id))
    if wait_t is not None and it['waiting'].get('t') != wait_t:
        raise Conflict(TEXT('wait.newer', card=item_id))


def user_has_read(child):
    """R412: the user has seen `child`'s result: they marked it read, or it was their own answer (a question to
    them they finished)."""
    return (any(r in HUMAN for r in child.get('readers') or [])
            or (child.get('to') in HUMAN and child['state'] in ('done', 'cancelled')))


def _children_only(w):
    """R412: the wait `w` was on child items only (its note is just the hand-off, the children hold the news)."""
    return bool(w['on']) and all(o == 'children' or o.startswith('child:') for o in w['on'])


def children_all_read(items, it, reader=None):
    """R412: `it` has children, all finished, and the user has read every one's result. R10192: `reader` =
    'member:<name>': that member has (their own mark, or a question to the user they cannot read for)."""
    kids = [items[c] for c in it.get('children') or [] if c in items]

    def seen(c):
        if reader is None:
            return user_has_read(c)
        return reader in (c.get('readers') or []) or c.get('to') in HUMAN
    return bool(kids) and all(c['state'] in ('done', 'cancelled') and seen(c) for c in kids)


def settled_result(it, items=None):
    """The result of an item the board settles: what was met, the children's results, then the wait note
    (which ends with its 'how to verify' line). R412: a child result the user has already read is folded to
    one line (id + title) instead of being pasted again; only unread ones are written out in full."""
    w = it['waiting']
    lines = [TEXT('settled.head', on=", ".join(w["on"]))]
    for r in it.get('child_results') or []:
        c = (items or {}).get(r.get('child'))
        if c is not None and user_has_read(c):
            lines.append(TEXT('settled.read', card=c["id"], title=c.get("title") or "").rstrip())
        else:
            lines.append(r['text'])
    lines.append(w['note'])
    return '\n'.join(x for x in lines if x)
