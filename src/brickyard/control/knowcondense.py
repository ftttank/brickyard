"""Knowledge condensing by reconcile, small and incremental (R6643; R6629 option D).

knowledge/ only grows (R6603): a review asks "is it still right?", and a fact about a removed feature, a research
note or a rule already in the code stays right for ever. Reflect could fold them but reads all of knowledge/ and
waits for the user's button. So, like a sleep-time agent, reconcile posts one small `knowledge-condense` card at a
time while the family is idle, about one group of entries that overlap. The worker merges duplicates into one
entry, cuts a paragraph another entry already holds to a pointer, deletes an entry whose rule the code / docs
already say, moves a stable rule into a code comment or docs/*.md and deletes the entry, and `git mv`s
history-only entries into knowledge/archive/ (R6638). Incremental edits only, never a rewrite of the whole set
into a new text: rewriting accumulated notes wholesale thins them out ("context collapse", ACE arXiv 2510.04618).

group (R10259)
    R6643 grouped the entries anchored on one code file. In 7 days its 16 cards merged 0 and deleted 1: entries
    on one file each tell a different part of it (R6754), while the overlap the workers did find (paragraphs cut
    to a pointer) was with entries on other files. Now a group is a seed entry and the live entries most like it,
    any anchor, by knowhints.similar_pairs (word overlap both ways + title/keyword overlap; the scoring that
    lists entries in briefs): the neighbours with a pair score of GROUP_MIN or more, at most GROUP_MAX entries.
    The seed with the closest pair goes first; a seed near the size cap (kn.NEAR_FULL, the lint's 90% warning)
    ranks FULL_BONUS higher: it has to shrink anyway, and its most similar entries are where its repeats sit. An entry that
    was in a card waits ENTRY_COOLDOWN before it is in another (its card judged it); stale entries are left to
    the knowledge review.

when (all of)
    - knowledge_condense is 1 (policy; default 1),
    - no knowledge-review and no knowledge-condense card is open or claimed (one cleanup at a time, and a review's
      stamps / deletes come first),
    - the family's workload has no ready backlog and fewer claimed items than its Max (a free slot: condensing
      never makes user work wait),
    - knowledge_condense_cooldown since the last condense card was posted,
    - fewer than knowledge_condense_per_day condense cards posted in the last 24 h.

result
    The card asks for one line `condensed: merged <n>, deleted <n>, archived <n>, moved <n>, trimmed <n>,
    kept <n>` so the recheck can add them up from the board.
"""
import os

from .. import knowledge as kn
from .. import knowhints as kh
from ..board import Board

CONDENSE_TYPE = 'knowledge-condense'
GROUP_MIN = 0.4         # pair score a neighbour needs: on the 12-07 corpus (152 entries) 17 groups, 38 entries;
                        # the top pairs (0.6+) tell one panel's page and server side, 0.3 pairs are distinct topics
GROUP_MAX = 5           # seed + 4: one worker reads them and the code they cite in one short turn
FULL_BONUS = 0.1        # a seed near the size cap ranks as if its closest pair scored this much more
ENTRY_COOLDOWN = 14 * 86400     # an entry in a card is not in another this soon (its card did the incremental work)
_STATE = 'condense'


def groups(family, skip=(), entries=None, min_score=GROUP_MIN):
    """-> [(seed entry, [(entry, pair score with the seed)])] in posting order, no entry in two groups and none
    of `skip` (names). Each group has the seed and 1..GROUP_MAX-1 neighbours."""
    entries = kh.load(family) if entries is None else entries
    by = {x['name']: x for x in entries}
    nb = {}
    for (a, b), (sc, _) in kh.similar_pairs(family, entries, min_score=min_score).items():
        if a in skip or b in skip:
            continue
        nb.setdefault(a, []).append((b, sc))
        nb.setdefault(b, []).append((a, sc))
    for v in nb.values():
        v.sort(key=lambda t: (-t[1], t[0]))
    order = sorted(nb, key=lambda n: (-(nb[n][0][1] + (FULL_BONUS if by[n]['size'] >= kn.NEAR_FULL else 0)), n))
    used, out = set(), []
    for s in order:
        if s in used:
            continue
        near = [(by[o], sc) for o, sc in nb[s] if o not in used][:GROUP_MAX - 1]
        if near:
            out.append((by[s], near))
            used.update([s] + [x['name'] for x, _ in near])
    return out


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


def _line(x, sc=None):
    anchor = x['anchor'] or 'not code'
    how = f'; {sc:.2f} like the first' if sc is not None else ''
    return f'- knowledge/{x["name"]}: {x["title"]} ({anchor}; {x["size"] // 100 / 10:.1f}KB{how})'


def body(family, seed, near):
    fam = family.replace('\\', '/')
    khome = kn.home(family).replace('\\', '/')     # R9083-2: knowledge git runs in its home
    if kn.knowledge_repo(family):   # R11131-1: the worker's card knowledge worktree, which this text cannot name
        khome = '<your knowledge folder: the one your brief says knowledge/ is under>'
    n = 1 + len(near)
    lst = '\n'.join([_line(seed)] + [_line(x, sc) for x, sc in near])
    full = (f' The first is near the {kn.FILE_BUDGET // 1024}KB cap of one entry: it has to shrink anyway, and its '
            'repeats are most likely in the others.') if seed['size'] >= kn.NEAR_FULL else ''
    return (f'These {n} live knowledge entries overlap by their words (R6643/R10259: reconcile condenses knowledge/ '
            'one small group at a time while the family is idle; knowledge/ only grows otherwise, R6603). The '
            f'score is word overlap, a shortlist, not proof: judge each one.{full}\n\n'
            f'{lst}\n\n'
            'Read them all and the code they are about, then per entry one of:\n'
            '1) merge: two or more say the same thing -> keep the best one, add to it only the facts the others '
            f'have that it lacks (edit those lines, do not rewrite the entry), `git -C "{khome}" rm -q` the others, '
            'and stamp the kept one (`ab plan knowledge stamp`).\n'
            '2) trim: one paragraph repeats what another entry here holds -> cut it to a one-line pointer to that '
            'entry, keep the rest.\n'
            '3) delete: the code, a code comment or docs/*.md already say it -> `git rm` the entry.\n'
            '4) move: a stable rule ("always/never X") that is written nowhere else -> put it into a code comment '
            'next to the code it governs or into that area\'s docs/*.md (in your own worktree, naming the entry), '
            'then delete the entry. This card carries no permission to change code unless the board says it '
            'does: without it, keep the entry and name it as a move candidate in the result.\n'
            f'5) archive: only history (a removed feature, a research note, a one-off event) -> `git -C "{khome}" mv '
            'knowledge/<file> knowledge/archive/<file>` (out of every live path, R6638).\n'
            '6) keep: a live, distinct fact workers still need.\n'
            'Incremental edits only: do not rewrite the set into one new text (wholesale rewrites thin knowledge '
            'out, "context collapse", ACE arXiv 2510.04618). Do not touch entries outside this list.\n'
            f'Run `ab plan lint "{fam}"`, then `ab plan knowledge commit "{fam}" -m "R<id>: condense knowledge like '
            f'{seed["name"][:-3]}" knowledge/` (R9083-3: in the merge train\'s base lock). In the result say per '
            'entry what you did and why, and end with one line exactly like '
            '`condensed: merged 2, deleted 1, archived 0, moved 0, trimmed 1, kept 1` (merged = entries folded into '
            'another and removed; trimmed = entries kept with a paragraph cut to a pointer).')


def check(family, name, board_root, view, policy, now, state, wl_for=None):
    """One condense pass. -> short status ('posted <seed>', 'busy', 'none', ...) or None (no knowledge/)."""
    kd = kn.knowledge_dir(family)
    if not kd or not os.path.isdir(kd):
        return None
    st = state.setdefault(_STATE, {})
    st['posted'] = [t for t in st.get('posted') or () if now - float(t) < 86400 * 2]
    st.pop('topics', None)      # R10259: R6643's per-anchor-file cooldowns; entries now
    wl = wl_for(view, name) if wl_for else None
    if not wl:
        return 'no-workload'
    why = gate(view, policy, now, st, wl)
    if why:
        return why
    done = st.setdefault('entries', {})
    for k in [k for k, t in done.items() if now - float(t) >= ENTRY_COOLDOWN]:
        done.pop(k)
    pick = next(iter(groups(family, skip=set(done))), None)
    if not pick:
        return 'none'
    seed, near = pick
    short = seed['name'][:-3]
    Board(board_root, clock=lambda: now).post(
        'request', wl, 'reconcile', f'knowledge: condense {1 + len(near)} entries like {short}',
        body(family, seed, near), type=CONDENSE_TYPE, modify=False)     # R8894: knowledge/ only; a move is proposed
    for x in [seed] + [x for x, _ in near]:
        done[x['name']] = now
    st['posted'].append(now)
    return f'posted {short}'
