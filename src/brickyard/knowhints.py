"""Which knowledge entries a start brief lists for an item (R576): `hints(plan_dir, it)`.

Two signals, no model call and no dependency:
1. A file the item's own text names is the file an entry is anchored on (`anchor:`; suffix match on path
   segments, so `daemon/briefs.py` finds `brickyard:src/brickyard/daemon/briefs.py#peer_brief`). A `watch:`
   path is not enough by itself: a watched file is one the entry depends on, not what it is about.
2. Shared terms between the item text and the entry, weighted by how rare the term is across the entries (idf).
   Terms are English words and, for Chinese, every pair of adjacent characters (no word list needed). A term in
   the entry's title / slug / anchor / `keywords:` counts HEAD_W times one in its body. The item's own words count
   in full, the result a console Quote pasted under them QUOTE_W, the "Earlier in this thread" rounds not at all.

Chinese task, English entry: an entry's body mostly carries the other language's words already (identifiers,
R ids, file names), and an entry may list what a task about it would say in `keywords:` (both languages).

Few rather than many: an entry is listed only when it stands out (MIN_SCORE, MIN_TERMS distinct terms of which
MIN_HEAD in its head, at least KEEP of the best entry's score), at most LIMIT of them; an entry that only the
quoted result points at is dropped when another shares the user's own words; nothing is listed when nothing
stands out or when too many do (FLAT). `ab plan knowledge hints <plan_dir> <id>... [--scores]` shows what an
item gets and why.

The same scoring pairs each user:/env:/tool: entry with code-anchored entries on its topic (cross_pairs, R1491)
for the knowledge-review request; `ab plan knowledge pairs <plan_dir>` prints them."""
import hashlib
import math
import os
import re

from . import knowledge as kn

LIMIT = 4
HEAD_W = 3.0            # a term in title / slug / anchor / keywords vs. one in the body
TITLE_W = 2.0           # a term of the item's title vs. one of its body
QUOTE_W = 0.3           # the quoted result under the user's own words
MIN_SCORE = 0.16        # share of the item's weighted terms the entry must cover (head hits count HEAD_W)
MIN_TERMS = 3           # distinct shared terms an entry needs,
WHOLE = 1.0             # unless its head covers the whole of a few-word item (score >= this)
MIN_HEAD = 2            # ... of them in its head: one English word or two Chinese pairs (one 3-character word)
NAMED_BONUS = 0.15      # the item names the file the entry is anchored on
KEEP = 0.7              # ... and this share of the best entry's score
QUOTE_CHARS = 600       # of the quoted block: the quoted item's title and the start of its result
FLAT = 2                # more than FLAT * limit entries pass: the item points nowhere in particular, list none
COMMON = 0.34           # a term in more than this share of the entries says nothing
# R3403 second tier ("possibly related", titles only): an absolute bar, so the count follows the item
RELATED_MIN = 0.2       # score (same scale as MIN_SCORE)
RELATED_TERMS = 2       # distinct shared terms
RELATED_HEAD = 2        # head strength (a Chinese pair 1, an English word 2): one word of its title/keywords
                        # (at 1, a lone common pair such as 任务/启动 let in ~10 unrelated titles on R3284)
RELATED_MAX = 8         # cap: ~8 title lines, about 0.8k characters
# R4423: the file hook (adapters file_knowledge) names an entry anchored on a symbol of the file, or only watching
# it, when its score for the instance's item clears HOOK_MIN (replay of 146 instances: hook precision 6% -> 17%,
# recall 71% -> 67%; 0.10 gave 14% / 69%). The daemon writes the scores at the start (save_scores).
HOOK_MIN = 0.15
HOOK_STATE = 'knowledge-hook'       # <runtime dir>/<this>/: the hook's state, also <instance>.scores.json

QUOTE_MARK = '\n\nQuoting R'                    # ui/actions.py quote
EARLIER_MARK = '\n\nEarlier in this thread'
THREAD_MARK = '\n\n=== Thread so far'          # thread_context.HEADER, when a body carries the laid-out thread
LINK_NOTE = 'are under "Thread so far"'       # a Quote's link since R4233 (thread_context.LINK_NOTE)
_LINK_RE = re.compile(r'Quoting (R\d+) \((.*?)\): its ask', re.S)

_TOKEN_RE = re.compile(r'[A-Za-z][A-Za-z0-9]*|[一-鿿]+')
_PATH_RE = re.compile(r'(?:[A-Za-z][\w-]*:)?(?:[\w.-]+/)*[\w-][\w.-]*\.(?:py|js|ts|css|html|md|json|toml|sh|ps1)\b')
_STOP = {'the', 'and', 'for', 'with', 'from', 'that', 'this', 'into', 'when', 'what', 'have', 'does', 'make',
         'only', 'each', 'then', 'their', 'more', 'less', 'than', 'should', 'after', 'before', 'not', 'are', 'was',
         'brickyard', 'item', 'items', 'src', 'tests', 'test'}
# a pair with one of these is two words' edges or a function word ("写的", "不是", "第一"), not a topic
_FUNC = set('的了是不在有和也就都而及与或把被让给这那你我它他们个一么吗吧呢啊要还只才再又很着得之其但所于些哪什怎没已以到')


def terms(text):
    """-> set of terms: lower-cased English words (3+ letters; identifiers split at `_`, `.`, `/`), and every
    two adjacent Chinese characters."""
    out = set()
    for tok in _TOKEN_RE.findall(text or ''):
        if tok[0].isascii():
            t = tok.lower()
            if len(t) >= 3 and t not in _STOP:
                out.add(t)
        else:
            out.update(tok[i:i + 2] for i in range(len(tok) - 1) if not (_FUNC & set(tok[i:i + 2])))
    return out


def split_item_text(it, items=None):
    """-> (title, own body, quoted result): the body cut at the block a console Quote added.
    R5559: since R4233 that block is only a link ('Quoting R1 (title): its ask and result ... are under "Thread
    so far" ...'), so its words were the link's boilerplate (thread, rounds, show, under, result, brief ...),
    which pulled the same few entries about quoting into every quoted card's list. Now the quoted text is the
    quoted card's title and the start of its result (from `items`; the title alone without them), as a Quote
    pasted before R4233."""
    body = it.get('body') or ''
    own, sep, rest = body.partition(QUOTE_MARK)
    quoted = (sep + rest).partition(EARLIER_MARK)[0].partition(THREAD_MARK)[0] if sep else ''
    if LINK_NOTE in quoted:
        m = _LINK_RE.match(quoted.strip())
        q = (items or {}).get(m.group(1)) if m else None
        if q:
            from .thread_context import result_text
            quoted = f"{q.get('title') or ''}\n{result_text(q)}"
        else:
            quoted = m.group(2) if m else ''
    return it.get('title') or '', own.partition(EARLIER_MARK)[0], quoted[:QUOTE_CHARS]


def _paths(text):
    """File paths the text names, kind (`repo:`) dropped, lower-cased: ['daemon/briefs.py', 'cli.py']."""
    out = []
    for m in _PATH_RE.findall(text):
        if m.startswith(('http:', 'https:')):
            continue
        p = m.partition(':')[2] if ':' in m else m
        p = p.strip('/.').lower()
        if p and p not in out:
            out.append(p)
    return out


def _anchor_path(value):
    """An `anchor:` value -> its file path (no kind, no `#symbol`), '' for user:/env:/tool: anchors."""
    na = kn.norm_anchor(value)
    kind, sep, rest = na.partition(':')
    if not sep:
        kind, rest = '', na
    if kind in kn.NON_CODE_KINDS + ('tool',):
        return ''
    return kn.strip_fragment(rest)


def _names(path, anchor):
    """True when the path a text names is the anchored file (same path, or its last segments), or lies under an
    anchored directory."""
    if not anchor:
        return False
    return anchor == path or anchor.endswith('/' + path) or path.startswith(anchor + '/')


def load(plan_dir, archive=False):
    """-> [{'name', 'title', 'anchor', 'head': terms, 'body': terms, 'noncode', 'stale', 'text', 'sig'}] of the
    entries of the plan's knowledge/. noncode: anchored on user:/env:/tool:; text: title + body (for cross_pairs);
    sig: hash of that text (a rewrite makes its pairings new again). archive=True (R6638): the entries of
    knowledge/archive/ instead (only `knowledge list|find --archive` ask for them)."""
    from .plan import front_matter
    kd = kn.archive_dir(plan_dir) if archive else kn.knowledge_dir(plan_dir)
    marks = {} if archive else kn.read_marks(plan_dir)     # R11095-3: stale marks are runtime state
    out = []
    for p in kn.entry_files(kd) if kd else ():
        n = os.path.basename(p)
        if n[0] in '_.':
            continue
        try:
            with open(p, encoding='utf-8', errors='replace') as fh:
                text = fh.read()
        except OSError:
            continue
        fm = front_matter(text) or {}
        s = lambda k: fm[k] if isinstance(fm.get(k), str) else ''
        anchor = _anchor_path(s('anchor')) if s('anchor').strip() else ''
        head = terms(' '.join([s('title'), n[:-3], os.path.basename(anchor), *kn.as_list(fm.get('keywords'))]))
        rest = terms(' '.join([kn.body(text), s('evidence'), *kn.as_list(fm.get('watch'))])) - head
        kind = kn.norm_anchor(s('anchor')).partition(':')[0] if ':' in s('anchor') else ''
        title = kn._unquote(s('title'))
        whole = f'{title}\n{" ".join(kn.as_list(fm.get("keywords")))}\n{kn.body(text)}'
        out.append({'name': n, 'title': title, 'anchor': anchor, 'head': head, 'body': rest,
                    'noncode': kind in kn.NON_CODE_KINDS + ('tool',),
                    'stale': bool(marks and kn.stale_mark(marks, n, s('as_of').strip())),
                    'text': whole, 'sig': hashlib.sha1(whole.encode('utf-8')).hexdigest()[:12],
                    'size': len(text.encode('utf-8'))})
    return out


PAIR_TOP = 5            # cross_pairs: at most this many code-anchored entries per user:/env:/tool: entry,
PAIR_MIN = 0.12         # ... each covering this share of its weighted terms
PAIR_TERMS = 3          # ... with at least this many distinct shared terms
PAIR_POOL = 15          # forward candidates scored back the other way (score = mean of both directions)
PAIR_HEADS = 2          # ... plus every code entry sharing this many head terms (title / slug / keywords)
PAIR_HEAD_W = 0.3       # weight of the head-to-head overlap added to that mean


def cross_pairs(plan_dir, entries=None, min_score=None, top=None):
    """R1491: -> [(entry, [(code entry, score, shared terms)])] for every live entry anchored on user:/env:/tool:
    that has code-anchored entries on the same topic. Those entries never go stale by a commit, so a later
    decision written in a code-anchored entry can contradict them unseen (R1476: eta-sizing.md, user:habits, vs
    eta-unified-threshold.md); knowstale lists new pairings in the knowledge-review request.
    Pair score = mean of score() both ways (each entry's title/keywords/body as the item text; one way alone, a
    long entry's own words dilute the share) + PAIR_HEAD_W x the head-to-head overlap. Word overlap is coarse:
    on the R1491 corpus the known contradictions ranked 1st (eta) and 5th (agent-model-and-price vs
    worker-model-selection), hence PAIR_TOP 5; the reviewer judges, the tool only shortlists."""
    entries = load(plan_dir) if entries is None else entries
    by = {x['name']: x for x in entries}
    hdf = {}
    for x in entries:
        for t in x['head']:
            hdf[t] = hdf.get(t, 0) + 1
    hidf = {t: math.log(len(entries) / c) + 0.2 for t, c in hdf.items()}

    def heads(a, b):     # share of the smaller head's weight that both heads (title/slug/keywords) carry
        w = lambda s: sum(hidf[t] for t in s)
        return w(a['head'] & b['head']) / (min(w(a['head']), w(b['head'])) or 1.0)
    back_of = {}     # R4043: a code entry's back scores do not depend on e: score it once, not once per e

    def back_scores(c):
        if c['name'] not in back_of:
            back_of[c['name']] = {x['name']: x['score']
                                  for x in score(plan_dir, {'title': c['title'], 'body': c['text']}, entries)}
        return back_of[c['name']]
    out = []
    for e in entries:
        if not e['noncode'] or e['stale']:
            continue
        fwd = {r['name']: r for r in score(plan_dir, {'title': e['title'], 'body': e['text']}, entries)
               if r['name'] != e['name'] and by[r['name']]['anchor'] and len(r['shared']) >= PAIR_TERMS}
        pool = list(fwd)[:PAIR_POOL] + [x['name'] for x in entries if x['anchor'] and x['name'] not in fwd
                                        and len(x['head'] & e['head']) >= PAIR_HEADS]
        pool += [n for n in fwd if n not in pool and len(by[n]['head'] & e['head']) >= PAIR_HEADS]
        both = []
        for n in pool:     # two-way: a long entry's own words dilute the forward share; heads name the topic
            c = by[n]
            back = back_scores(c).get(e['name'], 0.0)
            f = fwd[n]['score'] if n in fwd else 0.0
            shared = fwd[n]['shared'] if n in fwd else sorted(c['head'] & e['head'])
            both.append((c, (f + back) / 2 + PAIR_HEAD_W * heads(e, c), shared))
        both.sort(key=lambda h: (-h[1], h[0]['name']))
        hits = [h for h in both if h[1] >= (PAIR_MIN if min_score is None else min_score)][:PAIR_TOP if top is None else top]
        if hits:
            out.append((e, hits))
    return out


def similar_pairs(plan_dir, entries=None, min_score=0.0):
    """R10259: -> {(name a, name b): (score, shared terms)} (a < b) of every two live (not stale) entries that
    share terms, any anchor: the overlap a knowledge-condense card is about. Same pair score as cross_pairs
    (mean of score() both ways + PAIR_HEAD_W x the head-to-head overlap), but over all live entries, not only
    user:/env:/tool: x code: entries on one code file each tell a different part of it (R6754), the duplicates
    sit across files. One score() per entry (~150 x 150, a few seconds)."""
    entries = load(plan_dir) if entries is None else entries
    live = [x for x in entries if not x['stale']]
    hdf = {}
    for x in entries:
        for t in x['head']:
            hdf[t] = hdf.get(t, 0) + 1
    hidf = {t: math.log(len(entries) / c) + 0.2 for t, c in hdf.items()}
    w = lambda s: sum(hidf[t] for t in s)
    fwd = {x['name']: {r['name']: r for r in score(plan_dir, {'title': x['title'], 'body': x['text']}, entries)}
           for x in live}
    out = {}
    for i, a in enumerate(live):
        for b in live[i + 1:]:
            ra, rb = fwd[a['name']].get(b['name']), fwd[b['name']].get(a['name'])
            if not (ra or rb):
                continue
            heads = w(a['head'] & b['head']) / (min(w(a['head']), w(b['head'])) or 1.0)
            sc = ((ra['score'] if ra else 0.0) + (rb['score'] if rb else 0.0)) / 2 + PAIR_HEAD_W * heads
            if sc >= min_score:
                shared = (ra or rb)['shared']
                out[tuple(sorted((a['name'], b['name'])))] = (sc, shared)
    return out


def score(plan_dir, it, entries=None, items=None):
    """-> [{'score', 'name', 'title', 'named', 'shared', 'head', 'own'}] of every entry with a shared term or a
    named anchor, best first. score = the share of the item's weighted terms the entry covers (a head hit counts
    HEAD_W, so it can pass 1), plus NAMED_BONUS when the item's own text names the entry's anchored file (named).
    shared = the shared terms, heaviest first; head = strength of the shared head terms (an English word 2, a
    Chinese pair 1); own = it shares a term of the item's own words (not only of the quoted result).
    items: the board's items, for a Quote's quoted card (split_item_text)."""
    entries = load(plan_dir) if entries is None else entries
    if not entries:
        return []
    title, own, quoted = split_item_text(it, items)
    mine = terms(f'{title}\n{own}')
    want = {}
    for text, w in ((quoted, QUOTE_W), (own, 1.0), (title, TITLE_W)):
        for t in terms(text):
            want[t] = max(want.get(t, 0), w)
    df = {}
    for e in entries:
        for t in (e['head'] | e['body']) & want.keys():
            df[t] = df.get(t, 0) + 1
    n = len(entries)
    idf = {t: math.log(n / c) + 0.2 for t, c in df.items() if c <= max(2, n * COMMON)}
    total = sum(want[t] * v for t, v in idf.items()) or 1.0
    paths = _paths(f'{title}\n{own}')
    out = []
    for e in entries:
        hit = {t: want[t] * idf[t] * (HEAD_W if t in e['head'] else 1.0)
               for t in (e['head'] | e['body']) & idf.keys()}
        named = any(_names(p, e['anchor']) for p in paths)
        if hit or named:
            out.append({'score': sum(hit.values()) / total + (NAMED_BONUS if named else 0), 'name': e['name'],
                        'title': e['title'], 'named': named, 'shared': sorted(hit, key=lambda t: -hit[t]),
                        'head': sum(2 if t[0].isascii() else 1 for t in hit if t in e['head']),
                        'own': named or bool(mine & hit.keys())})
    return sorted(out, key=lambda r: (-r['score'], r['name']))


def hints(plan_dir, it, limit=LIMIT, rows=None):
    """-> [(file name, title)] to list in the brief, best first: the entries that stand out (see the module
    doc); at most `limit`, none when nothing stands out."""
    rows = score(plan_dir, it) if rows is None else rows
    best = rows[0]['score'] if rows else 0
    keep = [r for r in rows if r['score'] >= max(MIN_SCORE, best * KEEP) and r['head'] >= MIN_HEAD
            and (len(r['shared']) >= MIN_TERMS or r['score'] >= WHOLE)]
    if any(r['own'] for r in keep):     # the quoted result must not outvote the user's own words
        keep = [r for r in keep if r['own']]
    if len(keep) > FLAT * limit:
        return []
    return [(r['name'], r['title']) for r in keep[:limit]]


NEAR_TOP = 3            # R6636 nearest(): at most this many existing entries to merge into,
NEAR_MIN = 0.1          # ... each covering this share of the weighted terms of what is about to be written
NEAR_TERMS = 2          # ... with at least this many distinct shared terms (or naming its anchored file)


def nearest(plan_dir, it=None, text='', top=NEAR_TOP, items=None, entries=None):
    """R6636 (Mem0's ADD / UPDATE / NOOP before a write): -> [row of score()] of the existing entries most like
    what a worker is about to record, best first, at most `top`. `text` = what it learned (counted as the item's own
    words, ahead of them); `it` = its item (title and own words), or None for the text alone. No bar of hints():
    the worker decides merge / new / none, this only shows the candidates."""
    it = it or {}
    probe = {'id': it.get('id'), 'title': it.get('title') or '',
             'body': f'{text or ""}\n\n{it.get("body") or ""}'.strip()}
    rows = score(plan_dir, probe, entries=entries, items=items)
    return [r for r in rows if r['score'] >= NEAR_MIN and (len(r['shared']) >= NEAR_TERMS or r['named'])][:top]


def nearest_text(plan_dir, it=None, text='', items=None):
    """R6636: the lines `ab plan knowledge near` and the knowledge refusal of `ab done` print: the nearest entries
    and the three choices. '' when the plan has no knowledge/."""
    if not kn.knowledge_dir(plan_dir):
        return ''
    rows = nearest(plan_dir, it, text, items=items)
    head = ('Closest existing entries (merge into one when it is on the same point: rewrite it with Edit, keep '
            'one entry per anchor):' if rows else 'No existing entry is close: a new entry is the choice, if any.')
    lines = [head] + [f'  knowledge/{r["name"]}\t{r["title"]}\t[{r["score"]:.2f}: {" ".join(r["shared"][:5])}]'
                      for r in rows]
    lines.append('Choose one: merge into an entry above / add a new entry / `--knowledge none`. Write only what a '
                 'later worker will need that the code, its comments and the docs do not already say; none is a '
                 'normal answer.')
    return '\n'.join(lines)


def scores_path(runtime_dir, instance):
    """Where save_scores writes, and the file hook reads, the instance's {entry: score} (R4423)."""
    inst = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in instance)[:100]
    return os.path.join(runtime_dir, HOOK_STATE, f'{inst}.scores.json')


def save_scores(path, plan_dir, it, items=None):
    """R4423: write {entry name: score} of every entry with a score for item `it` (score()) to path, for the file
    hook's relevance bar. Never raises."""
    import json
    try:
        rows = {r['name']: round(r['score'], 4) for r in score(plan_dir, it, items=items)}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump({'item': it.get('id'), 'scores': rows}, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def save_listed(runtime_dir, instance, names):
    """R6275 (#15): the entries the start brief already lists by name (strong + weaker) go into the instance's
    `<inst>.seen`, the file hook's once-per-instance list (file_knowledge._seen), so opening a file does not name
    them a second time. Written fresh at the start (an instance id is not reused). Never raises."""
    try:
        path = scores_path(runtime_dir, instance)[:-len('.scores.json')] + '.seen'
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(''.join(n + '\n' for n in names))
    except Exception:
        pass


def related(plan_dir, it, limit=LIMIT, items=None):
    """R3403: -> (strong, more). strong = hints(); more = [(file name, title)] of the other entries over a lower,
    absolute bar (RELATED_MIN and RELATED_TERMS distinct shared terms, RELATED_HEAD of them in the entry's head
    unless the item names its anchored file), best first: as many as clear it, at most RELATED_MAX. The brief lists them
    by title only, so the worker sees what else exists on the topic and opens what fits (the Agent Skills way:
    the model picks, the matcher only shortlists). An item that points nowhere (FLAT) gets no strong list; its
    candidates then show up here, best first."""
    rows = score(plan_dir, it, items=items)
    strong = hints(plan_dir, it, limit, rows=rows)
    have = {n for n, _t in strong}
    more = [(r['name'], r['title']) for r in rows if r['name'] not in have and r['score'] >= RELATED_MIN
            and len(r['shared']) >= RELATED_TERMS and (r['head'] >= RELATED_HEAD or r['named'])]
    return strong, more[:RELATED_MAX]
