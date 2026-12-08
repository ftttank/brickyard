"""Did instances use the knowledge entries they were shown? Read-only audit of instance transcripts (R3433).

`ab plan knowledge audit <plan_dir>` reads the `*.jsonl` transcripts of the daemon's instances (by default
`<root>/<slug of the plan's parent dir>/`, root = the default runtime adapter's memory_snapshot_root(), the
folder its product keeps per-project sessions in; the core names no product) and, per instance, collects:
  - strong: entries the start brief listed under "Knowledge entries that may bear on it" (knowhints.related hints)
  - weak:   entries listed under "Weaker matches, titles only:" (R3403)
  - hook:   entries the PostToolUse file_knowledge hook named (R3406; attachment `hook_additional_context`)
  - read:   knowledge/*.md the instance opened (Read tool, or cat/sed/head/Get-Content in a shell command, or the
            Grep tool on one entry, or Grep in content mode whose result showed the entry: R5626)
  - edited: knowledge/*.md it changed (Edit/Write/MultiEdit)
  - finds:  `knowledge find` / `knowledge list` calls it ran itself
  - greps:  searches of knowledge/ (Grep tool on the dir or a wider path whose result named an entry; shell grep/rg/
            Select-String naming the dir) (R5626)
  - consulted: entries read for reference rather than rewritten (see consulted()); precision on these measures
            the matching, plain precision mixes in end-of-turn write-back (R5597)
A tool call logged twice (same tool_use id) counts once.
Instances are split into two groups: briefs written before the R3403 brief ("best first" not in the heading)
and after; `since` (ISO time) splits on the transcript's first timestamp instead.

Metrics per group (summarize): precision = listed entries the instance opened or edited / listed entries
(per source); recall = entries it opened or edited that were listed before it touched them (brief, or hook
earlier in the turn) / entries it opened or edited, leaving out entries it created (first touched by Write).
Writes nothing; calls no model.
Limits: a brief with weaker matches but no strong ones prints them without the "Weaker matches" line, so they
count as strong; shell reads are found by the knowledge path in a cat/sed/grep/... command.
"""
import glob
import json
import os
import re
import time
from datetime import datetime, timezone


HEAD = 'Knowledge entries that may bear on it'
NEW_HEAD = 'best first'            # R3403's heading; older briefs lack it
WEAK = 'Weaker matches, titles only:'
HOOK = 'Knowledge entries on '
WATCH_MARK = '(watches it)'        # the hook's mark on an entry that only watches the file (vs anchored on it)
ENTRY_RE = re.compile(r'^- ([\w.\-]+\.md)\b')
SHELL_READ_RE = re.compile(r'\b(?:cat|sed|head|tail|less|more|Get-Content|type|grep|rg)\b')
FIND_RE = re.compile(r'\bknowledge\s+(?:find|list)\b')
SHELL_GREP_RE = re.compile(r'\b(?:grep|rg|Select-String|findstr)\b')


def default_root():
    """The default adapter's per-project session folder (Runtime.memory_snapshot_root), or None."""
    try:
        from .daemon.policy import default_runtime, REPO
        from .runtime import load_runtime
        d = default_runtime()
        if not d:
            return None
        fn = getattr(load_runtime(d['adapter'], d['options'], base_dir=REPO), 'memory_snapshot_root', None)
        return fn() if callable(fn) else None
    except Exception:
        return None


def transcripts_dir(plan_dir, root=None):
    """<root>/<cwd with non-alphanumerics as '-'>: the daemon starts instances in the plan's parent directory."""
    root = root or default_root()
    if not root:
        return None
    parent = os.path.dirname(os.path.abspath(plan_dir).rstrip('\\/'))
    return os.path.join(os.path.expanduser(root), re.sub(r'[^A-Za-z0-9]', '-', parent))


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text')
    return ''


def brief_lists(brief):
    """-> (strong, weak, new_format) from a start brief's knowledge section ([] when it has none)."""
    m = re.search(r'^' + re.escape(HEAD), brief, re.M)    # at a line start: an item body may quote the heading
    if not m:
        return [], [], False
    head_line, _, rest = brief[m.start():].partition('\n')
    strong, weak, cur = [], [], None
    cur = strong
    for ln in rest.split('\n'):
        if ln.strip() == WEAK:
            cur = weak
            continue
        m = ENTRY_RE.match(ln)
        if not m:
            break
        cur.append(m.group(1))
    return strong, weak, NEW_HEAD in head_line


def _know_name(path, kdir):
    """knowledge/<name>.md under this plan's knowledge dir -> name, else None."""
    p = (path or '').replace('\\', '/')
    if not p.lower().startswith(kdir.lower()):
        return None
    rest = p[len(kdir):].lstrip('/')
    return rest if rest.endswith('.md') and '/' not in rest else None


def _shell_reads(cmd, kdir):
    if not SHELL_READ_RE.search(cmd or ''):
        return []
    c = (cmd or '').replace('\\', '/')
    return re.findall(re.escape(kdir) + r'/?([\w.\-]+\.md)', c, re.I)


PRECLAIM_MARK = 'already claimed for you by the daemon'   # start-item's heading in the first message


def _is_daemon_instance(first, plan, path):
    """A daemon instance of this plan? Before R4334 the whole brief (daemon line + plan path) was the first
    message; since then the rules sit in the system prompt (not in the transcript) and the first message is
    the item: it counts when the item heading is there and either the plan path is in it or the daemon wrote
    a hook score file for this session (<plan>/_runtime/knowledge-hook/<session>.scores.json, R4423)."""
    text = first.replace('\\', '/')
    if 'started by the brickyard daemon' in first:
        return plan in text
    if PRECLAIM_MARK not in first:
        return False
    if plan in text:
        return True
    sid = os.path.splitext(os.path.basename(path))[0]
    return os.path.exists(os.path.join(plan, '_runtime', 'knowledge-hook', sid + '.scores.json'))


CONTENT_MODE = 'content'           # Grep tool output_mode that prints the matching lines (the default lists files)


def _grep_scope(inp, kdir):
    """Grep tool input -> ('entry', name) when its path is one entry, ('dir', None) when the path is the knowledge
    dir (or a folder in it), else (None, None)."""
    p = (inp.get('path') or '').replace('\\', '/').rstrip('/')
    n = _know_name(p, kdir)
    if n:
        return 'entry', n
    if p and p.lower() == kdir.lower().rstrip('/'):
        return 'dir', None
    return None, None


def _result_entries(text, plan_dir):
    """Entry names in a Grep tool result: paths ending in <plan name>/knowledge/<x>.md (absolute, or relative to the
    instance's cwd, the plan's parent), so another plan's knowledge/ does not count."""
    base = re.escape(os.path.basename(os.path.abspath(plan_dir).rstrip('\\/')))
    pat = r'(?:^|[\\/\s"\'])' + base + r'[\\/]knowledge[\\/]([\w.\-]+\.md)\b'
    return list(dict.fromkeys(re.findall(pat, text or '', re.M | re.I)))


def consulted(rec):
    """R5626: entries read for reference, not as part of rewriting them: read and never edited, or first read before
    the instance's first edit of a file outside knowledge/ (its own work starts there). Step 8 of the start rules
    has instances update entries at the end, and Edit needs a Read first, so a read then edit with no code edit in
    between counts as write-back. A lower bound for cards that change no file (questions): an entry read at the
    start and updated at the end counts as write-back there."""
    ce = rec.get('code_edit')
    rs = rec.get('read_step', {})
    return [n for n in rec['read'] if n not in rec['created']
            and (n not in rec['edited'] or (ce is not None and rs.get(n, ce) < ce))]


def parse(path, plan_dir):
    """One transcript -> per-instance record, or None when it is not a daemon instance of this plan."""
    from . import knowledge as kn     # R9083-2: the entries' folder now (the knowledge repository or the plan folder)
    kdir = os.path.join(os.path.abspath(kn.home(plan_dir)), 'knowledge').replace('\\', '/')
    plan = os.path.abspath(plan_dir).replace('\\', '/').rstrip('/') + '/'
    scratch = plan + '_scratch/'
    rec = None
    listed = {}            # name -> source that listed it first ('strong' / 'weak' / 'hook')
    step = 0               # tool calls so far: orders code-file opens against entry touches
    seen = set()           # tool_use ids: one call can be logged twice in a transcript (R5597)
    pending = {}           # Grep tool_use id -> step, for its result (which entries it showed)

    def touch(names, kind, at):
        for n in names:
            if not n:
                continue
            if n not in rec[kind]:
                rec[kind].append(n)
            if kind == 'read':
                rec['read_step'].setdefault(n, at)
            if n in rec['touched_listed'] or n in rec['touched_unlisted'] or n in rec['created']:
                continue
            rec['touch_step'][n] = at
            (rec['touched_listed'] if n in listed else rec['touched_unlisted']).append(n)
            if n in listed:
                rec['touched_by'][n] = listed[n]

    try:
        fh = open(path, encoding='utf-8', errors='replace')
    except OSError:
        return None
    with fh:
        for line in fh:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            t = ev.get('type')
            if rec is None:
                if t != 'user' or ev.get('isSidechain'):
                    continue
                brief = _text((ev.get('message') or {}).get('content'))
                if not _is_daemon_instance(brief, plan, path):
                    return None
                strong, weak, new = brief_lists(brief)
                rec = {'file': os.path.basename(path), 'time': ev.get('timestamp') or '', 'new': new,
                       'item': item_id(brief), 'maint': is_upkeep(brief),
                       'strong': strong, 'weak': weak, 'hook': [], 'hook_watch': [], 'read': [], 'edited': [], 'finds': 0,
                       'created': [], 'touched_listed': [], 'touched_unlisted': [], 'touched_by': {},
                       'code': [], 'touch_step': {}, 'greps': 0, 'read_step': {}, 'code_edit': None}
                for n in strong:
                    listed.setdefault(n, 'strong')
                for n in weak:
                    listed.setdefault(n, 'weak')
                continue
            if t == 'user' and pending:      # a Grep result: which entries it showed (R5626)
                content = (ev.get('message') or {}).get('content')
                for c in content if isinstance(content, list) else ():
                    if isinstance(c, dict) and c.get('type') == 'tool_result' and c.get('tool_use_id') in pending:
                        at, mode, scope = pending.pop(c['tool_use_id'])
                        found = _result_entries(_text(c.get('content')), plan_dir)
                        if found and scope is None:
                            rec['greps'] += 1          # a wider search that hit this plan's knowledge/
                        if mode == CONTENT_MODE:
                            touch(found, 'read', at)
                continue
            if t == 'attachment':
                a = ev.get('attachment') or {}
                if a.get('type') == 'hook_additional_context':
                    for c in a.get('content') or []:
                        if isinstance(c, str) and HOOK in c:
                            for ln in c.split('\n'):
                                m = ENTRY_RE.match(ln.strip())
                                if m and m.group(1) not in rec['hook']:
                                    rec['hook'].append(m.group(1))
                                    watch = WATCH_MARK in ln
                                    if watch:
                                        rec['hook_watch'].append(m.group(1))
                                    listed.setdefault(m.group(1), 'hook_watch' if watch else 'hook')
                continue
            if t != 'assistant' or ev.get('isSidechain'):
                continue
            for c in (ev.get('message') or {}).get('content') or []:
                if not isinstance(c, dict) or c.get('type') != 'tool_use':
                    continue
                name, inp = c.get('name'), c.get('input') or {}
                if c.get('id'):
                    if c['id'] in seen:
                        continue
                    seen.add(c['id'])
                touched, kind = [], None
                step += 1
                fp = inp.get('file_path') if name in ('Read', 'Edit', 'MultiEdit', 'Write') else None
                if fp and not _know_name(fp, kdir) and not any(p == fp for p, _s in rec['code']):
                    rec['code'].append([fp, step])        # a file the hook could have spoken on (R5548)
                if (fp and name != 'Read' and rec['code_edit'] is None and not _know_name(fp, kdir)
                        and not fp.replace('\\', '/').lower().startswith(scratch.lower())):
                    rec['code_edit'] = step               # its own work starts: later entry reads are write-back
                if name == 'Grep':                        # R5626: the search tool instances are told to prefer
                    scope, n = _grep_scope(inp, kdir)
                    mode = inp.get('output_mode') or 'files_with_matches'
                    if scope == 'entry':
                        touched, kind = [n], 'read'       # one entry searched: its text was the target
                    elif scope == 'dir':
                        rec['greps'] += 1
                    if scope != 'entry' and c.get('id'):
                        pending[c['id']] = (step, mode, scope)
                elif name == 'Read':
                    touched, kind = [_know_name(inp.get('file_path'), kdir)], 'read'
                elif name == 'Write':
                    n = _know_name(inp.get('file_path'), kdir)
                    if n and n not in rec['read'] and n not in rec['edited']:
                        rec['created'].append(n)      # a new entry: nothing could have listed it
                    touched, kind = [n], 'edited'
                elif name in ('Edit', 'MultiEdit'):
                    touched, kind = [_know_name(inp.get('file_path'), kdir)], 'edited'
                elif name in ('Bash', 'PowerShell'):
                    cmd = inp.get('command') or ''
                    rec['finds'] += len(FIND_RE.findall(cmd))
                    touched, kind = _shell_reads(cmd, kdir), 'read'
                    if (not touched and SHELL_GREP_RE.search(cmd)
                            and kdir.lower() in cmd.replace('\\', '/').lower()):
                        rec['greps'] += 1                 # grep/rg/Select-String over the knowledge dir
                touch(touched, kind, step)
    if rec is not None:
        rec['consulted'] = consulted(rec)
    return rec


def collect(plan_dir, tdir=None):
    tdir = tdir or transcripts_dir(plan_dir)
    out = []
    if not tdir:
        return out
    for p in sorted(glob.glob(os.path.join(tdir, '*.jsonl'))):
        r = parse(p, plan_dir)
        if r:
            out.append(r)
    return out


USAGE_CACHE = 'knowledge-usage.json'      # under <plan>/_runtime/


def usage(plan_dir, now, days=30, tdir=None, cache_path=None, budget=None):
    """R6642 -> ([{'file', 'time', 'item', 'listed', 'used'}], complete) for the daemon instances of this plan whose
    transcript started in the last `days` days: listed = entries the brief or the file hook named, used = entries
    the instance opened or edited. A transcript last written before the window is skipped unread. Each parse is
    cached in <plan>/_runtime/knowledge-usage.json under the file's size and mtime, so a later call reads only new
    or grown transcripts (a full parse of ~1100 instances took ~10 s). budget (seconds): stop parsing when spent;
    complete is False then (also when no transcript folder is known), and the next call goes on from the cache."""
    tdir = tdir or transcripts_dir(plan_dir)
    if not tdir or not os.path.isdir(tdir):
        return [], False
    cache_path = cache_path or os.path.join(plan_dir, '_runtime', USAGE_CACHE)
    try:
        with open(cache_path, encoding='utf-8') as fh:
            cache = json.load(fh)
        cache = cache if isinstance(cache, dict) else {}
    except (OSError, ValueError):
        cache = {}
    start = datetime.fromtimestamp(now - days * 86400, timezone.utc)
    t0 = time.monotonic()
    out, keep, complete, dirty = [], {}, True, False
    for p in sorted(glob.glob(os.path.join(tdir, '*.jsonl'))):
        try:
            s = os.stat(p)
        except OSError:
            continue
        if s.st_mtime < now - days * 86400:
            continue
        name, key = os.path.basename(p), f'{s.st_size}:{s.st_mtime_ns}'
        c = cache.get(name)
        if not (isinstance(c, dict) and c.get('k') == key):
            if budget is not None and time.monotonic() - t0 > budget:
                complete = False
                continue
            r = parse(p, plan_dir)
            c = {'k': key, 'r': None if r is None or r.get('maint') else {    # upkeep instances: is_upkeep
                'time': r['time'], 'item': r.get('item'),
                'listed': list(dict.fromkeys(r['strong'] + r['weak'] + r['hook'])),
                'used': list(dict.fromkeys(r['read'] + r['edited']))}}
            dirty = True
        keep[name] = c
        r = c.get('r')
        if r and _utc(r.get('time')) >= start:
            out.append(dict(r, file=name))
    if dirty or len(keep) != len(cache):
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path + '.tmp', 'w', encoding='utf-8') as fh:
                json.dump(keep, fh)
            os.replace(cache_path + '.tmp', cache_path)
        except OSError:
            pass
    return out, complete


def _ratio(a, b):
    return (a / b) if b else None


def anchors(plan_dir):
    """-> {entry name: its anchor as written} of the plan's knowledge entries (today's, not the instance's)."""
    from .frontmatter import front_matter
    from . import knowledge as kn
    kdir = os.path.join(kn.home(plan_dir), 'knowledge')
    out = {}
    for n in os.listdir(kdir) if os.path.isdir(kdir) else ():
        if n.endswith('.md'):
            try:
                with open(os.path.join(kdir, n), encoding='utf-8', errors='replace') as fh:
                    a = (front_matter(fh.read()) or {}).get('anchor')
            except OSError:
                continue
            out[n] = a.strip() if isinstance(a, str) else ''
    return out


def summarize(recs, anchor_of=None):
    """-> metrics of one group of instance records (see the module doc). anchor_of ({name: anchor}) also splits
    the hook's anchored entries into symbol- and file-anchored ones."""
    n = len(recs)
    s = {'instances': n}
    for src in ('strong', 'weak', 'hook'):
        listed = sum(len(r[src]) for r in recs)
        used = sum(len([x for x in r[src] if x in r['read'] or x in r['edited']]) for r in recs)
        s[src] = {'listed': listed, 'used': used, 'precision': _ratio(used, listed),
                  'per_instance': _ratio(listed, n), 'instances_with': sum(1 for r in recs if r[src])}
    anchored = lambda r: [x for x in r['hook'] if x not in r.get('hook_watch', [])]  # noqa: E731
    kinds = (('anchor', anchored), ('watch', lambda r: r.get('hook_watch', [])))
    if anchor_of:          # anchored entries split by today's anchor: on a symbol (`file#sym`) or the whole file
        kinds += (('symbol', lambda r: [x for x in anchored(r) if '#' in anchor_of.get(x, '')]),
                  ('file', lambda r: [x for x in anchored(r) if '#' not in anchor_of.get(x, '')]))
    for kind, pick in kinds:
        listed = sum(len(pick(r)) for r in recs)
        used = sum(len([x for x in pick(r) if x in r['read'] or x in r['edited']]) for r in recs)
        fresh = lambda r: [x for x in pick(r) if x not in r['strong'] and x not in r['weak']]  # noqa: E731
        f_listed = sum(len(fresh(r)) for r in recs)
        f_used = sum(len([x for x in fresh(r) if x in r['read'] or x in r['edited']]) for r in recs)
        s['hook_' + kind] = {'listed': listed, 'used': used, 'precision': _ratio(used, listed),
                             'fresh': f_listed, 'fresh_used': f_used, 'fresh_precision': _ratio(f_used, f_listed)}
    touched = sum(len(r['touched_listed']) + len(r['touched_unlisted']) for r in recs)
    hit = sum(len(r['touched_listed']) for r in recs)
    s['touched'] = touched
    s['touched_listed'] = hit
    s['recall'] = _ratio(hit, touched)
    s['touched_first_by'] = {k: sum(1 for r in recs for v in r.get('touched_by', {}).values() if v == k)
                             for k in ('strong', 'weak', 'hook', 'hook_watch')}
    s['instances_touching'] = sum(1 for r in recs if r['read'] or r['edited'])
    s['edited'] = sum(len(r['edited']) for r in recs)
    s['created'] = sum(len(r['created']) for r in recs)
    s['finds'] = sum(r['finds'] for r in recs)
    s['finds_per_instance'] = _ratio(s['finds'], n)
    s['instances_finding'] = sum(1 for r in recs if r['finds'])
    s['greps'] = sum(r.get('greps', 0) for r in recs)
    s['greps_per_instance'] = _ratio(s['greps'], n)
    s['instances_grepping'] = sum(1 for r in recs if r.get('greps'))
    # R5626: read for reference (start / mid-work) apart from write-back; only this measures the matching
    con = lambda r: r.get('consulted', [])  # noqa: E731
    s['consulted'] = sum(len(con(r)) for r in recs)
    s['consulted_listed'] = sum(len([x for x in con(r) if x in r['touched_listed']]) for r in recs)
    s['consult_recall'] = _ratio(s['consulted_listed'], s['consulted'])
    s['instances_consulting'] = sum(1 for r in recs if con(r))
    s['writeback'] = sum(len([x for x in r['edited'] if x not in con(r) and x not in r['created']]) for r in recs)
    for src in ('strong', 'weak', 'hook'):
        c = sum(len([x for x in r[src] if x in con(r)]) for r in recs)
        s[src]['consulted'] = c
        s[src]['consult_precision'] = _ratio(c, s[src]['listed'])
    return s


def _utc(ts):
    """ISO time -> aware UTC datetime (no offset = UTC; unparsable = the earliest time)."""
    try:
        d = datetime.fromisoformat((ts or '').replace('Z', '+00:00'))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def split(recs, since=None):
    """-> (before, after): by brief format, or by first timestamp >= since (ISO; any offset, 'Z' = UTC, none =
    UTC). R5542: a '-06:00' since used to be compared as a string against the transcripts' 'Z' times."""
    if since:
        cut = _utc(since)
        return [r for r in recs if _utc(r['time']) < cut], [r for r in recs if _utc(r['time']) >= cut]
    return [r for r in recs if not r['new']], [r for r in recs if r['new']]


ITEM_RE = re.compile(r'^id: (R\d+)\s*$', re.M)
ITEM_ALT_RE = re.compile(r'Your item[^\n]{0,40}?\b(R\d+)\b')


# R6642: upkeep items (reconcile's knowledge reviews, plan trims, Reflect / Wiki playbooks) open entries because
# they maintain them, not because a task needed them; usage leaves their instances out. `manual:wiki` stays for
# the old briefs the audit reads (the Wiki playbook went in R8245).
UPKEEP_RE = re.compile(r'^(?:from: reconcile|type: (?:knowledge-review|plan-trim|plan-budget|manual:reflect|'
                       r'manual:wiki))\s*$', re.M)


def is_upkeep(brief):
    head = (brief or '').split('\n---', 1)[0]      # the item's header lines, not a quoted card in its body
    return bool(UPKEEP_RE.search(head))


def item_id(brief):
    m = ITEM_RE.search(brief or '') or ITEM_ALT_RE.search(brief or '')
    return m.group(1) if m else None


def replay(plan_dir, recs, settings, items=None):
    """What today's matcher would have listed for these instances' items, against what they opened.
    settings: [(related_min, related_head)]. -> [{'min', 'head', 'instances', 'weak', 'weak_used',
    'weak_precision', 'per_instance', 'touched', 'strong_hit', 'recall_strong', 'recall_both'}].
    Today's entries and item text are used, so an entry written later, or reworded by that very instance,
    can be listed: a preliminary estimate, not a record."""
    from . import knowhints as kh
    if items is None:
        from .board import Board
        items = Board(os.path.join(os.path.abspath(plan_dir), '_board')).fold()
    entries = kh.load(plan_dir)
    rows = []
    for r in recs:
        it = items.get(r.get('item') or '')
        if not it:
            continue
        sc = kh.score(plan_dir, it, entries, items=items)
        strong = {n for n, _t in kh.hints(plan_dir, it, rows=sc)}
        rows.append((r, sc, strong))
    out = []
    for lo, head in settings:
        weak = used = touched = s_hit = b_hit = ro_t = ro_s = ro_b = 0
        for r, sc, strong in rows:
            more = [x['name'] for x in sc if x['name'] not in strong and x['score'] >= lo
                    and len(x['shared']) >= kh.RELATED_TERMS and (x['head'] >= head or x['named'])][:kh.RELATED_MAX]
            got = set(r['read']) | set(r['edited'])
            weak += len(more)
            used += len([n for n in more if n in got])
            t = [n for n in r['touched_listed'] + r['touched_unlisted']]
            touched += len(t)
            s_hit += len([n for n in t if n in strong])
            b_hit += len([n for n in t if n in strong or n in more])
            ro = [n for n in t if n not in r['edited']]     # read only: the instance did not reword it
            ro_t += len(ro)
            ro_s += len([n for n in ro if n in strong])
            ro_b += len([n for n in ro if n in strong or n in more])
        n = len(rows)
        out.append({'min': lo, 'head': head, 'instances': n, 'weak': weak, 'weak_used': used,
                    'weak_precision': _ratio(used, weak), 'per_instance': _ratio(weak, n), 'touched': touched,
                    'strong_hit': s_hit, 'recall_strong': _ratio(s_hit, touched), 'recall_both': _ratio(b_hit, touched),
                    'read_only': ro_t, 'ro_strong': _ratio(ro_s, ro_t), 'ro_both': _ratio(ro_b, ro_t)})
    return out


def replay_hook(plan_dir, recs, mins, anchor_of, items=None):
    """R4423: what the hook would have listed had it kept an entry anchored on the whole file always, and one
    anchored on a symbol (`file#sym`) or only watching the file when its knowhints score for the instance's item
    is >= min (min None = drop those). -> [{'min', 'instances', 'listed', 'used', 'precision', 'touched',
    'hit', 'recall'}] over the instances whose item is found. Today's entries and item text: an estimate."""
    from . import knowhints as kh
    if items is None:
        from .board import Board
        items = Board(os.path.join(os.path.abspath(plan_dir), '_board')).fold()
    entries = kh.load(plan_dir)
    rows = []
    for r in recs:
        it = items.get(r.get('item') or '')
        if it:
            rows.append((r, {x['name']: x['score'] for x in kh.score(plan_dir, it, entries, items=items)}))
    out = []
    for lo in mins:
        listed = used = touched = hit = 0
        for r, sc in rows:
            def keep(x):
                if x not in r.get('hook_watch', []) and '#' not in anchor_of.get(x, ''):
                    return True
                return lo is not None and sc.get(x, 0) >= lo
            kept = [x for x in r['hook'] if keep(x)]
            got = set(r['read']) | set(r['edited'])
            listed += len(kept)
            used += len([x for x in kept if x in got])
            t = r['touched_listed'] + r['touched_unlisted']
            touched += len(t)
            hit += len([x for x in r['touched_listed']
                        if not r.get('touched_by', {}).get(x, '').startswith('hook') or keep(x)])
        out.append({'min': lo, 'instances': len(rows), 'listed': listed, 'used': used,
                    'precision': _ratio(used, listed), 'touched': touched, 'hit': hit, 'recall': _ratio(hit, touched)})
    return out


def links(plan_dir):
    """-> {entry name: (normalized anchor or '', [normalized watch paths])} of today's entries."""
    from . import knowledge as kn
    from .frontmatter import front_matter
    kdir = os.path.join(kn.home(plan_dir), 'knowledge')
    out = {}
    for n in os.listdir(kdir) if os.path.isdir(kdir) else ():
        if not n.endswith('.md') or n[0] in '_.':
            continue
        try:
            with open(os.path.join(kdir, n), encoding='utf-8', errors='replace') as fh:
                fm = front_matter(fh.read()) or {}
        except OSError:
            continue
        a = fm.get('anchor')
        out[n] = (kn.norm_anchor(a) if isinstance(a, str) and a.strip() else '',
                  [kn.norm_anchor(w) for w in kn.as_list(fm.get('watch'))])
    return out


def _link_kind(link, target):
    """How the file hook pairs an entry with a file (file_knowledge.matches): 'whole' / 'symbol' / 'watch' / None."""
    from . import knowledge as kn
    anchor, watch = link
    if anchor and kn.covers(anchor, target) == 'covers':
        return 'symbol' if '#' in anchor else 'whole'
    if any(kn.covers(w, target) == 'covers' for w in watch):
        return 'watch'
    return None


def hook_cost(plan_dir, recs, hook_min, mins=(0.10, 0.05, 0.0), link_of=None, repo_map=None, score_dir=None):
    """R5548: what the hook's relevance bar cost in recall, from each instance's own score file (written by the
    daemon at its start) and the code files it opened. For every entry the instance opened/edited unlisted:
    'below' = a code file it had opened before is one the entry is anchored on a symbol of / watches, and its
    score < hook_min (the bar hid it); 'over' = same link, score >= bar (the watch cap or a later score change);
    'whole' = anchored on such a file as a whole (the hook should have named it); 'none' = no file link;
    'no_scores' = no score file (the hook names no symbol/watch entry then). Also, per lower bar m in mins: the
    extra entries the hook would have named (symbol/watch, m <= score < hook_min, ignoring the watch cap), how many
    of them were opened, and how many unlisted touches they would have caught. Today's anchors: an estimate."""
    from . import knowledge as kn
    link_of = link_of if link_of is not None else links(plan_dir)
    repo_map = repo_map if repo_map is not None else kn.repos(plan_dir)
    score_dir = score_dir or os.path.join(plan_dir, '_runtime', 'knowledge-hook')
    out = {'instances': len(recs), 'with_scores': 0, 'touched': 0, 'hit': 0,
           'unlisted': {k: 0 for k in ('below', 'over', 'whole', 'none', 'no_scores')}, 'below_scores': [],
           'below_names': [], 'none_names': {}, 'listed': 0, 'used': 0}
    extra = {m: {'listed': 0, 'used': 0, 'caught': 0} for m in mins}
    for r in recs:
        sid = os.path.splitext(r['file'])[0]
        try:
            with open(os.path.join(score_dir, sid + '.scores.json'), encoding='utf-8') as fh:
                sc = json.load(fh).get('scores')
            sc = sc if isinstance(sc, dict) else None
        except (OSError, ValueError, AttributeError):
            sc = None
        out['with_scores'] += sc is not None
        out['touched'] += len(r['touched_listed']) + len(r['touched_unlisted'])
        out['hit'] += len(r['touched_listed'])
        out['listed'] += len(r['hook'])
        out['used'] += len([x for x in r['hook'] if x in r['read'] or x in r['edited']])
        targets = [(t, s) for t, s in ((kn.path_to_anchor(p, repo_map), s) for p, s in r.get('code', [])) if t]
        first = {}       # entry -> (kind, step) of the earliest opened file it is linked to
        for t, s in targets:
            for n, ln in link_of.items():
                k = _link_kind(ln, t)
                if k and n not in first:
                    first[n] = (k, s)
        for n in r['touched_unlisted']:
            k, s = first.get(n, (None, None))
            if k is None or s >= r['touch_step'].get(n, 0):
                out['unlisted']['none'] += 1
                out['none_names'][n] = out['none_names'].get(n, 0) + 1
            elif k == 'whole':
                out['unlisted']['whole'] += 1
            elif sc is None:
                out['unlisted']['no_scores'] += 1
            elif sc.get(n, 0) < hook_min:
                out['unlisted']['below'] += 1
                out['below_scores'].append(sc.get(n, 0))
                out['below_names'].append((r.get('item'), n, k, sc.get(n, 0)))
            else:
                out['unlisted']['over'] += 1
        if sc is None:
            continue
        got = set(r['read']) | set(r['edited'])
        for m in mins:
            add = [n for n, (k, _s) in first.items() if k != 'whole' and n not in r['hook']
                   and m <= sc.get(n, 0) < hook_min]
            extra[m]['listed'] += len(add)
            extra[m]['used'] += len([n for n in add if n in got])
            extra[m]['caught'] += len([n for n in add if n in r['touched_unlisted']
                                       and first[n][1] < r['touch_step'].get(n, 0)])
    out['extra'] = extra
    return out


def _pct(x):
    return '-' if x is None else f'{x * 100:.0f}%'


def report(recs, since=None, anchor_of=None):
    """-> printable lines: both groups' numbers side by side."""
    groups = list(zip(('before', 'after'), split(recs, since)))
    out = []
    for label, g in groups:
        s = summarize(g, anchor_of)
        out.append(f'{label}: {s["instances"]} instances'
                   + (f' (first {min(r["time"] for r in g)[:16]} .. last {max(r["time"] for r in g)[:16]})'
                      if g else ''))
        for src in ('strong', 'weak', 'hook'):
            x = s[src]
            per = '-' if x['per_instance'] is None else f'{x["per_instance"]:.2f}'
            out.append(f'  {src:6} listed {x["listed"]} ({per}/instance, {x["instances_with"]} instances); '
                       f'opened/edited {x["used"]} = precision {_pct(x["precision"])}')
        a, w = s['hook_anchor'], s['hook_watch']
        out.append(f'    hook anchored {a["listed"]}, opened/edited {a["used"]} = {_pct(a["precision"])}; '
                   f'watching {w["listed"]}, opened/edited {w["used"]} = {_pct(w["precision"])}')
        out.append(f'    not in the brief: anchored {a["fresh"]}, opened/edited {a["fresh_used"]} = '
                   f'{_pct(a["fresh_precision"])}; watching {w["fresh"]}, opened/edited {w["fresh_used"]} = '
                   f'{_pct(w["fresh_precision"])}')
        if 'hook_symbol' in s:
            y, f = s['hook_symbol'], s['hook_file']
            out.append(f'    anchored on a symbol {y["listed"]}, opened/edited {y["used"]} = {_pct(y["precision"])} '
                       f'(not in the brief {y["fresh"]}/{y["fresh_used"]}); on the file {f["listed"]}, opened/edited '
                       f'{f["used"]} = {_pct(f["precision"])} (not in the brief {f["fresh"]}/{f["fresh_used"]})')
        out.append(f'  touched {s["touched"]} entries in {s["instances_touching"]} instances (edited {s["edited"]}, '
                   f'new {s["created"]} not counted); '
                   f'listed before touched {s["touched_listed"]} = recall {_pct(s["recall"])}')
        fb = s['touched_first_by']
        out.append(f'    listed first by: strong {fb["strong"]}, weak {fb["weak"]}, hook anchored {fb["hook"]}, '
                   f'hook watching {fb["hook_watch"]}')
        out.append(f'  consulted (read for reference: never edited, or read before its first code edit) '
                   f'{s["consulted"]} in {s["instances_consulting"]} instances, listed before {s["consulted_listed"]} '
                   f'= recall {_pct(s["consult_recall"])}; write-back only (edited, not consulted) {s["writeback"]}')
        out.append('    consulted / listed: ' + ', '.join(
            f'{src} {s[src]["consulted"]}/{s[src]["listed"]} = {_pct(s[src]["consult_precision"])}'
            for src in ('strong', 'weak', 'hook')))
        fpi = '-' if s['finds_per_instance'] is None else f'{s["finds_per_instance"]:.2f}'
        gpi = '-' if s['greps_per_instance'] is None else f'{s["greps_per_instance"]:.2f}'
        out.append(f'  knowledge find/list calls {s["finds"]} ({fpi}/instance, '
                   f'{s["instances_finding"]} instances); searches of knowledge/ (Grep tool, shell grep) '
                   f'{s["greps"]} ({gpi}/instance, {s["instances_grepping"]} instances)')
        m = by_item(g)
        if m:
            k = summarize(m)
            out.append(f'  per item ({len(m)} items, {len(g) / len(m):.2f} instances/item; an entry counts as '
                       f'opened when any instance on the item opened it): strong {k["strong"]["used"]}/'
                       f'{k["strong"]["listed"]} = {_pct(k["strong"]["precision"])}, weak {k["weak"]["used"]}/'
                       f'{k["weak"]["listed"]} = {_pct(k["weak"]["precision"])}; consulted: strong '
                       f'{k["strong"]["consulted"]}/{k["strong"]["listed"]} = '
                       f'{_pct(k["strong"]["consult_precision"])}, weak {k["weak"]["consulted"]}/'
                       f'{k["weak"]["listed"]} = {_pct(k["weak"]["consult_precision"])}')
    return out


def replay_strong(plan_dir, recs, items=None):
    """R5559: the strong list as recorded vs as today's matcher gives it, per item (by_item), on the items found:
    -> {'items', 'quotes', 'recorded': (listed, used), 'replayed': (listed, used), and the same two for the
    items that are a console Quote ('quote_recorded', 'quote_replayed')}. Today's entries: an estimate."""
    from . import knowhints as kh
    if items is None:
        from .board import Board
        items = Board(os.path.join(os.path.abspath(plan_dir), '_board')).fold()
    entries = kh.load(plan_dir)
    out = {'items': 0, 'quotes': 0, 'recorded': [0, 0], 'replayed': [0, 0],
           'quote_recorded': [0, 0], 'quote_replayed': [0, 0]}
    for r in by_item(recs):
        it = items.get(r.get('item') or '')
        if not it:
            continue
        got = set(r['read']) | set(r['edited'])
        new = [n for n, _t in kh.hints(plan_dir, it, rows=kh.score(plan_dir, it, entries, items=items))]
        quote = kh.QUOTE_MARK in (it.get('body') or '')
        out['items'] += 1
        out['quotes'] += quote
        for key, names in (('recorded', r['strong']), ('replayed', new)):
            for k in (key,) + (('quote_' + key,) if quote else ()):
                out[k][0] += len(names)
                out[k][1] += len([n for n in names if n in got])
    return out


def by_item(recs):
    """R5559: one merged record per item (instances without an item id are left out): the first instance's lists,
    the union of what every instance on the item opened or edited. Several instances on one item (a successor
    after a merge, a restart or a rotation) see the same list, and the later ones need not reopen what the
    first read, so per-instance precision falls as instances per item rise; this one does not."""
    out = {}
    for r in sorted(recs, key=lambda r: r['time']):
        i = r.get('item')
        if not i:
            continue
        if i not in out:
            out[i] = dict(r, read=list(r['read']), edited=list(r['edited']), consulted=list(r.get('consulted', [])))
            continue
        for k in ('read', 'edited', 'consulted'):
            out[i][k] += [x for x in r.get(k, []) if x not in out[i][k]]
    return list(out.values())
