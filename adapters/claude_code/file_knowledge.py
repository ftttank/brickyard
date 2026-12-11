"""R3406 (R3393 suggestion B, approved in R3403): when a daemon instance Reads / Edits / Writes a code file, name the
knowledge entries about that file (file name + title) in the hook's additionalContext: the same entries
`ab plan knowledge find <plan> <repo>:<path>` lists, without the instance having to run it. Called from
action_rules_hook.decide on PostToolUse (one hook process per call, not two).

- Which entries (R4423, tightened after R3433's audit: 9 entries per instance, 6% opened): `anchor:` on the whole
  file (or a directory above it), all of them; an entry anchored on a symbol of it (`<file>#sym`) or only
  `watch:`ing it, only when its knowhints score for the instance's item is >= HOOK_MIN (the daemon writes the
  scores to `<state>/<instance>.scores.json` when it starts the instance; without that file none of these are
  named), watching ones at most WATCH_MAX per call. The others are given as one count line with the `find`
  command, once per file and instance.
- Once per instance and entry: the names already shown sit in `<state>/<instance>.seen` (one per line). An entry
  shown for one file is not shown again for another.
- Nothing to say (a file in no mapped repo, a plan/knowledge file, no entry, all shown) -> None.
- Fast: the entries' anchors/watches/titles and the repo map are cached in `<state>/index.json`, rebuilt when an
  entry file is added, removed or modified (names + mtimes) or the cache is older than REPO_TTL (the repo map comes
  from policy.json). A call then costs one listdir + stat of knowledge/.
- The state dir is `$AB_RUNTIME_DIR/knowledge-hook` (else `<$AB_FAMILY_DIR>/_runtime/knowledge-hook`, else the
  system temp dir). Any error -> None: this hook never blocks a tool call (the caller also swallows exceptions).
"""
import json
import os
import tempfile
import time

TOOLS = ('Read', 'Edit', 'Write', 'MultiEdit')
WATCH_MAX = 3           # of the watching entries over the bar, per call
HOOK_MIN = 0.15         # = knowhints.HOOK_MIN (kept here so the hook imports no matcher on the hot path)
REPO_TTL = 600          # seconds: policy.json (repo map) changes rarely
# R13998-1 (check on use): an entry with a stale mark that still holds is tagged '(stale)', and this line follows
STALE_NOTE = ('(stale): a commit touched its anchor since it was stamped. If you read that code this turn, compare '
              'the entry with it sentence by sentence: still right, stamp it; wrong, rewrite it (then stamp and '
              'commit it as the knowledge rules say). Did not read that code: leave it, rely on it with care.')


def state_dir(env):
    rt = env.get('AB_RUNTIME_DIR')
    if not rt and env.get('AB_FAMILY_DIR'):
        rt = os.path.join(env['AB_FAMILY_DIR'], '_runtime')
    return os.path.join(rt or tempfile.gettempdir(), 'knowledge-hook')


def knowledge_plan(env):
    """The first of $AB_PLAN_DIR / $AB_FAMILY_DIR that has a knowledge/ dir (R9083-2: in the plan folder or in
    <Code repo>/.brickyard, brickyard.knowledge.knowledge_dir), or None."""
    from brickyard import knowledge as kn
    for k in ('AB_PLAN_DIR', 'AB_FAMILY_DIR'):
        d = env.get(k)
        if d and kn.knowledge_dir(d):
            return d
    return None


def _signature(kdir):
    out = []
    for n in sorted(os.listdir(kdir)):
        if n.endswith('.md') and n[0] not in '_.':
            try:
                out.append([n, os.stat(os.path.join(kdir, n)).st_mtime_ns])
            except OSError:
                pass
    return out


def _build(plan_dir, kdir, sig):
    from brickyard import knowledge as kn
    from brickyard.frontmatter import front_matter
    entries = []
    for n, _ in sig:
        try:
            with open(os.path.join(kdir, n), encoding='utf-8', errors='replace') as fh:
                fm = front_matter(fh.read())
        except OSError:
            continue
        if not fm:
            continue
        a = fm.get('anchor')
        anchor = kn.norm_anchor(a) if isinstance(a, str) and a.strip() else ''
        watch = [kn.norm_anchor(w) for w in kn.as_list(fm.get('watch'))]
        t = fm.get('title')
        entries.append([n, str(t).strip() if t else '', anchor, watch])
    return {'sig': sig, 'at': time.time(), 'repos': kn.repos(plan_dir), 'entries': entries}


def index(plan_dir, sd):
    """-> the cached index of the plan's entries, rebuilt when knowledge/ changed or the cache is old."""
    from brickyard import knowledge as kn
    kdir = kn.knowledge_dir(plan_dir)
    sig = _signature(kdir)
    path = os.path.join(sd, 'index.json')
    key = os.path.normcase(os.path.abspath(plan_dir))
    try:
        with open(path, encoding='utf-8') as fh:
            ix = json.load(fh)
        if ix.get('plan') == key and ix.get('sig') == sig and time.time() - ix.get('at', 0) < REPO_TTL:
            return ix
    except (OSError, ValueError, AttributeError):
        pass
    ix = _build(plan_dir, kdir, sig)
    ix['plan'] = key
    try:
        os.makedirs(sd, exist_ok=True)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(ix, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass
    return ix


def matches(ix, target):
    """-> ([(name, title)] anchored on target as a whole (file or directory above it), [(name, title)] anchored
    on a symbol of it (`file#sym`), [(name, title)] watching it), each in file-name order."""
    from brickyard import knowledge as kn
    whole, symbol, watching = [], [], []
    for n, title, anchor, watch in ix['entries']:
        if anchor and kn.covers(anchor, target) == 'covers':
            (symbol if '#' in anchor else whole).append((n, title))
        elif any(kn.covers(w, target) == 'covers' for w in watch):
            watching.append((n, title))
    return whole, symbol, watching


def _scores(sd, inst):
    """R4423: {entry: score} for the instance's item, written by the daemon at its start (knowhints.save_scores);
    None when there is none (an instance that claimed its item itself, or not started by the daemon)."""
    try:
        with open(os.path.join(sd, f'{inst}.scores.json'), encoding='utf-8') as fh:
            s = json.load(fh).get('scores')
        return s if isinstance(s, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def _seen(sd, inst):
    try:
        with open(os.path.join(sd, f'{inst}.seen'), encoding='utf-8') as fh:
            return {ln.strip() for ln in fh if ln.strip()}
    except OSError:
        return set()


def _mark(sd, inst, names):
    try:
        os.makedirs(sd, exist_ok=True)
        with open(os.path.join(sd, f'{inst}.seen'), 'a', encoding='utf-8') as fh:
            fh.write(''.join(n + '\n' for n in names))
    except OSError:
        pass


def _rechecks(sd, inst):
    """R9911: the instance's map of pending rechecks by file (brickyard.recheckfiles.save, written by the daemon
    at its start), or None."""
    try:
        with open(os.path.join(sd, f'{inst}.rechecks.json'), encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and isinstance(d.get('files'), dict) else None
    except (OSError, ValueError):
        return None


def recheck_lines(rm, target, seen):
    """R9911 (R9902 step 2): -> ([lines], [seen keys]) naming the pending rechecks whose card's commits touched
    `target`, each once per instance (key `recheck:<id>`)."""
    rows = [r for r in (rm.get('files') or {}).get(target) or () if f'recheck:{r.get("id")}' not in seen]
    if not rows:
        return [], []
    lines = [f'[brickyard] Pending recheck on {target}: the card below changed this file and closed; the daemon '
             f'will post a recheck card that judges that change by its old result. If your change makes what it '
             f'counts meaningless, withdraw it (`ab recheck cancel <id> --reason "<why>"`); if it still means '
             f'something but you change its premise, say so in your result (name the card):']
    for r in rows:
        on = f' [{", ".join(r.get("on") or [])}]' if r.get('on') else ''
        lines.append(f'- {r.get("id")} ({r.get("title") or ""}){on}: counts "{r.get("recheck") or ""}"')
    return lines, [f'recheck:{r.get("id")}' for r in rows]


def context(data, env, sd=None):
    """Hook input -> the additionalContext text naming the entries (and, R9911, the pending rechecks) on the file
    just read/edited, or None."""
    if data.get('hook_event_name') != 'PostToolUse' or data.get('tool_name') not in TOOLS:
        return None
    path = (data.get('tool_input') or {}).get('file_path') or ''
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(data.get('cwd') or os.getcwd(), path)
    sd = sd or state_dir(env)
    inst = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in
                   (env.get('AB_INSTANCE') or data.get('session_id') or 'anon'))[:100]
    from brickyard import knowledge as kn
    rm = _rechecks(sd, inst)
    seen = None
    rlines = []
    if rm:
        t = kn.path_to_anchor(path, rm.get('repos') or {})
        if t:
            seen = _seen(sd, inst)
            rlines, keys = recheck_lines(rm, t, seen)
            if keys:
                _mark(sd, inst, keys)
    kt = _knowledge(path, env, sd, inst, seen)
    parts = [x for x in (kt, '\n'.join(rlines)) if x]
    return '\n'.join(parts) if parts else None


def _stale(plan, kd, names):
    """R13998-1: -> the ones of `names` whose stale mark still holds (read fresh: marks are runtime state, not in
    the cached index). Never raises."""
    from brickyard import knowledge as kn
    try:
        marks = kn.read_marks(plan)
        return {n for n in names if n in (marks.get('stale') or {})
                and kn.stale_mark(marks, n, kn.entry_as_of(os.path.join(kd, n)))}
    except Exception:
        return set()


def _knowledge(path, env, sd, inst, seen=None):
    """-> the lines naming the knowledge entries on `path` (absolute) as one text, or None."""
    plan = knowledge_plan(env)
    if not plan:
        return None
    ix = index(plan, sd)
    from brickyard import knowledge as kn
    target = kn.path_to_anchor(path, ix.get('repos') or {})
    if not target:
        return None
    whole, symbol, watching = matches(ix, target)
    seen = _seen(sd, inst) if seen is None else seen
    sc = _scores(sd, inst)
    fits = lambda e: sc is not None and sc.get(e[0], 0) >= HOOK_MIN    # noqa: E731
    a_new = [e for e in whole if e[0] not in seen]
    s_new = [e for e in symbol if e[0] not in seen and fits(e)]
    w_new = [e for e in watching if e[0] not in seen and fits(e)][:WATCH_MAX]
    shown = {n for n, _ in a_new + s_new + w_new}
    rest = [e for e in symbol + watching if e[0] not in seen and e[0] not in shown]
    count_key = f'#{target}'      # the count line: once per file and instance, not on every touch
    more = len(rest) if rest and count_key not in seen else 0
    if not shown and not more:
        return None
    _mark(sd, inst, sorted(shown) + ([count_key] if more else []))
    p = plan.replace('\\', '/').rstrip('/')
    kd = kn.knowledge_dir(plan).replace('\\', '/').rstrip('/')     # R9083-2: plan folder or <repo>/.brickyard
    lines = [f'[brickyard] Knowledge entries on {target} (files under {kd}/; each named once per '
             f'instance; read the ones that fit):']
    st = _stale(plan, kd, shown)
    tag = lambda n: '  (stale)' if n in st else ''      # noqa: E731  R13998-1: as knowhints.STALE_TAG
    lines += [f'- {n} — {t}{tag(n)}' for n, t in a_new + s_new]
    lines += [f'- {n} (watches it) — {t}{tag(n)}' for n, t in w_new]
    if st:
        lines.append(STALE_NOTE)
    if more:
        lines.append(f'- {more} more on parts of it or watching it, not matching your task: '
                     f'`ab plan knowledge find "{p}" {target}`')
    return '\n'.join(lines)
