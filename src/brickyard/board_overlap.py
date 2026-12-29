"""R13205 (plan item R13176-1, the user's R13176/R13183): cards that change the same place are done as one card.

R13074 posted R13077 and R13079 as parallel siblings; both changed server.py and app.js, both were taken at
once, the merge queue hit a conflict and R13125 redid one on top of the other. The poster roughly knew where
each would change; the board holds every open card; neither was compared. Now a card says where it will change
(`ab post --touches <path,...>`, else the code paths its title and body name) and Board.post compares that with
this family's live cards of the same workload, whatever posted it (a split, a plan's items, the console):

- one not started yet (open) changes the same file: the new card is folded into it (`folded_into`): its ask is
  appended to that card's body, and the new card itself waits on `after:<that card>`, so the board closes it
  once that card is done and landed (its parent's children wait follows). The user's R13176: merged, not queued.
- one already started (claimed, at work) changes it: the new card gets `--after` on it, so it starts only once
  that card has landed (dep_met waits for the merge, R9554). The user's R13183.
- one not started yet, but of another plan (or one of the two under no plan; R16676): each plan goes live as a whole,
  so merged, the one's change would go live with the other's plan. The new card gets `--after` on it instead.

Never compared: the poster's own items and their ancestors (a part must not wait on the card that waits on its
parts), cards that cannot finish before those (R15225, R15489: board_cycle's walk), cards parked in a wait (their own change is delivered or not started; their children are compared),
and the daemon's / reconcile's own cards and typed cards as fold targets (merge repairs and the like run alone).
"""
import json
import re

from . import board_cycle
from .plans import plan_of
from .prompttext import texts

TEXT = texts(__file__)
CODE_EXT = ('py', 'js', 'mjs', 'ts', 'tsx', 'css', 'html', 'json', 'toml', 'yml', 'yaml', 'ps1', 'sh', 'bat')
# a path or a file name with a code extension; `<repo>:` prefixes and `:line` suffixes fall outside the match
PATH_RE = re.compile(r'(?<![\w./\\-])((?:[\w.-]+[/\\])*[\w.-]*\w\.(?:' + '|'.join(CODE_EXT) + r'))(?![\w/\\])')
# bare names too common to say which file is meant (a path with a directory still counts)
GENERIC = {'__init__.py', 'conftest.py', 'setup.py', 'package.json', 'index.js', 'index.html', 'main.py',
           'config.toml', 'pyproject.toml'}
NONE_WORDS = ('-', 'none')        # `--touches -`: this card changes no code (opts out of the check)


def norm(p):
    """A path as compared: forward slashes, lower case, no leading ./ or <repo>: prefix."""
    p = str(p).strip().replace('\\', '/').lower()
    if ':' in p and not re.match(r'^[a-z]:/', p):
        p = p.split(':', 1)[1]
    while p.startswith('./'):
        p = p[2:]
    return p.strip('/')


def parse_touches(text):
    """`--touches a,b c` -> normalized list; [] for '-' / 'none' (no code); None when not given."""
    if text is None:
        return None
    parts = [norm(x) for x in re.split(r'[,\s]+', str(text)) if x.strip()]
    if not parts or all(x in NONE_WORDS for x in parts):
        return []
    return list(dict.fromkeys(x for x in parts if x not in NONE_WORDS))


def infer_touches(title, body):
    """The code files a card's own words name (no --touches given)."""
    found = []
    for m in PATH_RE.finditer(f'{title or ""}\n{body or ""}'):
        p = norm(m.group(1))
        if '/' not in p and p in GENERIC:
            continue
        if p.startswith(('http', 'www.')) or p.split('/')[-1].startswith('.'):
            continue
        found.append(p)
    return list(dict.fromkeys(found))


def touches_of(it):
    """What item `it` changes: its recorded `touches` (an explicit [] = no code), else inferred from its words.
    A card folded into another has handed its ask over: it touches nothing of its own any more."""
    if it.get('folded_into'):
        return []
    t = it.get('touches')
    if t is not None:
        return list(t)
    return infer_touches(it.get('title'), it.get('body'))


def same_file(a, b):
    """Two normalized paths name the same file: equal, or one is the other's tail on a / boundary (app.js and
    src/brickyard/ui/static/app.js)."""
    if a == b:
        return True
    s, l = (a, b) if len(a) < len(b) else (b, a)
    return l.endswith('/' + s)


def shared(ta, tb):
    """The files of `ta` that `tb` names too."""
    return [a for a in ta if any(same_file(a, b) for b in tb)]


def _lineage(items, parent, instance):
    """Ids a new card must never wait on or be folded into: its ancestors, and what its poster holds (and theirs)."""
    out = set()
    starts = [parent] + [i for i, it in items.items()
                         if instance and it.get('state') == 'claimed' and it.get('instance') == instance]
    for s in starts:
        seen = 0
        while s and s in items and s not in out and seen < 200:
            out.add(s)
            s = items[s].get('parent')
            seen += 1
    return out


def placement(items, ev, instance, system_posters=('daemon', 'reconcile')):
    """-> (fold_into, after_ids, files): where the new card `ev` (a post event, its `touches` already set)
    goes. fold_into: the earliest open card of the same workload it shares a file with and may be merged into
    (same plan / modify / discuss / assignee, a plain worker or person card), else None. after_ids: the cards it
    shares a file with that are started (claimed, at work) or would take it in but for their plan, to wait on.
    files: the shared files, for the message."""
    mine = ev.get('touches') or []
    if not mine:
        return None, [], []
    skip = _lineage(items, ev.get('parent'), instance)
    # R15225 -> R15489: a card that cannot finish before one of `skip` (it holds on it, board_cycle.holds) is no
    # target: those hold the new card (its ancestors through their children, the poster's held cards through
    # their follow-ups), so folding it in or putting it --after closes a cycle (R15007/R15008 into R14498)
    held = {s: [board_cycle.NEW] for s in skip}
    plan = board_cycle.plan_of_new(items, ev)
    fold, after, files = None, [], []
    for it in sorted(items.values(), key=lambda i: i.get('seq') or 0):
        if it['id'] in skip or it.get('to') != ev['to'] or it.get('kind') not in ('request', 'incident'):
            continue
        if it.get('state') not in ('open', 'claimed') or it.get('waiting') or it.get('folded_into'):
            continue
        both = shared(mine, touches_of(it))
        if not both or board_cycle.cycle(items, board_cycle.NEW, [it['id']], held, plan):
            continue
        if it['state'] == 'claimed':
            after.append(it['id'])
        elif not _foldable(it, ev, system_posters):
            continue
        elif plan_of(items, it['id']) != plan:
            after.append(it['id'])
        elif fold is None:
            fold = it['id']
        else:
            continue
        files += [f for f in both if f not in files]
    if fold:   # the card it joins waits on the started ones too (fold() adds them to its after)
        held[board_cycle.NEW] = [fold]     # and never on a card that itself waits on the one it joins (R16676)
        after = [a for a in after if a not in (items[fold].get('after') or [])
                 and not board_cycle.cycle(items, fold, [a], held, plan)]
    return fold, after, files


def _foldable(it, ev, system_posters):
    """An open card the new one may be merged into: a plain worker / person card (no type, not the daemon's),
    with the same authorization and owner, so the merged ask is worked under the same terms."""
    if it.get('type') or ev.get('type') or (it.get('from') in system_posters and not it.get('poster')):
        return False
    return ((it.get('modify') or False) == (ev.get('modify') or False) and bool(it.get('discuss')) == bool(ev.get('discuss'))
            and (it.get('assignee') or None) == (ev.get('assignee') or None)
            and bool(it.get('host_run')) == bool(ev.get('host_run')))     # R16744: worked by the same machine


def eligible(ev, frm, instance, hands_over, human, system_posters=('daemon', 'reconcile')):
    """The new card is compared at all: work for a workload (not a question to the user, not FYI), not a
    hand-over of an answer, not one of the daemon's own typed / system cards."""
    if ev.get('kind') not in ('request', 'incident') or ev.get('to') in human or ev.get('to') == '*':
        return False
    if hands_over or ev.get('options') or ev.get('type'):
        return False
    return not (frm in system_posters and not instance)


def fold_body(title, body, new_id, files):
    """What the card it joins gets appended to its body."""
    head = TEXT('fold.head', card=new_id, files=", ".join(files), title=title)
    return f'\n\n{head}\n{body}'.rstrip()


def fold_note(target, files):
    return TEXT('fold.note', target=target, files=", ".join(files))


def overlap_hint(ev):
    """What `ab post` prints when the board placed the card by its files (None: placed as asked)."""
    if ev.get('folded_into'):
        t = ev['folded_into']
        return TEXT('hint.merged', card=ev["id"], files=", ".join(ev.get("fold_files") or []), target=t)
    o = ev.get('after_overlap')
    if o:
        return TEXT('hint.waits', card=ev["id"], files=", ".join(o["files"]), others=", ".join(o["ids"]))
    return None


def fold_into(items, owned, snap, e):
    """Board.fold, for a post event with `folded_into`: the new card is parked on `after:<target>` (held by its
    workload, no instance, like a card after `ab wait`), and the target card gets its ask appended to its body,
    its files, and the started cards the new one had to wait on (`fold_after`)."""
    new, tid = items[e['id']], e['folded_into']
    files = list(e.get('fold_files') or [])
    new.update(state='claimed', by=e['to'], claim_t=e['t'], last_claim_t=e['t'], folded_into=tid)
    new['waiting'] = {'on': [f'after:{tid}'], 'note': fold_note(tid, files), 'commit': None, 't': e['t'],
                      'instance': None, 'resolved': {}, 'deadline_s': None, 'resume': False, 'recheck': None}
    if tid not in items:
        return
    if tid in snap and tid not in owned:     # own a copy before writing (as fold does for its own events)
        items[tid] = dict(json.loads(json.dumps(snap[tid])), children=items[tid].get('children') or [])
        owned.add(tid)
    t = items[tid]
    t['updated'] = e['seq']      # R21363: see Board._replay own
    t['body'] = (t.get('body') or '') + fold_body(e.get('title'), e.get('body'), e['id'], files)
    t['folded'] = list(t.get('folded') or []) + [e['id']]
    t['touches'] = list(dict.fromkeys(touches_of(t) + list(e.get('touches') or [])))
    if e.get('fold_after'):
        t['after'] = list(dict.fromkeys(list(t.get('after') or []) + list(e['fold_after'])))
