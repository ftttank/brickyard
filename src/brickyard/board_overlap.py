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

Never compared: the poster's own items and their ancestors (a part must not wait on the card that waits on its
parts), cards parked in a wait (their own change is delivered or not started; their children are compared),
and the daemon's / reconcile's own cards and typed cards as fold targets (merge repairs and the like run alone).
"""
import json
import re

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
    (same modify / discuss / assignee, a plain worker or person card), else None. after_ids: started cards it
    shares a file with (claimed, at work), to wait on. files: the shared files, for the message."""
    mine = ev.get('touches') or []
    if not mine:
        return None, [], []
    skip = _lineage(items, ev.get('parent'), instance)
    fold, after, files = None, [], []
    for it in sorted(items.values(), key=lambda i: i.get('seq') or 0):
        if it['id'] in skip or it.get('to') != ev['to'] or it.get('kind') not in ('request', 'incident'):
            continue
        if it.get('state') not in ('open', 'claimed') or it.get('waiting') or it.get('folded_into'):
            continue
        both = shared(mine, touches_of(it))
        if not both:
            continue
        if it['state'] == 'claimed':
            after.append(it['id'])
        elif fold is None and _foldable(it, ev, system_posters):
            fold = it['id']
        else:
            continue
        files += [f for f in both if f not in files]
    if fold:   # the card it joins waits on the started ones too (fold() adds them to its after)
        after = [a for a in after if a not in (items[fold].get('after') or [])]
    return fold, after, files


def _foldable(it, ev, system_posters):
    """An open card the new one may be merged into: a plain worker / person card (no type, not the daemon's),
    with the same authorization and owner, so the merged ask is worked under the same terms."""
    if it.get('type') or ev.get('type') or (it.get('from') in system_posters and not it.get('poster')):
        return False
    return (bool(it.get('modify')) == bool(ev.get('modify')) and bool(it.get('discuss')) == bool(ev.get('discuss'))
            and (it.get('assignee') or None) == (ev.get('assignee') or None))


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
    head = f'--- {new_id} merged into this card (R13176: it changes the same {", ".join(files)}): {title}'
    return f'\n\n{head}\n{body}'.rstrip()


def fold_note(target, files):
    return (f'merged into {target}: both change {", ".join(files)}, so {target} does both (R13176); this card '
            f'closes when {target} is done and landed; its result is on {target}.')


def overlap_hint(ev):
    """What `ab post` prints when the board placed the card by its files (None: placed as asked)."""
    if ev.get('folded_into'):
        t = ev['folded_into']
        return (f'{ev["id"]} changes the same {", ".join(ev.get("fold_files") or [])} as {t}, which has not '
                f'started: it is merged into {t} (its ask is appended to {t}\'s body, R13176) and closes when {t} '
                f'is done and landed. Nothing to do for it; if it belongs to your task, wait on it as on any part. '
                f'Wrong merge (it does not change those files): cancel it and post again with `--touches <its files>`.')
    o = ev.get('after_overlap')
    if o:
        return (f'{ev["id"]} changes the same {", ".join(o["files"])} as {", ".join(o["ids"])}, already started: '
                f'it waits (--after) until that has landed, then starts on top of it (R13183).')
    return None


def fold_into(items, owned, snap, e):
    """Board.fold, for a post event with `folded_into`: the new card is parked on `after:<target>` (held by its
    workload, no instance, like a card after `ab wait`), and the target card gets its ask appended to its body,
    its files, and the started cards the new one had to wait on (`fold_after`)."""
    new, tid = items[e['id']], e['folded_into']
    files = list(e.get('fold_files') or [])
    new.update(state='claimed', by=e['to'], claim_t=e['t'], last_claim_t=e['t'], folded_into=tid)
    new['waiting'] = {'on': [f'after:{tid}'], 'note': fold_note(tid, files), 'commit': None, 't': e['t'],
                      'instance': None, 'resolved': {}, 'deadline_s': None, 'resume': False, 'count_pattern': None}
    if tid not in items:
        return
    if tid in snap and tid not in owned:     # own a copy before writing (as fold does for its own events)
        items[tid] = dict(json.loads(json.dumps(snap[tid])), children=items[tid].get('children') or [])
        owned.add(tid)
    t = items[tid]
    t['body'] = (t.get('body') or '') + fold_body(e.get('title'), e.get('body'), e['id'], files)
    t['folded'] = list(t.get('folded') or []) + [e['id']]
    t['touches'] = list(dict.fromkeys(touches_of(t) + list(e.get('touches') or [])))
    if e.get('fold_after'):
        t['after'] = list(dict.fromkeys(list(t.get('after') or []) + list(e['fold_after'])))
