"""A member's runner works cards over the host console's API (R9163, R9045-1; plan R9045, rule in knowledge
shared-board-options): the board and the daemon stay on the owner's machine, the member's runner (R9045-3) claims
the cards that are theirs, keeps the claim alive with heartbeats, asks and posts through the host, and hands the
card in with the branch and commit it pushed to the host's git service (gitserve; the merge queue takes it from the
member's namespace there, R9045-2, R12044).

Whose card: a card carries `assignee` (Board.post / Board.assign). A member's post from the console is assigned to
them (ui.actions.submit / quote), a card their runner posts too (post below); the owner assigns others
(POST /api/assign). Only that member's runner claims it here; the owner's daemon never dispatches it, except one
posted while the owner had "run by this computer" on for them (`host_run`, R16744: board_base.runner_of, hostrun).

Who calls (R16747): the member's executor, by a token of its own (role executor, `member` is then a board_base.Worker:
the person and the machine, that token's id). A person may have several, on any machine. Their devices' token does
not do this work (boardsvc.who); it only asks for an executor's token (machine, below).

Instances: the runner names its instance (`inst`, INST_RE); the board records it as `m.<member>.<machine>-<inst>`
(instance_of), so a member can never act as the owner's workers or another member, nor one machine of theirs as
another. The claim event carries `member`. Between a member's machines: a card one of them worked on goes on there
while it is online (its commits are there), else on any (claim); a revoked one's cards are given back when another
asks for work (free_gone).

Lease: a member claim lasts lease_s (MEMBER_LEASE_S unless the runner asks for LEASE_MIN..LEASE_MAX) past the
last heartbeat (Board.touch, the alive/ file the owner's workers use too). When heartbeats stop, the board's fold
turns the claim back to open; the card keeps its assignee, so the same member's runner can claim it again and
nobody else does.

Version: every call carries `api` (API_VERSION); another number is refused with 409 and both numbers, so an old
runner stops instead of misreading a changed reply. /api/member/version answers without the check.

Cooperate off (members.cooperate_brief): claims are refused (403); heartbeats, posts and done still work so a
card already taken can be finished.

R9045-4 (`ab` on the member's machine, brickyard.remote): show reads one card as `ab show` prints it, with the
owner's local paths cut out (PATH_RE), plus the few fields the member's machine matches its own knowledge clone
against; done also takes the fields file of a worker (`fields`, result_schema.json), stored like a local `ab done`.
Nothing here reads a plan file (task_plan.md, policy, knowledge, skills): only the board.

The whole `ab` protocol (R14518, api 3, for the executor of R14507 and the remote `ab` in its instances): `items`
is the folded board cut to this member's scope (in_scope) and to ITEM_KEYS, with a seq cursor and a hold, so the
executor sees its cards cancelled, its waits settled by the host daemon (all of core_waits runs on the host) and new
notes; `wait`, `hand_over` (claims from one of the member's instances to another), `note` and `read` are the local
`ab` commands, held to the member's own instances (m.<member>.*) and the cards in their scope. R14595 fits the
executor's port (daemon.boardport.RemoteBoard) to these: `items` also sends the raw events, `deliver` and
`resolve_proc` are Board.hand_over / Board.resolve_proc on the member's own cards, post / note / read without an
instance are the executor's own (m.<member>.executor), and a member's proc: wait is theirs to meet.

The owner's token (R14782, R14508-1; members.OWNER_PREFIX): the same calls with member = OWNER. Its scope is the
whole board and nothing is cut (no path replaced, full rows); its instances keep their own names; claim needs no
cooperate and no assignee (Board.claim still refuses a member's card); done / wait take the owner's own `extra`
(its gittrack merge record) instead of a member delivery. `list` (both) and `call` (owner only: the Board methods
cli.py calls, OWNER_CALLS) complete what the owner's `ab` needs. The calls are served by the board service
(brickyard.boardsvc), its own process; the console forwards /api/member/* to it.

Host status (R9179, R9045-3): `cards` also answers `host` {cooperate, merge: {state, why}} so the member's runner
can tell its member why nothing moves: cooperate off, or the merge queue not landing branches (the owner
terminated the family or its daemon stopped ticking: `stopped`; master fails its own tests: `blocked`).
"""
import json
import os
import re
import threading

from . import members
from .board import (AUTO, CLAIMABLE,DEFAULT_LEASE_S, HUMAN, KINDS, Board, Conflict, _safe, basis_problem,
                    compose_fields, conclusion_problem, deps_done, FIELDS)
from .board_base import (MACHINE_RE, MEMBER_PREFIX, host_member, machine_of, may_modify, member_of_instance,
                         runner_of, runs_for)
from .prompttext import texts

TEXT = texts(__file__)
API_VERSION = 3     # 2 (R9045-4): /api/member/show, `fields` on done; 3 (R14518): items, wait, hand_over, note,
#                     read, heartbeat with `instances`
# R16747: what a member's executor that still works with their device's token is told instead (boardsvc.who), so it
# updates itself as for any newer host (memberhome.API_REFUSED_RE) and then gets its own token. The calls are the
# same, so nobody else's number moved: members' consoles and the owner's `ab` go on. The next API_VERSION is 5.
EXECUTOR_API = 4
INST_RE = re.compile(r'[A-Za-z0-9_-]{1,32}')
MEMBER_LEASE_S = 600
LEASE_MIN, LEASE_MAX = 60, DEFAULT_LEASE_S
BRANCH_RE = re.compile(r'ab/[A-Z]\d+(?:[-/][\w.-]+)?')
SHA_RE = re.compile(r'[0-9a-f]{40}')
# R10241-4: a member card's segments, seconds, in the order they happen. claim_wait_s is the host's (queued ->
# claimed); the rest the remote `ab done` sends: pull_s (clone pull + worktree, by the runner), agent_s (agent start
# -> its `ab done`, cold start included), checks_s (the done checks), push_s (git push of ab/<id>)
TIMING = ('claim_wait_s', 'pull_s', 'agent_s', 'checks_s', 'push_s')


def timing_of(it, sent):
    """-> the `timing` record of a member's done: what its `ab done` sent (known keys, numbers >= 0; anything else
    is dropped: a measurement never refuses a hand-in) plus the host's claim wait."""
    sent = sent if isinstance(sent, dict) else {}
    out = {k: round(float(v), 1) for k, v in sent.items() if k in TIMING[1:]
           and isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 10 ** 7}
    if it.get('claim_t') and it.get('queued_t'):
        out['claim_wait_s'] = round(max(0.0, it['claim_t'] - it['queued_t']), 1)
    return {k: out[k] for k in TIMING if k in out}
POST_KINDS = ('request', 'notice', 'report', 'changed', 'decision')


class MemberApiError(members.MemberError):
    pass


CLOCK = threading.local()   # R14985: .board = the in-process transport's Board clock (a test tick's now); None = time


def _board(fdir):
    """R16669: a shared Board (board.Board): one parse and one replay of the log serve every call."""
    return Board(os.path.join(fdir, '_board'), clock=getattr(CLOCK, 'board', None), shared=True)


def version():
    from . import __version__
    return {'api': API_VERSION, 'version': __version__, 'machine_tokens': True}     # R16747: memberhome.own_token


def finishing(fdir, member):
    """R16747: has an executor that still uses member `member`'s device token an instance at work? Its instances name
    no machine, and only its own heartbeats keep them alive: once it is idle this is over for good, since no card is
    claimed that way any more."""
    b = _board(fdir)
    since = b.clock() - MEMBER_LEASE_S
    return any(t >= since and runs_for(n, str(member)) for n, t in b.alive().items())


def refuse_device(body):
    """R16747: an executor's call with a device's token. 'this host speaks api N' is for an executor from before
    machine tokens (memberhome.API_REFUSED_RE)."""
    raise MemberApiError(f'client api {(body or {}).get("api")!r}, this host speaks api {EXECUTOR_API} to a member\'s '
                         'executor: it works with a machine token of its own, this is a device\'s token. Update '
                         'brickyard on that machine and start its executor: it gets its token by itself', 409)


def check_api(body):
    got = body.get('api')
    if got != API_VERSION:     # 'this host speaks api N' is read by memberhome.API_REFUSED_RE (R10306-3): keep it
        raise MemberApiError(TEXT('api.other', got=repr(got), api=API_VERSION, version=version()["version"]), 409)


OWNER = members.OWNER         # R14782: the owner's token: whole board, nothing cut, its own instance names
OWNER_INST_RE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:@-]{0,79}')


def is_owner(member):
    return member == OWNER


def instance_of(member, inst):
    if is_owner(member):     # R14782: the owner's instances keep their own names (never a member's m.<name>.*)
        if not isinstance(inst, str) or not OWNER_INST_RE.fullmatch(inst) or inst.startswith('m.'):
            raise MemberApiError('instance: the name of the owner\'s instance (not m.<member>.*)', 400)
        return inst
    if not isinstance(inst, str) or not INST_RE.fullmatch(inst):
        raise MemberApiError('instance: letters, digits, _ - (1..32), named by the runner', 400)
    machine = getattr(member, 'machine', None)
    if not machine and MACHINE_RE.match(inst):      # R16747: a caller without a machine never names one
        raise MemberApiError('instance: this name belongs to an executor with a token of its own', 400)
    return f'm.{_safe(member)}.{machine}-{inst}' if machine else f'm.{_safe(member)}.{inst}'


def _item(items, item_id):
    it = items.get(str(item_id or '').strip().upper())
    if it is None:
        raise MemberApiError(TEXT('item.none', item_id=item_id), 404)
    return it


def _row(it):
    """R12888-1 (R12926): no model / effort -- they are each person's own setting, not project state: the
    owner's pick on a card applies on the owner's machine only, a member's runner uses the member's defaults."""
    return {k: it.get(k) for k in ('id', 'kind', 'to', 'title', 'body', 'state', 'instance', 'lease_until',
                                   'modify', 'parent')}


def merge_state(fdir, items):
    """R9179: -> {'state': running|stopped|blocked, 'why'} of the owner's merge queue, for a member's runner.
    R16142: stopped when no process holds the daemon's run.lock (daemon_running), not by how long since a tick."""
    from .daemon import power
    from .daemon.registry import Registry, daemon_running
    if power.is_shutdown(fdir):
        return {'state': 'stopped', 'why': 'the owner terminated the family: nothing merges until they start it'}
    if not daemon_running(fdir):
        return {'state': 'stopped', 'why': "the owner's daemon is not running: branches wait to be merged"}
    data = Registry(fdir).data
    broken = [e.get('item') for e in (data.get('base_broken') or {}).values()
              if isinstance(e, dict) and (items.get(e.get('item')) or {}).get('state') not in (None, 'done', 'cancelled')]
    if broken:
        return {'state': 'blocked', 'why': 'master fails its own tests; merges wait for ' + ', '.join(broken)}
    return {'state': 'running', 'why': ''}


def cards(fdir, member):
    """-> {'ready': open cards assigned to this member whose deps are done, 'held': the ones this executor holds}."""
    b = _board(fdir)
    items = b.fold()
    if free_gone(fdir, member, b, items):
        items = b.fold()
    mine = [it for it in items.values() if runner_of(it) == member and it['kind'] in CLAIMABLE]
    ready = [_row(it) for it in sorted(mine, key=lambda i: i['seq'])
             if it['state'] == 'open' and deps_done(it, items)]
    held = [_row(it) for it in mine if it['state'] == 'claimed' and runs_for(it.get('instance'), member)]
    host = {'cooperate': bool(members.cooperate_brief(fdir).get('enabled')), 'merge': merge_state(fdir, items)}
    # R14531: `member` = whose token this is (the executor's RemoteBoard.member: it starts cards assigned to them);
    # R16747: `machine` = this executor's part of its instances' names (None: the caller has no token of its own)
    return {'ready': ready, 'held': held, 'host': host, 'member': member,
            'machine': getattr(member, 'machine', None)}


def free_gone(fdir, member, b, items):
    """R16747: the cards a revoked machine of this member's holds go back to open when another of their executors asks
    for work: what it was working on, without waiting for the lease, and a wait only that machine could meet (a
    process there, its restart), which nothing else would ever end. Its other waits go on: the host settles those.
    -> the ids."""
    if not getattr(member, 'machine', None):
        return []
    live, out = members.machines(fdir, member), []
    for it in items.values():
        w = it.get('waiting') or {}
        inst = w.get('instance') or it.get('instance')
        if it['state'] != 'claimed' or member_of_instance(inst) != _safe(member) \
                or machine_of(inst) in live | {None}:
            continue
        if w and not any(x.startswith('proc:') or x == 'restart:daemon' for x in w.get('on') or ()
                         if x not in (w.get('resolved') or ())):
            continue

        def same(now, i=it['id'], inst=inst, t=w.get('t')):
            x = now.get(i) or {}
            ww = x.get('waiting') or {}
            if x.get('state') != 'claimed' or (ww.get('instance') or x.get('instance')) != inst or ww.get('t') != t:
                raise Conflict(f'{i} moved on')
        try:
            b.append({'op': 'release', 'id': it['id'], 'instance': AUTO, 'drop_wait': True}, same)
        except Conflict:
            continue
        b.note(it['id'], TEXT('revoked'), instance=AUTO)
        out.append(it['id'])
    return out


HOLD_MAX_S = 25      # R10318: longest a held /api/member/cards waits (under common proxy idle timeouts)
HOLD_POLL_S = 0.5    # how often the held call reads the poke token (the daemon's poke_poll)


def hold_s(body):
    """R10318: the `hold_s` a runner asks for on /api/member/cards, clamped to 0..HOLD_MAX_S (0/absent: answer now)."""
    v = body.get('hold_s')
    if v is None:
        return 0
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise MemberApiError('hold_s: seconds to hold the call while nothing is ready (number)', 400)
    return max(0, min(HOLD_MAX_S, v))


def code_head(fdir, family=None):
    """R14214 (R14137 P7): -> the sha of the branch members clone from the host's git service (gitserve.code_repo:
    the family's code repository and base), None without one. A runner whose clone is on another HEAD pulls it and
    restarts on it when no card is in hand, instead of pulling every update_s to find out."""
    from . import gitserve
    try:
        got = gitserve.code_repo(fdir, family)
    except Exception:       # a policy it cannot read: no head, the runner keeps its own update check
        return None
    if not got:
        return None
    rc, sha = gitserve._git(got[0], 'rev-parse', '--verify', '-q', f'refs/heads/{got[1]}^{{commit}}')
    return sha if rc == 0 and re.fullmatch(r'[0-9a-f]{40}', sha or '') else None


def held_cards(fdir, member, body, lock, clock=None, nap=None, family=None):
    """R10318 (R10241-1): /api/member/cards that, asked with `hold_s`, holds the call until a card is ready for
    this member or hold_s ran out, so a runner claims a new card about a second after it is posted instead of at
    its next poll. It wakes on the board's poke token, the one the owner's daemon reads (board_base.POKE_OPS:
    post, assign, release, done ... advance it); a lease that runs out moves no token: the hold's end covers it.
    Each look is `cards` under `lock` (the family lock); the wait itself holds no lock. The reply carries
    `hold_s` only when held, so a runner knows this host holds (an older host answers at once without it).
    R14214: while cooperate is off a ready card does not end the hold (the runner could not claim it: it would ask
    again at once and spin); the reply's host.code is code_head, so the runner learns of new code without pulling."""
    import time
    from .board_base import read_poke
    clock, nap = clock or time.monotonic, nap or time.sleep
    wait = hold_s(body)
    root = os.path.join(fdir, '_board')
    end = clock() + wait
    while True:
        token = read_poke(root)        # read before the look: a post between the two still wakes the wait
        with lock:
            res = handle('/api/member/cards', fdir, member, body)
        if not wait or (res['ready'] and res['host']['cooperate']) or clock() >= end:
            res['host']['code'] = code_head(fdir, family)
            return dict(res, hold_s=wait) if wait else res
        while read_poke(root) == token and clock() < end:
            nap(HOLD_POLL_S)


def owner_claim(fdir, body):
    """R14782: the owner's `ab claim` over the service: Board.claim as cli.py calls it (workload `as`, default the
    card's `to`; lease_s default the board's; `steal` = expect claimed; `extra` the claim's git record). Board.claim
    itself refuses a member's card (it needs that member)."""
    instance = instance_of(OWNER, body.get('instance'))
    lease = body.get('lease_s') or DEFAULT_LEASE_S
    if not isinstance(lease, int) or isinstance(lease, bool) or lease <= 0:
        raise MemberApiError('lease_s: whole seconds > 0', 400)
    b = _board(fdir)
    it = _item(b.fold(), body.get('id'))
    extra = body.get('extra')
    ev = b.claim(it['id'], body.get('as') or it['to'], instance, lease,
                 'claimed' if body.get('steal') else 'open', extra if isinstance(extra, dict) else None)
    got = b.fold()[it['id']]
    return {'id': it['id'], 'instance': instance, 'lease_s': lease, 'lease_until': got.get('lease_until'),
            'card': _row(got), 'seq': ev['seq']}


def claim(fdir, member, item_id, inst, lease_s=None):
    if not members.cooperate_brief(fdir).get('enabled'):
        raise MemberApiError('cooperate is off on this board: the owner has to switch it on before you claim', 403)
    instance = instance_of(member, inst)
    lease = MEMBER_LEASE_S if lease_s is None else lease_s
    if not isinstance(lease, int) or isinstance(lease, bool) or not LEASE_MIN <= lease <= LEASE_MAX:
        raise MemberApiError(f'lease_s: a whole number of seconds, {LEASE_MIN}..{LEASE_MAX}', 400)
    b = _board(fdir)
    items = b.fold()
    it = _item(items, item_id)
    if it.get('assignee') != member:
        raise MemberApiError(f'{it["id"]} is not yours: a member claims only the cards they posted or the owner '
                             'assigned to them', 403)
    if host_member(it):
        raise Conflict(f'{it["id"]} is worked by the owner\'s computer for you, not by your runner')     # R16744
    home = machine_of(it.get('last_instance'))
    if home and home != getattr(member, 'machine', None) and members.machine_online(fdir, member, home, b.clock()):
        raise Conflict(f'{it["id"]} was worked on by another executor of yours that is online: it goes on there, '
                       'where its commits are')     # R16747
    if may_modify(it):      # R16255: the plan's branch is there before the member's machine fetches it
        card_base(fdir, items, it)
    b.claim(it['id'], it['to'], instance, lease, extra={'member': member})
    b.touch(instance)
    got = b.fold()[it['id']]
    return {'id': it['id'], 'instance': instance, 'lease_s': lease, 'lease_until': got.get('lease_until'),
            'card': _row(got)}


HEARTBEAT_MAX = 64     # instances one heartbeat renews (an executor's whole set)


def heartbeat(fdir, member, body):
    """Renew every claim these instances hold: `instance` (one) or R14518 `instances` (an executor renews all of
    its instances in one call); -> the cards they hold (an expired one is no longer listed), each row with its
    `instance`."""
    names = body.get('instances')
    if names is None:
        names = [body.get('instance')]
    if not isinstance(names, list) or not names or len(names) > HEARTBEAT_MAX:
        raise MemberApiError(f'instances: a list of 1..{HEARTBEAT_MAX} instance names', 400)
    insts = list(dict.fromkeys(instance_of(member, n) for n in names))
    b = _board(fdir)
    for instance in insts:
        b.touch(instance)
    held = [_row(it) for it in b.fold().values() if it['state'] == 'claimed' and it.get('instance') in insts]
    out = {'instances': insts, 'held': held}
    if len(insts) == 1 and body.get('instances') is None:
        out['instance'] = insts[0]
    return out


def release(fdir, member, item_id, inst):
    instance = instance_of(member, inst)
    b = _board(fdir)
    it = _item(b.fold(), item_id)
    b.release(it['id'], instance)
    return {'id': it['id']}


def _held(items, instance, item_id):
    it = _item(items, item_id)
    if it['state'] != 'claimed' or it.get('instance') != instance:
        raise Conflict(TEXT('held.not', id=it["id"], instance=instance, state=it["state"],
                            holder=it.get("instance")))
    return it


def done(fdir, member, body):
    """Hand a held card in. body: id, instance, conclusion, result, the record fields (board_text.FIELDS), and
    branch + commit when the work is code: the branch pushed to the host's git service (ab/R<id>) and its full 40-char sha.
    The record lands on the done event as `delivery` {member, branch, commit}; the merge queue reads it (R9045-2).
    R12075: `knowledge_delivery` {branch: ab/<id>, commit} when the member pushed knowledge to the host's knowledge repository
    (gitserve, their namespace): it becomes the card's card/<id> branch (knowtrees.take_member), merged into the
    knowledge repository when the card takes effect, as a host card's is."""
    instance = instance_of(member, body.get('instance'))
    b = _board(fdir)
    items = b.fold()
    it = _held(items, instance, body.get('id'))
    fields = body.get('fields')
    if fields is not None:      # R9045-4: a worker's fields file (the member's `ab done --fields-file`)
        from . import result_schema
        from .board_text import norm_fields
        bad = result_schema.validate(fields) if isinstance(fields, dict) else \
            [('fields', TEXT('fields.no-object'))]
        if bad:
            raise MemberApiError(TEXT('fields.bad', field=bad[0][0], why=bad[0][1]), 400)
        fields = norm_fields(fields)
        conclusion = ' '.join(fields['conclusion'].split())
        bad = conclusion_problem(conclusion)
        if bad:
            raise MemberApiError(TEXT('done.conclusion', why=bad), 400)
        extra = {'fields': fields}
    else:
        conclusion = str(body.get('conclusion') or '').strip()
        bad = conclusion_problem(conclusion)
        if bad:
            raise MemberApiError(TEXT('done.conclusion', why=bad), 400)
        basis = str(body.get('basis') or '').strip()
        bad = basis_problem(basis)
        if bad:
            raise MemberApiError(TEXT('done.basis', why=bad), 400)
        extra = {'conclusion': conclusion, 'basis': basis}
    if is_owner(member):    # R14782: the owner's merge record is its own `ab done`'s (gittrack), sent in `extra`
        more = body.get('extra')
        extra.update({k: v for k, v in (more if isinstance(more, dict) else {}).items() if k not in extra})
    else:
        extra.update(delivery_of(fdir, member, it, body.get('branch'), body.get('commit'), items))
    know = body.get('knowledge_delivery') if not is_owner(member) else None       # not `knowledge`: that is the result field of the same name
    if know is not None:
        if not (isinstance(know, dict) and know.get('branch') == f'ab/{it["id"]}'
                and isinstance(know.get('commit'), str) and SHA_RE.fullmatch(know['commit'].lower())):
            raise MemberApiError(TEXT('done.knowledge-delivery', id=it["id"]), 400)
    timing = timing_of(it, body.get('timing'))
    if timing:
        extra['timing'] = timing
    out = {'id': it['id']}
    if know is not None:       # R12075: before the done event, so the daemon finds card/<id> when it takes effect
        from . import gitserve
        from .daemon import knowtrees
        ns = gitserve.namespace(member)
        try:
            out['knowledge_delivery'] = knowtrees.take_member(fdir, it['id'], ns, know['commit'])
        except ValueError as e:
            raise MemberApiError(TEXT('done.knowledge', e=e), 400)
        if out['knowledge_delivery'] == 'conflict':
            b.post('request', it['to'], 'daemon', TEXT('done.knowledge-conflict', id=it["id"]),
                   knowtrees.member_conflict_body(it['id'], ns), refs=[it['id']], modify=False)
    if fields is not None:
        ev = b.done(it['id'], instance, None, bool(body.get('force')) and is_owner(member), extra=extra)
        return dict(out, seq=ev['seq'], delivery=extra.get('delivery'))
    result = compose_fields(str(body.get('result') or ''), {k: body.get(k) or '' for k in FIELDS}, conclusion)
    ev = b.done(it['id'], instance, result, extra=extra)
    return dict(out, seq=ev['seq'], delivery=extra.get('delivery'))


# R9045-4: an absolute path on the owner's machine (C:\..., C:/..., \\share\..., /Users/..., /home/...): a member
# sees none (server.member_view cuts the state's too); the card text keeps the words around it
PATH_RE = re.compile(r'(?<![\w/\\])(?:[A-Za-z]:[\\/]|\\\\[\w.$-]|/(?:Users|home|root|mnt|srv|opt|var|tmp)/)'
                     r'[^\s\'"`<>|*?]*')
HOST_PATH = '<host path>'
# what the member's machine needs of a card besides its text: knowhints.score (title, body, refs) and the
# `ab done` checks (records_in_answer: the user's own words, notes from the user)
SHOW_KEYS = ('id', 'kind', 'to', 'from', 'state', 'title', 'body', 'parent', 'refs', 'after', 'children',
             'modify', 'discuss', 'assignee', 'instance', 'member')


def no_paths(text):
    return PATH_RE.sub(HOST_PATH, text or '')


def show(fdir, member, item_id):
    """R9045-4: -> {'id', 'text': `ab show <id>` as the owner's machine prints it, no local paths; 'item': the
    card's SHOW_KEYS (strings without local paths) and the user's notes}. R16747: a card in the member's scope (the
    member reads the rest in their console); no plan file is read."""
    from .itemview import item_lines
    items = _board(fdir).fold()
    it = _item(items, item_id)
    if is_owner(member):     # R14782: the owner reads the whole card, paths and all
        return {'id': it['id'], 'text': '\n'.join(item_lines(it, items)), 'item': it}
    if it['id'] not in in_scope(items, member):
        raise MemberApiError(TEXT('show.scope', id=it["id"]), 403)
    out = {}
    for k in SHOW_KEYS:
        v = it.get(k)
        if v is not None:
            out[k] = no_paths(v) if isinstance(v, str) else v
    out['notes'] = [{'from': n.get('from'), 'text': no_paths(n.get('text') or '')}
                    for n in it.get('notes') or () if n.get('from') in HUMAN]
    return {'id': it['id'], 'text': no_paths('\n'.join(item_lines(it, items, viewer=member))), 'item': out}


def delivery_of(fdir, member, it, branch, commit, items):
    """-> the event fields of a hand-in's card branch: {} without one, else `delivery` {member, branch, commit} and
    a pending `merge` record (merge_record). `done` takes one; R14600: so does a `wait` on a restart (wait)."""
    if not (branch or commit):
        return {}
    if not members.settings(fdir, member)['can_code']:      # R16744 (R16155-1)
        raise MemberApiError(TEXT('delivery.no-code', id=it["id"], no_code=no_code()), 403)
    if not (isinstance(branch, str) and BRANCH_RE.fullmatch(branch)):
        raise MemberApiError(TEXT('delivery.branch'), 400)
    if not branch.startswith(f'ab/{it["id"]}') or branch[len(it['id']) + 3:][:1] not in ('', '-', '/'):
        raise MemberApiError(TEXT('delivery.other-card', branch=branch, id=it["id"]), 400)
    if not (isinstance(commit, str) and SHA_RE.fullmatch(commit.lower())):
        raise MemberApiError(TEXT('delivery.commit'), 400)
    return {'delivery': {'member': member, 'branch': branch, 'commit': commit.lower()},
            'merge': merge_record(fdir, it, branch, commit.lower(), items)}


def no_code():
    return TEXT('no-code')


def plan_finder(pol, items):
    """R16255: -> a function: card id -> the plan card id whose branch that card starts from and lands in
    (plans.card_plan, the host's own rule), None for a card on base or with the policy `plan_branches` off."""
    from . import plans
    if not pol.get('plan_branches'):
        return lambda iid: None
    return lambda iid: plans.card_plan(items, iid)


def card_base(fdir, items, it):
    """R16255: -> (the worktrees config of card `it`'s workload or None, the branch the card lands in): its plan's
    plan/<P>, made from the configured base when it is not there yet, else that base."""
    from . import plans
    from .daemon import worktrees
    from .daemon.policy import load_policy, read_policy_raw
    pol, raw = load_policy(fdir), read_policy_raw(fdir)
    cfg = worktrees.config(pol, raw if isinstance(raw, dict) else {}, it['to'])
    if not cfg:
        return None, None
    plan = plan_finder(pol, items)(it['id'])
    if not plan:
        return cfg, cfg['base']
    try:
        return cfg, plans.ensure_branch(cfg['repo'], plan, cfg['base'], run=worktrees.git)
    except RuntimeError as e:
        raise MemberApiError(no_paths(f'{it["id"]}: the host could not make the branch of plan {plan}: {e}'), 503)


def merge_record(fdir, it, branch, commit, items):
    """R9045-2: the done event's `merge` record for a member's branch: the card is "delivered, awaiting merge"
    (as an owner's worker's card on its worktree branch, gittrack.merge_record) and the daemon's merge queue
    fetches it (core.delivery_candidates). The repo and base are the card's workload's (policy `worktrees`;
    R16255: the base of a plan's card is the plan's branch, card_base); a card whose workload has no code repo here
    has nothing to merge into: refused."""
    from .daemon import worktrees
    cfg, base = card_base(fdir, items, it)
    if not cfg:
        raise MemberApiError(TEXT('merge.no-repo', id=it["id"], to=it["to"]), 400)
    return {'repo': worktrees._posix(cfg['repo']), 'base': base, 'branch': branch, 'shas': [commit],
            'member': it.get('assignee')}


EXECUTOR_INST = 'executor'     # R14595: the poster name (m.<member>.executor) of what the executor posts itself
POST_TYPES = ('handoff',)      # R14595: the `type`s a member may post (handoff.MARK, the executor's hand-offs)


def _post_from(items, member, frm):
    """R14595: the `from` of a post by the member's executor itself (no instance): 'daemon', or a workload one of
    the member's cards is addressed to (a hand-off note is posted as its workload); never a person."""
    frm = str(frm or '').strip()
    if frm and frm != 'daemon' and frm not in HUMAN and any(
            items[i]['to'] == frm for i in in_scope(items, member)):
        return frm
    return 'daemon'


def _post_parent(items, member, parent):
    """R16636 (R16088-1): -> the id of the card a member's post hangs under (None: none given). A child's result goes
    into its parent's thread, which whoever works the parent reads, so it must be the member's own: assigned to them
    or posted by their instances. Narrower than in_scope on purpose: that also holds the owner's cards under a
    member's card, and cards the member's runner once claimed that the owner has since taken back."""
    if not parent:
        return None
    it = _item(items, parent)
    if it.get('assignee') != member and not _mine(member, it.get('poster')):
        raise MemberApiError(TEXT('post.parent', id=it["id"]), 403)
    return it['id']


def post(fdir, member, body):
    """A card or a question from a member's runner, posted as the workload of the card its instance holds (so it
    inherits that card's modify / discuss like any worker's post). A claimable card to a workload is assigned to
    the member (it runs on their runner); a question to the user goes to the owner's board as usual.
    R14595: without `instance` it is the member's executor's own post (a notice to the user, the cancelled
    branch question with options, a hand-off note `type` handoff): poster m.<member>.executor, `from` as
    _post_from; -> {id, to, assignee, seq, ts} (handoff.write_handoff reads seq and ts).
    `parent`: one of the member's own cards only (_post_parent)."""
    b = _board(fdir)
    items = b.fold()
    if is_owner(member):
        return owner_post(b, body)
    typ = body.get('type') or None
    if typ is not None and typ not in POST_TYPES:
        raise MemberApiError(TEXT('post.type', types=", ".join(POST_TYPES)), 400)
    if body.get('instance') is None:
        instance = instance_of(member, EXECUTOR_INST)
        frm = _post_from(items, member, body.get('from'))
    else:
        instance = instance_of(member, body.get('instance'))
        held = [i for i in items.values() if i['state'] == 'claimed' and i.get('instance') == instance]
        if held:
            frm = held[0]['to']
        elif typ == 'handoff':     # the executor's hand-off note of an instance that released its cards for it
            frm = _post_from(items, member, body.get('from'))
        else:
            raise Conflict(TEXT('post.no-card', instance=instance))
    kind, to = body.get('kind') or 'request', str(body.get('to') or '').strip()
    if kind not in POST_KINDS or kind not in KINDS:
        raise MemberApiError(TEXT('post.kind', kinds=", ".join(POST_KINDS)), 400)
    if not to:
        raise MemberApiError(TEXT('post.to'), 400)
    lists = {}
    for k in ('after', 'refs'):
        v = body.get(k) or []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise MemberApiError(TEXT('post.ids', k=k), 400)
        lists[k] = v
    opts = body.get('options') or []
    if not isinstance(opts, list) or not all(isinstance(o, dict) for o in opts):
        raise MemberApiError(TEXT('post.options'), 400)
    ev = b.post(kind, to, frm, str(body.get('title') or ''), str(body.get('body') or ''),
                lists['after'], lists['refs'], instance, False, typ, False, opts, body.get('recommend'),
                _post_parent(items, member, body.get('parent')), trigger={'member': member},
                assignee=member if to not in HUMAN else None)
    return {'id': ev['id'], 'to': to, 'assignee': ev.get('assignee'), 'seq': ev['seq'], 'ts': ev.get('ts')}


OWNER_POST_KEYS = ('urgent', 'type', 'wait', 'options', 'recommend', 'parent', 'origin', 'modify', 'cross_family',
                   'discuss', 'touches', 'needs_changes', 'hands_over')


def owner_post(b, body):
    """R14782: the owner's `ab post` over the service: Board.post as cli.py calls it (`from` = the poster workload,
    `instance` optional), no assignee and no member trigger."""
    kind, to, frm = body.get('kind') or 'request', str(body.get('to') or '').strip(), body.get('from')
    if kind not in KINDS:
        raise MemberApiError(f'kind: one of {", ".join(KINDS)}', 400)
    if not to or not isinstance(frm, str) or not frm.strip():
        raise MemberApiError('to and from: the workloads (or user) it goes to and comes from', 400)
    inst = body.get('instance')
    kw = {k: body[k] for k in OWNER_POST_KEYS if body.get(k) is not None}
    ev = b.post(kind, to, frm.strip(), str(body.get('title') or ''), str(body.get('body') or ''),
                list(body.get('after') or ()), list(body.get('refs') or ()),
                instance_of(OWNER, inst) if inst is not None else None, **kw)
    return {'id': ev['id'], 'to': to, 'assignee': ev.get('assignee'), 'seq': ev['seq'], 'ts': ev.get('ts')}


# ---------------------------------------------------------------- R14518: the rest of the `ab` protocol

# what a member's executor reads of a card in `items` (like ui.memberview, a whitelist: a field the board adds later
# stays the owner's until it is listed here). Not: poster (the owner's instance names), model / effort / runs (each
# person's own setting, R12888-1), trigger, route, origin, git_base, commits, merge, fields, readers, given.
ITEM_KEYS = ('id', 'kind', 'type', 'to', 'from', 'state', 'title', 'body', 'parent', 'refs', 'after', 'children',
             'modify', 'discuss', 'needs_changes', 'assignee', 'host_run', 'asks', 'instance', 'member', 'lease_until', 'seq', 'updated',
             't', 'closed_t', 'result', 'options', 'recommend', 'delivered_to', 'resumed_answers',
             # R14595: core_wakes.wakes reads both (a question asked with --wait; a workload that read the answer)
             'wait', 'readers')
WAIT_KEYS = ('on', 'pending', 'resolved', 'resume', 't', 'deadline_s', 'instance')
NOTE_KEYS = ('seq', 't', 'from', 'text', 'child', 'member')     # member: whose words it is (R16637)
# R14595: the raw events `items` sends (core_wakes.wakes tells whom to wake from the events after a workload's seq:
# done / cancel / note on a question, their text, who wrote them); same whitelist rule as ITEM_KEYS
EVENT_KEYS = ('seq', 't', 'op', 'id', 'kind', 'type', 'to', 'from', 'by', 'instance', 'title', 'text', 'result',
              'fields', 'reason', 'child', 'on', 'via', 'state', 'parent')
# R14600: what the executor reads of a card's merge record (not repo: a host path): its restart wait's progress
MERGE_KEYS = ('state', 'landed', 'branch')


def _mine(member, instance):
    """One of this person's instances, on any machine of theirs (what they see; to act for one: runs_for)."""
    return isinstance(instance, str) and member_of_instance(instance) == _safe(member)


def _own_card(it, member):
    w = it.get('waiting') or {}
    from .membertext import posted_by
    return (it.get('assignee') == member or it.get('member') == member
            or (it.get('asks') and posted_by(it) == member)     # R16744: a question asked by an instance run for them
            or any(_mine(member, x) for x in (it.get('poster'), it.get('instance'), w.get('instance'))))


def in_scope(items, member):
    """R14518: -> the ids a member's executor sees and may note / read: the cards assigned to them, claimed by their
    runner, or posted / held / waited on by one of their instances (m.<member>.*; their questions to the user and
    the answers on them included), and the children of those cards."""
    if is_owner(member):     # R14782: the owner's scope is the whole board
        return set(items)
    own = {i for i, it in items.items() if _own_card(it, member)}
    return own | {i for i, it in items.items() if it.get('parent') in own}


def _clean(v):
    if isinstance(v, str):
        return no_paths(v)
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    return v


def item_view(it):
    """One card as `items` sends it: ITEM_KEYS, waiting / notes / child results cut to their keys, no local path."""
    out = {k: _clean(it.get(k)) for k in ITEM_KEYS if it.get(k) is not None}
    out.setdefault('updated', it.get('seq'))
    w = it.get('waiting')
    out['waiting'] = {k: _clean(w.get(k)) for k in WAIT_KEYS if k in w} if w else None
    m = it.get('merge')
    if isinstance(m, dict):
        out['merge'] = {k: m[k] for k in MERGE_KEYS if m.get(k) is not None}
    for k in ('notes', 'child_results'):
        out[k] = [{f: _clean(n.get(f)) for f in NOTE_KEYS if n.get(f) is not None} for n in it.get(k) or ()]
    return out


def event_view(e):
    """R14595: one raw event as `items` sends it: EVENT_KEYS, no local path."""
    return {k: _clean(e[k]) for k in EVENT_KEYS if e.get(k) is not None}


_ITEMS_SEEN = {}     # board root -> (board.jsonl stamp, its last seq) at the last items reply


def items_view(fdir, member, body):
    """R14518: /api/member/items {since?}: the cards in this member's scope changed after seq `since` (all of them
    without it), oldest change first, and `seq` = the board's last seq, the next call's `since`. A claim whose lease
    ran out changes the fold without an event: the heartbeat reply (held) tells the executor of that.
    R14595: also `events`, the raw events after `since` on those cards (event_view), oldest first: the executor's
    wakes() judges from them, as the owner's daemon does from the board's."""
    since = body.get('since') or 0
    if not isinstance(since, int) or isinstance(since, bool) or since < 0:
        raise MemberApiError('since: the `seq` of the last items reply (a whole number)', 400)
    b = _board(fdir)
    # R14993: a caller already at the board's last seq while board.jsonl is unchanged gets the empty reply without a
    # replay of the whole board (the console's mirror asks on every /api/state)
    stamp = _log_stamp(b.root)
    seen = _ITEMS_SEEN.get(b.root)
    if stamp is not None and seen and seen[0] == stamp and since >= seen[1]:
        return {'seq': seen[1], 'items': [], 'events': []}
    evs = b.events()
    items = b.fold(evs)
    if stamp is not None:
        _ITEMS_SEEN[b.root] = (stamp, b.last_seq(evs))
    scope = in_scope(items, member)
    rows = [items[i] for i in scope if (items[i].get('updated') or items[i]['seq']) > since]
    rows.sort(key=lambda it: it.get('updated') or it['seq'])
    events = [event_view(e) for e in evs if e.get('seq', 0) > since and e.get('id') in scope]
    if is_owner(member):     # R14782: nothing cut for the owner
        new = [e for e in evs if e.get('seq', 0) > since and e.get('id') in scope]
        # R14985: and every card the fold changes without an `updated` of its own: one an event after `since`
        # touched (a `ran` record), a claim (its lease_until moves with its instance's activity) or one whose lease
        # ran out (expired_from) -- so a caller that keeps the rows (boardport.RemoteBoard) has the fold as it is now
        if since:
            touched = {e.get('id') for e in new}
            got = {it['id'] for it in rows}
            rows += sorted((items[i] for i in scope if i not in got and (
                i in touched or items[i]['state'] == 'claimed' or items[i].get('expired_from'))),
                key=lambda it: it.get('updated') or it['seq'])
        return {'seq': b.last_seq(evs), 'items': rows, 'events': new if body.get('events', True) else []}
    # R16255: a plan's card says which plan (its claim sends the row again, so the executor reads it fresh)
    from .daemon.policy import load_policy
    plan_of = plan_finder(load_policy(fdir) if rows else {}, items)
    out = []
    for it in rows:
        row, plan = item_view(it), plan_of(it['id'])
        out.append(dict(row, plan=plan) if plan else row)
    return {'seq': b.last_seq(evs), 'items': out, 'events': events}


def _log_stamp(root):
    try:
        st = os.stat(os.path.join(root, 'board.jsonl'))
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def code_tip(fdir, family=None):
    """R18251: -> a callable giving the commit of the branch members clone as its ref file has it ('' none): cheap
    enough for every look of a held call, where code_head (a git process) is not. Only a change of it counts."""
    from . import gitserve
    from .daemon.clocks import read_head
    try:
        got = gitserve.code_repo(fdir, family)
    except Exception:       # as code_head
        got = None
    return (lambda: read_head(got[0], f'refs/heads/{got[1]}')) if got else (lambda: '')


def held_items(fdir, member, body, lock, clock=None, nap=None, family=None):
    """R14518: /api/member/items with `hold_s` (as held_cards, R10318): held until a card in scope changed after
    `since` or hold_s ran out. It wakes on any write to board.jsonl (a note moves no poke token, and the executor
    has to see notes); each look runs under the family lock, the wait between looks holds none. The reply echoes
    `hold_s` when held.
    R18251: with `code` (the program the caller last heard of, '' none) the reply carries host.code (code_head) and
    the hold also ends when that is another one: a merge landed. An executor's held call also frees what a revoked
    machine of theirs held (free_gone), as `cards` does."""
    import time
    clock, nap = clock or time.monotonic, nap or time.sleep
    wait = hold_s(body)
    known = body.get('code')
    if known is not None and not isinstance(known, str):
        raise MemberApiError('code: the host.code of the last reply (a string)', 400)   # not-prompt: the executor
    root = os.path.join(fdir, '_board')
    tip = code_tip(fdir, family) if known is not None else (lambda: '')
    end = clock() + wait
    to_free = bool(wait and getattr(member, 'machine', None))
    at, code = None, None
    while True:
        stamp, now_at = _log_stamp(root), tip()     # before the look: a write between the two still wakes the wait
        with lock:
            res = handle('/api/member/items', fdir, member, body)
            if to_free:
                to_free = False
                b = _board(fdir)
                if free_gone(fdir, member, b, b.fold()):
                    continue
        if known is not None:
            if now_at != at:
                at, code = now_at, code_head(fdir, family)
            res = dict(res, host={'code': code})
        if not wait or res['items'] or (known is not None and (code or '') != known) or clock() >= end:
            return dict(res, hold_s=wait) if wait else res
        while _log_stamp(root) == stamp and tip() == now_at and clock() < end:
            nap(HOLD_POLL_S)


def watch_stamp(fdir):
    """R14997 (R14510-3): one string that moves on every write to the board's files (board.jsonl, snapshot.json:
    a post, a claim, a note, a done, a compaction) -- what an open console page may have to read again."""
    root = os.path.join(fdir, '_board')
    out = []
    for name in ('board.jsonl', 'snapshot.json'):
        try:
            st = os.stat(os.path.join(root, name))
            out.append(f'{st.st_mtime_ns}.{st.st_size}')
        except OSError:
            out.append('-')
    return '/'.join(out)


def watch_view(fdir, member, body):
    """R14997: /api/member/watch {since?, hold_s?} -> {stamp}: the console's change subscription (ui/push.py). No
    card is in the reply, so a member's watch tells them only that the board moved; they read what they may see with
    /api/member/view. Unheld (no hold_s) it answers at once: the console's first call proves the service is there.
    R15248 (R14993-C): an unheld call of the owner also carries `last_used` (boardview.last_used: the newest real
    use of the board), what the console's family picker sorts by and stamps each family's counts with."""
    out = {'stamp': watch_stamp(fdir)}
    if is_owner(member):
        from .boardview import last_used
        out['last_used'] = last_used(os.path.join(fdir, '_board'))
    return out


def held_watch(fdir, member, body, clock=None, nap=None):
    """R14997: /api/member/watch held while the stamp is still `since`, at most hold_s (HOLD_MAX_S). Reads no
    board and takes no lock: two stats per look. The reply echoes `hold_s` when held."""
    import time
    clock, nap = clock or time.monotonic, nap or time.sleep
    wait = hold_s(body)
    since = body.get('since')
    if not wait:
        return watch_view(fdir, member, body)
    end = clock() + wait
    while True:
        stamp = watch_stamp(fdir)
        if stamp != since or clock() >= end:
            return {'stamp': stamp, 'hold_s': wait}
        nap(HOLD_POLL_S)


def _scoped(items, member, item_id):
    it = _item(items, item_id)
    if it['id'] not in in_scope(items, member):
        raise MemberApiError(TEXT('scoped', id=it["id"]), 403)
    return it


def _as_workload(items, instance, it):
    """The `by` of a member instance's note / read, as a local `ab` names its workload: the one of the card it
    holds, else the card's own addressee (or its sender, for a card to the user)."""
    held = [i for i in items.values() if i['state'] == 'claimed' and i.get('instance') == instance]
    if held:
        return held[0]['to']
    return it['to'] if it['to'] not in HUMAN else (it.get('from') or it['to'])


def wait(fdir, member, body):
    """R14518: `ab wait` for a card this member's instance holds: {id, instance, on (list or 'a,b'), fields?,
    resume?, deadline_s?, commit?, count_pattern?, delivery?}. Board.wait writes it; the host daemon settles it
    (core_waits: settle, gates, deadline, user waits) and the executor reads the outcome in `items`. Refused: a
    `user` wait with no card to the user in this claim (as `ab wait`). R14595: proc:<pid> is a process on the
    member's machine: the host's kept_procs skips it (Board.proc_gates), the executor meets it (resolve_proc).
    R14600: a restart: wait hands the change in, `delivery` {branch, commit} as `done`'s (delivery_of: the card
    records delivery + a pending merge record, so the merge train takes it while the card waits); `commit` defaults
    to that commit. restart:daemon = the member's executor (it meets it once it runs the landed commit:
    resolve_restart; the host's own restart waits skip it, Board.resolve_restarts); restart:console = the host's
    console, the one a member's board is shown in, met by the host daemon as any card's.
    `idle` with no `id` (`ab proc add --keep`): the one card the instance holds that waits on nothing, else
    {id: None}; `note`: the line the wait finishes with."""
    from .board_waits import claim_questions
    instance = instance_of(member, body.get('instance'))
    b = _board(fdir)
    items = b.fold()
    if body.get('id') is None and body.get('idle'):
        # R14595: `ab proc add --keep` on a member's machine (cli._proc_wait's rule): the one card this instance
        # holds that waits on nothing, else no wait ({id: None})
        mine = [i for i in items.values() if i['state'] == 'claimed' and i.get('instance') == instance
                and not i.get('waiting')]
        if len(mine) != 1:
            return {'id': None}
        body = dict(body, id=mine[0]['id'])
    it = _held(items, instance, body.get('id'))
    on = body.get('on')
    if isinstance(on, str):
        on = on.split(',')
    if not isinstance(on, list) or not all(isinstance(x, str) for x in on):
        raise MemberApiError(TEXT('wait.on'), 400)
    on = [x.strip() for x in on if x.strip()]
    restarts = [x for x in on if x.startswith('restart:')]
    dlv = body.get('delivery')
    owner = is_owner(member)     # R14782: the owner's change lands by its own train record, not a delivery
    if restarts and not owner and not (isinstance(dlv, dict) and dlv.get('branch') and dlv.get('commit')):
        # R14600: what a restart is to load is the card's branch, and only the host's merge train puts it on master
        raise MemberApiError(TEXT('wait.restart', restarts=", ".join(restarts), id=it["id"]), 400)
    if 'user' in on and not claim_questions(items, it):
        raise MemberApiError(TEXT('wait.no-question', id=it["id"]), 400)
    extra = {}
    fields = body.get('fields')
    if fields is not None:
        from . import result_schema
        from .board_text import norm_fields
        bad = result_schema.validate(fields) if isinstance(fields, dict) else \
            [('fields', TEXT('fields.no-object'))]
        if bad:
            raise MemberApiError(TEXT('fields.bad', field=bad[0][0], why=bad[0][1]), 400)
        extra['fields'] = norm_fields(fields)
    if owner and isinstance(body.get('extra'), dict):
        extra.update({k: v for k, v in body['extra'].items() if k not in extra})
    if restarts and not owner:    # R14600: as done: the merge train takes it while the card waits (core_merges.delivery_candidates)
        extra.update(delivery_of(fdir, member, it, dlv['branch'], dlv['commit'], items))
    deadline = body.get('deadline_s')
    if deadline is not None and (not isinstance(deadline, int) or isinstance(deadline, bool) or deadline <= 0):
        raise MemberApiError(TEXT('wait.deadline'), 400)
    # the change the restart loads; the train rebases it, and the wait is judged by the commit it landed as
    commit = body.get('commit') or (extra['delivery']['commit'] if restarts and not owner else None)
    if commit is not None and not (isinstance(commit, str) and SHA_RE.fullmatch(commit.lower())):
        raise MemberApiError(TEXT('wait.commit'), 400)
    from .cli import dependency_waits      # R601: a children / child: / after: wait always resumes, as `ab wait`
    note = body.get('note')     # R14595: the line a proc wait finishes with (cli._proc_wait's), else none
    ev = b.wait(it['id'], instance, on, str(note) if note else None, commit.lower() if commit else None,
                deadline_s=deadline,
                resume=bool(body.get('resume')) or bool(dependency_waits(on)), count_pattern=body.get('count_pattern') or None, extra=extra)
    got = b.fold()[it['id']]
    w = got.get('waiting') or {}
    return {'id': it['id'], 'seq': ev['seq'], 'state': got['state'],
            'pending': list(w.get('pending') or []) if got['state'] == 'claimed' else []}


def hand_over(fdir, member, body):
    """R14518: move the claims of one of this member's instances to another of theirs (an executor rotating an
    instance, or handing a card to a fresh one): {from_instance, to_instance, ids?} (ids: only these, else all it
    holds). Each card is claimed by `to` in one board write (Board.claim expect='claimed': nobody can take it
    between), keeping its wait; -> {moved, skipped: {id: why}}."""
    src = instance_of(member, body.get('from_instance'))
    dst = instance_of(member, body.get('to_instance'))
    if src == dst:
        raise MemberApiError('from_instance and to_instance are the same', 400)
    ids = body.get('ids')
    if ids is not None and not (isinstance(ids, list) and all(isinstance(x, str) for x in ids)):
        raise MemberApiError('ids: a list of card ids', 400)
    b = _board(fdir)
    items = b.fold()
    held = [it for it in items.values() if it['state'] == 'claimed' and it.get('instance') == src]
    want = None if ids is None else {str(x).strip().upper() for x in ids}
    moved, skipped = [], {}
    for x in sorted(want or ()):
        if x not in {it['id'] for it in held}:
            skipped[x] = f'not held by {src}'
    for it in sorted(held, key=lambda i: i['seq']):
        if want is not None and it['id'] not in want:
            continue
        try:
            b.claim(it['id'], it['to'], dst, it.get('lease_s') or MEMBER_LEASE_S, expect='claimed',
                    extra=None if is_owner(member) else {'member': member})
            moved.append(it['id'])
        except Conflict as e:
            skipped[it['id']] = str(e)
    if moved:
        b.touch(dst)
    return {'from': src, 'to': dst, 'moved': moved, 'skipped': skipped}


def _target(items, member, x):
    """R14595: a hand-over target of deliver: None, 'instance:<inst>' (-> instance:m.<member>.<inst>) or a card id
    in this member's scope."""
    if x is None:
        return None
    if not isinstance(x, str) or not x.strip():
        raise MemberApiError('to / via: instance:<inst>, a card id, or null', 400)
    if x.startswith('instance:'):
        return 'instance:' + instance_of(member, x[9:])
    return _scoped(items, member, x)['id']


def deliver(fdir, member, body):
    """R14595: Board.hand_over for a member's executor: {id: a question in this member's scope, to, via} with to /
    via 'instance:<inst>' (one of the member's own instances), a card id in their scope, or null (to null clears
    the hand-over `via` wrote) -> {handed}: whether the answer is (now) `to`'s (False: someone else has it; the
    executor must not deliver it). The executor's wakes() calls it before it hands a user's answer to an idle
    instance, as the owner's daemon does on its board."""
    b = _board(fdir)
    items = b.fold()
    q = _scoped(items, member, body.get('id'))
    to, via = _target(items, member, body.get('to')), body.get('via')
    if to is None:      # clearing: `via` is the target the hand-over wrote
        via = _target(items, member, via)
        if via is None:
            raise MemberApiError('to null clears a hand-over: name the one it wrote as via', 400)
    elif isinstance(via, str) and via.startswith('instance:'):
        via = _target(items, member, via)
    elif not (isinstance(via, str) and re.fullmatch(r'[\w:-]{1,40}', via)):   # a label: 'wake', 'after', ...
        raise MemberApiError('via: what hands it over (a short word), or the instance:<inst> it was', 400)
    return {'id': q['id'], 'handed': bool(b.hand_over(q['id'], to, via))}


def resolve_proc(fdir, member, body):
    """R14595: Board.resolve_proc on the member's own waits: {pid, note?} -> {ids}: the member's executor saw
    process `pid` end on their machine; only cards whose wait is one of this member's instances' are met (a pid
    means nothing across machines: the host's kept_procs skips these waits, Board.proc_gates)."""
    pid = body.get('pid')
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        raise MemberApiError('pid: the process id that ended (a whole number > 0)', 400)
    note = body.get('note')
    b = _board(fdir)
    if is_owner(member):     # R14782: the owner's machine: only waits of non-member instances
        return {'ids': b.resolve_proc(pid, str(note) if note else None, member=None)}
    return {'ids': b.resolve_proc(pid, no_paths(str(note)) if note else None, member=member)}


def live_instances(alive, now, lease_s=MEMBER_LEASE_S):
    """R14595: the members' instances (m.*) that are alive on their machines: their executor's heartbeat touched
    the instance's alive/ mark within a member lease. The host daemon's lost_handovers / orphan_replies count them
    as live, like its own registry's active instances, so an answer handed to one is not taken back."""
    return {n for n, t in (alive or {}).items() if n.startswith(MEMBER_PREFIX) and t >= now - lease_s}


def note(fdir, member, body):
    """R14518: `ab note` {id, instance, text} on a card in this member's scope. R14595: without `instance` the
    executor's own note (m.<member>.executor, as its posts)."""
    instance = instance_of(member, EXECUTOR_INST if body.get('instance') is None else body['instance'])
    text = str(body.get('text') or '').strip()
    if not text:
        raise MemberApiError(TEXT('note.text'), 400)
    b = _board(fdir)
    items = b.fold()
    it = _scoped(items, member, body.get('id'))
    ev = b.note(it['id'], text, _as_workload(items, instance, it), instance)
    return {'id': it['id'], 'seq': ev['seq']}


def read(fdir, member, body):
    """R14518: `ab read` {id, instance}: mark a card in this member's scope read by the workload the instance
    works as (a decision / notice / answer it took). R14595: without `instance`, the executor's (as note)."""
    instance = instance_of(member, EXECUTOR_INST if body.get('instance') is None else body['instance'])
    b = _board(fdir)
    items = b.fold()
    it = _scoped(items, member, body.get('id'))
    ev = b.read(it['id'], _as_workload(items, instance, it), instance)
    return {'id': it['id'], 'seq': ev['seq']}


def cause(fdir, member, body):
    """R14520: `ab cause` {id, instance, cause: {wrong, first, lost, delete, repro | not_a_fix, confirm?,
    not_reproduced?}} on a card that instance holds (Board.record_cause checks the form and the plan's cause)."""
    instance = instance_of(member, body.get('instance'))
    c = body.get('cause')
    if not isinstance(c, dict) or not all(isinstance(v, (str, type(None))) for v in c.values()):
        raise MemberApiError(TEXT('cause.form'), 400)
    b = _board(fdir)
    items = b.fold()
    it = _held(items, instance, body.get('id'))
    ev = b.record_cause(it['id'], c, it['to'], instance)
    return {'id': it['id'], 'seq': ev['seq']}


def guard(fdir, member, body):
    """R14520: what the file-write guards of a member's instance need from the board (the instance's hooks run on
    the member's machine; the board is here): {instance} -> {'unauthorized': ids modifyguard refuses writes for,
    'prompts': ids it holds to the prompts (R16901), 'held': [{id, modify, cause, plan, planned}] the cards it works on now (causegate.held_items, with whether a
    cause is on record and the plan item's cause it inherits)}. Paths stay on the member's machine: only these
    facts cross."""
    instance = instance_of(member, body.get('instance'))
    rows = guard_rows(_board(fdir), instance)
    return dict(rows, instance=instance, held=_clean(rows['held']))


def guard_rows(b, instance):
    """The guards' facts of `instance` read from Board `b` itself (the service's side; the hooks call
    modifyguard.unauthorized_items / causegate.held_facts, which ask the service)."""
    from . import causegate, modifyguard
    return dict(modifyguard.board_limits(b.root, instance), held=causegate.board_held_facts(b.root, instance))


def resolve_restart(fdir, member, body, run=None):
    """R14600: the member's executor runs the code of `head` (the HEAD of the clone it started on, a commit of the
    host's code repo): meet the `restart:daemon` wait of card `id` when that code has the card's change. Only a card in
    this member's scope whose wait is one of their instances' (m.<member>.*). Judged here, by the host's own repo
    (loaded.card_loaded: the commit the train landed the card as is an ancestor of `head`); the executor's word
    alone meets nothing. -> {id, met, state, why?}; not met is a normal answer (the executor asks again once it runs
    newer code)."""
    from .board import AUTO
    from .daemon import loaded
    if is_owner(member):
        raise MemberApiError(TEXT('restart.owner'), 400)
    head = str(body.get('head') or '').lower()
    if not SHA_RE.fullmatch(head):
        raise MemberApiError(TEXT('restart.head'), 400)
    b = _board(fdir)
    items = b.fold()
    it = _scoped(items, member, body.get('id'))
    w = it.get('waiting') or {}
    key = 'restart:daemon'
    if not (it['state'] == 'claimed' and key in (w.get('on') or ()) and key not in (w.get('resolved') or {})):
        raise Conflict(TEXT('restart.not-waiting', id=it["id"], key=key, state=it["state"]))
    if not runs_for(w.get('instance'), member):
        raise MemberApiError(TEXT('restart.not-yours', id=it["id"], instance=w.get("instance"), key=key), 403)
    verdict = loaded.card_loaded(it, {'head': head}, repo=(it.get('merge') or {}).get('repo') or None, run=run)
    if verdict is not True:
        kind = loaded.restart_target(it)[0]
        why = (TEXT('restart.pending') if kind == 'pending' else
               TEXT('restart.without', head=head[:12]) if verdict is False else
               TEXT('restart.unplaced'))
        return {'id': it['id'], 'met': False, 'state': it['state'], 'why': why}

    def still(items):
        x = items.get(it['id']) or {}
        ww = x.get('waiting') or {}
        if not (x.get('state') == 'claimed' and ww.get('t') == w.get('t') and key not in (ww.get('resolved') or {})):
            raise Conflict(TEXT('restart.over', id=it["id"]))
    b.append({'op': 'resolve', 'id': it['id'], 'on': key, 'instance': AUTO, 'member': member, 'head': head,
              'commit_loaded': (it.get('merge') or {}).get('landed') or w.get('commit')}, still)
    b.settle()
    return {'id': it['id'], 'met': True, 'state': b.fold()[it['id']]['state']}


def list_view(fdir, member, body):
    """R14782: `ab list` over the service: {states?: [..], to?} -> {seq, items}: the cards in the caller's scope
    (the owner: all; a member: in_scope, cut as `items` cuts them), oldest first, filtered by state and addressee."""
    states, to = body.get('states'), body.get('to')
    if states is not None and not (isinstance(states, list) and all(isinstance(x, str) for x in states)):
        raise MemberApiError('states: a list of card states (open, claimed, done, cancelled)', 400)
    b = _board(fdir)
    evs = b.events()
    items = b.fold(evs)
    rows = sorted((items[i] for i in in_scope(items, member)), key=lambda it: it['seq'])
    rows = [it for it in rows if (states is None or it['state'] in states) and (not to or it['to'] == to)]
    return {'seq': b.last_seq(evs), 'items': rows if is_owner(member) else [item_view(it) for it in rows]}


# R14782: the Board methods the subcommands of cli.py call; owner token only. fold = the folded board (what `ab post`
# / `ab done` check against), touch = any write's lease (R14784: only where a board exists, as cli did).
OWNER_CALLS = ('post', 'claim', 'renew', 'release', 'done', 'wait', 'wait_deadline', 'note', 'record_cause',
               'cancel_recheck', 'drop_merge', 'cancel', 'read', 'touch', 'fold', 'last_seq', 'hand_over',
               # R14783: the owner's executor (boardport.RemoteBoard owner mode): alive/ marks, the model record
               'alive', 'ran',
               # R14994: the console's writes (ui/actions: an answer's Allow changes, the owner's Assign)
               'assign', 'host_off',      # host_off: R16744, the daemon's (core_hostrun)
               # R14985: the daemon's global steps (core.Tick over boardport.RemoteBoard owner mode): authorizations,
               # wakes and user waits, gate / deadline / restart waits (judged on the daemon's side, written here:
               # apply_rechecks), merge records, board upkeep (R14986: `ab compact` too)
               'grant', 'reopen', 'release_user_wait', 'settle', 'apply_rechecks',
               'resolve_expired_waits', 'release_dropped_waits', 'mark_merge', 'land_plan', 'compact', 'resolve_proc',
               'retire_alive')


def select_items(items, to=None, kind=None, type=None, state='live'):
    """`ab list`'s filter -> the cards oldest first: addressed to `to` (or '*'), of `kind` (an old kind word maps to
    its new one), of `type`, in `state` (live = open or claimed; all = any)."""
    from .board import OLD_KINDS
    out = []
    for it in sorted(items.values(), key=lambda i: i['seq']):
        if to and it['to'] not in (to, '*'):
            continue
        if kind and it['kind'] != OLD_KINDS.get(kind, kind):
            continue
        if type and it.get('type') != type:
            continue
        if state == 'live' and it['state'] not in ('open', 'claimed'):
            continue
        if state not in ('live', 'all') and it['state'] != state:
            continue
        out.append(it)
    return out


def _owner_view(b, item_id):
    from .itemview import item_lines
    items = b.fold()
    it = items.get(item_id)
    return {'id': it['id'], 'text': '\n'.join(item_lines(it, items)), 'item': it} if it else None


def _owner_inbox(b, workload, instance, advance=True, max_lines=12, max_chars=1500):
    from .inbox import compute
    lines, stats = compute(b, workload, instance, advance=advance, max_lines=max_lines, max_chars=max_chars)
    return {'lines': lines, 'stats': stats}


def _owner_restarts(b):
    if os.path.basename(b.root) != '_board':
        return {}
    from .daemon.loaded import check_now
    return check_now(os.path.dirname(b.root), board=b)


def _owner_touch(b, instance):
    if b.exists():           # never makes a board (cli touched only an existing one)
        b.touch(instance)


# R14784: what the owner's `ab` and guards need beyond the Board methods, answered on the service's Board.
OWNER_EXTRA = {
    'exists': lambda b: b.exists(),
    'touch': _owner_touch,
    'view': _owner_view,                                     # `ab show` / the card `ab claim` prints
    'select': lambda b, **f: select_items(b.fold(), **f),    # `ab list`
    'inbox': _owner_inbox,                                   # `ab inbox` (its cursors are in the board folder)
    'check_restarts': _owner_restarts,                       # `ab wait --commit`: board R331
    'guard': guard_rows,                                     # the instances' file-write hooks
    'drop_alive': lambda b, instance: _drop_alive(b, instance),     # `handoff write`
    'archived_events': lambda b, item_id: b.archived_events(item_id),   # R14993: the console's mirror
    'scan': lambda b, **kw: _owner_scan(b, **kw),            # R14986: reconcile's whole-board read
    # R14985: the daemon's global steps, where Board's own method takes a callable (judged on the daemon's side)
    'resolve_restarts_keyed': lambda b, proc, started_t, pairs: resolve_restarts_keyed(b, proc, started_t, pairs),
    'give_back': lambda b, item_id, holder: give_back(b, item_id, holder),
    'board_records': lambda b, since_t=None: _board_records(b, since_t),
    'models': lambda b, since_t=0: _models(b, since_t),      # R17239: what the plan that keeps the shared rules asks
}


def _owner_scan(b, n=0, seq=0, snap_seq=None, fold=True):
    """R14986: what Board.fold reads, for a caller that already holds the board's first `n` events (the last with
    seq `seq`) and its snapshot of `snap_seq`: -> {'reset': False, 'events': the ones after those} while the log
    still starts with them, else {'reset': True, 'events': all of them} (a compaction moved them, or the caller
    holds none); with `fold`, also 'alive' (the alive/ marks), 'snap_seq' and 'snap' (the snapshot's items, None
    when the caller's is that one). The caller folds them itself (boardclient.SvcBoard.scan): sending the folded
    board each round is much slower than reading the files (knowledge: board-service-scan). R15797: the log's
    lines are parsed once in this process (Board.events_shared: only what was appended is read); what goes out
    is sent as JSON, so nothing here changes the shared events."""
    evs = b.events_shared() if hasattr(b, 'events_shared') else b.events()
    n = n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    same = 0 < n <= len(evs) and evs[n - 1].get('seq') == seq
    out = {'reset': not same, 'events': evs[n:] if same else evs, 'n': len(evs)}
    if fold:
        snap = b.snapshot()
        out['alive'] = b.alive()
        out['snap_seq'] = snap.get('last_seq') or 0
        out['snap'] = None if snap_seq is not None and snap_seq == out['snap_seq'] else snap.get('items') or {}
    return out


def restart_key(it):
    """R14002 / R14985: a restart verdict is about one card's wait as it stood when judged: its id and what the
    wait is checked by (loaded.restart_target). A wait re-pointed since has another key and keeps waiting."""
    from .daemon import loaded
    kind, shas = loaded.restart_target(it)
    return [it['id'], kind, list(shas)]


def resolve_restarts_keyed(b, proc, started_t, pairs):
    """R14985: Board.resolve_restarts with `loaded` given as its answers: [[restart_key(card), verdict]] the caller
    judged (True / False / None); a card it did not judge (or whose wait changed since) counts None (keeps
    waiting when it has a commit or a merge record to judge by)."""
    table = {json.dumps(k): v for k, v in pairs or ()}
    return b.resolve_restarts(proc, started_t, loaded=lambda it: table.get(json.dumps(restart_key(it))))


def give_back(b, item_id, holder):
    """R14985: an approved stale claim goes back to the queue (core_starts) when `holder` still holds it.
    -> True when given back, False when someone else holds it now."""
    def check(items):
        cur = items.get(item_id) or {}
        if cur.get('state') != 'claimed' or cur.get('instance') != holder:
            raise Conflict(f'{item_id} is no longer claimed by {holder}')
    try:
        b.append({'op': 'release', 'id': item_id, 'instance': AUTO, 'drop_wait': True}, check)
    except Conflict:
        return False
    return True


def _board_records(b, since_t=None):
    """R14985: famcount.board_records of this board (count: gates count the own board with its archive)."""
    from .famcount import board_records
    return board_records(b.root, since_t)


def _models(b, since_t=0):
    """R17239: famcount.models_run of this board."""
    from .famcount import models_run
    return models_run(b.fold(), since_t)


def _drop_alive(b, instance):
    from .handoff import _retire_alive
    _retire_alive(b, instance)


def board_call(b, m, args, kw, at=None):
    """R14784: one owner call on Board `b` -> its value: a Board method of OWNER_CALLS or an OWNER_EXTRA. The
    service runs it (owner_call); boardclient's in-process transport (tests) runs the same. `at` (R14986): the
    caller's time (reconcile's `now`), `b`'s clock for this call."""
    if m not in OWNER_CALLS and m not in OWNER_EXTRA:
        raise MemberApiError(f'method: one of {", ".join(OWNER_CALLS + tuple(OWNER_EXTRA))}', 400)
    if not isinstance(args, list) or not isinstance(kw, dict):
        raise MemberApiError('args: a list, kwargs: an object', 400)
    if at is not None:
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            raise MemberApiError('at: a time (seconds since the epoch)', 400)
        b.clock = lambda: float(at)
    if m in OWNER_EXTRA:
        return OWNER_EXTRA[m](b, *args, **kw)
    return getattr(b, m)(*args, **kw)


def owner_call(fdir, member, body):
    """R14782: {method, args?, kwargs?} -> {value}: one owner call (board_call) on this family's board, as the
    owner's `ab` makes it (its own checks before the call stay on the caller's side, boardclient)."""
    if not is_owner(member):
        raise MemberApiError('the board call is the owner\'s (owner token on this machine only)', 403)
    return {'value': board_call(_board(fdir), body.get('method'), body.get('args') or [], body.get('kwargs') or {},
                                at=body.get('at'))}


def assign(fdir, item_id, member, now=None):
    """The owner's POST /api/assign: name a current member (None/'' = back to the owner's daemon)."""
    member = (member or '').strip() or None
    if member and member not in members.people(fdir):
        raise MemberApiError(f'no member {member} on this board', 404)
    b = _board(fdir)
    it = _item(b.fold(), item_id)
    ev = b.assign(it['id'], member, 'ui')
    return {'id': it['id'], 'assignee': member, 'seq': ev['seq']}


def machine(fdir, member, body):
    """R16747: {device: the machine's name} -> {token, id, device, member}: a machine token for one more executor of
    the member whose device asks, given once (members.add_machine)."""
    if is_owner(member) or getattr(member, 'machine', None):
        raise MemberApiError('a machine token is asked for with a member\'s device token', 403)
    return dict(members.add_machine(fdir, member, body.get('device')), member=member)


ROUTES = {
    '/api/member/cards': lambda fdir, m, body: cards(fdir, m),
    '/api/member/claim': lambda fdir, m, body: owner_claim(fdir, body) if is_owner(m) else claim(
        fdir, m, body.get('id'), body.get('instance'), body.get('lease_s')),
    '/api/member/heartbeat': heartbeat,
    '/api/member/release': lambda fdir, m, body: release(fdir, m, body.get('id'), body.get('instance')),
    '/api/member/done': done,
    '/api/member/post': post,
    '/api/member/show': lambda fdir, m, body: show(fdir, m, body.get('id')),   # R9045-4
    '/api/member/items': items_view,       # R14518 (held: held_items)
    '/api/member/wait': wait,
    '/api/member/hand_over': hand_over,
    '/api/member/deliver': deliver,        # R14595: Board.hand_over (a user's answer to an instance or card)
    '/api/member/resolve_proc': resolve_proc,   # R14595
    '/api/member/note': note,
    '/api/member/read': read,
    '/api/member/cause': cause,            # R14520
    '/api/member/guard': guard,            # R14520: the instance's file-write hooks
    '/api/member/resolve_restart': resolve_restart,    # R14600: the executor runs a card's change
    '/api/member/list': list_view,         # R14782: `ab list` (member: in scope, cut; owner: all)
    '/api/member/call': owner_call,        # R14782: owner only, the Board methods cli.py calls
    '/api/member/watch': watch_view,       # R14997: the console's change subscription (held: held_watch)
    '/api/member/machine': machine,        # R16747: an executor's own token, for its member's device token
}
VERSION_PATH = '/api/member/version'
MACHINE_PATH = '/api/member/machine'
# R16747: what a member's executor may call, and what their device may (with the view, boardsvc's)
EXECUTOR_CALLS = frozenset(ROUTES) - {'/api/member/call', '/api/member/watch', MACHINE_PATH} | {VERSION_PATH}
MEMBER_CALLS = frozenset({VERSION_PATH, '/api/member/watch', MACHINE_PATH})


# R16669: the calls that only read the board: the service answers them without the family lock (boardsvc.answer), so
# a read never waits behind a write or another read. A read is whole without it: the log is append-only, a torn
# last line is skipped and the events are read before the snapshot (Board.compact's order). `inbox` moves a cursor,
# `check_restarts` may resolve a wait: not here.
READ_PATHS = frozenset(('/api/member/items', '/api/member/list', '/api/member/guard'))
READ_METHODS = frozenset(('alive', 'fold', 'view', 'select', 'last_seq', 'exists', 'scan', 'guard',
                          'archived_events', 'board_records', 'models'))


def only_reads(path, body):
    return path in READ_PATHS or (path == '/api/member/call' and isinstance(body.get('method'), str)
                                  and body['method'] in READ_METHODS)


def handle(path, fdir, member, body):
    """The server's dispatch for a member's runner call (path in ROUTES or VERSION_PATH)."""
    if path == VERSION_PATH:
        return version()
    check_api(body)
    return ROUTES[path](fdir, member, body)
