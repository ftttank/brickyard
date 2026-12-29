"""The board: an append-only event log addressed to workload names.

Files in a board directory:
  board.jsonl        the live log, one JSON event per line; each event carries its seq (1, 2, 3, ... over the
                     board's whole life: a compacted board.jsonl starts past 1 and may skip seqs)
  snapshot.json      items folded out of board.jsonl by `compact()` (R1024): finished more than N days ago.
                     {last_seq, items: {id: folded item + snap_seq + archived months}}. fold() starts from it
                     and applies only events with seq > the item's snap_seq, so seqs and cursors never change
  archive/YYYY-MM.jsonl  every event compact() took out of board.jsonl, verbatim, by month (nothing is deleted)
  board.lock         lock file guarding appends (and compaction)
  board.md           regenerated human view (never edited by hand)
  alive/<instance>   last-seen epoch of an instance (renews its leases)
  cursors/<instance> last seq shown to that instance's inbox

Item states: open -> claimed -> done | cancelled. A claim is compare-and-swap:
validated under the lock against the folded state. A claim whose lease ran out
(no activity by the claiming instance for lease_s) folds back to open.

Done means the change is live and the user can see it (board R300), with one stage the board tracks itself
(R8198): a card done on a worktree branch the merge queue has not landed yet carries a `merge` record
(pending / failed) and shows as "delivered, awaiting merge"; the daemon marks it merged when the branch lands
(Board.mark_merge) and then posts the card's `--after-merge` step, if any, as a new card under it. Nobody
waits for a merge. Work that is handed on, half done, or
merged but waiting for a process restart stays claimed with a `waiting` record (`ab wait`): what it waits
on (`restart:<proc>`, `child:<id>`, `after:<id>`, `children`, `user`) and the result it will finish with.
A waiting item does not lapse. When nothing it waits on is pending any more, `settle()` marks it done by
itself. A child item (posted with `parent`) copies its result onto the parent when it is done, and the
parent cannot be done while a child is live.
"""
import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from . import wakeup
from .lock import FileLock
# R3063: board.py was split by concern; every name the modules below define stays importable as
# brickyard.board.<name> (callers, tests and monkeypatches use this module).
from .board_base import (  # noqa: F401
    AUTO, BROADCAST, CLAIMABLE, COUNT_BOARD_FIELDS, COUNT_PATTERN_MAX, COUNT_TEXT_MAX, DEFAULT_LEASE_S, HUMAN,
    ITEM_ID_RE, KINDS, LIVE, OLD_DIR, OLD_KINDS, POKE_OPS, RECHECK_LINE_RE, RECHECK_NONE_RE, VERIFY_RE, WAIT_RE,
    _ARCHIVE_CACHE, _SNAP_CACHE, BoardError, Conflict, _archive_index, _clock, _dur_text, _get, _positive, renamed,
    _inherit_discuss, _inherit_modify, _read_jsonl, _safe, addressed_to, atomic_write, has_read, is_discuss,
    PROMPTS, carried_modify, join_modify, is_person_reader, may_modify, poke_path, read_poke, reader_of, MEMBER_PREFIX,
    member_of_instance, member_wait, host_member, runner_of)
from . import board_cycle
from . import board_overlap as overlap
from . import board_repair as repair
from .prompttext import texts

TEXT = texts(__file__)

_LOG_SHARED = {}          # R15797: normcase(board.jsonl) -> (st_ino, bytes consumed, last bytes before that, events)
_LOG_SHARED_LOCK = threading.Lock()
_TAIL_CHECK = 64
_CORES = {}               # R16669: normcase(board.jsonl) -> (events, snapshot, (cards, last_act)): Board._shared_core
_NO_SNAP = {'last_seq': 0, 'items': {}}     # a board without a snapshot: one object, so _shared_core sees it unchanged
_CORE_LOCKS = {}          # normcase(board.jsonl) -> the lock its core is built under
_ALIVE_SEEN = {}          # R16669: normcase(alive dir) -> {name: (mtime_ns, size, value)}: Board.alive
ALIVE_SETTLED_NS = 2 * 10 ** 9     # a mark written this recently is read again: its next write may carry the same stamp
SPENT = threading.local() # R16669: .secs = a dict this thread's board reads add their seconds to (boardsvc), or unset


@contextmanager
def _spent(name):
    secs = getattr(SPENT, 'secs', None)
    if secs is None:
        yield
        return
    t = time.perf_counter()
    try:
        yield
    finally:
        secs[name] = secs.get(name, 0.0) + time.perf_counter() - t


def _parse_lines(chunks):
    out = []
    for line in chunks:
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:     # also a UnicodeDecodeError
                pass   # a torn line (see Board.events)
    return out


def read_log_shared(log):
    """R15797: Board.events of `log` (same lines, same skipping of torn ones), each complete line parsed once per
    process: a call reads only the bytes appended since the last one. The log is append-only; compact() replaces
    the file (atomic_write: a new st_ino), and the bytes just before the part already read are compared too, so
    a rewritten log is read again whole. A last line without its newline yet is parsed for this answer but read
    again next time. -> a list shared with later callers (and its events): read only; the same list object while
    nothing was appended (Board._shared_core goes by that)."""
    try:
        st = os.stat(log)
    except OSError:
        return []
    key = os.path.normcase(os.path.abspath(log))
    with _LOG_SHARED_LOCK:
        hit = _LOG_SHARED.get(key)
        try:
            with open(log, 'rb') as fh:
                base, start = [], 0
                if hit and hit[0] == st.st_ino and st.st_size >= hit[1]:
                    tail = hit[2]
                    fh.seek(hit[1] - len(tail))
                    if fh.read(len(tail)) == tail:
                        base, start = hit[3], hit[1]
                fh.seek(start)
                data = fh.read()
        except OSError:
            return []
        if start and not data:
            return base
        cut = data.rfind(b'\n') + 1          # the complete lines; a half last line is read again next time
        evs = base + _parse_lines(data[:cut].split(b'\n'))
        if cut:
            tail = ((hit[2] if base else b'') + data[:cut])[-_TAIL_CHECK:]
            _LOG_SHARED[key] = (st.st_ino, start + cut, tail, evs)
        rest = _parse_lines([data[cut:]])
        return evs + rest if rest else evs


def _proc_side(it, member):
    """R14595: is `it`'s proc: wait on this side's machine (the owner's when `member` is None, else that member's)?"""
    return member_wait(it, member) if member else not member_wait(it)
from .board_overlap import fold_into as _fold_into
# R8894: posters that are programs, not workers (no instance): the `modify` they pass is kept as stated
SYSTEM_POSTERS = ('daemon', 'reconcile')
from .board_text import (  # noqa: F401
    CHAIN_WHY, DELETE_RE, NOTE_POINTER_MIN, NOTE_POINTER_RE, NOTE_REF_RE, QUOTE_MARK, _merge_commits,
    DETAIL_CLOSE, DETAIL_OPEN, FIELDS, compose_fields, family_board, records_in_answer, split_details,
    CONCLUSION_MAX, conclusion_problem, conclusions, short_result, BASIS_MAX, basis_problem, result_rounds,
    parse_checklist, qualify_ids, split_family_id,
    RESULT_FIELDS, basis_text, checklist_text, event_fields, event_text, fields_text, legacy_fields, make_fields,
    item_rounds, recheck_set,
    answer_left_in_note, answer_taken, asked_item, compose_result, delete_words, full_answer, direct_why, followups, host_tasks,
    is_question, is_user_task, knowledge_missing, late_user_notes, links, note_refs, question_owner, walk_links, round_questions, round_unanswered, subtree)
from .board_waits import (  # noqa: F401
    WaitFacts, _Already, _children_only, awaiting_merge, merge_tracked, _holds_card, _mark_delivered, _still_waiting, answers_not_acted_on,
    card_waits, check_undelivered, child_blocks, claim_questions, children_all_read, count_pattern_error, count_record_text,
    count_since, delivered_to, dep_met, dep_word, deps_done, merge_holds, live_parts, merges_after, own_merge_start, pending_waits, split_recheck, unmet_deps, waiting_on,
    settled_result, shown_items, unread_answer, user_has_read, wait_deadline_at, wait_deadline_s, wait_gate,
    waits_for, woken_by_answers)
from .plans import plan_id
from .board_options import bundled_options, option_answer, parse_option, picked_option  # noqa: F401


def _round(e, key):
    """R9109-1 -> what fold keeps of the round a done (`key` 'result') / wait ('note') event hands in: its
    `fields` (event_fields: an old event converted on read). R9109-3: no text copies of its parts any more;
    readers take them from the fields (board_text.item_rounds)."""
    return {'fields': event_fields(e, key)}


def _ends_line(path):
    """R13890: is `path` empty or does it end with a newline (no half-written line at its end)?"""
    with open(path, 'rb') as fh:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            return True
        fh.seek(-1, os.SEEK_END)
        return fh.read(1) == b'\n'


def _new_words(it):
    """R3954: an item folded from before the rename reads with the new word (kind changed)."""
    it['kind'] = OLD_KINDS.get(it.get('kind'), it.get('kind'))
    it.pop('intent', None)      # R4035: the field is gone; an archived item from before still carries it
    return it


def _resumes(items, it, w):
    """Does the met wait `w` of card `it` go back to open (settle's release) rather than settle to done? A
    `resume` wait (R212), or one an answer to the user woke that nobody else holds and its workload has not read
    (R3865). settle() and Board._refuse_met_resume (R8286) share it."""
    return bool(w.get('resume')) or any(
        delivered_to(items[q]) in (None, it['id']) and not answer_taken(items, items[q], it.get('to'))
        for q in woken_by_answers(items, w))


def _refuse_handed_off(items, instance, item_id):
    """R5693: an instance whose hand-off is on the board (handoff.write_handoff: posted by it, or by the daemon for
    it when it stopped it — a grant, a cold wake, a plan limit) is finished: its claims were released for the
    successor. A claim or renew from it in its stop grace window would take the item back from that successor
    and leave it on a dead instance (yhmud R666: the worktree successor's claim failed, a stale proposal followed)."""
    if not instance:
        return
    for o in items.values():
        if o.get('poster') == instance and o.get('kind') == 'notice' and o.get('type') == 'handoff':
            raise Conflict(TEXT('handed-off', card=item_id, instance=instance, notice=o["id"]))


class _AlreadyHeld(Exception):
    """Board.claim's check to Board.claim: the instance holds the card already, nothing to write."""


class Board:
    """`shared` (R16669; the board service's boards, memberwork._board and boardview.open_board): events() parses
    each log line once per process and fold() replays an unchanged log once for all callers. What they return is
    then shared: a caller may write a card's own keys (each fold gives new card dicts) but nothing inside its
    values (its lists, its notes), nor the events."""
    shared = False

    def __init__(self, root, clock=None, shared=False):
        self.root = os.path.abspath(root)
        self.shared = shared
        self.clock = clock or _clock
        self.log = os.path.join(self.root, 'board.jsonl')
        self.lockfile = os.path.join(self.root, 'board.lock')
        self.snapfile = os.path.join(self.root, 'snapshot.json')
        self.archdir = os.path.join(self.root, 'archive')
        self.pokefile = poke_path(self.root)

    # ---------- storage ----------
    def ensure(self):
        os.makedirs(os.path.join(self.root, 'alive'), exist_ok=True)
        os.makedirs(os.path.join(self.root, 'cursors'), exist_ok=True)
        if not os.path.exists(self.log):
            open(self.log, 'a', encoding='utf-8').close()

    def exists(self):
        return os.path.isfile(self.log)

    def events(self):
        if self.shared:
            with _spent('parse'):
                return self.events_shared()
        if not os.path.exists(self.log):
            return []
        out = []
        with open(self.log, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass  # a torn line (a write cut off mid-line; append starts the next on its own line): skip it
        return out

    def events_shared(self):
        """R15797: events(), each line parsed once per process (read_log_shared): only what was appended since the
        last call is read. The list and its events are shared with every later caller: read only (the board
        service's scan, memberwork._owner_scan, sends them over the wire)."""
        return read_log_shared(self.log)

    def snapshot(self):
        """-> {'last_seq', 'items'} folded out of board.jsonl by compact() (empty without one). Cached per
        file version; callers must not mutate it (fold copies what it changes). R178: the cache is process-wide
        per path (like _archive_index): the console builds a new Board per archived card it draws, and a
        per-instance cache re-parsed the whole snapshot.json (MBs) for each one."""
        try:
            st = os.stat(self.snapfile)
        except OSError:
            return _NO_SNAP
        key = (st.st_mtime_ns, st.st_size, st.st_ino)   # ino: atomic_write's replace gives a new file
        hit = _SNAP_CACHE.get(self.snapfile)
        if hit and hit[0] == key:
            return hit[1]
        try:
            with _spent('snapshot'):
                with open(self.snapfile, encoding='utf-8') as fh:
                    snap = json.load(fh)
        except (OSError, ValueError):
            return _NO_SNAP
        snap.setdefault('last_seq', 0)
        snap.setdefault('items', {})
        _SNAP_CACHE[self.snapfile] = (key, snap)
        return snap

    def last_seq(self, events=None):
        """The highest seq ever given out (board.jsonl, else the snapshot once board.jsonl was compacted)."""
        events = self.events() if events is None else events
        return max(events[-1]['seq'] if events else 0, self.snapshot().get('last_seq') or 0)

    def archived_events(self, item_id):
        """The events of a compacted item, read back from the cold archive (oldest first)."""
        it = self.snapshot()['items'].get(item_id) or {}
        out = []
        for month in it.get('archived') or ():
            out += _archive_index(os.path.join(self.archdir, f'{month}.jsonl')).get(item_id, ())
        return sorted(out, key=lambda e: e['seq'])

    def alive(self):
        """-> {instance: last seen}. R16669: a mark is opened again only when its time or size changed (about 90
        small files a fold, 0.1 s): the listing carries both. One written under ALIVE_SETTLED_NS ago is not kept."""
        with _spent('alive'):
            return self._read_alive()

    def _read_alive(self):
        d = os.path.join(self.root, 'alive')
        key = os.path.normcase(d)
        old, seen, out = _ALIVE_SEEN.get(key) or {}, {}, {}
        try:
            with os.scandir(d) as entries:
                marks = [e for e in entries if e.name != OLD_DIR]
        except OSError:
            return out
        settled = time.time_ns() - ALIVE_SETTLED_NS
        for e in marks:
            try:
                st = e.stat()
                hit = old.get(e.name)
                if hit and hit[:2] == (st.st_mtime_ns, st.st_size):
                    out[e.name] = hit[2]
                    seen[e.name] = hit
                    continue
                with open(e.path, encoding='utf-8') as fh:
                    v = float(fh.read().strip() or 0)
            except (OSError, ValueError):
                continue
            out[e.name] = v
            if st.st_mtime_ns < settled:
                seen[e.name] = (st.st_mtime_ns, st.st_size, v)
        _ALIVE_SEEN[key] = seen
        return out

    def retire_alive(self, older_than, keep=()):
        """R333: move the liveness marks last touched before `older_than` (board clock) into alive/_old/,
        except instances in `keep` (bare or _safe names). Every reader of alive/ (leases,
        the console) only cares about recent marks, but each request opened every mark ever written (~1100
        files after 4 days on skills-setup: 10 s+ on a cold disk/AV cache). Moved, not deleted. -> names moved."""
        keep = {_safe(k) for k in keep if k}
        moved = []
        for name, t in self.alive().items():
            if name in keep or t >= older_than:
                continue
            d = os.path.join(self.root, 'alive')
            try:
                os.makedirs(os.path.join(d, OLD_DIR), exist_ok=True)
                os.replace(os.path.join(d, name), os.path.join(d, OLD_DIR, name))
                moved.append(name)
            except OSError:
                pass
        return moved

    def touch(self, instance):
        """Best-effort liveness mark (renews this instance's leases). Never raises."""
        if not instance:
            return
        try:
            self.ensure()
            atomic_write(os.path.join(self.root, 'alive', _safe(instance)), repr(self.clock()))
        except OSError:
            pass

    # ---------- fold ----------
    def fold(self, events=None, now=None):
        """-> dict id -> item (effective state at `now`)."""
        events = self.events() if events is None else events     # read before the snapshot: see compact()
        now = self.clock() if now is None else now
        alive = self.alive()
        snap = self.snapshot()
        if self.shared:
            core, last_act = self._shared_core(events, snap)
            items = {k: dict(it) for k, it in core.items()}      # what is written below stays this call's own
            for it in items.values():
                if it['waiting']:
                    it['waiting'] = dict(it['waiting'])
        else:
            items, last_act = self._replay(events, snap['items'])
        for it in items.values():
            if it['waiting']:
                it['waiting']['pending'] = pending_waits(items, it)
            if it['state'] == 'claimed' and not it['waiting']:   # a waiting item does not lapse
                seen = max(it['claim_t'], last_act.get(it['instance'], 0), alive.get(_safe(it['instance'] or ''), 0))
                it['lease_until'] = seen + it['lease_s']
                if it['lease_until'] < now:
                    it['state'] = 'open'
                    it['expired_from'] = it['by']
                    it.update(by=None, instance=None, queued_t=it['lease_until'])
        return items

    def _shared_core(self, events, snap):
        """R16669: _replay of `events` over `snap`, done once while both are the same objects (read_log_shared and
        snapshot() give the same ones while the files do not change); callers asking meanwhile wait for that one
        replay instead of each doing it. Nothing in it moves with the clock or alive/ (fold adds that per call).
        Never written to after it is made."""
        key = os.path.normcase(self.log)
        with _spent('fold'):
            with _CORE_LOCKS.setdefault(key, threading.Lock()):
                hit = _CORES.get(key)
                if hit and hit[0] is events and hit[1] is snap:
                    return hit[2]
                core = self._replay(events, snap['items'])
                _CORES[key] = (events, snap, core)
                return core

    @staticmethod
    def _replay(events, snap):
        """The events over the snapshot's cards `snap` -> (cards, {instance: time of its last event}): the part of
        fold that depends on the files only."""
        last_act = {}
        items = {k: dict(v, children=[]) for k, v in snap.items()}   # shallow; deep-copied on first event
        owned = set()

        def own(iid):                        # R16438: another item than the event's, about to be written by `e`
            if iid in snap and iid not in owned:
                items[iid] = dict(json.loads(json.dumps(snap[iid])), children=[])
                _new_words(items[iid])
                owned.add(iid)
            # R21363: changed by this event too, so whoever reads what changed since a seq (memberwork.items_view)
            # gets it again; without it the daemon kept a repaired card's old merge record for up to an hour
            items[iid]['updated'] = e['seq']
            return items[iid]
        for e in events:
            inst = e.get('instance')
            if inst:
                last_act[inst] = max(last_act.get(inst, 0), e['t'])
            op = e['op']
            sid = e.get('id')
            if sid in snap:
                if e['seq'] <= snap[sid].get('snap_seq', 0):
                    continue                 # already folded into the snapshot
                if sid not in owned:
                    items[sid] = dict(json.loads(json.dumps(snap[sid])), children=[])
                    _new_words(items[sid])                 # R3954: a snapshot from before the rename
                    owned.add(sid)
                if op == 'post':
                    continue
            if op == 'post':
                items[e['id']] = {
                    'id': e['id'], 'kind': OLD_KINDS.get(e['kind'], e['kind']), 'to': e['to'], 'from': e.get('from'),
                    'title': e['title'], 'body': e.get('body', ''), 'after': e.get('after', []),
                    'refs': e.get('refs', []), 'type': e.get('type'), 'wait': e.get('wait', False), 'state': 'open', 'by': None, 'instance': None,
                    'options': e.get('options') or [], 'recommend': e.get('recommend'),
                    'lease_s': None, 'claim_t': None, 'result': None, 'readers': [],
                    'seq': e['seq'], 't': e['t'], 'updated': e['seq'],
                    'queued_t': e['t'],   # R7240: when it last went (back) to open; the console's "queued" age
                    'parent': e.get('parent'), 'children': [], 'child_results': [], 'notes': [], 'waiting': None,
                    'route': e.get('route'), 'poster': inst, 'origin': e.get('origin'),
                    'model': e.get('model'), 'effort': e.get('effort'), 'trigger': e.get('trigger'), 'delivered_to': None,
                    'modify': e.get('modify'),      # R3556: see board_base.may_modify
                    'assignee': e.get('assignee'),  # R9163: the member whose runner works it (Board.assign)
                }
                if e.get('host_run'):               # R16744: this machine works it for its assignee
                    items[e['id']]['host_run'] = True
                if e.get('asks'):                   # R16744: a question of such a card: who is asked (post)
                    items[e['id']]['asks'] = e['asks']
                if e.get('discuss'):                # R7652: Discuss only (board_base.is_discuss)
                    items[e['id']]['discuss'] = True
                if e.get('repairs'):                # R16438: the repair card of a failed merge (board_repair)
                    repair.tag(items, own, e['id'], e['repairs'])
                if e.get('carries'):                # R16536: it brings that plan's commits into base (core_plans)
                    items[e['id']]['carries'] = e['carries']
                if e.get('needs_changes'):          # R14079: the answer box asks for Allow changes
                    items[e['id']]['needs_changes'] = True
                if e.get('hands_over') in items:    # R3056: a forward item takes the answer to that question
                    _mark_delivered(items, owned, snap, e['hands_over'], e['id'], 'post', e)
                if 'touches' in e:                  # R13205: where it will change (board_overlap)
                    items[e['id']]['touches'] = list(e['touches'])
                if e.get('folded_into'):            # R13205: merged into an open card that changes the same files
                    _fold_into(items, owned, snap, e)
                continue
            it = items.get(e.get('id'))
            if it is None:
                continue
            if op == 'ran':                  # R14213: model / effort of an instance that worked it (Board.ran)
                old = next((r for r in it.get('runs') or [] if r.get('instance') == inst), None)
                row = {'instance': inst, 'model': e.get('model'), 'effort': e.get('effort'),
                       't': old['t'] if old else e['t']}
                keep = [r for r in it.get('runs') or [] if r.get('instance') != inst]
                # neither value: the instance did not work it after all (its model / effort was refused)
                it['runs'] = sorted(keep + ([row] if row['model'] or row['effort'] else []), key=lambda r: r['t'])
                continue                     # a record only: not a change the card's readers have to see
            it['updated'] = e['seq']
            if op == 'claim':
                # R4799: last_claim_t outlives a release/done: the questions asked in that claim are one round
                it.update(state='claimed', by=e['by'], instance=inst, lease_s=e['lease_s'], claim_t=e['t'],
                          last_claim_t=e['t'], last_instance=inst)     # R16747: who had it last (memberwork.claim)
                if 'git_base' in e:         # gittrack: repo HEADs when this claim was taken
                    it['git_base'] = e['git_base']
                it['member'] = e.get('member')   # R9163: claimed by a member's runner over the API (memberwork)
            elif op == 'assign':             # R9163: the owner (or a member's own post) names whose card it is
                it['assignee'] = e.get('member') or None
                it.pop('host_run', None)
                if e.get('host_run'):        # R16744: as on a post
                    it['host_run'] = True
                if e.get('modify') is False and it.get('modify') is not False:     # R16744: may not change code
                    it['modify_before'], it['modify'] = it.get('modify'), False
                elif not e.get('member') and 'modify_before' in it:     # taken back by the owner: as it was
                    it['modify'] = it.pop('modify_before')
            elif op == 'release':
                it.update(state='open', by=None, instance=None, claim_t=None, queued_t=e['t'])
                if e.get('unfold'):           # R13205: its merged-into card was cancelled; done on its own now
                    it.update(waiting=None, folded_into=None, unfolded_from=it.get('folded_into'))
                elif e.get('drop_wait'):        # R2536: a stuck `user` wait dropped so the item re-queues
                    note = ((it.get('waiting') or {}).get('note') or '').strip()
                    if note:                  # R6617: the user has read this result; the next instance adds to it
                        w = it['waiting']
                        it['given'] = list(it.get('given') or []) + [{'t': w['t'], 'text': note,
                                                                      'fields': w.get('fields')}]   # R9109-1
                        by_member = member_of_instance(w.get('instance'))
                        if by_member:         # R16637: whose words that round is, once its instance is gone
                            it['given'][-1]['member'] = by_member
                    it['waiting'] = None
                if e.get('answers'):          # R2988: the answered questions that woke it (see ack_answers)
                    it['resumed_answers'] = list(e['answers'])
                    for q in e['answers']:    # R3056: ...and that item now holds each of those answers
                        _mark_delivered(items, owned, snap, q, it['id'], 'resume', e)
            elif op == 'reopen':             # R3865: a done card the user's answer comes back to (Board.reopen)
                it['reopened'] = {'t': e['t'], 'result': it.get('result'), 'answers': list(e.get('answers') or [])}
                it.update(state='open', by=None, instance=None, claim_t=None, result=None, closed_t=None,
                          waiting=None, readers=[], given=None, queued_t=e['t'])   # R6617: the old result already holds the given
                if e.get('answers'):
                    it['resumed_answers'] = list(e['answers'])
                    for q in e['answers']:
                        _mark_delivered(items, owned, snap, q, it['id'], 'reopen', e)
            elif op == 'reask':              # R5293: old logs only (Clarify, removed R7652): a Q&A card asked again
                it['rounds'] = list(it.get('rounds') or []) + [
                    {'body': it.get('body') or '', 'result': it.get('result'), 'picked': it.get('picked'),
                     'asked_t': it.get('t'), 'answered_t': it.get('closed_t')}]
                it.update(body=e.get('body') or '', state='open', by=None, instance=None, claim_t=None, result=None,
                          given=None,
                          closed_t=None, readers=[], delivered_to=None, picked=None, allow=None, done_trigger=None, t=e['t'], queued_t=e['t'])
            elif op == 'handover':           # R3056: who a user's answer was handed to (None: the hand-over failed)
                it['delivered_to'] = {'to': e['to'], 'via': e.get('via'), 't': e['t']} if e.get('to') else None
            elif op == 'done':
                if e.get('rewrite'):        # R6617: `--rewrite`: the conclusion changed, this result replaces all
                    it['given'] = None
                res = event_text(e)         # R9109-1: put together from the event's fields when it has no text
                if it.get('given'):         # R6617: the event holds what this instance added; result = the whole
                    it['result_added'] = res
                    res = compose_result(it['given'], res)
                # R9109-1: this round's fields (conclusion, basis, checklist, …); a settled wait carries its own
                it.update(state='done', result=res, closed_t=e['t'], done_instance=inst, **_round(e, 'result'))
                if it['waiting']:
                    it['waited'], it['waiting'] = it['waiting'], None
                if 'commits' in e:          # gittrack: the task's own commits, per repo
                    it['commits'] = _merge_commits(it.get('commits'), e['commits'])
                if e.get('trigger'):        # R2717: the user's answer from the console: what sent it
                    it['done_trigger'] = e['trigger']
                if e.get('picked'):         # R4799: answered by picking an option (or rows), not by typing
                    it['picked'] = e['picked']
                if e.get('allow'):          # R7096 A: answered with Allow changes ticked (the authorization)
                    it['allow'] = True
                if e.get('recheck'):        # R2388: closed as delivered; its recheck runs on as a monitor
                    it['recheck'] = dict(e['recheck'], fired=None)
                if e.get('merge'):          # R8198: delivered on a branch the merge queue has not landed yet
                    it['merge'] = dict(e['merge'], state='pending', t=e['t'], handed_t=e['t'])
                    repair.share(items, own, it, e['t'])
                if e.get('after_merge'):    # R8198: the step the board hands on once that branch lands
                    it['after_merge'] = e['after_merge']
                if e.get('delivery'):       # R9163: a member's branch + commit on GitHub (memberwork.done)
                    it['delivery'] = dict(e['delivery'])
                if e.get('timing'):         # R10241-4: a member card's segments, seconds (memberwork.TIMING)
                    it['timing'] = dict(e['timing'])
            elif op == 'merge':              # R8198: where the delivered branch stands (Board.mark_merge)
                it['merge'] = dict(it.get('merge') or {}, state=e['state'], t=e['t'],
                                   fix=e.get('fix') or (it.get('merge') or {}).get('fix'),
                                   followup=e.get('followup') or (it.get('merge') or {}).get('followup'),
                                   # R12135: the base commit that landed it, written once, with 'merged'
                                   landed=e.get('landed') or (it.get('merge') or {}).get('landed'))
                if e.get('base'):            # R16253: its plan's branch went into base (Board.land_plan)
                    it['merge'].update(base=e['base'], plan=e.get('plan'))
                if e['state'] == 'dropped':  # R8746: given up on (ab merge drop)
                    it['merge'].update(reason=e.get('reason'), by=e.get('by'), superseded_by=e.get('superseded_by'))
                elif e['state'] == 'merged':
                    repair.land(items, own, it)
                elif e.get('fix') in items:  # R16438: a log from before the `repairs` field has the tag here
                    repair.tag(items, own, e['fix'], repair.origins_of(items, [it['id']]))
                    if items[e['fix']]['state'] not in LIVE:       # closed and compacted: its events come no more
                        repair.share(items, own, items[e['fix']], e['t'])
            elif op == 'recheck_fired':      # R2388: the recheck's data is in (or its deadline passed): card posted
                if it.get('recheck'):
                    it['recheck']['fired'] = {'t': e['t'], 'why': e.get('why'), 'card': e.get('card')}
            elif op == 'recheck_cancel':     # R4612: withdrawn by hand (ab recheck cancel): no recheck card
                if it.get('recheck') and not it['recheck'].get('fired'):
                    it['recheck']['fired'] = {'t': e['t'], 'why': 'cancelled', 'card': None,
                                              'reason': e.get('reason'), 'by': e.get('by'), 'instance': inst}
            elif op == 'wait':
                if e.get('rewrite'):         # R6617: see done
                    it['given'] = None
                todo, gates = split_recheck(e['on'])     # R17724: the one place that tells the two apart
                it['waiting'] = {'on': todo, 'note': event_text(e, 'note') or '', 'commit': e.get('commit'),
                                 't': e['t'], 'instance': inst, 'resolved': {}, 'deadline_s': e.get('deadline_s'),
                                 # with a recheck it ends done (older waits on count: were written with resume)
                                 'resume': bool(e.get('resume')) and not gates,
                                 # R2577: `instance`: its gates count from that instance's own merge
                                 'recheck': {'on': gates, 't': e['t'], 'deadline_s': e.get('deadline_s'),
                                             'count_pattern': e.get('count_pattern'), 'instance': inst} if gates else None,
                                 **_round(e, 'note')}         # R6927, R7936, R8584, R9109-1
                it['instance'] = None    # held by the workload now: no instance has to stay alive (or hand it off)
                if 'commits' in e:       # R2708: a task delivered by `ab wait` (merges:/restart:) records them here
                    it['commits'] = _merge_commits(it.get('commits'), e['commits'])
                if e.get('merge'):       # R8198: see done; shown once the card is closed
                    it['merge'] = dict(e['merge'], state='pending', t=e['t'], handed_t=e['t'])
                    repair.share(items, own, it, e['t'])
                if e.get('delivery'):    # R14600: a member's restart wait hands its branch in (memberwork.wait)
                    it['delivery'] = dict(e['delivery'])
            elif op == 'wait_deadline':      # R2353: a deadline set on a wait already parked (from its start)
                if it['waiting']:
                    it['waiting']['deadline_s'] = e.get('deadline_s')
                    if it['waiting'].get('recheck'):
                        it['waiting']['recheck']['deadline_s'] = e.get('deadline_s')
            elif op == 'grant':              # R3556: the user authorized it in the console (Board.grant)
                it['modify'] = True
                it['granted'] = {'t': e['t'], 'via': e.get('via')}
            elif op == 'resolve':
                if it['waiting']:
                    it['waiting']['resolved'][e['on']] = e['t']
            elif op == 'note':
                rec = {'t': e['t'], 'seq': e['seq'], 'text': e.get('text') or '', 'from': e.get('by'),
                       'child': e.get('child')}
                by_member = e.get('member') or member_of_instance(inst)
                if by_member:                 # R16637: a member's words (membertext.rec_by)
                    rec['member'] = by_member
                (it['child_results'] if e.get('child') else it['notes']).append(rec)
                if e.get('cause'):            # R12158: the cause written before the card's first code edit
                    it['cause'] = dict(e['cause'], t=e['t'], seq=e['seq'])
                # R3386: something new on a finished card (a late child result, another family's reply)
                # makes it unread for the user again; a note the user wrote themselves does not.
                # R10192: unread for every person again (members too: member:<name>, and one who joined after
                # it closed: fresh_t, board_base.has_read)
                if it['state'] in ('done', 'cancelled') and e.get('by') not in HUMAN:
                    it['readers'] = [r for r in it['readers'] if not is_person_reader(r)]
                    it['fresh_t'] = e['t']
            if e.get('git_error'):
                it['git_error'] = e['git_error']
            elif op == 'cancel':
                it.update(state='cancelled', result=e.get('reason'), closed_t=e['t'], cancel_by=e.get('instance'))
                repair.share(items, own, it, e['t'])     # R16438: a repair called off gives the merge up
            elif op == 'read':
                if e['by'] not in it['readers']:
                    it['readers'].append(e['by'])
        for it in items.values():
            par = items.get(it.get('parent'))
            if par is not None:
                par['children'].append(it['id'])
        return items, last_act

    # ---------- writes ----------
    def append(self, event, check=None):
        """Append under the lock. `check(items)` may raise to reject (CAS). Returns the stored event."""
        def make(items):
            check(items)
            return [event]
        return self.append_all(make if check is not None else [event])[0]

    def append_all(self, events):
        """Append several events in one write under the lock (R20694): the board is replayed and rendered once for all
        of them. `events`: a list, or a function that makes it from the cards as they stand under the lock (it may
        raise to reject, or leave events out). -> the stored events."""
        self.ensure()
        with FileLock(self.lockfile):
            evs = self.events()
            now = self.clock()
            if callable(events):
                events = events(self.fold(evs, now))
            if not events:
                return []
            ts, seq, new = datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds'), self.last_seq(evs), []
            for event in events:
                seq += 1
                ev = {'seq': seq, 't': now, 'ts': ts}
                ev.update(event)
                if ev['op'] == 'post':
                    ev['id'] = KINDS[ev['kind']] + str(seq)
                new.append(ev)
            line = ''.join(json.dumps(ev, ensure_ascii=False) + '\n' for ev in new)
            if not _ends_line(self.log):
                # R13890 (R13868-4): a write cut off mid-line left a half line at the end; the new event starts
                # its own line (the half line stays, skipped by events()) instead of being glued onto it and lost
                line = '\n' + line
            with open(self.log, 'a', encoding='utf-8', newline='\n') as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                from .view import render_md
                # shared: the log's own list with this event read back, so this replay also serves the next caller
                with _spent('render'):
                    render_md(self, self.events() if self.shared else evs + new, now)
            except Exception:
                pass  # the view is a convenience; never fail a write over it
            if any(ev['op'] in POKE_OPS for ev in new):
                # R2424: wake a sleeping daemon early for a new item (the poke channel); the daemon
                # R2856: also for ops that end a claim or make an item ready again (done/wait/release/
                # cancel/resolve): they free a slot a queued item waits for, or re-queue an item.
                # treats fixed-interval ticks as the resync safety net. The token is the monotonic seq,
                # so a daemon that read a lower value knows a newer post has landed. Best effort: the
                # interval tick covers it if the write loses. Written under the board lock -> poke
                # writes are serialized; readers see old-or-new via atomic replace, never a partial int.
                try:
                    atomic_write(self.pokefile, str(seq))
                except Exception:
                    pass
                wakeup.ring(self.root)   # R14207: the daemon sleeps until rung, it no longer polls the file
        return new

    def post(self, kind, to, frm, title, body='', after=(), refs=(), instance=None, urgent=False, type=None, wait=False,
             options=(), recommend=None, parent=None, route=None, model=None, trigger=None,
             hands_over=None, origin=None, modify=None, cross_family=False, effort=None, discuss=False,
             assignee=None, touches=None, needs_changes=False, repairs=None, carries=None, asks=None):
        """`repairs` (R16438, the daemon's own cards only): the cards whose failed merge this one repairs (board_repair).
        `carries` (R16536, the daemon's own cards only): the plan whose commits this card brings into base
        (core_plans): it hands in its whole branch, whatever cards the commits name (gittrack.at_done).
        `needs_changes` (R14079, `ab post --needs-changes`): a worker's question to the user whose every
        answer means changing code; the console marks its answer box "tick Allow changes" (an answer without it
        authorizes nothing). Kept only on a request to a person from a non-person, dropped on a Plan card's question.
        `assignee` (R9163): whose card it is. R16744: that member's switches (members.settings) are read here, once:
        host_runs on -> `host_run` (this machine works it; a card already waiting for their executor never moves by
        itself); can_code off -> `modify` False, whatever the poster stated or the card inherits.
        `asks` (R16744): who a question to the user is for: a member's name, or members.OWNER (only the owner may
        answer). Written by hostrun for the cards this machine works for a member.
        `touches` (R13205): the repo paths this card will change (`ab post --touches`); [] = no code; None =
        not given: the `files` its plan's list records for it, else the code paths its title and body name. See board_overlap and place() below.
        `modify` (R3556, board_base.may_modify): True / False = the user's own choice for this item, kept only
        when a person posts it (`frm` in HUMAN: the console); None = not stated. Whatever a non-person passes is
        dropped, and the item inherits instead (_inherit_modify): a worker cannot authorize its own cards.
        `discuss` (R7652, board_base.is_discuss): the console's Discuss only; written with modify False. A worker's
        card inherits it from the items its instance holds (_inherit_discuss), the daemon's own card states it.
        `cross_family` (R4165, the user's answer R4168): the poster is another family's worker (cli: `--as` names
        a family that is not this board's). Its card asks this family to fix or change something, so it is
        written modify=True (questions to the user carry none); the poster's own card's modify does not follow.
        The daemon's and reconcile's own cards (`frm` in SYSTEM_POSTERS, no `instance`: Python callers only, no
        command has the flag) keep what they state: each call site fixes its value (R8894: plan upkeep cards False,
        knowledge reviews PROMPTS (R16901, promptscope.py: rules and their tests; what they post inherits it),the daemon's stuck checks False, the rest from the items the card continues, daemon/core.py).
        R8894: a request / incident to a worker that still has no value gets True (None always meant allowed).
        `origin` (R3350): {family, id} of the card on another family's board that this cross-family card was
        posted for; when this card is done or cancelled, its result is noted on that card (see _deliver_result).
        `urgent`: no effect on a real board (R885: no urgent wake, flag or badge; a ready item is taken as soon
        as a worker is free, and `urgent` fields in old logs are ignored). The slot stays for positional callers; it is
        written only when set.
        `model` (R883): the worker model the poster chose for this item (a name the adapter knows; the caller
        checks it); None = the default. The daemon hands it to the worker it starts for the item.
        `route`: how the console router chose `to` ({how, reason}; kept for the console's cards, R372).
        `trigger` (R2717): what in the console page sent it (a dict: Enter or click, isTrusted, timings; the
        caller cleans it, ui/actions.clean_trigger); a record only, nothing reads it to decide anything.
        `hands_over` (R3056): a question id whose user answer this new item takes (the daemon's forward item);
        refused with Conflict when that answer is already handed to someone else (check_undelivered).
        `parent`: the item this one was handed on or split from (it stays in Active until this one is
        done, and shows this one's result). `options`: answer choices for a question, each {key, label, desc} (see parse_option); the console
        shows them as buttons. `recommend`: the key of the recommended one."""
        if kind in OLD_KINDS:
            raise BoardError(renamed())
        if kind not in KINDS:
            raise BoardError(TEXT('post.kind', kind=f'{kind!r}', kinds=", ".join(KINDS)))
        if not to or not title:
            raise BoardError(TEXT('post.missing'))
        ev = {'op': 'post', 'kind': kind, 'to': to, 'from': frm, 'title': title, 'body': body,
              'after': list(after), 'refs': list(refs), 'instance': instance,
              'type': type, 'wait': bool(wait)}
        if urgent:
            ev['urgent'] = True
        if repairs and frm == 'daemon' and not instance:
            ev['repairs'] = list(repairs)
        if carries and frm == 'daemon' and not instance:
            ev['carries'] = carries
        if model:
            ev['model'] = str(model)
        if effort:   # R4221: the effort picked for it in the console (like model)
            ev['effort'] = str(effort)
        if route:
            ev['route'] = {k: str(route[k]) for k in ('how', 'reason') if route.get(k)}
        if trigger:
            ev['trigger'] = dict(trigger)
        if assignee and kind in CLAIMABLE and to not in HUMAN:   # R9163: a member's card, run on their runner
            ev['assignee'] = str(assignee)
            rules = self._member_rules(ev['assignee'])
            if rules['host_runs']:
                ev['host_run'] = True
        if asks and to in HUMAN:
            ev['asks'] = str(asks)
        barred = bool(ev.get('assignee')) and not rules['can_code']
        if parent:
            if parent not in self.fold():
                raise BoardError(TEXT('post.no-parent', parent=parent))
            ev['parent'] = parent
        opts = [dict(o) for o in options or ()]
        if opts:
            keys = [o.get('key') for o in opts]
            if not all(keys) or len(set(keys)) != len(keys):
                raise BoardError(TEXT('post.option-keys'))
            ev['options'] = [{'key': o['key'], 'label': o.get('label') or o['key'], 'desc': o.get('desc') or ''}
                             for o in opts]
        if recommend is not None:
            if recommend not in {o['key'] for o in ev.get('options', [])}:
                raise BoardError(TEXT('post.recommend', key=f'{recommend!r}'))
            ev['recommend'] = recommend
        if needs_changes and kind == 'request' and to in HUMAN and frm not in HUMAN:
            ev['needs_changes'] = True    # R14079: dropped again below when it is asked for a Plan card
        if origin and origin.get('family') and origin.get('id'):
            ev['origin'] = {'family': str(origin['family']), 'id': str(origin['id'])}
        # R13205: where it will change (explicit, else the code paths its words name); compared in place()
        tt = list(touches) if touches is not None else overlap.infer_touches(title, body)
        if touches is not None or tt:
            ev['touches'] = tt
        compare = overlap.eligible(ev, frm, instance, hands_over, HUMAN, SYSTEM_POSTERS)

        def place(items):
            """R13205 (R13176/R13183): a card that changes the same file as a live card of this workload is
            merged into it while that one has not started and is of the same plan, else waits after it
            (board_overlap.placement).
            R15489: then the card is refused when its waits close a cycle (board_cycle)."""
            _place(items)
            board_cycle.refuse_post(items, ev, BoardError)

        def _place(items):
            if not compare:
                return
            into, more, files = overlap.placement(items, ev, instance, SYSTEM_POSTERS)
            if into:
                ev['folded_into'], ev['fold_files'] = into, files
                if more:
                    ev['fold_after'] = more
            elif more:
                ev['after'] = list(dict.fromkeys(ev['after'] + more))
                ev['after_overlap'] = {'ids': more, 'files': files}

        if frm in HUMAN:
            if discuss:           # R7652: Discuss only = not authorized, and only a person's new card grants it
                ev['modify'], ev['discuss'] = False, True
            elif modify is not None:
                ev['modify'] = bool(modify)
            elif kind in CLAIMABLE and to not in HUMAN:
                ev['modify'] = True       # R8894: a person's card with no value stated (`ab post --as user`)
            if barred:                # R16744: that member may not contribute code
                ev['modify'] = False
            if not hands_over:
                return self.append(ev, place)

        def check(items):
            _check(items)
            if barred:
                ev['modify'] = False
            if parent and kind in CLAIMABLE and to not in HUMAN:    # R16513: a plan's to-do brings its acceptance
                from .causegate import frame_text, planned_files
                new = {'title': title, 'body': body, 'parent': parent}
                files = planned_files(new, items) if touches is None else None
                if files is not None:         # R17100-6: where it changes, as its plan's list recorded it
                    ev['touches'] = files
                frame = frame_text(new, items)
                if frame:
                    ev['body'] = (body or title).rstrip() + frame
                    ev.setdefault('touches', [])     # the files are the poster's words' (above), not the frame's
            place(items)

        def _check(items):
            if hands_over:
                check_undelivered(items, [hands_over], '')
            if frm in HUMAN or cross_family:
                pass
            elif (discuss if frm == 'daemon' and not instance else _inherit_discuss(items, instance, parent)):
                # R7652 (the user, R7648): a card a Discuss only card sets off is Discuss only too, a question to
                # the user included (the console shows no Allow changes on it, actions.answer grants nothing)
                ev['discuss'] = True
                ev.pop('needs_changes', None)   # R14079: a Plan card's answer authorizes nothing
                if to not in HUMAN:
                    ev['modify'] = False
                return
            if ev.get('needs_changes') and _inherit_modify(items, instance, parent) is True:
                ev.pop('needs_changes')   # R14079: the asker may already change code: no tick to ask for
            if frm not in HUMAN and to not in HUMAN:      # a question to the user carries none
                if frm in SYSTEM_POSTERS and not instance and modify is not None:
                    ev['modify'] = PROMPTS if modify == PROMPTS else bool(modify)     # R16901: a review's
                    return
                if cross_family:
                    ev['modify'] = True
                    return
                inherited = _inherit_modify(items, instance, parent)
                if inherited is not None:
                    ev['modify'] = inherited
            if kind in CLAIMABLE and to not in HUMAN and 'modify' not in ev:
                # R8894 (the user, R8876): every card a worker takes carries modify, so no worker sorts it by
                # itself (start-sort-self is gone). Nothing stated or inherited (an old card from before the
                # field): True, what None always meant (may_modify), so no card gets less than it had.
                ev['modify'] = True
        if hands_over:
            ev['hands_over'] = hands_over
        return self.append(ev, check)

    def _member_rules(self, member):
        """R16744: -> members.settings of `member` on this board's family."""
        from .members import settings
        return settings(os.path.dirname(self.root), member)

    def host_off(self, item_id):
        """R16744: a card this machine was to work for a member, not started yet, goes back to that member's own
        executor (the owner turned the switch off, or revoked them). A card already started stays and is finished.
        -> the event."""
        def check(items):
            it = _get(items, item_id)
            if not host_member(it) or it['state'] != 'open' or it.get('last_claim_t'):
                raise Conflict(f'{item_id} is not a card waiting for its first start here')
            ev['member'] = it['assignee']
        ev = {'op': 'assign', 'id': item_id, 'member': None, 'instance': AUTO}
        return self.append(ev, check)

    def grant(self, item_id, instance, via=None):
        """R3556: the user authorizes a live item to change what its family maintains (R7096 A: by answering
        its question with Allow changes ticked, actions.answer; `via`: that question). Not a CLI command: an instance cannot grant. The daemon
        gives the item's next instance a worktree. -> the event, or None when it is already authorized."""
        def check(items):
            it = _get(items, item_id)
            if it['state'] not in LIVE:
                raise Conflict(TEXT('grant.closed', card=item_id, state=it["state"]))
            if it.get('modify') is True or it.get('discuss'):   # R7652: Discuss only is never granted in place
                raise _Already()
            if it.get('assignee') and not self._member_rules(it['assignee'])['can_code']:
                raise _Already()      # R16744: their cards stay unauthorized while the owner has not turned it on
        ev = {'op': 'grant', 'id': item_id, 'instance': instance}
        if via:
            ev['via'] = via
        try:
            return self.append(ev, check)
        except _Already:
            return None

    def assign(self, item_id, member, instance):
        """R9163: name the member whose runner works this live card (None: back to the owner's daemon). A card
        with an assignee is never dispatched by the owner's daemon (daemon.core ready); only that member's
        runner claims it (memberwork.claim). -> the event."""
        def check(items):
            it = _get(items, item_id)
            if it['kind'] not in CLAIMABLE or it['to'] in HUMAN:
                raise BoardError(TEXT('assign.kind', card=item_id))
            if it['state'] not in LIVE:
                raise Conflict(TEXT('assign.closed', card=item_id, state=it["state"]))
            if member and it.get('repairs'):      # R16438: its branch starts from one only this machine has
                raise BoardError(TEXT('assign.repair', card=item_id, repaired=", ".join(it["repairs"])))
            own = (it.get('trigger') or {}).get('member')
            if own and own == it.get('assignee') and (member or None) != own:
                # R9168 (the user, R9104): no taking over a member's own card; the owner posts a card of their own
                raise Conflict(TEXT('assign.own', card=item_id, member=own))
            if it['state'] == 'claimed' and not it.get('waiting') and it.get('member') != (member or None):
                raise Conflict(TEXT('assign.worked', card=item_id, instance=it["instance"]))
        ev = {'op': 'assign', 'id': item_id, 'member': member or None, 'instance': instance}
        if member:                # R16744: this member's switches, as for a card they post
            rules = self._member_rules(member)
            if rules['host_runs']:
                ev['host_run'] = True
            if not rules['can_code']:
                ev['modify'] = False
        return self.append(ev, check)

    def claim(self, item_id, by, instance, lease_s=DEFAULT_LEASE_S, expect='open', extra=None):
        """`extra`: more fields for the claim event (gittrack.at_claim: git_base). R4440: no estimate any more
        (`eta_s` / the `eta` op of older events are read past): every claim counts as eta.DEFAULT_ETA_S.
        R19343-2: a claim of a card this very instance already holds succeeds and writes nothing: it is the same
        request sent again after its reply was lost (RemoteBoard._ask). -> the claim event that stands."""
        def check(items):
            it = _get(items, item_id)
            if it['kind'] not in CLAIMABLE:
                raise BoardError(TEXT('claim.kind', card=item_id, kind=it["kind"], kinds="/".join(sorted(CLAIMABLE))))
            if it['to'] not in (by, BROADCAST):
                raise BoardError(TEXT('claim.to', card=item_id, to=it["to"], by=by))
            held = it['state'] == 'claimed' and (it['by'], it['instance']) == (by, instance)
            if it['state'] != expect and not held:
                holder = TEXT('claim.holder', by=it["by"], instance=it["instance"]) if it['state'] == 'claimed' else ''
                raise Conflict(TEXT('claim.state', card=item_id, state=it["state"], holder=holder, expect=expect))
            if host_member(it):
                # R16744: only the instance this machine starts for that member, with their rights (hostrun)
                if (extra or {}).get('host_run') != host_member(it):
                    raise Conflict(TEXT('claim.host-run', card=item_id, member=it["assignee"]))
            elif it.get('assignee') and (extra or {}).get('member') != it['assignee']:
                # R9168: each member runs their own cards on their own quota; nothing on this machine takes one
                raise Conflict(TEXT('claim.member', card=item_id, member=it["assignee"]))
            _refuse_handed_off(items, instance, item_id)
            if held:
                raise _AlreadyHeld
        ev = dict(extra or {})
        ev.update({'op': 'claim', 'id': item_id, 'by': by, 'instance': instance, 'lease_s': lease_s})
        try:
            return self.append(ev, check)
        except _AlreadyHeld:
            return dict(next(e for e in reversed(self.events())
                             if e['op'] == 'claim' and e['id'] == item_id and e['instance'] == instance))

    def _owner_op(self, op, item_id, instance, extra=None, force=False):
        def check(items):
            it = _get(items, item_id)
            if it['state'] in ('done', 'cancelled'):
                raise Conflict(TEXT('op.closed', card=item_id, state=it["state"]))
            if op in ('release', 'renew') and it['state'] != 'claimed':
                raise Conflict(TEXT('op.not-claimed', card=item_id, state=it["state"]))
            if op == 'renew':
                _refuse_handed_off(items, instance, item_id)
            if op == 'done' and not force:
                live, fu = live_parts(items, it)
                if live:
                    raise Conflict(TEXT('done.children', card=item_id, children=", ".join(live)))
                if fu:   # R1987: the task is done only once what it set off is done too
                    raise Conflict(TEXT('done.followups', card=item_id, followups=", ".join(fu),
                                        gates=' '.join(f'--on after:{x}' for x in fu)))
            if op == 'wait' and it['state'] != 'claimed':
                raise Conflict(TEXT('wait.unclaimed', card=item_id, state=it["state"]))
            if op == 'wait':
                board_cycle.refuse_wait(items, it, (extra or {}).get('on'), BoardError)
            if it.get('waiting') and op in ('done', 'wait'):
                pass            # whoever holds the workload finishes a waiting item; its claimant may be gone
            elif not force and it['kind'] in CLAIMABLE and op != 'cancel':
                if it['state'] != 'claimed' or it['instance'] != instance:
                    raise Conflict(TEXT('op.not-yours', card=item_id, state=it["state"], instance=it["instance"]))
        ev = {'op': op, 'id': item_id, 'instance': instance}
        ev.update(extra or {})
        out = self.append(ev, check)
        if op in ('done', 'cancel'):    # every close (ab done/cancel, settle, _close_delivered) passes here
            self._deliver_result(item_id, instance)
        return out

    def _deliver_result(self, item_id, instance):
        """R5923 (user, course-family R1045): the one place a closed card's result (done result or cancel reason) goes
        on, called once per close from _owner_op (ab done/cancel, settle, _close_delivered). It used to be two
        paths (_note_up on this board, R3350 _post_back across families) that disagreed on cancel, on reaching
        the user's task, and on format.
        1. Target card, `<label> done|cancelled: <result>` noted as a child result (child=<label>):
           the parent on this board; else the origin card on `<plans>/<origin family>/_board` (R3350; label
           `<this family>:<id>`); else none (step 2 alone).
        2. Then up to the user's task: the user tasks host_tasks finds for the target (on the target's board;
           links only, never 'mention'), a plain note (`relay`=<label>) that makes them unread again (R3386) --
           when nobody else carries the result on: the target is closed (a recheck card's parent, R4296) or on
           another family's board (no worker there is woken). A live parent on this board is not passed: its
           holder finishes it and its own result goes up. No target (R5906, a Clarify task card): the user tasks
           host_tasks finds for the card itself, unless the card is to or from the user (a question's answer shows
           in the thread already). A card is noted at most once (the target may itself be the user's task).
        Every note is by a workload, never a human, so it wakes no worker. A cross-family failure is logged,
        never raised: the close itself has already happened."""
        own = self.fold()
        it = own.get(item_id) or {}
        if it.get('state') not in ('done', 'cancelled'):
            return
        from .membertext import carried_by
        said = carried_by(it, own)      # R16637: a member's words say so on the note, on another family's board too
        said = {'member': said} if said else {}
        verb = 'done' if it['state'] == 'done' else 'cancelled'
        # R6927: a result with a conclusion travels as that line (and where the rest is), not whole
        res = (short_result(it) if it['state'] == 'done' else None) or it.get('result') or ''
        by = it.get('by') or AUTO
        up_by = by if by not in HUMAN else AUTO
        board, label, target = self, item_id, None
        if it.get('parent'):
            target = it['parent']
        elif it.get('origin'):
            try:
                org = it['origin']
                fam = os.path.basename(os.path.dirname(self.root))
                other = os.path.join(os.path.dirname(os.path.dirname(self.root)), org['family'], '_board')
                if not os.path.isfile(os.path.join(other, 'board.jsonl')):
                    raise BoardError(TEXT('result.no-board', path=other))
                from .boardclient import peer_board     # R14986: through that family's board service
                board, label, target, by = peer_board(other, clock=self.clock), f'{fam}:{item_id}', org['id'], fam
                up_by = fam
                res = qualify_ids(res, fam, org['family'])   # R13077: its bare ids are cards of this board
            except Exception as ex:
                import logging
                logging.getLogger(__name__).warning('R3350: could not post %s result back to its origin: %s',  # not-prompt: the log
                                                    item_id, ex)
                return
        text = f'{label} {verb}: {res}'
        try:
            if target is None:
                if it.get('from') in HUMAN or it.get('to') in HUMAN:
                    return
                start = it
            else:
                board.note(target, text, by=by, instance=instance if board is self else None, child=label,
                           **said)
                items = board.fold()
                start = items.get(target) or {}
                if board is self and start.get('state') not in ('done', 'cancelled'):
                    return                               # its holder carries it on
            items = board.fold()
            if target is not None and ((start.get('recheck') or {}).get('fired') or {}).get('card') == item_id:
                text = TEXT('result.recheck', target=target, label=label, result=res)
            elif target is not None:
                text = TEXT('result.relayed', label=label, verb=verb, target=target, result=res)
            for root in sorted(r for r, why in host_tasks(items, start).items() if 'mention' not in why):
                if root not in (target, item_id if board is self else None):
                    board.note(root, text, by=up_by, instance=instance if board is self else None, relay=label,
                               **said)
        except Exception as ex:
            if board is self:
                raise
            import logging
            logging.getLogger(__name__).warning('R3350: could not post %s result back to its origin: %s',  # not-prompt: the log
                                                item_id, ex)

    def done(self, item_id, instance, result, force=False, extra=None):
        """`extra`: more fields for the done event (gittrack.at_done: commits). Its result reaches the parent /
        origin / user's task in _owner_op (_deliver_result)."""
        ev = dict(extra or {})
        if result is not None or not isinstance(ev.get('fields'), dict):   # R9109-1: fields alone, no text
            ev['result'] = result
        out = self._owner_op('done', item_id, instance, ev, force)
        self.hand_after_items(item_id)     # R3056: before settle() resumes a waiting item on the same answer
        self.ack_answers(item_id, instance)
        self.settle()
        return out

    def wait(self, item_id, instance, on, note, commit=None, deadline_s=None, resume=False, count_pattern=None,
             extra=None):
        """Keep a claimed item in Active, waiting on `on` (a list, see WAIT_RE); `note` is the result it
        finishes with once nothing is pending (what is merged where, and how to verify). `deadline_s`
        (R2885): seconds from now after which, if the conditions are still unmet, the daemon releases the
        card back to open so a fresh instance concludes from what it has (resolve_expired_waits).
        `resume` (R212): once nothing is pending the item is not settled to done but released back to open
        with a note naming the met conditions and `note` as the work still to do, so a fresh instance picks
        it up (R184: a re-measure after a restart was settled unmeasured). A `restart:` wait with `resume`
        needs `commit`, else any unrelated restart would meet it.
        `count_pattern` (R2323): the regex of a `count:<source>:<n>` gate (at most one per wait). Such a wait
        needs a deadline. merges: and count: are the card's recheck, not something it waits for (split_recheck):
        the card closes as soon as the rest is met, and the daemon posts a new card once the data is in.
        `extra` (R2708): more fields for the wait event (gittrack.at_done: the commits made under this claim)."""
        on = [x.strip() for x in on if x and x.strip()]
        bad = [x for x in on if not WAIT_RE.match(x)]
        if not on or bad:
            raise BoardError(TEXT('wait.on', given=bad or on))
        if any(x.startswith('proc:') for x in on):
            resume = True       # R11199: a process ending leaves the card's work to finish (R630): back to open
        counts = [x for x in on if x.startswith('count:')]
        if counts or count_pattern:
            if len(counts) != 1:
                raise BoardError(TEXT('wait.pattern-alone', given=counts or "none"))
            why = count_pattern_error(count_pattern)
            if why:
                raise BoardError(why)
            if deadline_s is None:
                raise BoardError(TEXT('wait.count-deadline'))
        if deadline_s is None and any(x.startswith('merges:') for x in on):
            # R2353: a merges: wait written as "N merges or N days" with no deadline hung for days when merges
            # were rare (R2183, R2323): the days must be a real --deadline, so it is refused like count:.
            raise BoardError(TEXT('wait.merges-deadline'))
        todo, gates = split_recheck(on)
        if gates and any(_holds_card(x) for x in todo):
            # R2388: a recheck is of a delivered card; one that still waits on other items or the user is not
            # delivered yet, so the two do not go into one wait
            raise BoardError(TEXT('wait.recheck-mixed'))
        if resume and any(x.startswith('merges:') for x in on):
            # R8198 (user, R8191): "wait for one merge, then go on" was a merges: gate, which is a recheck and
            # closes the card at once, so the next step was lost (R8181: R1489). A merge is not waited for any
            # more: done hands it to the merge queue, and a step for after the merge goes with the done.
            raise BoardError(TEXT('wait.resume-merges'))
        if resume and not commit and any(x.startswith('restart:') for x in on):
            raise BoardError(TEXT('wait.resume-commit'))
        self._refuse_met_resume(item_id, instance, todo, resume and not gates)
        ev = dict(extra or {})
        ev['on'] = on
        if note is not None or not isinstance(ev.get('fields'), dict):     # R9109-1: fields alone, no text
            ev['note'] = note
        if commit:
            ev['commit'] = commit
        if deadline_s is not None:
            ev['deadline_s'] = int(deadline_s)
        if resume:
            ev['resume'] = True
        if count_pattern:
            ev['count_pattern'] = count_pattern
        out = self._owner_op('wait', item_id, instance, ev)
        self.ack_answers(item_id, instance)     # before settle: a children gate must not pend on them (R2988)
        self.settle()
        return out

    def _refuse_met_resume(self, item_id, instance, on, resume):
        """R8286: a wait already met when it is written (the answers came in while the instance worked) used to be
        released by settle() at once: the card went back to open and the daemon pre-claimed it for a fresh
        instance within milliseconds, while `ab wait` told the caller "met already: back to open for the next
        step" and it went on too — two instances on one card (R8211 posted its children twice). Such a wait is
        refused instead and the card stays with the caller, who goes on in this turn. Only the caller's own claim;
        a met wait that settles to done (no resume, no fresh answer) is not touched."""
        items = self.fold()
        it = items.get(item_id)
        if not (it and it['state'] == 'claimed' and it.get('instance') == instance and instance != AUTO):
            return
        w = {'on': on, 'resolved': {}, 'resume': bool(resume), 't': self.clock(), 'instance': instance}
        probe = dict(it, waiting=w)
        if pending_waits(items, probe) or not _resumes(items, probe, w):
            return
        asked = woken_by_answers(items, w)
        raise BoardError(TEXT('wait.met', on=", ".join(on), card=item_id, asked=asked,
                              answers=", ".join(TEXT('wait.met.answer', question=q) for q in asked)))

    def ack_answers(self, item_id, instance):
        """R2988: the answers handed to this item (`delivered_to` it: a wait released or a card reopened with them,
        which also lists them as `resumed_answers`, or a card queued `after` the question, R8169) count as read by
        its workload once an instance of it acts on the item (done / wait / note) -- as if it had passed
        `--ref <q>` -- so board_text.answer_taken (the gates' unread_answer, the daemon, the console) sees them
        taken (R2860 hung on 'user:R2868 (answered, not acted on)' after acting on it; R5675 on R5682/R5688).
        Board-written events (AUTO) do not count. -> the question ids marked read."""
        if not instance or instance == AUTO:
            return []
        items = self.fold()
        it = items.get(item_id) or {}
        wl = it.get('by') or it.get('to')
        out = []
        for q in [q for q, o in items.items() if delivered_to(o) == item_id]:
            o = items.get(q)
            if o is not None and o['state'] in ('done', 'cancelled') and wl not in (o.get('readers') or []):
                self.read(q, wl, instance=instance)
                out.append(q)
        return out

    def wait_deadline(self, item_id, deadline_s, by=None):
        """R2353: set the deadline of a wait already parked (e.g. one that only promised "or 3 days" in its
        text). `deadline_s` counts from the wait's own start, like `ab wait --deadline`. Only a claimed,
        waiting item; it can be tightened or set, which never holds a card longer than before."""
        def check(items):
            it = _get(items, item_id)
            if not (it['state'] == 'claimed' and it['waiting']):
                raise BoardError(TEXT('wait-deadline.not-waiting', id=item_id))
        return self.append({'op': 'wait_deadline', 'id': item_id, 'deadline_s': _positive(deadline_s), 'by': by},
                           check)

    def note(self, item_id, text, by=None, instance=None, child=None, relay=None, member=None):
        """A line on an item's card that changes nothing else: a child's result, a backfilled fact.
        `member` (R16637): the member whose words it passes on (_deliver_result); a note by one of their instances
        needs none.
        `relay` (R5923): the child label (`Rnn` / `family:Rnn`) whose result this plain note carries up to the
        user's task (_deliver_result); the console then does not show that result a second time."""
        def check(items):
            _get(items, item_id)
        ev = {'op': 'note', 'id': item_id, 'text': text, 'by': by, 'instance': instance}
        if child:
            ev['child'] = child
        if relay:
            ev['relay'] = relay
        if member:
            ev['member'] = member
        out = self.append(ev, check)
        if instance and instance != AUTO and not child:
            it = self.fold().get(item_id) or {}
            if it.get('state') == 'claimed' and it.get('instance') == instance:   # its holder acting on it
                self.ack_answers(item_id, instance)
        return out

    def ran(self, item_id, instance, model, effort):
        """R14213 (R14126-2): the model and effort the instance `instance` works the card on (the values its process
        was started with, the model as the CLI reported it once known; None = not known). One row per instance in
        fold's `runs` (oldest first); a later event for the same instance replaces its values, and one with neither
        value drops its row (it was refused before doing anything). Written by the daemon (record_runs,
        model_refused, effort_refused); -> the event, or None when nothing changed."""
        it = self.fold().get(item_id)
        if it is None:
            return None
        row = next((r for r in it.get('runs') or [] if r.get('instance') == instance), None)
        if (row and row.get('model') == model and row.get('effort') == effort) or (not row and not (model or effort)):
            return None
        return self.append({'op': 'ran', 'id': item_id, 'instance': instance, 'model': model, 'effort': effort},
                           lambda items: _get(items, item_id))

    def record_cause(self, item_id, cause, by, instance):
        """R12158 (R12148-2): the cause of the change the card is about to make (causegate.clean: the five fields of
        a fix, or `not_a_fix` with why), written by the instance holding the card before its first code edit. It is
        a note on the card in the recorded words (the console shows it at its time) carrying the fields; fold keeps
        the last as `cause`, which opens causegate. R12148-3: a card posted for a plan item that carries a fix cause
        takes it over only with `confirm` (its repro still fails), else records its own with `not_reproduced`
        (causegate.settle). -> the event."""
        from .causegate import cause_text, planned_cause, settle
        items = self.fold()
        plan, planned = planned_cause(items[item_id], items) if item_id in items else (None, None)
        try:
            c = settle(cause, plan, planned, named=bool(planned and asked_item(items[item_id])))
        except ValueError as e:
            raise BoardError(TEXT('cause.refused', why=e)) from None

        def check(items):
            it = _get(items, item_id)
            if it['state'] != 'claimed' or (instance and instance != AUTO and it.get('instance') != instance):
                raise Conflict(TEXT('cause.not-yours', card=item_id, state=it["state"]))
        return self.append({'op': 'note', 'id': item_id, 'text': cause_text(c), 'by': by, 'instance': instance,
                            'cause': c}, check)

    def resolve_restarts(self, proc, started_t, loaded=None):
        """A `proc` process (daemon, console) started at `started_t` runs every commit merged before then:
        meet its `restart:<proc>` waits. A wait on a card with a commit or a merge record is met when
        `loaded(card)` says the process has its change (True; loaded.card_loaded: the commit its branch landed
        as), whenever the wait was posted (board R331: the restart often comes first); False keeps it waiting;
        R12137: None (can't tell) keeps it too (the console lists it as such), never guessed by time. Only a wait
        with neither (or no `loaded`) falls back to: posted before the start. -> how many.
        R14600: a member instance's (m.*) restart:daemon is their executor's, not this daemon's: skipped (the executor
        meets it, memberwork.resolve_restart)."""
        key, n = f'restart:{proc}', 0
        for it in self.fold().values():
            w = it.get('waiting')
            if not (w and it['state'] == 'claimed' and key in w['on'] and key not in w['resolved']):
                continue
            if proc == 'daemon' and str(w.get('instance') or '').startswith('m.'):
                continue
            judged = bool(loaded and (w.get('commit') or it.get('merge')))
            verdict = loaded(it) if judged else None
            if verdict is False or (verdict is None and (judged or w['t'] > started_t)):
                continue
            ev = {'op': 'resolve', 'id': it['id'], 'on': key, 'instance': AUTO, 'started_t': started_t}
            if verdict:
                ev['commit_loaded'] = (it.get('merge') or {}).get('landed') or w.get('commit')
            self.append(ev)
            n += 1
        if n:
            self.settle()
        return n

    def proc_waiters(self, pid, member=None):
        """R11199: -> ids of the claimed cards whose wait has an unmet `proc:<pid>` gate. R14595: a pid is a
        process on one machine: `member` None -> only the waits of this machine's instances (not m.*); a member's
        name -> only that member's instances' waits (their executor met it on their machine)."""
        key = f'proc:{int(pid)}'
        return [it['id'] for it in self.fold().values()
                if it['state'] == 'claimed' and it.get('waiting') and key in it['waiting']['on']
                and key not in it['waiting']['resolved'] and _proc_side(it, member)]

    def proc_gates(self, member=None):
        """R11199: -> {pid: [card ids]} of every unmet `proc:<pid>` gate on the board (R14595: of this machine's
        instances, or of `member`'s, as proc_waiters)."""
        out = {}
        for it in self.fold().values():
            w = it.get('waiting')
            if it['state'] != 'claimed' or not w or not _proc_side(it, member):
                continue
            for on in w['on']:
                if on.startswith('proc:') and on not in w['resolved']:
                    out.setdefault(int(on[5:]), []).append(it['id'])
        return out

    def resolve_proc(self, pid, note=None, member=None):
        """R11199 (R11172): process `pid` has exited: meet the `proc:<pid>` gate of every card waiting on it,
        with `note` (how long it ran, its log's last lines) on the card first, then settle (a proc: wait always
        resumes, so the card goes back to open for whichever instance claims it next: no instance has to be alive
        or woken, R630). -> the card ids met. `member` (R14595): whose machine the pid is on, as proc_waiters."""
        key, out = f'proc:{int(pid)}', []
        for iid in self.proc_waiters(pid, member):
            try:
                self.append({'op': 'resolve', 'id': iid, 'on': key, 'instance': AUTO},
                            lambda items, i=iid: _still_waiting(items, i))
            except Conflict:
                continue
            if note:
                self.note(iid, note, instance=AUTO)
            out.append(iid)
        if out:
            self.settle()
        return out

    def resolve_expired_waits(self, now, default_deadline_s=None):
        """R2885: a wait with a deadline that passes while its conditions are still unmet is released — the
        card drops its wait and goes back to `open`, so a fresh instance re-claims it and concludes from the
        data it has (or explains / asks the user), instead of waiting forever. The deadline is the wait's own
        `deadline_s` (from `ab wait --deadline`); without one a wait never lapses (`default_deadline_s`, policy
        `wait_deadline_default`, is for rechecks: wait_deadline_s). Both the expiry and the still-unmet conditions
        are noted on the card. -> how many released."""
        n = 0
        for it in self.fold().values():
            w = it.get('waiting')
            if not (w and it['state'] == 'claimed' and w.get('pending')):
                continue
            dl = wait_deadline_s(w, default_deadline_s)       # R2667: the shared rule
            if dl is None or now < w['t'] + dl:
                continue
            pend = ', '.join(w['pending'])
            # R13890 (R13868-3): re-check under the lock that the card is still in this same wait: another
            # instance may have resumed it (or resumed and parked it again, a new wait) since the read above
            try:
                self.append({'op': 'release', 'id': it['id'], 'instance': AUTO, 'drop_wait': True},
                            lambda items, i=it['id'], t=w['t']: _still_waiting(items, i, t))
            except Conflict:
                continue
            self.note(it['id'], TEXT('wait.expired', after=_dur_text(dl), unmet=pend), instance=AUTO)
            n += 1
        return n

    def release_dropped_waits(self):
        """R12137 (R12122-3; replaces R1963's "commit lost -> back to open", which waited for the commit object to
        be pruned): a card waiting on a `restart:*` whose branch was given up (its merge record 'dropped': `ab merge
        drop`, its repair card cancelled, its branch gone unmerged) can never go live by that branch, so the wait is
        released back to `open`, never settled to done: a fresh instance checks whether the change is on base by
        another commit (then done, naming it) or redoes it. -> the ids released."""
        out = []
        for it in self.fold().values():
            w = it.get('waiting')
            m = it.get('merge') or {}
            if not (w and it['state'] == 'claimed' and m.get('state') == 'dropped'
                    and any(p.split(' ', 1)[0].startswith('restart:') for p in w.get('pending') or ())):
                continue
            try:
                self.append({'op': 'release', 'id': it['id'], 'instance': AUTO, 'drop_wait': True},
                            lambda items, i=it['id']: _still_waiting(items, i))
            except Conflict:
                continue
            why = m.get('reason') or ''
            self.note(it['id'], TEXT('wait.branch-dropped', branch=m.get("branch") or "?", why=why,
                                     pending=", ".join(w["pending"]), note=w.get("note") or ""), instance=AUTO)
            out.append(it['id'])
        return out

    def settle(self):
        """Mark done every waiting item with nothing pending, its wait note as the result. A `resume` wait
        (R212) is released back to open instead, with a note saying what was met and what to do next."""
        for _ in range(20):                       # a parent settles after its child; bounded
            items = self.fold()
            closed = sum(1 for it in items.values() if self._close_delivered(it))
            if closed:
                continue                          # fold again: a parent may wait on a card just closed
            ready = [it for it in items.values()
                     if it['state'] == 'claimed' and it['waiting'] and not it['waiting']['pending']
                     and not it['waiting'].get('recheck')]
            if not ready:
                return
            for it in ready:
                w = it['waiting']
                tgt = items.get(it.get('folded_into') or '')
                if tgt is not None and tgt['state'] == 'cancelled' and w['on'] == [f'after:{tgt["id"]}']:
                    # R13205: the card it was merged into was cancelled, so its ask was never done: it goes
                    # back to the queue to be done on its own
                    try:
                        self.append({'op': 'release', 'id': it['id'], 'instance': AUTO, 'drop_wait': True,
                                     'unfold': True}, lambda items, i=it['id']: _still_waiting(items, i))
                    except Conflict:
                        continue
                    self.note(it['id'], TEXT('settle.unfolded', target=tgt["id"]), instance=AUTO)
                    continue
                # R3865: a plain `ab wait --on after:<q>` (no --resume) on a question to the user was closed as
                # done the moment the user answered, the answer handed to nobody: an answer its workload has not
                # read and nobody else holds resumes the card like --resume does
                if _resumes(items, it, w):
                    rel = {'op': 'release', 'id': it['id'], 'instance': AUTO, 'drop_wait': True}
                    asked = woken_by_answers(items, w)
                    # R3056: an answer already handed to another item / instance is not handed to this one too
                    # (R2860 resumed on R2902 while the daemon forwarded it as R2926: two identical code cards)
                    taken = {q: delivered_to(items[q]) for q in asked
                             if delivered_to(items[q]) not in (None, it['id'])}
                    asked = [q for q in asked if q not in taken]
                    if asked:
                        rel['answers'] = asked

                    def check(items, i=it['id'], asked=asked):
                        _still_waiting(items, i)
                        check_undelivered(items, asked, i)
                    try:
                        self.append(rel, check)
                    except Conflict:
                        continue
                    dep = any(x == 'children' or x.startswith(('child:', 'after:')) for x in w['on'])
                    gone = ''.join(TEXT('settle.taken', question=q, taker=t) for q, t in taken.items())
                    # R6606: the wait result is not copied here any more (the user read it as the wait; the
                    # brief shows it once as `given`, and the done result adds to it)
                    self.note(it['id'], TEXT('settle.met', on=", ".join(w["on"]), taken=gone, cards=dep), instance=AUTO)
                    continue
                res = settled_result(it, items)
                try:
                    self._owner_op('done', it['id'], AUTO, {'result': res, 'settled': True,
                                                            'fields': w.get('fields')}, True)     # R9109-1
                except Conflict:
                    continue                      # someone else finished it first
                # R412: a wait on children only, every child result already read: nothing new for the user
                if _children_only(w) and children_all_read(items, it):
                    self.read(it['id'], 'user', instance=AUTO)

    def _close_delivered(self, it):
        """R2388 (the user, R2321: "改完代码就关，验收拿出来"): a claimed card with a recheck (split_recheck) and
        nothing left to wait for is delivered: close it as done with its wait note as the result, and keep the
        recheck on the done item, which fire_rechecks watches. -> True when closed."""
        w = it.get('waiting')
        if not (w and it['state'] == 'claimed' and w.get('recheck') and not w.get('pending')):
            return False
        rec = w['recheck']
        gates = rec['on']
        dl = TEXT('delivered.deadline', after=_dur_text(w["deadline_s"])) if w.get('deadline_s') else ''
        if recheck_set(item_rounds(it)[-1]):      # R9109-3: the wait's recheck field
            tail = TEXT('delivered.recheck', gates=", ".join(gates), deadline=dl)
        else:                                      # R2735: a plain delivery wait, no recheck line: no recheck card
            rec, tail = None, TEXT('delivered.no-recheck')
        res = '\n'.join(x for x in (w.get('note'), tail) if x)
        try:
            self._owner_op('done', it['id'], AUTO, {'result': res, 'settled': True, 'recheck': rec,
                                                    'fields': w.get('fields')})     # R9109-1
        except Conflict:
            return False
        return True

    def mark_merge(self, item_id, state, fix=None, landed=None):
        """R8198 (user, R8191; GitHub's merge queue / Gerrit's Submitted-Merge Pending): a card done on a worktree
        branch is `delivered, awaiting merge` (its `merge` record, state pending) until the merge queue lands that
        branch; the daemon then marks it here. `state`: 'merged', or 'failed' (`fix`: the item posted to repair the
        branch; the card stays awaiting until a later merge lands the branch). On 'merged', a card that named
        a step for after the merge (`ab done --after-merge`) gets it as a new request under it (Zuul's promote
        pipeline: run by the merge, not by a worker waiting for it). A 'dropped' card may still be marked
        'merged' (R11095-4: a drop only means "stop waiting"; its content landing makes it merged).
        `landed` (R12135): the commit on base the merge queue landed it as, recorded with 'merged' in the same
        event (the merge record's `landed`); None when the daemon only saw its content in base and no train
        of this daemon said which commit brought it.
        R12137: a card still waiting (`ab wait` on a restart, with its branch recorded) is marked too: its
        restart wait is judged by that landed commit (loaded.card_loaded).
        -> the follow-up item id, or None."""
        def check(items):
            it = _get(items, item_id)
            ok = ('pending', 'failed', 'dropped') if state == 'merged' else ('pending', 'failed')
            if not merge_tracked(it) or (it.get('merge') or {}).get('state') not in ok:
                raise Conflict(f'{item_id} is not awaiting a merge')
        if state == 'failed':
            self.append({'op': 'merge', 'id': item_id, 'instance': AUTO, 'state': 'failed', 'fix': fix}, check)
            return None
        it = self.fold().get(item_id) or {}
        check({item_id: it} if it else {})
        # R16253: merged into its plan's branch only: the step waits until the plan goes live (land_plan)
        new = None if plan_id((it.get('merge') or {}).get('base')) else self._after_merge(it)
        ev = {'op': 'merge', 'id': item_id, 'instance': AUTO, 'state': 'merged', 'followup': new}
        if landed:
            ev['landed'] = landed
        self.append(ev, check)
        return new

    def mark_merges(self, marks):
        """R20694: mark_merge for all cards of a train, in one board write. `marks`: [[card, 'merged', the landed
        commit or None] or [card, 'failed', the repair card]]. A card that no longer awaits its merge is left out (a
        failed one too: marked failed once). One with a step to post for after its merge is marked by itself.
        -> {card marked: its follow-up card or None}."""
        out, plain = {}, []
        items = self.fold()
        for iid, state, ref in marks:
            it = items.get(iid) or {}
            m = it.get('merge') or {}
            if state == 'merged' and (it.get('after_merge') or '').strip() and not plan_id(m.get('base')):
                try:
                    out[iid] = self.mark_merge(iid, 'merged', landed=ref)
                except Conflict:
                    pass
            else:
                plain.append((iid, state, ref))

        def make(items):
            evs = {}
            for iid, state, ref in plain:
                it = items.get(iid) or {}
                ok = ('pending', 'failed', 'dropped') if state == 'merged' else ('pending',)
                if iid in evs or not merge_tracked(it) or it['merge'].get('state') not in ok:
                    continue
                evs[iid] = {'op': 'merge', 'id': iid, 'instance': AUTO, 'state': state}
                if state == 'failed':
                    evs[iid]['fix'] = ref
                else:
                    evs[iid].update({'followup': None, **({'landed': ref} if ref else {})})
            return list(evs.values())
        if plain:
            out.update((e['id'], None) for e in self.append_all(make))
        return out

    def _after_merge(self, it):
        """Post the step card `it` named for after its merge (`ab done --after-merge`), once. -> its id, or None."""
        item_id, new = it['id'], None
        step = (it.get('after_merge') or '').strip()
        if step and not (it.get('merge') or {}).get('followup'):
            from .membertext import inline, posted_by, result_marked     # R16637: a member's words in it say so
            body = TEXT('after-merge.body', card=item_id, step=step, title=inline(it.get("title"), posted_by(it)) or "",
                        result=result_marked(it.get("result"), it, self.fold()) or "")
            new = self.post('request', it.get('by') or it['to'], 'daemon',
                            TEXT('after-merge.title', card=item_id, step=step)[:200], body, refs=[item_id], parent=item_id,
                            assignee=host_member(it),      # R16744: what a member's card left to do stays theirs
                            modify=carried_modify(it))['id']
        return new

    def land_plan(self, item_id, base, landed=None, reason=None):
        """R16253: card `item_id`, merged into (or dropped from) its plan's branch, as that branch leaves: `landed` =
        the commit the whole plan went into `base` as. The record then says base and that commit, as if the card had
        landed there by itself (its restart wait is judged by it, loaded.restart_target), and its --after-merge step
        goes out. `landed` None: the user threw the cancelled plan's branch away (`reason`): the card is marked
        dropped. A dropped card stays dropped. -> the follow-up item id, or None."""
        def check(items):
            m = _get(items, item_id).get('merge') or {}
            if not plan_id(m.get('base')) or m.get('state') not in ('merged', 'dropped'):
                raise Conflict(f'{item_id} is not merged into a plan branch')
        it = self.fold().get(item_id) or {}
        check({item_id: it} if it else {})
        m = it['merge']
        ev = {'op': 'merge', 'id': item_id, 'instance': AUTO, 'base': base, 'plan': plan_id(m['base'])}
        new = None
        if landed and m['state'] == 'merged':
            new = self._after_merge(it)
            ev.update(state='merged', landed=landed, followup=new)
        else:
            old = m['state'] == 'dropped'
            ev.update(state='dropped', reason=m.get('reason') if old else reason, by=m.get('by') if old else 'user',
                      superseded_by=m.get('superseded_by'))
        self.append(ev, check)
        return new

    def drop_merge(self, item_id, reason, by, instance, superseded_by=None):
        """R8746 (game-family R1691): a done card whose branch will never land as recorded -- its merge failed and
        another card redid the change (different content, so no patch-id twin the daemon could find), or the
        branch was given up -- stays `awaiting merge` forever otherwise: `cancel` refuses a done card and
        mark_merge is the daemon's. Marks its merge 'dropped' (no longer awaiting; no --after-merge card) and
        notes why, who, and the card that superseded it. -> the merge event."""
        if not (reason or '').strip():
            raise BoardError(TEXT('drop.reason'))
        sup = (superseded_by or '').strip() or None

        def check(items):
            it = _get(items, item_id)
            st = (it.get('merge') or {}).get('state')
            if not merge_tracked(it) or st not in ('pending', 'failed'):     # R12137: a waiting card's too
                raise Conflict(TEXT('drop.not-awaiting', card=item_id, known=st and it['state'] == 'done', state=st))
            if sup and sup not in items:
                raise BoardError(TEXT('drop.by', card=sup))
        ev = self.append({'op': 'merge', 'id': item_id, 'instance': instance, 'state': 'dropped',
                          'reason': reason.strip(), 'by': by, 'superseded_by': sup}, check)
        who = f'{by}（{instance}）' if instance and instance not in (by, AUTO) else (by or instance or '?')
        self.note(item_id, TEXT('drop.note', branch=(self.fold()[item_id]["merge"] or {}).get("branch") or "?",
                                reason=reason.strip(), by=sup, who=who), by, AUTO)
        return ev

    def fire_rechecks(self, now, merges_since, count_since=None, default_deadline_s=None, own_start=None,
                      measure=None):
        """R2388: for each closed card whose recheck (see _close_delivered) has its data in — every gate met,
        counted from the wait's own time: `merges_since(t)` -> how many merges landed after `t`, `count_since(source,
        pattern, t)` -> how many records match (R2323), own_start: WaitFacts — or has passed its deadline, post one new request
        to the card's workload (from `daemon`, refs the card: the closed card stays closed) telling a fresh
        worker to count and conclude, and mark the recheck fired. The new card is the closed card's child
        (R3464): its conclusion is noted back there and makes it unread again. `count_since` None leaves count gates unmet
        (the deadline still fires them). R12172: expired with every count: gate at 0 (the event never happened,
        the change live) closes the recheck with a note and no card ('no_event', new id None); a recheck of a card
        with a recheck card up its parent chain (a second round) tells the worker to sort a new cause from the
        same approach missing new examples, and to ask the user instead of patching the latter (R12126).
        R12171 (R12144-2): `measure(recheck, card id)` -> {'text', 'figures'} or None: the before/after figures
        the daemon counted over every family (famcount.before_after); the card carries them and its worker only
        judges. None (a merges:-only recheck has no regex to count by): the worker counts both by hand.
        -> [(card id, new item id | None, 'met'|'expired'|'no_event')].
        R14985: judged by plan_rechecks (pure, over the folded cards), written by apply_rechecks: a daemon reaching
        the board through the board service plans on its side and sends only the plan."""
        facts = WaitFacts(merges_since, count_since, default_deadline_s=default_deadline_s, own_start=own_start)
        return self.apply_rechecks(plan_rechecks(self.fold(), now, facts, count_since is not None,
                                                 default_deadline_s, measure))

    def apply_rechecks(self, plan):
        """R14985: write plan_rechecks' steps -> [(card id, new item id | None, why)] (no_line steps not listed).
        A card whose recheck fired meanwhile (another plan written first) is skipped."""
        out = []
        fired_now = {i for i, it in self.fold().items() if (it.get('recheck') or {}).get('fired')}
        for s in plan:
            iid, why = s['id'], s['why']
            if iid in fired_now:
                continue
            if why in ('no_line', 'no_event'):
                self.append({'op': 'recheck_fired', 'id': iid, 'instance': AUTO, 'why': why, 'card': None})
                if s.get('note'):
                    self.note(iid, s['note'], 'daemon', AUTO)
                if why == 'no_event':
                    out.append((iid, None, why))
                continue
            p = s['post']
            ev = self.post('request', p['to'], 'daemon', p['title'], p['body'], refs=[iid], parent=iid,
                           modify=p['modify'], assignee=host_member(self.fold().get(iid)))
            fired = {'op': 'recheck_fired', 'id': iid, 'instance': AUTO, 'why': why, 'card': ev['id']}
            if s.get('figures'):
                fired['figures'] = s['figures']      # R12171: kept for later stats (R12144-5)
            self.append(fired)
            out.append((iid, ev['id'], why))
        return out

    def cancel_recheck(self, item_id, reason, by, instance):
        """R4612 (user, R4678 A): withdraw a closed card's pending recheck by hand, when what it counts can no
        longer move (R2787 counted `op=eta` events; R4440 removed `ab eta`). No worker is woken and no recheck
        card is posted: the recheck is marked fired with why 'cancelled', and the card gets a note saying it was
        withdrawn, why and by whom. -> the cancel event."""
        if not (reason or '').strip():
            raise BoardError(TEXT('recheck-cancel.reason'))

        def check(items):
            it = _get(items, item_id)
            r = it.get('recheck')
            if it['state'] != 'done' or not r:
                raise BoardError(TEXT('recheck-cancel.none', card=item_id))
            if r.get('fired'):
                f = r['fired']
                raise Conflict(TEXT('recheck-cancel.over', card=item_id, why=f.get("why"),
                                    see=TEXT('recheck-cancel.over.see', card=f["card"]) if f.get('card') else ''))
        ev = self.append({'op': 'recheck_cancel', 'id': item_id, 'reason': reason.strip(), 'by': by,
                          'instance': instance}, check)
        who = f'{by}（{instance}）' if instance and instance != by else (by or instance or '?')
        self.note(item_id, TEXT('recheck-cancel.note', gates=", ".join(self.fold()[item_id]["recheck"]["on"]),
                                reason=reason.strip(), who=who), by, AUTO)
        return ev

    def release(self, item_id, instance):
        return self._owner_op('release', item_id, instance)

    def hand_over(self, qid, to, via):
        """R3056: atomically record that the user's answer to question `qid` goes to `to` (an item id, or
        'instance:<id>'). -> True when it is now (or already was) `to`'s; False when someone else has it, then
        the caller must not deliver it. `to` None clears a hand-over that could not be delivered (only `via`'s
        own: pass the target it wrote as `via`)."""
        def check(items):
            cur = delivered_to(_get(items, qid))
            if to is None:
                if cur != via:
                    raise Conflict(f'{qid} is handed to {cur}, not {via}')
                return
            check_undelivered(items, [qid], to)
            if cur == to:
                raise _Already()
        try:
            self.append({'op': 'handover', 'id': qid, 'to': to, 'via': via, 'instance': AUTO}, check)
        except _Already:
            return True
        except Conflict:
            return False
        return True

    def hand_after_items(self, qid):
        """R3056: a question to the user just closed; an item queued `after` it (the asker posted it to take
        the answer, R2132) takes the answer: record it before settle() resumes any waiting item on it."""
        items = self.fold()
        q = items.get(qid) or {}
        if q.get('to') not in HUMAN or delivered_to(q):
            return None
        queued = [items[i] for i, why in question_owner(items, q).items() if 'queued' in why and i in items]
        for it in sorted(queued, key=lambda i: i['seq']):    # R4031: question_owner's 'queued' cards
            if it['state'] == 'open' and it.get('from') == q.get('from'):
                return it['id'] if self.hand_over(qid, it['id'], 'after') else None
        return None

    def release_user_wait(self, item_id, answers=None, retake=False):
        """R2536: drop a stuck `user` wait. Nothing clears a `user` wait (there is no resolver for it, unlike
        `restart:`/`merges:`) and a waiting item does not lapse, so a claimed item that did `ab wait --on user`
        sits claimed forever once its asking instance ends — even after the user answers. Release it back to
        `open` (dropping the wait) so a fresh instance re-claims it and acts on the user's answer. The daemon
        (core.user_waits) calls this only once the user has answered and no live instance still holds it.
        `answers` (R2988): the question ids whose answer the wake hands over; the instance that next acts on the
        item reads them (ack_answers). R3056: refused (Conflict) when one of them is already handed to someone
        else; `retake` lets it replace a hand-over to an instance that is gone (see check_undelivered)."""
        def check(items):
            it = _get(items, item_id)
            w = it.get('waiting')
            # R3865: also a wait that names the answered question (after:/child:<q>, or children with q a child)
            names = w and any(x == 'children' or x in {f'{k}:{q}' for q in answers or () for k in ('after', 'child')}
                              for x in w['on'])
            if not (it['state'] == 'claimed' and w and ('user' in w['on'] or names)):
                raise Conflict(TEXT('wait.not-on-user', card=item_id))
            check_undelivered(items, answers, item_id, retake=retake)
        ev = {'op': 'release', 'id': item_id, 'instance': AUTO, 'drop_wait': True}
        if answers:
            ev['answers'] = list(answers)
        return self.append(ev, check)

    def reopen(self, item_id, answers=None):
        """R3865 (the user, R3855 A): the asker closed its card as done and then asked the user; the answer comes
        back to that card instead of a daemon forward item: it goes back to open (its old result kept as
        `reopened.result`, readers cleared so it is new again when it is done), holding `answers` (delivered_to,
        resumed_answers), and a fresh instance continues it. Refused (Conflict) unless it is done, or when an
        answer is already handed to someone else."""
        def check(items):
            it = _get(items, item_id)
            if it['state'] != 'done':
                raise Conflict(f'{item_id} is {it["state"]}, not done')
            check_undelivered(items, answers, item_id)
        ev = {'op': 'reopen', 'id': item_id, 'instance': AUTO}
        if answers:
            ev['answers'] = list(answers)
        return self.append(ev, check)

    def renew(self, item_id, instance):
        return self._owner_op('renew', item_id, instance)

    def cancel(self, item_id, instance, reason=''):
        return self._owner_op('cancel', item_id, instance, {'reason': reason}, force=True)

    def read(self, item_id, by, instance=None):
        seen = {}

        def check(items):
            seen['parent'] = _get(items, item_id).get('parent')
        out = self.append({'op': 'read', 'id': item_id, 'by': by, 'instance': instance}, check)
        if is_person_reader(by) and seen.get('parent'):     # fold again only when there is a parent to look at
            self._read_settled_parents(item_id, by)
        return out

    def _read_settled_parents(self, item_id, by='user'):
        """R412: the user read a child result; a parent the board settled on its children (no result of its
        own beyond them) whose every child the user has now read is marked read too, so it leaves Needs you.
        Walks up while that holds (a settled grandparent of settled parents). R10192: per person: a member's
        read (member:<name>) marks the parent read for that member only, once they read every child."""
        items = self.fold()
        owner = by in HUMAN
        pid = (items.get(item_id) or {}).get('parent')
        while pid in items:
            par = items[pid]
            done_by = (any(r in HUMAN for r in par['readers']) if owner else by in par['readers'])
            if not (par['state'] == 'done' and par.get('done_instance') == AUTO and par.get('waited')
                    and _children_only(par['waited']) and not done_by
                    and children_all_read(items, par, None if owner else by)):
                return
            who = 'user' if owner else by
            self.append({'op': 'read', 'id': pid, 'by': who, 'instance': AUTO})
            par['readers'] = par['readers'] + [who]
            pid = par.get('parent')

    # ---------- compaction (R1024) ----------
    def compact(self, keep_s, now=None, keep_n=0):
        """Fold items finished (done / cancelled) more than `keep_s` seconds ago, with no event of theirs in
        that window, into snapshot.json, and move their events from board.jsonl to archive/YYYY-MM.jsonl
        (by the event's own time; nothing is deleted). R1060: with `keep_n` > 0 the `keep_n` most recently
        finished items still in board.jsonl (by the seq of their last event) stay too, whatever their age, so `keep_s`
        is only the floor under which nothing folds; R83: of those, only the ones the console shows (shown_items:
        user tasks and what hangs on them or on live work) — the rest folds at the floor. Seqs never change. Runs under the board lock, so no
        append is lost. Order: archive, then snapshot, then board.jsonl: a crash or a reader in between sees
        events the snapshot already holds, which fold() skips by snap_seq; the archive skips seqs it has.
        The last event always stays in board.jsonl (code that takes the top seq from it keeps working).
        -> {'items': n folded, 'events': n moved, 'kept': n left} (zeros when there was nothing to do)."""
        if not self.exists():
            return {'items': 0, 'events': 0, 'kept': 0}
        with FileLock(self.lockfile):
            evs = self.events()
            now = self.clock() if now is None else now
            items = self.fold(evs, now)
            cutoff = now - keep_s
            last_t, last_seq = {}, {}
            for e in evs:
                if e.get('id'):
                    last_t[e['id']] = max(last_t.get(e['id'], 0), e['t'])
                    last_seq[e['id']] = e['seq']
            ids = {i for i, it in items.items()
                   if i in last_t and it['state'] in ('done', 'cancelled')
                   and (it.get('closed_t') or now) < cutoff and last_t[i] < cutoff}
            if keep_n and ids:
                done = sorted((i for i, it in items.items() if i in last_t and it['state'] in ('done', 'cancelled')),
                              key=last_seq.get, reverse=True)
                # R83: of those, only what the console shows stays: a finished item that hangs on no user task
                # still on the board (agent sub-part of a folded task, reconcile/daemon notice) folds at keep_s
                ids -= shown_items(items, set(done[:keep_n]))
            moved = [e for e in evs if e.get('id') in ids]
            if not moved:
                return {'items': 0, 'events': 0, 'kept': len(evs)}
            months = {}
            for e in moved:
                months.setdefault(datetime.fromtimestamp(e['t']).strftime('%Y-%m'), []).append(e)
            os.makedirs(self.archdir, exist_ok=True)
            for month, es in months.items():
                path = os.path.join(self.archdir, f'{month}.jsonl')
                have = {e.get('seq') for e in _read_jsonl(path)}
                lines = ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in es if e['seq'] not in have)
                if lines:
                    with open(path, 'a', encoding='utf-8', newline='\n') as fh:
                        fh.write(lines)
                        fh.flush()
                        os.fsync(fh.fileno())
            snap = self.snapshot()
            new_items = dict(snap['items'])
            ev_months = {}
            for e in moved:
                ev_months.setdefault(e['id'], set()).add(datetime.fromtimestamp(e['t']).strftime('%Y-%m'))
            for i in ids:
                it = {k: v for k, v in items[i].items() if k not in ('children', 'lease_until', 'expired_from')}
                old = snap['items'].get(i) or {}
                it['snap_seq'] = max([e['seq'] for e in moved if e['id'] == i] + [old.get('snap_seq') or 0])
                it['archived'] = sorted(set(old.get('archived') or ()) | ev_months[i])
                new_items[i] = it
            top = max(snap.get('last_seq') or 0, evs[-1]['seq'])
            atomic_write(self.snapfile, json.dumps({'v': 1, 'last_seq': top, 'compacted_t': now,
                                                    'items': new_items}, ensure_ascii=False), tries=200)
            kept = [e for e in evs if e.get('id') not in ids or e is evs[-1]]
            atomic_write(self.log, ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in kept), tries=200)
            return {'items': len(ids), 'events': len(moved), 'kept': len(kept)}


# ---------------------------------------------------------------- R14985: the judging half of fire_rechecks
# Board.fire_rechecks is judged by the daemon's records (its action log, every family's counts: callables) and
# written to the board. Split so the daemon, reaching the board through the board service (boardport.RemoteBoard),
# judges on its side over the cards it folded and sends only the result (apply_rechecks); the Board itself runs both
# halves in one process, as before.

def plan_rechecks(items, now, facts, counted=True, default_deadline_s=None, measure=None):
    """-> the steps Board.fire_rechecks writes (its doc), oldest card first: {id, why} with why 'no_line' (no
    recheck field), 'no_event' (+ note), or 'met' / 'expired' (+ post {to, title, body, modify}, figures?).
    `counted`: count gates were counted (fire_rechecks' count_since given)."""
    from .membertext import inline, posted_by, result_marked
    plan = []
    recheck_cards = {((x.get('recheck') or {}).get('fired') or {}).get('card') for x in items.values()} - {None}
    for it in items.values():
        r = it.get('recheck')
        if not r or r.get('fired') or it['state'] != 'done':
            continue
        gates = card_waits(items, it, facts)                     # R2667: the shared rule
        unmet = [g['on'] for g in gates if not g['met']]
        dl = wait_deadline_s(r, default_deadline_s)
        if unmet and (dl is None or now < r['t'] + dl):
            continue
        why = 'expired' if unmet else 'met'
        if not any(recheck_set(f) for f in item_rounds(it)):   # R2735: no recheck field (R9109-3): no card
            plan.append({'id': it['id'], 'why': 'no_line'})
            continue
        counts = [g for g in gates if g['kind'] == 'count']
        if unmet and counted and counts and all(
                not g['met'] and g['done'] == 0 and not g['error'] and not g['branch'] for g in counts):
            # R12172 (R12085): the counted event never happened once, change live: nothing to judge, so the
            # daemon closes the recheck with a note instead of waking a worker to write "量不出来"
            plan.append({'id': it['id'], 'why': 'no_event',
                         'note': TEXT('recheck.no-event', after=_dur_text(dl), gates=", ".join(g["on"] for g in counts))})
            continue
        earlier, cur, seen = [], it, set()     # R12172 (R12126): recheck cards up this card's parent chain
        while cur and cur['id'] not in seen:
            seen.add(cur['id'])
            if cur['id'] in recheck_cards:
                earlier.append(cur['id'])
            cur = items.get(cur.get('parent'))
        state = (TEXT('recheck.expired', after=_dur_text(dl), unmet=", ".join(unmet)) if unmet
                 else TEXT('recheck.counted', gates=", ".join(r["on"])))
        again = (TEXT('recheck.again', n=len(earlier) + 1, earlier="、".join(reversed(earlier))) if earlier else '')
        m = measure(r, it['id']) if measure else None
        if m and not m.get('figures'):      # e.g. its branch never landed: nothing after the change to count
            how = TEXT('recheck.how.no-figures', measured=m['text'])
        elif m:
            how = TEXT('recheck.how.figures', measured=m['text'])
        else:
            how = TEXT('recheck.how.by-hand')
        body = TEXT('recheck.body', card=it["id"], state=state, how=how, again=again,
                    title=inline(it.get("title"), posted_by(it)) or "",
                    result=result_marked(it.get("result"), it, items) or "")     # R16637
        # R3464 (user, R3466): the recheck card is a child of the card it checks, so its conclusion is
        # noted back on that card (done -> parent note) and, by R3386, makes it unread for the user again
        step = {'id': it['id'], 'why': why,
                'post': {'to': it.get('by') or it['to'], 'title': TEXT('recheck.title', card=it["id"],
                                                                        title=inline(it.get("title"), posted_by(it)) or "")[:200],
                         'body': body, 'modify': carried_modify(it)}}   # R8894: as the card it checks
        if m and m.get('figures'):
            step['figures'] = m['figures']
        plan.append(step)
    return plan
