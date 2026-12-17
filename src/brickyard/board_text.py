"""Item text helpers: links, follow-ups, checks on answers (recheck, knowledge, sources, notes); split out of
board.py (R3063), which re-exports every name."""
import os
import re

from .board_base import BROADCAST, HUMAN, ITEM_ID_RE, RECHECK_LINE_RE, RECHECK_NONE_RE
from .prompttext import texts

TEXT = texts(__file__)


def recheck_line(text):
    """R2735 -> the value of `text`'s first 复查:/recheck: line that does not opt out (不设/无/none/no/n/a/empty),
    else ''. Only old results (legacy_fields) are read this way: a round since R9109-1 has its `recheck` field."""
    for line in (text or '').splitlines():
        m = RECHECK_LINE_RE.match(line)
        if m and not RECHECK_NONE_RE.match(m.group(2).strip()):
            return m.group(2).strip()
    return ''


def has_recheck_line(text):
    """R2735: True when `text` has a 复查:/recheck: line that does not opt out."""
    return bool(recheck_line(text))


def recheck_set(f):
    """R9109-3: does the round with fields `f` name a recheck (its `recheck` field, not an opt-out)?"""
    v = ' '.join(str((f or {}).get('recheck') or '').split())
    return bool(v) and not RECHECK_NONE_RE.match(v)


_EXPECTED_RE = re.compile(r'(?:(?<![a-z])expect(?:ed)?(?![a-z])|预期|期望)([^|｜]*)', re.I)


def recheck_no_number(f):
    """R17583 (the user, A; R12144): does the round with fields `f` set a recheck whose expected part holds no digit
    (or that has no expected part)? Such a recheck cannot fail. Whether the number is a sensible one is not judged."""
    return recheck_set(f) and not any(re.search(r'\d', x) for x in _EXPECTED_RE.findall(str(f['recheck'])))


def links(it):
    """The item ids `it` names on purpose: refs, after, parent (not ids its title/body merely mention).
    R2146: a question to the user hangs on the task(s) it refs, not on every task its text names in passing."""
    ids = set(it.get('refs') or []) | set(it.get('after') or [])
    if it.get('parent'):
        ids.add(it['parent'])
    ids.discard(it.get('id'))
    return ids


CHAIN_WHY = ('parent', 'ref', 'chain')        # what a question names on purpose, walked through earlier questions


def direct_why(x):
    """[(id, why)] for what `x` names on purpose, why 'parent' / 'ref' / 'after', parent first (x never in it)."""
    out = [(x['parent'], 'parent')] if x.get('parent') else []
    out += [(r, 'ref') for r in x.get('refs') or []] + [(r, 'after') for r in x.get('after') or []]
    return [(i, w) for i, w in out if i and i != x.get('id')]


def walk_links(items, start, step, limit=64):
    """R5289: the one walk up the links records write on purpose, shared by question_owner (the 'chain' back
    through earlier questions) and host_tasks. Breadth-first from the ids `start`; `step(id, item)` is called once
    per id reached that is on the board and -> the ids to go on to from it ([] = stop there). At most `limit`
    ids are visited (a link loop or a huge tree cannot hang a console request)."""
    seen, todo = set(), list(start)
    while todo and len(seen) < limit:
        r = todo.pop(0)
        a = items.get(r)
        if not r or r in seen or not a:
            continue
        seen.add(r)
        todo.extend(step(r, a) or ())


def is_question(it, human=HUMAN):
    """A worker's (or the daemon's) question to the user: a claimable item addressed to a person, not posted by
    the user (same test as ui Snapshot.is_question)."""
    return it.get('kind') in ('request', 'incident') and it.get('to') in human and it.get('from') != HUMAN[0]


def is_user_task(it):
    """A task the user posted: the cards the console's Tasks column lists (views_tasks.tasks)."""
    return it.get('kind') == 'request' and it.get('from') == HUMAN[0]


def host_tasks(items, x, human=HUMAN, task_ids=None):
    """R5289 (the user, R5281 A): the user tasks a record shown to the user hangs on -- the one answer to "on which
    task card does this show, else the console's Alerts block", for every kind of record: a question, a follow-up question, a
    notice / report, a check card, a recheck card, a sub-card and its result. Before, six places each had their
    own rule and the same miss was patched seven times (R4463, R4183, R4121, R4296, R4975, I4962, R2146/R2524).
    The rule: walk up the links `x` wrote on purpose (parent, refs, after); a user task reached is a host and the
    walk stops there; an earlier question on the way is walked through its own links (R4463: a follow-up that refs
    only the earlier question); any other card through its parent (a sub-card's sub-card); a card the user posted
    that is not a task stops it. Only a record that is not a question, and reaches no task that way, falls back to
    the task ids its title/body names (R2146/R2524: a question never hangs on ids its text cites in passing).
    -> {task id: [why]}, why 'parent' / 'ref' / 'after' (x names it), 'chain' (reached up the links) or 'mention'.
    {} = no host: the console lists it under Alerts (R9064: was the Waiting on you column). x itself a user task -> {}.
    `task_ids`: the user task ids, when the caller has them (else is_user_task over `items`)."""
    if is_user_task(x):
        return {}

    def task(i):
        return i in task_ids if task_ids is not None else is_user_task(items.get(i) or {})
    out = {}
    first = {}
    for i, why in direct_why(x):
        first.setdefault(i, why)

    def step(r, a):
        if task(r):
            out.setdefault(r, [])
            w = first.get(r, 'chain')
            if w not in out[r]:
                out[r].append(w)
            return []
        if a.get('from') in human:
            return []
        if is_question(a, human):
            return [i for i, _ in direct_why(a)]
        return [a['parent']] if a.get('parent') else []
    walk_links(items, [i for i, _ in direct_why(x)], step)
    if not out and not is_question(x, human):
        for r in sorted(_text_ids(x)[0] - {x.get('id')}):   # R15779: the regex once per text (_text_ids)
            if r in items and task(r):
                out[r] = ['mention']
    return out


def delivered_to(q):
    """R3056: who the user's answer to question `q` was handed to ('R123' an item, 'instance:<id>' a live
    instance woken with it), or None."""
    d = (q or {}).get('delivered_to')
    return d.get('to') if d else None


def answer_taken(items, q, wl=None, answered=None, ended=None, named_by=None, result_naming=None, index=None):
    """R8252 (the user, R8216 A): has workload `wl` (default: q's asker) taken the user's answer to question q?
    The one test every place that asks uses -- the board's children/child: gates (board_waits.unread_answer),
    the daemon (orphan_replies via Tick.acted_on, user_waits, wakes, settle's fresh answers) and the console
    (views_tasks.awaiting_followup). Before, each kept its own copy and every fix closed one hole only
    (R2860/R2988, I4962/R5289, R7525/R7559, R8166/R8169).
    The record that counts is `delivered_to` (who the answer was handed to; one taker per answer, R3056):
      - `wl` read q (`ab read`; Board.ack_answers marks it when the item holding the answer is acted on by an
        instance: done / wait / note) -> taken;
      - handed to an item: taken once that item was closed (done / cancelled) after the hand-over (R8166: a card
        queued `after` q took it and closed, nothing marked q read), else not taken -- nothing else is looked at.
    Facts only when `answered` is None (the gates: a guess must never let a parent settle on an answer nobody
    acted on). With `answered` (when q was answered) and `ended` ({item id: time of its last done / cancel}), an
    answer handed to no item (typed reply to a card with no live taker, or to an instance) is also judged by
    what the asker did -- never while any claimed card still waits on this very answer (I4962: 'user:<q>
    (answered, not acted on)' in its pending; a sibling's result naming q does not count) -- taken when the asker
      - posted an item naming q (refs/after/parent or its text) after the answer;
      - queued a live item to run `after` q (R2132: that item takes the answer);
      - finished an item after the answer whose result names q;
      - finished, after the answer, a card q names on purpose (R1014: the answer was used or no longer matters).
    `named_by(id)` / `result_naming(id)`: the console's per-snapshot indexes (R168); default: a scan.
    `index`: an AnswerIndex over `items` (R15722: the daemon's one pass per tick for all its questions)."""
    asker, qid = wl or q.get('from'), q['id']
    if not asker or asker in (q.get('readers') or []):
        return True
    d =q.get('delivered_to') or {}
    holder = items.get(d.get('to'))
    if holder is not None:
        return holder['state'] in ('done', 'cancelled') and (holder.get('closed_t') or 0) >= (d.get('t') or 0)
    if answered is None:
        return False
    ended = ended or {}
    if index is not None:
        if index.user_waited(qid):
            return False
        named_by = named_by or index.named_by
        result_naming = result_naming or index.result_naming
    else:
        tag = f'user:{qid}'
        for it in items.values():
            if it['state'] == 'claimed' and it.get('waiting') and any(
                    str(p).split(' ', 1)[0] == tag for p in it['waiting'].get('pending') or []):
                return False

    def done_after(it):
        return it['state'] == 'done' and ended.get(it['id'], it.get('closed_t') or 0) >= answered
    if named_by is None:
        def named_by(i):
            return [o for o in items.values() if i in (links(o) | set(ITEM_ID_RE.findall(
                (o.get('title') or '') + '\n' + (o.get('body') or ''))))]
    if result_naming is None:
        def result_naming(i):
            return [o for o in items.values() if o['id'] != i and i in ITEM_ID_RE.findall(o.get('result') or '')]
    for it in named_by(qid):
        if it['id'] == qid or it.get('from') != asker:
            continue
        if (it.get('t') or 0) >= answered or (qid in (it.get('after') or []) and it['state'] != 'cancelled'):
            return True
    if any(it.get('by') == asker and done_after(it) for it in result_naming(qid)):
        return True
    return any(it.get('by') == asker and done_after(it) for it in (items.get(t) for t in links(q)) if it)


_TEXT_IDS = {}   # R15722: item id -> (title, body, result, (ids in title/body, ids in result)), kept across passes


def _text_ids(o):
    """The ids item `o`'s title/body and its result name, the regex run again only when that text changed."""
    t, b, r = o.get('title') or '', o.get('body') or '', o.get('result') or ''
    hit = _TEXT_IDS.get(o['id'])
    if hit is not None and hit[0] == t and hit[1] == b and hit[2] == r:
        return hit[3]
    ids = (frozenset(ITEM_ID_RE.findall(t + '\n' + b)), frozenset(ITEM_ID_RE.findall(r)))
    _TEXT_IDS[o['id']] = (t, b, r, ids)
    return ids


class AnswerIndex:
    """R15722: what answer_taken scans the whole board for (the claimed cards waiting on `user:<q>`, the items that
    name q, the items whose result names q), built once per pass over `items` and shared by every question of it.
    The daemon's orphan_replies judged each question with its own scans (a regex over every card's text per
    question: 3.6-9.5 s a tick on a 15k-card board); the answers are the same as answer_taken's default scans."""

    def __init__(self, items):
        self.items = items
        self._named = self._results = self._waits = None

    def named_by(self, i):
        if self._named is None:
            idx = {}
            for o in self.items.values():
                for x in links(o) | _text_ids(o)[0]:
                    idx.setdefault(x, []).append(o)
            self._named = idx
        return self._named.get(i, [])

    def result_naming(self, i):
        if self._results is None:
            idx = {}
            for o in self.items.values():
                for x in _text_ids(o)[1] - {o['id']}:
                    idx.setdefault(x, []).append(o)
            self._results = idx
        return self._results.get(i, [])

    def user_waited(self, qid):
        if self._waits is None:
            s = set()
            for it in self.items.values():
                if it['state'] == 'claimed' and it.get('waiting'):
                    for p in it['waiting'].get('pending') or []:
                        tag = str(p).split(' ', 1)[0]
                        if tag.startswith('user:'):
                            s.add(tag[len('user:'):])
            self._waits = s
        return qid in self._waits


def question_owner(items, q, human=HUMAN, mentions=False, scan=True):
    """R4031: the cards a worker's question to the user was asked for -- the one answer to "whose question is this"
    that every route acting on its answer uses: the console's Allow changes on an answer (ui.actions._askers),
    the daemon's answer reflow (core.asker, core.orphan_replies) and the board's hand_after_items. Each route used to
    have its own copy and the same miss was fixed five times, one route at a time (R2035, R2132, R3056, R3714,
    R3877/R3865).
    -> {item id: [why, ...]} in the order found (q itself never in it); why is one of
      'parent' / 'ref' / 'after'  q names it on purpose (links());
      'mention'  its id is only in q's title/body: with `mentions` (the daemon counts these; an authorization does
                 not -- R2146: a question hangs on what it refs, not on every id its text names), and only when q
                 names no card on purpose (none of parent/ref/after/chain; R5644: a Clarify Q&A that mentioned the
                 task card it split off had its answer handed to that card's instance);
      'chain'    a card (not addressed to a person) reached through an earlier worker question to the user that q
                 refs or has as parent, walked back (R3714: R3687 -> R3679 -> R3676; R3877: a parent counts like a
                 ref);
      'wait'     (scan) a claimed card whose wait is on q: `user` and q names it (any reason above), after:/child:<q>,
                 or `children` with q its child (R3840/R3865);
      'queued'   (scan) an item posted to run `after` q (R2132: it takes the answer).
    Callers keep their own filters (state, workload, modify) and pick the reasons they act on."""
    human, qid = set(human), q['id']
    out = {}

    def add(i, why):
        if i and i != qid and why not in out.setdefault(i, []):
            out[i].append(why)

    def named(x):
        return ([x['parent']] if x.get('parent') else []) + list(x.get('refs') or [])
    add(q.get('parent'), 'parent')
    for r in q.get('refs') or []:
        add(r, 'ref')
    for r in q.get('after') or []:
        add(r, 'after')

    def step(r, a):
        if r == qid:
            return []
        if a.get('to') in human:
            if a.get('kind') == 'request' and a.get('from') not in human:   # an earlier worker question: walk it
                return named(a)
        elif r not in out:
            add(r, 'chain')
        return []
    walk_links(items, named(q), step, limit=10 ** 6)   # R5289: the walk host_tasks uses too
    if mentions and not out:
        # R5644: ids only in the text count only when q names no card on purpose (no parent/ref/after/chain):
        # game-family's Clarify Q&A R239 (parent R237) said "另发任务卡 R248", and its answer was handed to R248's
        # instance, which ended without reading it; R237 sat waiting on an answer the user had already given
        for r in sorted(set(ITEM_ID_RE.findall((q.get('title') or '') + '\n' + (q.get('body') or '')))):
            add(r, 'mention')
    if scan:
        names = set(out)
        for it in sorted(items.values(), key=lambda i: i.get('seq') or 0):
            if it['id'] == qid:
                continue
            w = it.get('waiting') if it.get('state') == 'claimed' else None
            on = (w or {}).get('on') or ()
            if w and (('user' in on and it['id'] in names) or f'after:{qid}' in on or f'child:{qid}' in on
                      or ('children' in on and q.get('parent') == it['id'])):
                add(it['id'], 'wait')
            if qid in (it.get('after') or []):
                add(it['id'], 'queued')
    return out


def round_questions(items, card, human=HUMAN, mentions=False):
    """R4799: the questions to the user asked for `card` (question_owner: parent / ref / chain; with `mentions` also
    its id only in the text, as the daemon's user_waits counts) in its latest claim (`last_claim_t`, kept after the
    claim ends: a release on the answer or a done card still has it), oldest first. [] when never claimed."""
    t0 = card.get('last_claim_t') or card.get('claim_t')
    if not t0:
        return []
    human, cid = set(human), card['id']
    out = []
    for q in sorted(items.values(), key=lambda i: i.get('seq') or 0):
        if (q.get('to') not in human or q.get('kind') not in ('request', 'incident') or q.get('from') in human
                or (q.get('t') or 0) < t0 or q['id'] == cid):
            continue
        why = set(question_owner(items, q, human, mentions=mentions, scan=False).get(cid, ()))
        # R5644: with `mentions` an `after` link counts too (it used to come in as a mention: the text named it)
        if why & (set(CHAIN_WHY) | ({'mention', 'after'} if mentions else set())):
            out.append(q)
    return out


def _title_words(s):
    return re.sub(r'[\W_]+', '', (s or '').lower())


def similar_question(items, new, now, human=HUMAN, window_s=1800, ratio=0.6):
    """R6513 (yhmud R988 / R997: two instances asked the user the same thing for R978 22 s apart): an earlier
    question to the user from a worker, posted in the last `window_s` seconds, asked for a card `new` is asked for
    too (question_owner: parent / ref / chain), whose title reads nearly the same (difflib ratio >= `ratio` on the
    words) and whose answer still stands: open, or answered by a pick. Not one `new` names itself (a re-ask of a
    typed answer refs it, R4803) or one answered by typing (asking that one again with options is what the worker
    should do). `new`: {title, refs, parent, after} of the question about to be posted. -> the item or None."""
    import difflib
    human = set(human)
    mine = {r for r, why in question_owner(items, dict(new, id=''), human, scan=False).items()
            if set(why) & set(CHAIN_WHY)}
    if not mine:
        return None
    named, words = links(new), _title_words(new.get('title'))
    for q in sorted(items.values(), key=lambda i: -(i.get('seq') or 0)):
        if (q.get('to') not in human or q.get('kind') != 'request' or q.get('from') in human
                or (q.get('t') or 0) < now - window_s or q['id'] in named or q.get('state') == 'cancelled'
                or (q.get('state') == 'done' and not q.get('picked'))):
            continue
        theirs = {r for r, why in question_owner(items, q, human, scan=False).items() if set(why) & set(CHAIN_WHY)}
        if theirs & mine and difflib.SequenceMatcher(None, words, _title_words(q.get('title'))).ratio() >= ratio:
            return q
    return None


def round_unanswered(items, card, human=HUMAN):
    """R4799 (R4770 D): questions of the card's round still open (not done / cancelled)."""
    return [q for q in round_questions(items, card, human, mentions=True) if q['state'] not in ('done', 'cancelled')]


def followups(items, it, cands=None):
    """R1987: the sub-items of a user's task: its children (--parent) and the follow-ups its workload posted while
    working on it without --parent (title/body names the task, e.g. 'From R1874'), posted after it, not to a human
    (a question to you hangs on the task as its own box), and not one that waits for it (--after <it>). Direct
    sub-items only, in posting order. `cands`: the items to look through for follow-ups (default: all)."""
    out = [items[c] for c in it.get('children') or [] if c in items]
    if it.get('kind') == 'request' and it.get('from') in HUMAN and it.get('to') not in HUMAN + (BROADCAST,):
        tid = it['id']
        for o in (items.values() if cands is None else cands):
            # R2038: a notice (hand-off, FYI) has no done/cancel lifecycle, so naming the task must not make it a
            # follow-up: old hand-offs left every task they named stuck in Working forever
            if (o['seq'] > it['seq'] and o.get('from') == it['to'] and o['to'] not in HUMAN
                    and o.get('kind') != 'notice' and not o.get('parent') and tid not in (o.get('after') or [])
                    and tid in ITEM_ID_RE.findall((o.get('title') or '') + '\n' + (o.get('body') or ''))):
                out.append(o)
    return sorted(out, key=lambda o: o['seq'])


def subtree(items, it, limit=50):
    """Every sub-item under `it` (followups, recursively), each once, posting order; `it` itself left out."""
    seen, todo, out = {it['id']}, [it], []
    while todo and len(out) < limit:
        for o in followups(items, todo.pop(0)):
            if o['id'] not in seen:
                seen.add(o['id'])
                out.append(o)
                todo.append(o)
    return sorted(out, key=lambda o: o['seq'])


NOTE_REF_RE = re.compile(r'(?:note|备注)\s*#?\s*(\d+)', re.I)


def knowledge_missing(board_root, knowledge):
    """-> where the knowledge goes (findings.md, or the knowledge/ dir) when a done/wait must declare what the
    item taught (R1025, preStop) and `knowledge` (the round's knowledge field, R9109-3: read from the field, not
    from a line of the text) is not an acceptable '<entry>' / 'none', else ''. Only a plan family's board (`<family>/_board`) with a `<family>/findings.md` or `<family>/knowledge/`
    asks for it: elsewhere there is nowhere to put the knowledge.

    findings.md only: any value passes (as before R1351). With knowledge/ (R1351): it passes when it names
    'none', an entry's file slug or title under knowledge/, or a findings.md `###` heading (so results written
    before and after the switch to knowledge/ both pass)."""
    from . import knowledge as kn
    root = os.path.abspath(board_root)
    if os.path.basename(root) != '_board':
        return ''
    family = os.path.dirname(root)
    kd = kn.knowledge_dir(family)
    fp = os.path.join(family, kn.FINDINGS)
    if not kd and not os.path.isfile(fp):
        return ''
    cited = [' '.join(str(knowledge or '').split())] if str(knowledge or '').strip() else []
    if not kd:
        return '' if cited else fp
    known = kn.names(family)
    if any(kn.cites_known(c, known) for c in cited):
        return ''
    return kd


def note_refs(text):
    """-> the note seqs a text answers: 'note 484: …', 'note #484', '备注484'."""
    return {int(x) for x in NOTE_REF_RE.findall(text or '')}


def late_user_notes(it, answer=''):
    """User notes added to a claimed item after it was claimed that nobody has answered yet (R532: a note
    added after the claim was never seen by the instance doing the work). A note counts as answered when
    `answer` (a done/wait --result), the wait's result or a later note by an instance names it: 'note <seq>'."""
    if it.get('state') != 'claimed' or not it.get('claim_t'):
        return []
    refs = note_refs(answer) | note_refs((it.get('waiting') or {}).get('note'))
    for n in it.get('notes') or ():
        if n.get('from') not in HUMAN:
            refs |= note_refs(n.get('text'))
    return [n for n in it.get('notes') or () if n.get('from') in HUMAN and n['t'] >= it['claim_t']
            and n.get('seq') not in refs]


# R2630: a result that sends the reader to a note ("设计思路已在 note 里回答", "see the note") instead of holding the
# answer. The console, a parent's children list and a Quote all show the done/wait result, never the notes.
NOTE_POINTER_RE = re.compile(
    r'(?:在|见|写在|已在|放在|写进|写到)[^\n。；;，,]{0,16}?(?:note|备注|中间记录)'
    r'|\b(?:in|see)\s+(?:the|my|an?\s+earlier|that|this|those)?\s*notes?\b', re.I)
NOTE_POINTER_MIN = 200   # an agent note shorter than this is bookkeeping, not an answer worth pointing to


DELETE_RE = re.compile(r'删|去掉|移除|\b(?:remov|delet)\w*', re.I)
QUOTE_MARK = '\n\nQuoting R'      # where a Quote's block starts under the user's own words (ui/actions.py quote)


# R3109: card types whose title and body code writes from a template (posted as from=user by a console button or
# `ab plan …`, or by the daemon): their words ("delete", "remove mechanism", each skill's stale_if) are not the
# user's. Same strings as plan.REFLECT_TYPE, planupkeep.TRIM_TYPE/BUDGET_TYPE, knowstale.REVIEW_TYPE,
# console.TYPE, selfrestart.TYPE, core.DENIAL_TYPE (not imported: board_text sits below them). R8245: the Wiki
# playbook's types ('wiki-refresh', 'manual:wiki') went with it; MANUAL_PREFIX still covers an old `manual:wiki` card.
# R13568: 'knowledge-condense' went with its cards (they were from reconcile, never a user's words).
TEMPLATE_TYPES = frozenset({'reflect', 'plan-trim', 'plan-budget', 'knowledge-review',
                            'restart-console', 'restart-daemon', 'permission-denials',
                            'manual:reflect'})
MANUAL_PREFIX = 'manual:'   # R4844: every manual skill's card (plan.MANUAL_TYPE) is a template too


def delete_words(it):
    """R3054 -> the sentences of the user's own words on `it` that ask to remove something ([] when it is not the
    user's card, or they ask for none). Own words = the body before a Quote's `Quoting R…` block (the title when
    the body is empty): a quoted result that says "removed" is not the user asking. R3109: a card of a
    TEMPLATE_TYPES type has no own words (its text is generated)."""
    if it.get('from') not in HUMAN or it.get('type') in TEMPLATE_TYPES \
            or str(it.get('type') or '').startswith(MANUAL_PREFIX):
        return []
    own = (it.get('body') or '').split(QUOTE_MARK)[0].strip() or (it.get('title') or '')
    parts = re.split(r'(?<=[。！？!?；;\n])|(?<=\.)\s+', own)
    return [p.strip() for p in parts if p.strip() and DELETE_RE.search(p)]


# R6802 (the user, R6831 A): a result is handed in as fields, not one text. `--result` is what the user reads; the
# records behind it (what was read, what was changed, how to recheck it, what it taught) each have a field of
# their own. Up to R9109-1 the board stored one text, the answer followed by a details block of `<field>: <value>`
# lines; now it stores the fields (RESULT_FIELDS below) and only shows a result whole in this text form; the
# console draws the fields (result_view, R9109-4). The block is split only by legacy_fields (an old round).
DETAIL_OPEN, DETAIL_CLOSE = '[details]', '[/details]'
# R7936 (R7891/R7895): `basis` -- the premises this round's conclusion rests on -- is stored first in the block
# R8584 (R8573-1): `checklist` -- the numbered things to do -- right after it
FIELDS = ('basis', 'checklist', 'sources', 'changes', 'recheck', 'knowledge')   # record fields, in stored order
_DETAIL_BLOCK = re.compile(r'\n*^\[details\][ \t]*\n(.*?)^\[/details\][ \t]*$\n*', re.S | re.M)


def compose_fields(answer, fields, conclusion=''):
    """One result text from its fields: the conclusion line (R6927), the answer, then (when a record field is
    filled) the details block."""
    answer = '\n\n'.join(x for x in ((conclusion or '').strip(), (answer or '').strip()) if x)
    lines = []
    for k in FIELDS:
        v = str(fields.get(k) or '').strip()
        if v:       # recheck / knowledge one line each (an old result's are read back by legacy_fields)
            lines.append(f'{k}: ' + (' '.join(v.split()) if k in ('recheck', 'knowledge') else v))
    if not lines:
        return answer
    return (answer + '\n\n' if answer else '') + DETAIL_OPEN + '\n' + '\n'.join(lines) + '\n' + DETAIL_CLOSE


# R6927 (the user, R6957 A): a result has a one-line conclusion of its own (`ab done/wait --conclusion`). It heads
# the text, and is a field of its own (R9109-1: `fields['conclusion']`, read through item_rounds), so a reader that shows someone else's card -- Thread so far, the child result noted on
# the parent, the console's child and linked-card rows -- shows that line alone and the rest on `ab show` / a click.
# A result without one (older results, a user's answer) is shown whole as before.
CONCLUSION_MAX = 200


def conclusion_problem(text):
    """-> why `text` is not a usable conclusion ('' when it is): it is one line of at most CONCLUSION_MAX chars."""
    t = (text or '').strip()
    if not t:
        return TEXT('conclusion.empty')
    if '\n' in t:
        return TEXT('conclusion.lines')
    if len(t) > CONCLUSION_MAX:
        return TEXT('conclusion.long', size=len(t), most=CONCLUSION_MAX)
    return ''


# R8590 (the user, R8577 item 7, authorized R8581): the console shows the conclusion line right above the answer,
# so an answer that opens by saying it again, or lists the to-do items the checklist field already holds, is
# refused. Two literal tests for the opening, since a restatement seldom keeps the words: the first paragraph shares
# most of its character pairs with the conclusion (either way round), or the answer's first clause is the
# conclusion's short verdict ("是的：…" then "是的，…": R8565 shares only ~30% of its characters, yet repeats it).
# Same meaning in other words (the answer vs the basis) is left to the rule text: a machine cannot judge it.
_TOKEN = re.compile(r'[㐀-鿿]|[a-z0-9]+')
_CLAUSE_END = re.compile(r'[，,。.：:；;！!？?\n]')
_VERDICT = re.compile(r'^(.{1,8}?)[：:，,]')
_LIST_HEAD = re.compile(r'^\s*(?:[-*]\s+|\d+[.)、]\s*|[一二三四五六七八九十]+、\s*)?(?:待办\s*)?[（(\[]?\s*(R\d+-\d+)')
REPEAT_SHARE, REPEAT_MIN_PAIRS = 0.6, 6


def _pairs(text):
    toks = _TOKEN.findall((text or '').lower())
    return {(a, b) for a, b in zip(toks, toks[1:])}


def _plain(text):
    return ''.join(_TOKEN.findall((text or '').lower()))


def body_repeats_problem(conclusion, answer, checklist=''):
    """R8590 -> why `answer` (what the user reads under the conclusion) repeats the conclusion or the checklist
    ('' when it does not): its first paragraph has most of the conclusion's character pairs or most of its own in
    the conclusion; or its first clause is the conclusion's verdict (the head before the first `：`/`，`, at most 8
    chars); or, with a checklist field, two of its lines (one, when the list has one item) start with an item id
    of that list or hold an item's what-to-change part word for word."""
    c, body = (conclusion or '').strip(), (answer or '').strip()
    if c and body:
        first = re.split(r'\n\s*\n', body, maxsplit=1)[0]
        cp, fp = _pairs(c), _pairs(first)
        if len(cp) >= REPEAT_MIN_PAIRS and len(fp) >= REPEAT_MIN_PAIRS:
            share = len(cp & fp) / min(len(cp), len(fp))
            if share >= REPEAT_SHARE:
                return TEXT('repeats.paragraph', percent=round(share * 100), start=' '.join(first.split())[:80])
        m = _VERDICT.match(c)
        head = _plain(_CLAUSE_END.split(body, maxsplit=1)[0])
        if m and _plain(m.group(1)) and head == _plain(m.group(1)):
            return TEXT('repeats.verdict', verdict=m.group(1))
    ids, whats = [], []
    if isinstance(checklist, list):     # R9109-2: the item objects of a --fields-file
        checklist = [c for c in checklist if not in_frame(c)]    # R16513: the acceptance is the user's to check
        ids = [c['id'] for c in checklist]
        whats = [_plain(c['what']) for c in checklist if len(_plain(c['what'])) >= 6]
    for ln in (checklist or '').splitlines() if isinstance(checklist, str) else ():
        parts = [p.strip() for p in ln.split('|')]
        m = _LIST_HEAD.match(parts[0])
        if len(parts) >= 5 and m:
            ids.append(m.group(1))
            if len(_plain(parts[1])) >= 6:
                whats.append(_plain(parts[1]))
    if ids and body:
        hit = []
        for ln in body.splitlines():
            m = _LIST_HEAD.match(ln)
            if (m and m.group(1) in ids) or any(w in _plain(ln) for w in whats):
                hit.append(' '.join(ln.split())[:60])
        if len(hit) >= min(2, len(ids)):
            return TEXT('repeats.checklist', lines=len(hit), example=hit[0])
    return ''


# R7936 (the user, R7891 / R7895): next to the conclusion, a required `--basis`: the premises, numbers and
# assumptions this round's conclusion rests on, written as what it adds to or overturns in the rounds it builds
# on (with their ids). Read in order along a Quote chain, the bases are the whole line of reasoning, so Thread so
# far carries every round's conclusion + basis and never folds them. Stored like the conclusion: a field of the
# round (R9109-1: a list of {fact, from}), shown as the first line of the details block.
BASIS_MAX = 600


def basis_problem(text):
    """-> why `text` is not a usable basis ('' when it is): not empty, at most BASIS_MAX chars."""
    t = (text or '').strip()
    if not t:
        return TEXT('basis.empty')
    if len(t) > BASIS_MAX:
        return TEXT('basis.long', size=len(t), most=BASIS_MAX)
    return ''


# R8584 (the user, R8573-1 / R8577 item 1, authorized R8581): a Plan card hands its numbered things to do in a
# field of its own, `--checklist`, not at the end of the answer, so later cards can read and check it item by
# item instead of digging it out of the text. One item per line, parts split by `|`:
#   <id> | what it is to achieve, with the choices settled for it [| after <id>, <id>]
# R10009 (the user, R10006): not the steps, files or functions; the card that does it decides those.
# R10083 (the user, R10080): the settled choices are no longer strung onto the what (it grew to ~390 chars over
# nine rounds, R447): each is an indented `  - <choice> (R<round>)` line under its item (`decided`), one replaced
# when a later round changes it.
# R9665 (the user, R9648): only these two parts; the where / why / when-done parts (R8584) repeated the what or
# the explain, so they went. A line of the old five-part form (`<id> | what | where | why | done [| after]`) is
# still read: its id, what and after, the rest left out.
# <id> is `R<card>-<n>`: a new item takes this card's id, one carrying on an earlier list's item keeps its id; the
# optional last part names items of this list it cannot start without (R8929: not ones only its check waits for). One more line says which items of the earlier
# lists were left out and why: `dropped: <ids and why>` or `dropped: none`. A card with nothing to do writes
# `none (<why>)`. Stored like the basis: on the done / wait event and in the details block.
CHECKLIST_ID = re.compile(r'R\d+-\d+')
_DROPPED = re.compile(r'^(?:dropped|去掉了)\s*[:：]\s*(.*)$', re.I)
_AFTER = re.compile(r'^(?:after|在)\s*[:：]?\s*(.*?)(?:\s*之后)?$', re.I)
_ITEM_MARK = re.compile(r'^\s*(?:[-*]\s+|\d+[.)、]\s*)?')      # a list marker in front of a line: ignored
KIND_LABELS = {'acceptance': '验收', 'limit': '限制', 'todo': '待办'}    # R16513: the tree's lines in text form
_KIND = re.compile(r'^(验收|限制|待办)\s*(?=R\d+-\d+\s*\|)')
_DECIDED_LINE = re.compile(r'^\s+[-*]\s+')                   # R10083: an indented list line: a decided choice


def in_frame(c):
    """R16513: is checklist item `c` the user's part of the plan (an acceptance or a limit), not a to-do? An item of
    a flat list from before the tree has no `kind`: a to-do."""
    return c.get('kind') in ('acceptance', 'limit')


def _after_part(parts):
    """-> the ids the last of `parts` (an item line split by `|`) waits for, or None when it is no `after` part."""
    if len(parts) < 3:
        return None
    am = _AFTER.match(parts[-1])
    ids = CHECKLIST_ID.findall(am.group(1)) if am else []
    return ids or None


def parse_checklist(text):
    """R8584 / R9665 -> (items, dropped): [{'id', 'what', 'after': [ids]}] and the dropped line's text ('' when
    there is no such line). Lines that are neither an item nor the dropped line are left out (R9789: the text
    form is only read now, from old rounds and a card's own words; nothing hands it in). Blank lines and a leading list marker (`- `, `1. `) are ignored. An old five-part line gives its
    id, what and after alone. R10083: an indented `- <choice>` line under an item is one of its `decided`
    entries (the key only on an item that has some)."""
    items, dropped = [], ''
    for ln in (text or '').splitlines():
        s = _ITEM_MARK.sub('', ln, count=1).strip()
        m = _DROPPED.match(s)
        if m:
            dropped = m.group(1).strip()
            continue
        km = _KIND.match(s)         # R16513: a line of the tree, e.g. `待办 R9-3 | …`
        parts = [p.strip() for p in (s[km.end():] if km else s).split('|')]
        if len(parts) >= 2 and CHECKLIST_ID.fullmatch(parts[0]) and parts[1]:
            items.append({'id': parts[0], 'what': parts[1], 'after': _after_part(parts) or []})
            if km:
                items[-1]['kind'] = next(k for k, v in KIND_LABELS.items() if v == km.group(1))
        elif items and s and _DECIDED_LINE.match(ln):
            items[-1].setdefault('decided', []).append(s)
    return items, dropped


def _fields_of(d, key):
    """The fields of one stored round `d` (a given entry, a waiting, a done item); one without `fields` (an item
    built by hand, as tests do) is converted by legacy_fields from its `key` text."""
    f = d.get('fields')
    if isinstance(f, dict):
        return norm_fields(f)
    return legacy_fields(d.get(key), d.get('conclusion'), d.get('basis'), d.get('checklist'))


def item_rounds(it):
    """R9109-3 -> the fields of each round of `it`'s result, oldest first: the given rounds, then the current one
    (the wait it is parked with, else the done result). Every reader of a result's parts goes through this."""
    out = [_fields_of(g, 'text') for g in it.get('given') or ()]
    w = it.get('waiting') if it.get('state') == 'claimed' else None
    if w:
        out.append(_fields_of(w, 'note'))
    elif it.get('state') == 'done':
        key = 'result_added' if it.get('given') and it.get('result_added') is not None else 'result'
        out.append(_fields_of(it, key))
    return out


def result_rounds(it):
    """R6927 / R7936 -> [(conclusion, basis)] of each round of `it`'s result that has a conclusion, oldest first
    (item_rounds); basis is the facts as text, '' if none."""
    return [(f['conclusion'].strip(), basis_text(f).strip()) for f in item_rounds(it) if f['conclusion'].strip()]


def conclusions(it):
    """R6927 -> the conclusion of each round of `it`'s result, oldest first ([] when the result has none)."""
    return [c for c, _ in result_rounds(it)]


def short_result(it):
    """R6927 -> what a reader of another card shows of `it`'s result: its round conclusions, one line each, and
    where the rest is; None when the result has no conclusion (show it whole)."""
    cs = conclusions(it)
    if not cs:
        return None
    return '\n'.join(cs) + f'\n(要点和记录：`ab show {it["id"]}`)'


# R13077 (the user, R13074): ids are a board's own sequence (every board counts from 1), so a card of another
# family is written `<family>:<id>`; a bare id means this board. Same boundaries as the console's CARD_ID (app.js):
# not after a word char, '/', '#', '=', '.', '-', ':' or a markdown link's `](`.
FAMILY_ID_RE = re.compile(r'(?<![\w/#=.\-:])(?<!\]\()(?:([A-Za-z0-9][\w-]*):)?([RDCPNI]\d+)\b')


def qualify_ids(text, src, dst):
    """R13077: text written on family `src`'s board, read on `dst`'s (a result posted back, Board._deliver_result):
    its bare ids get `src:`, its `dst:` ids lose it; other families' ids stay as written."""
    def one(m):
        fam, cid = m.group(1), m.group(2)
        if fam is None:
            return f'{src}:{cid}'
        return cid if fam == dst else m.group(0)
    return FAMILY_ID_RE.sub(one, text or '')


def split_family_id(s):
    """R13077: '<family>:R12' -> ('<family>', 'R12'); 'R12' -> (None, 'R12')."""
    fam, _, cid = str(s or '').strip().rpartition(':')
    return (fam or None), cid


def split_details(text):
    """-> (answer, details): `text` without its details blocks, and what they hold (blocks joined by a newline).
    A result of several rounds (compose_result) has one block per round."""
    text = text or ''
    details = '\n'.join(m.group(1).strip() for m in _DETAIL_BLOCK.finditer(text))
    return _DETAIL_BLOCK.sub('\n\n', text).strip(), details


# R9109-1 (the user, R9109 / R9197 / R9209, authorized R9214): a result round is stored as its fields, one dict of
# this shape and order, on the done / wait event (`fields`); the result text is only put together from them when
# shown (fields_text). No `decisions` field (R9209): what later rounds must follow goes into a checklist item or
# the conclusion. A round stored before (text + [details] block, conclusion / basis / checklist on the event) is
# turned into the same shape when read (legacy_fields: the one place the old text is split), the log unchanged.
#   conclusion str | explain str (shown as 阐述) | basis [{fact, from, overturns?}] |
#   checklist [{id, kind, what, decided?, open?} of the frame, {id, kind: todo, what, under, also?, after, cause, files}]
#   (`files`, R17100-6: the paths it changes, for the programs and instances, in no text the user reads)
#   (R16513; before it flat {id, what, after, decided?}, older ones where / why / done too) | dropped [{id, why}] | changes | recheck | knowledge str
# R9109-2: result_schema.json defines them (keys, order, checks); a test keeps this tuple equal to its keys.
#   acceptance [{id, kind, what, state, evidence}] (R16517: the plan's acceptance and limits checked one by one when
#   the card that carries it out closes; kind and what are copied from the checklist by thread_context.checked_frame)
RESULT_FIELDS = ('conclusion', 'explain', 'acceptance', 'basis', 'checklist', 'dropped', 'changes', 'recheck',
                 'knowledge')
_LIST_FIELDS = ('acceptance', 'basis', 'checklist', 'dropped')
_LEGACY_LINE = re.compile(r'^(' + '|'.join(FIELDS) + r'):[ \t]?(.*)$')
_DROP_ID = re.compile(r'(R\d+-\d+)\s*[:：]\s*')
# R1025 / R9109-4: the `knowledge: <entry>` receipt line an old answer (before R6802) ended with; read by
# legacy_fields alone (a round since R9109-1 has its `knowledge` field, R9109-3)
_LEGACY_KNOWLEDGE = re.compile(r'^\W*(knowledge|知识)\s*[:：]\s*(\S.*)$', re.I | re.M)


def make_fields(conclusion='', explain='', basis='', checklist='', sources='', changes='', recheck='', knowledge=''):
    """-> a fields dict (RESULT_FIELDS) from the text form a result had up to R9109-1 (the `ab done/wait` flags,
    or the parts legacy_fields cut out of an old result): basis + sources become one basis item (fact, from),
    the `|` checklist its item objects, its `dropped:` line one object per item id named."""
    s = lambda v: str(v or '').strip()      # noqa: E731
    b, src = s(basis), s(sources)
    items, dropped = parse_checklist(checklist)
    d = s(dropped)
    if not d or re.fullmatch(r'none|无', d, re.I):
        drops = []
    else:
        cut = _DROP_ID.split(d)             # [lead, id, why, id, why, …]
        drops = [{'id': cut[i], 'why': cut[i + 1].strip().rstrip('；;，,').strip()} for i in range(1, len(cut) - 1, 2)]
        if cut[0].strip() or not drops:
            drops.insert(0, {'id': '', 'why': cut[0].strip().rstrip('；;，,').strip() or d})
    return {'conclusion': s(conclusion), 'explain': s(explain), 'acceptance': [],
            'basis': [{'fact': b, 'from': src}] if (b or src) else [],
            'checklist': items, 'dropped': drops, 'changes': s(changes),
            'recheck': ' '.join(s(recheck).split()), 'knowledge': ' '.join(s(knowledge).split())}


def legacy_fields(text, conclusion=None, basis=None, checklist=None):
    """R9109-1 -> the fields of a round stored before R9109-1: its text (conclusion line, answer, [details]
    block), and the conclusion / basis / checklist its event carried apart (they win over the block's copy).
    The only reader of the old text form; a user's answer (plain text) becomes its explain alone."""
    answer, details = split_details(text)
    rec, cur = {}, None
    for ln in details.splitlines():
        m = _LEGACY_LINE.match(ln)
        if m:
            cur = m.group(1)
            rec[cur] = [m.group(2)]
        elif cur:
            rec[cur].append(ln)
    rec = {k: '\n'.join(v).strip() for k, v in rec.items()}
    c = (conclusion or '').strip()
    if c and answer.startswith(c):
        answer = answer[len(c):].strip()
    # a result from before the details block (R6802) wrote its 复查:/recheck: line in the text itself (R2735)
    recheck = rec.get('recheck') or recheck_line(answer)
    # R1739 / R9109-4: a result from before R6802 ends its answer with the `knowledge:` receipt line (R1025): it is
    # the knowledge field, not text for the user (the console's KN_LINE hid it until R9109-4)
    kn = [m.group(2).strip() for m in _LEGACY_KNOWLEDGE.finditer(answer)]
    if kn:
        answer = re.sub(r'\n{3,}', '\n\n', _LEGACY_KNOWLEDGE.sub('', answer)).strip()
    return make_fields(c, answer, basis or rec.get('basis'), checklist or rec.get('checklist'), rec.get('sources'),
                       rec.get('changes'), recheck, rec.get('knowledge') or (kn[-1] if kn else ''))


def norm_fields(f):
    """`f` (a stored fields dict) with every RESULT_FIELDS key, in order, and nothing else."""
    f = f or {}
    return {k: list(f.get(k) or []) if k in _LIST_FIELDS else str(f.get(k) or '') for k in RESULT_FIELDS}


def event_fields(e, key='result'):
    """R9109-1 -> the fields of the round a done (`key` 'result') / wait (`key` 'note') event hands in: its
    `fields`, else (an event from before R9109-1) legacy_fields of its text."""
    if isinstance(e.get('fields'), dict):
        return norm_fields(e['fields'])
    return legacy_fields(e.get(key), e.get('conclusion'), e.get('basis'), e.get('checklist'))


def event_text(e, key='result'):
    """R9109-1 -> the text of a done / wait event's round: the text the board wrote itself (a settled wait's
    result with its tail, a user's answer, an old event), else put together from its fields."""
    t = e.get(key)
    if t is None and isinstance(e.get('fields'), dict):
        return fields_text(e['fields'])
    return t


def asked_items(it):
    """R9109-4 -> the checklist to-dos card `it` was posted for: the `R<card>-<n> | …` items of its own text (the
    body above a Quote block, else the title); not the acceptance and limits written with them (R16513)."""
    own = (it.get('body') or '').split(QUOTE_MARK)[0].strip() or it.get('title') or ''
    return [c for c in parse_checklist(own)[0] if not in_frame(c)]


def asked_item(it):
    """The first of asked_items, or None."""
    return next(iter(asked_items(it)), None)


def _view(f, item, more=''):
    r = norm_fields(f)
    if more:
        r['more'] = more
    if item and r['changes']:
        r['item'] = item
    return r


def event_view(e, key, it):
    """R9109-4 -> [the round a done (`key` 'result') / wait ('note') event of card `it` hands in], as the console
    draws it (result_view)."""
    return [_view(event_fields(e, key), asked_item(it))]


def result_view(it):
    """R9109-4 (the user, R9109): `it`'s result as the console draws it, so the page splits no text: its rounds,
    oldest first (the given ones, then the wait it is parked with or its done result), each a fields dict
    (RESULT_FIELDS) plus `more`, the text the board wrote around them (a settled wait's header and child
    results), and `item`, the checklist item the card was posted for (asked_item), on a round with changes.
    [] when it has no result to draw (open, working, cancelled: a cancel reason is plain text)."""
    item = asked_item(it)
    out = [_view(g['fields'] if isinstance(g.get('fields'), dict)
                 else legacy_fields(g.get('text'), g.get('conclusion'), g.get('basis'), g.get('checklist')), item)
           for g in it.get('given') or ()]
    w = it.get('waiting') if it.get('state') == 'claimed' else None
    if w:
        f, text, note = w.get('fields'), w.get('note'), ''
    elif it.get('state') == 'done':
        text = it.get('result_added') if it.get('given') else it.get('result')
        f, note = it.get('fields'), ((it.get('waited') or {}).get('note') or '').strip()
    else:
        return out
    if not isinstance(f, dict):
        if not (text or '').strip():
            return out
        f = legacy_fields(text)
    more = ''
    if note and text and note in text and text.strip() != note:       # board_waits.settled_result around the note
        more = '\n'.join(x.strip() for x in text.split(note) if x.strip())
    out.append(_view(f, item, more))
    return out


STATE_LABELS = {'met': '达到', 'unmet': '没达到', 'unverified': '还没法验证'}     # R16517


def acceptance_text(f):
    """R16517: the check of a plan's acceptance and limits in fields `f` as text, one line each ('' when none)."""
    rows = [f'- {KIND_LABELS.get(c.get("kind"), "")} {c["id"]}'.replace('  ', ' ')
            + (f' {c["what"]}' if c.get('what') else '')
            + f'：{STATE_LABELS.get(c.get("state"), c.get("state"))}。{c.get("evidence") or ""}'
            for c in f.get('acceptance') or ()]
    return '\n'.join(['验收对照：'] + rows) if rows else ''


def basis_text(f):
    """The basis facts of fields `f` as text, one per line (what Thread so far shows under a conclusion)."""
    return '\n'.join(b['fact'] + (f'（推翻 {b["overturns"]}）' if b.get('overturns') else '')
                     for b in f.get('basis') or () if (b.get('fact') or '').strip())


def item_text(c):
    """-> the lines of one checklist item in the `|` form. One stored before R9665 with where / why / done shows
    them after its what, in brackets; R10083: its decided choices follow it, one indented `  - ` line each
    (parse_checklist reads them back); R16513: its kind in front, an open question under it."""
    old = '; '.join(f'{k}: {c[k]}' for k in ('where', 'why', 'done') if c.get(k))
    label = KIND_LABELS.get(c.get('kind'))
    lines = [(label + ' ' if label else '')
             + ' | '.join([c.get('id', ''), c.get('what', '') + (f' ({old})' if old else '')]
                          + (['也为 ' + ', '.join(c['also'])] if c.get('also') else [])
                          + (['after ' + ', '.join(c['after'])] if c.get('after') else []))]
    lines += ['  - ' + d for d in c.get('decided') or () if (d or '').strip()]
    if c.get('open'):
        lines.append('  还没定：' + c['open'])
    cause = c.get('cause') if isinstance(c.get('cause'), dict) else {}
    if cause.get('not_a_fix'):          # R12148-3: no list marker, so parse_checklist does not read it back
        lines.append('  不是修错：' + cause['not_a_fix'])
    elif cause:
        from .causegate import fix_keys
        lines.append('  原因：' + '；'.join(f'{label}：{cause.get(k, "")}' for k, label in fix_keys()))
    return lines


def checklist_text(f):
    """The checklist and dropped items of fields `f` as text ('' when there are neither): the tree (R16513), the
    limits first, then each acceptance with its to-dos indented under it (none yet: said so), then the shared
    ones; items of a flat list from before it (no `kind`) one after the other, as they were."""
    items, lines = list(f.get('checklist') or ()), []
    for c in items:
        if c.get('kind') == 'limit':
            lines += item_text(c)
    for c in items:
        if c.get('kind') != 'acceptance':
            continue
        lines += item_text(c)
        mine = [t for t in items if t.get('under') == c['id']]
        lines += ['  ' + ln for t in mine for ln in item_text(t)]
        if not mine:
            by = [t['id'] for t in items if c['id'] in (t.get('also') or ())]
            lines.append('  （靠 ' + ', '.join(by) + '）' if by else '  （还没有待办）')
    shared = [t for t in items if t.get('under') == 'shared']
    if shared:
        lines += ['共用'] + ['  ' + ln for t in shared for ln in item_text(t)]
    for c in items:
        if not c.get('kind'):
            lines += item_text(c)
    drops = f.get('dropped') or []
    if lines or drops:
        lines.append('dropped: ' + ('; '.join((d['id'] + ': ' if d.get('id') else '') + (d.get('why') or '')
                                              for d in drops) or 'none'))
    return '\n'.join(lines)


def fields_text(f):
    """R9109-1: the result text of fields `f`, put together when shown: the conclusion line, the explain, then
    the [details] block (compose_fields). Only for showing it whole (the console, `ab show`, a raw log line):
    readers of its parts take them from the fields (item_rounds, R9109-3)."""
    f = norm_fields(f)
    froms = []
    for b in f['basis']:
        x = (b.get('from') or '').strip()
        if x and x not in froms:
            froms.append(x)
    answer = '\n\n'.join(x for x in (f['explain'].strip(), acceptance_text(f)) if x)
    return compose_fields(answer, {'basis': basis_text(f), 'checklist': checklist_text(f),
                                         'sources': '\n'.join(froms), 'changes': f['changes'],
                                         'recheck': f['recheck'], 'knowledge': f['knowledge']}, f['conclusion'])


# What `--result` may not hold (records_in_answer). A label line belongs to the field of that name; a name only
# someone who has read the code can place (a file, a function, a commit) belongs to --changes or --sources.
_ANSWER_LABELS = (
    ('sources', re.compile(r'^[\s\-*•>#]*\**(sources?|来源)\**\s*[:：]', re.I | re.M)),
    ('recheck', re.compile(r'^[\s\-*•>#]*\**(recheck|复查)\**\s*[:：]', re.I | re.M)),
    ('knowledge', re.compile(r'^[\s\-*•>#]*\**(knowledge|知识)\**\s*[:：]', re.I | re.M)),
    ('changes', re.compile(r'^[\s\-*•>#]*\**(changes|commits?|tests?|改动|提交|测试)\**\s*[:：]', re.I | re.M)),
)
_FENCE = re.compile(r'```.*?(?:```|\Z)', re.S)
_URL = re.compile(r'https?://\S+')
_NAME_RES = (
    # a file: a name (with or without a path) ending in a source / data extension, with an optional :line
    re.compile(r'(?<![\w/\\.-])(?:[\w.-]+[/\\])*[\w-]+\.(?:py|pyi|js|mjs|ts|tsx|jsx|json|jsonl|md|toml|ya?ml|ini|cfg|'
               r'css|html?|sh|ps1|bat|sql|ipynb|tex|csv|log|lock|txt)(?![\w-])(?::\d+)?', re.I),
    # a function call written as name()
    re.compile(r'(?<![\w.])[A-Za-z_][\w.]*\(\)'),
    # an identifier in snake_case
    re.compile(r'(?<![\w.-])[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+(?![\w-])'),
    # a commit id: 7-40 hex digits with both a digit and a letter
    re.compile(r'(?<![\w/.-])(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}(?![\w-])'),
)


def records_in_answer(answer, it=None):
    """R6802 -> (label fields, names): what in a `--result` is a record and not the answer. `label fields`: the
    record fields a line of it is labelled as ('来源: …' -> 'sources'), plus 'details' for a details marker line.
    `names`: file names, `name()` calls, snake_case identifiers and commit ids in it, each once, in order.
    Not counted: text inside a fenced code block (what the user is to type or open), inside a URL, and a name
    the card itself uses (its title, its body before a Quote block, the user's notes on it: the user's words)."""
    text = _URL.sub(' ', _FENCE.sub(' ', answer or ''))
    labels = [k for k, rx in _ANSWER_LABELS if rx.search(text)]
    if re.search(r'^\s*\[/?details\]\s*$', text, re.M):
        labels.append('details')
    it = it or {}
    own = ' '.join([it.get('title') or '', (it.get('body') or '').split(QUOTE_MARK)[0]]
                   + [n.get('text') or '' for n in it.get('notes') or () if n.get('from') in HUMAN]).lower()
    names = []
    for rx in _NAME_RES:
        for m in rx.finditer(text):
            w = m.group(0)
            if w not in names and w.lower() not in own:
                names.append(w)
    return labels, names


def family_board(board_root):
    """Is this the board of a plan family (`<family>/_board` next to its task_plan.md)? The checks on how a
    result is written (sources, records_in_answer) hold there only: a bare board has no user reading it."""
    root = os.path.abspath(board_root)
    return os.path.basename(root) == '_board' and os.path.isfile(os.path.join(os.path.dirname(root), 'task_plan.md'))


GIVEN_SEP = '\n\n'


def compose_result(given, added):
    """R6606/R6617 (user picked B): a card that waited and came back keeps what it already gave the user (`given`:
    the wait results the board took back, oldest first, Board.fold) apart from what the fresh instance adds. The
    full result is the given texts, then the added one, each once; `added` empty: the given alone."""
    parts = [(g.get('text') or '').strip() for g in given or ()] + [(added or '').strip()]
    return GIVEN_SEP.join(p for p in parts if p)


def full_answer(it, answer, rewrite=False):
    """What a `done`/`wait --result` on `it` amounts to once the board puts the given text in front (R6617: the
    checks on a result judge this, not the added part alone). `rewrite`: the result replaces the given text."""
    return answer if rewrite else compose_result(it.get('given'), answer)


def answer_left_in_note(it, answer):
    """R2630 -> the instance-written notes on `it` (non-human, not a child's result, >= NOTE_POINTER_MIN chars)
    that `answer` points to instead of carrying their content; [] when it does not point. A numbered pointer
    ('见 note 2590') picks that note, a bare one ('已在 note 里回答') the newest such note."""
    if not answer or not NOTE_POINTER_RE.search(answer):
        return []
    notes = [n for n in it.get('notes') or () if n.get('from') not in HUMAN
             and len((n.get('text') or '').strip()) >= NOTE_POINTER_MIN]
    if not notes:
        return []
    named = [n for n in notes if n.get('seq') in note_refs(answer)]
    return named or notes[-1:]


def _merge_commits(old, new):
    """R2708: {repo: [[sha, subject], …]} of a task over all its wait/done events (a task that waits, resumes and
    is done by a later claim made commits under each), each sha once, in recorded order."""
    out = {r: list(cs) for r, cs in (old or {}).items()}
    for r, cs in (new or {}).items():
        have = {c[0] for c in out.get(r, [])}
        out.setdefault(r, []).extend(c for c in cs if c[0] not in have)
    return out
