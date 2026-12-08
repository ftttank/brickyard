"""Plan files as part of the framework (R1517 / R1519): the lint and the archiver for a plan dir.

    ab plan lint <plan_dir> [--json]        knowledge/ problems + budget warnings; exit 1 on a knowledge problem
    ab plan lint --knowledge <knowledge_dir> the knowledge/ admission check alone (exit 1 on any problem)
    ab plan archive <plan_dir> [--keep N] [--threshold-kb K] [--dry-run]
                    [--findings-section "<## heading>"]... [--invalidate "<### heading>||<reason>"]...
    ab plan show <plan_dir>                 goal, knowledge/board summary (R1521, ex /pln-open)
    ab plan run <plan_dir> <topic>          post the card of a manual skill to the family's workload (R4844)
    ab plan reflect <plan_dir>              = ab plan run <plan_dir> reflect
    ab plan knowledge find <plan_dir> <path|anchor>   entries anchored on / watching it (R2154)
    ab plan knowledge stamp <plan_dir> [<file>...]    fill as_of (anchor repo HEAD / tool version / date)
    ab plan knowledge rules <plan_dir>                how to write an entry (R531)
    ab plan knowledge near <plan_dir> [<id>] [--text …]  closest entries: merge / new / none (R6636)

Moved here from planning-with-files' scripts/plan_lint.py and scripts/archive_plan.py (same rules, same
output), so the daemon, the briefs and reconcile no longer call a file in the agent's home skill dir.

Lint conventions (planning-with-files SKILL.md, "Plan file lifecycle"):
- task_plan.md state zone = everything above "## Phases" / "## Archived Phases". Budget 4KB. The reconcile
  `<!-- board-state ... -->` block never counts.
- No "## Goal Ledger" any more (R445 / R449 = B): a leftover one is not read; it only counts toward the 4KB.
- Daemon-managed plan = task_plan.md has "## Workloads": no Next Step, "## Direction" (max 10 lines).
- findings.md live part (all but "## Archived Findings") <= 30KB, unless the plan has knowledge/: then one
  entry per knowledge/<slug>.md with front matter (title, evidence required), each <= 6KB (no dir cap since R2137).
- progress.md live part (all but "## Archived Sessions") <= 30KB; session blocks: see session_blocks().
Never raises on malformed input.

Archive rules (decided with the user 2026-09-27):
  task_plan.md  (only if > threshold): move `### Phase N` sections whose `**Status:**` starts with "complete"
                and that have no unchecked `- [ ]`, except the N highest-numbered such phases; a one-line
                index per phase goes under `## Archived Phases` (list items, never `### Phase` headings).
  progress.md   (only if > threshold): move dated session blocks, keeping the newest: at most N and no more
                than the threshold in bytes (the newest is always kept). The index goes right after `# `.
  findings.md   never moved automatically; only --invalidate ("<### heading>||<reason>") or --findings-section
                (legacy). With knowledge/ nothing is archived (an expired entry is a deleted, committed file).
Safety: every original line ends up in the file or the archive (checked before writing); the archive is
appended before the file is rewritten; aborts if the file changed on disk since it was read.
"""
import argparse
import collections
import datetime
import json
import os
import re
import sys
import time

from . import knowledge as kn
from .frontmatter import front_matter  # noqa: F401  (lives there so a hook can read it cheaply, R1250)

STATE_BUDGET = 4096
NEXT_STEP_MAX = 10
DIRECTION_MAX = 10
FINDINGS_BUDGET = 30 * 1024
PROGRESS_BUDGET = 30 * 1024
KNOWLEDGE_FILE_MAX = kn.FILE_BUDGET   # R2137: no whole-dir cap any more
KNOWLEDGE_REQUIRED = ('title', 'evidence')
BOARD_STATE_START = '<!-- board-state'   # control/planstate.py START / END
BOARD_STATE_END = '<!-- /board-state -->'
NO_EVIDENCE = ('', '—', '-', 'none', 'n/a', 'tbd')

_FULL_DATE = re.compile(r'(\d{4})-(\d{1,2})-(\d{1,2})')
_SHORT_DATE = re.compile(r'(?<![\d-])(\d{1,2})-(\d{1,2})(?![\d-])')


# ---------------------------------------------------------------- lint

def _heading_date(text, year_hint):
    """-> ('YYYY-MM-DD', had_year) or (None, False). MM-DD takes year_hint."""
    m = _FULL_DATE.search(text)
    if m:
        return f'{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}', True
    for m in _SHORT_DATE.finditer(text):
        mo, d = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f'{year_hint:04d}-{mo:02d}-{d:02d}', False
    return None, False


def session_blocks(lines, mtime=None):
    """progress.md `## ` blocks that are session logs, ignoring fenced code.

    A block is a session if its heading starts with "Session" or has a date (YYYY-MM-DD, or MM-DD whose year
    comes from the nearest full-dated heading above, else below, else the file's mtime year). "## Archived
    Sessions" and other undated sections are never sessions.
    -> list of dicts: start, end (exclusive), date ('YYYY-MM-DD' or None), sort key, title."""
    heads, fence = [], False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith('```'):
            fence = not fence
        elif not fence and ln.startswith('## '):
            heads.append(i)
    default_year = time.localtime(mtime if mtime else time.time()).tm_year
    full_years = [(i, int(m.group(1))) for i in heads for m in [_FULL_DATE.search(lines[i])] if m]
    out = []
    for k, s in enumerate(heads):
        title = lines[s].rstrip('\r\n')[3:].strip()
        if title.startswith('Archived '):
            continue
        above = [y for i, y in full_years if i < s]
        below = [y for i, y in full_years if i > s]
        hint = above[-1] if above else (below[0] if below else default_year)
        date, _ = _heading_date(title, hint)
        if date is None and not title.startswith('Session'):
            continue
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        out.append({'start': s, 'end': end, 'date': date, 'key': (date or '', s), 'title': title})
    return out


def _read(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def _section(lines, heading):
    out, on = [], False
    for ln in lines:
        if ln.startswith('## '):
            if on:
                break
            on = ln.strip() == heading
            continue
        if on:
            out.append(ln)
    return out




def progress_report(plan_dir):
    """-> (live_bytes, [undated session titles]) or None if there is no progress.md."""
    path = os.path.join(plan_dir, 'progress.md')
    lines = _read(path)
    if lines is None:
        return None
    archived = _section(lines, '## Archived Sessions')
    live = max(0, len('\n'.join(lines).encode('utf-8')) - len('\n'.join(archived).encode('utf-8')))
    try:
        mt = os.path.getmtime(path)
    except OSError:
        mt = None
    return live, [b['title'] for b in session_blocks(lines, mt) if not b['date']]


def _without_board_state(lines):
    out, inside = [], False
    for l in lines:
        s = l.strip()
        if not inside and s.startswith(BOARD_STATE_START):
            inside = True
        elif inside:
            if s == BOARD_STATE_END:
                inside = False
        else:
            out.append(l)
    return out


def parse_plan(plan_dir):
    """-> dict, or None if there is no task_plan.md."""
    lines = _read(os.path.join(plan_dir, 'task_plan.md'))
    if lines is None:
        return None
    stop = next((i for i, l in enumerate(lines) if l.strip() in ('## Phases', '## Archived Phases')), len(lines))
    next_step = [l for l in _section(lines, '## Next Step') if l.strip() and not l.strip().startswith('<!--')]
    direction = [l for l in _section(lines, '## Direction') if l.strip() and not l.strip().startswith('<!--')]
    return {'state_bytes': len('\n'.join(_without_board_state(lines[:stop])).encode('utf-8')),
            'next_step_lines': len(next_step), 'direction_lines': len(direction),
            'daemon_managed': any(l.strip() == '## Workloads' for l in lines)}


def findings_live_bytes(plan_dir):
    lines = _read(os.path.join(plan_dir, 'findings.md'))
    if lines is None:
        return None
    archived = _section(lines, '## Archived Findings')
    return max(0, len('\n'.join(lines).encode('utf-8')) - len('\n'.join(archived).encode('utf-8')))


def knowledge_dir(plan_dir):
    return kn.knowledge_dir(plan_dir) or None


def knowledge_lint(kdir):
    """-> (problems, total_bytes, file_count). problems: list of 'name: what'. Per file: front matter, non-empty
    title and evidence, size <= 6KB. Dir: no duplicate titles (no total cap since R2137). Only *.md directly in kdir;
    names starting with '_' or '.' are skipped."""
    problems, total, titles, count, anchors = [], 0, {}, 0, {}
    try:
        names = sorted(os.listdir(kdir))
    except OSError as e:
        return [f'{kdir}: cannot list ({e})'], 0, 0
    for n in names:
        p = os.path.join(kdir, n)
        if not n.endswith('.md') or n[0] in '_.' or not os.path.isfile(p):
            continue
        count += 1
        try:
            with open(p, 'rb') as fh:
                raw = fh.read()
        except OSError as e:
            problems.append(f'{n}: unreadable ({e})')
            continue
        total += len(raw)
        size = len(raw)
        if size > KNOWLEDGE_FILE_MAX:
            problems.append(f'{n}: {size}B > {KNOWLEDGE_FILE_MAX}B: rewrite it to what holds now (drop what was '
                            'replaced), or split the entry')
        fm = front_matter(raw.decode('utf-8', errors='replace'))
        if fm is None:
            problems.append(f'{n}: no front matter (--- title/evidence ... ---)')
            continue
        for k in KNOWLEDGE_REQUIRED:
            v = fm.get(k)
            if not isinstance(v, str) or v.strip().lower() in NO_EVIDENCE:
                problems.append(f'{n}: front matter has no {k}')
        t = fm.get('title')
        if isinstance(t, str) and t.strip():
            if t.strip() in titles:
                problems.append(f'{n}: same title as {titles[t.strip()]}')
            else:
                titles[t.strip()] = n
        problems += _anchor_problems(n, fm, anchors)
    return problems, total, count


def _anchor_problems(n, fm, anchors):
    """R2154: anchor present (R2156: a problem since the old entries were migrated), unique and well-formed;
    user:/env: anchors need expires (date or never); expires shape."""
    out = []
    a = fm.get('anchor')
    if not (isinstance(a, str) and a.strip()):
        out.append(f'{n}: no anchor: add `anchor: <kind>:<object>` (the one object it is about; '
                   'see `ab plan knowledge find`)')
    else:
        na = kn.norm_anchor(a)
        kind, sep, _ = na.partition(':')
        if not sep or not kind:
            out.append(f'{n}: anchor "{a}" is not <kind>:<object> (e.g. brickyard:src/x.py, tool:git)')
        elif na in anchors:     # the whole anchor, `#symbol` included (R442): a file may be split by symbol
            out.append(f'{n}: same anchor as {anchors[na]} ({a}): update that entry instead of adding one')
        else:
            anchors[na] = n
        exp = fm.get('expires')
        exp = exp.strip() if isinstance(exp, str) else ''
        watch = kn.as_list(fm.get('watch'))
        if kind in kn.NON_CODE_KINDS and not exp:
            out.append(f'{n}: {kind}: anchor needs expires: <YYYY-MM-DD> or expires: never')
        elif kind == 'tool' and not exp and not watch:     # R6640: else nothing ever marks it stale
            out.append(f'{n}: tool: anchor needs watch: <repo>:<path> (the code behind the tool) '
                       'or expires: <YYYY-MM-DD>|never')
        # R7144: the hint names the entry's own code repo, not `brickyard` (other families' repos differ)
        repo = kind if sep and kind not in kn.NON_CODE_KINDS and kind != 'tool' else '<repo>'
        for w in watch:     # R6640: reconcile drops a watch without `<repo>:` (knowstale._split) -> never checked
            if not kn.norm_anchor(str(w)).partition(':')[1]:
                out.append(f'{n}: watch "{w}" has no <repo>: prefix (e.g. {repo}:{str(w).strip()}): '
                           'without it the staleness check ignores it')
        if exp and exp.lower() != 'never' and not kn._DATE_RE.match(exp):
            out.append(f'{n}: expires "{exp}" is not YYYY-MM-DD or never')
    return out


def knowledge_warnings(kdir, plan_dir=None):
    """R2154: non-blocking notes: anchored entries without as_of (run `ab plan knowledge stamp`), expired
    entries. A missing anchor is a knowledge_lint problem (R2156). plan_dir: where reconcile's runtime marks are
    (R11095-3); without it no entry is reported stale."""
    out, today = [], datetime.date.today().isoformat()
    per_file = {}
    marks = kn.read_marks(plan_dir) if plan_dir else {}
    for n, fm in _entries(kdir):
        fm = kn.with_marks(fm, n, marks) if marks else fm
        a = fm.get('anchor')
        if not (isinstance(a, str) and a.strip()):
            continue
        na = kn.norm_anchor(a)
        if na.partition(':')[0] not in kn.NON_CODE_KINDS + ('tool',):
            per_file.setdefault(kn.anchor_file(na), []).append(n)
        if not (isinstance(fm.get('as_of'), str) and fm['as_of'].strip()):
            out.append(f'{n}: no as_of: run `ab plan knowledge stamp <plan_dir> knowledge/{n}`')
        if isinstance(fm.get('stale'), str) and fm['stale'].strip():   # R2155: reconcile's mark
            out.append(f'{n}: stale ({fm["stale"].strip()[:100]}): re-check it and stamp it, rewrite it, or delete it')
            continue
        exp = fm.get('expires')
        if isinstance(exp, str) and kn._DATE_RE.match(exp.strip()) and exp.strip() < today:
            out.append(f'{n}: expired {exp.strip()}: re-check it (new expires) or delete it')
    shape = []      # R474: listed first, the stale marks (often dozens) must not push them past the first 10
    for f, ns in sorted(per_file.items()):      # R442: `path#symbol` anchors may split a file, but not without end
        if len(ns) > kn.FILE_ENTRIES_MAX:
            shape.append(f'{len(ns)} entries on {f} (max {kn.FILE_ENTRIES_MAX}): merge related ones before adding '
                         f'another ({", ".join(ns)})')
    return shape + _shape_warnings(kdir) + _unmapped_warnings(kdir) + out


def unmapped_anchor_repos(kdir, mapped):
    """R1124/R1144: {repo name: [entries]} for anchor/watch repo names that `mapped` (casefolded names) lacks:
    their as_of falls back to a date and staleness never fires. Shared by `ab plan lint` and the console."""
    out = {}
    for n, fm in _entries(kdir):
        for a in [fm.get('anchor') or ''] + kn.as_list(fm.get('watch')):
            kind, sep, _ = kn.norm_anchor(str(a)).partition(':')
            if sep and kind and kind not in kn.NON_CODE_KINDS + ('tool', 'file') and kind not in mapped:
                out.setdefault(kind, [])
                if n not in out[kind]:
                    out[kind].append(n)
    return out


def _unmapped_warnings(kdir):
    """R1144: say it where the entry is written, not only in the console: a typo or placeholder (`repo:`) as the
    repo name otherwise goes unnoticed until someone reads the settings drawer. One line per name."""
    mapped = {k.casefold() for k in kn.repos(os.path.dirname(os.path.abspath(kdir)))}
    return [f'anchors name repo "{name}", which no worktree or code_repos row maps (never checked for staleness): '
            f'fix the name or add the repo ({", ".join(ns)})'
            for name, ns in sorted(unmapped_anchor_repos(kdir, mapped).items())]


def _shape_warnings(kdir):
    """R474: entries that were appended to instead of rewritten: within 10% of the per-file cap ("written until
    the lint stopped it"), or with more than HISTORY_LINES_MAX body lines led by an R id / a date (a per-task log,
    the reader has to work out which state is the current one)."""
    out = []
    for n, _fm in _entries(kdir):
        try:
            with open(os.path.join(kdir, n), 'rb') as fh:
                raw = fh.read()
        except OSError:
            continue
        hist = kn.history_lines(raw.decode('utf-8', errors='replace'))
        if hist > kn.HISTORY_LINES_MAX:
            out.append(f'{n}: {hist} lines start with an R id or a date: it reads as a history; rewrite it to what '
                       'holds now (drop what was replaced, R ids go to evidence:)')
        elif kn.NEAR_FULL <= len(raw) <= KNOWLEDGE_FILE_MAX:
            out.append(f'{n}: {len(raw)}B of {KNOWLEDGE_FILE_MAX}B: before adding to it, drop what no longer holds '
                       'or split it by `#symbol`')
    return out


def _entries(kdir):
    """-> [(name, front matter dict)] of the lintable entries (as knowledge_lint picks them; no front matter skipped)."""
    out = []
    try:
        names = sorted(os.listdir(kdir))
    except OSError:
        return out
    for n in names:
        p = os.path.join(kdir, n)
        if not n.endswith('.md') or n[0] in '_.' or not os.path.isfile(p):
            continue
        try:
            with open(p, encoding='utf-8', errors='replace') as fh:
                fm = front_matter(fh.read())
        except OSError:
            continue
        if fm is not None:
            out.append((n, fm))
    return out


def warnings(plan_dir, p, budgets=True):
    """budgets=False skips size/length/progress-hygiene checks (reconcile owns them on daemon-managed plans)."""
    w = []
    if budgets:
        if p['state_bytes'] > STATE_BUDGET:
            parts = 'Goal/Direction' if p.get('daemon_managed') else 'Goal/Next Step'
            w.append(f'state zone {p["state_bytes"]}B > {STATE_BUDGET}B: rewrite {parts} shorter')
        if p['next_step_lines'] > NEXT_STEP_MAX:
            w.append(f'Next Step is {p["next_step_lines"]} lines (max {NEXT_STEP_MAX}): rewrite, never append')
        if p.get('direction_lines', 0) > DIRECTION_MAX:
            w.append(f'Direction is {p["direction_lines"]} lines (max {DIRECTION_MAX}): shorten (only on a user decision)')
        kd = knowledge_dir(plan_dir)
        if kd:
            problems = knowledge_lint(kd)[0]
            if problems:
                more = f' (+{len(problems) - 1} more: ab plan lint)' if len(problems) > 1 else ''
                w.append(f'knowledge/ {problems[0]}{more}')
        else:
            fb = findings_live_bytes(plan_dir)
            if fb is not None and fb > FINDINGS_BUDGET:
                w.append(f'findings.md live {fb // 1024}KB > {FINDINGS_BUDGET // 1024}KB: archive superseded or expired entries')
        pr = progress_report(plan_dir)
        if pr is not None:
            live, undated = pr
            if live > PROGRESS_BUDGET:
                w.append(f'progress.md live {live // 1024}KB > {PROGRESS_BUDGET // 1024}KB: run `ab plan archive` (or /pln-end)')
            if undated:
                w.append(f'progress.md heading without a date: "## {undated[0][:40]}": add YYYY-MM-DD')
    return w


def lint_main(argv):
    """`ab plan lint`. Human output: every knowledge problem, then the other warnings, then a summary line;
    exit 1 when knowledge/ has a problem (the admission check before committing an entry), else 0.
    --json: the old plan_lint.py report ({plan, open, warnings}), exit 0."""
    ap = argparse.ArgumentParser(prog='ab plan lint')
    ap.add_argument('plan_dir', nargs='?', default='.')
    ap.add_argument('--knowledge', metavar='DIR', help='lint this knowledge/ dir only')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--all', action='store_true', help='list every knowledge warning, not the first 10')
    a = ap.parse_args(argv)
    if a.knowledge:
        problems, total, count = knowledge_lint(a.knowledge)
        for pr in problems:
            print(pr)
        print(f'{count} files, {total}B; {len(problems)} problem(s)')
        return 1 if problems else 0
    d = a.plan_dir
    p = parse_plan(d)
    if a.json:
        print(json.dumps({'plan': p, 'warnings': warnings(d, p) if p else []},
                         ensure_ascii=False, indent=1))
        return 0
    kd = knowledge_dir(d)
    problems, total, count = knowledge_lint(kd) if kd else ([], 0, 0)
    for pr in problems:
        print(f'knowledge/ {pr}')
    for w in (warnings(d, p) if p else []):
        if not w.startswith('knowledge/ '):
            print(f'warning: {w}')
    kw = knowledge_warnings(kd, d) if kd else []
    shown = kw if a.all else kw[:10]
    for w in shown:
        print(f'warning: knowledge/ {w}')
    if len(kw) > len(shown):
        print(f'warning: knowledge/ ... {len(kw) - len(shown)} more (ab plan lint --all)')
    if p is None:
        print(f'warning: {d} has no task_plan.md')
    print(f'knowledge/: {count} files, {total}B; {len(problems)} problem(s)' if kd
          else 'knowledge/: none (plan uses findings.md)')
    return 1 if problems else 0


# ---------------------------------------------------------------- show (R1521: replaces /pln-open)

def _goal_line(plan_dir):
    lines = _read(os.path.join(plan_dir, 'task_plan.md')) or []
    for l in _section(lines, '## Goal'):
        s = l.strip()
        if s and not s.startswith('<!--'):
            return s if len(s) <= 200 else s[:197] + '...'
    return ''


def _board_counts(plan_dir):
    """-> {state: n} for the family's board items not done/cancelled, or None when the plan has no _board."""
    root = os.path.join(plan_dir, '_board')
    if not os.path.isdir(root):
        return None
    try:
        from .board import Board
        items = Board(root).fold()
    except Exception:
        return None
    return dict(collections.Counter(i.get('state') for i in items.values()
                                    if i.get('state') not in ('done', 'cancelled')))


def _manual_target(plan_dir):
    """The workload a Playbook's card goes to: the in-spec, non-human workload named after the family,
    else the first ai one (as reconcile's trim_target). -> name or None."""
    from .control.spec import load_spec
    wls = [w for w in load_spec(plan_dir).get('workloads', []) if w['executor'] != 'human']
    name = os.path.basename(os.path.abspath(plan_dir).rstrip('\\/'))
    for w in wls:
        if w['name'] == name:
            return name
    return next((w['name'] for w in wls if w['executor'] == 'ai'), None)


def show_main(argv):
    """`ab plan show <plan_dir>`: what /pln-open's resume printed (goal, warnings), plus the
    board's open items and knowledge/. Read-only; exit 2 when there is no task_plan.md."""
    ap = argparse.ArgumentParser(prog='ab plan show')
    ap.add_argument('plan_dir', nargs='?', default='.')
    a = ap.parse_args(argv)
    d = os.path.abspath(a.plan_dir)
    p = parse_plan(d)
    if p is None:
        print(f'{d}: no task_plan.md (start one with `ab plan init`)', file=sys.stderr)
        return 2
    name = os.path.basename(d.rstrip('\\/'))
    print(f'plan: {name} ({d.replace(chr(92), "/")}); daemon-managed: {"yes" if p["daemon_managed"] else "no"}')
    print(f'Goal: {_goal_line(d) or "(empty)"}')
    if p['daemon_managed']:
        print(f'Direction: {p["direction_lines"]} line(s)')
    kd = knowledge_dir(d)
    if kd:
        _, total, count = knowledge_lint(kd)
        print(f'knowledge/: {count} entries, {total // 1024}KB')
    else:
        fb = findings_live_bytes(d)
        print(f'findings.md: {"none" if fb is None else f"{fb // 1024}KB live"}')
    counts = _board_counts(d)
    if counts is None:
        print('board: none')
    else:
        print('board: ' + (', '.join(f'{n} {s}' for s, n in sorted(counts.items())) or 'nothing open')
              + ' (`ab inbox --all`; live state in dashboard.md)')
    for w in warnings(d, p, budgets=not p['daemon_managed']):
        print(f'warning: {w}')
    return 0


# ---------------------------------------------------------------- manual skills (R4844: Reflect, ...)
# A manual skill (actionrules `playbooks/<topic>/RULE.md`, `trigger: button`) is a card the user posts with a button
# of the console's Playbooks menu or `ab plan run <plan> <topic>`: its body is the skill, its type `manual:<topic>`
# (one open at a time). Reflect (R783) is one of them; Wiki (R1521/R1690) was one until R8245 removed it.
MANUAL_TYPE = 'manual:'
REFLECT_TYPE = MANUAL_TYPE + 'reflect'
_OLD_TYPES = {'reflect': 'reflect'}   # the cards' types before R4844, still open somewhere


def manual_enabled(plan_dir):
    """The policy's `manual_skills` for this family (the package's default-off manual skills it turned on)."""
    try:
        from .daemon.policy import load_policy
        v = load_policy(plan_dir).get('manual_skills') or []
    except Exception:
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def manual_skills(plan_dir, enabled=None):
    """R4844 -> {topic: rule} of the manual skills this family has a button for (actionrules.manual_of)."""
    from . import actionrules
    d = os.path.abspath(plan_dir)
    return actionrules.manual_of(d, manual_enabled(d) if enabled is None else enabled)


def open_manual_request(items, topic):
    """The open or claimed card of the manual skill `topic` among a board's folded items, or None."""
    types = {MANUAL_TYPE + topic, _OLD_TYPES.get(topic)} - {None}
    return next((i for i in items.values() if i.get('type') in types and i.get('state') in ('open', 'claimed')),
                None)


def open_reflect_request(items):
    """The open or claimed reflect card among a board's folded items, or None (R783)."""
    return open_manual_request(items, 'reflect')


def manual_body(plan_dir, topic):
    """R4844: the body of the card of the manual skill `topic` for this plan: the skill rendered with the facts
    and values it may name (values plan, family, workload, skills-src, family-skills, stale-list, reflect-extra;
    no facts since the Wiki playbook's `wiki` went, R8245)."""
    from . import actionrules
    d = os.path.abspath(plan_dir)
    rs = actionrules.rules_of(d)
    body = rs[topic]['body']
    fam = d.replace('\\', '/')
    values = {'plan': fam, 'khome': kn.home(d).replace('\\', '/'),
              'family': actionrules.family_name(d), 'workload': _manual_target(d) or '',
              'skills-src': actionrules.HERE.replace('\\', '/'),
              'family-skills': actionrules.family_skills_dir(d).replace('\\', '/')}
    if '{stale-list}' in body:
        # R2342: every skill for the family with its stale_if (R3081: another family's own is judged there)
        values['stale-list'] = ''.join(f'- {k}: {r["stale_if"] or "(none written)"}\n' for k, r in rs.items()
                                       if actionrules.applies(k, d, rs)).rstrip('\n')
    if '{reflect-extra}' in body:
        # R3081: what a family reflects on beyond this text is a skill of its own (`trigger: ab-reflect card`)
        values['reflect-extra'] = actionrules.reflect_text(d, rs).strip()
    return actionrules.render(topic, {}, values, d)[0].strip()


def post_manual(plan_dir, topic, frm='user', modify=None, text=''):
    """R4844: what `ab plan run <plan> <topic>` does, also for a button of the console's Manual drawer. ->
    (code, message, item id or None): code 0 = posted (or one is already open: its id), 2 = refused.
    `modify` (R3556, board.may_modify): only the console passes True (the user's click authorizes the card, and
    the child cards it posts, to change what the family maintains: its skills); the command passes
    none, so an instance cannot post itself an authorized card this way. `text` (R5103): what the user typed in
    the skill's `input:` box (a family skill's own), put at the end of the card."""
    d = os.path.abspath(plan_dir)
    root = os.path.join(d, '_board')
    if not os.path.isdir(root):
        return 2, f'{d}: no _board (not a board family)', None
    ms = manual_skills(d)
    if topic not in ms:
        from . import actionrules
        r = actionrules.rules_of(d).get(topic)
        why = (f'`{topic}` is off for this family: turn it on in the policy (`manual_skills`, console ⚙ settings)'
               if r and r['manual'] else f'no manual skill `{topic}` (this family has: {", ".join(ms) or "none"})')
        return 2, why, None
    from .board import Board
    board = Board(root)
    cur = open_manual_request(board.fold(), topic)
    if cur:
        return 0, f'{cur["id"]} already asks for it ({cur["state"]})', cur['id']
    wl = _manual_target(d)
    if not wl:
        return 2, f'{d}: no ai workload in `## Workloads` to send it to', None
    body = manual_body(d, topic)
    text = (text or '').strip()
    if text:
        label = ms[topic].get('input') or 'Input'
        body += f'\n\n{label} (typed by the user when starting it): {text}'
    ev = board.post('request', wl, frm, ms[topic]['brief'], body, type=MANUAL_TYPE + topic, modify=modify)
    return 0, f'posted {ev["id"]} to {wl}', ev['id']


def run_main(argv, topic=None):
    """`ab plan run <plan_dir> <topic>` (R4844): post the card of a manual skill to the family's workload; exit 0
    also when one is already open. `ab plan reflect <plan_dir>` is the same with the topic given."""
    ap = argparse.ArgumentParser(prog='ab plan ' + (topic or 'run'))
    ap.add_argument('plan_dir', nargs='?', default='.')
    if topic is None:
        ap.add_argument('topic', help='a manual skill of the family (the console\'s Manual drawer lists them)')
    ap.add_argument('--from', dest='frm', default=os.environ.get('AB_WORKLOAD') or 'user')
    ap.add_argument('--text', default='', help='what goes in the skill\'s `input:` box, if it has one')
    a = ap.parse_args(argv)
    code, msg, _ = post_manual(a.plan_dir, topic or a.topic, a.frm, text=a.text)
    print(msg, file=sys.stderr if code else sys.stdout)
    return code


def reflect_main(argv):
    return run_main(argv, 'reflect')


# ---------------------------------------------------------------- archive

PHASE_RE = re.compile(r'^### Phase (\d+)\b(.*)$')
STATUS_COMPLETE_RE = re.compile(r'^\s*(?:-\s*)?\*\*Status:\*\*\s*complete', re.I)
UNCHECKED_RE = re.compile(r'^\s*[-*]\s+\[ \]')
INDEX_HEADING = {'task_plan.md': '## Archived Phases',
                 'progress.md': '## Archived Sessions',
                 'findings.md': '## Archived Findings'}


def _read_keep(path):
    with open(path, encoding='utf-8', newline='') as fh:
        return fh.read().splitlines(keepends=True), os.path.getmtime(path)


def _headings(lines, level_prefix):
    out, fence = [], False
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith('```'):
            fence = not fence
        elif not fence and ln.startswith(level_prefix):
            out.append(i)
    return out


def _section_end(lines, start, stop_prefixes):
    fence = False
    for j in range(start + 1, len(lines)):
        ln = lines[j]
        if ln.lstrip().startswith('```'):
            fence = not fence
        elif not fence and any(ln.startswith(p) for p in stop_prefixes):
            return j
    return len(lines)


def plan_task_plan(lines, keep):
    phases = []  # (start, end, num, title, archivable)
    for s in _headings(lines, '### Phase '):
        m = PHASE_RE.match(lines[s].rstrip('\r\n'))
        if not m:
            continue
        e = _section_end(lines, s, ('### ', '## '))
        body = lines[s:e]
        done = any(STATUS_COMPLETE_RE.match(b) for b in body) and not any(UNCHECKED_RE.match(b) for b in body)
        phases.append((s, e, int(m.group(1)), m.group(2).lstrip(':').strip(), done))
    done_nums = sorted({p[2] for p in phases if p[4]}, reverse=True)
    keep_nums = set(done_nums[:keep])
    return [(s, e, f'- Phase {n}: {t[:110]}') for s, e, n, t, d in phases if d and n not in keep_nums]


def plan_progress(lines, keep, budget, mtime=None):
    """Keep the newest sessions: at most `keep`, and stop once they'd exceed `budget` bytes (the newest one is
    always kept)."""
    blocks = session_blocks(lines, mtime)
    dated = sorted([b for b in blocks if b['date']], key=lambda b: b['key'], reverse=True)
    keep_ids, used = set(), 0
    for b in dated:
        size = len(''.join(lines[b['start']:b['end']]).encode('utf-8'))
        if len(keep_ids) >= keep or (keep_ids and used + size > budget):
            break
        keep_ids.add(b['start'])
        used += size
    return [(b['start'], b['end'], f'- {b["title"][:120]}') for b in blocks
            if b['date'] and b['start'] not in keep_ids]


def plan_findings(lines, wanted, invalidations=()):
    """wanted: exact '## '/'### ' heading lines (legacy whole-section moves). invalidations: (heading, reason)
    pairs; the entry moves with an 'Invalidated <date>: <reason>' note."""
    today = datetime.date.today().isoformat()
    out, missing, notes = [], [], {}
    idx = {lines[i].rstrip('\r\n'): i for i in _headings(lines, '## ') + _headings(lines, '### ')}
    for h, reason in [(w, None) for w in wanted] + list(invalidations):
        if h not in idx:
            missing.append(h)
            continue
        s = idx[h]
        stops = ('## ',) if h.startswith('## ') else ('## ', '### ')
        title = h.lstrip('#').strip()[:110]
        label = f'- {title}' + (f' — invalidated {today}: {reason[:120]}' if reason else '')
        out.append((s, _section_end(lines, s, stops), label))
        if reason:
            notes[s] = f'- Invalidated {today}: {reason}'
    return out, missing, notes


class ArchiveAbort(Exception):
    pass


def apply(path, lines, mtime, moves, dry, notes=None):
    name = os.path.basename(path)
    if not moves:
        return f'{name}: nothing to archive'
    nl = '\r\n' if lines and lines[0].endswith('\r\n') else '\n'
    moves = sorted(moves)
    drop, moved, archived = set(), [], []
    for s, e, _ in moves:
        drop.update(range(s, e))
        chunk = lines[s:e]
        if chunk and not chunk[-1].endswith(('\n', '\r')):
            chunk = chunk[:-1] + [chunk[-1] + nl]
        moved.extend(chunk)
        archived.extend(chunk)
        if notes and s in notes:
            archived.append(notes[s] + nl)
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    norm = lambda xs: collections.Counter(x.rstrip('\r\n') for x in xs)
    if norm(lines) != norm(kept) + norm(moved):
        raise ArchiveAbort(f'ABORT {name}: line-conservation check failed; nothing written')
    index_lines = [m[2] + nl for m in moves]
    heading = INDEX_HEADING[name]
    hpos = next((i for i, ln in enumerate(kept) if ln.rstrip('\r\n') == heading), None)
    if hpos is not None:
        end = _section_end(kept, hpos, ('## ', '### '))
        while end > hpos + 1 and kept[end - 1].strip() == '':
            end -= 1
        new = kept[:end] + index_lines + kept[end:]
    else:
        arch = name.replace('.md', '_archive.md')
        block = [heading + nl, f'Moved to `{arch}` (not read on resume; grep it when you need this history).' + nl] + index_lines
        # progress.md is append-only: its index goes right after the `# ` title, so later appends can't land under it
        title = next((i for i, ln in enumerate(kept) if ln.startswith('# ')), None) if name == 'progress.md' else None
        if title is not None:
            new = kept[:title + 1] + [nl] + block + [nl] + kept[title + 1:]
        else:
            tail = kept[:]
            while tail and tail[-1].strip() == '':
                tail.pop()
            if tail and not tail[-1].endswith(('\n', '\r')):
                tail[-1] += nl
            new = tail + [nl] + block
    arch_path = os.path.join(os.path.dirname(path), name.replace('.md', '_archive.md'))
    summary = (f'{name}: archive {len(moves)} section(s), {len(moved)} lines -> {os.path.basename(arch_path)}; '
               f'{len("".join(lines).encode("utf-8"))}B -> {len("".join(new).encode("utf-8"))}B')
    if dry:
        return 'DRY-RUN ' + summary + '\n' + ''.join('    ' + m[2] + '\n' for m in moves)
    if os.path.getmtime(path) != mtime:
        raise ArchiveAbort(f'ABORT {name}: file changed on disk since it was read; nothing written')
    header = []
    if not os.path.exists(arch_path):
        header = [f'# Archive of {name}' + nl, nl, f'Sections moved out of `{name}` by `ab plan archive`. '
                  'Not read on resume.' + nl, nl]
    with open(arch_path, 'a', encoding='utf-8', newline='') as fh:
        fh.write(''.join(header + archived))
    with open(path, 'w', encoding='utf-8', newline='') as fh:
        fh.write(''.join(new))
    return summary


def archive_main(argv):
    """`ab plan archive`. Exit 0 = ok / no-op, 1 = error (no task_plan.md, or an aborted write)."""
    ap = argparse.ArgumentParser(prog='ab plan archive')
    ap.add_argument('plan_dir')
    ap.add_argument('--keep', type=int, default=3)
    ap.add_argument('--threshold-kb', type=float, default=30)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--findings-section', action='append', default=[])
    ap.add_argument('--invalidate', action='append', default=[],
                    help='"<exact ### heading line>||<reason>": move one findings entry to the archive with the reason')
    a = ap.parse_args(argv)
    if not os.path.isfile(os.path.join(a.plan_dir, 'task_plan.md')):
        print(f'error: {a.plan_dir} has no task_plan.md', file=sys.stderr)
        return 1
    limit = a.threshold_kb * 1024
    planners = (('task_plan.md', lambda ls, mt: plan_task_plan(ls, a.keep)),
                ('progress.md', lambda ls, mt: plan_progress(ls, a.keep, limit, mt)))
    try:
        for name, planner in planners:
            p = os.path.join(a.plan_dir, name)
            if not os.path.isfile(p):
                continue
            if os.path.getsize(p) <= limit:
                print(f'{name}: {os.path.getsize(p)}B <= threshold, skipped')
                continue
            lines, mt = _read_keep(p)
            print(apply(p, lines, mt, planner(lines, mt), a.dry_run))
        fp = os.path.join(a.plan_dir, 'findings.md')
        if kn.knowledge_dir(a.plan_dir):
            if a.findings_section or a.invalidate:
                print('findings.md: plan uses knowledge/, nothing archived: delete the expired '
                      'knowledge/<slug>.md and commit it instead (findings_archive.md is frozen)')
            else:
                print('findings.md: plan uses knowledge/, skipped (budget is checked per directory below)')
        elif os.path.isfile(fp):
            size = os.path.getsize(fp)
            invs = []
            for spec in a.invalidate:
                if '||' not in spec:
                    print(f'findings.md: --invalidate needs "<heading>||<reason>", skipped: {spec[:80]}')
                    continue
                h, r = spec.split('||', 1)
                invs.append((h.rstrip(), r.strip()))
            if a.findings_section or invs:
                lines, mt = _read_keep(fp)
                moves, missing, notes = plan_findings(lines, a.findings_section, invs)
                for h in missing:
                    print(f'findings.md: heading not found, skipped: {h}')
                print(apply(fp, lines, mt, moves, a.dry_run, notes))
            elif size > limit:
                print(f'findings.md: {size}B > threshold -- check each entry\'s Keep-while; rerun with '
                      '--invalidate "<### heading>||<reason>"')
            else:
                print(f'findings.md: {size}B <= threshold, skipped')
    except ArchiveAbort as e:
        print(str(e), file=sys.stderr)
        return 1
    try:   # budget report, so /pln-end can see what still needs rewriting; never fails the archive step
        p = parse_plan(a.plan_dir)
        if p:
            for w in warnings(a.plan_dir, p):
                print(f'BUDGET: {w}')
    except Exception as e:
        print(f'BUDGET: check unavailable ({e.__class__.__name__})')
    return 0


# ---------------------------------------------------------------- knowledge find / stamp (R2154)

def _target(t, repo_map):
    """A find target -> normalized anchor form: an anchor as is, an existing/absolute path mapped to its repo, a
    relative path left kind-less (matches any code repo)."""
    s = t.strip()
    if re.match(r'^[A-Za-z]:[\\/]', s) or os.path.isabs(s) or os.path.exists(s):
        mapped = kn.path_to_anchor(s, repo_map)
        if mapped:
            return mapped
        if os.path.isabs(s) or re.match(r'^[A-Za-z]:[\\/]', s):
            return kn.norm_anchor('?:' + s)     # an unmapped absolute path: matches nothing but itself
    if re.match(r'^[A-Za-z][\w-]*:', s):
        return kn.norm_anchor(s)
    return kn.norm_anchor('_:' + s)[2:].lstrip('/')


def find_entries(plan_dir, target, archive=False):
    """-> [(name, field, value, relation)] of entries whose anchor or watch covers the target or lies inside it.
    archive=True (R6638): the entries of knowledge/archive/ instead; there a target no anchor covers also matches
    as a word (case-insensitive) in the title, keywords or body (field 'text'), since most archived entries are
    notes not tied to code."""
    kd = kn.archive_dir(plan_dir) if archive else kn.knowledge_dir(plan_dir)
    if not kd:
        return []
    t = _target(target, kn.repos(plan_dir))
    word = target.strip().casefold()
    out = []
    for n, fm in _entries(kd):
        fields = [('anchor', fm['anchor'])] if isinstance(fm.get('anchor'), str) and fm['anchor'].strip() else []
        fields += [('watch', w) for w in kn.as_list(fm.get('watch'))]
        for field, v in fields:
            rel = kn.covers(kn.norm_anchor(v), t)
            if rel:
                out.append((n, field, v, rel))
                break
        else:
            if archive and word:
                try:
                    with open(os.path.join(kd, n), encoding='utf-8', errors='replace') as fh:
                        text = fh.read()
                except OSError:
                    continue
                if word in text.casefold():
                    out.append((n, 'text', target.strip(), 'mentions'))
    return out


def _stamp_value(anchor, repo_map, run=None):
    """as_of for an anchor: the mapped repo's HEAD (short sha), a tool's `--version` first line, else today."""
    import shutil
    import subprocess
    from .winproc import quiet_kw
    run = run or (lambda args: subprocess.run(args, capture_output=True, text=True, encoding='utf-8',
                                              errors='replace', timeout=20, stdin=subprocess.DEVNULL,
                                              **quiet_kw()))
    kind, _, obj = kn.norm_anchor(anchor).partition(':')
    try:
        if kind in repo_map:
            r = run(['git', '-C', repo_map[kind], 'rev-parse', '--short', 'HEAD'])
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        elif kind == 'tool' and obj:
            exe = shutil.which(obj) or shutil.which(obj.split('/')[0])
            if exe:
                r = run([exe, '--version'])
                line = (r.stdout or '').strip().splitlines()
                if r.returncode == 0 and line:
                    return line[0].strip()[:60]
    except Exception:
        pass
    return datetime.date.today().isoformat()


def set_front_matter(text, key, value):
    """-> text with `key: value` replaced in (or appended to) its front matter; unchanged without front matter."""
    lines = text.split('\n')
    if not lines or lines[0].strip() != '---':
        return text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return text
    v = json.dumps(value, ensure_ascii=False) if (':' in value or value[:1] in '"\'[') else value
    for i in range(1, end):
        if re.match(rf'^{re.escape(key)}\s*:', lines[i], re.I):
            lines[i] = f'{key}: {v}'
            return '\n'.join(lines)
    lines.insert(end, f'{key}: {v}')
    return '\n'.join(lines)


def drop_front_matter(text, *keys):
    """-> text without the front-matter lines of these keys (R2155: stamping clears `stale:` / `stale_since:`)."""
    lines = text.split('\n')
    if not lines or lines[0].strip() != '---':
        return text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return text
    pat = re.compile(r'^(' + '|'.join(re.escape(k) for k in keys) + r')\s*:', re.I)
    return '\n'.join([ln for ln in lines[:end] if not pat.match(ln)] + lines[end:])


def knowledge_commit(plan_dir, files, message, timeout=None):
    """R9083-3 `ab plan knowledge commit`: `git -C <knowledge home> commit -m <message> -- <files>` in the Code repo's
    base lock (kn.commit_lock), so a commit straight on base never lands between the merge train's steps that move
    base (sync_in's join, ff + push). -> exit code: git's, 1 when the lock stayed held."""
    import subprocess
    from .lock import LockTimeout
    from .winproc import quiet_kw
    kh = kn.home(plan_dir)
    rels = [os.path.relpath(f, kh).replace('\\', '/') if os.path.isabs(f) else f.replace('\\', '/') for f in files]
    out = [r for r in rels if r.startswith('../') or r == '..']
    if out:
        print(f'not under the knowledge home {kh}: {", ".join(out)}', file=sys.stderr)
        return 2
    lk = kn.commit_lock(kh)
    if timeout is not None and hasattr(lk, 'timeout'):
        lk.timeout = timeout
    try:
        with lk:
            r = subprocess.run(['git', '-C', kh, 'commit', '-q', '-m', message, '--'] + rels, capture_output=True,
                               text=True, encoding='utf-8', errors='replace', timeout=120,
                               stdin=subprocess.DEVNULL, **quiet_kw())
    except LockTimeout:
        print(f'the merge train held the base lock of {os.path.dirname(kh)} too long; nothing committed: run the '
              'same command again', file=sys.stderr)
        return 1
    text = (r.stdout or '') + (r.stderr or '')
    if text.strip():
        print(text.strip(), file=sys.stderr if r.returncode else sys.stdout)
    return r.returncode


def knowledge_main(argv):
    """`ab plan knowledge find <plan_dir> <path|anchor>`: entries whose anchor/watch covers it (a directory anchor
    covers its files) or lies under it. `ab plan knowledge stamp <plan_dir> [<file>...]`: write as_of (the
    anchor repo's HEAD / tool version / today) into the named entries, or into every anchored entry without one.
    `ab plan knowledge rules <plan_dir>`: how to write an entry (R531; the action rules topic `knowledge`).
    `ab plan knowledge stale <plan_dir>`: per entry, what reconcile's staleness rule says now (R1488; writes nothing).
    `ab plan knowledge pairs <plan_dir>`: user:/env:/tool: entries with their same-topic code-anchored ones (R1491).
    `ab plan knowledge near <plan_dir> [<id>] [--text …]`: the closest entries to merge a new finding into (R6636)."""
    ap = argparse.ArgumentParser(prog='ab plan knowledge')
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('find')
    f.add_argument('plan_dir')
    f.add_argument('target')
    f.add_argument('--archive', action='store_true', help='search knowledge/archive/ instead (R6638: entries '
                   'kept for history; a word also matches title/body there)')
    s = sub.add_parser('stamp')
    s.add_argument('plan_dir')
    s.add_argument('files', nargs='*')
    sub.add_parser('rules').add_argument('plan_dir')
    h = sub.add_parser('hints')
    h.add_argument('plan_dir')
    h.add_argument('ids', nargs='+')
    h.add_argument('--scores', action='store_true', help='the 8 best entries with score and shared terms')
    ne = sub.add_parser('near', help='before recording what an item taught: the 1-3 closest existing entries '
                                     'to merge into, or none (R6636)')
    ne.add_argument('plan_dir')
    ne.add_argument('id', nargs='?', default=None, help='the item (its title and own words count)')
    ne.add_argument('--text', default='', help='what you are about to record (the main signal)')
    sub.add_parser('stale').add_argument('plan_dir')
    li = sub.add_parser('list', help='every entry: file name and title (R3403)')
    li.add_argument('plan_dir')
    li.add_argument('--archive', action='store_true', help='the entries of knowledge/archive/ instead (R6638)')
    au = sub.add_parser('audit', help='did instances open the entries their brief / the file hook listed? '
                                      '(R3433; reads instance transcripts, writes nothing)')
    au.add_argument('plan_dir')
    au.add_argument('--transcripts', default=None, help='dir of *.jsonl (default: the default '
                    "adapter's memory_snapshot_root()/<slug of the plan's parent dir>)")
    au.add_argument('--since', default=None, help='split before/after at this ISO time (default: brief format)')
    au.add_argument('--per-instance', action='store_true', help='one line per instance of the after group')
    au.add_argument('--replay', action='store_true', help="rerun today's matcher on the before group's items at a "
                    'few RELATED_MIN / RELATED_HEAD settings (preliminary: uses today\'s entries)')
    au.add_argument('--hook-cost', action='store_true', help="after group: entries opened unlisted that the file "
                    "hook's relevance bar hid, and what a lower bar would add (R5548; instance score files)")
    au.add_argument('--unused', type=int, nargs='?', const=30, default=None, metavar='DAYS',
                    help='only the archive candidates a knowledge review would flag now: listed on several items in '
                         'the last DAYS days (default 30), opened or edited by none (R6642; fills the transcript '
                         'cache in _runtime/)')
    pr =sub.add_parser('pairs', help='user:/env:/tool: entries with the code-anchored entries on the same topic '
                                      '(R1491; check them for contradictions)')
    pr.add_argument('plan_dir')
    pr.add_argument('--min', type=float, default=None, help='score floor (tuning; default knowhints.PAIR_MIN)')
    pr.add_argument('--top', type=int, default=None, help='pairs per entry (default knowhints.PAIR_TOP)')
    cg = sub.add_parser('condense', help='the groups of overlapping entries reconcile would post as '
                                         'knowledge-condense cards, in order (R10259; ignores the per-entry cooldown)')
    cg.add_argument('plan_dir')
    cg.add_argument('--min', type=float, default=None, help='pair score floor (tuning; default knowcondense.GROUP_MIN)')
    co = sub.add_parser('commit', help='commit knowledge/ (or skills/) files of the knowledge home, in the merge '
                                       "train's base lock (R9083-3: waits while the train moves base)")
    co.add_argument('plan_dir')
    co.add_argument('files', nargs='+', help='knowledge/<file> (relative to the knowledge home) or an absolute path')
    co.add_argument('-m', '--message', required=True, help='"R<id>: <what>"')
    a = ap.parse_args(argv)
    kd = kn.knowledge_dir(a.plan_dir)
    if not kd:
        print(f'{a.plan_dir}: no knowledge/ dir', file=sys.stderr)
        return 2
    if a.cmd == 'stale':     # R1488: what the staleness rule says about each entry now (as if unmarked); writes nothing
        from .board import Board
        from .control import knowstale
        bd = os.path.join(os.path.abspath(a.plan_dir), '_board')
        items = Board(bd).fold() if os.path.isdir(bd) else {}
        repo_map = kn.repos(a.plan_dir)
        heads, n_stale, rows = {}, 0, _entries(kd)
        marks = kn.read_marks(a.plan_dir)       # R11095-3: reconcile's re-stamps and marks are runtime state
        for n, fm in rows:
            fm = kn.with_marks(fm, n, marks)
            r = knowstale.entry_reason(fm, repo_map, items, knowstale._day(time.time()), heads, {}, n)
            if r and knowstale._CODE_MARK_RE.match(r):     # R8258: what reconcile would do with this code reason
                try:
                    with open(os.path.join(kd, n), encoding='utf-8') as fh:
                        names, hit = knowstale.name_check(fm, fh.read(), repo_map, heads)
                except OSError:
                    names, hit = [], None
                if hit == []:
                    print(f'knowledge/{n}\tok (re-stamp: none of its {len(names)} names changed)\t'
                          f'(marked: {"yes" if fm.get("stale") else "no"})')
                    continue
                if hit:
                    r += f'; names changed: {", ".join(hit[:4])}'
            n_stale += bool(r)
            print(f'knowledge/{n}\t{"STALE " + r if r else "ok"}\t(marked: {"yes" if fm.get("stale") else "no"})')
        print(f'{n_stale} of {len(rows)} entries stale by the current rule')
        return 0
    if a.cmd == 'pairs':
        from . import knowhints
        for e, hits in knowhints.cross_pairs(a.plan_dir, min_score=a.min, top=a.top):
            print(f'knowledge/{e["name"]}\t{e["title"]}')
            for c, sc, shared in hits:
                print(f'  {sc:.2f}\tknowledge/{c["name"]}\t{c["title"]}\t({" ".join(shared[:6])})')
        return 0
    if a.cmd == 'condense':
        from .control import knowcondense as kc
        gs = kc.groups(a.plan_dir, min_score=kc.GROUP_MIN if a.min is None else a.min)
        for seed, near in gs:
            print(kc._line(seed)[2:])
            for x, sc in near:
                print('  ' + kc._line(x, sc)[2:])
        print(f'{len(gs)} groups, {sum(1 + len(n) for _, n in gs)} entries')
        return 0
    if a.cmd == 'near':      # R6636: merge / new / none, before writing (Mem0's UPDATE / ADD / NOOP)
        from .board import Board
        from . import knowhints, remote
        if a.id and os.environ.get(remote.ENV):     # R9045-4: a member's machine reads the card over the API
            try:
                cfg = remote.config()
                got = remote.fetch(cfg, a.id.strip().upper())['item']
            except remote.RemoteError as e:
                print(f'ab: {e}', file=sys.stderr)
                return e.code
            items = {got['id']: got}
            a.id = got['id']
        else:
            items = Board(os.path.join(os.path.abspath(a.plan_dir), '_board')).fold() if a.id else {}
        it = items.get(a.id) if a.id else None
        if a.id and not it:
            print(f'{a.id}: no such item', file=sys.stderr)
            return 1
        if not it and not a.text.strip():
            print('give an item id or --text "<what you are about to record>"', file=sys.stderr)
            return 1
        print(knowhints.nearest_text(a.plan_dir, it, a.text, items=items) or 'this plan has no knowledge/')
        return 0
    if a.cmd == 'hints':     # R576: what a start brief would list for these items (to check the matching)
        from .board import Board
        from . import knowhints
        items = Board(os.path.join(os.path.abspath(a.plan_dir), '_board')).fold()
        for i in a.ids:
            it = items.get(i)
            if not it:
                print(f'{i}: no such item', file=sys.stderr)
                continue
            print(f'{i}: {it.get("title")}')
            listed, more = knowhints.related(a.plan_dir, it, items=items)
            for n, t in listed:
                print(f'  {n}\t{t}')
            if not listed:
                print('  (none)')
            rows = {r['name']: r for r in knowhints.score(a.plan_dir, it, items=items)} if a.scores else {}
            for n, t in more:     # R3403: the brief's "possibly related" titles
                r = rows.get(n)
                print(f'  + {n}\t{t}' + (f'\t[{r["score"]:.3f} head {r["head"]}, {len(r["shared"])} shared'
                                         f'{", named" if r["named"] else ""}]' if r else ''))
            for r in knowhints.score(a.plan_dir, it, items=items)[:6] if a.scores else ():
                print(f'    {r["score"]:.3f}{" named" if r["named"] else ""}{"" if r["own"] else " quote-only"}\t'
                      f'{r["name"]}\thead {r["head"]}, {len(r["shared"])} shared: {" ".join(r["shared"][:10])}')
        return 0
    if a.cmd == 'audit':     # R3433: before/after numbers for the brief's lists and the file hook
        from . import knowaudit
        if a.unused is not None:      # R6642: what reconcile's review would mark, the board read for review/Reflect items
            from .board import Board
            from .control import knowstale
            view = {'items': Board(os.path.join(os.path.abspath(a.plan_dir), '_board')).fold()}
            use = knowstale.entry_use(a.plan_dir, view, time.time(), a.unused, tdir=a.transcripts, budget=None)
            if use is None:
                print('no transcripts found')
                return 1
            got = knowstale.unused_candidates(a.plan_dir, use, time.time())
            print(f'{len(got)} archive candidates (listed on >= {knowstale.UNUSED_MIN_ITEMS} items in '
                  f'{a.unused} days, opened by none, added >= {knowstale.UNUSED_MIN_AGE:g} days ago):')
            for n, k in sorted(got.items(), key=lambda x: (-x[1], x[0])):
                print(f'  {n}\tlisted on {k} items')
            rest = sorted(((n, k, u) for n, (k, u) in use.items() if n not in got),
                          key=lambda x: (x[2] / x[1] if x[1] else 9, -x[1], x[0]))
            print(f'{len(use)} entries; never listed {sum(1 for _, k, _u in rest if not k)}; the others by '
                  'items listed on / opened on, least opened first:')
            for n, k, u in rest[:20]:
                if k:
                    print(f'  {n}\tlisted {k}, opened {u}')
            return 0
        recs = knowaudit.collect(a.plan_dir, a.transcripts)
        for ln in knowaudit.report(recs, a.since, knowaudit.anchors(a.plan_dir)):
            print(ln)
        if a.per_instance:
            for r in knowaudit.split(recs, a.since)[1]:
                print(f'{r["time"][:16]} {r["file"][:8]} {r.get("item") or "-"} strong={",".join(r["strong"]) or "-"} '
                      f'weak={",".join(r["weak"]) or "-"} hook={len(r["hook"])} read={",".join(r["read"]) or "-"} '
                      f'edited={",".join(r["edited"]) or "-"} consulted={",".join(r["consulted"]) or "-"} '
                      f'finds={r["finds"]} greps={r["greps"]}')
        if a.hook_cost:
            from . import knowhints
            c = knowaudit.hook_cost(a.plan_dir, knowaudit.split(recs, a.since)[1], knowhints.HOOK_MIN)
            u, p = c['unlisted'], knowaudit._pct
            print(f'hook cost (after group, {c["instances"]} instances, {c["with_scores"]} with a score file; '
                  f'bar {knowhints.HOOK_MIN}): touched {c["touched"]}, listed before {c["hit"]} = '
                  f'{p(knowaudit._ratio(c["hit"], c["touched"]))}')
            print(f'  unlisted {sum(u.values())}: hidden by the bar {u["below"]}, linked but over the bar {u["over"]}, '
                  f'anchored on an opened file {u["whole"]}, no score file {u["no_scores"]}, '
                  f'no opened file links it {u["none"]}')
            for it, n, k, s in c['below_names']:
                print(f'    {it} {n} ({k}, score {s:.3f})')
            top = sorted(c['none_names'].items(), key=lambda kv: (-kv[1], kv[0]))[:8]
            print('  most often opened with no listing and no file link: '
                  + ', '.join(f'{n} {k}' for n, k in top))
            for m, x in c['extra'].items():
                print(f'  bar {m:.2f}: hook +{x["listed"]} listed, +{x["used"]} opened -> precision '
                      f'{p(knowaudit._ratio(c["used"] + x["used"], c["listed"] + x["listed"]))}; recall '
                      f'{p(knowaudit._ratio(c["hit"] + x["caught"], c["touched"]))} (+{x["caught"]})')
        if a.replay:
            for label, g in zip(('before', 'after'), knowaudit.split(recs, a.since)):   # R5559
                x = knowaudit.replay_strong(a.plan_dir, g)
                pr = lambda p: f'{p[1]}/{p[0]} = {knowaudit._pct(knowaudit._ratio(p[1], p[0]))}'  # noqa: E731
                print(f'replay strong ({label} group, per item, {x["items"]} items of which {x["quotes"]} Quotes): '
                      f'as listed {pr(x["recorded"])}, today\'s matcher {pr(x["replayed"])}; Quotes only: as listed '
                      f'{pr(x["quote_recorded"])}, today\'s matcher {pr(x["quote_replayed"])}')
            print("replay hook (after group; whole-file anchors always, symbol anchors and watches by item score):")
            for x in knowaudit.replay_hook(a.plan_dir, knowaudit.split(recs, a.since)[1],
                                           (0.0, 0.05, 0.1, 0.15, 0.2, None), knowaudit.anchors(a.plan_dir)):
                lo = 'drop' if x['min'] is None else '%.2f' % x['min']
                print(f'  min {lo}: listed {x["listed"]} '
                      f'({x["instances"]} items), opened/edited {x["used"]} = precision '
                      f'{knowaudit._pct(x["precision"])}; recall {x["hit"]}/{x["touched"]} = '
                      f'{knowaudit._pct(x["recall"])}')
            sets = [(m, h) for m in (0.15, 0.2, 0.25, 0.3) for h in (1, 2, 3)]
            print("replay (today's matcher on the before group's items; weak = the weaker-match list):")
            for x in knowaudit.replay(a.plan_dir, knowaudit.split(recs, a.since)[0], sets):
                print(f'  min {x["min"]:.2f} head {x["head"]}: weak {x["per_instance"] or 0:.2f}/instance, '
                      f'precision {knowaudit._pct(x["weak_precision"])}; recall strong '
                      f'{knowaudit._pct(x["recall_strong"])} -> with weak {knowaudit._pct(x["recall_both"])} '
                      f'({x["instances"]} items, {x["touched"]} touched); read-only {x["read_only"]}: '
                      f'{knowaudit._pct(x["ro_strong"])} -> {knowaudit._pct(x["ro_both"])}')
        return 0
    if a.cmd == 'list':      # R3403: the whole catalogue, for a worker the brief's shortlist did not serve
        from . import knowhints
        pre = kn.ARCHIVE_DIR + '/' if a.archive else ''
        for e in knowhints.load(a.plan_dir, archive=a.archive):
            print(f'{pre}{e["name"]}\t{e["title"]}{"  (stale)" if e["stale"] else ""}')
        return 0
    if a.cmd == 'commit':
        return knowledge_commit(a.plan_dir, a.files, a.message)
    if a.cmd == 'rules':     # R531: the writing rules on demand (a runtime's hook may show them on an edit)
        print(kn.write_rules(a.plan_dir.replace('\\', '/').rstrip('/'), os.environ.get('AB_PLAN_LINT') or None))
        return 0
    if a.cmd == 'find':
        hits = find_entries(a.plan_dir, a.target, archive=a.archive)
        fd, rel_dir = (kn.archive_dir(a.plan_dir), f'knowledge/{kn.ARCHIVE_DIR}') if a.archive else (kd, 'knowledge')
        for n, field, v, rel in hits:
            print(f'{rel_dir}/{n}\t{field}: {v}\t({rel})\t{kn.entry_title(os.path.join(fd, n))}')
        if not hits:
            print(f'no archived entry is anchored on or mentions {a.target}' if a.archive else
                  f'no entry is anchored on {a.target}: add a new one with `anchor:` '
                  '(entries kept for history: add --archive)')
        return 0
    repo_map = kn.repos(a.plan_dir)
    if a.files:
        names = [os.path.basename(x) if x.endswith('.md') else os.path.basename(x) + '.md' for x in a.files]
    else:
        names = [n for n, fm in _entries(kd) if isinstance(fm.get('anchor'), str) and fm['anchor'].strip()
                 and not (isinstance(fm.get('as_of'), str) and fm['as_of'].strip())]
    marks = kn.read_marks(a.plan_dir)
    rc = 0
    for n in names:
        p = os.path.join(kd, n)
        try:
            with open(p, encoding='utf-8', newline='') as fh:
                text = fh.read()
        except OSError as e:
            print(f'knowledge/{n}: {e}', file=sys.stderr)
            rc = 1
            continue
        fm = front_matter(text) or {}
        anchor = fm.get('anchor') if isinstance(fm.get('anchor'), str) else ''
        if not anchor.strip():
            print(f'knowledge/{n}: no anchor: add `anchor: <kind>:<object>` first', file=sys.stderr)
            rc = 1
            continue
        v = _stamp_value(anchor, repo_map)
        new = set_front_matter(text, 'as_of', v)
        if new != text:
            with open(p, 'w', encoding='utf-8', newline='') as fh:
                fh.write(new)
        # R2155/R11095-3: re-checked: the new as_of ends reconcile's runtime mark and re-stamp of the entry; a stamp
        # that leaves as_of as it was (same HEAD / day) drops them here
        old = fm.get('as_of').strip() if isinstance(fm.get('as_of'), str) else ''
        was = kn.stale_mark(marks, n, old)
        if v == old and (n in marks['stale'] or n in marks['stamp']):
            marks['stale'].pop(n, None)
            marks['stamp'].pop(n, None)
            try:
                kn.write_marks(a.plan_dir, marks)
            except OSError:
                pass
        print(f'knowledge/{n}: as_of: {v}' + (' (stale mark cleared)' if was else ''))
    return rc


def main(argv):
    """`ab plan <lint|archive|show|run|reflect|knowledge|init|adopt> ...` (all but run/reflect need no board)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8')
        except Exception:
            pass
    if argv and argv[0] in ('init', 'adopt'):    # R1536: make a plan dir a board family (manual mode)
        from . import planinit
        return planinit.main(argv[0], argv[1:])
    cmds = {'lint': lint_main, 'archive': archive_main, 'show': show_main, 'run': run_main,
            'reflect': reflect_main, 'knowledge': knowledge_main}
    if not argv or argv[0] not in cmds:
        print(f'usage: ab plan {{{"|".join([*cmds, "init", "adopt"])}}} <plan_dir> ... (ab plan <cmd> --help)',
              file=sys.stderr)
        return 2
    return cmds[argv[0]](argv[1:])
