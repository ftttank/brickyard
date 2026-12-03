"""Plan-file upkeep by reconcile (board R710 option A, R727): the progress log and the size budgets.

Under the daemon the board is the one source of task state; the plan files keep what the board can't
(goal, direction, knowledge). Two chores no instance should spend tokens on are done here:

progress log (policy plan_log, default 0 since R2312)
    Off by default: the board is the one human-readable history of done items (`ab list --state done`,
    which keep the most recent 600 plus _board/archive), so the progress.md board-log copy is redundant
    and only adds trim churn. Set plan_log to 1 to also keep a grep-able plain-text done stream here.
    When on, every item that newly became done (an instance's `ab done`, or a wait the board settled) gets
    one line in the family's progress.md, under that day's block, created at the end of the file if absent:

        ## Session YYYY-MM-DD (board log)
        - R710 [45897859] done 15:40 — <title> → <first line of the result, not the 'how to verify' line>

    `_board/plan_upkeep.json` keeps the board seq logged so far, so a line is written once even after
    archiving moved the block away; the first run only sets that mark (no back-fill of old history).
    An id already in the day's block is not written again. The write is atomic and compare-and-swap,
    like the board-state block (planstate.py): only the day's block grows, nothing else is touched.
    No progress.md: nothing is written.

budgets (plan_budget_kb, default 30)
    progress.md over the budget (R1499): reconcile first trims what it owns itself, every tick, no backoff:
    the `## Archived Sessions` index becomes one line per month, and board-log lines move to
    progress_archive.md oldest first (line by line, not per day block) until the file is at 75% of the
    budget. Still over (or task_plan.md over): run policy plan_archive_cmd on the family dir (the core
    names no product path; the runtime adapter supplies the default, see Runtime.plan_archive_cmd). A run
    that fails or leaves a file over budget is logged once to `_runtime/plan_upkeep.log` and not retried
    for plan_archive_retry (default 6h), and one `type: plan-budget` request goes to the family's workload
    with the section sizes (never two open; plan_trim_cooldown after one closes), so it is not silent.
    findings.md over the budget needs judgment (each entry's Keep
    while), so it becomes one `type: plan-trim` request to the family's workload: never two open at once,
    and none within plan_trim_cooldown (default 24h) of the last one closing. A plan with a knowledge/ dir
    (R1351) is measured there instead: any entry file over FILE_BUDGET (6KB; the 40KB dir cap went in R2137).

(The goal-drift check that compared a `## Goal Ledger` table with the board went with the Ledger itself,
R445 / R449 = B: nobody kept the table up, so the check had nothing true to compare.)

(The automatic wiki refresh, R1010, was removed in R2553: of 467 instances only the refresh cards themselves
read wiki.md, and each refresh cost a whole instance turn. A wiki-refresh request now comes only from the user:
`ab plan wiki` / the console's Wiki button, plan.post_wiki_request. Old policy.json keys plan_wiki /
plan_wiki_after / plan_wiki_guide are ignored.)

(The codify review, R2299 — a `codify-review` card when one item type was AI-handled codify_after times with no
handler in _board/handlers.json — was removed in R2937: a family's need to script a recurring step is now a
Reflect candidate for a family-scoped Just-in-time skill. Old policy.json keys plan_codify / codify_after /
codify_cooldown are ignored.)

knowledge staleness (plan_knowledge_stale, default 1; R2155): see knowstale.py.
"""
import copy
import os
import re
import subprocess
import sys
import time
from datetime import datetime

from .. import knowledge as kn
from ..board import CLAIMABLE, VERIFY_RE, Board, atomic_write
from .common import read_json, write_json

STATE_FILE = 'plan_upkeep.json'
LOG_TITLE = 'Session {date} (board log)'
TRIM_TYPE = 'plan-trim'
TITLE_MAX = 60
RESULT_MAX = 140
ARCHIVE_TIMEOUT = 120


def _one(s, n):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def _read(path):
    with open(path, encoding='utf-8', newline='') as fh:
        return fh.read()


def result_line(result):
    """First line of a result worth logging: not the board's '(settled by …)' preface, not 'how to verify'."""
    for ln in str(result or '').splitlines():
        s = ln.strip()
        if not s or s.startswith('(settled by the board') or VERIFY_RE.match(s):
            continue
        return _one(s, RESULT_MAX)
    return ''


def done_lines(events, items, after_seq):
    """-> [(date 'YYYY-MM-DD', item id, line)] for done events with seq > after_seq, in board order."""
    claimer, out = {}, []
    for e in events:
        if e['op'] == 'claim':
            claimer[e.get('id')] = e.get('instance')
        if e['op'] != 'done' or e['seq'] <= after_seq:
            continue
        it = items.get(e.get('id'))
        if not it or it['kind'] not in CLAIMABLE:
            continue
        who = claimer.get(it['id']) or e.get('instance') or '?'
        short = str(who)[:8]
        d = datetime.fromtimestamp(e['t'])
        res = result_line(e.get('result'))
        line = f'- {it["id"]} [{short}] done {d:%H:%M} — {_one(it["title"], TITLE_MAX)}' + (f' → {res}' if res else '')
        out.append((d.strftime('%Y-%m-%d'), it['id'], line))
    return out


_HEAD = re.compile(r'^## ', re.M)


def splice_log(text, entries):
    """text + entries [(date, id, line)] -> new text. Each line goes to the end of its day's board-log
    block (a new block at the end of the file if there is none); an id already in that block is skipped."""
    nl = '\r\n' if '\r\n' in text else '\n'
    for date in sorted({d for d, _, _ in entries}):
        head = '## ' + LOG_TITLE.format(date=date)
        m = re.search(r'^' + re.escape(head) + r'[ \t]*\r?$', text, re.M)
        if m:
            nxt = _HEAD.search(text, m.end())
            at = nxt.start() if nxt else len(text)
            body = text[m.end():at]
        else:
            body = ''
        have = set(re.findall(r'^- ([A-Z]\d+) \[', body, re.M))
        new = []
        for d, iid, line in entries:
            if d == date and iid not in have:
                have.add(iid)
                new.append(line)
        if not new:
            continue
        add = nl.join(new)
        if m:
            before = text[:at].rstrip('\r\n')
            rest = text[at:]
            text = before + nl + add + nl + (nl + rest if rest else '')
        else:
            before = text.rstrip('\r\n')
            text = (before + nl + nl if before else '') + head + nl + add + nl
    return text


def append_log(path, entries, tries=3, _before_replace=None):
    """-> 'written' | 'unchanged' | 'missing' | 'busy'. Atomic, compare-and-swap (re-read before replace)."""
    if not os.path.isfile(path):
        return 'missing'
    for _ in range(tries):
        try:
            text = _read(path)
        except OSError:
            return 'busy'
        new = splice_log(text, entries)
        if new == text:
            return 'unchanged'
        if _before_replace:            # tests: simulate a concurrent edit here
            _before_replace()
        try:
            if _read(path) != text:    # someone edited it since we read: redo on their text
                continue
            atomic_write(path, new)
        except OSError:
            return 'busy'
        return 'written'
    return 'busy'


def log_progress(family, events, items, state, _before_replace=None):
    prog = os.path.join(family, 'progress.md')
    top = events[-1]['seq'] if events else 0
    if not os.path.isfile(prog):
        return 'missing'
    last = state.get('log_seq')
    if last is None:                   # first run: start from here, never back-fill old history
        state['log_seq'] = top
        return 'baseline'
    entries = done_lines(events, items, last)
    res = append_log(prog, entries, _before_replace=_before_replace) if entries else 'unchanged'
    if res in ('written', 'unchanged'):
        state['log_seq'] = top
    return res


# ---------------------------------------------------------------- budgets
def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def archive_argv(cmd, plan_dir):
    """policy plan_archive_cmd (a list, or a string split on spaces) -> argv. `{plan_dir}` is replaced (else
    the dir is appended); `~` is expanded; a bare `python` runs as this interpreter."""
    parts = list(cmd) if isinstance(cmd, (list, tuple)) else str(cmd).split()
    parts = [os.path.expanduser(str(x)) for x in parts if str(x)]
    if not parts:
        return None
    if any('{plan_dir}' in x for x in parts):
        parts = [x.replace('{plan_dir}', plan_dir) for x in parts]
    else:
        parts.append(plan_dir)
    if parts[0] in ('python', 'python3'):
        parts[0] = sys.executable
    return parts


def _log(family, now, text):
    try:
        d = os.path.join(family, '_runtime')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'plan_upkeep.log'), 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(f'{datetime.fromtimestamp(now):%Y-%m-%d %H:%M:%S} {text}\n')
    except OSError:
        pass


_BLOG_HEAD = re.compile(r'^## Session (\d{4}-\d{2}-\d{2}) \(board log\)[ \t]*$')
_DATE = re.compile(r'\b(\d{4}-\d{2})-\d{2}\b')
_MONTH_LINE = re.compile(r'^- (\d{4}-\d{2}): (\d{4}-\d{2}-\d{2}) … (\d{4}-\d{2}-\d{2})\s*$')
INDEX_HEAD = '## Archived Sessions'
INDEX_NOTE = ('Moved to `progress_archive.md` (not read on resume; grep it when you need this history). '
              'One line per month: first … last date archived.')
TRIM_TARGET = 0.75      # R1499: trim the board log to 75% of the budget, so it isn't redone every tick


def _sections(lines):
    """lines (keepends) -> [[start, end)] of the preamble and each `## ` section."""
    starts = [0] + [i for i, ln in enumerate(lines) if ln.startswith('## ') and i]
    return [(s, e) for s, e in zip(starts, starts[1:] + [len(lines)])]


def compact_index(body, extra_dates=()):
    """R1499: the `## Archived Sessions` body (lines after the heading) -> one line per month, giving the first
    and last date archived. Idempotent: an already compacted line is read back as its two dates."""
    months = {}

    def add(d):
        lo, hi = months.get(d[:7], (d, d))
        months[d[:7]] = (min(lo, d), max(hi, d))
    for ln in body:
        s = ln.rstrip('\r\n')
        m = _MONTH_LINE.match(s)
        if m:
            add(m.group(2))
            add(m.group(3))
        elif s.startswith('- '):
            for d in re.findall(r'\b\d{4}-\d{2}-\d{2}\b', s):
                add(d)
    for d in extra_dates:
        add(d)
    return [INDEX_NOTE] + [f'- {k}: {lo} … {hi}' for k, (lo, hi) in sorted(months.items())]


def plan_trim_progress(text, limit):
    """R1499: progress.md text -> (new text, {date: [moved board-log lines]}). Compacts the Archived Sessions
    index, then moves board-log lines out oldest first until the file is within TRIM_TARGET of the budget.
    Hand-written sections are never touched (they need judgment: see request_budget)."""
    nl = '\r\n' if '\r\n' in text else '\n'
    lines = text.splitlines(keepends=True)
    target = int(limit * TRIM_TARGET)
    size = len(text.encode('utf-8'))
    moved, drop = {}, set()
    blogs = sorted(((m.group(1), s, e) for s, e in _sections(lines)
                    for m in [_BLOG_HEAD.match(lines[s].rstrip('\r\n'))] if m))
    if size > limit:
        for date, s, e in blogs:
            for i in range(s + 1, e):
                if size <= target:
                    break
                drop.add(i)
                size -= len(lines[i].encode('utf-8'))
                if lines[i].strip():
                    moved.setdefault(date, []).append(lines[i].rstrip('\r\n'))
            else:                       # the whole block went: its heading goes too
                drop.add(s)
                size -= len(lines[s].encode('utf-8'))
                continue
            break
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    idx = next(((s, e) for s, e in _sections(kept) if kept[s].rstrip('\r\n') == INDEX_HEAD), None)
    if idx is None and not moved:
        return text, moved
    if idx:
        s, e = idx
        body = [ln for ln in kept[s + 1:e] if ln.strip()]
        new = [INDEX_HEAD] + compact_index(body, moved)
        if [x.rstrip('\r\n') for x in kept[s:e] if x.strip()] != new:
            kept[s:e] = [x + nl for x in new] + [nl]
    else:
        block = [x + nl for x in [INDEX_HEAD] + compact_index([], moved)] + [nl]
        t = next((i for i, ln in enumerate(kept) if ln.startswith('# ')), None)
        at = t + 1 if t is not None else 0
        kept[at:at] = ([nl] if t is not None else []) + block
    out = ''.join(kept)
    if not out.endswith(('\n', '\r')) and out:
        out += nl
    return (out if out != text else text), moved


def trim_progress(path, limit):
    """Apply plan_trim_progress: archive first (append to progress_archive.md: a crash duplicates, never loses),
    then an atomic compare-and-swap write. -> None (nothing to do / busy) or (bytes before, after, lines moved)."""
    try:
        text = _read(path)
    except OSError:
        return None
    new, moved = plan_trim_progress(text, limit)
    if new == text:
        return None
    try:
        if _read(path) != text:
            return None
        if moved:
            nl = '\r\n' if '\r\n' in text else '\n'
            arch = os.path.join(os.path.dirname(path), 'progress_archive.md')
            head = '' if os.path.exists(arch) else f'# Archive of progress.md{nl}{nl}'
            chunk = ''.join(f'{nl}## Session {d} (board log){nl}' + nl.join(ls) + nl for d, ls in sorted(moved.items()))
            with open(arch, 'a', encoding='utf-8', newline='') as fh:
                fh.write(head + chunk)
        atomic_write(path, new)
    except OSError:
        return None
    return len(text.encode('utf-8')), len(new.encode('utf-8')), sum(map(len, moved.values()))


def _over(family, limit):
    return [n for n in ('progress.md', 'task_plan.md') if _size(os.path.join(family, n)) > limit]


def run_archive(family, policy, state, now, runner=None):
    limit = float(policy.get('plan_budget_kb') or 30) * 1024
    over = _over(family, limit)
    if not over:
        if (state.get('archive') or {}).get('next_t'):
            state['archive'] = {k: v for k, v in state['archive'].items() if k not in ('next_t', 'over')}
        return 'ok'
    if 'progress.md' in over:       # R1499: reconcile owns the board log, so it trims it itself, no backoff
        r = trim_progress(os.path.join(family, 'progress.md'), limit)
        if r:
            _log(family, now, f'progress.md board log trimmed: {r[0]}B -> {r[1]}B, {r[2]} line(s) -> progress_archive.md')
            over = _over(family, limit)
            if not over:
                state['archive'] = {'t': now, 'rc': 0, 'trimmed': list(r)}
                return 'trimmed'
    argv = archive_argv(policy.get('plan_archive_cmd') or '', family)
    if not argv:
        return 'no-cmd'
    prev = state.get('archive') or {}
    if prev.get('next_t', 0) > now:
        return 'backoff'
    try:
        r = (runner or _run)(argv)
        rc, out = r.returncode, (r.stdout or '') + (r.stderr or '')
    except (OSError, subprocess.SubprocessError) as e:
        rc, out = None, f'{e.__class__.__name__}: {e}'
    still = [n for n in ('progress.md', 'task_plan.md') if _size(os.path.join(family, n)) > limit]
    if rc == 0 and not still:
        state['archive'] = {'t': now, 'rc': 0}
        return 'archived'
    retry = float(policy.get('plan_archive_retry') or 21600)
    state['archive'] = {'t': now, 'rc': rc, 'over': still, 'next_t': now + retry}
    _log(family, now, f'archive {"failed" if rc != 0 else "left files over budget"} (rc {rc}; over: '
                      f'{", ".join(still) or "none"}); next try in {int(retry)}s: {" ".join(argv)}\n'
                      + '\n'.join('    ' + ln for ln in out.strip().splitlines()[-20:]))
    return 'failed' if rc != 0 else 'still-over'


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, encoding='utf-8', errors='replace',
                          timeout=ARCHIVE_TIMEOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


BUDGET_TYPE = 'plan-budget'


def _section_sizes(path):
    try:
        lines = _read(path).splitlines(keepends=True)
    except OSError:
        return []
    out = [((lines[s].rstrip('\r\n') if lines[s].startswith('## ') else '(top)'),
            len(''.join(lines[s:e]).encode('utf-8'))) for s, e in _sections(lines)]
    return sorted(out, key=lambda x: -x[1])


def request_budget(family, name, board_root, view, policy, now, state):
    """R1499: the archive ran (or can't) and a file is still over budget: don't stay silent until the next
    retry. One `type: plan-budget` request to the family's workload with the section sizes; never two open,
    none within plan_trim_cooldown of the last one closing."""
    limit = float(policy.get('plan_budget_kb') or 30) * 1024
    over = _over(family, limit)
    if not over:
        return 'ok'
    items = [i for i in view['items'].values() if i.get('type') == BUDGET_TYPE]
    if any(i['state'] in ('open', 'claimed') for i in items):
        return 'open'
    last = max([i.get('closed_t') or 0 for i in items] + [0])
    if last and now - last < float(policy.get('plan_trim_cooldown') or 0):
        return 'cooldown'
    wl = trim_target(view, name)
    if not wl:
        return 'no-workload'
    fam = family.replace('\\', '/')
    a = state.get('archive') or {}
    facts = []
    for n in over:
        secs = _section_sizes(os.path.join(family, n))
        facts.append(f'{n} is {_size(os.path.join(family, n)) // 1024}KB; largest sections: '
                     + ', '.join(f'"{h[:60]}" {b // 1024}KB' for h, b in secs[:6]))
    body = (f'{"; ".join(facts)}. Budget {int(limit // 1024)}KB. Reconcile already moved the old board-log lines '
            f'out and ran the archive command (rc {a.get("rc")}; log `{fam}/_runtime/plan_upkeep.log`), and the file '
            'is still over: what is left is hand-written or the archive script cannot move it (R1499). Shorten it: '
            f'move stale hand-written sections to `{fam}/progress_archive.md` (append, never delete) or for '
            f'task_plan.md run `ab plan archive "{fam}"` / shorten completed phases; if the archive '
            'command failed, fix the cause. Do not edit the `(board log)` blocks or the Goal/Direction/Workloads. '
            'Done when every file is within budget, or say what has to stay and why.')
    Board(board_root, clock=lambda: now).post('request', wl, 'reconcile',
                                              f'{", ".join(over)} still over {int(limit // 1024)}KB after archiving',
                                              body, type=BUDGET_TYPE)
    return 'posted'


def trim_target(view, family_name):
    wls = [w for w in view['workloads'] if w.get('in_spec') and w['name'] not in view['human']]
    for w in wls:
        if w['name'] == family_name:
            return w['name']
    for w in wls:
        if w.get('executor') == 'ai':
            return w['name']
    return None


def _knowledge_trim(family):
    """R1351: a plan with knowledge/ -> None when every file is <= FILE_BUDGET, else (title, body) of the plan-trim
    request. No knowledge/ -> False (use the findings.md rule). R2137: no whole-dir cap any more (R1880's 90%/75%
    rule went with it); the dir size is shown in the console's Cost & health panel."""
    u = kn.usage(family)
    if u is None:
        return False
    total, big = u
    if not big:
        return None
    kd = os.path.join(family, kn.KNOWLEDGE_DIR).replace('\\', '/')
    over = [f'{len(big)} file(s) over {kn.FILE_BUDGET // 1024}KB: '
            + ', '.join(f'{n} ({b // 1024}KB)' for n, b in big[:10])]
    title = 'knowledge/ over budget: ' + '; '.join(over)
    body = ('; '.join(over) + ' (reconcile checks it every tick; R1125 Q4, R1351). '
            f'Read the entries in `{kd}`. Delete each entry whose `keep-while` no longer holds, or that another entry '
            'supersedes (its history stays in git log; no archive file): '
            f'`git -C "{family}" rm -q knowledge/<file>`. Merge entries on the same point into one file. Shorten a '
            'file over the per-file budget by rewriting it to what holds now (drop replaced states and per-task '
            'history, R474), or split it into entries that stand on their own (each with its own '
            '`title:` and `evidence:`). Run the plan lint, then commit with the paths: '
            f'`git -C "{family}" commit -m "R<id>: trim knowledge" -- knowledge/<files>`. Do not touch task_plan.md. '
            'Done when every file is within budget, or when nothing more can go: say which entries you kept and '
            'why.')
    return title, body


def request_trim(family, name, board_root, view, policy, now):
    limit = float(policy.get('plan_budget_kb') or 30) * 1024
    fp = os.path.join(family, 'findings.md')
    kt = _knowledge_trim(family)
    if kt is None:
        return 'ok'
    size = _size(fp)
    if kt is False and size <= limit:
        return 'ok'
    trims = [i for i in view['items'].values() if i.get('type') == TRIM_TYPE]
    if any(i['state'] in ('open', 'claimed') for i in trims):
        return 'open'
    cool = float(policy.get('plan_trim_cooldown') or 0)
    # R1499: the cooldown is per subject; a findings.md trim closing must not hold back a knowledge/ one
    same = [i for i in trims if str(i.get('title') or '').startswith('knowledge/') == bool(kt)]
    last = max([i.get('closed_t') or 0 for i in same] + [0])
    if last and now - last < cool:
        return 'cooldown'
    wl = trim_target(view, name)
    if not wl:
        return 'no-workload'
    if kt:
        Board(board_root, clock=lambda: now).post('request', wl, 'reconcile', kt[0], kt[1], type=TRIM_TYPE)
        return 'posted'
    fp_posix = fp.replace('\\', '/')
    body = (f'findings.md is {size // 1024}KB, over the {int(limit // 1024)}KB budget (reconcile checks it every '
            f'tick; R727). Read `{fp_posix}`; for each `###` entry whose `Keep while:` no longer holds, or that '
            'another entry supersedes, move it out with the plan archiver: '
            f'`ab plan archive "{family}" --invalidate "<exact ### heading line>||<reason>"` (one --invalidate per '
            'entry; the script appends it to findings_archive.md with the reason, never deletes). Merge entries '
            'on the same point instead of keeping both. Do not touch task_plan.md. Done when findings.md is under '
            'the budget, or when nothing more can go: say which entries you kept and why.')
    Board(board_root, clock=lambda: now).post('request', wl, 'reconcile',
                                              f'findings.md over budget ({size // 1024}KB > {int(limit // 1024)}KB): '
                                              'archive stale entries', body, type=TRIM_TYPE)
    return 'posted'


# ---------------------------------------------------------------- plan-wide questions
# R108: questions reconcile asked the user about the plan as a whole. The ids in their body are recent examples,
# not the task they belong to: the console hangs them on no task card (ui.views.tasks), and the daemon forwards
# the answer as a new card of its own (daemon.core.orphan_replies) instead of marking it read because the
# example items are done. Nothing posts `goal-drift` any more (the Goal Ledger and its drift check were removed,
# R445); the type stays listed for the ones already on the boards.
PLAN_QUESTION_TYPES = frozenset({'goal-drift'})


# ---------------------------------------------------------------- wiki refresh
# R2553: reconcile no longer posts these (the R1010 auto refresh is gone); the type is what the manual skill
# `wiki` posts (R4844: plan.WIKI_TYPE, `manual:wiki`; 'wiki-refresh' was the type before).
WIKI_TYPE = 'manual:wiki'


def upkeep(paths, view, policy, now, runner=None, secs=None):
    """Run the chores for one reconcile write. -> {'log', 'archive', 'budget', 'trim', 'knowledge'}."""
    family = paths['family']
    if not os.path.isfile(paths['plan']):
        return {}
    spath = os.path.join(paths['board'], STATE_FILE)
    state = read_json(spath, {}) or {}
    before = copy.deepcopy(state)   # deep: the chores mutate nested dicts in place, so a
                                    # shallow copy would compare equal and the write would be skipped (R2312)
    out = {}
    if policy.get('plan_log', 1):
        out['log'] = log_progress(family, view['events'], view['items'], state)
    if policy.get('plan_budget', 1):
        out['archive'] = run_archive(family, policy, state, now, runner)
        if out['archive'] in ('still-over', 'failed', 'backoff'):
            out['budget'] = request_budget(family, paths['name'], paths['board'], view, policy, now, state)
        out['trim'] = request_trim(family, paths['name'], paths['board'], view, policy, now)
    state.pop('drift', None)             # left by the removed goal-drift check (R445)
    if policy.get('plan_knowledge_stale', 1):     # R2155: knowledge/ entries whose code moved (knowstale.py)
        from .knowstale import check
        t = time.monotonic()
        r = check(family, paths['name'], paths['board'], view, policy, now, state, wl_for=trim_target, secs=secs)
        if secs is not None:     # R3501: the daemon's slow-tick line names it apart from the rest of reconcile
            secs['knowledge'] = time.monotonic() - t
        if r is not None:
            out['knowledge'] = r
    # R6643: small incremental condense cards while idle (knowcondense.py); not in the tick that just posted a
    # review (the view was read before it, so the condense gate cannot see it yet)
    if policy.get('knowledge_condense', 1) and 'review posted' not in str(out.get('knowledge') or ''):
        from .knowcondense import check as condense
        r = condense(family, paths['name'], paths['board'], view, policy, now, state, wl_for=trim_target)
        if r is not None:
            out['condense'] = r
    if state != before:
        write_json(spath, state)
    return out
