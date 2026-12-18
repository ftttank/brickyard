"""Console read side, part of ui.views (R3058): alerts, sessions & processes, the daemon row, Monitors rows,
residual worktrees, queue and health."""
import os

from .. import knowledge as kn
from ..board import CLAIMABLE, card_waits, waits_for
from ..daemon.policy import configured as policy_configured
from ..daemon.registry import (day_of, plan_limit_current, plan_usage_current, plan_usage_of,
                               plan_windows_text, runtime_dir)
from .procs import alert_worthy
from .views_snapshot import DAY, daemon_down, daemon_running, terminated
from .views_tasks import queue_lines, restart_state, restart_why, wait_facts

SLOW_STEP_S = 180.0   # R10370-1: a run-loop step past this shows as slow in the Daemon card (not an error)


def alerts(snap):
    out = []
    pol = snap.dpol or {}
    down = daemon_down(snap)
    if down and policy_configured(snap.fdir) and not terminated(snap):
        # no policy: the daemon was never set up; terminated (R46): stopped on purpose, not an error
        out.append({'level': 'error', 'id': 'daemon-down', 'title': f'Daemon down: {down}',
                    'reason': 'nothing starts, wakes or merges until it runs again (python -m brickyard.daemon run)'})
    spent = snap.reg.spent_on(day_of(snap.now))
    budget = pol.get('usd_per_day')
    if budget:
        frac = spent / budget
        if frac >= 1:
            out.append({'level': 'error', 'id': 'budget', 'title': f'Daily budget reached: ${spent:.2f} of ${budget:.2f}',
                        'reason': 'no starts, wakes or rotation turns until tomorrow (turns in flight finish); '
                                  'approve a held action to let it run once, or raise usd_per_day in policy.json'})
        elif frac >= 0.8:
            out.append({'level': 'warn', 'id': 'budget', 'title': f'{frac:.0%} of the daily budget used: '
                        f'${spent:.2f} of ${budget:.2f}', 'reason': 'at 100% the daemon stops spending'})
    for h in snap.view.get('held') or []:
        out.append({'level': 'warn', 'id': 'cap:' + h.split(':', 1)[0], 'title': f'Held back by cap: {h}',
                    'reason': 'raise max_total in policy.json or lower Desired in the spec'})
    for r in snap.reg.instances.values():
        if r['state'] == 'failed' and snap.now - (r.get('stopped_t') or 0) < DAY and not r.get('cleared_t'):
            out.append({'level': 'warn', 'id': 'failed:' + r['id'], 'title': f'{r.get("name") or r["id"]} failed',
                        'reason': r.get('stop_reason') or r.get('last_error') or ''})
    for e in snap.spec.get('errors') or []:
        out.append({'level': 'warn', 'id': 'spec', 'title': 'Spec problem', 'reason': e})
    for e in snap.problems:
        out.append({'level': 'error', 'id': 'config', 'title': 'Config problem', 'reason': e})
    for wl, procs in sorted(snap.procs()['orphans'].items()):
        if not any(alert_worthy(snap, p) for p in procs):
            continue   # R936: listed under the workload already; alert only once orphaned a while
        top = [p for p in procs if p['depth'] == 0]
        what = '; '.join(f'pid {p["pid"]} {p["label"] or p["exe"] or ""}'.rstrip()
                         + f' (owner {p["owner_name"] or p["instance"]}: {p["why"]})' for p in top[:4])
        out.append({'level': 'warn', 'id': 'orphans:' + wl, 'workload': wl, 'pids': [p['pid'] for p in procs],
                    'title': f'{len(procs)} orphaned process(es) in `{wl}`: their session ended, they still run',
                    'reason': what + ('; …' if len(top) > 4 else '') + '. Stop them yourself if nobody needs them '
                              '(the console never stops a process); a session that keeps one can take it over '
                              'with `ab proc add`.'})
    return out


# ---------------------------------------------------------------- sessions & processes
INSTANCE_ACTIONS_SHOWN = 3


def _claims_of(snap, inst):
    return [i['id'] for i in snap.items.values() if i['state'] == 'claimed' and i['instance'] == inst]


ASK_LATE_S = 5 * 60   # R561: answered this long ago and the asker has not had a turn since -> red


def _asking_of(snap, inst, turn, now, activity=None):
    """R561: the questions to the user this instance posted that are still open ('等用户回答'), or that were
    answered after its last turn ended (`late` once ASK_LATE_S went by without it being woken).
    R18552-2: an answer that came while that turn ran reached it in-turn (not listed); one answered while it
    works on its own background jobs is listed with `bg` and never late: it sees it when those jobs end."""
    out = []
    since = turn.get('ended_t') or turn.get('started_t') or 0   # ended_t not recorded yet: the start is all there is
    act = activity or {}
    bg = act.get('state') == 'background' or bool((act.get('bg') or {}).get('busy'))
    for i in sorted(snap.items.values(), key=lambda i: i['seq']):
        if i.get('poster') != inst or i['kind'] not in CLAIMABLE \
                or (i.get('to') not in snap.human and i.get('to') not in ('user', 'human')):
            continue
        if i['state'] in ('open', 'claimed'):
            out.append({'id': i['id'], 'title': i['title'], 'answered_t': None, 'late': False})
        elif i.get('closed_t') and i['closed_t'] > since and not turn.get('running'):
            out.append({'id': i['id'], 'title': i['title'], 'answered_t': i['closed_t'], 'bg': bg,
                        'late': not bg and now - i['closed_t'] >= ASK_LATE_S})
    return out


def _usd_today(snap, inst):
    d = day_of(snap.now)
    return round(sum(s['usd'] for s in snap.reg.data.get('spend', []) if s['instance'] == inst and s['day'] == d), 6)


def _proc_out(p, orphan=False):
    out = {k: p.get(k) for k in ('pid', 'label', 'exe', 'cmd', 'how', 'alive', 'since', 'ppid', 'depth', 'parent_gone')}
    if orphan:
        out.update(instance=p['instance'], owner_name=p.get('owner_name'), why=p.get('why'))
    if p.get('keep'):   # R1688: long-running on purpose
        out.update(keep=True, instance=p['instance'], on_exit=p.get('on_exit'), log=p.get('log'))
    return out


def sessions(snap, runtime=None):
    """The sessions column: daemon summary, then per workload its instances (each with the processes it owns
    and its last daemon actions) and its orphaned processes; queue, health, and the family-level daemon log."""
    now = snap.now
    own = snap.procs()
    inst_acts = {}
    family_acts = []
    for e in snap.actions():
        if e.get('instance'):
            inst_acts.setdefault(e['instance'], []).append(e)
        else:
            family_acts.append(e)

    def procs_of(inst):
        return [_proc_out(p) for p in own['by_instance'].get(inst, [])]

    def acts_of(inst):
        return [_fmt_inst_action(e) for e in inst_acts.get(inst, [])[-INSTANCE_ACTIONS_SHOWN:]][::-1]

    # Only sessions that still run are listed (board R266): a normal exit (stopped: rotated, paused, done)
    # disappears at once, so the list is the running count. A failed one stays for a day because it needs a
    # look, until the user clears it (R343); the attach pane keeps every past instance's history either way.
    reg_by_wl = {}
    for r in snap.reg.instances.values():
        if r['state'] == 'stopped' or (r['state'] == 'failed' and (now - (r.get('stopped_t') or 0) >= DAY
                                                                   or r.get('cleared_t'))):
            continue
        reg_by_wl.setdefault(r['workload'], []).append(r)
    daemon = _daemon(snap)

    def inst_row(r):
        """One daemon instance as the column shows it (a workload in the spec or not: R14736, a member's executor
        folder has no spec, its workloads are the host's)."""
        st = snap.status_by.get(r['id']) or {}
        turn = dict(r.get('turn') or {})
        if turn.get('running') and runtime is not None:
            try:
                if not runtime.alive(r['handle']):   # ended; the daemon records it at its next tick
                    turn.update(running=False, unrecorded=True)
            except Exception:
                pass
        return {
            'id': r['id'], 'name': r.get('name'), 'source': 'daemon', 'state': r['state'], 'kind': r.get('kind'),
            'turn': turn, 'context_pct': r.get('context_pct'), 'tokens': r.get('tokens'),
            'cost_usd': r.get('cost_usd'), 'usd_today': _usd_today(snap, r['id']), 'last_error': r.get('last_error'),
            'stop_reason': r.get('stop_reason'), 'last_t': max(x for x in (turn.get('ended_t'), turn.get('started_t'),
                                                                           st.get('t'), 0) if x is not None),
            # R5606: the daemon's own `daemon: <state>` note repeats the state badge: not shown (the status
            # file keeps it, reconcile reads that prefix); a note the instance wrote itself still shows
            'claims': _claims_of(snap, r['id']),
            'note': None if str(st.get('note') or '').startswith('daemon:') else st.get('note'),
            'status': st.get('state'),
            # R5607: what it runs on: its own model (picked on its card), else the account default (flagged)
            'model': r.get('model') or daemon.get('model'), 'model_default': not r.get('model'),
            'effort': r.get('effort'),
            'stale': st.get('stale'), 'attachable': r['state'] == 'active' and runtime is not None,
            'history': runtime is not None,
            'processes': procs_of(r['id']), 'actions': acts_of(r['id']),
            'port': (r.get('handle') or {}).get('port') or r.get('port'),
            'mode': (r.get('handle') or {}).get('mode'),
            # R343: Stop (any live one) / Clear (a failed one); what it held and when it last answered
            'stoppable': r['state'] not in ('stopping', 'stopped', 'failed'),
            'clearable': r['state'] == 'failed', 'stop_by': r.get('stop_by'), 'gone': r.get('gone'),
            'health_ok_t': r.get('health_ok_t'),
            # R8254: working / background / waiting / idle / ended, worked out by the daemon only
            'activity': r.get('status'),
            'asking': _asking_of(snap, r['id'], turn, now, r.get('status')) if r['state'] == 'active' else [],
        }

    def regs_of(wl):
        return sorted(reg_by_wl.get(wl, []), key=lambda r: (r.get('started_t') or 0, r['id']))
    wls = []
    seen_wl = set()
    for w in snap.view['workloads']:
        seen_wl.add(w['name'])
        if w['name'] in snap.human:
            continue   # people are not sessions; what waits on them is in the waiting column
        insts = [inst_row(r) for r in regs_of(w['name'])]
        reg_ids = {i['id'] for i in insts}
        for s in w['instances']:
            dr = snap.reg.instances.get(s['instance'], {})
            if s['instance'] in reg_ids or dr.get('state') == 'stopped' or dr.get('cleared_t'):
                continue
            if s['stale'] and not _claims_of(snap, s['instance']) and not procs_of(s['instance']):
                continue   # gone: its status file just stopped updating, and it holds nothing
            insts.append({
                'id': s['instance'], 'name': None, 'source': 'status', 'state': s['state'],
                'context_pct': s.get('context_pct'), 'tokens': s.get('tokens'), 'cost_usd': s.get('cost_usd'),
                'usd_today': None, 'last_t': s['t'], 'claims': _claims_of(snap, s['instance']), 'note': s.get('note'),
                'status': s['state'], 'stale': s['stale'], 'live': s['live'], 'attachable': False,
                'processes': procs_of(s['instance']), 'actions': acts_of(s['instance']),
            })
        for inst in own['procs_only'].get(w['name'], []):
            insts.append(_procs_only_inst(snap, inst, procs_of(inst)))
        wls.append({
            'name': w['name'], 'in_spec': w['in_spec'], 'kind': w['kind'], 'executor': w['executor'],
            'desired': w['desired_raw'], 'max': w['max'], 'live': len(w['live']),
            'context_pct': w['context_pct'], 'last_activity': w['last_activity'],
            'ready': [i['id'] for i in w['ready']], 'waiting': [i['id'] for i in w['waiting']],
            'claimed': [i['id'] for i in w['claimed']], 'instances': insts,
            'orphans': [_proc_out(p, True) for p in own['orphans'].get(w['name'], [])],
            'kept': [_proc_out(p) for p in own.get('kept', {}).get(w['name'], [])],
        })
    extra = set(own['orphans']) | set(own['procs_only']) | set(own.get('kept', {}))
    extra |= set(reg_by_wl)   # R14736: an instance of a workload not in the spec shows as one that is
    for wl in sorted(extra - seen_wl):
        insts = [inst_row(r) for r in regs_of(wl)]
        insts += [_procs_only_inst(snap, i, procs_of(i)) for i in own['procs_only'].get(wl, [])]
        wls.append({'name': wl, 'in_spec': False, 'kind': None, 'executor': None, 'desired': None, 'max': None,
                    'live': 0, 'context_pct': None, 'last_activity': None, 'ready': [], 'waiting': [],
                    'claimed': [], 'instances': insts,
                    'orphans': [_proc_out(p, True) for p in own['orphans'].get(wl, [])],
                    'kept': [_proc_out(p) for p in own.get('kept', {}).get(wl, [])]})
    table = snap.table()
    me = os.getpid()
    daemon['console'] = {'pid': me, 'since': table.ctime(me) if me in table else None}
    daemon['proc_table_error'] = own['table_error']
    return {'daemon': daemon, 'monitors': monitors(snap), 'residual_worktrees': residual_worktrees(snap),
            'workloads': wls, 'queue': queue(snap), 'health': health(snap),
            'activity': [_fmt_action(e) for e in family_acts[-30:]][::-1], 'activity_total': len(family_acts),
            'actions_file': '_runtime/actions.jsonl'}


def _procs_only_inst(snap, inst, procs):
    """An instance known only from its process registrations (an interactive session that never wrote a
    status file) and its recent board activity."""
    return {'id': inst, 'name': None, 'source': 'procs', 'state': 'active', 'context_pct': None, 'tokens': None,
            'cost_usd': None, 'usd_today': None, 'last_t': None, 'claims': _claims_of(snap, inst), 'note': None,
            'status': None, 'stale': False, 'attachable': False, 'processes': procs, 'actions': []}


def picker_lists(pol):
    """The New task / Quote Model and Effort pickers' lists of daemon policy `pol` (memberview.PICKER_KEYS): only
    adapter.json and accounts.json are read, so the board service gives them to a member's state view without
    building sessions (R15247).
    R883: the model select: the adapter's list, and the stored default (accounts.json `model`) that an item without
    its own model falls back to. R4221: the effort select next to it: levels per model ('*' = any model; {'*': []}
    hides it) and the default."""
    from .. import accounts as _accounts
    from ..adapters import account_models, default_effort, effort_table
    pol = pol or {}
    ad = (pol.get('runtime') or {}).get('adapter') if isinstance(pol.get('runtime'), dict) else None
    models = account_models(ad)
    return {'models': models, 'model': _accounts.model() if models and _accounts.path() else None,
            'efforts': effort_table(ad), 'effort_default': default_effort(ad)}


def _daemon(snap):
    pol = snap.dpol or {}
    last = snap.reg.data.get('last_tick')
    interval = pol.get('interval') or 60
    from ..daemon.watchdog import current_step, stuck_after
    from ..daemon import selfrestart
    stuck_s = stuck_after(pol)
    from ..adapters import current_account
    acct = current_account((pol.get('runtime') or {}).get('adapter') if isinstance(pol.get('runtime'), dict) else None)
    # R10370-1: running = a process holds run.lock (None: it never ran here); late (red) only when it does not
    held = daemon_running(snap)
    running = True if held else (False if os.path.exists(os.path.join(runtime_dir(snap.fdir), 'run.lock')) else None)
    step = current_step(snap.fdir, snap.now, selfrestart.read_record(snap.fdir), last) if held else None
    out = {'last_tick': last, 'interval': interval,
           # R46: terminated on purpose -> not late (no red badge); the card shows 'terminated' instead
           'stuck_s': stuck_s, 'terminated': terminated(snap),
           'late': not held and not terminated(snap), 'running': running,
           # R10370-1: what its run loop does now and for how long; the watchdog restarts it only past stuck_s in
           # one step, so a long step is shown here, not called down. R15724: the card shows it only slow or stuck
           # (no idle wake time: a new card is the proposer's, not the next tick's). R16111-1 (R16140): an idle
           # step is never slow or stuck however long it sleeps; it is wrong only when rung (or due) and not woken
           'step': step and _step_view(snap, step, stuck_s),
           'has_policy': policy_configured(snap.fdir),   # R4805: the policy file exists
           # only the limits that are set: an unset one (null) is not a limit and is not shown (board R264)
           'policy': {k: pol[k] for k in ('max_total', 'max_concurrent_turns', 'usd_per_day',
                                          'rotate_at_tokens', 'require_approval')
                      if pol.get(k) is not None},
           # R478: the plan figures are the selected account's (None = the CLI's own login)
           'account': acct,
           'plan_usage': plan_usage_current(plan_usage_of(snap.reg.data, acct), snap.now,
                                            pol.get('plan_usage_max_age', 5 * 3600)),   # stale: hidden (R195)
           'plan_limit': plan_limit_current(snap.reg.data.get('plan_limit'), snap.now, acct),   # R1575: holds starts
           'turns_in_flight': sum(1 for r in snap.reg.active() if (r.get('turn') or {}).get('running'))}
    # R661: each limit of that reading by name ([[label, pct]]: 5h, week = whole account, week <model-specific>)
    out['plan_windows'] = [list(x) for x in plan_windows_text(out['plan_usage'])]
    out.update(picker_lists(pol))
    if pol.get('usd_per_day') is not None:   # a daily budget: show what is spent against it
        out.update(spent_today=snap.reg.spent_on(day_of(snap.now)), usd_per_day=pol['usd_per_day'])
    # R610: merge in flight / why a stale console or daemon has not restarted yet, for the header
    rs = restart_state(snap)
    out['merging'] = [dict(m) for m in rs['merging']]   # each carries `since`; the page counts from it (R1236)
    out['restart_why'] = {p: restart_why(snap, p, merging=False) for p in ('console', 'daemon') if rs.get(p)}
    out['owner_executor'] = owner_executor(snap)
    out['proposals'] = proposals_handed(snap)
    return out


def _step_view(snap, step, stuck_s):
    """The Daemon card's current step: {name, since, slow, stuck, unwoken}. A working step: slow / stuck by how long
    it has run. Idle: neither; `unwoken` = wakeup.unanswered ({why: rung|due, at}) when it was rung or due and has
    no later wake record, else None."""
    from .. import wakeup
    out = {'name': step['step'], 'since': step['since'], 'slow': False, 'stuck': False, 'unwoken': None}
    if step['step'] == 'idle':
        out['unwoken'] = wakeup.unanswered(runtime_dir(snap.fdir), snap.now, step.get('pid'), since=step['since'],
                                           until=step.get('until'))
    elif step['age']:
        out.update(slow=step['age'] > SLOW_STEP_S, stuck=step['age'] > stuck_s)
    return out


def owner_executor(snap):
    """R14811: the owner executor (ownerexec) for the Daemon card: whether it runs (then it, not the daemon, starts
    and looks after the instances). R15724: and what it does now, `step` = {name, since} from its run loop's
    executor_step.json (only when written by the running pid; 'idle' = waiting to be rung), no last tick (it ticks
    only when rung, so an old tick says nothing). None when it never ran here."""
    from ..daemon import ownerexec, progress
    rec = ownerexec.read_record(snap.fdir)
    if not rec and not snap.reg.data.get('executor_tick'):
        return None
    alive = ownerexec.alive(rec) if rec else False
    pid = (rec or {}).get('pid') if alive else None
    cur = progress.read(snap.fdir, progress.EXECUTOR_FILE) if pid else None
    step = {'name': cur['step'], 'since': cur['since']} if cur and cur.get('pid') == pid else None
    return {'running': bool(rec) and ownerexec.running(snap.fdir), 'restarting': bool(rec) and not alive
            and ownerexec.running(snap.fdir), 'pid': pid,
            'started_t': (rec or {}).get('started_t') if alive else None, 'step': step}


def proposals_handed(snap):
    """R15724: the proposer's last hand-over of start / scale proposals to the owner executor (daemon/proposer.py
    read_handed): {t, proposals: [{kind, workload, ready}]}, or None when none was recorded."""
    from ..daemon import proposer
    return proposer.read_handed(snap.fdir)

def monitors(snap):
    """R2889: the pure-Python conditions the daemon watches for a parked card that show nowhere else. One
    read-only row per machine-decidable wait gate (restart:/children/child:/after:) across every
    `ab wait` card, plus each ready card nobody
    has claimed yet (kept processes live only in their workload's long-running block, R3379) (kind 'ready', at most 30, with its queue line as `qline`). A row carries: which card
    (id + title), what it waits on, current progress, since when, the deadline + what expiry does (R2885)
    (the card head says only "daemon down", R15724; no last tick). A row drops out the moment its gate is met and
    the card is released. Read-only: no buttons."""
    last = snap.reg.data.get('last_tick')
    down = daemon_down(snap)
    base = {'last_check': last, 'daemon_late': bool(down) and not terminated(snap)}
    rows = []
    facts = wait_facts(snap)      # R2667: every row below is a board.card_waits condition
    for it in sorted(snap.items.values(), key=lambda i: i['seq']):
        if it['state'] == 'claimed' and not (it.get('waiting') or {}).get('pending'):
            continue
        for g in card_waits(snap.items, it, facts):
            card = {'id': it['id'], 'title': it['title']}
            at = g['deadline_at']
            if g['stage'] == 'recheck':
                # R2388: the card is closed; this row is its recheck, the only place it still shows
                rows.append(dict(base, kind=g['kind'], on=g['on'], recheck=True,
                                 waits_for=waits_for(g['on'], g['branch']),
                                 status='card closed · recheck', card=card, since=g['since'],
                                 progress=g['text'], done=g['done'], total=g['total'],
                                 deadline={'at': at, 'action': 'then a recheck card is posted'} if at else None,
                                 no_deadline=at is None))
            elif g['stage'] == 'paused':
                if g['resolved'] or g['text'] is None:
                    continue   # met (settled next tick), or `user`: that lives in the waiting-on-you column
                deadline = {'at': at, 'action': 'then released to open'} if at is not None else None
                rows.append(dict(base, kind=g['kind'], on=g['on'],
                                 waits_for=waits_for(g['on'], g['branch'], g['merge']),   # R13204
                                 status='paused', card=card, since=g['since'],
                                 progress=g['text'], done=g['done'], total=g['total'], deadline=deadline,
                                 no_deadline=False))
    # R2541: a card posted with --after whose dependency is not finished yet is the same kind of wait as a
    # paused card's after: gate; it lives here too (it used to be only a 'waiting on deps' count in Queue).
    for w in snap.view['workloads']:
        for it in w['waiting']:
            for g in card_waits(snap.items, it, facts):
                if g['stage'] != 'not started' or g['met']:
                    continue
                rows.append(dict(base, kind='after', on=g['on'], waits_for=waits_for(g['on']),
                                 status='not started', card={'id': it['id'], 'title': it['title']},
                                 since=g['since'], progress=g['text'],
                                 done=0, total=1, deadline=None, no_deadline=False))
    # R3379: `ab proc add --keep` processes are not rows here: they were listed twice (here and in their
    # workload's "long-running" block, same snap.procs()['kept']); the workload block is their one place.
    # R2612/R2665: a ready card nobody has claimed yet waits too (for a session to claim it). Its row carries
    # the queue line (queued for how long, N ahead, why not started / stuck) in place of a progress text.
    ready = sorted((i for w in snap.view['workloads'] for i in w['ready']), key=lambda i: i['seq'])[:30]
    if ready:
        qlines = queue_lines(snap)
        for it in ready:
            rows.append(dict(base, kind='ready', on='ready', waits_for='a session to claim it',
                             status=f'ready, unclaimed · → {it["to"]}',
                             card={'id': it['id'], 'title': it['title']}, since=it.get('queued_t') or it.get('t'), progress='',
                             qline=qlines.get(it['id']), done=0, total=0, deadline=None, no_deadline=False))
    return rows


RESIDUAL_WORKTREE_AGE_S = DAY   # 24h: a kept worktree whose instance ended longer ago than this is "long-residual"
                                # (the merge queue has had ample time); below it, let the daemon finish on its own.


def residual_worktrees(snap, run=None):
    """R2928: long-residual instance worktrees the daemon kept but could not auto-remove, so the user can clean
    them up before they pile up (R2918 found 17 at once; R10291: each row's Cleanup button,
    daemon/operator.cleanup_worktree).

    `release()` KEEPS a worktree (sets `worktree_released` False) when it has uncommitted changes or branch
    commits not in base. The common cause is a merge that failed and was redone elsewhere with conflict edits,
    so `git cherry` (patch-id) no longer matches master and the branch looks unmerged forever (knowledge
    brickyard-worktrees). There is no cheap, SAFE auto-delete test, so the fix is visibility + a cleanup the user starts.

    Source is pure files: `snap.reg.instances` keeps such a record indefinitely (registry.archivable pins a
    record whose worktree is unreleased and untaken, so it never moves to history). One row per kept worktree
    still on disk whose instance ended more than RESIDUAL_WORKTREE_AGE_S ago. A live instance's worktree and one
    a successor took over (`worktree_to`) are excluded, as is a worktree the queue may still land
    (`worktree_released` None). The `git cherry` unmerged-commit count is the only non-file bit and is
    best-effort (failure -> None, shown as '?'); `run` is injected in tests. These are expected to be few and
    the whole point is to drive them to zero, so the per-poll git cost is bounded and self-limiting (R1013)."""
    from ..daemon import worktrees
    run = run or worktrees.git
    now = snap.now
    rows = []
    for rec in snap.reg.instances.values():
        wt = rec.get('worktree')
        if not isinstance(wt, dict) or not wt.get('path'):
            continue
        if rec.get('worktree_released') is not False or rec.get('worktree_to'):
            continue   # None: queue may still land it; True: already removed; worktree_to: a successor owns it
        if rec.get('state') not in ('stopped', 'failed'):
            continue   # a non-terminal instance is still using its worktree
        path = wt['path']
        if not os.path.isdir(path):
            continue   # already cleaned up by hand
        ended = rec.get('stopped_t') or rec.get('started_t')
        age_s = (now - ended) if ended else None
        if age_s is None or age_s < RESIDUAL_WORKTREE_AGE_S:
            continue   # recently ended: give the daemon / merge queue time to land or remove it first
        try:
            created = os.path.getctime(path)
        except OSError:
            created = None
        branch, base, repo = wt.get('branch'), wt.get('base'), wt.get('repo')
        unmerged = None
        if branch and base and repo:
            try:
                rc, out = run(['-C', repo, 'cherry', base, branch], timeout=15)
                if rc == 0:
                    unmerged = sum(1 for l in out.splitlines() if l.startswith('+'))
            except Exception:
                unmerged = None
        cid = rec.get('preclaimed')   # the card the daemon claimed for it at start
        card = {'id': cid, 'title': snap.items[cid]['title']} if cid and cid in snap.items else None
        rows.append({'instance': rec['id'], 'workload': rec.get('workload'), 'name': os.path.basename(path),
                     'path': path, 'branch': branch, 'base': base, 'repo': repo, 'card': card,
                     'stopped_t': ended, 'created': created, 'unmerged': unmerged,
                     'state': rec.get('state')})
    rows.sort(key=lambda r: r['stopped_t'])   # longest-ended first
    return rows


def queue(snap):
    """Family counts and the claims a session is working on. R2665: ready, unclaimed cards and parked claims
    are rows of monitors(), not listed here."""
    items = snap.items.values()
    claim = [i for i in items if i['kind'] in CLAIMABLE]
    by = {}
    for i in claim:
        # R767: a claimed item in `ab wait` has no session working on it -> counted apart from real work
        st = ('waiting' if i.get('waiting') else 'working') if i['state'] == 'claimed' else i['state']
        by[st] = by.get(st, 0) + 1
    working = sorted((i for i in claim if i['state'] == 'claimed' and not i.get('waiting')),
                     key=lambda i: i['seq'])
    unread = [i for i in items if i['kind'] == 'decision' and i['state'] != 'cancelled'
              and i['to'] != '*' and i['to'] not in i['readers']]
    return {'counts': by,
            'claims': [{'id': i['id'], 'to': i['to'], 'by': i['by'], 'instance': i['instance'], 'title': i['title'],
                        'lease_until': i.get('lease_until')} for i in working[:30]],
            'expired': sum(1 for i in claim if i.get('expired_from')), 'unread_decisions': len(unread)}


def health(snap):
    now = snap.now
    ev24 = [e for e in snap.events if now - e['t'] <= DAY]
    live = [s for s in snap.statuses if s['live']]
    return {'events_24h': len(ev24), 'posts_24h': sum(1 for e in ev24 if e['op'] == 'post'),
            'done_24h': sum(1 for e in ev24 if e['op'] == 'done'),
            'live_instances': len(live), 'stale_instances': sum(1 for s in snap.statuses if s['stale'] and now - s['t'] < DAY),
            'tokens_live': sum(s.get('tokens') or 0 for s in live),
            'usd_live': round(sum(s.get('cost_usd') or 0 for s in live), 4),
            'spent_today': snap.reg.spent_on(day_of(now)),
            'spend_7d': [{'day': d, 'usd': snap.reg.spent_on(d)} for d in
                         sorted({s['day'] for s in snap.reg.data.get('spend', [])})[-7:]],
            'knowledge': kn.size(snap.fdir)}     # R2137: the size, now that there is no cap


def _fmt_inst_action(e):
    """One line for an instance's own log entry (start, send, turn end, stop, rotation …)."""
    a = e.get('action')
    n = e.get('turn')

    def why(label):
        r = e.get('reason') or e.get('error')
        return f'{label}: {r}' if r else label
    reason = e.get('reason') if e.get('reason') not in (None, 'start') else None
    text = {'start': 'started' + (f' ({reason})' if reason else ''),
            'send': f'turn {n} sent ({e.get("kind") or "wake"})',
            'turn_end': f'turn {n} ended' + ('' if e.get('ok', True) else f' with an error: {e.get("error")}'),
            'send_failed': why('send failed'), 'stop': why('stopped'), 'failed': why('failed'),
            'stop_requested': why('stop requested' + (f' by {e["by"]}' if e.get('by') else '')),
            'rotate': why('rotation'), 'cleared': why('cleared'),
            }.get(a, why(a))
    return {'t': e.get('t'), 'action': a, 'text': text}


def _fmt_action(e):
    a = e.get('action')
    who = e.get('workload') or ''
    inst = e.get('instance') or e.get('id') or ''
    text = {'start': f'start {who} {inst} ({e.get("reason")})', 'send': f'send turn {e.get("turn")} ({e.get("kind")}) '
            f'to {who} {inst}', 'turn_end': f'turn {e.get("turn")} of {who} {inst} ended'
            + ('' if e.get('ok', True) else f': {e.get("error")}'),
            'approve': f'approved {e.get("id")} by {e.get("by")}', 'held': f'held {e.get("id")}: {e.get("reason")}',
            }.get(a, f'{a} {who} {inst} {e.get("reason") or e.get("error") or ""}'.strip())
    return {'t': e.get('t'), 'action': a, 'text': text}


