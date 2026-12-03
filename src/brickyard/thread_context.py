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

from .board_text import compose_result, result_rounds

BUDGET_TOKENS = 40000    # R4282: the user's pick
MAX_CARDS = 60           # walk bound; beyond it older rounds are not even named
QUOTE_MARK = '\n\nQuoting R'   # where a Quote's block starts under the user's own words (ui/actions.py quote)
HEADER = '=== Thread so far'
LINK_NOTE = 'are under "Thread so far" in the brief'   # in a Quote's body since R4233 (ui/actions.py quote)

_CJK = re.compile(r'[⺀-鿿가-힯豈-﫿＀-￯]')
_SENTENCE_END = re.compile(r'[。！？!?]|\.(?=\s|$)')


def tokens(s):
    """Rough token count with no tokenizer: a CJK character ~ 1 token, other text ~ 4 characters a token."""
    s = s or ''
    cjk = len(_CJK.findall(s))
    return cjk + (len(s) - cjk + 3) // 4


def cut(s, limit):
    s = (s or '').strip()
    return s if len(s) <= limit else s[:limit - 1] + '…'


def first_sentence(s, limit=160):
    """The first sentence of the first line of `s` that has text (list / quote marks dropped; a markdown heading
    such as '## Summary' is passed over unless nothing else has text)."""
    lines = [ln.strip() for ln in (s or '').splitlines()]
    lines = [ln for ln in lines if ln.lstrip('#>-* ').strip()]
    for ln in [ln for ln in lines if not ln.startswith('#')] or lines:
        ln = ln.lstrip('#>-* ').strip()
        m = _SENTENCE_END.search(ln)
        return cut(ln[:m.end()] if m else ln, limit)
    return ''


def own_text(it):
    """What the card's author wrote, without the block a console Quote added under it."""
    body = it.get('body') or it.get('title') or ''
    return body.split(QUOTE_MARK, 1)[0].strip()


PLAYBOOK_PREFIX = 'manual:'    # = plan.MANUAL_TYPE: a Playbook's card (Clarify, Reflect, Wiki)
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


def result_text(it):
    """What came back: the result, or for a card parked with `ab wait` the result it will finish with."""
    w = it.get('waiting') if it.get('state') == 'claimed' else None
    if w and w.get('note'):        # R6617: a wait after a resume holds what it adds; the given text goes first
        return compose_result(it.get('given'), w['note']).strip()
    if it.get('state') in ('open', 'claimed') and it.get('given'):   # back in the queue: what it gave so far
        return compose_result(it['given'], '').strip()
    return (it.get('result') or '').strip()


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
    under it, its basis; then where the rest is. None when the result has no conclusion (older results)."""
    rs = result_rounds(o)
    if not rs:
        return None
    lines = []
    for c, b in rs:
        lines.append(c)
        lines += [('依据：' if i == 0 else '  ') + ln for i, ln in enumerate(b.splitlines()) if ln.strip()]
    return '\n'.join(lines) + f'\n(要点和记录：`ab show {o["id"]}`)'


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
        if res and old_quote(it, o['id']):   # a card quoted before R4233 has the result in its body: not twice
            res, cuttable = '(quoted in full in this card\'s body above)', False
        head = f'--- {how} {o["id"]} ({o["state"]}, {o.get("from") or "?"} -> {o.get("to") or "?"})'
        parts.append([head, asked_text(o), res or '', cuttable, quoted, o['id']])

    def block(p):
        return f'{p[0]}\nasked:\n{_quote(p[1])}\nresult:\n' + (_quote(p[2]) if p[2] else '(no result yet)')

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
    return [note] + blocks, {o['id'] for o, _ in rs}
