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
from datetime import datetime

from . import wakeup
from .lock import FileLock
# R3063: board.py was split by concern; every name the modules below define stays importable as
# brickyard.board.<name> (callers, tests and monkeypatches use this module).
from .board_base import (  # noqa: F401
    AUTO, BROADCAST, CLAIMABLE, COUNT_BOARD_FIELDS, COUNT_PATTERN_MAX, COUNT_TEXT_MAX, DEFAULT_LEASE_S, HUMAN,
    ITEM_ID_RE, KINDS, LIVE, OLD_DIR, OLD_KINDS, POKE_OPS, RENAMED, RECHECK_GATES, RECHECK_LINE_RE, RECHECK_NONE_RE, VERIFY_RE, WAIT_RE,
    _ARCHIVE_CACHE, _SNAP_CACHE, BoardError, Conflict, _archive_index, _clock, _dur_text, _get, _positive,
    _inherit_discuss, _inherit_modify, _read_jsonl, _safe, addressed_to, atomic_write, has_read, is_discuss,
    is_person_reader, may_modify, poke_path, read_poke, reader_of)
from . import board_overlap as overlap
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
    answer_left_in_note, answer_taken, compose_result, delete_words, full_answer, direct_why, followups, has_recheck_line, host_tasks,
    is_question, is_user_task, knowledge_missing, late_user_notes, links, note_refs, question_owner, walk_links, round_questions, round_unanswered, subtree)
from .board_waits import (  # noqa: F401
    WaitFacts, _Already, _children_only, awaiting_merge, merge_tracked, _holds_card, _mark_delivered, _still_waiting, answers_not_acted_on,
    card_waits, check_undelivered, child_blocks, claim_questions, children_all_read, count_pattern_error, count_record_text,
    count_since, delivered_to, dep_met, dep_word, deps_done, merge_holds, merges_after, own_merge_start, pending_waits, unmet_deps, waiting_on,
    settled_result, shown_items, unread_answer, user_has_read, wait_deadline_at, wait_deadline_s, wait_gate,
    waits_for, woken_by_answers)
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
            raise Conflict(f'{item_id}: instance {instance} has handed off ({o["id"]}) and may not claim or renew '
                           f'any more; its successor goes on with the work')


class Board:
    def __init__(self, root, clock=None):
        self.root = os.path.abspath(root)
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

    def snapshot(self):
        """-> {'last_seq', 'items'} folded out of board.jsonl by compact() (empty without one). Cached per
        file version; callers must not mutate it (fold copies what it changes). R178: the cache is process-wide
        per path (like _archive_index): the console builds a new Board per archived card it draws, and a
        per-instance cache re-parsed the whole snapshot.json (MBs) for each one."""
        try:
            st = os.stat(self.snapfile)
        except OSError:
            return {'last_seq': 0, 'items': {}}
        key = (st.st_mtime_ns, st.st_size, st.st_ino)   # ino: atomic_write's replace gives a new file
        hit = _SNAP_CACHE.get(self.snapfile)
        if hit and hit[0] == key:
            return hit[1]
        try:
            with open(self.snapfile, encoding='utf-8') as fh:
                snap = json.load(fh)
        except (OSError, ValueError):
            return {'last_seq': 0, 'items': {}}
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
        d = os.path.join(self.root, 'alive')
        out = {}
        if os.path.isdir(d):
            for name in os.listdir(d):
                if name == OLD_DIR:
                    continue
                try:
                    with open(os.path.join(d, name), encoding='utf-8') as fh:
                        out[name] = float(fh.read().strip() or 0)
                except (OSError, ValueError):
                    pass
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
        last_act = {}
        snap = self.snapshot()['items']
        items = {k: dict(v, children=[]) for k, v in snap.items()}   # shallow; deep-copied on first event
        owned = set()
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
                if e.get('discuss'):                # R7652: Discuss only (board_base.is_discuss)
                    items[e['id']]['discuss'] = True
                if e.get('needs_changes'):          # R14079: the answer box asks for Allow changes
                    items[e['id']]['needs_changes'] = True
                if e.get('hands_over') in items:    # R3056: a forward item takes the answer to that question
                    _mark_delivered(items, owned, snap, e['hands_over'], e['id'], 'post', e['t'])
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
                          last_claim_t=e['t'])
                if 'git_base' in e:         # gittrack: repo HEADs when this claim was taken
                    it['git_base'] = e['git_base']
                it['member'] = e.get('member')   # R9163: claimed by a member's runner over the API (memberwork)
            elif op == 'assign':             # R9163: the owner (or a member's own post) names whose card it is
                it['assignee'] = e.get('member') or None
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
                    it['waiting'] = None
                if e.get('answers'):          # R2988: the answered questions that woke it (see ack_answers)
                    it['resumed_answers'] = list(e['answers'])
                    for q in e['answers']:    # R3056: ...and that item now holds each of those answers
                        _mark_delivered(items, owned, snap, q, it['id'], 'resume', e['t'])
            elif op == 'reopen':             # R3865: a done card the user's answer comes back to (Board.reopen)
                it['reopened'] = {'t': e['t'], 'result': it.get('result'), 'answers': list(e.get('answers') or [])}
                it.update(state='open', by=None, instance=None, claim_t=None, result=None, closed_t=None,
                          waiting=None, readers=[], given=None, queued_t=e['t'])   # R6617: the old result already holds the given
                if e.get('answers'):
                    it['resumed_answers'] = list(e['answers'])
                    for q in e['answers']:
                        _mark_delivered(items, owned, snap, q, it['id'], 'reopen', e['t'])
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
                    it['merge'] = dict(e['merge'], state='pending', t=e['t'])
                if e.get('after_merge'):    # R8198: the step the board hands on once that branch lands
                    it['after_merge'] = e['after_merge']
                if e.get('delivery'):       # R9163: a member's branch + commit on GitHub (memberwork.done)
                    it['delivery'] = dict(e['delivery'])
                if e.get('timing'):         # R10241-4: a member card's segments, seconds (memberwork.TIMING)
                    it['timing'] = dict(e['timing'])
            elif op == 'merge':              # R8198: where the delivered branch stands (Board.mark_merge)
                it['merge'] = dict(it.get('merge') or {}, state=e['state'], t=e['t'],
                                   fix=e.get('fix') or ((it.get('merge') or {}).get('fix') if e['state'] == 'dropped' else None),
                                   followup=e.get('followup') or (it.get('merge') or {}).get('followup'),
                                   # R12135: the base commit that landed it, written once, with 'merged'
                                   landed=e.get('landed') or (it.get('merge') or {}).get('landed'))
                if e['state'] == 'dropped':  # R8746: given up on (ab merge drop / its repair card cancelled)
                    it['merge'].update(reason=e.get('reason'), by=e.get('by'), superseded_by=e.get('superseded_by'))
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
                it['waiting'] = {'on': list(e['on']), 'note': event_text(e, 'note') or '', 'commit': e.get('commit'),
                                 't': e['t'], 'instance': inst, 'resolved': {},
                                 'deadline_s': e.get('deadline_s'), 'resume': bool(e.get('resume')),
                                 'count_pattern': e.get('count_pattern'),
                                 **_round(e, 'note')}         # R6927, R7936, R8584, R9109-1
                it['instance'] = None    # held by the workload now: no instance has to stay alive (or hand it off)
                if 'commits' in e:       # R2708: a task delivered by `ab wait` (merges:/restart:) records them here
                    it['commits'] = _merge_commits(it.get('commits'), e['commits'])
                if e.get('merge'):       # R8198: see done; shown once the card is closed
                    it['merge'] = dict(e['merge'], state='pending', t=e['t'])
            elif op == 'wait_deadline':      # R2353: a deadline set on a wait already parked (from its start)
                if it['waiting']:
                    it['waiting']['deadline_s'] = e.get('deadline_s')
            elif op == 'grant':              # R3556: the user authorized it in the console (Board.grant)
                it['modify'] = True
                it['granted'] = {'t': e['t'], 'via': e.get('via')}
            elif op == 'resolve':
                if it['waiting']:
                    it['waiting']['resolved'][e['on']] = e['t']
            elif op == 'note':
                rec = {'t': e['t'], 'seq': e['seq'], 'text': e.get('text') or '', 'from': e.get('by'),
                       'child': e.get('child')}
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
            elif op == 'read':
                if e['by'] not in it['readers']:
                    it['readers'].append(e['by'])
        for it in items.values():
            par = items.get(it.get('parent'))
            if par is not None:
                par['children'].append(it['id'])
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

    # ---------- writes ----------
    def append(self, event, check=None):
        """Append under the lock. `check(items)` may raise to reject (CAS). Returns the stored event."""
        self.ensure()
        with FileLock(self.lockfile):
            evs = self.events()
            now = self.clock()
            if check is not None:
                check(self.fold(evs, now))
            seq = self.last_seq(evs) + 1
            ev = {'seq': seq, 't': now, 'ts': datetime.fromtimestamp(now).astimezone().isoformat(timespec='seconds')}
            ev.update(event)
            if ev['op'] == 'post':
                ev['id'] = KINDS[ev['kind']] + str(seq)
            line = json.dumps(ev, ensure_ascii=False) + '\n'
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
                render_md(self, evs + [ev], now)
            except Exception:
                pass  # the view is a convenience; never fail a write over it
            if ev['op'] in POKE_OPS:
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
        return ev

    def post(self, kind, to, frm, title, body='', after=(), refs=(), instance=None, urgent=False, type=None, wait=False,
             options=(), recommend=None, parent=None, route=None, model=None, trigger=None,
             hands_over=None, origin=None, modify=None, cross_family=False, effort=None, discuss=False,
             assignee=None, touches=None, needs_changes=False):
        """`needs_changes` (R14079, `ab post --needs-changes`): a worker's question to the user whose every
        answer means changing code; the console marks its answer box "tick Allow changes" (an answer without it
        authorizes nothing). Kept only on a request to a person from a non-person, dropped on a Plan card's question.
        `touches` (R13205): the repo paths this card will change (`ab post --touches`); [] = no code; None =
        not given, read from the code paths its title and body name. See board_overlap and place() below.
        `modify` (R3556, board_base.may_modify): True / False = the user's own choice for this item, kept only
        when a person posts it (`frm` in HUMAN: the console); None = not stated. Whatever a non-person passes is
        dropped, and the item inherits instead (_inherit_modify): a worker cannot authorize its own cards.
        `discuss` (R7652, board_base.is_discuss): the console's Discuss only; written with modify False. A worker's
        card inherits it from the items its instance holds (_inherit_discuss), the daemon's own card states it.
        `cross_family` (R4165, the user's answer R4168): the poster is another family's worker (cli: `--as` names
        a family that is not this board's). Its card asks this family to fix or change something, so it is
        written modify=True (questions to the user carry none); the poster's own card's modify does not follow.
        The daemon's and reconcile's own cards (`frm` in SYSTEM_POSTERS, no `instance`: Python callers only, no
        command has the flag) keep what they state: each call site fixes its value (R8894: knowledge and plan upkeep
        cards False, the daemon's stuck checks False, the rest from the items the card continues, daemon/core.py).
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
            raise BoardError(RENAMED)
        if kind not in KINDS:
            raise BoardError(f'unknown kind {kind!r}; one of {", ".join(KINDS)}')
        if not to or not title:
            raise BoardError('post needs --to and --title')
        ev = {'op': 'post', 'kind': kind, 'to': to, 'from': frm, 'title': title, 'body': body,
              'after': list(after), 'refs': list(refs), 'instance': instance,
              'type': type, 'wait': bool(wait)}
        if urgent:
            ev['urgent'] = True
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
        if parent:
            if parent not in self.fold():
                raise BoardError(f'no parent item {parent}')
            ev['parent'] = parent
        opts = [dict(o) for o in options or ()]
        if opts:
            keys = [o.get('key') for o in opts]
            if not all(keys) or len(set(keys)) != len(keys):
                raise BoardError('options need distinct non-empty keys')
            ev['options'] = [{'key': o['key'], 'label': o.get('label') or o['key'], 'desc': o.get('desc') or ''}
                             for o in opts]
        if recommend is not None:
            if recommend not in {o['key'] for o in ev.get('options', [])}:
                raise BoardError(f'--recommend {recommend!r} is not one of the option keys')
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
            merged into it while that one has not started, else waits after it (board_overlap.placement)."""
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
            if not hands_over:
                return self.append(ev, place)

        def check(items):
            _check(items)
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
                    ev['modify'] = bool(modify)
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

    def grant(self, item_id, instance, via=None):
        """R3556: the user authorizes a live item to change what its family maintains (R7096 A: by answering
        its question with Allow changes ticked, actions.answer; `via`: that question). Not a CLI command: an instance cannot grant. The daemon
        gives the item's next instance a worktree. -> the event, or None when it is already authorized."""
        def check(items):
            it = _get(items, item_id)
            if it['state'] not in LIVE:
                raise Conflict(f'{item_id} is {it["state"]}; authorize a live item (a finished one: a new task)')
            if it.get('modify') is True or it.get('discuss'):   # R7652: Discuss only is never granted in place
                raise _Already()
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
                raise BoardError(f'{item_id} is not a card a worker takes; only those are assigned')
            if it['state'] not in LIVE:
                raise Conflict(f'{item_id} is {it["state"]}; only a live card is assigned')
            own = (it.get('trigger') or {}).get('member')
            if own and own == it.get('assignee') and (member or None) != own:
                # R9168 (the user, R9104): no taking over a member's own card; the owner posts a card of their own
                raise Conflict(f'{item_id} is {own}\'s own card: it stays theirs (post your own card to do it here)')
            if it['state'] == 'claimed' and not it.get('waiting') and it.get('member') != (member or None):
                raise Conflict(f'{item_id} is being worked by {it["instance"]}; assign it once that claim ends')
        return self.append({'op': 'assign', 'id': item_id, 'member': member or None, 'instance': instance}, check)

    def claim(self, item_id, by, instance, lease_s=DEFAULT_LEASE_S, expect='open', extra=None):
        """`extra`: more fields for the claim event (gittrack.at_claim: git_base). R4440: no estimate any more
        (`eta_s` / the `eta` op of older events are read past): every claim counts as eta.DEFAULT_ETA_S."""
        def check(items):
            it = _get(items, item_id)
            if it['kind'] not in CLAIMABLE:
                raise BoardError(f'{item_id} is a {it["kind"]}; only {"/".join(sorted(CLAIMABLE))} can be claimed')
            if it['to'] not in (by, BROADCAST):
                raise BoardError(f'{item_id} is addressed to {it["to"]}, not {by}')
            if it['state'] != expect:
                holder = f' by {it["by"]} ({it["instance"]})' if it['state'] == 'claimed' else ''
                raise Conflict(f'{item_id} is {it["state"]}{holder}, expected {expect}')
            if expect == 'claimed' and it['instance'] == instance:
                raise Conflict(f'{item_id} already claimed by you')
            if it.get('assignee') and (extra or {}).get('member') != it['assignee']:
                # R9168: each member runs their own cards on their own quota; nothing on this machine takes one
                raise Conflict(f'{item_id} is {it["assignee"]}\'s card: only their runner claims it')
            _refuse_handed_off(items, instance, item_id)
        ev = dict(extra or {})
        ev.update({'op': 'claim', 'id': item_id, 'by': by, 'instance': instance, 'lease_s': lease_s})
        return self.append(ev, check)

    def _owner_op(self, op, item_id, instance, extra=None, force=False):
        def check(items):
            it = _get(items, item_id)
            if it['state'] in ('done', 'cancelled'):
                raise Conflict(f'{item_id} is already {it["state"]}')
            if op in ('release', 'renew') and it['state'] != 'claimed':
                raise Conflict(f'{item_id} is {it["state"]}, not claimed')
            if op == 'renew':
                _refuse_handed_off(items, instance, item_id)
            if op == 'done' and not force:
                live = [c for c in it['children'] if items[c]['state'] in ('open', 'claimed')]
                if live:
                    raise Conflict(f'{item_id} has live child items ({", ".join(live)}); `ab wait {item_id} '
                                   f'--on children --fields-file <path>` (what is left in explain) keeps it in Active until they are '
                                   f'done; it then comes back to a fresh instance for the final answer (R601)')
                fu = [o['id'] for o in followups(items, it) if o['state'] in LIVE and not o.get('parent')]
                if fu:   # R1987: the task is done only once what it set off is done too
                    raise Conflict(f'{item_id} has live follow-ups you posted for it ({", ".join(fu)}); `ab wait '
                                   f'{item_id} ' + ' '.join(f'--on after:{x}' for x in fu) + ' --fields-file <path>` keeps '
                                   f'it in Active until they are done (next time post them with --parent {item_id})')
            if op == 'wait' and it['state'] != 'claimed':
                raise Conflict(f'{item_id} is {it["state"]}; claim it before `ab wait`')
            if it.get('waiting') and op in ('done', 'wait'):
                pass            # whoever holds the workload finishes a waiting item; its claimant may be gone
            elif not force and it['kind'] in CLAIMABLE and op != 'cancel':
                if it['state'] != 'claimed' or it['instance'] != instance:
                    raise Conflict(f'{item_id} is not claimed by this instance ({it["state"]}, {it["instance"]})')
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
        it = self.fold().get(item_id) or {}
        if it.get('state') not in ('done', 'cancelled'):
            return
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
                    raise BoardError(f'no board at {other}')
                board, label, target, by = Board(other, clock=self.clock), f'{fam}:{item_id}', org['id'], fam
                up_by = fam
                res = qualify_ids(res, fam, org['family'])   # R13077: its bare ids are cards of this board
            except Exception as ex:
                import logging
                logging.getLogger(__name__).warning('R3350: could not post %s result back to its origin: %s',
                                                    item_id, ex)
                return
        text = f'{label} {verb}: {res}'
        try:
            if target is None:
                if it.get('from') in HUMAN or it.get('to') in HUMAN:
                    return
                start = it
            else:
                board.note(target, text, by=by, instance=instance if board is self else None, child=label)
                items = board.fold()
                start = items.get(target) or {}
                if board is self and start.get('state') not in ('done', 'cancelled'):
                    return                               # its holder carries it on
            items = board.fold()
            if target is not None and ((start.get('recheck') or {}).get('fired') or {}).get('card') == item_id:
                text = f'复查 {target} 的结论（{label}）：{res}'
            elif target is not None:
                text = f'{label} {verb}（结果在 {target} 上）: {res}'
            for root in sorted(r for r, why in host_tasks(items, start).items() if 'mention' not in why):
                if root not in (target, item_id if board is self else None):
                    board.note(root, text, by=up_by, instance=instance if board is self else None, relay=label)
        except Exception as ex:
            if board is self:
                raise
            import logging
            logging.getLogger(__name__).warning('R3350: could not post %s result back to its origin: %s',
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
        needs a deadline (a pattern that never matches must not hold the card forever) and always resumes:
        the data is in, so a fresh instance reads it and concludes.
        `extra` (R2708): more fields for the wait event (gittrack.at_done: the commits made under this claim)."""
        on = [x.strip() for x in on if x and x.strip()]
        bad = [x for x in on if not WAIT_RE.match(x)]
        if not on or bad:
            raise BoardError(f'--on takes restart:<proc> | child:<id> | after:<id> | merges:<n> | '
                             f'count:board|actions:<n> | proc:<pid> | children | user (got {bad or on})')
        if any(x.startswith('proc:') for x in on):
            resume = True       # R11199: a process ending leaves the card's work to finish (R630): back to open
        counts = [x for x in on if x.startswith('count:')]
        if counts or count_pattern:
            if len(counts) != 1:
                raise BoardError('--count-pattern goes with exactly one --on count:<board|actions>:<n> '
                                 f'(got {counts or "none"})')
            why = count_pattern_error(count_pattern)
            if why:
                raise BoardError(why)
            if deadline_s is None:
                raise BoardError('--on count:… needs --deadline <dur> (e.g. 3d): if the data never adds up the '
                                 'card is released to a fresh instance that concludes from what was counted')
            resume = True
        if deadline_s is None and any(x.startswith('merges:') for x in on):
            # R2353: a merges: wait written as "N merges or N days" with no deadline hung for days when merges
            # were rare (R2183, R2323): the days must be a real --deadline, so it is refused like count:.
            raise BoardError('--on merges:<n> needs --deadline <dur> (e.g. 3d): merges can be rare, so without '
                             'one the card can wait for weeks; at the deadline it goes back to open (R2353)')
        if any(x.startswith(RECHECK_GATES) for x in on) and any(_holds_card(x) for x in on):
            # R2388: a recheck gate closes the card as delivered and runs on as a monitor; a card that still
            # waits on other items or the user is not delivered yet, so the two do not go into one wait
            raise BoardError('--on merges:/count: (a recheck: the card closes at once and the daemon posts a new '
                             'card when the data is in) cannot sit next to children / child: / after: / user: wait '
                             'on those first; when the card comes back, `ab wait` it on the recheck gate (R2388)')
        if resume and any(x.startswith('merges:') for x in on):
            # R8198 (user, R8191): "wait for one merge, then go on" was a merges: gate, which is a recheck and
            # closes the card at once, so the next step was lost (R8181: R1489). A merge is not waited for any
            # more: done hands it to the merge queue, and a step for after the merge goes with the done.
            raise BoardError('--resume with --on merges:<n> is gone (R8198): merges: only counts merges for a '
                             'recheck. For a step that can run only once your branch is merged: `ab done <id> '
                             '--after-merge "<the step>" …`; the board posts it as a new card under this one when '
                             'the branch lands')
        if resume and not commit and any(x.startswith('restart:') for x in on):
            raise BoardError('--resume with --on restart:<proc> needs --commit <sha> (the change the restart must '
                             'load), else any unrelated restart would wake it (R212)')
        self._refuse_met_resume(item_id, instance, on, resume)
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
        raise BoardError(
            f'not waiting: {", ".join(on)} is already met, so this wait would put {item_id} back to open for a fresh '
            f'instance while you go on with it too (two workers on one card, R8286). {item_id} stays yours: '
            + (f'read the answers ({", ".join(f"`ab show {q}`" for q in asked)}) ' if asked else 'read their results ')
            + 'and do the next step now, in this turn; then `ab done`, or `ab wait` on what is still pending.')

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
                raise BoardError(f'{item_id} is not waiting')
        return self.append({'op': 'wait_deadline', 'id': item_id, 'deadline_s': _positive(deadline_s), 'by': by},
                           check)

    def note(self, item_id, text, by=None, instance=None, child=None, relay=None):
        """A line on an item's card that changes nothing else: a child's result, a backfilled fact.
        `relay` (R5923): the child label (`Rnn` / `family:Rnn`) whose result this plain note carries up to the
        user's task (_deliver_result); the console then does not show that result a second time."""
        def check(items):
            _get(items, item_id)
        ev = {'op': 'note', 'id': item_id, 'text': text, 'by': by, 'instance': instance}
        if child:
            ev['child'] = child
        if relay:
            ev['relay'] = relay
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
            c = settle(cause, plan, planned)
        except ValueError as e:
            raise BoardError(f'not recorded: {e}') from None

        def check(items):
            it = _get(items, item_id)
            if it['state'] != 'claimed' or (instance and instance != AUTO and it.get('instance') != instance):
                raise Conflict(f'{item_id} is not a card you are working on ({it["state"]}); its holder records '
                               'its cause')
        return self.append({'op': 'note', 'id': item_id, 'text': cause_text(c), 'by': by, 'instance': instance,
                            'cause': c}, check)

    def resolve_restarts(self, proc, started_t, loaded=None):
        """A `proc` process (daemon, console) started at `started_t` runs every commit merged before then:
        meet its `restart:<proc>` waits. A wait on a card with a commit or a merge record is met when
        `loaded(card)` says the process has its change (True; loaded.card_loaded: the commit its branch landed
        as), whenever the wait was posted (board R331: the restart often comes first); False keeps it waiting;
        R12137: None (can't tell) keeps it too (the console lists it as such), never guessed by time. Only a wait
        with neither (or no `loaded`) falls back to: posted before the start. -> how many."""
        key, n = f'restart:{proc}', 0
        for it in self.fold().values():
            w = it.get('waiting')
            if not (w and it['state'] == 'claimed' and key in w['on'] and key not in w['resolved']):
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

    def proc_waiters(self, pid):
        """R11199: -> ids of the claimed cards whose wait has an unmet `proc:<pid>` gate."""
        key = f'proc:{int(pid)}'
        return [it['id'] for it in self.fold().values()
                if it['state'] == 'claimed' and it.get('waiting') and key in it['waiting']['on']
                and key not in it['waiting']['resolved']]

    def proc_gates(self):
        """R11199: -> {pid: [card ids]} of every unmet `proc:<pid>` gate on the board."""
        out = {}
        for it in self.fold().values():
            w = it.get('waiting')
            if it['state'] != 'claimed' or not w:
                continue
            for on in w['on']:
                if on.startswith('proc:') and on not in w['resolved']:
                    out.setdefault(int(on[5:]), []).append(it['id'])
        return out

    def resolve_proc(self, pid, note=None):
        """R11199 (R11172): process `pid` has exited: meet the `proc:<pid>` gate of every card waiting on it,
        with `note` (how long it ran, its log's last lines) on the card first, then settle (a proc: wait always
        resumes, so the card goes back to open for whichever instance claims it next: no instance has to be alive
        or woken, R630). -> the card ids met."""
        key, out = f'proc:{int(pid)}', []
        for iid in self.proc_waiters(pid):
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

    def resolve_gates(self, merges_since, count_since=None, own_start=None):
        """A `merges:<n>` wait is met once `n` branches have merged since it was posted (its baseline is the
        wait's timestamp). `merges_since(t)` -> how many merges have landed after time `t` (the daemon counts
        them cheaply from the action log, no agent). The board then settles the item to done. -> how many met.
        R2323: a `count:<source>:<n>` wait is met once `count_since(source, pattern, t)` >= n (the daemon counts
        records of `source` after `t` matching the wait's count_pattern); None skips count gates."""
        n, facts = 0, WaitFacts(merges_since, count_since, own_start=own_start)    # R10675: own_start, see WaitFacts
        items = self.fold()
        for it in items.values():
            if not (it.get('waiting') and it['state'] == 'claimed'):
                continue
            for g in card_waits(items, it, facts):      # R2667: the shared rule
                if g['kind'] in ('merges', 'count') and g['met'] and not g['resolved']:
                    self.append({'op': 'resolve', 'id': it['id'], 'on': g['on'], 'instance': AUTO})
                    n += 1
        if n:
            self.settle()
        return n

    def resolve_expired_waits(self, now, default_deadline_s=None):
        """R2885: a wait with a deadline that passes while its conditions are still unmet is released — the
        card drops its wait and goes back to `open`, so a fresh instance re-claims it and concludes from the
        data it has (or explains / asks the user), instead of waiting forever (e.g. a `merges:6` gate that is
        never reached). The deadline is the wait's own `deadline_s` (from `ab wait --deadline`); when none was
        given it falls back to `default_deadline_s` (policy `wait_deadline_default`) — but the fallback applies
        only to a wait that includes a `merges:` gate, so `user`/`restart`/`children` waits keep their
        never-lapse semantics unless an explicit deadline is set. Both the expiry and the still-unmet
        conditions are noted on the card. -> how many released."""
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
            self.note(it['id'], f'因到期放出 (wait deadline {_dur_text(dl)} reached; still unmet: {pend}). '
                                f'由领取的实例用手头数据出结论，数据不够则说明原因或回问用户。', instance=AUTO)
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
            self.note(it['id'], f'这张卡的分支 {m.get("branch") or "?"} 已放弃合并（{why}），所以 '
                                f'{", ".join(w["pending"])} 永远等不到，已放回 open。接手的实例：先查主分支上是否已有别的提交'
                                f'做了同样的事（git log --grep、看代码），有就 done 并写明是哪个提交；没有就重做。'
                                f'原等待结果：{w.get("note") or ""}', instance=AUTO)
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
                     if it['state'] == 'claimed' and it['waiting'] and not it['waiting']['pending']]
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
                    self.note(it['id'], f'{tgt["id"]}（这张卡并进去的那张）被取消了，这张退回自己做', instance=AUTO)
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
                    gone = ''.join(f'\n（R3056：用户对 {q} 的回答已交给 {t} 接手，这里不要再按它做、也不要再问用户。）'
                                   for q, t in taken.items())
                    # R6606: the wait result is not copied here any more (the user read it as the wait; the
                    # brief shows it once as `given`, and the done result adds to it)
                    self.note(it['id'], f'{", ".join(w["on"])} 已满足，已放回，接着做（上次 wait 的结论见 given）' + gone + (
                        '\n（R601：先读它们各自的结果；没有剩下的活也要把读到的结果和最终结论写给用户（只写 given 之外新增的），再 done）'
                        if dep else ''), instance=AUTO)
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
        """R2388 (the user, R2321: "改完代码就关，验收拿出来"): a claimed card whose wait has only recheck gates
        (merges:/count:) left pending is delivered: close it as done with its wait note as the result, and keep
        the gates as `recheck` on the done item, which fire_rechecks watches. Not for a wait that also names
        children/after/user (Board.wait refuses that mix; old records keep the old path), nor a card with live
        sub-items (done is refused then, it stays parked). -> True when closed."""
        w = it.get('waiting')
        if not (w and it['state'] == 'claimed' and w.get('pending')):
            return False
        if any(_holds_card(x) for x in w['on']) or not all(p.startswith(RECHECK_GATES) for p in w['pending']):
            return False
        gates = list(w['pending'])
        rec = {'on': gates, 't': w['t'], 'deadline_s': w.get('deadline_s'), 'count_pattern': w.get('count_pattern'),
               'instance': w.get('instance')}      # R2577: merges: counts from that instance's own merge
        dl = f'或 {_dur_text(w["deadline_s"])} 到期' if w.get('deadline_s') else ''
        if recheck_set(item_rounds(it)[-1]):      # R9109-3: the wait's recheck field
            tail = f'（卡已关闭。复查 {", ".join(gates)} 由 daemon 接着数，控制台 Monitors 可见；够数{dl}时自动开一张新卡给新 worker 下结论。）'
        else:                                      # R2735: a plain delivery wait, no recheck line: no recheck card
            rec, tail = None, '（卡已关闭：已交付，结果里没有“复查:”行，不设复查。）'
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
        new = None
        step = (it.get('after_merge') or '').strip()
        if step and not (it.get('merge') or {}).get('followup'):
            body = (f'{item_id} 的分支已合进主分支。交卡时写明合并后要做的事：\n{step}\n\n'
                    f'照这件事做完再 done。本卡是 {item_id} 的子卡，结论会自动贴回 {item_id}。\n\n'
                    f'{item_id}（{it.get("title") or ""}）的结果：\n{it.get("result") or ""}')
            new = self.post('request', it.get('by') or it['to'], 'daemon',
                            f'合并后 {item_id}: {step}'[:200], body, refs=[item_id], parent=item_id,
                            modify=it.get('modify') is not False)['id']    # R8894: a value always
        ev = {'op': 'merge', 'id': item_id, 'instance': AUTO, 'state': 'merged', 'followup': new}
        if landed:
            ev['landed'] = landed
        self.append(ev, check)
        return new

    def drop_merge(self, item_id, reason, by, instance, superseded_by=None):
        """R8746 (game-family R1691): a done card whose branch will never land as recorded -- its merge failed and
        another card redid the change (different content, so no patch-id twin the daemon could find), or the
        branch was given up -- stays `awaiting merge` forever otherwise: `cancel` refuses a done card and
        mark_merge is the daemon's. Marks its merge 'dropped' (no longer awaiting; no --after-merge card) and
        notes why, who, and the card that superseded it. -> the merge event."""
        if not (reason or '').strip():
            raise BoardError('ab merge drop needs --reason: why this branch will not be merged')
        sup = (superseded_by or '').strip() or None

        def check(items):
            it = _get(items, item_id)
            st = (it.get('merge') or {}).get('state')
            if not merge_tracked(it) or st not in ('pending', 'failed'):     # R12137: a waiting card's too
                raise Conflict(f'{item_id} is not awaiting a merge'
                               + (f' (its merge is {st})' if st and it['state'] == 'done' else ''))
            if sup and sup not in items:
                raise BoardError(f'--by {sup}: no such item')
        ev = self.append({'op': 'merge', 'id': item_id, 'instance': instance, 'state': 'dropped',
                          'reason': reason.strip(), 'by': by, 'superseded_by': sup}, check)
        who = f'{by}（{instance}）' if instance and instance not in (by, AUTO) else (by or instance or '?')
        self.note(item_id, f'不再等合并（分支 {(self.fold()[item_id]["merge"] or {}).get("branch") or "?"} 不合了）：'
                           f'{reason.strip()}' + (f'；由 {sup} 取代' if sup else '') + f'；操作：{who}。', by, AUTO)
        return ev

    def fire_rechecks(self, now, merges_since, count_since=None, default_deadline_s=None, own_start=None,
                      measure=None):
        """R2388: for each closed card whose recheck (see _close_delivered) has its data in — every gate met,
        counted like resolve_gates from the wait's own time — or has passed its deadline, post one new request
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
        -> [(card id, new item id | None, 'met'|'expired'|'no_event')]."""
        out, facts = [], WaitFacts(merges_since, count_since, default_deadline_s=default_deadline_s,
                                   own_start=own_start)
        items = self.fold()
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
                self.append({'op': 'recheck_fired', 'id': it['id'], 'instance': AUTO, 'why': 'no_line', 'card': None})
                continue
            counts = [g for g in gates if g['kind'] == 'count']
            if unmet and count_since is not None and counts and all(
                    not g['met'] and g['done'] == 0 and not g['error'] and not g['branch'] for g in counts):
                # R12172 (R12085): the counted event never happened once, change live: nothing to judge, so the
                # daemon closes the recheck with a note instead of waking a worker to write "量不出来"
                self.append({'op': 'recheck_fired', 'id': it['id'], 'instance': AUTO, 'why': 'no_event', 'card': None})
                self.note(it['id'], f'复查到期（{_dur_text(dl)}）：{", ".join(g["on"] for g in counts)} 等的事件'
                                    f'一次也没出现，没有可判断的数据，daemon 已直接结项，没有派人。', 'daemon', AUTO)
                out.append((it['id'], None, 'no_event'))
                continue
            earlier, cur, seen = [], it, set()     # R12172 (R12126): recheck cards up this card's parent chain
            while cur and cur['id'] not in seen:
                seen.add(cur['id'])
                if cur['id'] in recheck_cards:
                    earlier.append(cur['id'])
                cur = items.get(cur.get('parent'))
            state =(f'到期（{_dur_text(dl)}）仍未够数：{", ".join(unmet)}，按已有的数下结论' if unmet
                     else f'{", ".join(r["on"])} 已够数')
            again = (f'\n这是第 {len(earlier) + 1} 次复查（前面的复查卡：{"、".join(reversed(earlier))}）。'
                     f'若仍没达到，先在结果里写明：这次没达到是新找到的原因，还是同一个做法又漏了新的例子'
                     f'（补写法、补名单那类）。是新原因才发修复卡；是后者就不再补，改用 ab post --to user '
                     f'--kind request 发问题卡，请用户在三条里选：退回更简单的做法、接受现状、换思路。'
                     if earlier else '')
            m = measure(r, it['id']) if measure else None
            if m and not m.get('figures'):      # e.g. its branch never landed: nothing after the change to count
                how = m['text'] + '量不出来就照实写。\n'
            elif m:
                how = ('改前改后的数 daemon 已按原结果的计数正则、同样长的时间窗，从所有族的看板和运行记录里数好'
                       '（见下），直接拿它对照原结果“复查:”/“recheck:”那一行的预期下结论，不要再手数；只有你认为这个正则'
                       '数错了东西时，才写明错在哪、再另数。\n' + m['text'] + '\n')
            else:
                how = ('daemon 没数出改前改后的数（这条复查是 merges: 门、没有计数正则，或记录读不到）：按下面原结果里“复查:”/“recheck:”那一行，'
                       '从一手记录（所有族的 _board 看板日志和 _runtime/actions.jsonl、git log）数改前和改后各一次，'
                       '两段时间一样长。\n')
            body = (f'{it["id"]} 的改动早已交付，那张卡已关闭；这张卡是它留下的复查：{state}。\n' + how +
                    f'在本卡结果里写明三者之一：达到；没达到（发修复卡，或建议回退那次提交）；'
                    f'量不出来（说明原因）。同期有别的改动落地，前后对比只算初步。'
                    f'本卡是 {it["id"]} 的子卡，结论会自动贴回 {it["id"]}、让它对用户变回未读。{again}\n\n'
                    f'{it["id"]}（{it.get("title") or ""}）的原结果：\n{it.get("result") or ""}')
            # R3464 (user, R3466): the recheck card is a child of the card it checks, so its conclusion is
            # noted back on that card (done -> parent note) and, by R3386, makes it unread for the user again
            ev = self.post('request', it.get('by') or it['to'], 'daemon',
                           f'复查 {it["id"]}: {it.get("title") or ""}'[:200], body, refs=[it['id']],
                           parent=it['id'], modify=it.get('modify') is not False)   # R8894: as the card it checks
            fired = {'op': 'recheck_fired', 'id': it['id'], 'instance': AUTO, 'why': why, 'card': ev['id']}
            if m and m.get('figures'):
                fired['figures'] = m['figures']      # R12171: kept for later stats (R12144-5)
            self.append(fired)
            out.append((it['id'], ev['id'], why))
        return out

    def cancel_recheck(self, item_id, reason, by, instance):
        """R4612 (user, R4678 A): withdraw a closed card's pending recheck by hand, when what it counts can no
        longer move (R2787 counted `op=eta` events; R4440 removed `ab eta`). No worker is woken and no recheck
        card is posted: the recheck is marked fired with why 'cancelled', and the card gets a note saying it was
        withdrawn, why and by whom. -> the cancel event."""
        if not (reason or '').strip():
            raise BoardError('ab recheck cancel needs --reason: why the recheck no longer means anything')

        def check(items):
            it = _get(items, item_id)
            r = it.get('recheck')
            if it['state'] != 'done' or not r:
                raise BoardError(f'{item_id} has no recheck (only a closed card with a 复查/recheck gate has one)')
            if r.get('fired'):
                f = r['fired']
                raise Conflict(f'{item_id}\'s recheck is already over: {f.get("why")}'
                               + (f', see {f["card"]}' if f.get('card') else ''))
        ev = self.append({'op': 'recheck_cancel', 'id': item_id, 'reason': reason.strip(), 'by': by,
                          'instance': instance}, check)
        who = f'{by}（{instance}）' if instance and instance != by else (by or instance or '?')
        self.note(item_id, f'复查已撤（{", ".join(self.fold()[item_id]["recheck"]["on"])}）：{reason.strip()}；'
                           f'撤的人：{who}。不再开复查卡。', by, AUTO)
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
                raise Conflict(f'{item_id} is not a claimed item waiting on user')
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
            par['readers'].append(who)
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
