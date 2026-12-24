"""R4233 / R4282: the earlier rounds a card builds on, put into the brief when it is claimed (and `ab show`).

Each card is handled by a fresh instance that knows only what the brief tells it. A console Quote used to copy
the quoted round's result into the new card's body plus one line per earlier round, so after a few rounds the
instance had forgotten what was said (R4233). Now the card's body keeps only the user's words and its
relations (refs / parent); this module walks them when the card is claimed and lays out, oldest first, each
earlier round's ask and what came back. Only the ask and the result travel, never an old instance's tool calls
or thinking.

R7936 (the user, R7891 / R7895 / R7915): a round is a card on the Quote chain (each card's one quoted ref, back
to the start), plus the card's own parent once. The quoted round brings its full result; every other round
its conclusion + basis (the premises, written as what each round adds or overturns), so read in order the
bases are how the thread got here. No round is folded to one line; over BUDGET_TOKENS (about 40k, the user's
pick in R4282) only long asks are cut."""
import re

from .board_base import HUMAN
from .board_text import CHECKLIST_ID, acceptance_text, checklist_text, in_frame, item_rounds, parse_checklist
from .membertext import authored_rounds, mark, posted_by, rec_by, result_by, result_marked
from .prompttext import texts

TEXT = texts(__file__)
BUDGET_TOKENS = 40000    # R4282: the user's pick
MAX_CARDS = 60           # walk bound; beyond it older rounds are not even named
QUOTE_MARK = '\n\nQuoting R'   # where a Quote's block starts under the user's own words (ui/actions.py quote)


def link_note():
    """In a Quote's body since R4233 (ui/actions.py quote)."""
    return TEXT('link-note')


_CJK = re.compile(r'[⺀-鿿가-힯豈-﫿＀-￯]')


def tokens(s):
    """Rough token count with no tokenizer: a CJK character ~ 1 token, other text ~ 4 characters a token."""
    s = s or ''
    cjk = len(_CJK.findall(s))
    return cjk + (len(s) - cjk + 3) // 4


def cut(s, limit):
    s = (s or '').strip()
    return s if len(s) <= limit else s[:limit - 1] + '…'


def own_text(it):
    """What the card's author wrote, without the block a console Quote added under it."""
    body = it.get('body') or it.get('title') or ''
    return body.split(QUOTE_MARK, 1)[0].strip()


PLAYBOOK_PREFIX = 'manual:'    # = plan.MANUAL_TYPE: a Playbook's card (Clarify, Reflect)


def asked_text(o):
    """What a round asked. R6275 (#2, R6099 round 5): a Playbook's card is the Playbook's rules (Clarify's ~5.4k
    chars), meant for the instance that runs it, not for a card built on it: there only a pointer and what the
    user typed when starting it (e.g. Clarify's topic); its result and the other rounds come in full as before."""
    t = own_text(o)
    typ = str(o.get('type') or '')
    if not typ.startswith(PLAYBOOK_PREFIX):
        return t
    last = t.rsplit('\n\n', 1)[-1]
    return TEXT('asked.playbook', topic=typ[len(PLAYBOOK_PREFIX):], i=o["id"], typed=TEXT('typed-mark') in last, last=last)


def old_quote(it, rid):
    """Does `it`'s body copy `rid`'s result, as a console Quote did before R4233? (A Quote now writes only the
    link, with link_note() in it.)"""
    body = it.get('body') or ''
    return f'Quoting {rid} (' in body and link_note() not in body


# R9109-3 (the user, R9197 / R9209, authorized R9214): what a later card is shown of a round, read from its fields
# (board_text.item_rounds), never cut out of the text. The quoted round: conclusion, explain, every basis fact with
# all its sources, changes; no recheck or knowledge (records for that card's own follow-up). Every other round:
# its conclusion and basis facts, a fact's sources cut down to the card ids in them (a file:line is no use two
# rounds later). The checklist and dropped items: only the latest one along the chain, in a block of their own.
_CARD_REF = re.compile(r'\b[RDCPNI]\d+(?:-\d+)?\b')


def _card_refs(src):
    out = []
    for x in _CARD_REF.findall(src or ''):
        if x not in out:
            out.append(x)
    return out


def _fact(b):
    return (b.get('fact') or '').strip() + (f'（推翻 {b["overturns"]}）' if b.get('overturns') else '')


def round_full(f):
    """The quoted round's fields `f` as text: conclusion, explain, the acceptance check (R16517), basis (each fact
    with its sources), changes."""
    parts = [f['conclusion'].strip(), f['explain'].strip(), acceptance_text(f)]
    rows = []
    for b in f['basis']:
        fact, src = _fact(b), (b.get('from') or '').strip()
        if fact:
            rows.append('- ' + fact)
        if src:
            rows.append(('  出处：' if fact else '- 出处：') + src.replace('\n', '\n    '))
    if rows:
        parts.append('依据：\n' + '\n'.join(rows))
    if f['changes'].strip():
        parts.append('改动：\n' + f['changes'].strip())
    return '\n\n'.join(p for p in parts if p)


def round_short(f):
    """Another round's fields `f` as text: the conclusion, under it the basis facts, each with only the card ids
    of its sources ('' when it has no conclusion)."""
    c = f['conclusion'].strip()
    if not c:
        return ''
    lines, first = [c], True
    for b in f['basis']:
        rows = [ln for ln in _fact(b).splitlines() if ln.strip()]
        refs = _card_refs(b.get('from'))
        if refs:
            tail = '（出处：' + ', '.join(refs) + '）'
            rows = rows[:-1] + [rows[-1] + tail] if rows else ['出处：' + tail[4:-1]]
        for ln in rows:
            lines.append(('依据：' if first else '  ') + ln)
            first = False
    return '\n'.join(lines)


def result_text(it):
    """What came back, in full (the quoted round): each round's round_full, oldest first (for a card parked with
    `ab wait`, the result it will finish with); a card with no round (cancelled) its stored text."""
    rs = item_rounds(it)
    if not rs:
        return (it.get('result') or '').strip() if it.get('state') not in ('open', 'claimed') else ''
    return '\n\n'.join(x for x in (round_full(f) for f in rs) if x)


def _marked(o, show, items, viewer):
    """R16637: -> the texts `show` gives of `o`'s rounds, a member's marked as theirs (membertext)."""
    out = []
    for f, member in authored_rounds(o):
        t = show(f)
        if t:
            out.append(mark(t, member, viewer) if member else result_marked(t, o, items, viewer, whole=False))
    return out


def _result_for(o, items, viewer):
    """result_text as a later card's instance reads it: a member's words marked (R16637)."""
    if not item_rounds(o):
        return mark(result_text(o), result_by(o), viewer)
    return '\n\n'.join(_marked(o, round_full, items, viewer))


_QUOTING = re.compile(r'Quoting (\S+) \(')


def quoted_ref(it):
    """R7936 (the user, R7915): the one ref a card builds on: the card its console Quote names, else its first
    ref (a worker's `ab post --ref`); None without refs. A card refs several, but Quotes one."""
    refs = list(it.get('refs') or [])
    m = _QUOTING.search(it.get('body') or '')
    if m and m.group(1) in refs:
        return m.group(1)
    return refs[0] if refs else None


def rounds(it, items, limit=MAX_CARDS):
    """-> [(card, how it is related)] nearest first. R7936 (the user, R7915): only along the Quote chain (each
    card's quoted_ref, back to where it starts), plus the card's own parent once (why a split-off card exists;
    not walked further, no siblings: their results reach the parent as child-result notes). The other refs are
    the one-line ref rows of the brief (itemview), read with `ab show` when needed."""
    out, seen, cur = [], {it['id']}, it
    while len(out) < limit:
        rid = quoted_ref(cur)
        o = items.get(rid) if rid else None
        if not o or rid in seen:
            break
        seen.add(rid)
        out.append((o, 'ref'))
        cur = o
    p = items.get(it.get('parent')) if it.get('parent') else None
    if p and p['id'] not in seen and len(out) < limit:
        out.append((p, 'parent'))
    return out


def _quote(s):
    return '\n'.join('> ' + ln for ln in (s or '').splitlines() or [''])


def short_with_basis(o, items=None, viewer=None):
    """R7936 (R7891): what a round other than the quoted one shows of its result: each round's conclusion and,
    under it, its basis facts (round_short, R9109-3); then where the rest is. None when the result has no
    conclusion (older results)."""
    rs = _marked(o, round_short, items, viewer)
    if not rs:
        return None
    return '\n'.join(rs) + TEXT('short.rest', i=o["id"])


def cut_tokens(s, limit, rid):
    """`s` cut to about `limit` tokens, with where the whole is ('' or `s` itself when it fits)."""
    if tokens(s) <= limit:
        return s
    lo, hi = 0, len(s)
    while lo < hi:                       # the longest start of `s` within the limit
        mid = (lo + hi + 1) // 2
        if tokens(s[:mid]) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return s[:lo].rstrip() + TEXT('cut', rid=rid)


ASK_CAPS = (4000, 2000, 1000, 500, 200)    # R7936: over budget, long texts are cut to these, in turn, till it fits


# R8587 (the user, R8573-3, authorized R8581): a Plan card hands its numbered things to do in `--checklist`
# (R8584), stored on its round. A round that is not the quoted one shows only its conclusion + basis, so a list
# handed in a few rounds back (R8524's, behind R8531's side question) never reached the authorized card (R8565).
# The Thread now always carries the latest checklist along the Quote chain, whole and never cut, and the split
# note reads it instead of the numbered items at the end of the quoted result.
def list_round(o):
    """-> the fields of the latest round of `o` that handed in a checklist with items (item_rounds, newest first:
    its current round, then its given ones), or None. A `none (<why>)` list holds no item: skipped."""
    for f in reversed(item_rounds(o)):
        if f['checklist']:
            return f
    return None


def checklist_of(o):
    """-> the latest checklist `o` handed in, with its dropped items, in the `|` line form ('' if none)."""
    f = list_round(o)
    return checklist_text(f) if f else ''


def _latest_list(rs):
    """-> (card, fields) of the latest checklist along the Quote chain in `rs` (rounds(), nearest first), or
    (None, None) when no round on it has one."""
    for o, how in rs:
        if how != 'ref':
            continue
        f = list_round(o)
        if f:
            return o, f
    return None, None


def latest_checklist(rs):
    """-> (card, text) of the latest checklist along the Quote chain in `rs`, or (None, '') when no round on it
    has one (older cards: the split note falls back to the result's end)."""
    o, f = _latest_list(rs)
    return (o, checklist_text(f)) if f else (None, '')


def added_notes(o):
    """R19383-3 (the user, R19383): the notes written on `o` after its result was handed in, oldest first: a later
    round adds to a pending proposal, or replaces a to-do of it, with `ab note` (the autoresearch Playbook), and no
    result field holds that. Not the board's own notes (daemon, reconcile), nor those from while it was worked."""
    from .board import SYSTEM_POSTERS
    w = o.get('waiting') if o.get('state') == 'claimed' else None
    t = o.get('closed_t') if o.get('state') == 'done' else (w or {}).get('t')
    return [n for n in o.get('notes') or () if t and n['t'] > t and n.get('from') not in SYSTEM_POSTERS
            and (n.get('text') or '').strip()]


def thread_lines(it, items, budget=BUDGET_TOKENS, viewer=None):
    """-> (lines, ids): the "Thread so far" section for `it` ([] when it builds on nothing) and the ids of the
    rounds in it. R7936 (the user, R7891 / R7895 / R7915): each round carries its ask; the quoted round (the
    nearest along the Quote chain) its full result; the others each result round's conclusion + basis (the
    bases, read in order, are the line of reasoning: never folded or cut); a result without a conclusion (older
    ones) whole; the parent its conclusion + basis once done, else nothing past its ask. No round is folded to
    one line any more: only when the whole is over `budget` are the long asks (and old whole results) cut, to
    ASK_CAPS in turn, and as a last resort the quoted round's result. The notes added to the quoted round, and to
    the one the checklist is from, after they were handed in follow the checklist (added_notes). R16637: asks, results, child results and the
    checklist a member wrote come marked as theirs, unless `viewer` is that member (membertext)."""
    rs = rounds(it, items)
    if not rs:
        return [], set()
    parts = []                    # [head, asked, result, result can be cut, is the quoted round]
    for i, (o, how) in enumerate(rs):
        quoted = i == 0 and how == 'ref'
        res, cuttable = None, False
        if how == 'parent' and o.get('state') != 'done':
            res = TEXT('thread.parent-running')
        elif not quoted:
            res = short_with_basis(o, items, viewer)
        if res is None:
            res, cuttable = _result_for(o, items, viewer), True
            kids = [mark((r.get('text') or '').strip(), rec_by(r, items), viewer) for r in o.get('child_results') or ()]
            if quoted and any(kids):    # R9109-3: a settled card's text held them; its fields do not
                res = '\n\n'.join(x for x in (res, TEXT('thread.child-results', rows='\n'.join(k for k in kids if k))) if x)
        if res and old_quote(it, o['id']):   # a card quoted before R4233 has the result in its body: not twice
            res, cuttable = TEXT('thread.quoted-above'), False
        head = TEXT('thread.head', how=how, i=o["id"], state=o["state"], sender=o.get("from") or "?",
                    to=o.get("to") or "?", plan=o.get('discuss'))     # R8385: a Plan (discuss) round is marked
        parts.append([head, mark(asked_text(o), posted_by(o), viewer), res or '', cuttable, quoted, o['id']])

    def block(p):
        return TEXT('thread.round', head=p[0], asked=_quote(p[1]),
                    result=_quote(p[2]) if p[2] else TEXT('thread.no-result'))

    src, checklist = latest_checklist(rs)        # R8587: carried whole, never cut
    clist = []
    if checklist:
        clist = [TEXT('thread.checklist', src=src["id"]),
                 mark('\n'.join(x for x in (checklist, files_text(list_round(src))) if x), next(m for f, m in reversed(authored_rounds(src)) if f['checklist']), viewer)]
    # R19383-3: what was added later to the quoted round and to the round the list is from, whole like the list
    for o in {o['id']: o for o in ([rs[0][0]] if rs[0][1] == 'ref' else []) + ([src] if src else [])}.values():
        rows = [mark(TEXT('thread.added-note', seq=n.get('seq'), by=n.get('from') or '?', text=n['text'].strip()),
                     rec_by(n, items), viewer) for n in added_notes(o)]
        if rows:
            clist.append(TEXT('thread.added-notes', i=o['id'], rows='\n'.join(rows)))
    budget -= sum(tokens(x) for x in clist)

    def total():
        return sum(tokens(block(p)) for p in parts)

    for cap in ASK_CAPS:
        if total() <= budget:
            break
        for p in parts:
            p[1] = cut_tokens(p[1], cap, p[5])
            if p[3] and not p[4]:
                p[2] = cut_tokens(p[2], cap, p[5])
    over = total() - budget
    if over > 0:                  # last resort: the quoted round's own result
        for p in parts:
            if p[4] and p[2]:
                p[2] = cut_tokens(p[2], max(200, tokens(p[2]) - over), p[5])
    blocks = [block(p) for p in parts]
    blocks.reverse()             # read oldest first, like a conversation
    has_parent = rs[-1][1] == 'parent'
    note = TEXT('thread.note', header=TEXT('header'), n=len(rs), parent=has_parent)
    tail = []
    if makes_plan(it, rs):
        # R8385 (the user, R8347): plan over a few Quoted rounds (Plan or Default), then Quote the last one with Allow
        # changes to have it made. That round's worker gets this, so the numbered items run as parallel cards instead
        # of one worker doing them in a row (start-split's bar, "over ~1h or another code area", let it do all alone).
        rid, part = rs[0][0]['id'], split_part(it, rs)
        # what the worker of one of several plan cards (below) gets before the same note
        tail = [TEXT('split.part').format(rid=rid)] if part else []
        # R8587 (R8573-3): `split.list` is the same note, reading the checklist above (R8584's field) instead of the
        # end of the result
        note_text = TEXT('split.list').format(rid=rid, src=src['id']) if checklist else TEXT('split').format(rid=rid)
        # R16673 (plan item R16623-2, the user's R16623: "why authorize them separately?"): cards under one authorized
        # card are one plan and go live together (plans.plan_of), so a list whose limits want several releases is split
        # into several plan cards by the authorized round: no parent, quoting the same round. The user authorizes once.
        tail.append(note_text + ('' if part else TEXT('split.several').format(rid=rid)) + ' ===')
        out = [] if part else split_into(it, items)
        if out:     # back from that wait it has no children, so the note alone would have it post them again
            tail.append(TEXT('split.already').format(cards=', '.join(f'{o["id"]} ({o["state"]})' for o in out)))
        if plan_frame(it, items):
            # R16517 (plan item R16500-1, the user's R16491 / R16500): the last round of the same card, every to-do done
            from .result_schema import schema
            tail.append(TEXT('accept') + (TEXT('accept.part') if part else '') + TEXT('accept.field')
                        + schema()['properties']['acceptance']['x-brief'] + ' ===')
    return [note] + blocks + clist + tail, {o['id'] for o, _ in rs}


def nearest_checklist(it, items):
    """R8586 (the user, R8573-2): -> (card id, checklist text) of the nearest to-do list `it` builds on, else
    (None, ''): its own earlier rounds (a card back from a wait: its `given`), then the one the Thread carries
    (latest_checklist, R8587: back along the Quote chain, cards with no list passed)."""
    src, f = _nearest_list(it, items)
    return (src, checklist_text(f)) if f else (None, '')


def _nearest_list(it, items):
    own = list_round({'given': it.get('given')})     # only the given rounds: the one being handed in is new
    if own:
        return it['id'], own
    o, f = _latest_list(rounds(it, items))
    return (o['id'], f) if f else (None, None)


def checklist_missing(it, items, text):
    """R8586 (the user, R8573-2): '' or why `text`, the checklist `it` hands in, leaves out items of the nearest
    list it builds on (nearest_checklist): each of that list's item ids must be an item of `text` or named on its
    `dropped:` line (a `none (<why>)` list: named in the why). R8531 left out R8524's items this way (R8565)."""
    src, prev = _nearest_list(it, items)
    if not src:
        return ''
    old = [x['id'] for x in prev['checklist'] if x.get('id')]
    if isinstance(text, dict):      # R9109-2: the fields of a --fields-file (checklist / dropped objects)
        if not old or not (text.get('checklist') or text.get('dropped')):
            return ''
        named = {x['id'] for x in text.get('checklist') or ()} | {d['id'] for d in text.get('dropped') or ()}
        named |= {x for d in text.get('dropped') or () for x in CHECKLIST_ID.findall(d.get('why') or '')}
    else:
        t = (text or '').strip()
        if not old or not t:
            return ''
        new, dropped = parse_checklist(t)
        named = {x['id'] for x in new} | set(CHECKLIST_ID.findall(dropped if new or dropped else t))
    lost = [x for x in old if x not in named]
    if not lost:
        return ''
    return TEXT('checklist.left-out', lost=", ".join(lost), src=src)


def early_todos(it, items, f):
    """R16513 (R16355-1: the frame first, then the details): '' or why the checklist of fields `f` that `it` hands in
    may not hold its new to-dos yet: an acceptance or limit still has an `open` question. A to-do carried on from
    the nearest earlier list stays (a reopened frame loses no to-do)."""
    asks = [c['id'] for c in f['checklist'] if c.get('open')]
    if not asks:
        return ''
    _, prev = _nearest_list(it, items)
    old = {x.get('id') for x in (prev or {}).get('checklist') or ()}
    new = [c['id'] for c in f['checklist'] if c.get('kind') == 'todo' and c['id'] not in old]
    if not new:
        return ''
    return TEXT('checklist.early-todos', new=", ".join(new), asks=", ".join(asks))


def files_missing(it, items, f):
    """R17100-6: '' or why the checklist of fields `f` that `it` hands in is refused: a to-do does not name the `files`
    it changes, so the list cannot be checked for two to-dos on one file (result_schema._one_todo_per_file). One
    carried on from a nearest list that has none for it either (from before the field) passes."""
    _, prev = _nearest_list(it, items)
    old = {x.get('id') for x in (prev or {}).get('checklist') or () if 'files' not in x}
    lost = [c['id'] for c in f['checklist'] if c.get('kind') == 'todo' and 'files' not in c and c['id'] not in old]
    return TEXT('checklist.no-files', lost=", ".join(lost)) if lost else ''


AUTORESEARCH_TYPE = 'manual:autoresearch'   # = plan.MANUAL_TYPE + the Playbook `autoresearch`
AUTORESEARCH_MAX_TODOS = 3                  # R18868-3: the user's limit of to-dos a round (R18975: checked here)


def too_many_todos(it, f):
    """R18975 (the user): '' or why the checklist of fields `f` that `it` hands in is refused: an autoresearch card
    proposes at most AUTORESEARCH_MAX_TODOS to-dos a round, so the user approves no more than that."""
    if (it or {}).get('type') != AUTORESEARCH_TYPE:
        return ''
    todos = [c['id'] for c in f.get('checklist') or () if c.get('kind') == 'todo']
    if len(todos) <= AUTORESEARCH_MAX_TODOS:
        return ''
    return TEXT('checklist.too-many-todos', n=len(todos), todos=", ".join(todos), most=AUTORESEARCH_MAX_TODOS)


def files_text(f):
    """R17100-6: the files the to-dos of fields `f` change, for an instance that carries the list on or posts its
    cards ('' when none are recorded). Never part of checklist_text: the user reads that one."""
    rows = [f'{c["id"]}: {", ".join(c["files"]) or "none"}' for c in f.get('checklist') or () if 'files' in c]
    return TEXT('checklist.files', rows='; '.join(rows)) if rows else ''


def carried_list(it, items, f=None):
    """-> the items of the checklist authorized card `it` carries out (makes_plan), [] when none: the one it hands in
    now (`f`), the one it handed in before it came back, else the latest on its Quote chain. An authorized round
    passed on the way carried that list out already and checked it: not again here."""
    rs = rounds(it, items)
    if not makes_plan(it, rs):
        return []
    lst = (f or {}).get('checklist') or (list_round({'given': it.get('given')}) or {}).get('checklist')
    for o, how in () if lst else rs:
        if how != 'ref' or o.get('modify') is True:
            break
        r = list_round(o)
        if r:
            lst = r['checklist']
            break
    return list(lst or ())


def plan_frame(it, items, f=None):
    """R16517: the acceptance and limits card `it` must meet before it closes, the limits first ([] when none): those of
    carried_list. A flat list (before R16513) has none: such a plan closes as before."""
    return sorted((c for c in carried_list(it, items, f) if in_frame(c)), key=lambda c: c['kind'] != 'limit')


def checked_frame(frame, checks):
    """R16517: `checks` (the `acceptance` field as handed in) in the order of `frame` (plan_frame), each with the kind
    and words of what it checks, so the result can be read without the list; one `frame` does not have: last."""
    by = {c['id']: c for c in checks}
    out = [dict(id=x['id'], kind=x['kind'], what=x['what'], state=by[x['id']]['state'],
                evidence=by[x['id']]['evidence'].strip()) for x in frame if x['id'] in by]
    return out + [c for c in checks if c['id'] not in {x['id'] for x in frame}]


def acceptance_problem(it, items, f, closes):
    """R16517 (plan item R16500-1): '' or why the `acceptance` of fields `f` that `it` hands in is refused. A card that
    carries out a plan with acceptance `closes` (done, or a wait that ends in done) only when none of its cards is
    still at work and every acceptance and limit is checked, none `unmet`. A round that does not close it may carry
    a check, whole or in part."""
    checks, frame = f.get('acceptance') or [], plan_frame(it, items, f)
    ids = [c['id'] for c in checks]
    known = {c['id'] for c in frame}
    if checks and not frame:
        return TEXT('acceptance.no-plan')
    odd = [i for i in ids if i not in known]
    if odd:
        return TEXT('acceptance.unknown', odd=", ".join(odd), known=", ".join(c["id"] for c in frame))
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:
        return TEXT('acceptance.twice', ids=", ".join(twice))
    if not closes or not frame:
        return ''
    from .plans import members, parked
    live = [i for i in members(items, it['id']) if i != it['id'] and items[i]['state'] in ('open', 'claimed')
            and items[i].get('to') != 'user' and not parked(items, items[i])]
    if live:
        return TEXT('acceptance.still-running', live=", ".join(live), i=it["id"])
    miss = [f'{c["id"]} ({c["what"]})' for c in frame if c['id'] not in ids]
    if miss:
        return TEXT('acceptance.not-checked', miss=', '.join(miss))
    bad = [c['id'] for c in checks if c['state'] == 'unmet']
    if bad:
        return TEXT('acceptance.unmet', bad=", ".join(bad))
    return ''


def makes_plan(it, rs):
    """R8385: is `it` the round that makes a plan: authorized (modify True), and the round it Quotes was not
    (a Plan card, or a Default one whose result proposed the change)?"""
    if it.get('modify') is not True or not rs or rs[0][1] != 'ref':
        return False
    return rs[0][0].get('modify') is not True


def split_part(it, rs):
    """R16673 (R16623-2): is plan card `it` (makes_plan) one of several an authorized round split its list into: an
    instance posted it, with no parent. The user's own Quote is the authorized round itself."""
    return makes_plan(it, rs) and not it.get('parent') and (it.get('from') or HUMAN[0]) not in (*HUMAN, 'daemon')


def split_into(it, items):
    """R16673: -> the plan cards authorized card `it` was split into, in board order (a cancelled one is none)."""
    return sorted((o for o in items.values() if o.get('state') != 'cancelled' and not o.get('parent')
                   and (o.get('seq') or 0) > (it.get('seq') or 0) and split_from(o, [it['id']], items)),
                  key=lambda o: o['seq'])


def split_from(it, held, items):
    """R16673: -> the id of the authorized card among `held` (ids) that plan card `it` was split from: both Quote the
    same round; None when `it` is no such card (a part is not split again)."""
    rs = rounds(it, items, limit=1) if it else []
    if not rs or not split_part(it, rs):
        return None
    for i in held:
        own = rounds(items[i], items, limit=1)
        if makes_plan(items[i], own) and not split_part(items[i], own) and own[0][0]['id'] == rs[0][0]['id']:
            return i
    return None
