"""Console read side, part of ui.views (R3058): the Alerts list (top of Sessions & processes; R9064: it was the
"waiting on you" column) and the power state."""
from ..board_base import has_read
from ..control.reconcile import read_decisions
from ..daemon.policy import CLASS_OF_KIND
from .views_snapshot import USER, _clip, daemon_down, terminated
from .views_tasks import _question, eta_alerts
from .views_sessions import alerts


# ---------------------------------------------------------------- waiting on you
def waiting(snap):
    out = []
    held = dict(snap.reg.data.get('held') or {})
    saved_props = snap.saved.get('proposals', [])
    open_saved = {p['id'] for p in saved_props if p['state'] == 'open'}
    for k in [k for k in held if CLASS_OF_KIND.get(k.split(':', 1)[0]) == 'notify']:
        held.pop(k)   # held by a daemon from before R465: nothing to approve
    decisions = read_decisions(snap.fdir)
    down = daemon_down(snap)
    for p in saved_props:
        if p['state'] != 'open':
            continue
        if CLASS_OF_KIND.get(p['kind']) == 'notify':
            # R465: nothing to approve. Merely queued shows on the item (queue line); only an abnormal
            # unowned (nobody can claim it, or an idle instance is not claiming) is an alert here.
            if p['kind'] == 'unowned':
                out.append({'type': 'alert', 'level': 'warn', 'id': p['id'], 'title': p['summary'],
                            'reason': f'{p["reason"]}; {p["action"]}', 't': p['first_t']})
            continue
        h = held.pop(p['id'], None)
        d = decisions.get(p['id'])
        if d and d.get('t', 0) >= (p.get('first_t') or 0):
            continue   # decided (by policy or you); proposals.json says open until the tick's closing reconcile
        if not h and not down:
            # R709: a tick writes its proposals as open, then approves the in-policy ones and holds the rest;
            # merges and spawns run before the closing rewrite, so every auto-start flashed here as a request
            # and vanished. With the daemon ticking, only what it held for you is a request.
            continue
        out.append({'type': 'proposal', 'id': p['id'], 'kind': p['kind'], 'workload': p.get('workload'),
                    'title': p['summary'], 'reason': p['reason'], 'action': p['action'], 't': p['first_t'],
                    'held': h['reason'] if h else None, 'actions': ['approve', 'reject']})
    decided_props = {p['id'] for p in saved_props if p['state'] != 'open'}
    for key, h in sorted(held.items(), key=lambda kv: kv[1].get('since') or 0):
        if key in decided_props:
            continue   # the registry's held list is pruned at the next tick; the proposal is decided
        d = decisions.get(key)
        if d and d.get('decision') == 'reject' and d.get('t', 0) >= (h.get('since') or 0):
            continue   # rejected: gone now, not at the daemon's next tick (R440)
        if d and d.get('t', 0) >= (h.get('since') or 0) and d.get('by') != 'policy':
            out.append({'type': 'held', 'id': key, 'kind': key.split(':', 1)[0], 'title': h.get('summary'),
                        'reason': h.get('reason'), 't': h.get('since'), 'decided': d['decision'], 'actions': []})
            continue
        out.append({'type': 'held', 'id': key, 'kind': key.split(':', 1)[0], 'title': h.get('summary'),
                    'reason': h.get('reason'), 't': h.get('since'), 'actions': ['approve', 'reject']})
    # R9064: no column of its own any more; this list is the Alerts block on top of Sessions & processes.
    # Unrouted tasks and questions a task card hosts (snap.hosts = board_text.host_tasks) are in Tasks' Needs
    # you already, so only questions no task card hosts are listed here.
    for it in sorted(snap.items.values(), key=lambda i: i['seq']):
        if it['state'] not in ('open', 'claimed') or snap.is_unrouted(it):
            continue
        if snap.is_question(it) and not snap.hosts(it):
            q = _question(snap, it)
            q['type'] = 'question'
            out.append(q)
    out += [dict(a, type='alert') for a in alerts(snap)]
    out += [dict(a, type='alert') for a in eta_alerts(snap)]
    from .. import rewind      # R2051: a Rewind's conflict / failure (warn) or landing (info), until marked read
    out += [dict(a, type='alert') for a in rewind.alerts(snap.fdir)]
    out += [dict(a, type='alert') for a in orphan_notices(snap)]
    stale =sorted({p['id'] for p in snap.live_doc['proposals'] if p['state'] == 'open'
                    and CLASS_OF_KIND.get(p['kind']) != 'notify'} - open_saved)
    # a ticking daemon records (and decides) them itself (R709); a terminated family's stopped daemon is meant (R13784)
    if stale and down and not terminated(snap):
        out.append({'type': 'alert', 'level': 'info', 'id': 'reconcile', 'title':
                    f'{len(stale)} proposal(s) not yet recorded: {", ".join(stale[:4])}',
                    'reason': 'the last reconcile / daemon tick is older than the files; press Reconcile to record them',
                    'actions': ['reconcile']})
    return {'count': sum(1 for x in out if (x['type'] != 'alert' or x.get('level') in ('warn', 'error'))
                         and not x.get('decided')),
            'items': out}


NOTICE_KINDS = ('notice', 'report')
ORPHAN_DAYS = 7      # an unread orphan notice older than this is not raised any more (old boards hold many)
ORPHAN_MAX = 20      # newest first, at most this many rows


def orphan_notices(snap, reader=USER, joined=None):
    """R4183: a notice / report to you from an agent that no task card hosts shows in no task thread: yhmud N479
    pointed at R477, a card the agent posted to itself. Here it is an info row until marked read (board.read by
    user); its card ids open the card drawer (R4160). The daemon's own notices (merged / restart / not started)
    stay out (R1389/R2002). R5289: "no task card hosts it" is snap.hosts (board_text.host_tasks) coming back
    empty -- the very rule the Tasks column hangs it by, not a second filter that has to mirror it.
    R10192: read per person (`reader`: board_base.has_read); for a member, a notice posted before they joined
    (`joined`) counts as read."""
    since = snap.now - ORPHAN_DAYS * 86400
    out = []
    for it in sorted(snap.items.values(), key=lambda i: -i['seq']):
        if (it['kind'] not in NOTICE_KINDS or it.get('to') not in snap.human or it.get('state') == 'cancelled'
                or (it.get('from') or 'daemon') in ('daemon', *snap.human) or (it.get('t') or 0) < since
                or has_read(it, reader) or (joined and (it.get('t') or 0) <= joined) or snap.hosts(it)):
            continue
        out.append({'level': 'info', 'id': it['id'], 'title': f'{it["kind"]} from {it.get("from")}: {it["title"]}',
                    'reason': _clip(it.get('body') or '', 600), 't': it.get('t'), 'actions': ['read'],
                    'card': it['id'], 'names': sorted(snap.mentions(it))})
        if len(out) >= ORPHAN_MAX:
            break
    return out


def power_state(snap):
    """R2267/R2286 (plan A): the family's power state, for the console's pause / terminate / start buttons.
      terminated   the shutdown marker (_runtime/shutdown.json) is present: the user terminated the family and
                   the watchdog will not revive the daemon until Start removes it. Start only.
      never_ticked the daemon has no record and never ticked: nothing has ever run here. Start only. Checked
                   before paused (R4687): a new family from the + button is all-paused but never ran.
      paused       every workload's Desired is paused — what the Pause button leaves behind (a spec that merely
                   parks some workloads is still `running`). Terminate, or Start to resume.
      running      otherwise. Pause or Terminate.
    `can_*` says which buttons are enabled; `start_label` is 继续 when paused (resume), 开始 otherwise."""
    from ..daemon import power, selfrestart
    if power.is_shutdown(snap.fdir):
        state = 'terminated'
    else:
        wls = [w for w in snap.view['workloads'] if w['name'] not in snap.human and w.get('in_spec')]
        # R4687: never_ticked before paused — a family made by the console's + button has every Desired paused
        # and no daemon yet; it must read as "Not started" (hollow dot), not paused (yellow dot).
        if not snap.reg.data.get('last_tick') and selfrestart.read_record(snap.fdir) is None:
            state = 'never_ticked'
        elif wls and all(w['desired'] == 0 for w in wls):
            state = 'paused'
        else:
            state = 'running'
    return {'state': state,
            'can_pause': state == 'running',
            'can_terminate': state in ('running', 'paused'),
            'can_start': state in ('terminated', 'paused', 'never_ticked'),
            'start_label': 'Resume' if state == 'paused' else 'Start'}


