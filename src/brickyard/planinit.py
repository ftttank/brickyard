"""`ab plan init <dir>` / `ab plan adopt <dir>`: make a plan dir a board family (R1536, under R1517/R1522).

    ab plan init  <dir> [--goal TEXT] [--workload NAME] [--no-git]   a new plan
    ab plan adopt <dir> [--workload NAME] [--no-git]                  an existing task_plan.md

Both end in the same state, the shape docs/plan.md calls `ab/v1`, in *manual mode* (no daemon):
- `_board/` exists (an empty board),
- task_plan.md has `## Goal`, `## Direction` and `## Workloads`; a missing one is inserted
  before `## Phases` / `## Archived Phases` (or appended). The Workloads row is
  `<workload> | long | ai | paused | 6`: Max 6 like the daemon-managed families (R49; only a daemon reads
  it, as a ceiling), paused, because nobody runs a daemon for it; ordinary sessions
  work its items with `ab inbox/claim/done --as <workload>`. Starting a daemon on the family later hands
  the ready items over (a paused workload with ready items is still started, docs/control.md).
- `knowledge/` exists; a missing findings.md becomes the pointer to it,
- `.gitignore` lists the runtime dirs (`_board/` ...), missing lines appended,
- git: `git init` + a first commit of the plan files (.gitignore and every top-level *.md but
  dashboard.md), unless the dir is already inside a work tree: the plan's own repo (top == dir) only
  gets its untracked plan files committed; a repo above it is the user's, nothing is committed,
- the plan's own repo has the commit check on Goal / Direction / Workloads (control/spechook.py, R17650).
Idempotent, and it never deletes or rewrites existing text: it only adds what is missing and prints
each step. What it cannot fix (e.g. a retired `## Next Step`) is printed as a note from planschema.
"""
import argparse
import os
import re
import subprocess

from .board import Board
from .control import planschema, spechook
from .prompttext import texts
from .winproc import quiet_kw

TEXT = texts(__file__)
WORKLOADS_HEAD = ('| Workload | Kind | Executor | Desired | Max | Owns | Notes |\n'
                  '|---|---|---|---|---|---|---|\n')
GITIGNORE = ('_board/', '_runtime/', '_status/', '_scratch/', '_drafts/', 'dashboard.md',
             '.brickyard/')     # R11095-1: the knowledge repository, a git repo of its own (knowledge.knowledge_repo)
_STOP = re.compile(r'^##\s+(phases|archived phases)\s*#*\s*$', re.I)


def _sections_blank(name):
    """Body for an inserted section; the order of REQUIRED + workloads below is the insertion order."""
    return {
        'goal': TEXT('blank.goal'),
        'direction': TEXT('blank.direction'),
    }[name]


def _read(path):
    with open(path, encoding='utf-8', newline='') as f:
        return f.read()


def _write(path, text):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    os.replace(tmp, path)


def _h2_names(text):
    """Lowercased level-2 heading names outside ``` fences (the planschema reading)."""
    return {name for name, _h, _b in planschema._sections(text)}


def _insert_at(lines):
    """Index of the first `## Phases` / `## Archived Phases` heading outside fences, else len(lines)."""
    fence = False
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith('```'):
            fence = not fence
        elif not fence and _STOP.match(s):
            return i
    return len(lines)


def manual_note():
    return TEXT('manual-note')


def workloads_row(workload):
    return f'| {workload} | long | ai | paused | 6 |  | {manual_note()} |\n'


def add_sections(text, workload, goal=None):
    """-> (new text, [added section names]). Adds missing Goal / Direction / Workloads only."""
    have = _h2_names(text)
    nl = '\r\n' if '\r\n' in text else '\n'
    blocks, added = [], []
    for name, title in (('goal', 'Goal'), ('direction', 'Direction'), ('workloads', 'Workloads')):
        if name in have:
            continue
        if name == 'workloads':
            body = WORKLOADS_HEAD + workloads_row(workload)
        elif name == 'goal' and goal:
            body = goal.strip() + '\n'
        else:
            body = _sections_blank(name)
        blocks.append(f'## {title}\n{body}\n')
        added.append(title)
    if not blocks:
        return text, []
    new = ''.join(blocks).replace('\n', nl)
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(('\n', '\r')):
        lines[-1] += nl
    i = _insert_at(lines)
    if i == len(lines) and lines and lines[-1].strip():
        new = nl + new
    lines[i:i] = [new]
    return ''.join(lines), added


def new_plan_text(name, workload, goal=None):
    text = f'# Task Plan: {name}\n<!-- plan-format: {planschema.VERSION} -->\n\n## Phases\n'
    return add_sections(text, workload, goal)[0]


def _git(d, *args):
    return subprocess.run(['git', '-C', d, *args], capture_output=True, text=True, encoding='utf-8',
                          errors='replace', stdin=subprocess.DEVNULL, **quiet_kw())


def _in_work_tree(d):
    try:
        r = _git(d, 'rev-parse', '--is-inside-work-tree')
    except OSError:
        return None
    return r.returncode == 0 and r.stdout.strip() == 'true'


def _plan_files(d):
    """Top-level plan files to commit: .gitignore plus every *.md except the generated dashboard.md
    (progress.md, findings_archive.md, wiki.md ... are history the old plan keeps, R1538)."""
    names = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))
                   and f.lower().endswith('.md') and f.lower() != 'dashboard.md')
    return [f for f in ('.gitignore',) if os.path.exists(os.path.join(d, f))] + names


def _same_dir(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _git_setup(d, verb, say):
    inside = _in_work_tree(d)
    if inside is None:
        say('git: not found on PATH; skipped')
        return
    if inside:
        top = _git(d, 'rev-parse', '--show-toplevel').stdout.strip()
        if not top or not _same_dir(top, d):
            say(f'git: already inside the work tree {top}; nothing committed (commit the plan files there yourself)')
            return
        # the plan's own repo (an earlier init/adopt): commit plan files it left untracked
        r = _git(d, 'ls-files', '--others', '--exclude-standard', '--', *_plan_files(d))
        files = [f for f in r.stdout.split('\n') if f.strip()] if r.returncode == 0 else []
        if not files:
            say(f'git: already inside the work tree {top}; plan files all tracked')
            return
        _git(d, 'add', '--', *files)
        # --no-verify: a file never committed before holds no decided spec the spechook could guard
        r = _git(d, 'commit', '-q', '--no-verify', '-m', f'ab plan {verb}: plan files left untracked', '--', *files)
        if r.returncode:
            say(f'git: already inside the work tree {top}; commit of {", ".join(files)} failed '
                f'({(r.stderr or r.stdout).strip()[:200]}): commit by hand')
        else:
            say(f'git: already inside the work tree {top}; committed the untracked {", ".join(files)}')
        return
    r = _git(d, 'init', '-q')
    if r.returncode:
        say(f'git: init failed: {r.stderr.strip()}')
        return
    files = _plan_files(d)
    _git(d, 'add', '--', *files)
    r = _git(d, 'commit', '-q', '-m', f'ab plan {verb}: plan files', '--', *files)
    if r.returncode:
        say(f'git: initialised; first commit failed ({(r.stderr or r.stdout).strip()[:200]}): commit by hand')
    else:
        say(f'git: initialised and committed {", ".join(files)}')


def setup(plan_dir, verb, workload=None, goal=None, git=True, say=print):
    """Bring plan_dir to the board-family shape. -> 0. `verb` is 'init' or 'adopt' (only for messages)."""
    d = os.path.abspath(plan_dir)
    name = os.path.basename(d.rstrip('\\/'))
    workload = workload or name
    tp = os.path.join(d, 'task_plan.md')
    if verb == 'init' and not os.path.exists(tp):
        os.makedirs(d, exist_ok=True)
        _write(tp, new_plan_text(name, workload, goal))
        say('task_plan.md: created (Goal, Direction, Workloads, Phases)')
    else:
        text = _read(tp)
        new, added = add_sections(text, workload, goal)
        if added:
            _write(tp, new)
            say(f'task_plan.md: added {", ".join("## " + a for a in added)}')
        else:
            say('task_plan.md: has Goal, Direction and Workloads already')
    b = Board(os.path.join(d, '_board'))
    had = b.exists()
    b.ensure()
    say('_board: exists' if had else '_board: created (empty board)')
    kdir = os.path.join(d, 'knowledge')
    say('knowledge/: exists' if os.path.isdir(kdir) else 'knowledge/: created')
    os.makedirs(kdir, exist_ok=True)
    fp = os.path.join(d, 'findings.md')
    if not os.path.exists(fp):
        _write(fp, TEXT('findings-pointer'))
        say('findings.md: created (pointer to knowledge/)')
    else:
        say('findings.md: kept as it is (move entries into knowledge/ by hand if you want them there)')
    gi = os.path.join(d, '.gitignore')
    old = _read(gi) if os.path.exists(gi) else ''
    have = {ln.strip() for ln in old.splitlines()}
    missing = [g for g in GITIGNORE if g not in have]
    if missing:
        sep = '' if not old or old.endswith('\n') else '\n'
        head = '' if old else '# runtime state of the board family (ab plan, R1536)\n'
        _write(gi, old + sep + head + ''.join(m + '\n' for m in missing))
        say(f'.gitignore: added {" ".join(missing)}')
    if git:
        _git_setup(d, verb, say)
        try:
            if spechook.install(d):     # after the first commit, which has no card to cite
                say('git: commit check on Goal, Direction and Workloads installed')
        except OSError as e:
            say(f'git: commit check not installed ({e}); the next daemon start installs it')
    for p in planschema.check(_read(tp)):
        say(f'note: {p}')
    say(f'ready: work it with ab --board "{os.path.join(d, "_board")}" --as {workload} inbox|claim|done '
        '(manual mode, docs/plan.md)')
    return 0


def main(verb, argv):
    p = argparse.ArgumentParser(prog=f'ab plan {verb}')
    p.add_argument('plan_dir')
    if verb == 'init':
        p.add_argument('--goal', help='the Goal paragraph (else a placeholder you fill in)')
    p.add_argument('--workload', help='workload name for the Workloads row (default: the dir name)')
    p.add_argument('--no-git', action='store_true', help='skip git init / first commit')
    a = p.parse_args(argv)
    tp = os.path.join(a.plan_dir, 'task_plan.md')
    if verb == 'init' and os.path.exists(tp):
        print(f'ab plan init: {tp} exists; use `ab plan adopt {a.plan_dir}`', flush=True)
        return 1
    if verb == 'adopt' and not os.path.isfile(tp):
        print(f'ab plan adopt: no {tp}; use `ab plan init {a.plan_dir}` for a new plan', flush=True)
        return 1
    return setup(a.plan_dir, verb, workload=a.workload, goal=getattr(a, 'goal', None), git=not a.no_git)
