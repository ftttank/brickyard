"""Reconcile: diff spec vs status vs board -> proposals. Deterministic, zero tokens.

It never starts or stops anything. It writes three things:
  _board/proposals.json   current proposals with stable ids and the user's decisions
  dashboard.md            the view
and reads the append-only `_board/decisions.jsonl` that `approve` / `reject` write.

Proposal kinds (in display order):
  start    a non-human workload has no live instance but the spec wants one, or it has ready work
  scale    live < desired, or ready independent backlog > live instances, while under Max (+1 per proposal)
  pause    an AI workload is idle past idle_after with no backlog and no claims; the spec says
           paused but instances are live; or the family is over the instance cap (lowest priority first)
  unowned  an open item nobody can claim (its workload is not in the spec), or one an idle daemon instance of
           its workload, holding nothing, has left unclaimed for unclaimed_after (R465: merely queued is not this)
  unblock  an item's `after` deps are all done but nobody has claimed it for unblock_after (notify, R13913)
  stale    a claim whose lease ran out, or whose holder's status is stale / ending
  unread   a decision some addressed workloads haven't marked read after unread_after

(The `codify` proposal, and the `codify-review` card that replaced it in R2299, are gone (R2937): a family's need
to script a recurring step is a Reflect candidate for a family-scoped Just-in-time skill. The per-type count of
AI-handled items that fed it (`ai_by_type`, the console's "AI-handled by type" line) is gone too, R3026.)

Stable ids: a proposal's id is `<kind>:<subject>`. It keeps that id (and the user's
decision) while the condition holds on consecutive runs. When the condition clears
the proposal moves to `cleared`; if it comes back later it is a new proposal with id
`<kind>:<subject>#<generation>`, so an old approval never carries over to a new situation.
"""
import json
import os
import threading
import time

from ..board import BROADCAST, CLAIMABLE, atomic_write, deps_done as _deps_done
from ..board_base import runner_of
from ..boardclient import open_board
from ..lock import FileLock
from ..prompttext import texts
from .common import (ControlError, UsageError, dur, fmt_age, iso, now as _now, one_line, paths, read_json,
                     read_jsonl, write_json)
from .spec import load_spec
from .status import classify_all, read_statuses

TEXT = texts(__file__)
DEFAULT_POLICY = {
    'stale_after': 1800.0,      # status older than this: instance presumed gone
    'idle_after': 7200.0,       # idle this long with no backlog: propose pause
    'unblock_after': 1800.0,
    'unclaimed_after': 900.0,   # an idle daemon instance left a ready item unclaimed this long: flag it (unowned)
    'unread_after': 86400.0,    # decision unread this long: flag it
    # R2937: codify_after / plan_codify / codify_cooldown are gone with the codify review; load_policy skips them.
    'max_total': None,          # cap on live AI instances across the family (None = no cap)
    'cleared_keep': 100,        # cleared proposals kept for reference
    'scale_by_backlog': 0,      # 1: a long-lived ai workload follows its queue, 0..Max (R345): start one instance per
                                # ready item that no idle live instance can take; Desired only gates running/paused
    'plan_state': 1,            # 1: replace a leftover board-state block in task_plan.md with a pointer (R1129); 0: never touch it
    'plan_log': 0,              # 1: each newly done item gets a line in progress.md's day block (R727, planupkeep.py).
                                # Default 0 (R2312): the board is the one human-readable history (ab list --state done,
                                # kept 600 + _board/archive), so the progress.md board-log copy is redundant churn;
                                # set 1 to keep a grep-able plain-text done stream in progress.md as well.
    'plan_budget': 1,           # 1: check plan-file sizes each write: archive / plan-trim request (R727); 0: never
    'plan_budget_kb': 30,       # budget per plan file (progress.md, task_plan.md, findings.md)
    'plan_archive_cmd': None,   # argv (list, or a string split on spaces) run on the family dir when progress.md or
                                # task_plan.md is over budget; None = no archiving (the daemon passes its runtime's default)
    'plan_archive_retry': 21600.0,   # after a failed / ineffective archive run, wait this long before the next
    'plan_trim_cooldown': 86400.0,   # no new plan-trim request this soon after the last one closed
    # R2553: plan_wiki / plan_wiki_after / plan_wiki_guide (the R1010 auto wiki refresh) are gone; load_policy
    # skips them when an old policy.json still has them.
    'plan_knowledge_stale': 1,  # 1: mark knowledge/ entries stale when their anchor code moved / expired (R2155); 0: never
    'plan_knowledge_every': 300.0,        # seconds between two staleness checks (git log per entry, cached)
    'knowledge_review_cooldown': 21600.0, # no new knowledge-review request this soon after the last one closed
    # R13568: knowledge_condense / _cooldown / _per_day (the R6643 condense cards) are gone with the cards, and
    # R13382 dropped knowledge_stale_delete (7-day auto delete): one keep / rewrite / delete review (knowstale.py) is
    # the only way knowledge shrinks; load_policy skips old keys.
}
_DURATIONS = ('stale_after', 'idle_after', 'unblock_after', 'unread_after', 'unclaimed_after', 'plan_archive_retry',
              'plan_trim_cooldown', 'plan_knowledge_every', 'knowledge_review_cooldown')
_RAW = ('plan_archive_cmd',)
KIND_ORDER = ('start', 'scale', 'pause', 'unowned', 'unblock', 'stale', 'unread')
HUMAN_ADDRESSES = ('user', 'human')


# ---------------------------------------------------------------- policy
def load_policy(family_dir, overrides=None):
    pol = dict(DEFAULT_POLICY)
    raw = read_json(paths(family_dir)['policy'], {})
    for src in (raw if isinstance(raw, dict) else {}, overrides or {}):
        for k, v in src.items():
            if k not in DEFAULT_POLICY or v is None:
                continue
            if k in _RAW:
                pol[k] = v
            elif k in _DURATIONS:
                pol[k] = dur(v)
            else:
                try:
                    pol[k] = int(v)
                except (TypeError, ValueError):
                    raise UsageError(f'policy {k} must be an integer, got {v!r}') from None
    return pol


# ---------------------------------------------------------------- analysis
def analyze(family_dir, now, policy, board=None):
    """Read every source once and derive the per-workload / queue view. Pure.
    R14993: `board` = where the cards come from instead of the family's _board folder: an object with load(now) ->
    (events, items) (the console's mirror of the board service, ui/boardconn.Mirror)."""
    p = paths(family_dir)
    spec = load_spec(family_dir)
    if board is not None:
        events, items = board.load(now)
    else:
        # R14986: through the board service; one call, the events this process already holds are not sent again
        events, items = open_board(p['board'], clock=lambda: now).scan(now)
    # R3596: items a hand-off released for the daemon's own successor are not backlog (no scale start for them)
    from ..handoff import reserved_items
    rt = read_json(os.path.join(os.path.abspath(family_dir), '_runtime', 'instances.json'), {}) or {}
    # R16145: the daemon's instances are live by their registry record and process, not their report time
    statuses = classify_all(read_statuses(family_dir), now, policy['stale_after'], rt.get('instances'))
    reserved = reserved_items(items, rt.get('instances') or {}, now)

    spec_by = {w['name']: w for w in spec['workloads']}
    executor = {n: w['executor'] for n, w in spec_by.items()}
    human = {n for n, e in executor.items() if e == 'human'} | set(HUMAN_ADDRESSES)

    # which workload an instance belongs to: status files, then claims
    inst_wl = {s['instance']: s['workload'] for s in statuses}
    done_t = {}
    activity = {}
    for e in events:
        if e['op'] == 'claim' and e.get('instance'):
            inst_wl.setdefault(e['instance'], e.get('by'))
    for e in events:
        who = e.get('from') if e['op'] == 'post' else (e.get('by') or inst_wl.get(e.get('instance')))
        if who:
            activity[who] = max(activity.get(who, 0), e['t'])
        if e['op'] == 'done':
            done_t[e['id']] = e['t']

    names = [w['name'] for w in spec['workloads']]
    # only instances that still report name a workload (R715): stale status files of dead instances under
    # an old (renamed) workload name are history, like the cancelled items below
    extra = set(s['workload'] for s in statuses if not s['stale'])
    # only live work names a workload (R2024): cancelled/done items to an old name (multisession-arch R20…) are history
    extra |= {i['to'] for i in items.values() if i['kind'] in CLAIMABLE and i['state'] in ('open', 'claimed')
              and i['to'] not in (BROADCAST,) + HUMAN_ADDRESSES}
    names += sorted(extra - set(names))

    wls = []
    for n in names:
        sw = spec_by.get(n)
        insts = [s for s in statuses if s['workload'] == n]
        live = [s for s in insts if s['live']]
        mine = [i for i in items.values() if i['kind'] in CLAIMABLE and i['to'] == n]
        # R9168: a member's card (assignee) is their runner's, not this machine's: it neither asks for an instance
        # here (ready / waiting) nor keeps one alive (claimed); listed apart as 'members'
        # R16744: one this machine works for a member counts as its own
        members = sorted((i for i in mine if runner_of(i) and (i['state'] == 'open' or i.get('member'))),
                         key=lambda i: i['seq'])
        mine = [i for i in mine if not (runner_of(i) and (i['state'] == 'open' or i.get('member')))]
        ready = sorted((i for i in mine if i['state'] == 'open' and _deps_done(i, items) and i['id'] not in reserved),
                       key=lambda i: i['seq'])
        waiting = sorted((i for i in mine if i['state'] == 'open' and not _deps_done(i, items)), key=lambda i: i['seq'])
        claimed = sorted((i for i in mine if i['state'] == 'claimed'), key=lambda i: i['seq'])
        last = max([s['t'] for s in insts] + [activity.get(n, 0)] + [0]) or None
        ctx = [s['context_pct'] for s in live if s.get('context_pct') is not None]
        wls.append({
            'name': n, 'in_spec': sw is not None,
            'kind': sw['kind'] if sw else None, 'executor': sw['executor'] if sw else None,
            'desired': sw['desired'] if sw else None, 'desired_raw': sw['desired_raw'] if sw else None,
            'max': sw['max'] if sw else None, 'priority': sw['priority'] if sw else 10 ** 6,
            'instances': insts, 'live': live,
            'ending': [s for s in insts if not s['stale'] and s['state'] == 'ending'],
            'stale': [s for s in insts if s['stale']],
            'ready': ready, 'waiting': waiting, 'claimed': claimed, 'members': members,
            'reserved': sorted(i['id'] for i in mine if i['id'] in reserved),
            'context_pct': max(ctx) if ctx else None, 'last_activity': last,
            'seen_instances': len({s['instance'] for s in insts}
                                  | {e.get('instance') for e in events if e['op'] == 'claim' and e.get('by') == n} - {None}),
        })

    return {
        'family': p['name'], 'paths': p, 'now': now, 'policy': policy, 'spec': spec,
        'events': events, 'items': items, 'statuses': statuses,
        'workloads': wls, 'executor': executor, 'human': human, 'done_t': done_t,
        'held': [], '_instances_json': rt,     # taken out again by _runtime_view
    }


# ---------------------------------------------------------------- proposals
def _p(kind, subject, summary, reason, action, workload=None, detail=None):
    key = f'{kind}:{"".join(c if c.isalnum() or c in "-_.:" else "_" for c in str(subject))}'
    return {'key': key, 'kind': kind, 'subject': subject, 'workload': workload, 'summary': summary,
            'reason': reason, 'action': action, 'detail': detail or {}}


def candidates(view):
    now, pol = view['now'], view['policy']
    fam = view['family']
    items = view['items']
    out = {}

    def add(p):
        if p['key'] in out:   # same subject from two rules: one proposal, both reasons
            out[p['key']]['reason'] += '; ' + p['reason']
        else:
            out[p['key']] = p

    ai_live = sum(len(w['live']) for w in view['workloads'] if (w['executor'] or 'ai') == 'ai')
    cap = pol['max_total']
    budget = None if cap is None else cap - ai_live

    def admit(w, n):
        """Charge n new AI instances against the cap. False = held back (shown on the dashboard)."""
        nonlocal budget
        if w['executor'] != 'ai' or budget is None:
            return True
        if budget < n:
            view['held'].append(TEXT('held-back', name=w["name"], n=n, cap=cap))
            return False
        budget -= n
        return True

    def by_backlog(w):
        return bool(pol.get('scale_by_backlog')) and w.get('kind') == 'long' and w['executor'] == 'ai'             and w['desired'] > 0

    for w in view['workloads']:
        if not w['in_spec'] or w['executor'] == 'human':
            continue
        n_live, ready = len(w['live']), w['ready']
        name = w['name']
        nxt = f'{fam}/{name}#{w["seen_instances"] + 1}'
        if by_backlog(w):   # R345: instances follow the queue; one instance takes one item, then ends
            live_ids = {s['instance'] for s in w['live']}
            holders = {i.get('instance') for i in w['claimed']} & live_ids
            busy = len(holders)
            # R2955: an instance that already claimed an item and holds none now (its item done / waiting /
            # cancelled, its turn still finishing) ends at turn end and never takes another (one task per
            # instance, fixed since R5253): it is not an idle instance for the queue. Counting it as one left a
            # ready item without a start until that turn ended (up to minutes), with no `not_started` reason.
            claimed_once = {e.get('instance') for e in view['events'] if e['op'] == 'claim'}
            spent = len((live_ids - holders) & claimed_once)
            free = n_live - busy - spent
            target = min(w['max'], busy + spent + len(ready))
            if len(ready) > free and target > n_live:
                if n_live == 0:
                    if admit(w, target):
                        add(_p('start', name, TEXT('start.summary', n=target, name=name, executor=w["executor"]),
                               TEXT('start.by-backlog', ready=len(ready), max=w["max"]),
                               TEXT('start.action', name=name, next=nxt), name,
                               {'count': target, 'ready': len(ready)}))
                elif admit(w, target - n_live):
                    add(_p('scale', f'{name}:{target}',
                           TEXT('scale.summary', name=name, live=n_live, target=target, max=w["max"]),
                           TEXT('scale.by-backlog', ready=len(ready), free=free, busy=busy),
                           TEXT('scale.action-more', n=target - n_live, name=name, next=nxt), name,
                           {'from': n_live, 'to': target, 'ready': len(ready)}))
        elif n_live == 0 and (w['desired'] > 0 or ready):
            n = max(w['desired'], 1)
            why = (TEXT('start.spec-wants', desired=w["desired_raw"]) if w['desired'] > 0
                   else TEXT('start.spec-paused', ready=len(ready)))
            if ready and w['desired'] > 0:
                why += TEXT('start.also-ready', ready=len(ready))
            if admit(w, n):
                add(_p('start', name, TEXT('start.summary', n=n, name=name, executor=w["executor"]), why,
                       TEXT('start.action', name=name, next=nxt), name, {'count': n, 'ready': len(ready)}))
        elif n_live > 0 and n_live < w['max'] and (n_live < w['desired'] or len(ready) > n_live):
            why = (TEXT('scale.spec-wants', desired=w["desired"], live=n_live) if n_live < w['desired']
                   else TEXT('scale.ready', ready=len(ready), live=n_live))
            if admit(w, 1):
                add(_p('scale', f'{name}:{n_live + 1}',
                       TEXT('scale.summary', name=name, live=n_live, target=n_live + 1, max=w["max"]),
                       why, TEXT('scale.action', name=name, next=nxt), name,
                       {'from': n_live, 'to': n_live + 1, 'ready': len(ready)}))
        if n_live and w['desired'] == 0 and not w['claimed'] and not ready:
            add(_p('pause', name, TEXT('pause.summary', name=name), TEXT('pause.spec', live=n_live),
                   TEXT('pause.spec-action', name=name), name, {'live': n_live}))
        elif (n_live and w['executor'] == 'ai' and not ready and not w['claimed']
              and all(s['state'] == 'idle' and now - s['state_since'] >= pol['idle_after'] for s in w['live'])):
            idle = min(now - s['state_since'] for s in w['live'])
            add(_p('pause', name, TEXT('pause.summary', name=name), TEXT('pause.idle', age=fmt_age(idle)),
                   TEXT('pause.idle-action', name=name, desired=w['desired'] > 0), name, {'live': n_live}))

    if cap is not None and ai_live > cap:
        excess = ai_live - cap
        for w in sorted(view['workloads'], key=lambda w: -w['priority']):
            if excess <= 0:
                break
            if (w['executor'] or 'ai') != 'ai' or not w['live']:
                continue
            excess -= len(w['live'])
            add(_p('pause', w['name'], TEXT('pause.summary', name=w["name"]),
                   TEXT('pause.cap', live=ai_live, cap=cap),
                   TEXT('pause.cap-action', name=w["name"]), w['name'], {'live': len(w['live'])}))

    live_by_wl = {w['name']: len(w['live']) for w in view['workloads']}
    st_by_inst = {s['instance']: s for s in view['statuses']}
    holding = {i.get('instance') for i in items.values() if i['state'] == 'claimed'}
    idle_free = {}   # workload -> its idle daemon-run instances that hold no claim (R465)
    for s in view['statuses']:
        if s['live'] and s['state'] == 'idle' and s['instance'] not in holding \
                and str(s.get('note') or '').startswith('daemon:'):
            idle_free.setdefault(s['workload'], []).append(s)
    for it in sorted(items.values(), key=lambda i: i['seq']):
        if it['kind'] in CLAIMABLE and it['state'] == 'open' and it.get('after') and not it.get('expired_from') \
                and it['to'] not in view['human'] and _deps_done(it, items, view['human']):
            ready_t = max(view['done_t'].get(d) or (view['items'].get(d) or {}).get('closed_t') or it['t']
                          for d in it['after'])
            if now - ready_t >= pol['unblock_after']:
                who = it['to']
                # R13913: one card per instance: no live instance is pointed at it, a fresh one takes it
                hint = TEXT('unblock.action', who=who)
                add(_p('unblock', it['id'], TEXT('unblock.summary', id=it["id"], who=who, after=",".join(it["after"]),
                                                 title=one_line(it["title"], 50)),
                       TEXT('unblock.reason', age=fmt_age(now - ready_t)), hint, who))
        if it['kind'] in CLAIMABLE and it['state'] == 'open' and not it.get('expired_from')                 and it['to'] not in view['human'] and it['to'] != '*' and _deps_done(it, items):
            spec_names = {w['name'] for w in view['workloads'] if w.get('in_spec')}
            age = now - it['t']
            if it['to'] not in spec_names:      # nobody in this family can ever claim it
                add(_p('unowned', it['id'],
                       TEXT('unowned.summary', id=it["id"], to=it["to"], title=one_line(it["title"], 50)),
                       TEXT('unowned.reason', to=it["to"]), TEXT('unowned.action', to=it["to"]), it['to']))
            elif not it.get('after'):   # an item with `after` deps is `unblock`'s
                # R465: unclaimed is normally just queued (items ahead of it, a cap full, plan usage, the daemon
                # down); the console shows that on the item itself. Only an idle daemon instance of the
                # workload that holds nothing and still has not claimed it after unclaimed_after is abnormal.
                who = it['to']
                ready_t = it['t']
                for s in idle_free.get(who, []):
                    stuck = now - max(ready_t, s['state_since'])
                    if stuck >= pol['unclaimed_after']:
                        add(_p('unowned', it['id'], TEXT('unclaimed.summary', id=it["id"], who=who,
                                                         instance=s["instance"], title=one_line(it["title"], 50)),
                               TEXT('unclaimed.reason', instance=s["instance"]), TEXT('unclaimed.action'), who,
                               {'instance': s['instance'], 'since': max(ready_t, s['state_since'])}))
                        break
        if it['kind'] in CLAIMABLE and it['state'] == 'open' and it.get('expired_from'):
            add(_p('stale', it['id'], TEXT('expired.summary', id=it["id"], holder=it["expired_from"],
                                           title=one_line(it["title"], 50)),
                   TEXT('expired.reason'), TEXT('expired.action', to=it["to"]), it['to']))
        elif it['state'] == 'claimed':
            st = st_by_inst.get(it['instance'])
            if st and (st['stale'] or st['state'] == 'ending'):
                why = (TEXT('stale.process-gone', instance=it["instance"]) if st['stale'] and st.get('registry')
                       else TEXT('stale.silent', instance=it["instance"], age=fmt_age(st["age"])) if st['stale']
                       else TEXT('stale.ending', instance=it["instance"]))
                add(_p('stale', it['id'], TEXT('stale.summary', id=it["id"], by=it["by"], instance=it["instance"],
                                               title=one_line(it["title"], 50)), why,
                       TEXT('stale.action', id=it["id"]), it['by']))

    known = [w['name'] for w in view['workloads'] if w['name'] not in view['human']]
    for it in sorted(items.values(), key=lambda i: i['seq']):
        if it['kind'] != 'decision' or it['state'] == 'cancelled' or now - it['t'] < pol['unread_after']:
            continue
        expected = [n for n in known if n != it.get('from')] if it['to'] == BROADCAST else [it['to']]
        missing = sorted(set(expected) - set(it['readers']) - view['human'])
        if missing:
            add(_p('unread', it['id'], TEXT('unread.summary', id=it["id"], missing=", ".join(missing),
                                            title=one_line(it["title"], 50)),
                   TEXT('unread.reason', age=fmt_age(now - it["t"])), TEXT('unread.action', id=it['id']),
                   None, {'missing': missing}))

    return sorted(out.values(), key=lambda p: (KIND_ORDER.index(p['kind']), p['key']))


# ---------------------------------------------------------------- persistence
_DECISIONS = {}   # R15797: normcase(decisions.jsonl) -> ((st_ino, size, mtime_ns), {id: latest decision event})


def read_decisions(family_dir):
    """id -> latest decision event (later entries win). R15797: parsed again only when the file changed (its
    st_ino, size and mtime: the board service's state build read it twice per build); each caller gets its own
    copies."""
    f = paths(family_dir)['decisions']
    try:
        st = os.stat(f)
        sig = (st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        sig = None
    key = os.path.normcase(os.path.abspath(f))
    hit = _DECISIONS.get(key)
    if sig is None or not hit or hit[0] != sig:
        out = {}
        for e in read_jsonl(f):
            if e.get('id'):
                out[e['id']] = e
        hit = _DECISIONS[key] = (sig, out)
    return {k: dict(v) for k, v in hit[1].items()}


def merge(prev, cands, decisions, now, keep):
    prev = prev if isinstance(prev, dict) else {}
    active = {p['key']: p for p in prev.get('proposals', [])}
    gens = dict(prev.get('gens', {}))
    cleared = list(prev.get('cleared', []))
    out = []
    for c in cands:
        old = active.get(c['key'])
        if old:
            pid, first = old['id'], old['first_t']
        else:
            g = gens.get(c['key'], 0) + 1
            gens[c['key']] = g
            pid, first = (c['key'] if g == 1 else f'{c["key"]}#{g}'), now
        p = dict(c, id=pid, first_t=first, state='open', decided_t=None, decided_by=None, decision_note=None)
        d = decisions.get(pid)
        if d:
            p.update(state='approved' if d['decision'] == 'approve' else 'rejected', decided_t=d['t'],
                     decided_by=d.get('by'), decision_note=d.get('note'))
        out.append(p)
    keys = {c['key'] for c in cands}
    for k in sorted(active):
        if k not in keys:
            cleared.append(dict(active[k], cleared_t=now))
    return out, cleared[-keep:] if keep else [], gens


def _lock(p):
    os.makedirs(p['board'], exist_ok=True)
    return FileLock(p['lock'])


def _runtime_view(family_dir, view):
    rt = view.pop('_instances_json', None)   # R15779: analyze's read of it (MBs of JSON), not read a second time
    if rt is None:
        rt = read_json(os.path.join(os.path.abspath(family_dir), '_runtime', 'instances.json'), {}) or {}
    view['actuated'], view['daemon_held'] = rt.get('actuated') or {}, rt.get('held') or {}   # R470
    view['not_started'] = rt.get('not_started') or {}     # R2668: the daemon's own "why no session" per workload
    return view


def local_view(family_dir, now, policy, board):
    """R14993: the console's view of this machine's instances: analyze() on the cards of `board` (the board
    service's mirror) plus the daemon's _runtime records; no proposals (they are read from the board folder, and
    what shows them -- Tasks, Alerts -- is the board service's view now)."""
    return _runtime_view(family_dir, analyze(family_dir, now, policy, board=board))


def _run(family_dir, now, policy, write, background=False, chores=True, render=True):
    p = paths(family_dir)
    view = analyze(family_dir, now, policy)
    cands = candidates(view)
    prev = read_json(p['proposals'], {})
    props, cleared, gens = merge(prev, cands, read_decisions(family_dir), now, policy['cleared_keep'])
    doc = {'family': p['name'], 'generated_t': now, 'generated': iso(now), 'policy': policy,
           'proposals': props, 'cleared': cleared, 'gens': gens}
    _runtime_view(family_dir, view)
    if not write:
        return doc, view, _render(doc, view) if render else None
    if not background:
        write_json(p['proposals'], doc)
        md = _render(doc, view)
        atomic_write(p['dashboard'], md)
        _upkeep(p, view, policy, now)
        return doc, view, md
    # R10660: the daemon. The proposals (its start / scale read them) and the live-instance view stay here; the
    # file is written only when a proposal changed. The dashboard and the plan upkeep (knowledge check: git log
    # per entry, 5-30 s) go to one background worker per family, so dispatch never waits for them.
    if {k: prev.get(k) for k in ('proposals', 'cleared', 'gens')} != {k: doc[k] for k in ('proposals', 'cleared', 'gens')}:
        write_json(p['proposals'], doc)
    if chores:      # R15621: the daemon's proposer thread writes the proposals only; its tick still submits these
        _submit(p, doc, dict(view), policy, now)
    return doc, view, None


def _render(doc, view):
    from .dashboard import render
    return render(doc, view)


def _upkeep(p, view, policy, now):
    """The plan chores of one reconcile write, under their own lock (the daemon's background worker and an
    `ab reconcile` / console one must not run them at once; R10660)."""
    if policy.get('plan_state', 1):     # R1129: the block moved to dashboard.md; strip a leftover one
        from .planstate import strip_plan
        view['plan_state'] = strip_plan(p['plan'])
    if any(policy.get(k, 1) for k in ('plan_log', 'plan_budget', 'plan_knowledge_stale')):   # R727/R2155
        from .planupkeep import upkeep
        with FileLock(os.path.join(p['board'], 'upkeep.lock'), timeout=120.0):
            t, secs = time.monotonic(), {}
            view['plan_upkeep'] = upkeep(p, view, policy, now, secs=secs)
            secs['upkeep'] = time.monotonic() - t - secs.get('knowledge', 0.0)
            view['upkeep_secs'] = secs     # R3501: the daemon splits these out of its 'reconcile' phase


# ---------------------------------------------------------------- background (R10660)
DASHBOARD_REFRESH = 300.0   # re-render an unchanged board this often anyway: the dashboard shows ages
_BG = {}                    # family dir -> {'job', 'thread', 'fp', 'fp_t', 'last'}
_BG_LOCK = threading.Lock()
INLINE = False              # True (the test suite, conftest): the background job runs inside reconcile, in order


def _dash_fp(doc, view):
    """What the dashboard shows that is not just an age: board events, proposals, instance states, daemon notes."""
    ev = view['events']
    key = [len(ev), ev[-1].get('seq') if ev else None, ev[-1].get('t') if ev else None,
           [(x['id'], x['state']) for x in doc['proposals']], len(doc['cleared']),
           sorted((s['instance'], s['state'], s['live'], s['stale']) for s in view['statuses']),
           view.get('actuated'), view.get('daemon_held'), view.get('not_started'), view.get('held')]
    return json.dumps(key, sort_keys=True, default=str)


def _background_job(p, doc, view, policy, now, slot):
    t = time.monotonic()
    fp = _dash_fp(doc, view)
    if fp != slot.get('fp') or now - slot.get('fp_t', 0) >= DASHBOARD_REFRESH:
        atomic_write(p['dashboard'], _render(doc, view))
        slot['fp'], slot['fp_t'] = fp, now
    _upkeep(p, view, policy, now)
    slot['last'] = {'t': now, 'secs': round(time.monotonic() - t, 2), 'upkeep': view.get('plan_upkeep'),
                    'upkeep_secs': view.get('upkeep_secs')}


def _worker(fam):
    slot = _BG[fam]
    while True:
        with _BG_LOCK:
            job = slot.pop('job', None)
            if job is None:
                slot['thread'] = None
                return
        try:
            _background_job(*job, slot)
        except Exception as e:    # never kills the worker; the next reconcile submits again
            slot['last'] = {'t': job[4], 'error': repr(e)[:300]}
            try:
                from .planupkeep import _log
                _log(job[0]['family'], job[4], f'background reconcile job failed: {e!r}'[:400])
            except Exception:
                pass
            if INLINE:
                with _BG_LOCK:
                    slot['thread'] = None
                raise


def _submit(p, doc, view, policy, now):
    """Queue the dashboard + upkeep of this reconcile; a job still waiting is replaced (the newest view wins), one
    running finishes first. Not a daemon thread: a process exiting lets the chores (git commits) finish."""
    fam = os.path.normcase(p['family'])
    with _BG_LOCK:
        slot = _BG.setdefault(fam, {})
        slot['job'] = (p, doc, view, policy, now)
        start = slot.get('thread') is None
        if start:
            slot['thread'] = True if INLINE else threading.Thread(target=_worker, args=(fam,), name='reconcile-upkeep')
    if start and INLINE:    # tests: the same job, run before reconcile returns (no thread outliving a temp dir)
        _worker(fam)
    elif start:
        slot['thread'].start()


def reconcile(family_dir, now=None, policy=None, write=True, background=False, chores=True, render=True):
    """-> (proposals doc, analysis view, dashboard markdown). Writes proposals.json and dashboard.md.
    background (R10660, the daemon): proposals.json only when a proposal changed, the dashboard and plan upkeep in a
    background thread (see _submit); the markdown returned is None. `chores=False` (R15621, with background: the
    daemon's proposer thread): no dashboard / plan upkeep submitted, the proposals only. `render=False` (R15797,
    with write=False: the board service's Snapshot, which does not show it): the markdown is not made (None)."""
    now = _now() if now is None else float(now)
    policy = policy or load_policy(family_dir)
    if not write:
        return _run(family_dir, now, policy, False, render=render)
    with _lock(paths(family_dir)):
        return _run(family_dir, now, policy, True, background, chores)


def decide(family_dir, proposal_id, decision, by='user', note=None, now=None, policy=None, refresh=True):
    """Record approve/reject for an open proposal (append-only), then refresh the view."""
    if decision not in ('approve', 'reject'):
        raise UsageError('decision is approve or reject')
    now = _now() if now is None else float(now)
    p = paths(family_dir)
    policy = policy or load_policy(family_dir)
    with _lock(p):
        doc = read_json(p['proposals'], {}) or {}
        active = {x['id']: x for x in doc.get('proposals', [])}
        if proposal_id not in active:
            gone = [x for x in doc.get('cleared', []) if x['id'] == proposal_id]
            if gone:
                raise ControlError(f'{proposal_id} is no longer active (its condition cleared at '
                                   f'{iso(gone[-1]["cleared_t"])}); run reconcile for current proposals')
            raise ControlError(f'no proposal {proposal_id}; run reconcile, then `proposals` to list ids')
        prop = active[proposal_id]
        log = read_jsonl(p['decisions'])
        ev = {'seq': (log[-1].get('seq', len(log)) + 1) if log else 1, 't': now, 'ts': iso(now),
              'id': proposal_id, 'decision': decision, 'by': by, 'note': note,
              'proposal': {k: prop.get(k) for k in ('kind', 'subject', 'workload', 'summary', 'reason', 'action')}}
        with open(p['decisions'], 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + '\n')
            fh.flush()
            os.fsync(fh.fileno())
        if refresh:
            _run(family_dir, now, policy, True)
    return ev
