"""Knowledge staleness by reconcile (R2132-2 / R2155, the user's pick in R2137).

A knowledge entry (`<family>/knowledge/<slug>.md`, R1351) names the object it is about in `anchor:` and, optionally,
more paths in `watch:`, an `expires:` date and an `until: R<id>`; `as_of:` is where it was last checked
(`ab plan knowledge stamp`, R2154). At most every plan_knowledge_every seconds, and only when a repo HEAD, a
knowledge/ file, the day or the review gate moved since the last pass (R10660, gate_key), reconcile checks each entry:

stale when
    - the anchor's repo has commits on the anchor or watch paths since as_of (`git log <as_of>..HEAD -- <paths>`;
      for paths in another mapped repo, or a date as_of, `--since` that time). A commit whose subject cites an R id
      of the entry's own `evidence:`/`title:` does not count: that is the change the entry was written about.
      R1488, which commits count: the anchor by its file, or for `path#symbol` only when that symbol's text changed
      (codemap.symbol_blocks on both sides of the commit; a symbol found on neither side ages by its file); a watch
      `path#symbol` the same way; a plain watch path only in a commit that also touches the anchor's file (big shared
      files like core.py / app.js move for unrelated reasons), unless the anchor is no code in a mapped repo.
      A code mark that no longer counts under this rule is removed again ('cleared N').
    - `expires:` is a date before today.
    - `until: R<id>` names a board item that is done.
  R11095-3: the mark (why, since when, the file's as_of it was made against) is runtime state in
  <plan>/_runtime/knowledge-marks.json (knowledge.read_marks), never written into the entry file or committed; it
  ends when the file's as_of changes (a stamp). Marks an older reconcile wrote into files move there in one commit.
  Git runs have a timeout,
  and the git result is cached per entry until as_of or the paths change. A new HEAD (R3342/R3501): one
  `git log old..new` per repo per check says which files moved; an entry none of whose counting paths moved keeps
  its reason; one with no reason yet looks only at old..new, never as_of..HEAD again, read from that one shared
  log (R3634); a reason stays. A file version's symbol index (one git show + one parse) and symbol moves are
  memoized across entries and checks (_blocks / _symbol_moved), commit times too (_since).
  check(secs=) reports its parts (heads / entries / commit / pairs) for the daemon's slow-tick line (R3634).

re-stamp (R8258)
    Before a code mark, the names the entry mentions (entry_names: backticked words, snake_case, dotted, camelCase,
    --options) are looked for in the added/removed lines of the commits since as_of on its paths (name_check). None
    of them there -> the check counts from the anchor repo's HEAD from then on (a runtime re-stamp beside the mark,
    R11095-3; the file keeps its as_of), no mark, no review.
    A name there, no name at all, or git can't tell -> marked as before (the reason lists the changed names).
    R11504: comment / import / blank lines and test files (unless the entry's own paths are tests) are not looked
    at; a name counts on a line defining it, else only when its count differs between the + and - lines and it is
    in at most COMMON_FILES non-test files of its repo.

not valid knowledge
    knowledge.names() leaves stale entries out, so a 'knowledge: <x>' line naming one does not count, and the plan
    lint warns about them. `ab plan knowledge stamp <plan> knowledge/<file>` (new as_of) clears the mark.

review
    One `type: knowledge-review` request to the family's workload lists every stale entry with its reason: per
    entry still right -> stamp; wrong -> rewrite, then stamp; obsolete -> `git rm`; a stable rule may move into
    code/tests/docs first (R2128 option B). More than REVIEW_PART entries go out as several cards of at most that
    many (R6536), so idle workers review them in parallel. No new review while any is open; none within
    knowledge_review_cooldown of the last one closing.

cross-check (R1491)
    Entries anchored on user:/env:/tool: never go stale by a commit, so a later decision in a code-anchored entry
    can contradict them unseen (R1476). knowhints.cross_pairs pairs each with the code-anchored entries on its
    topic; pairings not yet listed in a posted review (new_pairs; keyed by both entries' text hashes) go into the
    review request too, and are enough by themselves to post one. Scoring all entries costs ~3 s (116 entries), so
    the pair keys are kept in state under a stat fingerprint of knowledge/ (pair_keys): scored again only when an
    entry file changed, and the pairs themselves only when a review is really posted (R3634).

unused (R6642)
    When a review is really posted, knowaudit.usage reads the instances' transcripts of the last UNUSED_DAYS days
    (cached per transcript in <plan>/_runtime/knowledge-usage.json, at most UNUSED_BUDGET seconds of parsing per
    review; candidates only once all are read). An entry the brief or file hook listed on >= UNUSED_MIN_ITEMS items
    and no instance opened or edited (review and Reflect instances left out), and that was first committed at
    least UNUSED_MIN_AGE days ago (R9296: a few hours of listings prove nothing), is an archive candidate: its stale row
    is marked, and up to REVIEW_PART such entries that are not stale go into the first part as a section of their
    own (once per UNUSED_DAYS each, state unused_seen). Every review also asks whether each entry is worth keeping;
    the archive step is a `git mv` into knowledge/archive/ (R6638), undone by moving it back.

renames (R4115)
    A note in any family may name an brickyard console label, command or option ("Repos to read"); its anchor is
    often env:/user:, and brickyard is not a code repo of that family, so no commit check ever reaches it. A commit
    of brickyard that renames such a name says so in its message, one line per name: `rename: <old> -> <new>`.
    Each check reads those lines from the engine repo's commits of the last RENAME_DAYS (one git log per engine
    HEAD, memoized) and marks stale every entry of the family whose text still has the old name (whole words,
    case kept) and not the new one. Each (entry, commit, old name) fires once (state renames_seen), so a re-stamped
    entry that keeps the old name on purpose ("formerly ...") is not marked again.

delete
    An entry stale for knowledge_stale_delete (default 7 days) and still not reviewed is `git rm`ed and committed
    (the message says why; `git log -- knowledge/<file>` brings it back). An untracked file is never deleted.
"""
import hashlib
import os
import re
import subprocess
import time
from datetime import datetime

from .. import knowledge as kn
from ..board import Board

REVIEW_TYPE = 'knowledge-review'
GIT_TIMEOUT = 20
REASON_MAX = 160
RULE_VERSION = 2        # part of the cache key: a cached reason from an older rule is recomputed (R1488)
_SHA_RE = re.compile(r'^[0-9a-f]{7,40}$')
_RID_RE = re.compile(r'\bR\d+\b')
_CODE_MARK_RE = re.compile(r'^\d+ commit\(s\) on ')     # a stale: written by code_reason (not expires/until)


def with_names(reason, hit):
    """-> reason + '; names changed: …' within REASON_MAX: the commit part is cut, never the names (R11490: code
    reasons are near REASON_MAX already, so a plain cut dropped the names from 124 of 128 marks)."""
    tail = f'; names changed: {", ".join(hit[:4])}'
    return (reason[:max(0, REASON_MAX - len(tail))] + tail)[:REASON_MAX]


def _git(args, cwd):
    try:
        r = subprocess.run(['git', '-C', cwd] + args, capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=GIT_TIMEOUT, stdin=subprocess.DEVNULL,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return r.returncode, (r.stdout or '') + (r.stderr or '' if r.returncode else '')
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


def _day(now):
    return datetime.fromtimestamp(now).strftime('%Y-%m-%d')


def _split(value):
    """'brickyard:src\\x/' -> ('brickyard', 'src/x'); case kept (git pathspecs), no leading './' or trailing '/'.
    R442: a `#symbol` (or `:symbol`) fragment is dropped: git only knows the file."""
    v = (value or '').strip().replace('\\', '/')
    kind, sep, rest = v.partition(':')
    if not sep:
        return '', ''
    rest = re.sub(r'/+', '/', kn.strip_fragment(rest.strip()))
    while rest.startswith('./'):
        rest = rest[2:]
    return kind.strip().casefold(), rest.strip('/')


def _str(fm, k):
    v = fm.get(k)
    return v.strip() if isinstance(v, str) else ''


def _code_paths(fm, repo_map):
    """-> {repo kind: [paths]} of the anchor and watch values that point into a mapped repo."""
    out = {}
    for v in [_str(fm, 'anchor')] + kn.as_list(fm.get('watch')):
        kind, path = _split(v)
        if kind in repo_map:
            out.setdefault(kind, [])
            if path not in out[kind]:
                out[kind].append(path)
    return out


def _since(fm, repo_map):
    """-> (anchor kind, as_of sha or '', ISO time of as_of or '')."""
    as_of = _str(fm, 'as_of')
    akind, _ = _split(_str(fm, 'anchor'))
    if kn._DATE_RE.match(as_of):
        return akind, '', as_of + 'T23:59:59'
    if akind in repo_map and _SHA_RE.match(as_of):
        k = (repo_map[akind], as_of)
        if k not in _TIME_MEMO:
            rc, out = _git(['show', '-s', '--format=%cI', as_of], repo_map[akind])
            if rc != 0:
                return akind, as_of, ''
            _TIME_MEMO[k] = out.strip()
        return akind, as_of, _TIME_MEMO[k]
    return akind, '', ''


def _fragment(value):
    """'brickyard:src/x.py#f' -> 'f' ('' without a `#symbol` / `:symbol` fragment)."""
    _, _, rest = (value or '').strip().partition(':')
    return rest[len(kn.strip_fragment(rest)):].lstrip('#:').strip()


def _under(name, path):
    """A file git names (`name`) is the path or lies under it (a dir anchor); case-insensitive like the pathspec."""
    n, p = name.casefold(), path.casefold()
    return not p or n == p or n.startswith(p + '/')


# R3501: a file at a commit and a symbol's move in a commit never change, so their git show results are kept across
# entries and checks (several entries watch symbols of core.py; each core.py commit cost them 2 git runs apiece).
# R3634: what is kept is the file's symbol index (codemap.symbol_blocks), not its text: the ast.parse of a big file
# (core.py ~50ms) per entry and side was half of a full pass; now one git show + one parse per file version.
_SHOW_MEMO = {}         # (root, rev, path) -> {symbol: text} or None (git can't show it)
_SHOW_MAX = 96
_SYM_MEMO = {}          # (root, sha, path, sym) -> moved
_SYM_MAX = 20000
_TIME_MEMO = {}         # (root, sha) -> commit time (R3634: _since ran one git show per entry per full recheck)


def _blocks(root, rev, path):
    k = (root, rev, path)
    if k not in _SHOW_MEMO:
        if len(_SHOW_MEMO) >= _SHOW_MAX:
            _SHOW_MEMO.pop(next(iter(_SHOW_MEMO)))
        from ..codemap import symbol_blocks
        rc, out = _git(['show', f'{rev}:{path}'], root)
        _SHOW_MEMO[k] = symbol_blocks(path, out) if rc == 0 else None
    return _SHOW_MEMO[k]


def _symbol_at(root, rev, path, sym):
    blocks = _blocks(root, rev, path)
    name = (sym or '').strip().split('.')[-1]
    return blocks.get(name) if blocks is not None and name else None


def _symbol_moved(root, sha, path, sym):
    """R1488: did commit `sha` change symbol `sym` of `path`? Found on neither side (a bad fragment, a file the
    symbol finder cannot read) -> True, so such an entry ages by its file as before."""
    k = (root, sha, path, sym)
    if k not in _SYM_MEMO:
        if len(_SYM_MEMO) >= _SYM_MAX:
            _SYM_MEMO.clear()
        before, after = _symbol_at(root, sha + '^', path, sym), _symbol_at(root, sha, path, sym)
        _SYM_MEMO[k] = before != after or before is None
    return _SYM_MEMO[k]


def _counts(kind, files, roles, root, sha):
    """R1488: does a commit that touched `files` (in repo `kind`) move the entry? roles = [(kind, path, symbol,
    is_anchor)]. The anchor counts by its file, or with `#symbol` only when that symbol's text changed; a watch path
    with `#symbol` the same way; a plain watch path only in a commit that also touches the anchor's file (big shared
    files move for unrelated reasons), unless the anchor is not code in a mapped repo (then watch is all there is)."""
    anchor_code = any(a for _, _, _, a in roles)
    anchor_touched = any(a and k == kind and any(_under(f, p) for f in files) for k, p, _, a in roles)
    for k, p, sym, is_anchor in roles:
        if k != kind or not any(_under(f, p) for f in files):
            continue
        if sym:
            if _symbol_moved(root, sha, next(f for f in files if _under(f, p)), sym):
                return True
        elif is_anchor or not anchor_code or anchor_touched:
            return True
    return False


def _roles(fm, repo_map):
    """-> [(kind, path, symbol, is_anchor)] of the anchor and watch values in a mapped repo (see _counts)."""
    roles = []
    for i, v in enumerate([_str(fm, 'anchor')] + kn.as_list(fm.get('watch'))):
        kind, path = _split(v)
        if kind in repo_map:
            roles.append((kind, path, _fragment(v), i == 0))
    return roles


def code_reason(fm, repo_map, heads, since_heads=None, commits=None):
    """-> '' or why the entry's code moved since as_of (the first counted commit).
    since_heads {kind: old HEAD} (R3501): the entry had no counted commit up to those HEADs, so only the commits
    old..HEAD of those repos are looked at (the same counting), not as_of..HEAD again. commits (R3634, with
    since_heads): touched_files(...).commits; the shared log of old..new is filtered by path here (_under, the same
    case-insensitive match as the pathspec) instead of one git log per entry."""
    paths = _code_paths(fm, repo_map)
    if not paths or not _str(fm, 'as_of'):
        return ''
    akind, sha, since = ('', '', '') if since_heads is not None else _since(fm, repo_map)
    own = set(_RID_RE.findall(_str(fm, 'evidence') + ' ' + _str(fm, 'title')))
    roles = _roles(fm, repo_map)
    for kind, ps in sorted(paths.items()):
        if since_heads is not None:
            if not since_heads.get(kind):
                continue
            rng = [f'{since_heads[kind]}..{heads.get(kind) or "HEAD"}']
        elif kind == akind and sha:
            rng = [f'{sha}..HEAD']
        elif since:
            rng = [f'--since={since}', 'HEAD']
        else:
            continue
        shared = commits(kind, since_heads[kind], heads.get(kind)) \
            if since_heads is not None and commits and heads.get(kind) else None
        if shared is not None:
            rows = [(h, fs) for h, fs in shared if any(_under(f, p) for f in fs for p in ps)]
        else:
            spec = [f':(icase){p}' if p else '.' for p in ps]
            rc, out = _git(['log', '--format=\x01%h %cs %s', '--name-only'] + rng + ['--'] + spec, repo_map[kind])
            if rc != 0:
                continue
            rows = _parse_log(out)
        hits = []
        for head, files in rows:
            if own & set(_RID_RE.findall(head.split(' ', 2)[-1])):
                continue
            if _counts(kind, files, roles, repo_map[kind], head.split(' ', 1)[0]):
                hits.append(head)
        if hits:
            where = ', '.join(f'{kind}:{p}' for p in ps)
            first = hits[-1].split(' ', 2)   # the oldest one after as_of
            subj = first[2] if len(first) > 2 else ''
            return (f'{len(hits)} commit(s) on {where} since {_str(fm, "as_of")}: first {first[0]} {first[1] if len(first) > 1 else ""}'
                    f' "{subj[:50]}"')[:REASON_MAX]
    return ''


# R8258 (the user's pick in R8218): 26 of 35 entries in six reviews (R7404 ... R8183) were only re-stamped: their
# watched files (rules dir, board.py) change almost daily, but not where the entry's text is about. So before a code
# mark, the names the entry mentions (function, setting, command names: backticked words, snake_case, dotted,
# camelCase, --options) are looked for in the changed lines of the commits since as_of; none of them there -> the
# program re-stamps as_of to the current HEAD itself, no review. An entry naming nothing goes to review as before.
_FM_RE = re.compile(r'\A---\r?\n.*?\r?\n---[ \t]*\r?\n', re.S)
_TICK_RE = re.compile(r'`([^`\n]+)`')
_TOKEN_RE = re.compile(r'(?<![\w-])(--[A-Za-z][\w-]+|[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)')
_SINGLE_RE = re.compile(r'-{0,2}[A-Za-z_][\w.-]*')
_FILE_EXTS = {'py', 'js', 'ts', 'md', 'json', 'jsonl', 'yaml', 'yml', 'toml', 'txt', 'css', 'html', 'sh', 'ps1',
              'cfg', 'ini', 'log', 'lock'}
NAME_MIN = 3


def _identlike(t):
    """A token that reads as a code name: --option, snake_case / _private, dotted (module.func), camelCase."""
    if t.startswith('--'):
        return True
    if _RID_RE.fullmatch(t):
        return False
    if '.' in t or '_' in t.strip('_') or t.startswith('_'):
        return True
    return any(c.isupper() for c in t[1:]) and any(c.islower() for c in t)


def entry_names(text):
    """R8258 -> the code names an entry's title and body mention (sorted). A backticked single word counts whole
    (`claimed`, `knowledge-review`); in longer backticked text and in plain text only code-like tokens; of a
    backticked `ab ...` command its last word (the subcommand); a dotted name adds its last part
    (Board._deliver_result -> _deliver_result); file names (x.py) and R ids are no names."""
    from ..plan import front_matter
    title = _str(front_matter(text) or {}, 'title')
    src = title + '\n' + _FM_RE.sub('', text or '', count=1)
    raw = set()
    for m in _TICK_RE.finditer(src):
        s = m.group(1).strip().rstrip('.,;:()')
        if _SINGLE_RE.fullmatch(s) and len(s.lstrip('-')) >= NAME_MIN:
            raw.add(s)
        words = s.split()
        if len(words) > 1 and words[0] == 'ab':
            sub = [w for w in words[1:] if re.fullmatch(r'[a-z][a-z-]+', w)]
            if sub and len(sub[-1]) > NAME_MIN:
                raw.add(sub[-1])
        raw.update(t for t in _TOKEN_RE.findall(s) if _identlike(t))
    raw.update(t for t in _TOKEN_RE.findall(_TICK_RE.sub(' ', src)) if _identlike(t))
    out = set()
    for t in raw:
        t = t.strip('.')
        last = t.rsplit('.', 1)[-1]
        if '.' in t and last.casefold() in _FILE_EXTS or _RID_RE.fullmatch(t) or len(t.lstrip('-')) < NAME_MIN:
            continue
        out.add(t)
        if '.' in t and len(last) >= NAME_MIN:
            out.add(last)
    return sorted(out)


# R11504: R8258's check still sent 51% re-stamp-only entries to review (R11490): `knowledge stale` on 155 entries
# found a changed name in 133, re-stamped none. The hits were names the whole code base uses (`--parent` in 15
# non-test files, `_runtime` in 45, AB_PLAN_DIR, Board.post, __init__), an `AUTO` only in an import line, and test
# files' lines. So: comment, import and blank lines and test files (unless the entry is itself about tests) are
# not looked at; a name on a line that defines it (def / class / function / const / `name =` / `name:` /
# add_argument('--name')) counts; elsewhere it counts only when it was added or removed (its count on the + lines
# differs from the - lines: an edited line that keeps the name says nothing about it) and it is in at most
# COMMON_FILES non-test files of its repo.
COMMON_FILES = 8
_COMMON_MEMO = {}       # (root, rev, name) -> files with the name (non-test)
_COMMON_MAX = 20000
_PY_SKIP_RE = re.compile(r'^\s*(?:$|#|import\s|from\s+\S+\s+import\s)')
_IMPORT_OPEN_RE = re.compile(r'^\s*(?:from\s+\S+\s+)?import\s[^)]*\(\s*(?:#.*)?$')
_JS_SKIP_RE = re.compile(r'^\s*(?:$|//|/\*|\*|import\s|(?:const|let|var)\s+[^=]+=\s*require\()')
_BLANK_RE = re.compile(r'^\s*$')


def _is_test(path):
    """tests/…, test/…, test_x.py, x_test.py, x.test.js, conftest.py."""
    parts = path.replace('\\', '/').casefold().split('/')
    base = parts[-1]
    return (any(p in ('tests', 'test') for p in parts[:-1]) or base.startswith('test_') or base == 'conftest.py'
            or re.search(r'(?:_test\.py|\.test\.[jt]s)$', base) is not None)


def _skip_line(path, line):
    """A changed line that says nothing about behaviour: blank, a comment, an import."""
    ext = path.rsplit('.', 1)[-1].casefold() if '.' in path.rsplit('/', 1)[-1] else ''
    if ext == 'py':
        return bool(_PY_SKIP_RE.match(line))
    if ext in ('js', 'ts', 'mjs', 'css'):
        return bool(_JS_SKIP_RE.match(line))
    return bool(_BLANK_RE.match(line))


def _defines(line, name):
    """The line defines `name` (or the last part of a dotted name), not only uses it."""
    if name.startswith('--'):
        return re.search(r'add_argument\([^)]*[\'"]' + re.escape(name) + r'[\'"]', line) is not None
    b = re.escape(name.rsplit('.', 1)[-1])
    return re.search(r'^\s*(?:(?:async\s+)?def\s+|class\s+|(?:export\s+)?(?:async\s+)?function\s+|'
                     r'(?:const|let|var)\s+)' + b + r'\b|^\s*(?:self\.)?' + b + r'\s*(?::|=(?!=))', line) is not None


def _common(root, rev, name):
    """R11504: the name is in more than COMMON_FILES non-test files of the repo at `rev` (git fails -> False: keep
    the hit, as R8258 keeps an entry it can't judge)."""
    k = (root, rev, name)
    if k not in _COMMON_MEMO:
        if len(_COMMON_MEMO) > _COMMON_MAX:
            _COMMON_MEMO.clear()
        rc, out = _git(['grep', '-l', '-w', '-F', '-e', name, rev, '--', '.'], root)
        if rc not in (0, 1):
            return False
        _COMMON_MEMO[k] = sum(1 for f in out.splitlines() if f.strip() and not _is_test(f.partition(':')[2] or f))
    return _COMMON_MEMO[k] > COMMON_FILES


def _changed_lines(fm, repo_map, heads):
    """R8258 -> [(repo kind, path, '+' or '-', line)] of the added and removed lines of the commits since as_of on the entry's
    anchor/watch paths (the range code_reason looks at; commits citing the entry's own R ids left out), or None when
    git can't tell. R11504: comment / import / blank lines and test files (unless one of the entry's own paths is a
    test path) are left out."""
    paths = _code_paths(fm, repo_map)
    akind, sha, since = _since(fm, repo_map)
    own = set(_RID_RE.findall(_str(fm, 'evidence') + ' ' + _str(fm, 'title')))
    tests_too = any(_is_test(p) for ps in paths.values() for p in ps)
    lines = []
    for kind, ps in sorted(paths.items()):
        end = heads.get(kind) or 'HEAD'
        if kind == akind and sha:
            rng = [f'{sha}..{end}']
        elif since:
            rng = [f'--since={since}', end]
        else:
            continue
        spec = [f':(icase){p}' if p else '.' for p in ps]
        if kind == akind and sha and _git(['merge-base', '--is-ancestor', sha, end], repo_map[kind])[0] == 1:
            # R11504: as_of is not in HEAD's history (master's history was replaced, R11464): sha..HEAD is the whole
            # new history, its root commit adding every file -> every name "changed". The two trees' diff instead.
            rc, out = _git(['diff', '-U0', '--no-color', '--no-ext-diff', sha, end, '--'] + spec, repo_map[kind])
            out = '\x01tree diff\n' + out
        else:
            rc, out = _git(['log', '-p', '-U0', '--no-color', '--no-ext-diff', '--format=\x01%h %s'] + rng + ['--']
                           + spec, repo_map[kind])
        if rc != 0:
            return None
        for block in out.split('\x01')[1:]:
            head, _, rest = block.partition('\n')
            if own & set(_RID_RE.findall(head.partition(' ')[2])):
                continue
            hunk, path, imp = False, '', False
            for ln in rest.splitlines():
                if ln.startswith('diff --git '):
                    hunk, path = False, ln.rsplit(' b/', 1)[-1]
                elif ln.startswith('@@'):
                    # R11504: inside `from x import (` ... `)` (git names the open statement after the second @@)
                    hunk, imp = True, path.endswith('.py') and bool(_IMPORT_OPEN_RE.match(ln.split('@@', 2)[-1]))
                elif hunk and ln[:1] in ('+', '-') and (tests_too or not _is_test(path)):
                    body = ln[1:]
                    if path.endswith('.py'):
                        if imp and body[:1] in (' ', '\t'):
                            imp = ')' not in body
                            continue
                        imp = bool(_IMPORT_OPEN_RE.match(body))
                    if not _skip_line(path, body):
                        lines.append((kind, path, ln[0], body))
    return lines


def name_check(fm, text, repo_map, heads):
    """R8258 -> (names the entry mentions, the ones the changed lines since as_of contain as whole words); the
    second is None when there is no name or git can't tell (then the entry goes to review as before).
    R11504: a name counts on a line that defines it (_defines); elsewhere only when added or removed on balance
    and not common in its repo (_common)."""
    names = entry_names(text)
    if not names:
        return names, None
    rows = _changed_lines(fm, repo_map, heads)
    if rows is None:
        return names, None
    hit = []
    for n in names:
        rx = re.compile(r'(?<![\w-])' + re.escape(n) + r'(?![\w])')
        where = [(k, sign, len(rx.findall(ln)), ln) for k, _, sign, ln in rows if rx.search(ln)]
        if not where:
            continue
        if any(_defines(ln, n) for *_, ln in where):
            hit.append(n)
            continue
        net = sum(c if sign == '+' else -c for _, sign, c, _ in where)
        if net and not all(_common(repo_map[k], heads.get(k) or 'HEAD', n) for k in {w[0] for w in where}):
            hit.append(n)
    return names, hit


def restamp_value(fm, repo_map, heads, today):
    """R8258: the new as_of of a re-stamped entry: its anchor repo's HEAD (the one the diff ran up to), a date for
    an anchor outside the mapped repos (as `ab plan knowledge stamp` writes), '' when the HEAD is unknown."""
    akind, _ = _split(_str(fm, 'anchor'))
    if akind in repo_map:
        return (heads.get(akind) or '')[:10]
    return today


def entry_reason(fm, repo_map, items, today, heads, cache, name, touched=None):
    exp = _str(fm, 'expires')
    if kn._DATE_RE.match(exp) and exp < today:
        return f'expires {exp} passed'
    until = _str(fm, 'until')
    m = _RID_RE.search(until)
    if m and (items.get(m.group(0)) or {}).get('state') == 'done':
        return f'until {m.group(0)}: that item is done'
    paths = _code_paths(fm, repo_map)
    if not paths:
        return ''
    key = hashlib.sha1(repr((RULE_VERSION, _str(fm, 'as_of'), _str(fm, 'anchor'), kn.as_list(fm.get('watch')), _str(fm, 'evidence'),
                             _str(fm, 'title'), sorted(paths))).encode('utf-8')).hexdigest()[:16]
    now_heads = {k: heads.get(k) or '' for k in paths}
    hit = cache.get(name)
    if hit and hit.get('key') == key:
        old = hit.get('heads') or {}
        moved = _moved(old, now_heads, _roles(fm, repo_map), touched)
        if moved is not None:
            reason = hit.get('reason') or ''
            if moved and not reason:      # R3501: only the new commits, not as_of..HEAD again
                reason = code_reason(fm, repo_map, heads, {k: old[k] for k in moved},
                                     getattr(touched, 'commits', None))
            hit.update(heads=now_heads, reason=reason)
            return reason
    reason = code_reason(fm, repo_map, heads)
    cache[name] = {'key': key, 'heads': now_heads, 'reason': reason}
    return reason


def _moved(old, new, roles, touched):
    """R3342/R3501: -> the repos whose commits since the cached HEAD may count for the entry ([] = the cached
    reason stands), or None (recompute from as_of: no cached HEAD, or git can't tell). One `git log old..new` per repo
    per check (touched) decides, by the _counts rule over the whole range: an anchor or `#symbol` path touched, or
    a plain watch path touched together with the anchor's file (or with no code anchor). A plain watch on core.py /
    app.js alone no longer sends the entry to git (it moved for nearly every merge)."""
    out = []
    anchor_code = any(a for _, _, _, a in roles)
    for k in sorted({r[0] for r in roles}):
        if old.get(k) == new.get(k):
            continue
        files = touched(k, old.get(k), new.get(k)) if touched and old.get(k) and new.get(k) else None
        if files is None:
            return None
        hit = [(sym, a) for kk, p, sym, a in roles if kk == k and any(_under(f, p) for f in files)]
        anchor_touched = any(a for _, a in hit)
        if any(sym or a or not anchor_code or anchor_touched for sym, a in hit):
            out.append(k)
    return out


def touched_files(repo_map):
    """-> touched(kind, old, new): the files commits old..new changed in that repo (None when git can't tell),
    one `git log` per (repo, old, new) however many entries ask. touched.commits(kind, old, new) -> that same log
    as [(head 'sha date subject', [files])], newest first (R3634: code_reason reads it instead of one
    `git log old..new -- <paths>` per entry)."""
    memo = {}

    def commits(kind, old, new):
        if (kind, old, new) not in memo:
            rc, out = _git(['log', '--format=\x01%h %cs %s', '--name-only', f'{old}..{new}'], repo_map[kind])
            memo[kind, old, new] = _parse_log(out) if rc == 0 else None
        return memo[kind, old, new]

    def touched(kind, old, new):
        cs = commits(kind, old, new)
        return None if cs is None else {f for _, files in cs for f in files}
    touched.commits = commits
    return touched


RENAME_DAYS = 120
_RENAME_LINE_RE = re.compile(r'^\s*[-*]?\s*rename:\s*(.+?)\s*$', re.I | re.M)
_RENAME_MEMO = {}       # (root, HEAD, day) -> [(sha, date, old, new)]


def engine_root():
    """The brickyard checkout this code runs from (the repo whose renames every family hears of), or ''."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    return root if os.path.exists(os.path.join(root, '.git')) else ''


def _unquote(s):
    s = s.strip()
    while len(s) > 1 and s[0] == s[-1] and s[0] in '"\'`':
        s = s[1:-1].strip()
    return s


def parse_renames(message):
    """'rename: Repos to read -> Reference (read only)' lines of a commit message -> [(old, new)]."""
    out = []
    for m in _RENAME_LINE_RE.finditer(message or ''):
        # The ASCII `->` is the separator the commit rule asks for; a `→` is one only when there is no `->`,
        # since an old label can itself hold a `→` (R4273: "rename: Quote → new task -> Quote" was read as
        # old "Quote", new "new task -> Quote", and marked every note naming Quote stale).
        sep = '->' if '->' in m.group(1) else '→'
        if sep not in m.group(1):
            continue
        old, new = (_unquote(x) for x in m.group(1).split(sep, 1))
        if len(old) >= 3 and old != new and (old, new) not in out:
            out.append((old, new))
    return out


def renames(root, now):
    """R4115 -> [(short sha, date, old, new)] from the rename lines of root's commits in the last RENAME_DAYS,
    newest first; one git log per (HEAD, day)."""
    if not root:
        return []
    rc, head = _git(['rev-parse', 'HEAD'], root)
    if rc != 0:
        return []
    k = (root, head.strip(), _day(now))
    if k not in _RENAME_MEMO:
        if len(_RENAME_MEMO) > 8:
            _RENAME_MEMO.clear()
        since = datetime.fromtimestamp(now - RENAME_DAYS * 86400).strftime('%Y-%m-%d')
        rc, out = _git(['log', f'--since={since}', '-i', '--grep=^[-* ]*rename:', '--format=\x01%h %cs%n%B', 'HEAD'],
                       root)
        rows = []
        for block in (out.split('\x01')[1:] if rc == 0 else []):
            head_line, _, body = block.partition('\n')
            sha, _, date = head_line.strip().partition(' ')
            rows += [(sha, date, old, new) for old, new in parse_renames(body)]
        _RENAME_MEMO[k] = rows
    return _RENAME_MEMO[k]


def _word_re(name):
    return re.compile(r'(?<!\w)' + re.escape(name) + r'(?!\w)')


def rename_reason(text, rows, seen, name):
    """R4115 -> ('' or why, the seen keys it fires) for an entry whose text still uses a renamed name."""
    for sha, date, old, new in rows:
        key = f'{name}|{sha}|{old}'
        if key in seen or not _word_re(old).search(text) or new in text:
            continue
        return (f'renamed in brickyard {sha} {date}: "{old}" is now "{new}"')[:REASON_MAX], key
    return '', ''


def _parse_log(out):
    """`git log --format=\\x01%h %cs %s --name-only` -> [(head, [files])]."""
    rows = []
    for block in out.split('\x01')[1:]:
        head, _, rest = block.partition('\n')
        rows.append((head.strip(), [f.strip() for f in rest.splitlines() if f.strip()]))
    return rows


def _commit(kh, rels, msg):
    """kh: the knowledge home (knowledge.home, R9083-2): the folder `rels` (knowledge/<file>) are relative to.
    In the knowledge repository's lock (kn.commit_lock: no commit beside the push thread's join / ff)."""
    from ..lock import LockTimeout
    try:
        with kn.commit_lock(kh):
            rc, out = _git(['commit', '-q', '-m', msg, '--'] + list(rels), kh)
    except LockTimeout:
        return False
    return rc == 0 or 'nothing to commit' in out or 'no changes added' in out


def _tracked(kh, rel):
    rc, out = _git(['ls-files', '--error-unmatch', '--', rel], kh)
    return rc == 0


def check(family, name, board_root, view, policy, now, state, wl_for=None, secs=None):
    """One staleness pass. -> short status ('wait', 'ok', 'marked 2, deleted 1, review posted' ...).
    secs (R3634): gets 'knowledge.<part>' seconds (heads, entries = reading + per-entry git, commit = pending /
    unmark commits, pairs = cross-check + review) for the daemon's slow-tick line. 'same' (R10660): nothing it
    reads moved since the last pass (gate_key), skipped."""
    kd = kn.knowledge_dir(family)
    if not kd:
        return None
    kh = os.path.dirname(kd)        # R9083-2: git runs where knowledge/ is (the knowledge repository or the plan folder)
    st = state.setdefault('knowledge', {})
    every = float(policy.get('plan_knowledge_every') or 0)
    if st.get('t') and now - st['t'] < every:
        return 'wait'
    t0 = [time.monotonic()]

    def lap(part):
        t = time.monotonic()
        if secs is not None:
            secs['knowledge.' + part] = secs.get('knowledge.' + part, 0.0) + t - t0[0]
        t0[0] = t
    today = _day(now)
    repo_map = kn.repos(family)
    heads = {}
    for k, root in repo_map.items():
        rc, out = _git(['rev-parse', 'HEAD'], root)
        heads[k] = out.strip() if rc == 0 else ''
    # R10660: with a throttle set (the daemon's 300 s), a pass runs only when something it reads moved: a repo HEAD
    # (code, knowledge/, engine), a knowledge/ file, the day (expires / delete age / until), or the review gate.
    # every=0 keeps the old run-every-time behaviour.
    key = gate_key(kd, kh, repo_map, today, review_gate(view, policy, now), heads) if every else None
    if key and key == st.get('key') and not st.get('moved'):
        st['t'] = now
        lap('heads')
        return 'same'
    st['t'] = now
    lap('heads')
    try:
        return _check(family, name, board_root, view, policy, now, state, wl_for, kd, kh, st, today, repo_map,
                      heads, lap)
    finally:
        if every:   # a delete commit moved knowledge/ and a HEAD: key the state it left (HEADs read again)
            st['key'] = gate_key(kd, kh, repo_map, today, review_gate(view, policy, now))


def gate_key(kd, kh, repo_map, today, gate, heads=None):
    """R10660: what a staleness pass depends on, as one string; equal to the last pass's -> nothing to look at.
    heads: {repo key: HEAD} already read (None: read them here)."""
    def head(root):
        rc, out = _git(['rev-parse', 'HEAD'], root) if root else (1, '')
        return out.strip() if rc == 0 else ''
    if heads is None:
        heads = {k: head(r) for k, r in repo_map.items()}
    return '|'.join([today, str(gate or ''), entries_fingerprint(kd), head(kh), head(engine_root())]
                    + [f'{k}={heads.get(k, "")}' for k in sorted(repo_map)])


def _check(family, name, board_root, view, policy, now, state, wl_for, kd, kh, st, today, repo_map, heads, lap):
    from ..plan import drop_front_matter, _entries
    cache = st.setdefault('cache', {})
    for k in ('pending', 'unmark', 'restamp'):      # R11095-3: no mark commits left to retry
        st.pop(k, None)
    touched = touched_files(repo_map)
    marks = kn.read_marks(family)                   # R11095-3: marks and re-stamps are runtime state
    before = repr(marks)
    marked, deleted, stale, cleared, restamped, moved = [], [], [], [], [], []
    live = set()
    rename_rows = renames(engine_root(), now)     # R4115
    renames_seen = set(st.get('renames_seen') or ())
    for n, raw in _entries(kd):
        live.add(n)
        rel = f'{kn.KNOWLEDGE_DIR}/{n}'
        p = os.path.join(kd, n)
        file_as_of = _str(raw, 'as_of')
        if 'stale' in raw or 'stale_since' in raw:
            # R11095-3: a mark an older reconcile wrote into the file moves to the runtime marks (one commit for all)
            if _str(raw, 'stale') and n not in marks['stale']:
                marks['stale'][n] = {'why': _str(raw, 'stale'), 'since': _str(raw, 'stale_since') or today,
                                     'as_of': file_as_of}
            try:
                with open(p, encoding='utf-8', newline='') as fh:
                    text = fh.read()
                with open(p, 'w', encoding='utf-8', newline='') as fh:
                    fh.write(drop_front_matter(text, 'stale', 'stale_since'))
                moved.append(rel)
            except OSError:
                pass
        if n in marks['stale'] and not kn.stale_mark(marks, n, file_as_of):
            marks['stale'].pop(n)       # stamped (a new as_of) since it was marked
        if n in marks['stamp'] and kn.effective_as_of(marks, n, file_as_of) == file_as_of:
            marks['stamp'].pop(n)
        fm = kn.with_marks(raw, n, marks)
        if _CODE_MARK_RE.match(_str(fm, 'stale')) and not entry_reason(fm, repo_map, view['items'], today, heads,
                                                                         cache, n, touched):
            # R1488: marked for a commit that no longer counts (the rule was file-level then; or the symbol is back)
            marks['stale'].pop(n)
            cleared.append(n)
            continue
        if _str(fm, 'stale'):
            since = _str(fm, 'stale_since')
            age = (datetime.strptime(today, '%Y-%m-%d') - datetime.strptime(since, '%Y-%m-%d')).days \
                if kn._DATE_RE.match(since) else 0
            limit = float(policy.get('knowledge_stale_delete') or 0) / 86400
            if limit and age >= limit and _tracked(kh, rel):
                # -f only over the mark lines this pass just moved out of the file (R11095-3), never a writer's edit
                rc, out = _git(['rm', '-q'] + (['-f'] if rel in moved else []) + ['--', rel], kh)
                if rc == 0 and _commit(kh, [rel], f'reconcile: delete {rel}: stale since {since}, not reviewed in '
                                                      f'{int(limit)} days (R2155): {_str(fm, "stale")[:100]}'):
                    deleted.append(n)
                    marks['stale'].pop(n, None)
                    marks['stamp'].pop(n, None)
                    if rel in moved:
                        moved.remove(rel)
                    continue
            stale.append((n, fm))
            continue
        reason = entry_reason(fm, repo_map, view['items'], today, heads, cache, n, touched)
        text = None
        if not reason and rename_rows:
            try:
                with open(p, encoding='utf-8', newline='') as fh:
                    text = fh.read()
            except OSError:
                continue
            reason, key = rename_reason(text, rename_rows, renames_seen, n)
            if key:
                renames_seen.add(key)
        if not reason:
            continue
        try:
            if text is None:
                with open(p, encoding='utf-8', newline='') as fh:
                    text = fh.read()
            if _CODE_MARK_RE.match(reason):      # R8258: the commits touch none of the names it mentions -> re-stamp
                names, hit = name_check(fm, text, repo_map, heads)
                v = restamp_value(fm, repo_map, heads, today) if hit == [] else ''
                if v:
                    marks['stamp'][n] = {'from': file_as_of, 'to': v}
                    restamped.append(n)
                    continue
                if hit:
                    reason = with_names(reason, hit)
        except OSError:
            continue
        marks['stale'][n] = {'why': reason, 'since': today, 'as_of': file_as_of}
        marked.append(n)
        stale.append((n, kn.with_marks(raw, n, marks)))
    lap('entries')
    moved += [r for r in st.pop('moved', ()) if r not in moved and r.split('/', 1)[-1] in live]
    if moved and not _commit(kh, moved, f'reconcile: move stale marks of {len(moved)} entr'
                                        f'{"y" if len(moved) == 1 else "ies"} out of the files into '
                                        '_runtime/knowledge-marks.json (R11095-3)'):
        st['moved'] = moved     # R11095-3: the one-time move; the base lock was held: committed on the next pass
    for part in ('stale', 'stamp'):
        for n in [x for x in marks[part] if x not in live]:
            marks[part].pop(n)
    if repr(marks) != before:
        try:
            kn.write_marks(family, marks)
        except OSError:
            pass        # recomputed on the next pass (the cache keeps the reasons)
    for n in [c for c in cache if c not in live]:
        cache.pop(n)
    if renames_seen or 'renames_seen' in st:
        st['renames_seen'] = sorted(k for k in renames_seen if k.split('|', 1)[0] in live)
    lap('commit')
    out = [f'marked {len(marked)}'] if marked else []
    if restamped:
        out.append(f're-stamped {len(restamped)}')
    if cleared:
        out.append(f'cleared {len(cleared)}')
    if deleted:
        out.append(f'deleted {len(deleted)}')
    # R4043: no pair keys while no review can be posted. The fingerprint memo alone missed on most checks: workers
    # edit some knowledge/ file about every 5 minutes, so cross_pairs (~4 s) still ran on nearly every check.
    gate = review_gate(view, policy, now)
    if gate:
        if stale:
            out.append(f'review {gate}')
        lap('pairs')
        return ', '.join(out) or 'ok'
    keys = pair_keys(family, st, entries_fingerprint(kd))
    has_new = bool(keys - set(st.get('pairs_seen') or ()))
    if stale or has_new:
        got = {}

        def pairs():     # scored only when a review is really posted (not while one is open or cooling down)
            got['pairs'], got['keys'] = new_pairs(family, st, entries_fingerprint(kd)) if has_new else ([], keys)
            return got['pairs']

        def use():       # R6642: the transcripts too are read only when a review is really posted
            c = unused(family, view, now)
            got['extra'] = unused_extra(c, stale, st, now)
            return c, got['extra']
        r = request_review(family, name, board_root, view, policy, now, stale, wl_for, pairs, use)
        if r == 'posted':
            st['pairs_seen'] = sorted(got.get('keys', keys))
            seen = {n: t for n, t in (st.get('unused_seen') or {}).items()
                    if n in live and now - float(t or 0) < UNUSED_DAYS * 86400}
            seen.update({n: now for n, _ in got.get('extra', ())})
            st['unused_seen'] = seen
        out.append(f'review {r}')
    lap('pairs')
    return ', '.join(out) or 'ok'


def _pair_key(e, c):
    return f'{e["name"]}@{e["sig"]}|{c["name"]}@{c["sig"]}'


def entries_fingerprint(kd):
    """R3634: a hash of the knowledge/ files' names, sizes and mtimes (os.stat only; changes when any entry does)."""
    h = hashlib.sha1()
    for p in kn.entry_files(kd):
        try:
            s = os.stat(p)
        except OSError:
            continue
        h.update(f'{os.path.basename(p)}|{s.st_size}|{s.st_mtime_ns}\n'.encode('utf-8'))
    return h.hexdigest()[:16]


def new_pairs(family, st, fp=None):
    """R1491 -> ([(user/env/tool entry, [(code entry, score, shared)])] not yet put in a review, every current
    pair key). A pair is new until a review listing it is posted; a rewrite of either entry makes it new again
    (the key carries both texts' hashes). Seen keys live in the daemon state (state['knowledge']['pairs_seen']).
    fp (entries_fingerprint): the keys of the last run are kept in state['knowledge']['pairs_memo'] under it, for
    pair_keys (R3634: cross_pairs scores every entry against every other, ~3 s per check)."""
    from .. import knowhints as kh
    try:
        rows = kh.cross_pairs(family)
    except Exception:     # a broken entry must not stop the staleness pass
        return [], set()
    seen = set(st.get('pairs_seen') or ())
    keys, out = set(), []
    for e, hits in rows:
        keys.update(_pair_key(e, c) for c, _, _ in hits)
        fresh = [h for h in hits if _pair_key(e, h[0]) not in seen]
        if fresh:
            out.append((e, fresh))
    if fp:
        st['pairs_memo'] = {'fp': fp, 'keys': sorted(keys)}
    return out, keys


def pair_keys(family, st, fp):
    """R3634 -> every current pair key, from state when no entry changed since the last cross_pairs run (fp), else
    by running it (new_pairs). Whether a review has new pairings is then `keys - pairs_seen`, without scoring."""
    memo = st.get('pairs_memo') or {}
    if fp and memo.get('fp') == fp:
        return set(memo.get('keys') or ())
    return new_pairs(family, st, fp)[1]


def pairs_section(family, pairs):
    """R1491: the cross-check part of the review: user:/env:/tool: entries next to same-topic code entries."""
    fam = family.replace('\\', '/')
    rows = []
    for e, hits in pairs:
        rows.append(f'- knowledge/{e["name"]} ({e["title"][:80]})')
        rows += [f'    vs knowledge/{c["name"]} ({c["title"][:80]}; shared: {" ".join(shared[:5])})'
                 for c, _, shared in hits]
    return ('Cross-check (R1491): entries anchored on user:/env:/tool: are never marked stale by a commit, so a '
            'later decision written in a code-anchored entry can contradict them unseen. Each is listed with the '
            'code-anchored entries on the same topic (word overlap, new pairings only; `ab plan knowledge pairs '
            f'"{fam}"` lists all):\n' + '\n'.join(rows) + '\n'
            'For each pair read both: they agree or are about different things -> nothing to change; they '
            'contradict -> the newer decision holds unless the user said otherwise: delete the outdated entry '
            '(`git rm`) or merge what still holds into one entry; a code-anchored entry contradicting the user\'s '
            'own words -> fix that one (or ask the user when unclear). In the result name every pair: agree / '
            'unrelated / deleted / merged, with the reason.')


# R6642 (R6629 option B): an entry the briefs and the file hook keep listing but no instance opens costs listing
# room and review work for nothing (Xiong et al. 2505.16067: dropping memories retrieved but never helpful worked
# best). Such entries are flagged in the review as archive candidates; archiving is a git mv, so a wrong call is
# undone by moving the file back.
UNUSED_DAYS = 30          # window of instance transcripts looked at
UNUSED_MIN_ITEMS = 3      # listed on at least this many items (one listing proves little)
UNUSED_MIN_AGE = UNUSED_DAYS / 2   # R9296: days since the entry's first commit before it can be a candidate (not
#                                    as_of: a re-stamp moves it, so old entries would never qualify)
UNUSED_BUDGET = 8.0       # seconds of transcript parsing per review; the rest waits for the next review (cached)
SKIP_TITLES = ('Reflect:',)   # instances that open entries to review them, not to use them (also REVIEW_TYPE)


def entry_use(family, view, now, days=UNUSED_DAYS, tdir=None, budget=UNUSED_BUDGET):
    """R6642 -> {entry name now in knowledge/: (items the start brief or file hook listed it on, items an instance
    opened or edited it on)} over the last `days` days; instances on knowledge-review or Reflect items left out
    (they read entries to check them). None when not every transcript of the window is read yet
    (knowaudit.usage within budget) or none can be found."""
    from .. import knowaudit as ka
    kd = kn.knowledge_dir(family)
    if not kd:
        return None
    try:
        recs, complete = ka.usage(family, now, days, tdir=tdir, budget=budget)
    except Exception:          # the audit must not stop the staleness pass
        return None
    if not complete:
        return None
    listed, used = {}, {}
    for r in recs:
        it = view['items'].get(r.get('item') or '') or {}
        if it.get('type') == REVIEW_TYPE or (it.get('title') or '').startswith(SKIP_TITLES):
            continue
        key = r.get('item') or r['file']
        for n in r.get('used') or ():
            used.setdefault(n, set()).add(key)
        for n in r.get('listed') or ():
            listed.setdefault(n, set()).add(key)
    live = {os.path.basename(p) for p in kn.entry_files(kd)}
    return {n: (len(listed.get(n, ())), len(used.get(n, ()))) for n in live}


def entry_born(family):
    """R9296 -> {entry name in knowledge/: unix time of the first commit that added it there (a move back from
    archive/ keeps the older add)}; one git log for all. {} when git can't tell."""
    kd = kn.knowledge_dir(family)
    if not kd:
        return {}
    rc, out = _git(['log', '--diff-filter=AR', '--relative', '--name-only', '--format=%x00%ct', '--', '.'], kd)
    if rc:
        return {}
    born, t = {}, None
    for line in out.splitlines():       # newest first: the last time seen for a name is its oldest add
        line = line.strip()
        if line.startswith('\0'):
            t = float(line[1:] or 0)
        elif line and t is not None and '/' not in line:
            born[line] = t
    return born


def unused_candidates(family, use, now):
    """R6642/R9296: the entries of entry_use's `use` listed on >= UNUSED_MIN_ITEMS items, opened on none, and
    first committed at least UNUSED_MIN_AGE days before `now` (not in git: the file's mtime) -> {name: listed}."""
    got = {n: k for n, (k, u) in use.items() if not u and k >= UNUSED_MIN_ITEMS}
    if not got:
        return got
    born, kd = entry_born(family), kn.knowledge_dir(family)

    def age(n):
        t = born.get(n)
        if t is None:
            try:
                t = os.path.getmtime(os.path.join(kd, n))
            except OSError:
                return 0
        return now - t
    return {n: k for n, k in got.items() if age(n) >= UNUSED_MIN_AGE * 86400}


def unused(family, view, now, days=UNUSED_DAYS, tdir=None, budget=UNUSED_BUDGET):
    """R6642 -> {entry name: items it was listed on} for the archive candidates (unused_candidates), or None as
    entry_use."""
    use = entry_use(family, view, now, days, tdir, budget)
    if use is None:
        return None
    return unused_candidates(family, use, now)


def unused_extra(cands, stale, st, now, days=UNUSED_DAYS, limit=None):
    """R6642: the candidates not already in the review as stale and not put in a review in the last `days` days
    (state unused_seen; a kept entry comes back after that if still unused), most-listed first, at most `limit`."""
    seen = st.get('unused_seen') or {}
    names = {n for n, _ in stale}
    rows = sorted(((n, k) for n, k in (cands or {}).items()
                   if n not in names and now - float(seen.get(n) or 0) >= days * 86400), key=lambda x: (-x[1], x[0]))
    return rows[:limit or REVIEW_PART]


ARCHIVE_STEP = ('5) archive: `git -C "{fam}" mv knowledge/<file> knowledge/archive/<file>` (R6638: out of briefs, '
                'hooks, staleness checks and reviews; `ab plan knowledge find --archive` still finds it; moving it '
                'back undoes it). Ask of every entry whether it is worth keeping, not only whether it is right: '
                'archive one that only says something was removed, a one-off event, the user\'s personal matters, '
                'or what a code comment or docs/*.md already says (R6603). An entry marked ARCHIVE CANDIDATE was '
                'listed to workers on several items in the last {ud} days and opened by none (R6642): archive it '
                'unless you find a concrete reason to keep it (name the reason).\n')


def review_body(family, stale, days, pairs=(), cands=None, extra=()):
    """cands ({name: items listed on}, R6642): stale rows of these get the ARCHIVE CANDIDATE mark; extra
    ([(name, items)]): unused entries that are not stale, listed in a section of their own."""
    fam = family.replace('\\', '/')
    kh = kn.home(family).replace('\\', '/')     # R9083-2: knowledge git runs in its home
    cands = cands or {}
    mark = lambda n: (f' ARCHIVE CANDIDATE (listed on {cands[n]} items in {UNUSED_DAYS} days, opened on none)'  # noqa
                      if n in cands else '')
    ex = ('\n'.join(f'- knowledge/{n}: ARCHIVE CANDIDATE (listed on {k} items in {UNUSED_DAYS} days, opened on '
                    'none; not stale)' for n, k in extra))
    ex_sec = ((f'Unused entries (R6642): not stale, but listed to workers again and again and never opened. For '
               f'each: archive it (step 5), or keep it for a concrete reason; a kept one is listed again after '
               f'{UNUSED_DAYS} days if still unused.\n{ex}\n\n') if extra else '')
    if not stale and not extra:
        return (pairs_section(family, pairs) + f'\nRun `ab plan lint "{fam}"`, then `git -C "{kh}" commit -m '
                '"R<id>: cross-check knowledge" -- knowledge/<files>`.')
    rows = '\n'.join(f'- knowledge/{n}: {_str(fm, "stale")} (stale since {_str(fm, "stale_since") or "?"}; '
                     f'anchor {_str(fm, "anchor") or "-"}){mark(n)}' for n, fm in stale)
    tail = f'\n\n{pairs_section(family, pairs)}' if pairs else ''
    head = (f'{len(stale)} knowledge entr{"y is" if len(stale) == 1 else "ies are"} marked stale by reconcile (R2155): '
            'the code it is about changed since its as_of, its expires date passed, its until item is done, or it '
            'still uses a name brickyard renamed ("renamed in brickyard": put in the new name, then stamp). Stale '
            'entries do not count as knowledge (a "knowledge:" line naming one is refused). '
            f'Unreviewed ones are deleted {days} days after being marked.\n\n{rows}\n\n') if stale else ''
    return (head + ex_sec +
            'For each, read the entry and what changed (`git -C <repo> log <as_of>..HEAD -- <path>`), then one of:\n'
            f'1) still right, checked against the code as it is now: `ab plan knowledge stamp "{fam}" '
            'knowledge/<file>` (new as_of, ends the mark).\n'
            '2) partly wrong, or it reads as a per-task history (R-id paragraphs, old and new numbers side by side; '
            'the lint names these): rewrite it to what holds now, R ids go to evidence:, then stamp it the same '
            'way (R474). A measured number the change made out of date: re-measure and replace it, or delete it; '
            'never keep it with a note like "measured before the change" (R12676).\n'
            f'3) obsolete or superseded: `git -C "{kh}" rm -q knowledge/<file>` (history stays in git log).\n'
            '4) a stable rule ("always/never do X", unchanged for a while): move it where it is enforced or always '
            'read, then delete the entry (R2128 option B): best into code or a test; a short line used by almost '
            'every task into the worker brief / rules; a convention for one area into that area\'s docs/*.md or a '
            'code comment. This card changes only knowledge/ (modify: no, R8894): keep the entry and name it in the '
            'result as a move candidate, with where it would go. Anything in the '
            'user\'s home config (skills, hooks, settings): ask the user, keep the entry.\n'
            + ARCHIVE_STEP.format(fam=kh, ud=UNUSED_DAYS) +
            f'Run `ab plan lint "{fam}"`, then `ab plan knowledge commit "{fam}" -m "R<id>: review knowledge" '
            'knowledge/<files>` '
            '(an archived entry: both knowledge/<file> and knowledge/archive/<file>). '
            'In the result list every entry: stamped (name the file or function you compared it with) / rewritten '
            '/ deleted / moved (where) / archived / kept, with the reason.' + tail)


def review_gate(view, policy, now):
    """-> 'open' (a knowledge review is open or claimed), 'cooldown' (the last one closed less than
    knowledge_review_cooldown ago) or None (a review may be posted now)."""
    items = [i for i in view['items'].values() if i.get('type') == REVIEW_TYPE]
    if any(i['state'] in ('open', 'claimed') for i in items):
        return 'open'
    last = max([i.get('closed_t') or 0 for i in items] + [0])
    if last and now - last < float(policy.get('knowledge_review_cooldown') or 0):
        return 'cooldown'
    return None


def request_review(family, name, board_root, view, policy, now, stale, wl_for=None, pairs=(), unused=None):
    """unused (R6642): a function -> (archive candidates {name: items}, [(name, items)] of them not stale) or None,
    called only when a review is really posted."""
    gate = review_gate(view, policy, now)
    if gate:
        return gate
    wl = wl_for(view, name) if wl_for else None
    if not wl:
        return 'no-workload'
    if callable(pairs):     # R3634: check passes a function; the scoring runs only here
        pairs = pairs()
        if not stale and not pairs:
            return 'none'
    cands, extra = unused() if callable(unused) else (None, ())    # R6642
    days = int(float(policy.get('knowledge_stale_delete') or 0) // 86400)
    board = Board(board_root, clock=lambda: now)
    groups = review_parts(stale)
    for k, part in enumerate(groups):
        mine = pairs if k == 0 else ()      # the cross-check goes with the first part only
        ext = extra if k == 0 else ()       # so do the unused entries that are not stale
        what = [f'{len(part)} stale entr{"y" if len(part) == 1 else "ies"} to review (re-stamp / rewrite / delete / '
                'move / archive)'] if part else []
        if mine:
            what.append(f'{len(mine)} user/env/tool entr{"y" if len(mine) == 1 else "ies"} to cross-check for '
                        'contradictions')
        if ext:
            what.append(f'{len(ext)} unused entr{"y" if len(ext) == 1 else "ies"} to archive or keep')
        n = f' (part {k + 1}/{len(groups)})' if len(groups) > 1 else ''
        body = review_body(family, part, days, mine, cands, ext)
        if n:
            body = (f'Part {k + 1} of {len(groups)} of one review (R6536): the other parts, posted with it, list the '
                    'other stale entries for other workers; review only the entries below.\n\n' + body)
        # R8894: a review changes only the plan's knowledge/ (open to an unauthorized card): modify False
        board.post('request', wl, 'reconcile', 'knowledge: ' + '; '.join(what) + n, body, type=REVIEW_TYPE,
                   modify=False)
    return 'posted'


# R6536: one worker took 147 min over 33 stale entries (R6373) while 8 of 10 reviews of 20+ entries ran unsplit;
# the one split into 4 (R4912, 62 entries) took 10 min. So reconcile posts a big review as parts of at most this
# many entries (grouped by anchor), one card each, which idle workers take in parallel.
REVIEW_PART = 8


def review_parts(stale):
    """-> the stale entries in groups of at most REVIEW_PART, sorted by anchor (entries on one area together),
    the groups as even as possible; [[]] when nothing is stale (a cross-check-only review)."""
    if not stale:
        return [[]]
    rows = sorted(stale, key=lambda r: (_str(r[1], 'anchor') or '', r[0]))
    k = -(-len(rows) // REVIEW_PART)
    size = -(-len(rows) // k)
    return [rows[i:i + size] for i in range(0, len(rows), size)]
