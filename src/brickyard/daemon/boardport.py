"""R14519 (R14507-2): how a daemon tick reaches the board -- a port with two sides.

  LocalBoard   the Board on a _board folder; load() is Board.events + Board.fold, heartbeat() touches each
               instance's alive/ mark. R14985: no daemon makes one any more (tests may pass it as a port).
  RemoteBoard  a member's executor (`daemon executor`, Tick(executor=True)): the same Board methods the executor
               steps call, each one a POST to the host console's /api/member/* (memberwork, API v3, R14518).
               Nothing here reads or writes a board folder.

Instance names: the local registry keeps the runtime's id (a uuid: it is also the conversation id); the host
records `m.<member>.<machine>-<inst>` (R16747: machine = the id of this executor's token, cfg `machine`) with inst =
memberwork.INST_RE (1..32 of [A-Za-z0-9_-]). wire() is the local id with
its dashes taken out (a uuid fits in 32), and every instance name in what the host sends back (an item's
instance / poster / waiting.instance / cancel_by / done_instance / delivered_to / runs, an event's instance) is
turned back into the local id when it is one of ours (localize), so the steps compare them with registry ids as
on the owner's machine.

What the executor calls of v3 (memberwork; R14595 aligned both sides and tests them against memberwork.handle):
  items        {since, code?, hold_s?} -> {seq, items: [row...] (cards in scope changed after since), events: [ev with
                                   seq > since, same scope, memberwork.EVENT_KEYS], host: {code} when asked with code}
  claim / release / post / note / read   as memberwork; post/note/read without `instance` = the executor itself
                                   (host poster m.<member>.executor; post sends `from`, `type`, -> {id, seq, ts})
  heartbeat    {instances: [...]} renews every claim of those instances
  deliver      {id, to, via}    -> {handed} = Board.hand_over (a user's answer handed to `instance:<inst>` or a card);
                                   /api/member/hand_over is another call (claims between two instances:
                                   move_claims, a rotation successor taking its predecessor's cards, R14733)
  resolve_proc {pid, note}      -> {ids} = Board.resolve_proc on this member's own proc: waits
  resolve_restart {id, head}    -> {id, met, state, why?} R14600: this executor runs `head`; the host meets the
                                   card's restart:daemon when head has the commit its branch landed as
The Board methods the executor never calls (grant, reopen, release_user_wait, cancel, append, the settle family)
raise NotImplementedError on a member's port: they are the host daemon's global work.

R14985 (R14509-1): the owner's daemon reaches its own board the same way -- owner_port(fdir): a RemoteBoard with
the owner token on the family's board service (core.Tick's default port, the head thread's view, mark_live,
selfrestart.pending, the watchdog's notice, loaded.check_now). Its global calls are memberwork.OWNER_CALLS run on
the service's Board (/api/member/call); the two whose Board method takes a callable are judged on the daemon's
side (its action log and counts) and only their writes cross: fire_rechecks -> board.plan_rechecks + apply_rechecks, resolve_restarts -> the verdicts by wait key
(memberwork.resolve_restarts_keyed); an append with a check is a named call (give_back). The port is kept per family
between ticks, so a load reads only what changed (items {since}: the owner's reply also carries every claim, every
lease that ran out and every card an event touched; `children` is rebuilt here), and the whole board again every
RESYNC_S or after a compaction. No service: boardclient.ServiceError, and the tick waits (core.Tick.service_down);
never a fall back to the board files."""
import json
import os
import time

from ..board import Board, BoardError, Conflict, plan_rechecks
from ..board_base import machine_of
from ..board_waits import WaitFacts
from ..boardclient import inproc

RESYNC_S = 3600.0          # R14985: the owner's port reads the whole board again this often (load)
EVENTS_KEEP = 4000          # RemoteBoard keeps this many recent events (wakes reads those after a workload's seq)
HEARTBEAT_S = 120.0         # executor: renew its instances' leases this often (memberwork.MEMBER_LEASE_S is 600)


class LocalBoard(Board):
    """The Board on a _board folder, plus the calls the port adds (R14985: the daemon no longer makes one; tests)."""
    member = None           # whose cards this daemon takes: None = the unassigned ones (the owner's)

    def load(self, now):
        events = self.events()
        return events, self.fold(events, now)

    def heartbeat(self, instances):
        for i in instances:
            self.touch(i)
        return {}

    def give_back(self, item_id, holder):
        from ..memberwork import give_back
        return give_back(self, item_id, holder)

    def board_records(self, since_t=None):
        from ..famcount import board_records
        return board_records(self.root, since_t)


def wire(inst):
    """-> the host's `<inst>` part for a local instance id (memberwork.INST_RE)."""
    s = ''.join(c for c in str(inst) if c.isalnum() or c == '_')
    return (s or 'x')[:32]


class RemoteBoard:
    """The executor's board: the host's /api/member/* (see the module doc). `call(path, body)` -> the reply dict,
    raising remote.RemoteError (tests pass a fake host); `local_ids()` -> the registry's instance ids."""

    def __init__(self, cfg, clock, call=None, local_ids=None, with_events=True):
        from ..members import OWNER
        self.cfg = dict(cfg)
        # R14783: the owner's executor (owner token, ownerexec.owner_config): whole board, its instances keep their
        # own names (no m.<member>. prefix, no wire()), and whose cards it starts is the unassigned ones (member None)
        self.owner = self.cfg['member'] == OWNER
        self.member = None if self.owner else self.cfg['member']
        self.machine = None if self.owner else self.cfg.get('machine')      # R16747: its part of the host's names
        self.clock = clock
        self._call = call
        self.local_ids = local_ids or (lambda: ())
        # the board path the briefs and the instances' AB_BOARD name (nothing is read there): the executor's tick
        # sets it to its family's <family>/_board (core.Tick)
        self.root = os.path.abspath(self.cfg.get('root') or '.')
        self.seq = 0
        self.code_head = None   # R14600: the commit this executor process started on (cmd_executor), None: unknown
        self._events = []
        self._items = {}        # id -> the host's row as last sent (not localized: ours may grow)
        self._mine = set()      # instances claimed through this port (before the registry records them)
        self.with_events = with_events     # R14985: False = rows only (a head-thread plan reads no events)
        self.synced_t = None    # R14985: when this port last read the whole board (since 0): resynced RESYNC_S on
        # R16669: what this port's calls cost so far: calls, wall (seconds here), and the service's own account of
        # them (boardsvc.Service.timed: total, queue, parse, fold, ...); core_lib.Parts takes the difference
        self.spent = {}
        self.trouble = False    # R18251: a call did not reach the host (cmd_executor clears it before each tick)

    # ---------- transport
    def call(self, path, body=None):
        t = time.monotonic()
        try:
            got = self._ask(path, body)
        except BoardError as e:
            self.trouble = self.trouble or getattr(e, 'unreachable', False)
            raise
        took = got.pop('took', None) if self.owner and isinstance(got, dict) else None
        for k, v in dict(took if isinstance(took, dict) else {}, calls=1, wall=time.monotonic() - t).items():
            self.spent[k] = self.spent.get(k, 0) + v
        return got

    def _ask(self, path, body=None):
        from ..remote import RemoteError, call
        from ..boardclient import ServiceError
        try:
            if self._call is not None:
                return self._call(path, dict(body or {}))
            if self.owner and self.cfg.get('fdir') and inproc():
                return self._inproc(path, body)
            if self.owner and self.cfg.get('fdir') and not self.cfg.get('url'):
                self._find_service()        # R14985: the daemon's port is made before the service may run
            try:
                return call(self.cfg, path, body)
            except RemoteError as e:
                # R14783: the owner's board service got a new port when it restarted: read its record once more
                if not (self.owner and self.cfg.get('fdir') and getattr(e, 'code', 4) == 5):
                    raise
                self._find_service(e)
                return call(self.cfg, path, body)
        except RemoteError as e:
            if getattr(e, 'code', 4) == 3:
                raise Conflict(str(e)) from None
            if self.owner and getattr(e, 'code', 4) == 5:
                raise ServiceError(str(e)) from None    # R14985: the caller waits for the service (core.Tick.run)
            err = BoardError(str(e))
            err.unreachable = getattr(e, 'code', 4) == 5 or getattr(e, 'status', 0) >= 500
            raise err from None

    def _find_service(self, err=None):
        """Read the owner's board service record (ownerexec.owner_config) into cfg; none: ServiceError."""
        from ..boardclient import ServiceError
        from .ownerexec import owner_config
        try:
            self.cfg.update(owner_config(self.cfg['fdir']))
        except ValueError as e:
            raise ServiceError(str(err or e)) from None

    def _inproc(self, path, body):
        """R14985: AB_BOARD_TRANSPORT=inproc (tests): the call answered in this process by memberwork.handle, its
        body and reply put through JSON as over the wire, the Board on this port's clock (a test tick's `now`)."""
        from .. import memberwork
        from ..boardclient import _wire
        from ..members import OWNER
        body = _wire(dict(body or {}, api=memberwork.API_VERSION))
        if path == '/api/member/watch':     # R14987: held as the service holds it (boardwatch's thread), own clock
            return _wire(memberwork.held_watch(self.cfg['fdir'], OWNER, body))
        memberwork.CLOCK.board = self.clock
        try:
            return _wire(memberwork.handle(path, self.cfg['fdir'], OWNER, body))
        except memberwork.MemberApiError as e:
            if e.http == 409:
                raise Conflict(str(e)) from None
            raise BoardError(str(e)) from None
        finally:
            memberwork.CLOCK.board = None

    def watch(self, since, hold_s):
        """R14987: the board's change stamp, the call held up to `hold_s` while it is still `since` (memberwork
        held_watch, R14997's call, shared with the console's push): daemon/boardwatch.py's subscription."""
        if not self.owner:
            self._host_only('watch')
        body = {'hold_s': hold_s}
        if since is not None:
            body['since'] = since
        return self.call('/api/member/watch', body).get('stamp')

    def hold(self, since, code, hold_s):
        """R18251: a member's held look (daemon/boardwatch.HostWatch, in its own thread): the host answers when a card
        in scope changed after `since`, when its program is not `code` any more, else after hold_s (memberwork
        held_items). Changes nothing on this port: the tick it wakes reads the board itself (load)."""
        return self._ask('/api/member/items', {'since': since, 'code': code, 'hold_s': hold_s})

    def owner_call(self, method, *args, **kwargs):
        """R14783: one Board method on the host's board (/api/member/call, memberwork.OWNER_CALLS): the owner only."""
        if not self.owner:
            self._host_only(method)
        return self.call('/api/member/call', {'method': method, 'args': list(args), 'kwargs': kwargs}).get('value')

    # ---------- instance names
    def w(self, inst):
        """-> the host's name part of local instance `inst`: the owner's as it is, a member's wire()."""
        return str(inst) if self.owner else wire(inst)

    def _ours(self):
        ids = set(self.local_ids()) | self._mine
        if self.owner:
            return {i: i for i in ids}
        out = {f'm.{self.member}.{wire(i)}': i for i in ids}     # R16747: also the ones from before it had a token
        if self.machine:
            out.update({f'm.{self.member}.{self.machine}-{wire(i)}': i for i in ids})
        return out

    def here(self, inst):
        """R16747: is `inst` (an instance in what the host sent) this executor's, not one on another machine of the
        same member? One that names no machine is from before executors had tokens, when there was one."""
        return not self.machine or machine_of(inst) in (None, self.machine)

    @staticmethod
    def _loc(name, ours):
        if isinstance(name, str):
            if name.startswith('instance:'):
                return 'instance:' + ours.get(name[9:], name[9:])
            return ours.get(name, name)
        return name

    def localize(self, d, ours=None):
        ours = self._ours() if ours is None else ours
        d = dict(d)
        for k in ('instance', 'poster', 'cancel_by', 'done_instance'):
            if k in d:
                d[k] = self._loc(d[k], ours)
        if isinstance(d.get('waiting'), dict) and 'instance' in d['waiting']:
            d['waiting'] = dict(d['waiting'], instance=self._loc(d['waiting']['instance'], ours))
        if isinstance(d.get('delivered_to'), dict) and 'to' in d['delivered_to']:
            d['delivered_to'] = dict(d['delivered_to'], to=self._loc(d['delivered_to']['to'], ours))
        if isinstance(d.get('runs'), list):
            d['runs'] = [dict(r, instance=self._loc(r.get('instance'), ours)) if isinstance(r, dict) else r
                         for r in d['runs']]
        return d

    def _inst(self, inst):
        """-> the `instance` field of a call: ours by its host name, None for the executor itself."""
        if not inst or inst in ('daemon', 'auto') or str(inst).startswith('m.'):
            return None
        return self.w(inst)

    # ---------- reading
    def load(self, now=None):
        if self.owner and self.seq and (self.synced_t is None or self.clock() - self.synced_t >= RESYNC_S):
            self.reset()      # R14985: now and then the whole board again (a card compacted away, a file rewritten)
        since = self.seq
        got = self.call('/api/member/items', {'since': since} if self.with_events else {'since': since,
                                                                                         'events': False})
        if self.owner and since and int(got.get('seq') or 0) < since:
            self.reset()      # the board went back (restored, a test's new board): read all of it
            return self.load(now)
        if not since:
            self._items, self._events = {}, []
            self.synced_t = self.clock()
        ours = self._ours()
        rows = got.get('items') or []
        rows = rows.values() if isinstance(rows, dict) else rows
        # R14595: the host sends only the cards changed after `since`: the rest are as the last reply had them
        self._items.update({r['id']: r for r in rows})
        if self.owner and since:
            # R14985: a card's `children` grows when a child is posted, with no event on the card itself
            kids = {}
            for r in sorted(self._items.values(), key=lambda r: r.get('seq') or 0):
                if r.get('parent') in self._items:
                    kids.setdefault(r['parent'], []).append(r['id'])
            for i, r in self._items.items():
                if 'children' in r and r['children'] != kids.get(i, []):
                    self._items[i] = dict(r, children=kids.get(i, []))
        items = {i: self.localize(r, ours) for i, r in self._items.items()}
        new = [self.localize(e, ours) for e in got.get('events') or () if (e.get('seq') or 0) > self.seq]
        self._events = (self._events + sorted(new, key=lambda e: e['seq']))[-EVENTS_KEEP:]
        self.seq = max(self.seq, int(got.get('seq') or 0))
        return list(self._events), items

    def reset(self):
        """Forget what was read: the next load reads the whole board (since 0)."""
        self.seq, self._items, self._events, self.synced_t = 0, {}, [], None

    def events(self):
        return list(self._events)

    def fold(self, events=None, now=None):
        return self.load(now)[1]

    def last_seq(self, events=None):
        return self.seq

    def alive(self):
        """The owner's executor: the board's alive/ marks (last_activity, member_live); a member's: none."""
        return dict(self.owner_call('alive') or {}) if self.owner else {}

    def exists(self):
        return True

    # ---------- the calls of the executor's steps
    def claim(self, item_id, by, instance, lease_s=None, expect='open', extra=None):
        body = {'id': item_id, 'instance': self.w(instance)}
        if self.owner:      # R14783: Board.claim's own arguments (memberwork.owner_claim)
            body.update({'as': by, 'lease_s': lease_s, 'steal': expect == 'claimed', 'extra': extra})
        got = self.call('/api/member/claim', body)
        self._mine.add(instance)
        return got

    def release(self, item_id, instance):
        return self.call('/api/member/release', {'id': item_id, 'instance': self.w(instance)})

    def touch(self, instance):
        try:
            self.heartbeat([instance])
        except BoardError:
            pass

    def heartbeat(self, instances):
        ids = [self.w(i) for i in instances if i]
        return self.call('/api/member/heartbeat', {'instances': ids}) if ids else {}

    def post(self, kind, to, frm, title, body='', after=(), refs=(), instance=None, urgent=False, type=None,
             wait=False, options=(), recommend=None, parent=None, **_kw):
        if self.owner:      # R14985: the owner's daemon posts as on its own board (Board.post, every argument)
            return self.owner_call('post', kind, to, frm, title, body, list(after or ()), list(refs or ()), instance,
                                   urgent=urgent, type=type, wait=wait, options=list(options or ()),
                                   recommend=recommend, parent=parent, **_kw)
        got = self.call('/api/member/post', {
            'instance': self._inst(instance), 'from': frm, 'kind': kind, 'to': to, 'title': title, 'body': body,
            'after': list(after or ()), 'refs': list(refs or ()), 'options': list(options or ()),
            'recommend': recommend, 'parent': parent, 'type': type})
        return dict(got, seq=got.get('seq'), ts=got.get('ts'))     # handoff.write_handoff reads both

    def note(self, item_id, text, by=None, instance=None, child=None, relay=None, member=None):
        if self.owner:
            return self.owner_call('note', item_id, text, by, instance, child=child, relay=relay,
                                   **({'member': member} if member else {}))
        return self.call('/api/member/note', {'id': item_id, 'text': text, 'instance': self._inst(instance)})

    def read(self, item_id, by, instance=None):
        if self.owner:
            return self.owner_call('read', item_id, by, instance)
        return self.call('/api/member/read', {'id': item_id, 'by': by, 'instance': self._inst(instance)})

    def hand_over(self, qid, to, via):
        """= Board.hand_over: -> True when the answer to `qid` is (now) `to`'s."""
        def w(x):
            if isinstance(x, str) and x.startswith('instance:'):
                return 'instance:' + self.w(x[9:])
            return x
        return bool(self.call('/api/member/deliver', {'id': qid, 'to': w(to), 'via': w(via)}).get('handed'))

    def move_claims(self, src, dst):
        """R14733: every card instance `src` holds becomes `dst`'s in one host write each (/api/member/hand_over,
        Board.claim expect='claimed'): a rotation successor takes its predecessor's cards without them going back
        to the queue. -> the ids moved."""
        got = self.call('/api/member/hand_over', {'from_instance': self.w(src), 'to_instance': self.w(dst)})
        return list(got.get('moved') or [])

    def proc_gates(self):
        """As Board.proc_gates: a pid means nothing across machines, so each machine's executor meets only its own
        instances' proc: waits (the owner's: no member's m.* ones; a member's: none of their other machines')."""
        out = {}
        for it in self.fold().values():
            w = it.get('waiting')
            if it['state'] != 'claimed' or not w:
                continue
            if str(w.get('instance') or '').startswith('m.') if self.owner else not self.here(w.get('instance')):
                continue
            for on in w.get('on') or ():
                if on.startswith('proc:') and on not in (w.get('resolved') or ()):
                    out.setdefault(int(on[5:]), []).append(it['id'])
        return out

    def resolve_proc(self, pid, note=None):
        return list(self.call('/api/member/resolve_proc', {'pid': int(pid), 'note': note}).get('ids') or [])

    def resolve_restart(self, item_id, head):
        """R14600: this executor runs the code of `head`: the host meets card `item_id`'s restart:daemon when that
        code has the card's change (memberwork.resolve_restart) -> its reply {id, met, state, why?}. The owner's
        restart waits are the host daemon's own (core_waits), never asked here."""
        if self.owner:
            self._host_only('resolve_restart')
        return self.call('/api/member/resolve_restart', {'id': item_id, 'head': head})

    def ran(self, item_id, instance, model, effort):
        """R14213's model record: the owner's goes on the board as on the daemon's; a member's none (each person's
        own setting)."""
        return self.owner_call('ran', item_id, instance, model, effort) if self.owner else None

    def _host_only(self, name):
        raise NotImplementedError(f'{name}: the host daemon\'s work, not part of the executor protocol')

    # ---------- R14985: the owner's daemon's global steps (memberwork.OWNER_CALLS; a member's executor: none)
    def append(self, *a, **kw):
        # an event with a check callable cannot cross the service: each caller has its own call (give_back, ...)
        self._host_only('append')

    def _global(self, name, *a, **kw):
        if not self.owner:
            self._host_only(name)
        return self.owner_call(name, *a, **kw)

    def grant(self, item_id, instance, via=None):
        return self._global('grant', item_id, instance, via=via)

    def host_off(self, item_id):
        return self._global('host_off', item_id)

    def reopen(self, item_id, answers=None):
        return self._global('reopen', item_id, answers=answers)

    def release_user_wait(self, item_id, answers=None, retake=False):
        return self._global('release_user_wait', item_id, answers=answers, retake=retake)

    def cancel(self, item_id, instance, reason=''):
        return self._global('cancel', item_id, instance, reason=reason)

    def done(self, item_id, instance, result, force=False, extra=None):
        return self._global('done', item_id, instance, result, force=force, extra=extra)

    def settle(self):
        return self._global('settle')

    def resolve_expired_waits(self, now, default_deadline_s=None):
        return self._global('resolve_expired_waits', now, default_deadline_s)

    def release_dropped_waits(self):
        return self._global('release_dropped_waits')

    def mark_merge(self, item_id, state, fix=None, landed=None):
        return self._global('mark_merge', item_id, state, fix=fix, landed=landed)

    def mark_merges(self, marks):
        return self._global('mark_merges', marks)

    def land_plan(self, item_id, base, landed=None, reason=None):
        return self._global('land_plan', item_id, base, landed=landed, reason=reason)

    def drop_merge(self, item_id, reason, by, instance, superseded_by=None):
        return self._global('drop_merge', item_id, reason, by, instance, superseded_by=superseded_by)

    def compact(self, keep_s, now=None, keep_n=0):
        got = self._global('compact', keep_s, now, keep_n=keep_n)
        self.reset()        # the folded cards moved to the snapshot: read the board whole next time
        return got

    def retire_alive(self, older_than, keep=()):
        return self._global('retire_alive', older_than, sorted(k for k in keep if k))

    def give_back(self, item_id, holder):
        """memberwork.give_back: an approved stale claim back to the queue while `holder` still holds it."""
        return bool(self._global('give_back', item_id, holder))

    def board_records(self, since_t=None):
        """famcount.board_records of this board, read by the service (count: gates)."""
        return self._global('board_records', since_t)

    def fire_rechecks(self, now, merges_since, count_since=None, default_deadline_s=None, own_start=None,
                      measure=None):
        """Board.fire_rechecks: planned here (board.plan_rechecks), written there (apply_rechecks)."""
        if not self.owner:
            self._host_only('fire_rechecks')
        facts = WaitFacts(merges_since, count_since, default_deadline_s=default_deadline_s, own_start=own_start)
        plan = plan_rechecks(self.fold(), now, facts, count_since is not None, default_deadline_s, measure)
        return [tuple(x) for x in self.owner_call('apply_rechecks', plan)] if plan else []

    def resolve_restarts(self, proc, started_t, loaded=None):
        """Board.resolve_restarts: `loaded` asked here for each card it would judge, the answers sent with each
        card's wait key (memberwork.resolve_restarts_keyed: a wait re-pointed meanwhile keeps waiting)."""
        if not self.owner:
            self._host_only('resolve_restarts')
        from ..memberwork import restart_key
        key, pairs = f'restart:{proc}', []
        for it in self.fold().values():
            w = it.get('waiting')
            if not (w and it['state'] == 'claimed' and key in w['on'] and key not in (w.get('resolved') or ())):
                continue
            if loaded and (w.get('commit') or it.get('merge')):
                pairs.append([restart_key(it), loaded(it)])
        return self.owner_call('resolve_restarts_keyed', proc, started_t, pairs)


_PORTS = {}


def watch_port(fdir):
    """R14987: a port of its own for the board watch thread (boardwatch.py): the owner token on the family's board
    service, nothing kept (it only asks for the board's change stamp)."""
    from ..control.common import paths
    from ..members import OWNER
    fdir = os.path.abspath(fdir)
    from ..board_base import _clock
    return RemoteBoard({'member': OWNER, 'fdir': fdir, 'family': paths(fdir)['name'], 'root': paths(fdir)['board']},
                       _clock, with_events=False)


def owner_port(fdir, clock=None, head=False):
    """R14985: the owner's daemon's board -- the family's board service with the owner token, as the owner
    executor's (ownerexec.owner_config; the service's record read at the first call, again after it restarted).
    One port per family and thread kind is kept, so each load reads only what changed (items {since}); `head`: the
    head thread's own (rows only). AB_BOARD_TRANSPORT=inproc (tests): a new one each time, answered in-process."""
    from ..control.common import paths
    from ..members import OWNER
    fdir = os.path.abspath(fdir)
    from ..board_base import _clock
    clock = clock or _clock
    key = (os.path.normcase(fdir), bool(head))
    port = None if inproc() else _PORTS.get(key)
    if port is None:
        port = RemoteBoard({'member': OWNER, 'fdir': fdir, 'family': paths(fdir)['name'],
                            'root': paths(fdir)['board']}, clock, with_events=not head)
        if not inproc():
            _PORTS[key] = port
    port.clock = clock
    port.root = paths(fdir)['board']
    return port


def remote_config(path):
    """-> the executor's settings file (JSON): url, family, token, member (root, machine optional)."""
    with open(path, encoding='utf-8-sig') as fh:
        cfg = json.load(fh)
    miss = [k for k in ('url', 'family', 'token', 'member') if not cfg.get(k)]
    if miss:
        raise ValueError(f'{path}: missing {", ".join(miss)}')
    cfg['url'] = cfg['url'].rstrip('/')
    return cfg
