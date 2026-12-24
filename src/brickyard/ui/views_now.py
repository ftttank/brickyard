"""Console read side, part of ui.views (R3058): R11071 "what is going on now", the block at the top of the page.

The user (R11071, 2026-12-07): paused the family to restart the machine and could not tell what was still running,
whether the merge had started, or when it would end. One view answers that without opening a card:
  instances  each live instance: its card, its step (working / running tests / precheck / ab done / waiting for
             the merge or a restart …) and since when. The step comes from the current turn's newest tool call
             (Runtime.last_tool), else from the registry and the board.
  train      the merge train: running or not, since when, its branches and their cards, its stage (the train
             writes _runtime/merge_train.json, mergequeue.stage) and when it should end (the median length of the
             last trains in the action log).
  waits      parked cards (`ab wait`) and cards delivered but not merged yet: what each waits on, since when.
  shutdown   paused / terminated: what is left; nothing left -> safe to shut down or restart.
Read only, from the snapshot's files; the page counts the clocks from the timestamps (R1236).
"""
import re

from ..board import CLAIMABLE
from .views_snapshot import daemon_running, terminated
from .views_tasks import merge_status, next_round, wait_short
from .views_waiting import power_state

STEP_LABEL = {'work': 'working', 'tests': 'running tests', 'precheck': 'precheck',
              'deliver': 'handing in (ab done)', 'park': 'parking the card (ab wait)',
              'merge': 'waiting for the merge', 'restart': 'waiting for a restart', 'wait': 'waiting',
              'starting': 'starting', 'stopping': 'stopping', 'idle': 'idle'}
STAGE_LABEL = {'start': 'starting', 'fetch': "fetching members' branches", 'sync': 'joining the cloud',
               'rebase': 'rebase', 'quick': 'related tests', 'suite': 'full test suite',
               'base_probe': 'checking the failures on master', 'bisect': 'bisecting a failure',
               'ff': 'fast-forward master', 'release': 'moving the run copy'}
TRAIN_SAMPLE = 5            # the last trains the estimate takes the median of
TRAIN_MAX_S = 4 * 3600      # a start with no end this long after is not a train length (a lost one)
WAITS_SHOWN = 40
_END = ('merged', 'merge_failed', 'merge_lost', 'merge_recovered', 'merge_landed')
_AB = re.compile(r'(?:^|[\s/\\"\'])ab(?:\.exe)?\s+((?:--(?:board|as)\s+(?:"[^"]*"|\'[^\']*\'|\S+)\s+)*)(\w+)')
_AB_STEP = {'done': 'deliver', 'wait': 'park', 'precheck': 'precheck'}


def classify(tool, text):
    """-> one of STEP_LABEL's keys for a tool call: `ab done` / `ab wait` / `ab precheck` (the subcommand after
    `ab [--board X] [--as Y]`) / pytest, else work."""
    if tool not in ('Bash', 'PowerShell'):
        return 'work'
    t = text or ''
    for m in _AB.finditer(t):
        if m.group(2) in _AB_STEP:
            return _AB_STEP[m.group(2)]
    if re.search(r'\bpytest\b', t):
        return 'tests'
    return 'work'


def _card(snap, iid):
    it = snap.items.get(iid) if iid else None
    return {'id': iid, 'title': it['title']} if it else ({'id': iid, 'title': None} if iid else None)


def _wait_kind(snap, it):
    pend = [p.split(' ', 1)[0].partition(':')[0] for p in (it.get('waiting') or {}).get('pending') or []]
    if 'user' in pend:
        return 'user'
    if 'restart' in pend:
        return 'merge' if merge_status(snap, it) in ('queued', 'merging', 'failed', 'in_plan') else 'restart'
    if 'child' in pend or 'after' in pend:
        return 'child'
    return 'other'


def _instance(snap, r, runtime, waiting_cards):
    claims = [i['id'] for i in sorted(snap.items.values(), key=lambda i: i['seq'])
              if i['state'] == 'claimed' and i.get('instance') == r['id']]
    cid = claims[0] if claims else r.get('preclaimed')
    turn = r.get('turn') or {}
    out = {'id': r['id'], 'name': r.get('name'), 'workload': r.get('workload'), 'card': _card(snap, cid),
           'tool': None, 'detail': None}
    if r['state'] in ('starting', 'stopping'):
        step, since = r['state'], r.get('started_t') if r['state'] == 'starting' else r.get('stop_t')
    elif turn.get('running'):
        last = None
        if runtime is not None and r.get('handle'):
            try:
                last = runtime.last_tool(r['handle'])
            except Exception:
                last = None
        if last and last.get('pending'):
            step, since = classify(last.get('tool'), last.get('text')), last.get('t')
            out.update(tool=last.get('tool'), detail=(last.get('text') or '')[:200])
        else:
            step, since = 'work', turn.get('started_t')
            if last:
                out['tool'] = last.get('tool')
    elif r.get('merging'):
        step, since = 'merge', r['merging'].get('t')
    elif cid in waiting_cards:
        it = snap.items[cid]
        k = _wait_kind(snap, it)
        step = {'merge': 'merge', 'restart': 'restart'}.get(k, 'wait')
        since = (it.get('waiting') or {}).get('t')
        out['detail'] = wait_short(snap, it)
    else:
        step, since = 'idle', turn.get('ended_t') or r.get('started_t')
    out.update(step=step, label=STEP_LABEL[step], since=since, turn_running=bool(turn.get('running')))
    return out


def train_lengths(actions):
    """-> [seconds] of the finished merge trains in the action log, oldest first: from a train's merge_start
    (the branches started in one tick share its `t`) to the first end of any of its branches."""
    starts = {}
    for e in actions:
        if e.get('action') == 'merge_start' and e.get('branch') and e.get('t') and not e.get('into'):
            starts.setdefault(e['t'], set()).add(e['branch'])
    out = []
    for t0 in sorted(starts):
        brs = starts[t0]
        end = next((e['t'] for e in actions if e.get('action') in _END and e.get('branch') in brs
                    and (e.get('t') or 0) >= t0), None)
        if end is not None and end - t0 <= TRAIN_MAX_S:
            out.append(end - t0)
    return out


def _median(xs):
    s = sorted(xs)
    n = len(s)
    return None if not n else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def train(snap):
    """-> {running, since, stage, stage_label, stage_since, branches: [{branch, card}], eta_at, typical_s, sample}
    or {running: False, next} when none runs."""
    from ..daemon import mergequeue, progress
    # R19301: `into`: a card going into its plan branch, not in a train into base
    recs = [(r, m) for r in snap.reg.instances.values() for m in [r.get('merging')] if m and not m.get('into')]
    f = mergequeue.read_train(snap.fdir)
    step = progress.read(snap.fdir)
    if f and not (daemon_running(snap) and step and step.get('pid') == f.get('pid')):
        f = None                # left by a daemon that died mid-train
    lengths = train_lengths(snap.actions())[-TRAIN_SAMPLE:]
    typical = _median(lengths)
    if not recs and not f:
        return {'running': False, 'next': next_round(snap, brief=True),'typical_s': typical, 'sample': len(lengths)}
    pending = {}
    for it in snap.items.values():
        m = it.get('merge') or {}
        if m.get('state') == 'pending' and m.get('branch'):
            pending[m['branch']] = it['id']
    branches = []
    for r, m in sorted(recs, key=lambda x: x[1].get('t') or 0):
        br = m.get('branch')
        branches.append({'branch': br, 'card': _card(snap, pending.get(br) or r.get('preclaimed'))})
    seen = {b['branch'] for b in branches}
    for br in (f or {}).get('branches') or []:
        if br and br not in seen:      # members' deliveries, rewinds, the cloud join: no registry record
            branches.append({'branch': br, 'card': _card(snap, pending.get(br))})
    since = (f or {}).get('t') or min((m.get('t') for _, m in recs if m.get('t')), default=None)
    stage = (f or {}).get('stage')
    return {'running': True, 'since': since, 'stage': stage, 'stage_label': STAGE_LABEL.get(stage, stage),
            'stage_since': (f or {}).get('stage_t'), 'stages': (f or {}).get('stages') or [],
            'branches': branches, 'typical_s': typical, 'sample': len(lengths),
            'eta_at': since + typical if since and typical else None}


def waits(snap):
    """Cards parked with `ab wait` (what on, since when) and cards delivered whose branch is not merged yet."""
    rows = []
    for it in snap.items.values():
        w = it.get('waiting') or {}
        if it['kind'] in CLAIMABLE and it['state'] == 'claimed' and w.get('pending'):
            rows.append({'card': {'id': it['id'], 'title': it['title']}, 'kind': _wait_kind(snap, it),
                         'text': wait_short(snap, it), 'since': w.get('t')})
        m = it.get('merge') or {}
        if it['state'] == 'done' and m.get('state') == 'pending':
            rows.append({'card': {'id': it['id'], 'title': it['title']}, 'kind': 'merge',
                         'text': 'delivered, waiting for the merge' + (f' ({m["branch"]})' if m.get('branch') else ''),
                         'since': m.get('t')})
    rows.sort(key=lambda r: r['since'] or 0)
    return {'rows': rows[:WAITS_SHOWN], 'total': len(rows)}


def overview(snap, runtime=None):
    """R11071: the top block of the console (see the module doc)."""
    waiting_cards = {it['id'] for it in snap.items.values()
                     if it['state'] == 'claimed' and (it.get('waiting') or {}).get('pending')}
    insts = [_instance(snap, r, runtime, waiting_cards)
             for r in sorted(snap.reg.instances.values(), key=lambda r: (r.get('started_t') or 0, r['id']))
             if r.get('state') not in ('stopped', 'failed')]
    tr = train(snap)
    power = power_state(snap)['state']
    left = []
    if insts:
        left.append(f'{len(insts)} instance(s) still running')
    if tr['running']:
        left.append('a merge train is running')
    if power in ('paused', 'terminated') or terminated(snap):
        safe = not left
        say = ('Safe to shut down or restart: nothing runs and no merge is in flight.' if safe else
               'Paused, not safe to shut down yet: ' + ' and '.join(left) + ' (they end on their own; see below).')
    else:
        safe = False
        say = ('Running: new work may start any moment. Pause first, then wait until this says it is safe.'
               if power == 'running' else 'Not started.')
    return {'instances': insts, 'train': tr, 'waits': waits(snap), 'power': power,
            'shutdown': {'safe': safe, 'left': left, 'text': say}}
