"""Daemon tick steps (R11632): 7. wakes, 7b. answers nobody is left to take, 7c. kept processes, 7d. eta holds.
A mixin of core.Tick sharing its state; helpers and constants from core_lib, never from core."""
import os

from ..board import (CLAIMABLE, HUMAN, PROMPTS, Conflict, answer_taken, delivered_to, deps_done, event_text, is_discuss,
                     late_user_notes, question_owner, round_questions, round_unanswered)
from ..board_text import AnswerIndex
from ..board_base import host_member, runner_of
from ..control.common import iso
from ..control.planupkeep import PLAN_QUESTION_TYPES
from ..handoff import reserved_items
from ..membertext import inline, mark, posted_by, result_by
from ..prompttext import texts
from . import console, procwatch
from .core_lib import Parts, _looks_like_question, _reply_hint, _span, _user_pending, note_parts
from .registry import TERMINAL, runtime_dir

TEXT = texts(__file__)


class WakeSteps:
    def reserved(self):
        """R3596: open items a hand-off released for the successor this daemon starts (handoff.reserved_items):
        not for a preclaim or a scale start. Cached per fold of the board."""
        c = getattr(self, '_reserved', None)
        if c is None or c[0] is not self.items:
            c = (self.items, reserved_items(self.items, self.reg.instances, self.now))
            self._reserved = c
        return c[1]

    def ready(self, wl):
        resv = self.reserved()
        return [i for i in self.items.values() if i['kind'] in CLAIMABLE and i['to'] == wl and i['state'] == 'open'
                and i['id'] not in resv and runner_of(i) == self.assignee
                and (self.start_side is Ellipsis or host_member(i) == self.start_side)     # R16744
                # R9163: a member's card is their executor's (R14519: assignee = that member), never the owner's
                and deps_done(i, self.items)]

    def asker(self, q, ours):
        """R561: the live instance(s) to hand the user's answer to question `q`: the one that posted it, else the
        one holding a claim on an item the question names (refs, parent, ids in its title/body: R1134, questions
        are often posted without --parent). Empty -> nobody live has the context: a closed question's answer is
        left to orphan_replies (R1134), which posts it as a request instead of waking a busy unrelated instance."""
        if q.get('poster') in ours:
            return {q['poster']}
        # R4031: the cards board.question_owner gives (links, the chain back through an earlier question it refs:
        # R3714, and ids in its text only when it links none: R5644), the same answer the console's option pick and
        # orphan_replies use
        related = question_owner(self.items, q, mentions=True, scan=False)
        # R15722: only the related cards are looked at, not every card on the board
        return {i['instance'] for i in (self.items.get(r) for r in related)
                if i and i['state'] == 'claimed' and i.get('instance') in ours}

    def lost_handovers(self):
        """R5644: an answer wakes() handed to an instance ('instance:<id>' on the question) that ended without acting
        on it -- no own board event after the hand-over (the daemon's release + hand-off note when an account hits
        its usage limit do not count), and its workload never read the question -- is taken back: the hand-over is
        cleared and the registry's orphan_replies mark dropped, so orphan_replies routes the answer again (released
        to the card waiting on it). Before, delivered_to kept pointing at the gone instance: orphan_replies skipped
        it as delivered and user_waits waited for a read that never came (game-family R239 -> bfa16f63, R237 stuck from
        13:15 to 13:47). Only hand-overs within the board's event window (older ones: compacted, nothing to tell)."""
        if self.dry or not self.events:
            return
        alive = {r['id'] for r in self.reg.active()} | {i for s in self.live.values() for i in s} \
            | self.member_live()
        oldest = min(e['t'] for e in self.events)
        handled = self.reg.data.setdefault('orphan_replies', {})
        acts, n = None, 0
        for q in list(self.items.values()):
            d = q.get('delivered_to') or {}
            to = d.get('to') or ''
            if not to.startswith('instance:') or q['state'] not in ('done', 'cancelled') or (d.get('t') or 0) < oldest:
                continue
            iid, wl = to.split(':', 1)[1], q.get('from')
            if iid in alive or not wl or answer_taken(self.items, q, wl):
                continue
            if acts is None:   # instance -> time of its last own board event
                acts = {}
                for e in self.events:
                    if e.get('instance') and e['op'] != 'release' \
                            and not (e['op'] == 'post' and e.get('type') == 'handoff'):
                        acts[e['instance']] = max(acts.get(e['instance'], 0), e['t'])
            if acts.get(iid, 0) >= d.get('t', 0):
                continue   # it did something after taking the answer: it had it
            if self.board.hand_over(q['id'], None, to):
                handled.pop(q['id'], None)
                n += 1
                self.log('handover_lost', id=q['id'], instance=iid,
                         reason='its instance ended without acting on the answer; routed again')
        if n:
            self.refresh_board()   # orphan_replies, later this tick, must see the hand-over gone

    def member_live(self):
        """R14595: members' instances (m.<member>.*) alive on their machines (memberwork.live_instances: their
        executor's heartbeat touched them within a member lease). Their executor wakes them with an answer
        (/api/member/deliver), so this daemon counts them live as it counts its own registry's."""
        from ..memberwork import live_instances
        try:
            return live_instances(self.board.alive(), self.now)
        except OSError:
            return set()

    def wakes(self):
        """A reply / user note for an idle instance that holds the card it is about (R561, R532). R5216: there is
        no wake for new ready work any more (wake.work, and the four wake.* switches, are gone): a ready item is
        taken by a fresh instance reconcile's backlog scale starts (one task per instance), or by a running instance
        whose inbox hook shows it."""
        by_wl = {}
        for rec in self.reg.active():
            if rec['state'] == 'active' and rec['kind'] == 'long':
                by_wl.setdefault(rec['workload'], []).append(rec)
        for wl, recs in sorted(by_wl.items()):
            wrec = self.reg.wl(wl)
            ours = {r['id'] for r in recs}
            lines, holders, replied = [], set(), set()
            qline = {}   # R3056: line index -> the question whose answer it hands over
            for e in self.events:
                if e['seq'] <= wrec['seq']:
                    continue
                it = self.items.get(e.get('id'))
                if not it:
                    continue
                if e['op'] in ('done', 'cancel') and it.get('from') == wl \
                        and (it.get('wait') or it.get('to') in HUMAN) \
                        and e.get('instance') not in ours \
                        and it['id'] not in (self.reg.data.get('orphan_replies') or {}) \
                        and not (it.get('to') in HUMAN and answer_taken(self.items, it, wl)) \
                        and wl not in (it.get('readers') or []):
                    # R646: not one orphan_replies already handed on / marked read
                    # R561: a question to the user wakes its asker whether or not it was posted with --wait
                    takers = self.asker(it, ours)
                    if not takers:
                        continue   # R1134: its asker stopped -> orphan_replies posts it, no random idle instance
                    got = delivered_to(it)
                    if got and got not in {f'instance:{t}' for t in takers}:
                        continue   # R3056: the answer is already handed to someone else (an item resumed on it)
                    verb = 'done' if e['op'] == 'done' else 'cancelled'
                    ans = (event_text(e) if e["op"] == "done" else None) or e.get("reason") or ""
                    hint = _reply_hint(it, ans, e['op'] == 'done', self.items)[1]
                    hint = ' -- ' + hint if hint else ''
                    qline[len(lines)] = it['id']
                    ans = mark(ans, result_by(it), self.board.member or next(   # R16637: answered by a member
                        (r.get('host_run') for r in recs if r['id'] in takers), None))
                    lines.append(TEXT('wake.reply', id=it["id"], title=it["title"], verb=verb, ans=ans).rstrip(': ') + hint)
                    holders |= takers
                    replied.add(it['id'])
                elif e['op'] == 'note' and it.get('from') == wl \
                        and it.get('to') in HUMAN and e.get('by') in HUMAN and it['state'] in ('open', 'claimed'):
                    # R561: the user answered a question to the user with a note instead of closing it
                    txt = " ".join((e.get("text") or "").split())
                    hint = TEXT('wake.question-hint') if _looks_like_question(txt) else ''
                    lines.append(TEXT('wake.note-on-question', seq=e["seq"], id=it["id"], title=it["title"],
                                      text=txt[:300]) + hint)
                    holders |= self.asker(it, ours)
                elif e['op'] == 'note' and it.get('by') == wl \
                        and any(n.get('seq') == e['seq'] for n in late_user_notes(it)):
                    # R532: the user added a note to an item an instance of ours already claimed
                    lines.append(TEXT('wake.note-on-held', seq=e["seq"], id=it["id"], title=it["title"],
                                      text=" ".join((e.get("text") or "").split())[:300]))
                    if it.get('instance'):
                        holders.add(it['instance'])
            if not lines:
                continue
            if not holders & ours:
                # R13880: no live instance holds the cards these lines are about; they are not handed to some other
                # idle instance of the workload (that fallback is gone): the card's next instance reads the notes
                wrec['seq'] = self.board_seq()
                continue
            idle = [r for r in recs if not r['turn'].get('running') and not r.get('merging')]
            if not idle or self.slots() <= 0:
                continue   # delivered when one is idle / a turn slot frees up (its hooks may show it sooner)
            key = f'wake:{wl}'
            if self.over_budget() and not self.approved(key):
                self.hold(key, f'spend_over_budget: ${self.spent_today():.2f} spent today; {len(lines)} wake(s) '
                          'waiting', f'wake `{wl}`: ' + '; '.join(lines)[:200], wl)
                continue
            if self.approved(key):
                self.consume(key)
            mine = [r for r in idle if r['id'] in holders]
            if not mine:
                continue   # the holder is in a turn: it gets the note when that ends (its inbox hook may show it sooner)
            rec = self.idlest(mine)
            # R3056: hand each reply's answer to `rec` on the question itself before sending it; a line whose
            # answer another taker got first (a resumed item, a forward item) is dropped
            lost = set()
            for k, qid in qline.items():
                if not self.board.hand_over(qid, f'instance:{rec["id"]}', 'wake'):
                    lost.add(k)
                    replied.discard(qid)
            if lost:
                lines = [ln for k, ln in enumerate(lines) if k not in lost]
                if not lines:
                    continue
            if not self.deliver(rec, lines):
                for qid in replied:   # not delivered: let the next tick (or orphan_replies) hand it over again
                    self.board.hand_over(qid, None, f'instance:{rec["id"]}')
                continue
            wrec['seq'] = self.board_seq()
            # R1134: delivered to its asker -> orphan_replies must not post it again once that one stops
            handled = self.reg.data.setdefault('orphan_replies', {})
            for qid in replied:
                handled.setdefault(qid, f'woke {rec["id"]}')

    # ------------------------------------------------------------ 7b. answers nobody is left to take (R646)
    def orphan_replies(self):
        """R646: with one task per instance the instance that asked the user usually stopped long before the answer
        came; wakes() reaches live instances only, so the answer was never acted on and the user's task sat in
        Working (ui.views.awaiting_followup). For a question to the user, answered (done / cancelled) since this
        mechanism first ran, not read by its asking workload, and no live instance of that workload can take it (none
        is its poster or holds an item it names: asker(); other live instances do not count, R1134):
        R3865 (the user, R3855 A): the answer goes back to the asker's own card, never to a daemon forward item:
          - a claimed card of the workload whose wait names the question (`user` + named, after:/child:<q>,
            children with q its child) -> released to open with the answer (once nothing else holds it);
          - a card of the workload it names that is open / claimed without a wait -> the answer noted on it;
          - restart questions, and plain acknowledgements of finished work -> marked read;
          - a done card of the workload it names (parent, refs, then others) -> reopened with the answer
            (Board.reopen; an answer sent with Allow changes also authorizes it, as actions.answer would have);
          - no card of the workload at all (a plan-wide question, or one naming nothing / only others' cards)
            -> a task card of its own, from the user, poster `daemon`.
        Each question is handled once (registry `orphan_replies`)."""
        if self.dry:
            return
        parts = Parts(getattr(self, 'board', None))      # R16336: where its seconds go (note_parts), as gate_waits does
        try:
            self._orphan_replies(parts)
        finally:
            note_parts(self, 'orphan_replies', parts)

    def _orphan_replies(self, parts):
        # the judgements every question goes through, timed; what they do not cover is the board writes
        taken, asker = parts.wrap('answer_taken', answer_taken), parts.wrap('asker', self.asker)
        acted_on, owner = parts.wrap('acted_on', self.acted_on), parts.wrap('question_owner', question_owner)
        handled = self.reg.data.setdefault('orphan_replies', {})
        since =self.reg.data.setdefault('orphan_since', self.now)
        # R1134: per workload, its live long instances; a question is skipped only while one of them can take the
        # answer (its poster, or the holder of an item it names: asker()), not whenever the workload has any
        live = {}
        for r in self.reg.active():
            if r['kind'] == 'long' and r['state'] == 'active':
                live.setdefault(r['workload'], set()).add(r['id'])
        with parts.part('member_live'):
            mlive = self.member_live()     # R14595: a member's live instance takes its own question's answer
        humans = set(self.view.get('human') or ()) | set(HUMAN)
        ended = {}   # item id -> time of its last done / cancel
        for e in self.events:
            if e['op'] in ('done', 'cancel') and e.get('id'):
                ended[e['id']] = max(ended.get(e['id'], 0), e['t'])
        index = AnswerIndex(self.items)     # R15722: acted_on's board scans, once for all questions of this tick
        for q in sorted(self.items.values(), key=lambda i: i['seq']):
            wl = q.get('from')
            if (q['kind'] not in CLAIMABLE or q.get('to') not in humans or q['state'] not in ('done', 'cancelled')
                    or q['id'] in handled or not wl or wl in humans or wl == 'daemon' or wl not in self.wls):
                continue
            answered = ended.get(q['id'], q.get('closed_t') or q['t'])    # compacted: no events left (R1024)
            # R15722: the cheap tests first (an answer before this mechanism ran is never looked at)
            if (answered < since or taken(self.items, q, wl)
                    or asker(q, live.get(wl, set()) | mlive) or acted_on(q, wl, answered, ended, index)):
                continue
            if delivered_to(q):
                # R3056: another route already handed this answer on (an item resumed on it by settle(), an item
                # queued after it, a woken instance): a forward item would make a second instance take it
                handled[q['id']] = 'delivered ' + delivered_to(q)
                self.log('orphan_reply', workload=wl, id=q['id'], reason=f'already handed to {delivered_to(q)}')
                continue
            plan_q = q.get('type') in PLAN_QUESTION_TYPES   # R108: its body ids are examples, not what it asks about
            # R4031: whose question it is comes from board.question_owner (shared with the console's _askers and
            # hand_after_items): a plan question only by its links; else also ids in its text, the chain back
            # through an earlier question it refs (R3714), and the cards whose wait is on it ('wait')
            own = owner(self.items, q, humans, mentions=not plan_q)
            keep = ('parent', 'ref', 'after') if plan_q else ('parent', 'ref', 'after', 'mention', 'chain')
            related = [self.items[r] for r in sorted(i for i, why in own.items() if set(why) & set(keep))
                       if r in self.items]
            pending = [r for r in related if r['state'] == 'open' or (r['state'] == 'claimed' and (
                not r.get('waiting') or any(str(p).split(' ', 1)[0].split(':', 1)[0] == 'user'   # R886: user:<id>
                                            for p in (r['waiting'].get('pending') or []))))]
            restart = q.get('type') in (console.TYPE, 'restart-daemon')
            ans_text = (q.get('result') or '').strip() if q['state'] == 'done' else ''
            verb = 'answered' if q['state'] == 'done' else 'cancelled'
            ans = (q.get('result') or q.get('reason') or '').strip()
            kind, hint = _reply_hint(q, ans, q['state'] == 'done', self.items)
            plain, by = ans, result_by(q)
            # R16744: back to a member's card run here: their own words are no one else's to its instance; the note
            # carries their name instead (`said`), so every other reader gets it marked
            host = next((host_member(r) for r in related if host_member(r)), None)
            viewer = self.board.member or host
            said = {'member': host} if host else {}
            ans = mark(ans, by, viewer)        # R16637: a member's answer or question says it is theirs
            qtitle = inline(q['title'], posted_by(q), viewer)
            note = TEXT('answer.note', verb=verb, id=q["id"], title=qtitle, which=TEXT('answer.waited-on'),
                        ans=ans or TEXT('answer.none'), hint=hint)
            if not plan_q and not restart:
                # R3865 (the user, R3855 A): the answer always goes back to the card that asked; no forward item.
                # 1) a claimed card of this workload whose wait names the question: `user` (and the card is named),
                # after:/child:<q>, or children with q its child (R3840: R3773 waited after:R3775 and the forward
                # item R3780 took the answer). Released with the answer once nothing but the answer holds it;
                # while something else is still pending (an open child, a restart) it stays parked and this
                # question is looked at again next tick (not recorded as handled).
                names = {r['id'] for r in related}
                waiting = sorted((self.items[i] for i, why in own.items()
                                  if 'wait' in why and i in self.items and self.items[i].get('to') == wl),
                                 key=lambda r: r['seq'])
                if waiting:
                    ready = [r for r in waiting
                             if all(_user_pending(p) for p in (r['waiting'].get('pending') or []))]
                    if not ready:
                        continue
                    # R4799 (R4770 D): a `user` wait is released once every question the card asked this round is
                    # answered, not on the first answer: one instance then takes all the answers (one change, one
                    # merge), like an after:<q1>,<q2> gate. Not recorded as handled: looked at again next tick.
                    if round_unanswered(self.items, ready[0], humans):
                        continue
                    also = [x for x in round_questions(self.items, ready[0], humans, mentions=True)
                            if x['id'] != q['id'] and x['state'] in ('done', 'cancelled')
                            and not answer_taken(self.items, x, wl) and x['id'] not in handled]
                    try:   # R3056: the first one holds the answer (checked under the board lock)
                        self.board.release_user_wait(ready[0]['id'], answers=[q['id']] + [x['id'] for x in also])
                    except Conflict as e:
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                        continue
                    for k, r in enumerate(ready):
                        if k:   # another card the question names: it resumes too, but the hand-over is ready[0]'s
                            try:
                                self.board.release_user_wait(r['id'])
                            except Conflict:
                                continue
                        self.board.note(r['id'], note, by='daemon', instance='daemon', **said)
                    for x in also:   # R4799: the round's other answers ride on the same release
                        xa = mark((x.get('result') or x.get('reason') or '').strip(), result_by(x), viewer)
                        self.board.note(ready[0]['id'], TEXT(
                            'answer.also', answered=x["state"] == "done", id=x["id"],
                            title=inline(x["title"], posted_by(x), viewer), ans=xa or TEXT('answer.none')),
                            by='daemon', instance='daemon', **said)
                        handled[x['id']] = 'resumed ' + ready[0]['id']
                    handled[q['id']] = 'resumed ' + ' '.join(r['id'] for r in ready)
                    self.log('orphan_reply', workload=wl, id=q['id'],
                             reason='released ' + ', '.join(r['id'] for r in ready) +
                                    ' back to open with the answer')     # not-prompt: the log
                    continue
                # 2) a card of this workload it names that is still to be done (open, or claimed without a wait,
                # its holder gone: the lease returns it): the answer is noted on it and handed to it
                live = [r for r in related if r.get('to') == wl and (
                    r['state'] == 'open' or (r['state'] == 'claimed' and not r.get('waiting')))]
                if live:
                    if not self.board.hand_over(q['id'], live[0]['id'], 'orphan'):
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason='already handed on')
                        continue
                    self.board.note(live[0]['id'], note, by='daemon', instance='daemon', **said)
                    handled[q['id']] = 'noted ' + live[0]['id']
                    self.log('orphan_reply', workload=wl, id=q['id'], reason=f'answer noted on {live[0]["id"]}')
                    continue
            # R726: a finished item does not make the answer moot when the user picked one of the question's
            # options (the asker often closes its item and asks about the next step: R713 asked A/B/C after R710
            # was done) or replied with a counter-question: both still need a reply/work, so they are handed on
            # like any other; only a plain acknowledgement of a question about finished work is marked read
            needs_reply = bool(ans_text) and (bool(q.get('options')) or _looks_like_question(ans_text))
            if restart or (related and not pending and not needs_reply):
                self.board.read(q['id'], wl)
                handled[q['id']] = 'read'
                why = ('a restart the daemon acts on' if restart else     # not-prompt: the log
                       'what it asked about is ' +     # not-prompt: the log
                       ', '.join(f'{r["id"]} {r["state"]}' for r in related))
                self.log('orphan_reply', workload=wl, id=q['id'], reason=f'marked read: {why}')
                continue
            if not plan_q:
                # 3) R3865: the asker closed its card as done before the answer came: reopen that card (the one the
                # question hangs on: its parent, then its refs, then other ids it names) with the answer, so the
                # thread stays on the card the user reads instead of moving to a daemon card
                order = [q.get('parent')] + list(q.get('refs') or []) + [r['id'] for r in related]
                done = [self.items[i] for i in dict.fromkeys(x for x in order if x)
                        if i in self.items and self.items[i]['state'] == 'done' and self.items[i].get('to') == wl
                        and self.items[i]['id'] in names and self.items[i]['kind'] in CLAIMABLE]
                if done:
                    card = done[0]
                    try:
                        self.board.reopen(card['id'], answers=[q['id']])
                    except Conflict as e:
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                        continue
                    self.board.note(card['id'], note.replace(TEXT('answer.waited-on'), TEXT('answer.after-close')),
                                    by='daemon', instance='daemon', **said)
                    # R7096 A: an answer sent with Allow changes authorizes the card it was asked for; actions.answer
                    # cannot grant a card that was done at the time, so the daemon applies it once the card is live
                    # (R7652: Board.grant passes a Discuss only card by)
                    if q['state'] == 'done' and q.get('allow') and card.get('modify') in (False, PROMPTS):
                        self.board.grant(card['id'], 'daemon', via=q['id'])
                    handled[q['id']] = 'reopened ' + card['id']
                    self.log('orphan_reply', workload=wl, id=q['id'], reason=f'reopened {card["id"]} with the answer')
                    continue
            # 4) R108 / R3865: the question hangs on no card of this workload (a plan-wide question, or one naming
            # nothing): the answer becomes a task card of its own (from the user, poster `daemon`), so the user
            # sees the worker's reply in its result
            body = TEXT('answer.card', verb=verb, id=q["id"], title=qtitle, ans=ans or TEXT('answer.none'), plan=plan_q,
                        hint=hint)
            # R7652: an answer to a Discuss only card's question goes on as Discuss only (and so authorizes nothing)
            discuss = is_discuss(q) or self.discuss_of(related)
            try:
                ev = self.board.post(
                    'request', wl, HUMAN[0], TEXT('answer.card.title', id=q["id"],
                                                  ans=inline(plain, by, viewer) or TEXT('answer.card.empty'))[:200], body,
                    refs=[q['id']], instance='daemon', hands_over=q['id'], discuss=discuss,
                    assignee=posted_by(q) if q.get('asks') else None,     # R16744: asked for a member's card
                    # R3556/R7096 A: an answer with Allow changes authorizes; else as the cards it names
                    # (R8894: none named or none says: False, as R7096 A has it: no tick, no authorization)
                    modify=True if (q['state'] == 'done' and q.get('allow'))
                    else self.modify_of(related) is True)
            except Conflict as e:   # R3056: another route handed the answer on since this tick's fold
                handled[q['id']] = 'delivered'
                self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                continue
            handled[q['id']] = ev['id']
            self.log('orphan_reply', workload=wl, id=q['id'], reason=f'posted card {ev["id"]} to {wl}')

    def holder_busy(self, ids):
        """R11199: does an instance of ours hold one of cards `ids` and is it in a turn right now? Then a met
        proc: gate waits a tick, so the card is not put back to open under a worker still on it (R8286)."""
        for iid in ids:
            it = (self.items.get(iid) or self.board.fold().get(iid)) or {}
            rec = self.reg.instances.get((it.get('waiting') or {}).get('instance') or it.get('instance') or '')
            if rec and rec.get('state') not in TERMINAL and (rec.get('turn') or {}).get('running'):
                return True
        return False

    def kept_procs(self):
        """R1688: a process registered with `ab proc add --keep` (a guard, a monitor) that is gone becomes one
        card: a request to its `on_exit` (a workload, or the user; default the workload that registered it)
        with its label, command, how long it ran and the last lines of its `log`; then its entry is forgotten,
        so it is reported once. The daemon is not its parent: it only sees that the pid is gone (or reused),
        never an exit code. An unreadable process table falls back to a per-pid check (ProcTable.alive).
        R1709: `on_exit` 'restart' runs its `cmd` again (detached, in its recorded `cwd`, output appended to its
        `log`) and registers the new pid under the same workload/instance with the same fields -- one action-log
        line, no card -- at most RESTART_MAX times per RESTART_WINDOW; past that, or when it cannot start, the
        card goes to the registering workload saying so.
        R11199 (R11172): a card waiting on `proc:<pid>` (set by `ab proc add --keep` for the card its instance
        holds, or by `ab wait --on proc:<pid>`) is the same wait as any other: the gate is met here, the card goes
        back to open with the run time and log tail as a note, and no separate card is posted (R630: the old
        card nobody could close). Only a process no card waits on keeps the old card above."""
        if self.dry:
            return
        from ..procs import (RESTART, RESTART_MAX, RESTART_WINDOW, ProcTable, add_proc, log_tail, read_all_procs,
                             remove_proc, spawn_detached)
        alldocs = read_all_procs(self.family_dir)
        docs = [(d, e) for d in alldocs for e in d['procs'] if e.get('keep')]
        gates = self.board.proc_gates()
        self.reg.data['kept_procs_t'] = self.now
        if not docs and not gates:
            self.reg.data.pop('kept_unwatched', None)
            return
        try:
            self.kept_scan(docs, gates, alldocs)
        finally:
            self.kept_watch()

    def kept_watch(self):
        """R14987 (R14491): kept_procs no longer waits for the hourly sweep: in the run loop each kept process and
        each proc: wait's pid left after the scan gets an exit waiter (procwatch, as the instance processes), which
        advances the turn token when it ends -- a turn event runs kept_procs. A pid this machine can not wait on
        sets registry kept_unwatched, so clocks.due_moments looks again after KEPT_POLL."""
        if not self.gated:
            return
        from ..procs import read_all_procs
        from ..resident import TURN_POKE_FILE, write_turn_poke
        pids = [(e.get('pid'), e.get('ctime')) for d in read_all_procs(self.family_dir) for e in d['procs']
                if e.get('keep')] + [(p, None) for p in self.board.proc_gates()]
        tp = os.path.join(runtime_dir(self.family_dir), TURN_POKE_FILE)
        procwatch.watch(pids, lambda: write_turn_poke(tp))
        if procwatch.unwatchable(pids):
            self.reg.data['kept_unwatched'] = True
        else:
            self.reg.data.pop('kept_unwatched', None)

    def kept_scan(self, docs, gates, alldocs):
        """kept_procs' look at the gone ones (its doc)."""
        from ..procs import (RESTART, RESTART_MAX, RESTART_WINDOW, ProcTable, add_proc, log_tail, remove_proc,
                             spawn_detached)
        table = ProcTable.read()
        extra = getattr(self.rt, 'extra_processes', None)
        if extra is not None:
            try:
                table.merge(extra())
            except Exception:
                pass
        humans = set(self.view.get('human') or ()) | set(HUMAN)
        registered = {e.get('pid') for d in alldocs for e in d['procs']}
        for pid in sorted(set(gates) - registered):   # a gate on a pid nobody registered: met once the pid is gone
            if table.alive(pid, None, None) is False and not self.holder_busy(gates[pid]):
                met = self.board.resolve_proc(pid, TEXT('proc.gone-unregistered', pid=pid, now=iso(self.now)))
                self.log('proc_gate_met', pid=pid, id=','.join(met), reason=f'pid {pid} gone (not registered)')
        for d, e in docs:
            if table.alive(e.get('pid'), e.get('ctime'), e.get('exe')) is not False:
                continue
            wl, inst = d['workload'], d['instance']
            label = e.get('label') or e.get('exe') or f'pid {e["pid"]}'
            started = e.get('ctime') or e.get('t')
            ran = _span(self.now - started) if started else TEXT('proc.unknown')
            waiters = gates.get(e['pid']) or []
            if waiters:
                if self.holder_busy(waiters):   # R8286: not back to open under an instance still in its turn
                    continue
                tail = log_tail(e.get('log'))
                met = self.board.resolve_proc(e['pid'], (
                    TEXT('proc.ended', label=label, pid=e["pid"], ran=ran, since=iso(started) if started else "?",
                         now=iso(self.now))
                    + (TEXT('proc.ended.cmd', cmd=e["cmd"]) if e.get('cmd') else '')
                    + (TEXT('proc.ended.tail', log=e["log"], tail=tail) if tail else
                       TEXT('proc.ended.no-tail', log=e["log"]) if e.get('log') else '')))
                remove_proc(self.family_dir, wl, inst, e['pid'])
                self.kept_released(inst)     # R18386-2: its held worktree goes now
                self.log('kept_proc_gone', workload=wl, instance=inst, pid=e['pid'], id=','.join(met),
                         reason=f'{label}: proc:{e["pid"]} met, {", ".join(met)} back to open')     # not-prompt: the log
                continue
            # no card waits on it (any more: its card was closed first): the card to its workload, as before
            note = ''
            if e.get('on_exit') == RESTART:
                recent = [t for t in e.get('restarts') or () if self.now - t < RESTART_WINDOW]
                why = None
                if not e.get('cmd'):
                    why = TEXT('proc.restart.no-cmd')
                elif len(recent) >= RESTART_MAX:
                    why = TEXT('proc.restart.too-often', n=len(recent), window=_span(RESTART_WINDOW))
                else:
                    try:
                        pid = spawn_detached(e['cmd'], e.get('cwd'), e.get('log'))
                    except (OSError, ValueError) as x:
                        why = TEXT('proc.restart.failed', cmd=e["cmd"], error=x)
                    else:
                        remove_proc(self.family_dir, wl, inst, e['pid'])
                        add_proc(self.family_dir, wl, inst, pid, e.get('label'), e['cmd'], now=self.now, keep=True,
                                 on_exit=RESTART, log=e.get('log'), cwd=e.get('cwd'), restarts=recent + [self.now])
                        self.log('kept_proc_restart', workload=wl, instance=inst, pid=pid,
                                 reason=f'{label}: pid {e["pid"]} gone, restarted as {pid} '
                                        f'({len(recent) + 1}/{RESTART_MAX} this hour)')     # not-prompt: the log
                        continue
                note = TEXT('proc.not-restarted', why=why)
            to = wl if e.get('on_exit') == RESTART else (e.get('on_exit') or wl)
            started = e.get('ctime') or e.get('t')
            ran = _span(self.now - started) if started else TEXT('proc.unknown')
            tail = log_tail(e.get('log'))
            log = (TEXT('proc.card.tail', log=e["log"], tail=tail) if tail
                   else TEXT('proc.card.no-tail', log=e["log"]) if e.get('log') else
                   TEXT('proc.card.no-log'))
            todo = TEXT('proc.card.todo', user=to in humans)
            ev = self.board.post(
                'request', to, 'daemon', TEXT('proc.card.title', label=label)[:200],
                TEXT('proc.card', label=label, pid=e["pid"], wl=wl, inst=inst, ran=ran,
                     since=iso(started) if started else "?", now=iso(self.now))
                + (TEXT('proc.card.cmd', cmd=e["cmd"]) if e.get('cmd') else '') + note + log + f'\n\n{todo}',
                assignee=(self.reg.instances.get(inst) or {}).get('host_run'),      # R16744
                modify=True)    # R8894: find why it stopped and fix it, as before (no value = allowed)
            remove_proc(self.family_dir, wl, inst, e['pid'])
            self.kept_released(inst)
            self.log('kept_proc_gone', workload=wl, instance=inst, pid=e['pid'], id=ev['id'],
                     reason=f'{label}: posted {ev["id"]} to {to}')

    def last_activity(self, inst):
        """R329: newest sign of life of one of its instances, like ui.views.last_activity: its board events, its
        alive/ touch (any `ab` call), its turn start / end, the runtime's newest turn output."""
        from ..board import _safe
        if not hasattr(self, '_acts'):
            acts = {}
            for e in self.events:
                i = e.get('instance')
                if i:
                    acts[i] = max(acts.get(i, 0), e.get('t') or 0)
            try:
                for name, t in self.board.alive().items():
                    acts[('alive', name)] = t
            except OSError:
                pass
            self._acts = acts
        rec = self.reg.instances.get(inst) or {}
        turn = rec.get('turn') or {}
        ts = [self._acts.get(inst), self._acts.get(('alive', _safe(inst))), turn.get('started_t'), turn.get('ended_t')]
        if rec.get('handle'):
            try:
                ts.append(self.rt.last_output_t(rec['handle']))
            except Exception:
                pass
        ts = [t for t in ts if t]
        return max(ts) if ts else None

    def eta_holds(self):
        """R7217: a claimed item whose instance is held by a plan usage limit is not graded (no time counts);
        registry eta_held[item] = {claim_t, t} keeps the last held moment, and eta.start_t counts from there once it
        runs again (daemon and console). R11095-6: this is all the daemon does about slow / stuck items; there is no
        check card or "stop it?" question any more, stuck is only red in the console with Attach / Stop."""
        if self.dry:
            return
        from ..eta import held
        holds = self.reg.data.setdefault('eta_held', {})
        claimed = {i['id']: i for i in self.items.values() if i['state'] == 'claimed'}
        for iid in [k for k, h in holds.items() if (claimed.get(k) or {}).get('claim_t') != (h or {}).get('claim_t')]:
            holds.pop(iid)
        for it in claimed.values():
            rec = self.reg.instances.get(it.get('instance'))
            if rec is not None and held(rec, self.reg.data, self.now):
                holds[it['id']] = {'claim_t': it.get('claim_t'), 't': self.now}

    def acted_on(self, q, wl, answered, ended, index=None):
        """The asking workload already acted on the answer: posted an item naming the question after it, or
        finished one whose result names it (same test as ui.views.awaiting_followup); or R2132: posted, before the
        answer, an item that runs `after` the question (still live): that item takes the answer once the question
        closes, so a forward item would make two instances answer it (R2108 re-asked as R2116, R2115 as R2121).
        I4962: never while a card of the workload still waits on this very answer ('user:<q> (answered, not acted
        on)' in its pending): a sibling child's result that only names the question (game-family R58 "R60 is for the
        parent") made it look handled and the parent R46 hung for good.
        R5289/R8252: the test itself is board_text.answer_taken, shared with the console and the board's gates;
        `wl` is q's asker. `index`: the tick's AnswerIndex over self.items (R15722)."""
        return answer_taken(self.items, q, wl, answered=answered, ended=ended, index=index)
