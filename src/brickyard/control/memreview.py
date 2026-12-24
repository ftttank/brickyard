"""R13573 (R13311-1 / R13315-1, R13359): the memory that is not knowledge/ goes through the same keep / rewrite /
delete review as the entries (knowstale.review_body), called up when it is written or changed.

The units, each with a text hash (units):
    task_plan.md   one unit per content line of `## Goal` and `## Direction` (the goal and direction the user set)
    skills/<k>/<t> this plan's own rules (<knowledge home>/skills/<k>/<t>/RULE.md, ui/memory.py's 'skills' kind)
    actionrules/<k>/<t>  the rules every family shares: brickyard's prompts/brickyard/actionrules; only in the
                   family whose mapped repos hold that folder (the one that maintains the engine), so one review
                   per change, not one per family
    guardrails.json, approval.json  the family's two configs (<plan>/.brickyard/)
    <file>.prompts.md#<section>  a prompt of the program (promptscan.py, prompttext.py): refusals, bodies of cards the
                   program posts, the brief's joined sentences, the result fields' words; with actionrules. And
                   `.githooks/commit-msg#(module)`, which runs alone (promptscan.STANDALONE)
    user-prefs     the `[user]` section of the user's config.toml (userprefs.path()): one file for the machine,
                   so it goes with actionrules to the engine family
A unit whose hash differs from the one last seen (knowstale.written_entries over state 'mem_seen') is listed in the
next review; the first pass only records the hashes (R13376 went through the stock); what a review listed is taken
as seen once that review is over, so its own change calls up no new one. The `watch:` lines are no text of a rule
(_sig), and the program's prompts are recorded without a card the first time they are looked at (take_as_seen).

R16904: the code a prompt depends on changed, its own text did not (code_moved). A rule names that code in `watch:`,
a program prompt too (`#<symbol>` is its own function). As for a knowledge entry (knowstale.name_check): a
change of it counts only when the changed lines touch a name the prompt mentions, or the symbol its watch names. The prompt is then in the next review with what moved and its `stale_if`. Only the repositories' HEADs of
the last pass are kept (state 'mem_heads'), and what waits for a review ('mem_moved').

A model that never ran before calls nothing up (R19327): what it does well or badly shows only once it has worked for
a while, and then the user starts Reflect or names the prompt.

Who decides (the review's text, section): rules by misfiring, duplication and whether there is a clear moment that
calls on them; a misfiring or duplicate rule (or sentence of one) is deleted by the reviewer without asking
(R13323, R13340 as changed in R13373), no record of a rule's effect is kept; a plan rule is changed in place (same
repository as knowledge/), a shared rule through a card to the brickyard workload (engine code, merge queue); both
without the user's tick: the review and its cards carry `modify: prompts` (R16901, promptscope.py). The
goal, the direction and the preferences only the user decides (R13315); the two configs too (dropping an approval
class widens permissions, R1446; a guardrail is a number the user watches): the reviewer asks the user in one
question card. A goal/direction line is listed by its text, not its line number (lines move)."""
import hashlib
import os
import re
from collections import namedtuple

from .. import knowledge as kn
from .. import promptclass, promptscan
from ..frontmatter import front_matter
from ..promptscope import RULES_DIR, is_engine
from ..prompttext import EXT, rel_of, texts
from .common import paths

TEXT = texts(__file__)
SECTIONS = ('goal', 'direction')
PREFS = 'user-prefs'
ENGINE = promptscan.ENGINE
_USER_SEC_RE = re.compile(r'^\s*\[user\]\s*$(.*?)(?=^\s*\[|\Z)', re.M | re.S)


_NOT_TEXT_RES = [re.compile(r'\A(---\n(?:(?!---\n).*\n)*?)' + k + r':.*\n(?:[ \t]+-.*\n)*') for k in ('watch', 'class')]


def _sig(text):
    """A hash of the text; a rule's `watch:` and `class:` lines (what calls the review up, not what an instance reads)
    left out."""
    text = (text or '').replace('\r\n', '\n')
    for r in _NOT_TEXT_RES:
        text = r.sub(r'\1', text)
    return hashlib.sha1(text.encode('utf-8')).hexdigest()[:16]


def _read(p):
    try:
        with open(p, encoding='utf-8', errors='replace', newline='') as fh:
            return fh.read()
    except OSError:
        return None


def plan_lines(text):
    """-> the content lines (stripped; comments and blank lines dropped) of the Goal and Direction sections."""
    from .planschema import _content, _sections
    out = []
    for name, _, body in _sections(text or ''):
        if name in SECTIONS:
            out += [ln.strip() for ln in _content(body) if ln.strip()]
    return out


def engine_repo(repo_map):
    """-> the mapped repo that holds brickyard's shared rules (prompts/brickyard/actionrules), or ''."""
    for k in sorted(repo_map or {}):
        root = repo_map[k]
        if is_engine(root):
            return root
    return ''


def _rule_dirs(base):
    """-> [(k/t, RULE.md path)] of a skills folder (<base>/<k>/<t>/RULE.md)."""
    out = []
    try:
        kinds = sorted(os.listdir(base))
    except OSError:
        return out
    for k in kinds:
        try:
            topics = sorted(os.listdir(os.path.join(base, k)))
        except OSError:
            continue
        for t in topics:
            p = os.path.join(base, k, t, 'RULE.md')
            if os.path.isfile(p):
                out.append((f'{k}/{t}', p))
    return out


def files(family, repo_map):
    """-> {unit name or 'task_plan.md': path} of every file a unit is read from (prefs: the config.toml)."""
    from ..daemon.policy import APPROVAL_FILE
    from ..guardrails import spec_path
    out = {'task_plan.md': paths(family)['plan'], 'guardrails.json': spec_path(family),
           'approval.json': os.path.join(family, kn.HOME_DIR, APPROVAL_FILE)}
    out.update({f'skills/{n}': p for n, p in _rule_dirs(os.path.join(kn.home(family), 'skills'))})
    eng = engine_repo(repo_map)
    if eng:
        from .. import userprefs
        out.update({f'actionrules/{n}': p
                    for n, p in _rule_dirs(os.path.join(eng, *RULES_DIR.split('/')))})
        out[PREFS] = userprefs.path()
    return out


def units(family, repo_map):
    """-> ({unit: text hash}, {unit: goal/direction line text}, {rule or program prompt: Dep}). A task_plan.md line
    is the unit 'task_plan.md#<hash of the line>'; a missing file is no unit."""
    sigs, lines, deps = {}, {}, {}
    for n, p in files(family, repo_map).items():
        text = _read(p)
        if text is None:
            continue
        if n == 'task_plan.md':
            for ln in plan_lines(text):
                s = _sig(ln)
                sigs[f'task_plan.md#{s}'] = s
                lines[f'task_plan.md#{s}'] = ln
        elif n == PREFS:
            m = _USER_SEC_RE.search(text)
            if m and m.group(1).strip():
                sigs[n] = _sig(m.group(1).strip())
        else:
            sigs[n] = _sig(text)
            if n.endswith('.json'):
                continue
            deps[n] = rule_dep(text)
    eng = engine_repo(repo_map)
    for n, u in (promptscan.units(eng) if eng else {}).items():
        sigs[n] = _sig(u.text)
        deps[n] = Dep([*u.own, *u.watch], u.text, '', symbols_of(u.watch), u.classes)
    return sigs, lines, deps


# what a prompt depends on: watch (None: the rule does not say), the text its names are looked for in, its stale_if, the
# symbols its watch names (its own function is none: that every edit of it touches its name says nothing), its classes
Dep = namedtuple('Dep', 'watch text stale_if named classes', defaults=(None,))


def symbols_of(watch):
    """['brickyard:a.py#B.m', 'brickyard:c.py'] -> ['m']."""
    return sorted({w.rsplit('#', 1)[1].rsplit('.', 1)[-1] for w in watch or () if '#' in w})


def watch_of(fm):
    """-> the `watch:` values of a rule's front matter; [] for `none (<why>)`, None when it has no such line."""
    vals = kn.as_list(fm.get('watch'))
    if not vals:
        return None
    return [] if vals[0].lower().split('(')[0].strip() == 'none' else vals


def rule_dep(text):
    fm = front_matter(text) or {}
    said = [str(fm.get(k) or '') for k in ('brief', 'stale_if', 'when', 'head')]
    body = re.sub(r'\A---\r?\n.*?\r?\n---[ \t]*\r?\n', '', text, count=1, flags=re.S)
    return Dep(watch_of(fm), '\n'.join(said + [body]), said[1], symbols_of(watch_of(fm)),
               promptclass.read(fm.get('class')))


def is_program(name):
    """Is the unit a prompt of the program (`<file>.prompts.md#<section>`)?"""
    return '#' in name and not name.startswith('task_plan.md#')


# how the program's prompts are kept: 3 = under prompts/ (R18242), 2 = text files among the code (R17242), True = in it
FORM = 3


def _new_name(n):
    """A unit of form 2 (src/brickyard/x.prompts.md#no) by its name in form 3."""
    file, _, section = n.partition('#')
    return f'{rel_of(file[:-len(EXT)] + ".py")}#{section}' if file.endswith(EXT) else n


def take_as_seen(st, sigs):
    """The first pass that knows the program's prompts records them and lists none (the stock is gone through apart,
    R16888-10); one written later is new text and is listed. R17242: so does the first pass after they moved to the
    text files, word for word under new names. -> the units taken as seen."""
    mine = {n: s for n, s in sigs.items() if is_program(n)}
    if mine and st.get('mem_program') == 2:     # only their folder changed: what waits for a review goes on waiting
        for k in ('mem_seen', 'mem_moved'):
            if isinstance(st.get(k), dict):
                st[k] = {_new_name(n): v for n, v in st[k].items()}
        st['mem_program'] = FORM
    if not mine or st.get('mem_program') == FORM:
        return set()
    if isinstance(st.get('mem_seen'), dict):
        st['mem_seen'] = {**mine, **st['mem_seen']}
    st['mem_program'] = FORM
    return set(mine)


def code_moved(deps, st, repo_map, skip=()):
    """-> {unit: why} of the prompts whose code changed since the last pass, with those still waiting for a review.
    skip: units taken as seen in this pass (take_as_seen): the change that moved their words out is no change of
    what they say."""
    from . import knowstale as ks
    moved = st['mem_moved'] = {n: w for n, w in (st.get('mem_moved') or {}).items() if n in deps}
    deps = {n: d for n, d in deps.items() if d.watch and n not in skip}
    repos = dict(repo_map)
    eng = engine_repo(repo_map) or ks.engine_root()
    if eng:
        repos[ENGINE] = eng
    used = {k for d in deps.values() for k in ks._code_paths({'watch': d.watch}, repos)}
    heads = {}
    for k in used:
        rc, out = ks._git(['rev-parse', 'HEAD'], repos[k])
        if rc == 0:
            heads[k] = out.strip()
    last = st.get('mem_heads') or {}
    # a HEAD git no longer has (history replaced): counted from now on
    base = {k: last[k] for k in heads if last.get(k) and last[k] != heads[k]
            and ks._git(['cat-file', '-e', last[k] + '^{commit}'], repos[k])[0] == 0}
    now = {**last, **heads}
    log = ks.touched_files(repos).commits
    logs = {k: log(k, base[k], heads[k]) for k in base}
    changed = _changed(repos, base, heads)
    found = {}
    for n, d in deps.items() if base and None not in logs.values() else ():
        files = {} if n in moved else changed(d.watch, logs)
        if files:
            found[n] = files
    # the changed lines are read once for all of them: hundreds of prompts watch the same few files
    lines = ks._changed_lines({'watch': sorted({w for n in found for w in deps[n].watch})}, repos, heads, base) \
        if found else []
    if None in logs.values() or lines is None:      # git can't tell: the next pass looks at the same commits again
        now.update(base)
        found = {}
    for n, files in found.items():
        d = deps[n]
        mine = [r for r in lines if r[1] in files.get(r[0], ())]
        k, fs = sorted(files.items())[0]
        rows = [h for h, touched in logs[k] if fs & set(touched)]
        sha, day, subj = (rows[-1].split(' ', 2) + ['', ''])[:3]       # the oldest one
        why = TEXT('code-moved', n=len(rows), files=", ".join(f"{k}:{f}" for f in sorted(fs)[:3]), sha=sha, day=day,
                   subject=subj[:50])
        names = {*ks.entry_names(d.text), *d.named}
        hit = ks.names_hit(sorted(names), mine, repos, heads, d.named)
        if hit or not names and not is_program(n):      # a rule that names nothing: as an entry that does
            moved[n] = ks.with_names(why, hit) if hit else why
    st['mem_heads'] = now
    return moved


def _changed(repos, base, heads):
    """-> changed(watch, logs): {repo: the files that moved the prompt between the two HEADs}: a watched file or one in
    a watched folder; with `#symbol` only when that symbol's text differs (one found on neither side: by its file, as
    for a knowledge entry, knowstale._symbol_moved). The two ends are compared, not each commit: a pass after a long
    review covers dozens."""
    from . import knowstale as ks

    def differs(k, f, sym):
        before, after = (ks._symbol_at(repos[k], h[k], f, sym) for h in (base, heads))
        return before is None and after is None or before != after

    def changed(watch, logs):
        out = {}
        for k, path, sym, _ in ks._roles({'watch': watch}, repos):
            for f in {f for _, fs in logs.get(k) or () for f in fs if ks._under(f, path)}:
                if not sym or differs(k, f, sym):
                    out.setdefault(k, set()).add(f)
        return out
    return changed


def listing(family, repo_map):
    """-> [(unit, watch values or None, text, its class in words)] of everything the review goes through besides
    knowledge/ (`ab plan prompts`)."""
    sigs, lines, deps = units(family, repo_map)
    fs = files(family, repo_map)
    return [(n, deps[n].watch if n in deps else [],
             deps[n].text if n in deps else lines.get(n) or f'(the user decides: {fs.get(n, "")})',
             (promptclass.words(deps[n].classes) or '(no class)') if n in deps else '-') for n in sorted(sigs)]


def unwatched(family):
    """-> the warnings of `ab plan lint` about this family's own rules: no `watch:` line, or a repo nothing maps; no
    `class:` line, or one that does not parse."""
    out, known = [], {k.casefold() for k in kn.repos(family)} | {ENGINE}
    for n, p in _rule_dirs(os.path.join(kn.home(family), 'skills')):
        fm = front_matter(_read(p) or '') or {}
        w = watch_of(fm)
        try:
            if promptclass.parse(fm.get('class')) is None:
                out.append(TEXT('unwatched.no-class', n=n))
        except ValueError as e:
            out.append(f'skills/{n}: {e}')
        if w is None:
            out.append(TEXT('unwatched.no-watch', n=n))
        out += [TEXT('unwatched.no-repo', n=n, x=x, engine=ENGINE)
                for x in w or () if x.partition(':')[0].casefold() not in known or ':' not in x]
    return out


def fingerprint(family, repo_map):
    """-> a hash of the unit files' paths, sizes and mtimes (os.stat only), for knowstale.gate_key: an edit of
    task_plan.md or config.toml moves no HEAD."""
    h = hashlib.sha1()
    for n, p in sorted(files(family, repo_map).items()):
        try:
            s = os.stat(p)
        except OSError:
            continue
        h.update(f'{n}|{s.st_size}|{s.st_mtime_ns}\n'.encode('utf-8'))
    return h.hexdigest()[:16]


def rows(names, lines, family, repo_map, written, moved, deps):
    """-> [(listed name, row text)] of the review's memory part, one row per file (the goal/direction lines of
    task_plan.md go under one row, each quoted). written: those whose text changed; moved {unit: why}, deps:
    code_moved."""
    fs = files(family, repo_map)

    def why(n):
        d = deps.get(n)
        out = '; '.join(([TEXT('why')] if n in written else [])
                        + ([TEXT('why.code', moved=moved[n])
                            if n not in written else TEXT('why.code-too', moved=moved[n])] if n in moved else []))
        if d and d.watch is None:
            out += TEXT('why.no-watch')
        if d and d.classes:
            out += TEXT('why.class', classes=promptclass.words(d.classes))
        elif d and not is_program(n):
            out += TEXT('why.no-class')
        return out + (TEXT('why.stale-if', stale_if=d.stale_if) if d and d.stale_if else '')
    out = []
    plan = [lines[n] for n in names if n.startswith('task_plan.md#') and n in lines]
    if plan:
        quoted = '\n'.join(f'    > {ln}' for ln in plan)
        out.append(('task_plan.md', TEXT('row.plan-lines', n=len(plan), many=len(plan) > 1, why=TEXT('why'),
                                         path=fs["task_plan.md"], quoted=quoted)))
    for n in names:
        if n.startswith('task_plan.md#'):
            continue
        p = fs.get(n, '').replace('\\', '/')
        if n.startswith('skills/'):
            what = TEXT('row.skill', why=why(n), path=p)
        elif n.startswith('actionrules/'):
            what = TEXT('row.actionrule', why=why(n), path=p)
        elif is_program(n):
            what = TEXT('row.program', why=why(n))
        elif n == PREFS:
            what = TEXT('row.prefs', path=p, why=TEXT('why'))
        else:
            what = TEXT('row.config', why=TEXT('why'), path=p)
        out.append((n, what))
    return out


def section(mem_rows):
    """The review's part for the memory that is not knowledge/ (mem_rows: rows())."""
    lines = '\n'.join(TEXT('section.row', n=n, what=what) for n, what in mem_rows)
    return TEXT('section', lines=lines)
