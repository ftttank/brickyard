"""Knowledge condensing by reconcile, small and incremental (R6643; R6629 option D).

knowledge/ only grows (R6603): a review asks "is it still right?", and a fact about a removed feature, a research
note or a rule already in the code stays right for ever. Reflect could fold them but reads all of knowledge/ and
waits for the user's button. So, like a sleep-time agent, reconcile posts one small `knowledge-condense` card at a
time while the family is idle, about one topic: the live entries anchored on one code file (app.js had 6). The
worker merges duplicates into one entry, deletes an entry whose rule the code / docs already say, moves a stable
rule into a code comment or docs/*.md and deletes the entry, and `git mv`s history-only entries into
knowledge/archive/ (R6638). Incremental edits only, never a rewrite of the whole set into a new text: rewriting
accumulated notes wholesale thins them out ("context collapse", ACE arXiv 2510.04618).

topic
    The live (not stale, not archived) entries whose anchor names one file of a code repo (`#symbol` dropped),
    at least CONDENSE_MIN of them; the biggest topic first, at most CONDENSE_PART entries per card (the rest wait
    for the next card). A topic posted once waits TOPIC_COOLDOWN before it can come again; stale entries are left
    to the knowledge review.

when (all of)
    - knowledge_condense is 1 (policy; default 1),
    - no knowledge-review and no knowledge-condense card is open or claimed (one cleanup at a time, and a review's
      stamps / deletes come first),
    - the family's workload has no ready backlog and fewer claimed items than its Max (a free slot: condensing
      never makes user work wait),
    - knowledge_condense_cooldown since the last condense card was posted,
    - fewer than knowledge_condense_per_day condense cards posted in the last 24 h.

result
    The card asks for one line `condensed: merged <n>, deleted <n>, archived <n>, moved <n>, kept <n>` so the
    recheck can add them up from the board.
"""
import os
import re

from .. import knowledge as kn
from ..board import Board

CONDENSE_TYPE = 'knowledge-condense'
CONDENSE_MIN = 3        # fewer entries on one file are no topic: little to merge (the lint warns over 5)
CONDENSE_PART = 8       # same cap as a review part (knowstale.REVIEW_PART): one worker, one short turn
TOPIC_COOLDOWN = 14 * 86400     # a topic posted once is not posted again this soon (its card did the incremental work)
_STATE = 'condense'


def topics(kd):
    """-> [(anchor file, [(name, front matter)])] of the live entries, CONDENSE_MIN or more per code file, the
    biggest first (ties by file name)."""
    from ..plan import _entries
    per = {}
    for n, fm in _entries(kd):
        a = fm.get('anchor')
        if not (isinstance(a, str) and a.strip()) or (isinstance(fm.get('stale'), str) and fm['stale'].strip()):
            continue
        na = kn.norm_anchor(a)
        if na.partition(':')[0] in kn.NON_CODE_KINDS + ('tool',) or ':' not in na:
            continue
        per.setdefault(kn.anchor_file(na), []).append((n, fm))
    out = [(f, sorted(rows)) for f, rows in per.items() if len(rows) >= CONDENSE_MIN]
    return sorted(out, key=lambda t: (-len(t[1]), t[0]))


def gate(view, policy, now, st, wl_name):
    """-> None when a condense card may be posted now, else why not ('open', 'busy', 'cooldown', 'day-cap', ...)."""
    items = view['items'].values()
    if any(i.get('type') in (CONDENSE_TYPE, 'knowledge-review') and i['state'] in ('open', 'claimed') for i in items):
        return 'open'
    w = next((w for w in view['workloads'] if w['name'] == wl_name), None)
    if not w:
        return 'no-workload'
    if w['ready'] or len(w['claimed']) >= (w.get('max') or 1):
        return 'busy'
    posted = [float(t) for t in st.get('posted') or ()]
    if posted and now - max(posted) < float(policy.get('knowledge_condense_cooldown') or 0):
        return 'cooldown'
    if len([t for t in posted if now - t < 86400]) >= int(policy.get('knowledge_condense_per_day') or 0):
        return 'day-cap'
    return None


def body(family, anchor, rows):
    fam = family.replace('\\', '/')
    kh = kn.home(family).replace('\\', '/')     # R9083-2: knowledge git runs in its home
    lst = '\n'.join(f'- knowledge/{n}: {(fm.get("title") or "").strip()}' for n, fm in rows)
    return (f'{len(rows)} live knowledge entries are anchored on {anchor} (R6643: reconcile condenses knowledge/ '
            'one topic at a time while the family is idle; knowledge/ only grows otherwise, R6603).\n\n'
            f'{lst}\n\n'
            'Read them all and the code they are about, then per entry one of:\n'
            '1) merge: two or more say overlapping things -> keep the best one, add to it only the facts the others '
            f'have that it lacks (edit those lines, do not rewrite the entry), `git -C "{kh}" rm -q` the others, '
            'and stamp the kept one (`ab plan knowledge stamp`).\n'
            '2) delete: the code, a code comment or docs/*.md already say it -> `git rm` the entry.\n'
            '3) move: a stable rule ("always/never X") that is written nowhere else -> put it into a code comment '
            'next to the code it governs or into that area\'s docs/*.md (in your own worktree, naming the entry), '
            'then delete the entry. This card carries no permission to change code unless the board says it '
            'does: without it, keep the entry and name it as a move candidate in the result.\n'
            f'4) archive: only history (a removed feature, a research note, a one-off event) -> `git -C "{kh}" mv '
            'knowledge/<file> knowledge/archive/<file>` (out of every live path, R6638).\n'
            '5) keep: a live, distinct fact workers still need.\n'
            'Incremental edits only: do not rewrite the set into one new text (wholesale rewrites thin knowledge '
            'out, "context collapse", ACE arXiv 2510.04618). Do not touch entries outside this list.\n'
            f'Run `ab plan lint "{fam}"`, then `ab plan knowledge commit "{fam}" -m "R<id>: condense knowledge on '
            f'{anchor}" knowledge/` (R9083-3: in the merge train\'s base lock). In the result say per entry what you did and why, and end with one line exactly like '
            '`condensed: merged 2, deleted 1, archived 0, moved 0, kept 3` (merged = entries folded into another '
            'and removed).')


def check(family, name, board_root, view, policy, now, state, wl_for=None):
    """One condense pass. -> short status ('posted <file>', 'busy', 'none', ...) or None (no knowledge/)."""
    kd = kn.knowledge_dir(family)
    if not kd or not os.path.isdir(kd):
        return None
    st = state.setdefault(_STATE, {})
    st['posted'] = [t for t in st.get('posted') or () if now - float(t) < 86400 * 2]
    wl = wl_for(view, name) if wl_for else None
    if not wl:
        return 'no-workload'
    why = gate(view, policy, now, st, wl)
    if why:
        return why
    done = st.setdefault('topics', {})
    for k in [k for k, t in done.items() if now - float(t) >= TOPIC_COOLDOWN]:
        done.pop(k)
    pick = next(((f, rows) for f, rows in topics(kd) if f not in done), None)
    if not pick:
        return 'none'
    anchor, rows = pick
    rows = rows[:CONDENSE_PART]
    short = re.sub(r'^[^:]+:', '', anchor)
    Board(board_root, clock=lambda: now).post(
        'request', wl, 'reconcile', f'knowledge: condense {len(rows)} entries on {short}', body(family, anchor, rows),
        type=CONDENSE_TYPE, modify=False)     # R8894: knowledge/ only; a move into code is proposed
    done[anchor] = now
    st['posted'].append(now)
    return f'posted {short}'
