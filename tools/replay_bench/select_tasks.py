"""Picks the old tasks of the controlled experiment and builds their hidden acceptance tests (R19920).

    python tools/replay_bench/select_tasks.py count            # the cheap checks only, no test runs
    python tools/replay_bench/select_tasks.py run --rules-commit <sha>    # everything -> <family>/outputs/replay-bench/tasks.json
    python tools/replay_bench/select_tasks.py measure --tasks-file <file>    # tasks picked elsewhere (tools/memory_bench)

THE RULES, committed before the program was run on the real cards. Nothing here looks at how a task went, what it
cost or how long it took; every check is mechanical (no model is called).

Words. Trunk = the commits of refs/dev/master, then those of master after the cut-over commit. A card's commits = the
trunk commits titled `R<id>:`, less those that change only knowledge/. Thread = cards linked by the first "Quoting
R..." of the body, else by parent (as outputs/cost-evidence/replay_cost.py). A card's own words = its title and body.

A card is out before any test is run when:
  no_card        its post is not on this board
  machine_card   the program posted it: a [merge] card, a knowledge review, a recheck
  asked_user     its worker asked the user something midway (the answer is not in the text)
  attachment     its own words point at an image or a pasted file
  user_env       its own words are about the user's home folder or the live machine (~/.claude, ~/.config, scheduled
                 tasks, Tailscale, a desktop installer)
  text_only      outside tests/, its commits change no code: only docs, comments, or the text of string constants
  no_tests       its commits change no tests/**/test_*.py
  slow_tests     the test files it changes take over 600 s one after another (the merge queue's last timings,
                 _runtime/test_durations.json): every arm's every run would have to run them for its verdict
Then, on code (`old` = the reference code before the step, `new` = after it):
  conflict       its commits do not cherry-pick on `old` without a conflict, or change nothing there
  no_f2p         no test of the changed test files fails twice on `old` + the new test files and passes twice on `new`
  timeout        a run of those test files took over 1800 s, or was cut off
  wrong_src      the tests did not import the package from the checkout under test
  interface      what the hidden tests need cannot be listed: the source of a fail_to_pass test is not found, or a new
                 name it uses has no definition in `new`; or the list is over 60 entries
Tests that compare files made by a command of pyproject's [tool.brickyard.regenerate] count neither way, and those
files are not laid over a checkout: each worker's own code makes them.

interface = every name (function, class, parameter, module, option) in the fail_to_pass tests or in the test lines the
step changed that neither the start code nor the task's text holds, but `new`'s code does, with its definition line; and
every string those tests hold that is new in the same sense and is in `new`'s code or is compared in an assert.

text = the card's own words, plus what its worker was shown and a new worker cannot see: the result (conclusion and
explanation, as it was when the card was posted) of each card it quotes or refs, the ask of its parent, and the
conclusion of other cards its words name. Results of a step of the same chain are left out (remembering is what the
experiment compares) unless the card is not understandable without: it authorizes a proposal, points at a numbered or
lettered item, says "above", or its own words are under 60 characters. Those are listed in `embedded`.

Chains: candidates = rows of outputs/cost-evidence/threads.csv with family brickyard, segments 3-6, overlaps 0. Steps =
the thread's cards with a commit, in trunk order. A chain is 3 to 6 CONSECUTIVE steps that all pass, starting at the
trunk parent of its first commit: from the first step on, steps are added until one fails; with 3 or more the chain is
accepted, else the count starts again after the failing step. Candidates are tried in the order of sha256(root id)
until 6 are accepted: C1..C6; the rest are counted as not tried. Fewer than 6: fewer are written, nothing is relaxed.

Lines: a second, separate set (`lines`, L1..L6), never mixed into `chains`. Added after the first `count` showed that
only 1 of the 111 chain candidates has 3 cards with a commit, and before any test was run. Candidates = the cards with a
commit along one quote / parent line, from a card back to its thread's root, where each card's first commit landed after
the last commit of the one before; one line per thread (the longest, ties by sha256 of its last card), at least 3
cards, no thread used for a chain. Everything after that is as for chains.

Independent tasks: one card per thread at most, no card of a thread used for a chain or a line. Start S = among every
10th trunk commit, the one with the most threads that have a card passing the cheap checks, with all its commits within
the 200 commits after S, that cherry-picks on S (ties: the earlier). Cards are tested on S one after another until 16
pass: first those within the 200 commits, and when these run out the later ones; among the first, next is always the
untested one sharing the fewest source files with those that passed, ties in trunk order (with several tests at a time:
with those that had passed when it was started); the later ones likewise. A thread whose card failed may give its next
card. In the order they passed they are I1..I16; the first 8 are the 8-task set. Under 16 with this S: the next best S,
at most 3 tried; still under 16: fewer are written.
(First version, changed on the count of candidates alone, before any independent task had passed: S only after the
cut-over, no card later than 200 commits after S. Its best S had 15 candidates.)

Isolation: every checkout is a clone under <family>/_scratch/rb/ without the real repository as a remote; tests run with
an environment built from nothing (own HOME, TEMP, no AB_*, no PYTHONPATH but the plugin, a PATH without claude), in a
venv without an installed brickyard. ref.git and this program's output are never shown to a worker.
"""
import argparse
import ast
import csv
import glob
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait

HERE = os.path.dirname(os.path.abspath(__file__))
CUTOVER = '228fb8d1'                       # master: "Development moves to this repository"
OLD_TRUNK, TRUNK = 'refs/dev/master', 'master'
CHAINS, CHAIN_MIN, CHAIN_MAX = 6, 3, 6
TASKS, WINDOW, GRID, START_TRIES = 16, 200, 10, 3
INTERFACE_MAX = 60
SLOW, TIMEOUT = 600, 1800
CODE_EXT = ('.py', '.js', '.ts', '.css', '.html', '.sh', '.ps1', '.cmd', '.bat', '.mjs', '.cjs')
QUOTING = re.compile(r'Quoting (R\d+)')
CARD = re.compile(r'\bR\d+\b')
USER_ENV = re.compile(r'~[/\\]\.|[/\\]\.(claude|codex|config)[/\\]|schtasks|scheduled task|计划任务|开机|注册表|'
                      r'tailscale|funnel|安装包|installer', re.I)
ATTACHMENT = re.compile(r'\.(png|jpe?g|gif|webp)\b|\[image|附件|截图|_attachments?[/\\]', re.I)
NEEDS_PREV = re.compile(r'authoriz|make the change proposed|第 ?[\d一二三四五六七八九十]+ ?[点条个项步]|方案 ?[A-Za-z\d]|'
                        r'选项|选 ?[A-F\d]\b|\b[Oo]ption [A-Z\d]|\babove\b|\bas proposed\b|上面|刚才|按你|你说的|你建议', re.I)
_tl = threading.Lock()


def sh(args, cwd=None, env=None, check=True, data=None):
    p = subprocess.run(args, cwd=cwd, env=env, input=data, capture_output=True, encoding='utf-8', errors='replace')
    if check and p.returncode:
        raise RuntimeError(f'{args[:6]}: {p.stderr[-800:]}')
    return p


# ---------------------------------------------------------------- the board
class Board:
    """The posts, claims and results of a family's board, read from its event files (never written)."""

    def __init__(self, family):
        ev = {}
        for p in sorted(glob.glob(f'{family}/_board/archive/*.jsonl')) + [f'{family}/_board/board.jsonl']:
            with open(p, encoding='utf-8', errors='replace') as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if 'seq' in e:
                        ev[e['seq']] = e
        self.posts, self.results, self.claims, self.up = {}, defaultdict(list), defaultdict(list), {}
        self.asked = set()
        for k in sorted(ev):
            e = ev[k]
            op, i = e.get('op'), e.get('id')
            if op == 'post':
                self.posts[i] = e
                q = QUOTING.search(e.get('body') or '')
                self.up[i] = (q.group(1) if q else None) or e.get('parent')
                if e.get('to') == 'user' and e.get('parent'):
                    self.asked.add(e['parent'])
            elif op == 'claim' and e.get('instance'):
                self.claims[i].append(e['instance'])
            elif op in ('done', 'wait'):
                self.results[i].append((k, e))

    def root(self, c):
        seen = set()
        while self.up.get(c) and self.up[c] in self.up and c not in seen:
            seen.add(c)
            c = self.up[c]
        return c

    def result(self, card, before, full=True):
        """-> (conclusion, explanation) of the card as last handed in before event `before`."""
        for k, e in reversed(self.results.get(card, [])):
            if k < before:
                f = e.get('fields') or {}
                concl = f.get('conclusion') or e.get('conclusion') or ''
                body = f.get('explain') or e.get('result') or e.get('note') or ''
                return (concl or body[:300], body if full else '')
        return None


def own_words(post):
    title, body = post.get('title') or '', post.get('body') or ''
    body = re.sub(r'\n*Quoting R\d+ \(.*?\): its ask and result.*?`ab show`\.', '', body, flags=re.S).strip()
    return body if body.startswith(title) else f'{title}\n\n{body}'.strip()


def task_text(board, card, chain=()):
    """-> (text, embedded): the card's words and the results it leans on, `chain` = the chain's earlier steps."""
    post = board.posts[card]
    words, seq = own_words(post), post['seq']
    parts, embedded, shown = [words], [], {card}
    quoted = list(dict.fromkeys(QUOTING.findall(post.get('body') or '') + list(post.get('refs') or [])))
    bare = len(re.sub(r'\s', '', words)) < 60
    for c in quoted:
        if c in shown or c not in board.posts:
            continue
        shown.add(c)
        if c in chain:
            if not (bare or NEEDS_PREV.search(words)):
                continue
            embedded.append(c)
        ask, got = own_words(board.posts[c]), board.result(c, seq)
        parts.append(f'--- {c}, which this task refers to. Asked:\n{ask}\n' +
                     (f'Its result:\n{got[0]}\n\n{got[1]}' if got else '(no result yet when this was asked)'))
    par = post.get('parent')
    if par and par in board.posts and par not in shown and par not in chain:
        shown.add(par)
        parts.append(f'--- {par}, the task this one is a part of. Asked:\n{own_words(board.posts[par])}')
    for c in dict.fromkeys(CARD.findall(words)):
        if c not in shown and c not in chain and c in board.posts:
            shown.add(c)
            got = board.result(c, seq, full=False)
            parts.append(f'--- {c}, named above: {board.posts[c].get("title", "")}' + (f'\nResult: {got[0]}' if got else ''))
    return '\n\n'.join(parts), embedded


def hist_usd(board, family, card):
    """List-price cost of the instances that claimed the card (last cumulative `result` of their turn logs); an
    instance that claimed several cards counts for each with an equal share."""
    held = defaultdict(set)
    for c, insts in board.claims.items():
        for i in insts:
            held[i].add(c)
    total = 0.0
    for i in set(board.claims.get(card, [])):
        usd = 0.0
        for p in glob.glob(f'{family}/_runtime/claude/{i}/turn-*.jsonl'):
            with open(p, encoding='utf-8', errors='replace') as f:
                for line in f:
                    if '"total_cost_usd"' in line:
                        try:
                            usd = max(usd, json.loads(line).get('total_cost_usd') or 0)
                        except json.JSONDecodeError:
                            pass
        total += usd / len(held[i])
    return round(total, 3)


# ---------------------------------------------------------------- code: trunk, reference branches, checkouts
def skeleton(path, text):
    """The code of a file without comments, docstrings and the text of its strings: equal = a wording change."""
    if path.endswith('.py'):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return text
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)):
                n.value = ''
            b = getattr(n, 'body', None)
            if isinstance(b, list):
                n.body = [x for x in b if not (isinstance(x, ast.Expr) and isinstance(x.value, ast.Constant))]
        return ast.dump(tree)
    text = re.sub(r'/\*.*?\*/|<!--.*?-->', '', text, flags=re.S)
    text = re.sub(r'(?m)(^|\s)(//|#).*$', '', text) if not path.endswith(('.css', '.html')) else text
    return re.sub(r'\s+', '', re.sub(r"'(\\.|[^'\\\n])*'|\"(\\.|[^\"\\\n])*\"", "''", text))


def _writable(func, path, exc):
    try:
        os.chmod(path, 0o700)                                # git's object files are read-only
        func(path)
    except OSError:
        pass


class Ref:
    """ref.git: a bare repository of its own with the trunk and the reference branches, and checkouts made from it."""

    def __init__(self, scratch, source=None):
        self.scratch = scratch.replace('\\', '/')
        self.dir = f'{self.scratch}/ref.git'
        if not os.path.isdir(self.dir):
            sh(['git', 'init', '-q', '--bare', self.dir])
        if source:
            self.git('fetch', '-q', source, f'+{OLD_TRUNK}:refs/trunk/old', f'+{TRUNK}:refs/trunk/new')
        self.trunk = []                                      # [(sha, card or None)] oldest first
        for rng in (['refs/trunk/old'], [f'{CUTOVER}..refs/trunk/new']):
            for line in self.git('log', '--reverse', '--first-parent', '--format=%H %s', *rng).splitlines():
                h, _, s = line.partition(' ')
                m = re.match(r'(R\d+):', s)
                self.trunk.append((h, m.group(1) if m else None))
        self.pos = {h: n for n, (h, _) in enumerate(self.trunk)}
        self.cut = self.pos[self.git('rev-list', '--reverse', '--first-parent', f'{CUTOVER}..refs/trunk/new').split()[0]]
        self.commits, self._files = defaultdict(list), {}
        for h, c in self.trunk:
            if c and any(not f.startswith('knowledge/') for f in self.files(h)):
                self.commits[c].append(h)

    def git(self, *a, check=True, env=None, data=None):
        return sh(['git', '-C', self.dir, *a], check=check, env=env, data=data).stdout.strip('\n')

    def files(self, sha):
        if not self._files:
            cur = None
            for line in self.git('log', '--format=>%H', '--name-only', 'refs/trunk/old', 'refs/trunk/new').splitlines():
                if line.startswith('>'):
                    cur = self._files.setdefault(line[1:], [])
                elif line:
                    cur.append(line)
        return self._files[sha]

    def show(self, sha, path):
        p = sh(['git', '-C', self.dir, 'show', f'{sha}:{path}'], check=False)
        return p.stdout if p.returncode == 0 else ''

    def changed(self, old, new):
        return [x for x in self.git('diff', '--name-only', '--no-renames', old, new).splitlines() if x]

    def pick(self, base, shas, label, keep=True):
        """Cherry-picks `shas` on `base` without a checkout -> the new commit, or None (conflict / nothing changed)."""
        cur, tree0 = base, self.git('rev-parse', f'{base}^{{tree}}')
        for h in shas:
            p = sh(['git', '-C', self.dir, 'merge-tree', '--write-tree', f'--merge-base={h}^', cur, h], check=False)
            if p.returncode:
                return None
            tree = p.stdout.split()[0]
            if not keep and len(shas) == 1:                  # only asked whether it applies
                return tree if tree != tree0 else None
            when = self.git('log', '-1', '--format=%at +0000', h)
            env = dict(os.environ, **{f'GIT_{r}_{k}': v for r in ('AUTHOR', 'COMMITTER') for k, v in
                                      (('NAME', 'ref'), ('EMAIL', 'ref@test.invalid'), ('DATE', when))})
            cur = self.git('commit-tree', tree, '-p', cur, '-m', label, env=env)
        if self.git('rev-parse', f'{cur}^{{tree}}') == tree0:
            return None
        self.git('update-ref', f'refs/keep/{cur}', cur)
        return cur

    def checkout(self, sha):
        d = f'{self.scratch}/wt/{uuid.uuid4().hex[:8]}'
        sh(['git', 'clone', '-q', '-s', '--no-checkout', self.dir, d])
        sh(['git', '-C', d, 'remote', 'remove', 'origin'])
        sh(['git', '-C', d, 'checkout', '-q', '--detach', sha])
        return d

    def drop(self, d):
        """Removes a checkout this program made (only below its own wt/ folder). What a process a test left behind
        still holds open stays on disk: a leftover folder, never a reason to stop."""
        assert os.path.dirname(d) == f'{self.scratch}/wt'
        for p in (d, d + '.home'):
            for _ in range(5):
                shutil.rmtree(p, onexc=_writable)
                if not os.path.exists(p):
                    break
                time.sleep(1)


def generated(ref, sha):
    """-> (files, pytest node prefixes) of [tool.<the program>.regenerate] in `sha`."""
    try:
        t = tomllib.loads(ref.show(sha, 'pyproject.toml')).get('tool', {})
    except tomllib.TOMLDecodeError:
        return set(), []
    files, nodes = set(), []
    for tool in t.values():                  # the program's table, whatever its name was then
        for f, cmd in tool.get('regenerate', {}).items():
            files.add(f)
            nodes += [a for a in (cmd.get('cmd', []) if isinstance(cmd, dict) else cmd) if '::' in a]
    return files, nodes


# ---------------------------------------------------------------- running tests
def python_of(scratch):
    p = f'{scratch}/venv/Scripts/python.exe'
    return p if os.path.exists(p) else f'{scratch}/venv/bin/python'


def clean_env(scratch, home):
    """An environment from nothing: no AB_*, no PYTHONPATH of ours, no user HOME, no agent executable on PATH."""
    keep = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'SYSTEMDRIVE', 'NUMBER_OF_PROCESSORS', 'OS', 'PROGRAMDATA',
            'PROCESSOR_ARCHITECTURE', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'LANG')
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    for sub in ('tmp', 'AppData/Roaming', 'AppData/Local'):
        os.makedirs(f'{home}/{sub}', exist_ok=True)
    git, root = os.path.dirname(shutil.which('git') or ''), os.environ.get('SYSTEMROOT', '')
    top = os.path.dirname(git)
    while top and not os.path.isdir(f'{top}/usr/bin') and os.path.dirname(top) != top:
        top = os.path.dirname(top)
    path = [os.path.dirname(python_of(scratch)), git, f'{top}/cmd', f'{top}/bin',
            os.path.dirname(shutil.which('node') or '')]
    path += [f'{root}/System32', root, f'{root}/System32/Wbem', f'{root}/System32/WindowsPowerShell/v1.0'] \
        if os.name == 'nt' else ['/usr/bin', '/bin']
    who = {f'GIT_{r}_{k}': v for r in ('AUTHOR', 'COMMITTER')
           for k, v in (('NAME', 'ab-test'), ('EMAIL', 'ab@test.invalid'))}
    env.update(who, PATH=os.pathsep.join(dict.fromkeys(p for p in path if p)), HOME=home, USERPROFILE=home,
               APPDATA=f'{home}/AppData/Roaming', LOCALAPPDATA=f'{home}/AppData/Local', TEMP=f'{home}/tmp',
               TMP=f'{home}/tmp', TMPDIR=f'{home}/tmp', PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1',
               # the scratch folder lies in the plan's own repository: a test's temp folder must not be found in it
               GIT_CEILING_DIRECTORIES=home)
    return env


def run_tests(scratch, tree, args, workers=2, timeout=TIMEOUT):
    """Runs pytest in `tree` -> {'nodes': {nodeid: 'passed' | 'failed' | 'skipped'}, 'src': [paths], 'seconds'}."""
    env, log = clean_env(scratch, tree + '.home'), f'{tree}.home/nodes-{uuid.uuid4().hex[:6]}.jsonl'
    env.update(PYTHONPATH=os.pathsep.join([f'{tree}/src', HERE]), RB_NODELOG=log)
    cmd = [python_of(scratch), '-m', 'pytest', '-q', '-p', 'nodelog', '-p', 'no:cacheprovider', '-n', str(workers),
           '--dist', 'loadgroup', *args]
    flags = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=tree, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags)
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        if os.name == 'nt':                                  # the run's own tree of processes, by the pid started here
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(p.pid)], capture_output=True)
        p.kill()
        p.wait()
        return {'nodes': {}, 'src': [], 'seconds': timeout, 'timeout': True}
    nodes, src, finished = {}, set(), False
    rank = {'skipped': 1, 'passed': 0, 'failed': 2}
    for part in glob.glob(f'{log}.*'):
        with open(part, encoding='utf-8') as f:
            for r in map(json.loads, f):
                if 'node' in r:
                    n = r['node'].split('@')[0] if r['node'].endswith('@serial') else r['node']
                    if rank[r['outcome']] >= rank[nodes.get(n, 'passed')]:
                        nodes[n] = r['outcome']
                elif 'src' in r:
                    src.add(r['src'].replace('\\', '/'))
                elif 'finished' in r:
                    finished = True
    if not finished:                                         # killed or crashed: never read as "no test passed"
        return {'nodes': {}, 'src': [], 'seconds': round(time.time() - t0, 1), 'timeout': True}
    return {'nodes': nodes, 'src': sorted(src), 'seconds': round(time.time() - t0, 1)}


def judge(ref, old, new):
    """The hidden tests of a step -> {'reason': None | why it is out, test_files, fail_to_pass, pass_to_pass}."""
    gen, gen_nodes = generated(ref, new)
    test_files = [f for f in ref.changed(old, new) if f.startswith('tests/') and f not in gen and
                  sh(['git', '-C', ref.dir, 'cat-file', '-e', f'{new}:{f}'], check=False).returncode == 0]
    modules = [f for f in test_files if re.search(r'(^|/)test_[^/]*\.py$', f)]
    if not modules:
        return {'reason': 'no_tests'}
    key = hashlib.sha256(json.dumps([old, new, test_files]).encode()).hexdigest()[:20]
    cache = f'{ref.scratch}/cache/{key}.json'
    if os.path.exists(cache):
        with open(cache, encoding='utf-8') as f:
            return json.load(f)

    def one(side):
        d = ref.checkout(old if side < 2 else new)
        try:
            if side < 2:
                sh(['git', '-C', d, 'checkout', '-q', new, '--', *test_files])
            r = run_tests(ref.scratch, d, modules)
            r['own_src'] = all(p.lower().startswith(d.lower() + '/') for p in r['src'])
            return r
        finally:
            ref.drop(d)
    def ok(r, n):
        return r['nodes'].get(n) == 'passed'

    def bad(r, n):
        return r['nodes'].get(n) in (None, 'failed')

    def new_pass(a, b):
        return any(ok(b, n) and bad(a, n) for n in b['nodes'] if not any(n.startswith(g) for g in gen_nodes))
    with ThreadPoolExecutor(2) as ex:                        # sides 0, 1: old + the new tests; 2, 3: new
        a1, b1 = ex.map(one, (0, 2))
        again = new_pass(a1, b1) and not (a1.get('timeout') or b1.get('timeout'))
        a2, b2 = ex.map(one, (1, 3)) if again else (a1, b1)  # nothing to confirm: out after one run

    out = {'reason': None, 'test_files': test_files, 'fail_to_pass': [], 'pass_to_pass': [], 'unstable': 0}
    for n in sorted(b1['nodes'].keys() | b2['nodes'].keys()):
        if any(n.startswith(g) for g in gen_nodes):
            continue
        if ok(b1, n) and ok(b2, n):
            if bad(a1, n) and bad(a2, n):
                out['fail_to_pass'].append(n)
            elif ok(a1, n) and ok(a2, n):
                out['pass_to_pass'].append(n)
            else:
                out['unstable'] += 1
        elif ok(b1, n) != ok(b2, n):
            out['unstable'] += 1
    if any(r.get('timeout') for r in (a1, a2, b1, b2)):
        return dict(out, reason='timeout')                   # not kept: a loaded machine may be why
    if not all(r['own_src'] for r in (a1, a2, b1, b2)):
        out['reason'] = 'wrong_src'
    elif not out['fail_to_pass']:
        out['reason'] = 'no_f2p'
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, 'w', encoding='utf-8') as f:
        json.dump(out, f)
    return out


def suite(ref, sha, workers=8):
    """The whole suite on `sha`, twice -> {'cmd', 'seconds', 'base_fail'} (failed or erred in either run)."""
    cache = f'{ref.scratch}/cache/suite-{sha}.json'
    if os.path.exists(cache):
        with open(cache, encoding='utf-8') as f:
            return json.load(f)
    rs = []
    for _ in range(2):
        d = ref.checkout(sha)
        try:
            rs.append(run_tests(ref.scratch, d, ['tests'], workers=workers, timeout=2400))
        finally:
            ref.drop(d)
    out = {'cmd': ['-q', '-p', 'no:cacheprovider', '-n', str(workers), '--dist', 'loadgroup', 'tests'],
           'seconds': round(statistics.mean(r['seconds'] for r in rs), 1), 'tests': len(rs[0]['nodes']),
           'base_fail': sorted({n for r in rs for n, o in r['nodes'].items() if o == 'failed'})}
    if any(r.get('timeout') for r in rs):
        raise RuntimeError(f'the suite on {sha} was cut off')
    with open(cache, 'w', encoding='utf-8') as f:
        json.dump(out, f)
    return out


# ---------------------------------------------------------------- what the hidden tests need to be told
def tree_text(ref, sha, tests):
    """-> {path: text} of the text files of `sha`; tests=False leaves tests/ out."""
    d = ref.checkout(sha)
    out = {}
    try:
        for base, dirs, files in os.walk(d):
            dirs[:] = [x for x in dirs if x != '.git']
            for f in files:
                rel = os.path.relpath(os.path.join(base, f), d).replace('\\', '/')
                if (tests or not rel.startswith('tests/')) and not rel.endswith(('.png', '.ico', '.pdf', '.gif', '.svg')):
                    try:
                        with open(os.path.join(base, f), encoding='utf-8') as fh:
                            out[rel] = fh.read()
                    except (UnicodeDecodeError, OSError):
                        pass
    finally:
        ref.drop(d)
    return out


def added_lines(ref, old, new, path):
    out, n = set(), 0
    for line in ref.git('diff', '-U0', '--no-renames', old, new, '--', path).splitlines():
        m = re.match(r'@@ -\S+ \+(\d+)', line)
        if m:
            n = int(m.group(1))
        elif line.startswith('+') and not line.startswith('+++'):
            out.add(n)
            n += 1
    return out


def definition(name, code):
    """-> 'path: definition line' of a name in {path: text}, or None."""
    n = re.escape(name)
    pats = [rf'^[ \t]*(?:async )?def {n}\(.*?(?:\).*?:|$)', rf'^[ \t]*class {n}\b.*?:', rf'^[ \t]*(?:async )?function {n}\(.*?\)',
            rf'^[ \t]*(?:const|let|var) {n}\b.*$', rf'^[ \t]*(?:self\.)?{n}\b[^=\n]*=(?!=).*$',
            rf'^.*add_argument\([^\n]*[\'"]{n}[\'"].*$']
    for i, pat in enumerate(pats):
        for path, text in code.items():
            m = re.search(pat, text, re.M | (re.S if i == 0 else 0))
            if m:
                line = re.sub(r'\s+', ' ', m.group(0)).strip()
                return f'{path}: {line if i < 3 else line[:160]}'
    for path in code:                                         # a module
        if os.path.basename(path).rsplit('.', 1)[0] == name:
            return f'{path}: (new file)'
    for path, text in code.items():                           # a parameter, an attribute, a dict key
        m = re.search(rf'^[ \t]*(?:async )?def (\w+)\([^)]*\b{n}\b[^)]*\)', text, re.M)
        if m:
            return f'{path}: parameter `{name}` of {re.sub(chr(92) + "s+", " ", m.group(0)).strip()}'
        if re.search(rf'[\'"]{n}[\'"]|\.{n}\b', text):
            return f'{path}: a key or attribute `{name}`'
    return None


def interface(ref, old, new, verdict, known, start_code):
    """-> (list of lines, None) or ([], why it cannot be listed). `known` = the text given to every arm so far."""
    code = tree_text(ref, new, tests=False)
    all_code = '\n'.join(code.values()) + '\n' + '\n'.join(code)
    corpus = '\n'.join(start_code.values()) + '\n' + '\n'.join(start_code) + '\n' + known
    words, all_words = set(re.findall(r'\w+', corpus)), set(re.findall(r'\w+', all_code))
    names, strings = {}, {}
    wanted = defaultdict(set)
    for n in verdict['fail_to_pass']:
        f, *rest = n.split('::')
        wanted[f].add(tuple(re.sub(r'\[.*', '', x, flags=re.S) for x in rest))
    for f in verdict['test_files']:
        if not f.endswith('.py'):
            continue
        try:
            tree = ast.parse(ref.show(new, f))
        except SyntaxError:
            return [], f'{f} does not parse'
        lines, funcs = added_lines(ref, old, new, f), {}
        for c in tree.body:
            if isinstance(c, ast.ClassDef):
                funcs.update({(c.name, x.name): x for x in c.body if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))})
            elif isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                funcs[(c.name,)] = c
        inherited = {k[-1] for k in funcs}
        for w in wanted.get(f, ()):
            if w not in funcs and w[-1] not in inherited:
                return [], f'the source of {f}::{"::".join(w)} is not found'
        spans = [(x.lineno, x.end_lineno) for k, x in funcs.items() if k in wanted.get(f, ())]
        docs = {id(b[0].value) for x in ast.walk(tree) if isinstance(b := getattr(x, 'body', None), list) and b and
                isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant)}
        in_assert = set()
        for x in ast.walk(tree):
            if isinstance(x, ast.Assert) or (isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute) and
                                             x.func.attr.startswith('assert')):
                in_assert |= {id(y) for y in ast.walk(x)}
        for x in ast.walk(tree):
            at = getattr(x, 'lineno', None)
            if at is None or id(x) in docs or not (at in lines or any(a <= at <= b for a, b in spans)):
                continue
            got = {ast.Name: lambda: [x.id], ast.Attribute: lambda: [x.attr], ast.keyword: lambda: [x.arg or ''],
                   ast.ImportFrom: lambda: (x.module or '').split('.') + [a.name for a in x.names],
                   ast.Import: lambda: [p for a in x.names for p in a.name.split('.')]}.get(type(x), list)()
            for n in got:
                names.setdefault(n, True)
            if isinstance(x, ast.Constant) and isinstance(x.value, str) and x.value.strip():
                s = x.value.strip()
                if len(s) > 200 or '\n' in s:                 # a script or a fixture: its words, not the whole text
                    for n in re.findall(r'--[\w-]{3,}|\b[A-Za-z_]\w{3,}', s):
                        names.setdefault(n, False)
                else:
                    strings[s] = strings.get(s, False) or id(x) in in_assert
    out = []
    for n, strict in names.items():
        if n.startswith('--'):
            if n in corpus or n not in all_code:
                continue
        elif not n or n in words or n not in all_words:       # whole words: `_timing` is not in `server_timing`
            continue
        d = definition(n, code)
        if d is None:
            if strict:
                return [], f'no definition of {n} is found'
            continue
        out.append(f'name `{n}` - {d}')
    listed = {re.match(r'name `(.*?)`', x).group(1) for x in out}
    for s, compared in strings.items():
        if len(s) < 2 or not re.search(r'[^\W\d_]', s) or s in corpus or s in listed:
            continue
        if s in all_code:
            out.append(f'text in the code: {json.dumps(s, ensure_ascii=False)}')
        elif compared:
            out.append(f'text a test compares: {json.dumps(s, ensure_ascii=False)}')
    if len(out) > INTERFACE_MAX:
        return [], f'{len(out)} entries'
    return out, None


def interface_text(lines):
    return ('Names and exact texts the acceptance tests use that are not in the code yet:\n' +
            '\n'.join(f'- {x}' for x in lines)) if lines else ''


# ---------------------------------------------------------------- the rules
def slow_files(family):
    """-> {test file: seconds} of the merge queue's last timings."""
    try:
        with open(f'{family}/_runtime/test_durations.json', encoding='utf-8') as f:
            return {x[0]: x[1] for x in json.load(f)['files']}
    except (OSError, KeyError, json.JSONDecodeError):
        return {}


def cheap_reason(board, ref, card, seconds):
    """-> why a card is out before any test is run, or None."""
    post = board.posts.get(card)
    if not post:
        return 'no_card'
    if post.get('from') in ('reconcile', 'daemon', 'auto', 'merge', 'mergequeue') or \
            re.match(r'\s*(\[merge\]|knowledge:|recheck)', post.get('title') or '', re.I):
        return 'machine_card'
    if card in board.asked:
        return 'asked_user'
    words = own_words(post)
    if ATTACHMENT.search(words):
        return 'attachment'
    if USER_ENV.search(words):
        return 'user_env'
    files = {(h, f) for h in ref.commits[card] for f in ref.files(h)}
    if not any(re.search(r'^tests/(.*/)?test_[^/]*\.py$', f) for _, f in files):
        return 'no_tests'
    if sum(seconds.get(f, 0) for f in {f for _, f in files}) > SLOW:
        return 'slow_tests'
    if not any(f.endswith(CODE_EXT) and not f.startswith('tests/') and
               skeleton(f, ref.show(f'{h}^', f)) != skeleton(f, ref.show(h, f)) for h, f in sorted(files)):
        return 'text_only'
    return None


_own = {}


def _open(family, scratch):
    _own.update(board=Board(family), ref=Ref(scratch), seconds=slow_files(family))


def _cheap(card):
    return cheap_reason(_own['board'], _own['ref'], card, _own['seconds'])


def sources(ref, card):
    return {f for h in ref.commits[card] for f in ref.files(h) if f.endswith(CODE_EXT) and not f.startswith('tests/')}


def step(board, ref, family, card, old, chain, known, start_code):
    """One task on `old` -> (step dict, None) or (None, reason)."""
    new = ref.pick(old, ref.commits[card], card)
    if not new:
        return None, 'conflict'
    v = judge(ref, old, new)
    if v['reason']:
        return None, v['reason']
    text, embedded = task_text(board, card, chain)
    lines, why = interface(ref, old, new, v, known + '\n' + text, start_code)
    if why:
        return None, 'interface'
    return {'cards': [card], 'title': board.posts[card].get('title') or '', 'text': text, 'interface': interface_text(lines),
            'embedded': embedded, 'ref': new, 'answer': ref.commits[card], 'test_files': v['test_files'],
            'fail_to_pass': v['fail_to_pass'], 'pass_to_pass': v['pass_to_pass'], 'unstable': v['unstable'],
            'hist_usd': hist_usd(board, family, card)}, None


def chain_candidates(board, ref, family):
    """-> [(root, [cards with commits, trunk order])] in sha256(root) order."""
    with open(f'{family}/outputs/cost-evidence/threads.csv', encoding='utf-8') as f:
        roots = [r['root'] for r in csv.DictReader(f)
                 if r['family'] == 'brickyard' and 3 <= int(r['segments']) <= 6 and int(r['overlaps']) == 0]
    by_root = defaultdict(list)
    for c in ref.commits:
        if c in board.posts:
            by_root[board.root(c)].append(c)
    order = sorted(roots, key=lambda r: hashlib.sha256(r.encode()).hexdigest())
    return [(r, sorted(by_root[r], key=lambda c: ref.pos[ref.commits[c][0]])) for r in order]


def line_candidates(board, ref, used_roots):
    """-> ([(root, [cards])] in sha256(root) order, how many lines of 3 or more are out because they overlap)."""
    best, overlap = {}, set()
    for tip in ref.commits:
        line, c, seen = [], tip, set()
        while c and c not in seen:
            seen.add(c)
            if c in ref.commits and c in board.posts:
                line.insert(0, c)
            c = board.up.get(c)
        if len(line) < CHAIN_MIN or board.root(tip) in used_roots:
            continue
        if any(ref.pos[ref.commits[a][-1]] >= ref.pos[ref.commits[b][0]] for a, b in zip(line, line[1:])):
            overlap.add(board.root(tip))
            continue
        rank = (-len(line), hashlib.sha256(tip.encode()).hexdigest())
        if rank < best.get(board.root(tip), (rank[0] + 1,))[:2]:
            best[board.root(tip)] = (*rank, line)
    order = sorted(best, key=lambda r: hashlib.sha256(r.encode()).hexdigest())
    return [(r, best[r][2]) for r in order], len(overlap - set(best))


def grow_chain(board, ref, family, cards, cheap):
    """-> (start, steps) of the first run of CHAIN_MIN..CHAIN_MAX consecutive passing steps, or (None, reasons)."""
    reasons, i = [], 0
    while len(cards) - i >= CHAIN_MIN:
        bad = next((k for k in range(i, i + CHAIN_MIN) if cheap[cards[k]]), None)
        if bad is not None:                                   # no run of 3 can start here
            reasons.append(cheap[cards[bad]])
            i = bad + 1
            continue
        start = ref.git('rev-parse', f'{ref.commits[cards[i]][0]}^')
        start_code, steps, old, known, why = tree_text(ref, start, tests=True), [], start, '', None
        for c in cards[i:i + CHAIN_MAX]:
            s, why = (None, cheap[c]) if cheap[c] else \
                step(board, ref, family, c, old, [x['cards'][0] for x in steps], known, start_code)
            if why:
                break
            steps.append(s)
            old, known = s['ref'], known + '\n' + s['text'] + '\n' + s['interface']
        if len(steps) >= CHAIN_MIN:
            return start, steps
        reasons.append(why)
        i += len(steps) + 1
    return None, reasons or ['under_3_steps']


def log(*a):
    with _tl:
        print(time.strftime('%H:%M:%S'), *a, flush=True)


def independent(board, ref, family, cheap, used_roots, rejected, jobs):
    first, last = (lambda c: ref.pos[ref.commits[c][0]]), (lambda c: ref.pos[ref.commits[c][-1]])
    order = [c for c in sorted(ref.commits, key=first) if c in board.posts and not cheap[c]
             and board.root(c) not in used_roots]

    def clean(p, cards):
        return [c for c in cards if ref.pick(ref.trunk[p][0], ref.commits[c], c, keep=False)]

    def near(p):
        cards = clean(p, [c for c in order if first(c) > p and last(c) <= p + WINDOW])
        return p, cards, len({board.root(c) for c in cards})
    with ThreadPoolExecutor(12) as ex:
        ranked = sorted(ex.map(near, range(0, len(ref.trunk) - 1, GRID)), key=lambda x: (-x[2], x[0]))
    log('independent: best starts', [(ref.trunk[p][0][:8], n) for p, _, n in ranked[:5]])
    best = None
    for p, cards, _ in ranked[:START_TRIES]:
        s = ref.trunk[p][0]
        later = clean(p, [c for c in order if first(c) > p and last(c) > p + WINDOW])
        log('independent: start', s[:8], len(cards), 'near', len(later), 'later')
        start_code, why, taken, files, tiers = tree_text(ref, s, tests=True), Counter(), [], set(), [cards, later]
        n_all = len(cards) + len(later)
        with ThreadPoolExecutor(jobs) as ex:
            running = {}
            while True:
                while len(taken) + len(running) < TASKS and len(running) < jobs:
                    held = {board.root(x['cards'][0]) for x in taken} | {board.root(c) for c in running.values()}
                    left = next((t for t in ([c for c in tier if board.root(c) not in held] for tier in tiers) if t), None)
                    if not left:
                        break
                    c = min(left, key=lambda c: len(sources(ref, c) & files))        # min keeps trunk order on ties
                    tiers = [[x for x in tier if x != c] for tier in tiers]
                    running[ex.submit(step, board, ref, family, c, s, [], '', start_code)] = c
                if not running:
                    break
                for f in wait(running, return_when=FIRST_COMPLETED).done:
                    c, (st, r) = running.pop(f), f.result()
                    log('independent', c, r or 'ok')
                    if st:
                        files |= sources(ref, c)
                        taken.append(st)
                    else:
                        why[r] += 1
        seen, left = set(), sum(map(len, tiers))
        for st in taken:
            st['commits_after_start'] = last(st['cards'][0]) - p
            st['shared_files'] = sorted(sources(ref, st['cards'][0]) & seen)
            seen |= sources(ref, st['cards'][0])
        if best is None or len(taken) > len(best[1]):
            best = (s, taken, why, n_all - left, left)
        if len(taken) == TASKS:
            break
    s, taken, why, tried, spare = best
    for r, n in why.items():
        rejected[f'independent: {r}'] = n
    for n, st in enumerate(taken, 1):
        st['id'] = f'I{n}'
    return s, taken, {'tried': tried, 'not_tried': spare}


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(path + '.tmp', path)


def measure(ref, board, family, path):
    """Adds to the `knowledge` tasks of `path` what a run needs and tools/memory_bench does not give: `suite` of each
    start code, what the card once cost, and the reference repository. Written after each task: can be started again."""
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    data.update(ref_repo=ref.dir, python=python_of(ref.scratch))
    for t in data['knowledge']:
        ref.git('update-ref', f'refs/heads/{t["id"]}', t['ref'])
        t['hist_usd'] = hist_usd(board, family, t['id'])
        t['suite'] = suite(ref, t['start'])
        write(path, data)
        log('suite', t['id'], t['suite']['seconds'], len(t['suite']['base_fail']), 'cost then', t['hist_usd'])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('what', choices=['count', 'run', 'measure'])
    ap.add_argument('--tasks-file', help='measure: the task file to complete')
    ap.add_argument('--family', default=os.environ.get('AB_FAMILY_DIR'), help='the plan family folder')
    ap.add_argument('--repo', default=os.path.dirname(os.path.dirname(HERE)), help='the code repository (read only)')
    ap.add_argument('--rules-commit', default='')
    ap.add_argument('--jobs', type=int, default=2, help='tasks tested at the same time (4 pytest runs each)')
    a = ap.parse_args()
    family = a.family.replace('\\', '/')
    scratch = f'{family}/_scratch/rb'
    os.makedirs(f'{scratch}/wt', exist_ok=True)
    ref, board = Ref(scratch, a.repo), Board(family)
    if a.what == 'measure':
        return measure(ref, board, family, a.tasks_file)
    with ProcessPoolExecutor(8, initializer=_open, initargs=(family, scratch)) as ex:      # parsing is CPU work
        cheap = dict(zip(ref.commits, ex.map(_cheap, list(ref.commits), chunksize=8)))
    log('cards with commits', len(cheap), dict(Counter(v or 'ok' for v in cheap.values())))
    cands = chain_candidates(board, ref, family)
    log('chain candidates', len(cands), 'by steps', dict(sorted(Counter(len(c) for _, c in cands).items())))
    if a.what == 'count':
        lines, overlap = line_candidates(board, ref, set())
        log('line candidates', len(lines), 'by steps', dict(sorted(Counter(len(c) for _, c in lines).items())),
            'overlapping', overlap)
        return
    rejected = Counter()

    def grow_all(cands, kind, letter):
        def grow(rc):
            got = grow_chain(board, ref, family, rc[1], cheap)
            log(kind, rc[0], len(rc[1]), 'steps:', f'ok {len(got[1])}' if got[0] else got[1])
            return rc[0], got
        out, grown = [], []
        while cands and sum(g[1][0] is not None for g in grown) < CHAINS:
            batch, cands = cands[:a.jobs], cands[a.jobs:]
            with ThreadPoolExecutor(a.jobs) as ex:
                grown += ex.map(grow, batch)
        if cands:
            rejected[f'{kind}: not tried'] = len(cands)
        for root, (start, res) in grown:
            if start is None:
                rejected[f'{kind}: {res[-1]}'] += 1
            elif len(out) >= CHAINS:
                rejected[f'{kind}: not tried'] += 1
            else:
                n = f'{letter}{len(out) + 1}'
                out.append({'id': n, 'root': root, 'start': start, 'env': {},
                            'steps': [{'id': f'{n}.{k}', **s} for k, s in enumerate(res, 1)]})
        return out
    chains = grow_all(cands, 'chain', 'C')
    cands, overlap = line_candidates(board, ref, {c['root'] for c in chains})
    rejected['line: overlapping'] = overlap
    lines = grow_all(cands, 'line', 'L')
    s, tasks, more = independent(board, ref, family, cheap, {c['root'] for c in chains + lines}, rejected, a.jobs)
    for c in chains + lines:
        ref.git('update-ref', f'refs/heads/{c["id"]}', c['steps'][-1]['ref'])
    for t in tasks:
        ref.git('update-ref', f'refs/heads/{t["id"]}', t['ref'])
    for x in chains + lines:
        x['suite'] = suite(ref, x['start'])
        log('suite', x['id'], x['suite']['seconds'], len(x['suite']['base_fail']))
    out = {'rules_commit': a.rules_commit, 'ref_repo': ref.dir, 'python': python_of(scratch), 'chains': chains,
           'lines': lines,
           'independent': {'start': s, 'env': {}, 'suite': suite(ref, s), 'tasks': tasks, **more},
           'rejected': dict(sorted(rejected.items())),
           'cards_with_commits': dict(Counter(v or 'ok' for v in cheap.values()))}
    write(f'{family}/outputs/replay-bench/tasks.json', out)
    log('written', len(chains), 'chains', len(lines), 'lines', len(tasks), 'tasks', out['rejected'])


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    main()
