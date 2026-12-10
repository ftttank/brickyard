"""R9539 (R9045-4b): what a member token may read of the console's GET replies (MEMBER_GET).

Rule (R9045, knowledge shared-board-options): a member reaches only the board through the host -- cards, their
conversation, claims. Nothing read from or worked out of the plan folder goes out: task_plan.md (the spec's
notes / owns), policy, knowledge, skills (the Playbook menu), the daemon's _runtime text (sessions, instance status
notes, proposals and their reasons, queue reasons built from policy caps), local paths. So each reply is cut to a
whitelist of board fields here; whatever is not listed is dropped (a new field in the owner's reply stays the
owner's until it is added here on purpose). The page (app.js) treats the dropped parts as absent (st.member).
"""

# /api/state: the keys a member gets; the rest (sessions, workloads, attach, reflect, manual, gateway, mcp,
# cooperate, joining) is the owner's
STATE_KEYS = ('family', 'now', 'tasks', 'waiting', 'power', 'families', 'console')
# a task card's claim: the board's claim fields only (status_note is the instance's own _runtime status text,
# activity the daemon registry's)
CLAIM_KEYS = ('by', 'instance', 'instance_name', 'since', 'lease_until', 'eta')
# /api/workloads: the names a member may address a card to (routing), not the spec's notes / owns
TARGET_KEYS = ('name', 'kind', 'executor')
# R10228: of sessions.daemon only what the New task / Quote Model and Effort pickers read (app.js modelOptions /
# effortOptions): model names and effort level names from adapter.json, the account's default model -- no _runtime
# text. The pick is used on the owner's machine only: a member's runner starts with the member's own defaults
# (R12888-1, runner.Repo.own_picks); its sessions column stays memberSessions (st.member).
PICKER_KEYS = ('models', 'model', 'efforts', 'effort_default')


def task(card):
    """One task card of views.tasks: queue (the daemon's why-not-started lines, from policy caps and _runtime)
    and the claim's runtime fields out."""
    c = dict(card, queue=None)
    if c.get('claim'):
        c['claim'] = {k: c['claim'].get(k) for k in CLAIM_KEYS}
    return c


def tasks(reply):
    """GET /api/tasks and /api/state's `tasks`."""
    if not isinstance(reply, dict):
        return reply
    return dict(reply, tasks=[task(c) for c in reply.get('tasks') or []])


def waiting(reply, notices=None):
    """GET /api/waiting and /api/state's `waiting`: only what is a card of the board -- questions no task hosts and
    notices to the user (orphan_notices, they carry `card`). Proposals, held starts, daemon / eta / rewind alerts
    are the daemon's _runtime text. R10192: `notices` = the member's own unread ones (views.orphan_notices for
    their reader), in place of the owner's."""
    rows = (reply or {}).get('items') or []
    if notices is None:
        items = [x for x in rows if x.get('type') == 'question' or (x.get('type') == 'alert' and x.get('card'))]
    else:
        items = [x for x in rows if x.get('type') == 'question'] + [dict(a, type='alert') for a in notices]
    return {'count': sum(1 for x in items if x.get('type') == 'question'), 'items': items}


def workloads(reply):
    """GET /api/workloads: target names for the New task picker."""
    reply = reply or {}
    return {'targets': [{k: t.get(k) for k in TARGET_KEYS} for t in reply.get('targets') or []],
            'known': list(reply.get('known') or []), 'spec_found': bool(reply.get('spec_found'))}


def state(st, member, own=None):
    """/api/state (without `now` too): the family the token is for only (no dir), STATE_KEYS, the member's name.
    R10192: `own` = {tasks, notices} built for the member's own reads (server App.member_own): their Tasks
    (unread / Done, and the family's needs_you count) and notice rows replace the owner's."""
    out = {k: st[k] for k in STATE_KEYS if k in st}
    out['families'] = [dict(f, dir=None, home=False) for f in st.get('families') or [] if f.get('current')]
    if own is not None:
        out['tasks'] = own['tasks']
    if 'tasks' in out:
        out['tasks'] = tasks(out['tasks'])
    if 'waiting' in out:
        out['waiting'] = waiting(out['waiting'], None if own is None else own['notices'])
    # R13527: the picker's number is Needs you + Alerts, both as this member sees them (their own Tasks, R10192,
    # and the cut Alerts list), not the owner's.
    ny = ((out.get('tasks') or {}).get('counts') or {}).get('needs_you', 0) or 0
    al = (out.get('waiting') or {}).get('count', 0) or 0
    out['families'] = [dict(f, needs_you=ny + al, alerts=al) for f in out['families']]
    d = (st.get('sessions') or {}).get('daemon') or {}
    out['sessions'] = {'daemon': {k: d[k] for k in PICKER_KEYS if k in d}}
    out.update(family_dir=None, member=member)
    return out


def card(reply):
    """GET /api/card: its `task` is a task card (R13079), cut like one in /api/tasks."""
    if not isinstance(reply, dict) or not reply.get('task'):
        return reply
    return dict(reply, task=task(reply['task']))


# GET path -> cut of its reply; a MEMBER_GET path not here goes out as is (it holds board fields only:
# /api/titles, /api/route -- workload names and the routing reason, no spec text)
REPLY = {'/api/tasks': tasks, '/api/waiting': waiting, '/api/workloads': workloads, '/api/card': card}


def reply(path, body):
    fn = REPLY.get(path)
    return fn(body) if fn else body
