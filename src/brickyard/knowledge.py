"""Where a plan family keeps its knowledge (R1027 / R1351).

A plan dir with a `knowledge/` subdirectory keeps one file per entry: `knowledge/<slug>.md` with a front-matter
header (`title:`, `evidence:`, ...), committed to the plan's git repo after the plan lint passes. A plan dir
without it keeps the older single `findings.md` with `###` entries. Only plans that already have `knowledge/`
use the new rules (R1125 Q3=A); everything else behaves as before.
"""
import json
import os
import re

KNOWLEDGE_DIR = 'knowledge'
FINDINGS = 'findings.md'
FILE_BUDGET = 6 * 1024      # R1125 Q4: one entry file; R2834: 4KB -> 6KB
# R2137: the whole-dir cap (40KB, R1125 Q4 / R1880's 90%->75% trim) is gone; the size is shown in the console's
# Cost & health panel instead, and stale entries are to be found by their anchor (R2132), not by a size cap

_TITLE_RE = re.compile(r'^title\s*:\s*(.+?)\s*$', re.M)


HOME_DIR = '.brickyard'     # R9083-2: <Code repo main checkout>/.brickyard holds knowledge/ and skills/
_REPOS_MEMO = {}            # (plan dir, policy file, its mtime) -> the family's Code checkouts


def _code_checkouts(plan_dir):
    """-> the family's Code main checkouts (policy `worktrees.*.repo`, in order; not Reference `code_repos`)."""
    from .daemon.policy import global_policy_path, read_policy_raw
    g = global_policy_path()
    try:
        mt = os.path.getmtime(g) if g else None
    except OSError:
        mt = None
    key = (os.path.normcase(os.path.abspath(plan_dir)), g, mt)
    if key not in _REPOS_MEMO:
        try:
            wts = read_policy_raw(plan_dir).get('worktrees')
        except Exception:   # an unreadable layer: no Code, the plan folder holds the knowledge
            wts = None
        out = []
        for c in (wts.values() if isinstance(wts, dict) else ()):
            r = c.get('repo') if isinstance(c, dict) else None
            if isinstance(r, str) and os.path.isabs(r) and r not in out:
                out.append(r)
        if len(_REPOS_MEMO) > 64:
            _REPOS_MEMO.clear()
        _REPOS_MEMO[key] = out
    return _REPOS_MEMO[key]


def code_home(plan_dir):
    """R9083-2 -> `<main checkout>/.brickyard` of the first of the family's Code repos that has that folder, else ''.
    Knowledge is a file to push with the code (R8095, R8173): a family with a Code repo keeps knowledge/ and
    skills/ there, so a member's clone has them. A Code repo without .brickyard/ (not moved yet; a repo pushed to a
    public origin) keeps them in the plan folder: the folder is made by the one import commit, never here."""
    if not plan_dir:
        return ''
    for r in _code_checkouts(plan_dir):
        h = os.path.join(r, HOME_DIR)
        if os.path.isdir(h):
            return os.path.normpath(h).replace('\\', '/')     # posix, as briefs write paths
    return ''


def knowledge_repo(plan_dir):
    """R11095-1 -> `<plan folder>/.brickyard` (posix) when it is a git repository of its own (has `.git`), else ''.
    The family's knowledge repository: only knowledge/ and skills/, with a private remote, never a branch of the
    Code repo (which is to go public, R11120). The plan folder's own git ignores it; the push thread (cloudsync)
    pulls and pushes it whenever it has a remote, Cooperate on or off."""
    if not plan_dir:
        return ''
    h = os.path.join(plan_dir, HOME_DIR)
    return os.path.normpath(h).replace('\\', '/') if os.path.exists(os.path.join(h, '.git')) else ''


def repo_branch(repo):
    """-> the branch the checkout `repo` is on (read from .git/HEAD, no git process), else 'master'."""
    try:
        with open(os.path.join(repo, '.git', 'HEAD'), encoding='utf-8') as fh:
            head = fh.read().strip()
    except OSError:
        return 'master'
    return head[len('ref: refs/heads/'):] if head.startswith('ref: refs/heads/') else 'master'


CARD_HOME_ENV = 'AB_KNOWLEDGE_HOME'     # R11131-1: the instance's card knowledge worktree (daemon sets it)
CARD_DIR = ('_runtime', 'kwt')          # <plan folder>/_runtime/kwt/<card id>: one checkout per card
CARD_BRANCH = 'card/'                   # its branch in the knowledge repository: card/<card id>


def card_path(plan_dir, iid):
    """R11131-1 -> `<plan folder>/_runtime/kwt/<iid>` (posix): where card `iid`'s knowledge worktree is."""
    return os.path.normpath(os.path.join(plan_dir, *CARD_DIR, iid)).replace('\\', '/')


def card_home(plan_dir, iid):
    """R11131-1 -> card_path when it is a checkout (has `.git`), else ''."""
    if not plan_dir or not iid:
        return ''
    p = card_path(plan_dir, iid)
    return p if os.path.exists(os.path.join(p, '.git')) else ''


def _env_card_home(plan_dir):
    """R11131-1: AB_KNOWLEDGE_HOME when it is a card knowledge worktree of THIS plan folder (an instance reading
    another family's knowledge gets that family's home, not its own card's)."""
    h = os.environ.get(CARD_HOME_ENV)
    if not h or not plan_dir or not os.path.exists(os.path.join(h, '.git')):
        return ''
    root = os.path.normcase(os.path.normpath(os.path.join(plan_dir, *CARD_DIR)))
    if os.path.normcase(os.path.dirname(os.path.normpath(h))) != root:
        return ''
    return os.path.normpath(h).replace('\\', '/')


def home(plan_dir, card=None):
    """R9083-2: the one place that says where a family's knowledge/ and skills/ are. R11095-1: the knowledge
    repository `<plan folder>/.brickyard` first (knowledge_repo); a family not moved yet: code_home, else the plan
    folder (a family without Code: it cannot cooperate, R9104-1). task_plan.md, _board and _runtime stay in the
    plan folder either way. Git commands on knowledge run in this folder (`git -C <home> commit -- knowledge/<f>`).
    R9045-4: on a member's machine (AB_REMOTE, brickyard.remote) it is the member's clone of the knowledge
    repository (R11202), whatever plan_dir says: the owner's plan folder is not on that disk.
    R11131-1: a worker writes knowledge in its card's own knowledge worktree (card_home: `card` given, or the
    instance's AB_KNOWLEDGE_HOME), never in the knowledge repository's main checkout: the daemon is its one
    writer and merges the card's branch when the card takes effect (daemon/knowtrees.py)."""
    if os.environ.get('AB_REMOTE'):
        from .remote import remote_home
        r = remote_home()
        if r:
            return r
    c = card_home(plan_dir, card) if card else _env_card_home(plan_dir)
    return c or knowledge_repo(plan_dir) or code_home(plan_dir) or plan_dir


def commit_lock(kh):
    """R9083-3: the lock a commit in the knowledge home `kh` takes. R11095-1: a knowledge repository (kh has its own
    `.git`) takes its own base lock, the one the push thread fast-forwards and merges it in; `<main checkout>/
    .brickyard` the Code repo's base lock (the merge train's); a plan folder none (no train or thread moves it)."""
    import contextlib
    from .lock import base_lock
    kh = os.path.normpath(kh or '')
    if os.path.basename(kh) == HOME_DIR and os.path.exists(os.path.join(kh, '.git')):
        return base_lock(kh)
    if os.path.basename(kh) == HOME_DIR:
        return base_lock(os.path.dirname(kh))
    return contextlib.nullcontext()


def knowledge_dir(plan_dir):
    """-> `<home>/knowledge` when it is a directory, else ''."""
    if not plan_dir:
        return ''
    d = os.path.join(home(plan_dir), KNOWLEDGE_DIR)
    return d if os.path.isdir(d) else ''


ARCHIVE_DIR = 'archive'     # R6638: knowledge/archive/ -- kept for history, out of every live path (below)


def archive_dir(plan_dir):
    """R6638: -> `<plan_dir>/knowledge/archive` when it is a directory, else ''. Archived entries (a removed
    feature, a study / paper note, a one-off) stay in git but are not live knowledge: every reader that lists
    entries uses entry_files(knowledge_dir) = only files directly under knowledge/, so the start brief and file
    hook matching (knowhints, file_knowledge), staleness and review items (knowstale), the size and lint counts
    and Reflect's reading leave them out. Only `ab plan knowledge find|list --archive` look in here, and a
    'knowledge: <x>' line may still cite one (names())."""
    kd = knowledge_dir(plan_dir)
    d = os.path.join(kd, ARCHIVE_DIR) if kd else ''
    return d if d and os.path.isdir(d) else ''


def entry_files(kdir):
    """-> sorted paths of the `*.md` entry files directly under kdir."""
    try:
        names = os.listdir(kdir)
    except OSError:
        return []
    return sorted(os.path.join(kdir, n) for n in names
                  if n.endswith('.md') and os.path.isfile(os.path.join(kdir, n)))


def _unquote(s):
    s = s.strip()
    if s.startswith('"'):           # R1350's migration writes JSON-quoted titles
        try:
            v = json.loads(s)
            if isinstance(v, str):
                return v.strip()
        except ValueError:
            pass
    if len(s) >= 2 and s[0] == s[-1] and s[0] in '"\'':
        s = s[1:-1]
    return s.strip()


def _header(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            text = fh.read(8192)
    except OSError:
        return ''
    if not text.startswith('---'):
        return ''
    end = text.find('\n---', 3)
    return text[3:end if end > 0 else len(text)]


def entry_title(path):
    """-> the front-matter `title:` of a knowledge file, or ''."""
    m = _TITLE_RE.search(_header(path))
    return _unquote(m.group(1)) if m else ''


_AS_OF_RE = re.compile(r'^as_of\s*:\s*(.*?)\s*$', re.M)


def entry_as_of(path):
    """-> the front-matter `as_of:` of a knowledge file, or ''."""
    m = _AS_OF_RE.search(_header(path))
    return _unquote(m.group(1)) if m else ''


# R11095-3: what reconcile computes about an entry (stale and why, since when; the as_of it re-stamped to) is
# runtime state, not knowledge: it lives in <plan>/_runtime/knowledge-marks.json, never in the entry file, so the
# staleness pass makes no knowledge commit (168 of 285 knowledge-only master commits since 12-06 were such marks).
#   {"stale": {"<file>.md": {"why", "since": YYYY-MM-DD, "as_of": the file's as_of when marked}},
#    "stamp": {"<file>.md": {"from": the file's as_of, "to": the as_of reconcile re-stamped it to}}}
# Both hold only while the file's own as_of is the one they were made against: `ab plan knowledge stamp` writes a
# new as_of into the file, which ends them without touching this file (no race with the daemon's write).
MARKS_FILE = 'knowledge-marks.json'


def marks_path(plan_dir):
    return os.path.join(os.path.abspath(plan_dir), '_runtime', MARKS_FILE)


def read_marks(plan_dir):
    """-> {'stale': {...}, 'stamp': {...}} (see MARKS_FILE); empty parts when the file is missing or unreadable."""
    try:
        with open(marks_path(plan_dir), encoding='utf-8') as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        m = {}
    m = m if isinstance(m, dict) else {}
    return {k: m[k] if isinstance(m.get(k), dict) else {} for k in ('stale', 'stamp')}


def write_marks(plan_dir, marks):
    p = marks_path(plan_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(marks, fh, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)


def stale_mark(marks, name, file_as_of):
    """-> the entry's stale mark {'why', 'since', 'as_of'} while it still holds (the file's as_of unchanged), else
    None."""
    m = (marks.get('stale') or {}).get(name)
    return m if isinstance(m, dict) and m.get('why') and (m.get('as_of') or '') == (file_as_of or '') else None


def effective_as_of(marks, name, file_as_of):
    """-> the as_of the staleness check counts from: reconcile's re-stamp while the file's as_of is the one it
    re-stamped, else the file's own."""
    s = (marks.get('stamp') or {}).get(name)
    if isinstance(s, dict) and s.get('to') and (s.get('from') or '') == (file_as_of or ''):
        return s['to']
    return file_as_of or ''


def with_marks(fm, name, marks):
    """-> a copy of the entry's front matter as the staleness rules see it: as_of = effective_as_of, plus `stale` /
    `stale_since` from a mark that still holds."""
    raw = fm.get('as_of') if isinstance(fm.get('as_of'), str) else ''
    out = {k: v for k, v in fm.items() if k not in ('stale', 'stale_since')}
    eff = effective_as_of(marks, name, raw.strip())
    if eff:
        out['as_of'] = eff
    m = stale_mark(marks, name, raw.strip())
    if m:
        out['stale'], out['stale_since'] = m['why'], m.get('since') or ''
    return out


def stale_names(plan_dir):
    """-> the entry file names under knowledge/ that carry a stale mark that still holds."""
    kd = knowledge_dir(plan_dir)
    marks = read_marks(plan_dir)
    if not kd or not marks['stale']:
        return set()
    return {n for n in marks['stale'] if os.path.isfile(os.path.join(kd, n))
            and stale_mark(marks, n, entry_as_of(os.path.join(kd, n)))}


def names(plan_dir):
    """-> the set of names a 'knowledge: <x>' line may cite: every entry's slug (file name without .md) and its
    title when the plan has knowledge/, plus every `###` heading of findings.md (both are accepted so a result
    written before or after the switch is not refused). R2155: entries reconcile marked stale are left out until
    re-checked (`ab plan knowledge stamp` ends the mark). R6638: archived entries (knowledge/archive/) count too."""
    out = set()
    kd, ad = knowledge_dir(plan_dir), archive_dir(plan_dir)
    stale = stale_names(plan_dir)
    for p in (entry_files(kd) if kd else []) + (entry_files(ad) if ad else []):
        if os.path.dirname(p) == kd and os.path.basename(p) in stale:
            continue
        out.add(os.path.basename(p)[:-3])
        t = entry_title(p)
        if t:
            out.add(t)
    try:
        with open(os.path.join(plan_dir, FINDINGS), encoding='utf-8', errors='replace') as fh:
            out |= {ln[4:].strip() for ln in fh if ln.startswith('### ')}
    except OSError:
        pass
    return out


NONE_WORDS = {'none', 'nothing', 'n/a', '无', '没有', '无新知识'}


def _norm(s):
    s = re.sub(r'^[#\s`*"\'“”]+|[\s`*"\'“”.。]+$', '', s or '')
    if s.endswith('.md'):
        s = s[:-3]
    return ' '.join(s.split()).casefold()


def cites_known(cited, known):
    """True when a 'knowledge: <cited>' value names an entry: 'none', an exact slug/title (case, spaces, a leading
    '###', quotes and a '.md' ignored), or the start of a title (titles carry '(R…, date)' tails)."""
    c = _norm(cited)
    if not c or c in NONE_WORDS or c.split(' ')[0] in NONE_WORDS:
        return True
    ks = {_norm(k) for k in known}
    return c in ks or any(k.startswith(c) for k in ks if len(c) >= 8)


def usage(plan_dir):
    """-> (total bytes of knowledge/*.md, [(name, bytes) of files over FILE_BUDGET]) or None without knowledge/."""
    kd = knowledge_dir(plan_dir)
    if not kd:
        return None
    total, big = 0, []
    for p in entry_files(kd):
        try:
            with open(p, 'rb') as fh:
                n = len(fh.read())
        except OSError:
            continue
        total += n
        if n > FILE_BUDGET:
            big.append((os.path.basename(p), n))
    return total, big


def size(plan_dir):
    """R2137: -> {'bytes', 'files'} of knowledge/*.md, or None without knowledge/ (console Cost & health)."""
    kd = knowledge_dir(plan_dir)
    if not kd:
        return None
    files = [p for p in entry_files(kd) if os.path.basename(p)[0] not in '_.']   # as the plan lint counts them
    total = 0
    for p in files:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return {'bytes': total, 'files': len(files)}


# ---------------------------------------------------------------- anchors (R2132 / R2137 / R2154)
# Every entry names the one object it is about in `anchor:` (unique across the dir; `<path>#<symbol>` names a part
# of a file: unique with the fragment, found and aged by the file, R442), optionally more paths it
# depends on in `watch:` (may overlap), and `as_of:` (the anchor repo's HEAD, a tool version or a date) which
# `ab plan knowledge stamp` fills in. Code anchors are `<repo>:<path>` (a directory anchor ends in '/' or not, it
# covers everything under it); the repo name maps to a checkout via policy.json (`code_repos`, else the basename of
# each `worktrees.*.repo`). `user:` / `env:` anchors have no code to go stale with, so they need `expires:`
# (YYYY-MM-DD or `never`).

NON_CODE_KINDS = ('user', 'env')
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def as_list(v):
    """A front-matter value -> list of strings: a block list, `[a, b]` or `a, b`."""
    if isinstance(v, list):
        items = v
    else:
        s = (v or '').strip()
        if s.startswith('[') and s.endswith(']'):
            s = s[1:-1]
        items = s.split(',')
    return [x for x in (_unquote(str(i)) for i in items) if x]


def norm_anchor(a):
    """'Brickyard:src\\x/' -> 'brickyard:src/x'. Case-folded (Windows paths), '\\' -> '/', no leading './',
    no trailing '/'. A value without ':' comes back case-folded as is (the lint calls it malformed)."""
    a = (a or '').strip().replace('\\', '/')
    kind, sep, rest = a.partition(':')
    if not sep:
        return a.casefold()
    rest = re.sub(r'/+', '/', rest.strip())
    while rest.startswith('./'):
        rest = rest[2:]
    return f'{kind.strip().casefold()}:{rest.rstrip("/").casefold()}'


_FRAGMENT_RE = re.compile(r'[#:][^/]*$')
FILE_ENTRIES_MAX = 5        # R442: more entries than this on one file -> lint warning (merge first); R2834: 3 -> 5
# R474: an entry says what holds now; what it replaced goes (git log keeps it), the R ids go to `evidence:`.
NEAR_FULL = FILE_BUDGET * 9 // 10       # at or over this -> lint warning: rewrite or split before it hits the cap
HISTORY_LINES_MAX = 2                   # more body lines led by an R id / a date -> lint warning: reads as a log
_HISTORY_LINE_RE = re.compile(r'^\s*(?:[-*]\s+)?(?:R\d+\b|\d{4}-\d{2}-\d{2}\b)')


def body(text):
    """-> an entry's text after its front matter (all of it when there is none)."""
    if not text.startswith('---'):
        return text
    end = text.find('\n---', 3)
    if end < 0:
        return ''
    nl = text.find('\n', end + 1)
    return text[nl + 1:] if nl >= 0 else ''


def history_lines(text):
    """R474: how many body lines start with an R id or a date ('R133: ...', '- 2026-11-21 ...'): the shape of an
    entry that was appended to per task instead of rewritten to the current state."""
    return sum(1 for ln in body(text).splitlines() if _HISTORY_LINE_RE.match(ln))


def strip_fragment(path):
    """R442: 'src/x.py#Snapshot' / 'src/x.py:orphan_replies' -> 'src/x.py' (the path part after `<kind>:`). An
    anchor may name a symbol inside a file; finding and staleness go by the file."""
    return _FRAGMENT_RE.sub('', path or '')


def anchor_file(anchor):
    """R442: a (normalized) anchor without its `#symbol` fragment: 'brickyard:src/x.py#f' -> 'brickyard:src/x.py'."""
    kind, sep, rest = (anchor or '').partition(':')
    if not sep:
        return strip_fragment(anchor)
    return f'{kind}:{strip_fragment(rest)}'


def covers(anchor, target):
    """-> 'covers' when the normalized anchor is the target or a directory above it, 'inside' when the anchor
    lies under the target directory, else ''. A target with no kind ('src/x.py') matches any code repo.
    R442: a `#symbol` fragment on either side is ignored, so a file lists every entry about a part of it."""
    ka, sepa, pa = anchor.partition(':')
    if not sepa:        # R576: a `watch:` path written without its repo is a path in any code repo, not a kind
        ka, pa = '', anchor     # with an empty path (which covered every kind-less target)
    kt, sep, pt = target.partition(':')
    if not sep:
        kt, pt = '', target
    pa, pt = strip_fragment(pa), strip_fragment(pt)
    if not pa:
        return ''
    if kt and ka and kt != ka:
        return ''
    if ka != kt and (ka in NON_CODE_KINDS + ('tool',) or kt in NON_CODE_KINDS + ('tool',)):
        return ''
    if pa == pt or pa == '' or pt.startswith(pa + '/'):
        return 'covers'
    if pt == '' or pa.startswith(pt + '/'):
        return 'inside'
    return ''


def repos(plan_dir):
    """-> {repo name: checkout path} from the merged raw policy: `code_repos` wins over the worktrees' repos.
    R1109: `code_repos` ({name: path}) is a read-only registration (code map, anchors, as_of, staleness); it is
    not policy `repos` ({workload: path(s)}, AB_REPOS), whose repos `ab done` auto-commits in."""
    from .daemon.policy import read_policy_raw   # R730: family file optional, worktrees may sit in the global file
    try:
        pol = read_policy_raw(plan_dir)
    except Exception:   # an unreadable layer: no repo map rather than a crash
        return {}
    out = {}
    for c in (pol.get('worktrees') or {}).values() if isinstance(pol.get('worktrees'), dict) else ():
        if isinstance(c, dict) and c.get('repo'):
            out[os.path.basename(os.path.normpath(c['repo']))] = os.path.abspath(c['repo'])
    for k, v in (pol.get('code_repos') or {}).items() if isinstance(pol.get('code_repos'), dict) else ():
        if isinstance(v, str) and v:
            out[k] = os.path.abspath(v)
    return out


def path_to_anchor(path, repo_map):
    """An absolute path inside a mapped repo (or one of its `<repo>-wt-*` worktrees) -> '<repo>:<rel>', else ''."""
    p = os.path.abspath(path)
    for name, root in repo_map.items():
        rel = os.path.relpath(p, os.path.dirname(root)) if os.path.splitdrive(p)[0].lower() == \
            os.path.splitdrive(root)[0].lower() else '..'
        parts = rel.replace('\\', '/').split('/')
        base = os.path.basename(root)
        if parts[0] != '..' and (parts[0].lower() == base.lower() or parts[0].lower().startswith(base.lower() + '-wt-')):
            return norm_anchor(f'{name}:{"/".join(parts[1:])}')
    return ''


def find_cmd(lint_cmd):
    """`<ab> plan lint` -> `<ab> plan knowledge`, the command family the write step names."""
    if lint_cmd and lint_cmd.rstrip().endswith(' lint'):
        return lint_cmd.rstrip()[:-len(' lint')] + ' knowledge'
    return 'ab plan knowledge'


def lint_then(plan_dir, lint_cmd=None):
    """The lint step before a knowledge commit (`{lint-then}`): '' when the runtime has no lint command."""
    return f'`{lint_cmd} "{plan_dir}"` until clean, then ' if lint_cmd else ''


def write_pointer(plan_dir, lint_cmd=None, card=None):
    """R531: what the start brief, the knowledge refusal of `ab done` and the flush step say about recording
    knowledge: what to record, where it goes and where the rules are (the skill `value-knowledge`, in this
    plan's layout: knowledge/ or findings.md). R7219: the one short text; the steps themselves (find, rewrite,
    front matter, stamp, commit with the path) are only in the skill `knowledge` (`write_rules`), which reaches
    the instance when it writes an entry (the runtime's hook) or asks (`ab plan knowledge rules`)."""
    from . import actionrules
    know = bool(knowledge_dir(plan_dir))
    return actionrules.render('value-knowledge', {'knowledge': know, 'findings': not know},
                              {'plan': plan_dir, 'khome': home(plan_dir, card),
                               'knowledge-cmd': find_cmd(lint_cmd),
                               'knowledge-brief': actionrules.RULES['knowledge']['brief']})[0]


def write_rules(plan_dir, lint_cmd=None):
    """R531: the full rules for writing a knowledge entry, shown at the moment of writing. Not bound by the
    brief's length guard, so it says what "update" means in full (R465/R524: edits that only append).
    The text is the action rules topic `knowledge` (actionrules/knowledge/RULE.md, R1252; its rule 6 is R1218:
    platform rules a consumer family used to reverse-engineer from knowstale.py into its own notes)."""
    from . import actionrules
    return actionrules.text('knowledge', plan_dir, lint_cmd)
