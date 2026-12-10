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

from .board_text import CHECKLIST_ID, checklist_text, item_rounds, parse_checklist

BUDGET_TOKENS = 40000    # R4282: the user's pick
MAX_CARDS = 60           # walk bound; beyond it older rounds are not even named
QUOTE_MARK = '\n\nQuoting R'   # where a Quote's block starts under the user's own words (ui/actions.py quote)
HEADER = '=== Thread so far'
LINK_NOTE = 'are under "Thread so far" in the brief'   # in a Quote's body since R4233 (ui/actions.py quote)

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
TYPED_MARK = '(typed by the user when starting it): '     # plan.post_manual: the user's words on such a card


def asked_text(o):
    """What a round asked. R6275 (#2, R6099 round 5): a Playbook's card is the Playbook's rules (Clarify's ~5.4k
    chars), meant for the instance that runs it, not for a card built on it: there only a pointer and what the
    user typed when starting it (e.g. Clarify's topic); its result and the other rounds come in full as before."""
    t = own_text(o)
    typ = str(o.get('type') or '')
    if not typ.startswith(PLAYBOOK_PREFIX):
        return t
    last = t.rsplit('\n\n', 1)[-1]
    return (f'(the {typ[len(PLAYBOOK_PREFIX):]} Playbook card: its rules are not repeated here, `ab show {o["id"]}`)'
            + (f'\n{last}' if TYPED_MARK in last else ''))


def old_quote(it, rid):
    """Does `it`'s body copy `rid`'s result, as a console Quote did before R4233? (A Quote now writes only the
    link, with LINK_NOTE in it.)"""
    body = it.get('body') or ''
    return f'Quoting {rid} (' in body and LINK_NOTE not in body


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
    """The quoted round's fields `f` as text: conclusion, explain, basis (each fact with its sources), changes."""
    parts = [f['conclusion'].strip(), f['explain'].strip()]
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


def short_with_basis(o):
    """R7936 (R7891): what a round other than the quoted one shows of its result: each round's conclusion and,
    under it, its basis facts (round_short, R9109-3); then where the rest is. None when the result has no
    conclusion (older results)."""
    rs = [x for x in (round_short(f) for f in item_rounds(o)) if x]
    if not rs:
        return None
    return '\n'.join(rs) + f'\n(要点和记录：`ab show {o["id"]}`)'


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
    return s[:lo].rstrip() + f'…\n(cut: `ab show {rid}` for all of it)'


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


def thread_lines(it, items, budget=BUDGET_TOKENS):
    """-> (lines, ids): the "Thread so far" section for `it` ([] when it builds on nothing) and the ids of the
    rounds in it. R7936 (the user, R7891 / R7895 / R7915): each round carries its ask; the quoted round (the
    nearest along the Quote chain) its full result; the others each result round's conclusion + basis (the
    bases, read in order, are the line of reasoning: never folded or cut); a result without a conclusion (older
    ones) whole; the parent its conclusion + basis once done, else nothing past its ask. No round is folded to
    one line any more: only when the whole is over `budget` are the long asks (and old whole results) cut, to
    ASK_CAPS in turn, and as a last resort the quoted round's result."""
    rs = rounds(it, items)
    if not rs:
        return [], set()
    parts = []                    # [head, asked, result, result can be cut, is the quoted round]
    for i, (o, how) in enumerate(rs):
        quoted = i == 0 and how == 'ref'
        res, cuttable = None, False
        if how == 'parent' and o.get('state') != 'done':
            res = '(not finished: it waits for this card and its other children)'
        elif not quoted:
            res = short_with_basis(o)
        if res is None:
            res, cuttable = result_text(o), True
            kids = [(r.get('text') or '').strip() for r in o.get('child_results') or ()]
            if quoted and any(kids):    # R9109-3: a settled card's text held them; its fields do not
                res = '\n\n'.join(x for x in (res, 'child results:\n' + '\n'.join(k for k in kids if k)) if x)
        if res and old_quote(it, o['id']):   # a card quoted before R4233 has the result in its body: not twice
            res, cuttable = '(quoted in full in this card\'s body above)', False
        head = (f'--- {how} {o["id"]} ({o["state"]}, {o.get("from") or "?"} -> {o.get("to") or "?"}'
                + (', Plan' if o.get('discuss') else '') + ')')     # R8385: a Plan (discuss) round is marked
        parts.append([head, asked_text(o), res or '', cuttable, quoted, o['id']])

    def block(p):
        return f'{p[0]}\nasked:\n{_quote(p[1])}\nresult:\n' + (_quote(p[2]) if p[2] else '(no result yet)')

    src, checklist = latest_checklist(rs)        # R8587: carried whole, never cut
    clist = []
    if checklist:
        clist = [f'=== The latest checklist on the Quote chain (R8587): {src["id"]}\'s, handed in with its '
                 'result. Items carried on from earlier lists keep their ids; `dropped:` says what was left out. ===',
                 checklist]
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
    note = (f'{HEADER} ({len(rs)} earlier round(s) this card builds on along its Quote chain'
            + (', and its parent' if has_parent else '') + ', oldest first: each one\'s ask; the quoted round\'s '
            'full result, the others\' conclusion + basis (read in order, the bases are how it got here; '
            '`ab show <id>` for the rest). Other refs: their one line above) ===')
    tail = []
    if makes_plan(it, rs):
        tail = [SPLIT_NOTE_LIST.format(rid=rs[0][0]['id'], src=src['id']) if checklist
                else SPLIT_NOTE.format(rid=rs[0][0]['id'])]
    return [note] + blocks + clist + tail, {o['id'] for o, _ in rs}


# R8385 (the user, R8347): plan over a few Quoted rounds (Plan or Default), then Quote the last one with Allow
# changes to have it made. That round's worker gets this, so the numbered items run as parallel cards instead of
# one worker doing them in a row (start-split's bar, "over ~1h or another code area", let it do all alone).
SPLIT_NOTE = ('=== Making the plan (R8385): this card is authorized and Quotes {rid}, which was not. If {rid}\'s '
              'result ends in numbered items to do and this card has no children for them yet, first apply what this card\'s own words add, drop or change, '
              'then post each item left as a card of its own (`ab post --to <workload> --parent <id> --title … '
              '--body … --touches <files it changes>`, the body the item as written; one that needs another '
              'first: `--after <that card>`; items that change the same file are merged by the board); do '
              'at most one yourself, then `ab wait <id> --on children` and sum them up. No numbered items: do it '
              'as the brief says. ===')
# R8587 (R8573-3): the same, reading the checklist above (R8584's field) instead of the end of the result
SPLIT_NOTE_LIST = ('=== Making the plan (R8385): this card is authorized and Quotes {rid}, which was not. If this '
                   'card has no children for them yet, first apply what this card\'s own words add, drop or change '
                   'to the checklist above ({src}\'s), then post each item left as a card of its own (`ab post --to '
                   '<workload> --parent <id> --title … --body … --touches <files it changes>`, the body the item '
                   'as written with its id (items that change the same file are merged by the board); one '
                   'with `after <id>`: `--after <that item\'s card>` only if it cannot start without that card\'s '
                   'output, else post it now (R8929)); not the `dropped:` ones; do at most one '
                   'yourself, then `ab wait <id> --on children` and sum them up. ===')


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
    return (f'leaves out {", ".join(lost)} of {src}\'s list (the nearest one this card builds on): list each '
            'item still to do with its own id, or name it on the `dropped:` line with why (done by which card, '
            'overturned by what)')


def makes_plan(it, rs):
    """R8385: is `it` the round that makes a plan: authorized (modify True), and the round it Quotes was not
    (a Plan card, or a Default one whose result proposed the change)?"""
    if it.get('modify') is not True or not rs or rs[0][1] != 'ref':
        return False
    return rs[0][0].get('modify') is not True
