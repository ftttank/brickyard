"""A member's runner works cards over the host console's API (R9163, R9045-1; plan R9045, rule in knowledge
shared-board-options): the board and the daemon stay on the owner's machine, the member's runner (R9045-3) claims
the cards that are theirs, keeps the claim alive with heartbeats, asks and posts through the host, and hands the
card in with the branch and commit it pushed to the host's git service (gitserve; the merge queue takes it from the
member's namespace there, R9045-2, R12044).

Whose card: a card carries `assignee` (Board.post / Board.assign). A member's post from the console is assigned to
them (ui.actions.submit / quote), a card their runner posts too (post below); the owner assigns others
(POST /api/assign). The owner's daemon never dispatches an assigned card (daemon.core ready); only that
member's runner claims it here.

Instances: the runner names its instance (`inst`, INST_RE); the board records it as `m.<member>.<inst>`, so a
member can never act as the owner's workers or another member. The claim event carries `member`.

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

Host status (R9179, R9045-3): `cards` also answers `host` {cooperate, merge: {state, why}} so the member's runner
can tell its member why nothing moves: cooperate off, or the merge queue not landing branches (the owner
terminated the family or its daemon stopped ticking: `stopped`; master fails its own tests: `blocked`).
"""
import os
import re

from . import members
from .board import (CLAIMABLE, DEFAULT_LEASE_S, HUMAN, KINDS, Board, Conflict, _safe, basis_problem,
                    compose_fields, conclusion_problem, deps_done, FIELDS)

API_VERSION = 2     # 2 (R9045-4): /api/member/show, `fields` on done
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


def _board(fdir):
    return Board(os.path.join(fdir, '_board'))


def version():
    from . import __version__
    return {'api': API_VERSION, 'version': __version__}


def check_api(body):
    got = body.get('api')
    if got != API_VERSION:     # 'this host speaks api N' is read by runner.API_REFUSED_RE (R10306-3): keep it
        raise MemberApiError(f'client api {got!r}, this host speaks api {API_VERSION}: update brickyard on the '
                             f'machine that calls it (server version {version()["version"]})', 409)


def instance_of(member, inst):
    if not isinstance(inst, str) or not INST_RE.fullmatch(inst):
        raise MemberApiError('instance: letters, digits, _ - (1..32), named by the runner', 400)
    return f'm.{_safe(member)}.{inst}'


def _item(items, item_id):
    it = items.get(str(item_id or '').strip().upper())
    if it is None:
        raise MemberApiError(f'no card {item_id} on this board', 404)
    return it


def _row(it):
    """R12888-1 (R12926): no model / effort -- they are each person's own setting, not project state: the
    owner's pick on a card applies on the owner's machine only, a member's runner uses the member's defaults."""
    return {k: it.get(k) for k in ('id', 'kind', 'to', 'title', 'body', 'state', 'instance', 'lease_until',
                                   'modify', 'parent')}


DAEMON_STALE_S = 600   # no daemon tick this long: the merge queue is not running


def merge_state(fdir, items, now=None):
    """R9179: -> {'state': running|stopped|blocked, 'why'} of the owner's merge queue, for a member's runner."""
    import time
    from .daemon import power
    from .daemon.registry import Registry, daemon_ticking
    now = time.time() if now is None else now
    if power.is_shutdown(fdir):
        return {'state': 'stopped', 'why': 'the owner terminated the family: nothing merges until they start it'}
    data = Registry(fdir).data
    last = data.get('last_tick')
    if not daemon_ticking(fdir, data, now, DAEMON_STALE_S):   # R14207: idle until woken is not down
        return {'state': 'stopped', 'why': "the owner's daemon is not running (no tick for "
                + (f'{int((now - last) // 60)} min' if last else 'ever') + '): branches wait to be merged'}
    broken = [e.get('item') for e in (data.get('base_broken') or {}).values()
              if isinstance(e, dict) and (items.get(e.get('item')) or {}).get('state') not in (None, 'done', 'cancelled')]
    if broken:
        return {'state': 'blocked', 'why': 'master fails its own tests; merges wait for ' + ', '.join(broken)}
    return {'state': 'running', 'why': ''}


def cards(fdir, member):
    """-> {'ready': open cards assigned to this member whose deps are done, 'held': the ones its runners hold}."""
    items = _board(fdir).fold()
    mine = [it for it in items.values() if it.get('assignee') == member and it['kind'] in CLAIMABLE]
    ready = [_row(it) for it in sorted(mine, key=lambda i: i['seq'])
             if it['state'] == 'open' and deps_done(it, items)]
    held = [_row(it) for it in mine if it['state'] == 'claimed' and it.get('member') == member]
    host = {'cooperate': bool(members.cooperate_brief(fdir).get('enabled')), 'merge': merge_state(fdir, items)}
    return {'ready': ready, 'held': held, 'host': host}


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


def claim(fdir, member, item_id, inst, lease_s=None):
    if not members.cooperate_brief(fdir).get('enabled'):
        raise MemberApiError('cooperate is off on this board: the owner has to switch it on before you claim', 403)
    instance = instance_of(member, inst)
    lease = MEMBER_LEASE_S if lease_s is None else lease_s
    if not isinstance(lease, int) or isinstance(lease, bool) or not LEASE_MIN <= lease <= LEASE_MAX:
        raise MemberApiError(f'lease_s: a whole number of seconds, {LEASE_MIN}..{LEASE_MAX}', 400)
    b = _board(fdir)
    it = _item(b.fold(), item_id)
    if it.get('assignee') != member:
        raise MemberApiError(f'{it["id"]} is not yours: a member claims only the cards they posted or the owner '
                             'assigned to them', 403)
    b.claim(it['id'], it['to'], instance, lease, extra={'member': member})
    b.touch(instance)
    got = b.fold()[it['id']]
    return {'id': it['id'], 'instance': instance, 'lease_s': lease, 'lease_until': got.get('lease_until'),
            'card': _row(got)}


def heartbeat(fdir, member, inst):
    """Renew every claim this runner instance holds; -> the cards it holds (an expired one is no longer listed)."""
    instance = instance_of(member, inst)
    b = _board(fdir)
    b.touch(instance)
    held = [_row(it) for it in b.fold().values() if it['state'] == 'claimed' and it.get('instance') == instance]
    return {'instance': instance, 'held': held}


def release(fdir, member, item_id, inst):
    instance = instance_of(member, inst)
    b = _board(fdir)
    it = _item(b.fold(), item_id)
    b.release(it['id'], instance)
    return {'id': it['id']}


def _held(items, instance, item_id):
    it = _item(items, item_id)
    if it['state'] != 'claimed' or it.get('instance') != instance:
        raise Conflict(f'{it["id"]} is not claimed by {instance} ({it["state"]}, {it.get("instance")}): claim it '
                       'again (a lease that ran out folds back to open)')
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
    it = _held(b.fold(), instance, body.get('id'))
    fields = body.get('fields')
    if fields is not None:      # R9045-4: a worker's fields file (the member's `ab done --fields-file`)
        from . import result_schema
        from .board_text import norm_fields
        bad = result_schema.validate(fields) if isinstance(fields, dict) else [('fields', 'is not an object')]
        if bad:
            raise MemberApiError(f'fields: {bad[0][0]} {bad[0][1]}', 400)
        fields = norm_fields(fields)
        conclusion = ' '.join(fields['conclusion'].split())
        bad = conclusion_problem(conclusion)
        if bad:
            raise MemberApiError(f'conclusion {bad}', 400)
        extra = {'fields': fields}
    else:
        conclusion = str(body.get('conclusion') or '').strip()
        bad = conclusion_problem(conclusion)
        if bad:
            raise MemberApiError(f'conclusion {bad}', 400)
        basis = str(body.get('basis') or '').strip()
        bad = basis_problem(basis)
        if bad:
            raise MemberApiError(f'basis {bad}', 400)
        extra = {'conclusion': conclusion, 'basis': basis}
    branch, commit = body.get('branch'), body.get('commit')
    if branch or commit:
        if not (isinstance(branch, str) and BRANCH_RE.fullmatch(branch)):
            raise MemberApiError('branch: the card branch you pushed, ab/R<id> (ab/R<id>-<suffix> allowed)', 400)
        if not branch.startswith(f'ab/{it["id"]}') or branch[len(it['id']) + 3:][:1] not in ('', '-', '/'):
            raise MemberApiError(f'branch {branch} is not {it["id"]}\'s (ab/{it["id"]})', 400)
        if not (isinstance(commit, str) and SHA_RE.fullmatch(commit.lower())):
            raise MemberApiError('commit: the full 40-character sha at the tip of that branch', 400)
        extra['delivery'] = {'member': member, 'branch': branch, 'commit': commit.lower()}
        extra['merge'] = merge_record(fdir, it, branch, commit.lower())
    know = body.get('knowledge_delivery')       # not `knowledge`: that is the result field of the same name
    if know is not None:
        if not (isinstance(know, dict) and know.get('branch') == f'ab/{it["id"]}'
                and isinstance(know.get('commit'), str) and SHA_RE.fullmatch(know['commit'].lower())):
            raise MemberApiError(f'knowledge_delivery: {{branch: ab/{it["id"]}, commit: <the full sha you pushed>}}', 400)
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
            raise MemberApiError(f'knowledge: {e}', 400)
        if out['knowledge_delivery'] == 'conflict':
            b.post('request', it['to'], 'daemon', f'[knowledge] 成员交卡 {it["id"]} 的知识和主机原有的冲突',
                   knowtrees.member_conflict_body(it['id'], ns), refs=[it['id']], modify=False)
    if fields is not None:
        ev = b.done(it['id'], instance, None, extra=extra)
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
    card's SHOW_KEYS (strings without local paths) and the user's notes}. Any card on the board (a member reads
    every card in the console too); no plan file is read."""
    from .itemview import item_lines
    items = _board(fdir).fold()
    it = _item(items, item_id)
    out = {}
    for k in SHOW_KEYS:
        v = it.get(k)
        if v is not None:
            out[k] = no_paths(v) if isinstance(v, str) else v
    out['notes'] = [{'from': n.get('from'), 'text': no_paths(n.get('text') or '')}
                    for n in it.get('notes') or () if n.get('from') in HUMAN]
    return {'id': it['id'], 'text': no_paths('\n'.join(item_lines(it, items))), 'item': out}


def merge_record(fdir, it, branch, commit):
    """R9045-2: the done event's `merge` record for a member's branch: the card is "delivered, awaiting merge"
    (as an owner's worker's card on its worktree branch, gittrack.merge_record) and the daemon's merge queue
    fetches it (core.delivery_candidates). The repo and base are the card's workload's (policy `worktrees`); a
    card whose workload has no code repo here has nothing to merge into: refused."""
    from .daemon import worktrees
    from .daemon.policy import load_policy, read_policy_raw
    raw = read_policy_raw(fdir)
    cfg = worktrees.config(load_policy(fdir), raw if isinstance(raw, dict) else {}, it['to'])
    if not cfg:
        raise MemberApiError(f'{it["id"]} goes to {it["to"]}, which has no code repo on this board: hand it in '
                             'without branch and commit', 400)
    return {'repo': worktrees._posix(cfg['repo']), 'base': cfg['base'], 'branch': branch, 'shas': [commit],
            'member': it.get('assignee')}


def post(fdir, member, body):
    """A card or a question from a member's runner, posted as the workload of the card its instance holds (so it
    inherits that card's modify / discuss like any worker's post). A claimable card to a workload is assigned to
    the member (it runs on their runner); a question to the user goes to the owner's board as usual."""
    instance = instance_of(member, body.get('instance'))
    b = _board(fdir)
    items = b.fold()
    held = [i for i in items.values() if i['state'] == 'claimed' and i.get('instance') == instance]
    if not held:
        raise Conflict(f'{instance} holds no card: claim one before posting')
    kind, to = body.get('kind') or 'request', str(body.get('to') or '').strip()
    if kind not in POST_KINDS or kind not in KINDS:
        raise MemberApiError(f'kind: one of {", ".join(POST_KINDS)}', 400)
    if not to:
        raise MemberApiError('to: a workload or user', 400)
    lists = {}
    for k in ('after', 'refs'):
        v = body.get(k) or []
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise MemberApiError(f'{k}: a list of card ids', 400)
        lists[k] = v
    opts = body.get('options') or []
    if not isinstance(opts, list) or not all(isinstance(o, dict) for o in opts):
        raise MemberApiError('options: a list of {key, label, desc}', 400)
    ev = b.post(kind, to, held[0]['to'], str(body.get('title') or ''), str(body.get('body') or ''),
                lists['after'], lists['refs'], instance, False, None, False, opts, body.get('recommend'),
                body.get('parent') or None, trigger={'member': member},
                assignee=member if to not in HUMAN else None)
    return {'id': ev['id'], 'to': to, 'assignee': ev.get('assignee')}


def assign(fdir, item_id, member, now=None):
    """The owner's POST /api/assign: name a current member (None/'' = back to the owner's daemon)."""
    member = (member or '').strip() or None
    if member and member not in {m['name'] for m in members.listing(fdir) if not m['revoked']}:
        raise MemberApiError(f'no member {member} on this board', 404)
    b = _board(fdir)
    it = _item(b.fold(), item_id)
    ev = b.assign(it['id'], member, 'ui')
    return {'id': it['id'], 'assignee': member, 'seq': ev['seq']}


ROUTES = {
    '/api/member/cards': lambda fdir, m, body: cards(fdir, m),
    '/api/member/claim': lambda fdir, m, body: claim(fdir, m, body.get('id'), body.get('instance'),
                                                     body.get('lease_s')),
    '/api/member/heartbeat': lambda fdir, m, body: heartbeat(fdir, m, body.get('instance')),
    '/api/member/release': lambda fdir, m, body: release(fdir, m, body.get('id'), body.get('instance')),
    '/api/member/done': done,
    '/api/member/post': post,
    '/api/member/show': lambda fdir, m, body: show(fdir, m, body.get('id')),   # R9045-4
}
VERSION_PATH = '/api/member/version'


def handle(path, fdir, member, body):
    """The server's dispatch for a member's runner call (path in ROUTES or VERSION_PATH)."""
    if path == VERSION_PATH:
        return version()
    check_api(body)
    return ROUTES[path](fdir, member, body)
