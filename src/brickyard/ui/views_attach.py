"""Console read side, part of ui.views (R3058): reflect, wiki, and the attach view (turn briefs / replies / steps)."""
import os

from ..daemon.registry import runtime_dir
from .views_snapshot import DAY


# ---------------------------------------------------------------- wiki (R1690)
WIKI_MAX = 512 * 1024


def manual(snap):
    """R4844: the buttons of the Manual drawer: [{topic, label, title, request}] of the manual skills this family
    has (plan.manual_skills: its own, the package's on by default, the ones its policy `manual_skills` turns on)."""
    from ..plan import manual_skills, open_manual_request
    try:
        ms = manual_skills(snap.fdir, (snap.dpol or {}).get('manual_skills') or [])
    except (OSError, ValueError) as e:      # a broken RULE.md: say so on the drawer instead of failing the page
        return [{'topic': '', 'label': '!', 'title': str(e), 'request': None}]
    from ..plan import page_status
    out = []
    for k, r in ms.items():
        cur = open_manual_request(snap.items, k)
        out.append({'topic': k, 'label': r['button'], 'title': r['brief'], 'page': r.get('page') or '',
                    'input': r.get('input') or '',    # R5103: the label of the page's optional text box
                    # R4893: the page's state is for the skill's own page (it reloads when this changes), the
                    # menu shows only the name
                    'state': page_status(snap.fdir, r['page']) if r.get('page') else '',
                    'request': {'id': cur['id'], 'state': cur['state']} if cur else None})
    return out


def manual_page(snap, topic):
    """R4893: the page of one manual skill (the Manual menu opens it): its label, title and when, the open card
    if any, the card its button would post (`body`), and with `page:` the file it keeps (text, state none |
    behind | fresh, mtime, newer = knowledge updates since). One page for every manual skill: a family adds one
    with a RULE.md, no console code."""
    from ..plan import manual_body, page_newer, page_times
    m = next((x for x in manual(snap) if x['topic'] == topic and topic), None)
    if m is None:
        return None
    from .. import actionrules
    r = actionrules.rules_of(os.path.abspath(snap.fdir))[topic]
    out = dict(m, when=r.get('when') or '')
    try:
        out['body'] = manual_body(snap.fdir, topic)
    except (OSError, ValueError, KeyError) as e:
        out['body'] = f'(cannot render: {e})'
    if m['page']:
        p = os.path.join(snap.fdir, m['page'])
        out['path'] = p.replace('\\', '/')
        out['mtime'] = page_times(snap.fdir, m['page'])[0]
        out['newer'] = page_newer(snap.fdir, m['page'])
        out.update(_read_page(p))
    return out


def _read_page(p):
    try:
        with open(p, encoding='utf-8', errors='replace') as fh:
            text = fh.read(WIKI_MAX + 1)
    except OSError:
        return {'text': None, 'truncated': False}
    return {'text': text[:WIKI_MAX], 'truncated': len(text) > WIKI_MAX}


def reflect(snap):
    """R783: the open reflect request (Reflect button) or None."""
    from ..plan import open_reflect_request
    cur = open_reflect_request(snap.items)
    return {'request': {'id': cur['id'], 'state': cur['state']} if cur else None}


def wiki(snap, text=False):
    """The family's wiki.md for the console's Wiki button and drawer: state none | behind | fresh (the same rule
    as `ab plan show`), the open wiki-refresh request if any, and with text=True the file itself."""
    from ..plan import open_wiki_request, wiki_newer, wiki_status, wiki_times
    cur = open_wiki_request(snap.items)
    out = {'state': wiki_status(snap.fdir), 'path': os.path.join(snap.fdir, 'wiki.md').replace('\\', '/'),
           'request': {'id': cur['id'], 'state': cur['state']} if cur else None}
    if text:
        out['mtime'] = wiki_times(snap.fdir)[0]
        out['newer'] = wiki_newer(snap.fdir)
        try:
            with open(os.path.join(snap.fdir, 'wiki.md'), encoding='utf-8', errors='replace') as fh:
                out['text'] = fh.read(WIKI_MAX + 1)
        except OSError:
            out['text'] = None
        out['truncated'] = out['text'] is not None and len(out['text']) > WIKI_MAX
        if out['truncated']:
            out['text'] = out['text'][:WIKI_MAX]
    return out


# ---------------------------------------------------------------- attach
def attachable(snap, runtime):
    """Instances the attach pane lists: the daemon's active instances (it can talk to those), then the ones
    that stopped within a day (their turn history stays readable). `can_send` tells which is which."""
    out = [{'id': r['id'], 'name': r.get('name'), 'workload': r['workload'], 'state': r['state'], 'can_send': True,
            'busy': bool((r.get('turn') or {}).get('running'))}
           for r in snap.reg.active() if r['state'] == 'active']
    seen = {x['id'] for x in out}
    old = [r for r in snap.reg.instances.values() if r['id'] not in seen
           and snap.now - (r.get('stopped_t') or r.get('started_t') or 0) < DAY]
    for r in sorted(old, key=lambda r: -(r.get('stopped_t') or r.get('started_t') or 0)):
        out.append({'id': r['id'], 'name': r.get('name'), 'workload': r['workload'], 'state': r['state'],
                    'can_send': False, 'busy': False})
    return out


def _runtime_turns(runtime, handle):
    """The runtime's saved turn history (Runtime.turn_history), or {} when it keeps none or can't answer."""
    if runtime is None or not handle:
        return {}
    try:
        return {t['n']: t for t in (runtime.turn_history(handle) or [])}
    except Exception:
        return {}


def has_steps(runtime):
    from ..runtime import Runtime
    return runtime is not None and type(runtime).turn_steps is not Runtime.turn_steps


def turn_audit(runtime, handle, n):
    """Runtime.turn_audit for the console, trimmed: counts, the denied calls, failed calls (first 5) and the
    pytest runs (failing names first 10). None when the runtime can't tell."""
    if runtime is None or not handle:
        return None
    try:
        a = runtime.turn_audit(handle, n)
    except Exception:
        return None
    if not a:
        return None
    return {'tool_errors': a['tool_errors'], 'denied': a['denied'][:20], 'errors': a['errors'][:5],
            'pytest': [dict(r, failed_names=r['failed_names'][:10]) for r in a['pytest']]}


def turn_steps(snap, inst, n, runtime):
    """-> steps of turn n of a daemon instance (Runtime.turn_steps), [] when there are none, None if unknown."""
    rec = snap.reg.lookup(inst)
    if rec is None or not has_steps(runtime):
        return None
    try:
        return runtime.turn_steps(rec.get('handle') or {'instance': inst}, n)
    except Exception as e:
        return [{'kind': 'note', 'text': f'runtime could not read turn {n}: {e}'}]


def briefs_dir(family_dir):
    return os.path.join(runtime_dir(family_dir), 'briefs')


def _safe(inst):
    return ''.join(c if c.isalnum() or c in '-_.' else '_' for c in inst)


def turn_file(family_dir, inst, n, reply=False):
    return os.path.join(briefs_dir(family_dir), f'{_safe(inst)}-{n}{".reply" if reply else ""}.md')


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            return fh.read()
    except OSError:
        return None


def attach_view(snap, inst, runtime=None, cache_reply=None):
    """-> the conversation with one instance: every turn's text (what the daemon or the console sent) and
    each turn's final message as the runtime reported it. `cache_reply(inst, n, text)` saves a reply the
    first time it is seen (so it reads back after the next turn replaces the runtime's 'last turn')."""
    rec = snap.reg.lookup(inst)    # an archived instance's turns stay readable (R1024c)
    if rec is None:
        return None
    kinds = {1: 'start'}
    times = {1: rec.get('started_t')}
    for e in snap.reg.actions(since_t=rec.get('started_t') or 0):
        if e.get('instance') == inst and e.get('action') == 'send' and e.get('turn'):
            kinds[e['turn']] = e.get('kind')
            times[e['turn']] = e.get('t')
    turn = rec.get('turn') or {}
    saved = _runtime_turns(runtime, rec.get('handle'))
    n_last = max([turn.get('n') or 1] + list(saved))
    running = bool(turn.get('running'))
    live_tele = {}
    if runtime is not None:
        try:
            running = bool(runtime.alive(rec['handle']))
            if not running:
                live_tele = runtime.telemetry(rec['handle']) or {}
        except Exception as e:   # a runtime that can't answer: show the registry's view
            live_tele = {'error': f'runtime: {e}'}
    turns = []
    for n in range(1, n_last + 1):
        sv = saved.get(n) or {}
        sent = _read(turn_file(snap.fdir, inst, n))
        if sent is None:
            sent = sv.get('prompt')
        reply = _read(turn_file(snap.fdir, inst, n, reply=True))
        if reply is None and n == n_last and not running and live_tele.get('result'):
            reply = live_tele['result']
            if cache_reply:
                cache_reply(inst, n, reply)
        if reply is None and sv.get('ended'):
            reply = sv.get('result')
        err = live_tele.get('error') if n == n_last and live_tele.get('ok') is False else None
        if err is None and sv.get('ok') is False:
            err = sv.get('error') or 'failed'
        started, ended = sv.get('started_t') or times.get(n), sv.get('ended_t')
        turns.append({'n': n, 'kind': kinds.get(n, 'turn'), 't': times.get(n) or started, 'sent': sent, 'reply': reply,
                      'running': running and n == n_last, 'error': err, 'cost_usd': sv.get('cost_usd'),
                      'started_t': started, 'ended_t': ended,
                      'secs': (ended - started) if started and ended else None,
                      'audit': turn_audit(runtime, rec.get('handle'), n)})
    return {'id': inst, 'name': rec.get('name'), 'workload': rec['workload'], 'state': rec['state'],
            'running': running, 'context_pct': rec.get('context_pct'), 'cost_usd': rec.get('cost_usd'),
            'turns': turns, 'steps': has_steps(runtime),
            'can_send': runtime is not None and rec['state'] == 'active' and not running}
