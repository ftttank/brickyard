"""Merge queue: the daemon lands instance branches, not the instances (board R373, R345 step 5).

An instance commits in its own worktree (R261) and runs `ab done` / `ab wait`; it no longer merges, and it no
longer runs the full suite (R532: only the merge queue does). Each tick, when no merge is running, the daemon
takes every branch that is ready (of one repo and base) and lands them as one train in a background thread
(the full suite takes minutes; a tick must not wait for it); merge_train():

  1. the worktree has no uncommitted changes, and its branch has commits not in base;
  2. `git rebase <base>` in the first worktree, `git rebase <previous branch's new tip>` in each next one. A
     conflict: `rebase --abort`, then a request item to the workload naming the conflicting files and both
     sides (R1151: the commits since the fork point that touched them, on base and on the branch, with their
     items' titles and results), asking the taker to judge first: goals compatible -> keep what landed, redo
     its own intent on top; goals contradict -> ask the user, not pick (a conflict with a branch of the same
     train: tried again next round instead). R7221: conflicts only in files the repo regenerates
     (`[tool.brickyard.regenerate]` in pyproject.toml, e.g. the brief baseline) are made again from the merged
     code and the rebase goes on;
  3. R9754-3: first a quick stage there (quick(): the precheck's selection for the whole stack plus the tests
     each branch last failed); failing with named tests, the full suite is not run and step 3's failure path
     below goes on with those tests. R13200: on one content nothing that passed runs twice: the quick stage leaves
     out what passed on exactly the top's content (the precheck's record), and after it passes only the REST of
     the suite runs (tests/test_commit_privacy.py always: it judges commits, not content). R19224: the rest runs
     only when the stack must wait for it (full_before: half the test files or more, a core file, ...); else the
     stack lands on the quick stage and the daemon runs the full suite on base afterwards (after_suite), as it
     does not at all for a plan's branch, which is not live. Otherwise
     the full test suite ONCE, in the last worktree (worktree config `test`, default `python -m pytest -q`, plus
     `-n auto --dist loadgroup` when pytest-xdist is installed, R2221), at below-normal CPU priority. A failed
     test is not rerun (R11189: the tests hold no time limits, so a failure is a failure, not load). Failing:
     R8890 first those tests alone on base itself (a
     detached checkout, base_probe); failing there too, base or the environment is broken: no branch gets an
     item, each is `base_broken` and stays queued, core posts ONE item for base (none while one for the same tests
     is open) and tries the branches again once base moves or that item closes. Passing on base: the stack is bisected for the first branch that
     breaks it, running only the failed tests at each step (R2219: seconds, not a suite each); it gets a request
     item naming the failed tests, the rest (and branches that conflicted with it) are restacked without it at
     once and the full suite runs once more; passing, they all land. Branches not merged are reset to their
     own commits;
  4. `git merge --ff-only <tested sha>` in the main checkout (the sha the suite ran on, not whatever the branch
     points at by then). Refused (main checkout not on base, local changes in the way): a request item too.
     This step (and the join with the cloud) holds the repo's base lock (lock.base_lock), which the push thread
     takes too when it moves base; base moved on while the suite ran: `requeued` for the next round, no item
     (R9555). Knowledge is not in the code repository (R11095-1), so nothing else commits on base.

Ready = the instance is not in a turn, is not starting/rotating/stopping, and every item it still holds is
waiting (`ab wait`), i.e. its work is done or handed on. While its branch is being merged the daemon sends it
no turn (`rec['merging']`). After a failed attempt the branch is not tried again until its tip changes.
R769 (as GitHub merge queue, bors, GitLab merge trains do): the branch is fixed where it is, not redone in a
second worktree that would leave the first behind: the new instance that takes the item gets the failed
branch's worktree once its owner has ended (core.take_worktree), rebases it onto base, resolves, and the queue
lands it again. The queue's own rebases run with rerere (replaying a resolution recorded in the repo). Only when
its owner is still live does the repair get a worktree of its own, whose branch starts from the failed one
(core_starts.repair_next); the old branch goes once the repair landed. R16438: the [merge] card is tagged with the
card it repairs and shares its merge record (board_repair).

Whether a card, a branch or a lost train is merged has one rule (R11095-4, worktrees.content_in): merging it into
base would change nothing. It holds however the change got there; a Rewind of a rebased commit uses it too
(rewind.on_base). R12137: `restart:*` waits do not: they are judged by the commit the card's branch landed as
(its merge record's `landed`) and plain ancestry (loaded.card_loaded, headclock.plan_wait_commits), and listed
in `_runtime/wait_commits.json` for the console.
"""
import contextlib
import json
import os
import re
import sys
import threading
import time

from .. import wakeup
from ..lock import LockTimeout, base_lock
from ..membertext import carried_by, inline, posted_by
from ..prompttext import texts
from ..turnaudit import pytest_run
from . import worktrees
from .registry import runtime_dir

TEXT = texts(__file__)

FAILED_STATES = ('conflict', 'tests_failed', 'merge_failed')
OUTPUT_TAIL = 3000


XDIST_ARGS = ['-n', 'auto', '--dist', 'loadgroup']


def has_xdist():
    """pytest-xdist importable in the daemon's Python (the one that runs the suite)."""
    import importlib.util
    try:
        return importlib.util.find_spec('xdist') is not None
    except (ImportError, ValueError):
        return False


def default_test_cmd(xdist=None):
    """The full suite. With pytest-xdist installed it runs on all cores (R2221): `-n auto --dist loadgroup`;
    tests that must not run against each other share the xdist group 'serial' (tests/conftest.py), so one
    worker runs them in turn. Without xdist: the plain serial run. Still at below-normal priority (run_tests):
    the workers inherit it, so the suite takes idle CPU and the instances' turns stay responsive."""
    cmd = [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider']
    return cmd + XDIST_ARGS if (has_xdist() if xdist is None else xdist) else cmd


def serial_cmd(cmd):
    """`cmd` without xdist parallelism: reruns of a few failed tests run serially (a worker pool costs more
    than it saves there, and a test that failed only under load must be judged alone)."""
    if isinstance(cmd, list):
        out, skip = [], False
        for a in cmd:
            if skip:
                skip = False
            elif a in ('-n', '--numprocesses', '--dist'):
                skip = True
            elif not a.startswith(('-n=', '--numprocesses=', '--dist=')) and not (a.startswith('-n') and a[2:].isdigit()):
                out.append(a)
        return out
    import re
    s = str(cmd)      # a configured shell string: a later `-n 0` overrides an earlier -n
    return s + ' -n 0' if re.search(r'(^|\s)(-n|--numprocesses)(\s|=|\d|$)', s) else s


def test_cmd(info):
    c = (info or {}).get('test')
    if not c:
        return default_test_cmd()
    return c if isinstance(c, list) else str(c)


TEST_TIMEOUT = 7200     # R11189: only against a hung suite (650-1700 s under full load), never to judge speed
TEST_LIMIT = 600        # R15025: one test's backstop (brickyard.testlimit): far above any normal test, names a hung one
LIMIT_PLUGIN = 'brickyard.testlimit'


def with_limit(cmd, cwd):
    """R15025: a pytest command plus `-p brickyard.testlimit` (one test over the limit is stopped and named), else
    `cmd` unchanged. Left out when `cwd`'s own src/brickyard lacks the plugin: that checkout comes first on
    PYTHONPATH and shadows the daemon's brickyard, so pytest could not load it. A checkout without its own
    brickyard (another repo) loads the daemon's (run_tests puts it on PYTHONPATH)."""
    s = str(cmd)
    if 'pytest' not in s or LIMIT_PLUGIN in s:
        return cmd
    own = os.path.join(cwd, 'src', 'brickyard')
    if os.path.isdir(own) and not os.path.isfile(os.path.join(own, 'testlimit.py')):
        return cmd
    return list(cmd) + ['-p', LIMIT_PLUGIN] if isinstance(cmd, list) else s + ' -p ' + LIMIT_PLUGIN


def _own_src():
    """The folder holding the brickyard package this daemon runs (src/ of its checkout)."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


_LIMIT_RE = re.compile(r'^\[test limit\] (\S+) ran over ', re.M)


def limit_names(out):
    """R15025: the node ids brickyard.testlimit stopped (its `[test limit] <id> ran over` lines), in order."""
    return list(dict.fromkeys(x.replace('\\', '/') for x in _LIMIT_RE.findall(out or '')))


class test_turn:
    """R15512: one pytest run on the machine at a time. The merge train's suite and each instance's precheck both
    use every core (-n auto); side by side they took each other's CPU (one test from ~31 s to 50-70 s, R15456), so
    a run waits for the one before, with no deadline, and then has the cores to itself. An OS file lock
    (lock.FileLock: released when the holder dies, nothing stale to clean). Not taken for a command that is not
    pytest (the regenerate commands), nor inside a run that holds it already (TEST_LOCK_ENV, passed to the run's
    children: a test that runs the suite or `ab done` would wait for its own run) or inside any pytest run
    (PYTEST_CURRENT_TEST: a test of run_tests). `waited`: seconds spent waiting, None when it did not wait."""

    def __init__(self, cmd, env, cwd=''):
        from ..lock import TEST_LOCK_ENV, test_lock_path
        self.path = None
        self.cwd = cwd
        self.held = None
        self.waited = None
        if 'pytest' in str(cmd) and not env.get(TEST_LOCK_ENV) and not os.environ.get('PYTEST_CURRENT_TEST'):
            self.path = test_lock_path()
            env[TEST_LOCK_ENV] = '1'

    def __enter__(self):
        from ..lock import FileLock
        if self.path is None:
            return self
        train = getattr(_TRAIN, 'turn', None)
        if train is not None:               # R18874: a train's stage: the train takes the turn once and keeps it
            if train.held is None:
                intent = self.path + TRAIN_SUFFIX
                t0 = time.monotonic()
                try:
                    train.intent = FileLock(intent, timeout=0).__enter__()
                except LockTimeout:         # another family's train goes first
                    print(TEXT('queue.waits', who=_read_who(intent)), file=sys.stderr, flush=True)
                    train.intent = FileLock(intent, timeout=float('inf')).__enter__()
                    self.waited = time.monotonic() - t0
                _write_who(intent, self.cwd)
                train.held = self._take(FileLock)
                if self.waited is not None:
                    self.waited = time.monotonic() - t0
            return self
        self.held = self._take(FileLock, yield_to=self.path + TRAIN_SUFFIX)
        return self

    def _take(self, FileLock, yield_to=None):
        """-> the turn itself (a held FileLock). `yield_to` (a run that is not a train's, R18874): while a train
        wants the turn (holds that intent file) this run lets it go first, also when this one came earlier."""
        said, t0 = False, time.monotonic()
        while True:
            if yield_to and not _free(FileLock, yield_to):
                if not said:
                    print(TEXT('queue.waits', who=_read_who(yield_to)), file=sys.stderr, flush=True)
                    said = True
                with FileLock(yield_to, timeout=float('inf')):      # until that train is done
                    pass
            try:
                held = FileLock(self.path, timeout=0).__enter__()
                break
            except LockTimeout:
                if not said:
                    print(TEXT('queue.waits', who=_read_who(self.path)), file=sys.stderr, flush=True)
                    said = True
                if not yield_to:
                    held = FileLock(self.path, timeout=float('inf')).__enter__()
                    break
                time.sleep(YIELD_POLL)      # polled, so a train that comes meanwhile is seen before the next try
        if said:
            self.waited = time.monotonic() - t0
        _write_who(self.path, self.cwd)
        return held

    def __exit__(self, *exc):
        if self.held is not None:
            self.held.__exit__(*exc)
            self.held = None


TRAIN_SUFFIX = '.train'     # R18874: beside the test lock: held by the train that wants the turn or has it
YIELD_POLL = 0.5
_TRAIN = threading.local()


class train_turn:
    """R18874: the merge train goes before the instances' prechecks, and keeps the turn for the whole train. Inside
    it (merge_train, join_train) the train's first pytest run takes the intent file (TRAIN_SUFFIX: one train of
    any family at a time), then the test lock; the next stages (quick, rest of the suite, base probe, bisection,
    the next stack) find it held and do not queue again; both are let go when the train ends. A run that is not a
    train's waits while the intent file is held, also when it came first, so a precheck that starts while the
    train runs or waits does not get in between (R18862: 69 of 76 waits of the train were behind prechecks)."""

    def __enter__(self):
        self.held = self.intent = None
        self.outer = getattr(_TRAIN, 'turn', None) is None
        if self.outer:
            _TRAIN.turn = self
        return self

    def __exit__(self, *exc):
        if not self.outer:
            return
        _TRAIN.turn = None
        for lk in (self.held, self.intent):
            if lk is not None:
                lk.__exit__(*exc)
        self.held = self.intent = None


def _free(FileLock, path):
    """No train holds the intent file `path` now (taken and let go at once)."""
    try:
        with FileLock(path, timeout=0):
            return True
    except LockTimeout:
        return False


def _write_who(path, cwd):
    """Who holds the turn (pid, folder, since), beside the lock file: what a waiting run says it waits for."""
    try:
        with open(path + '.who', 'w', encoding='utf-8') as fh:
            fh.write(f'pid {os.getpid()}, {cwd or os.getcwd()}, since {time.strftime("%H:%M:%S")}')
    except OSError:
        pass


def _read_who(path):
    try:
        with open(path + '.who', encoding='utf-8') as fh:
            return fh.read(300).strip()
    except OSError:
        return ''


def _waited_line(waited):
    return TEXT('queue.waited', s=f'{waited:.0f}') if waited else ''


def run_tests(cmd, cwd, timeout=TEST_TIMEOUT, env=None, limit=TEST_LIMIT):
    """-> (returncode, output). The suite runs with the daemon's environment minus AB_* (it must not act on
    the board or repos the daemon runs with) and with the worktree's own src first on PYTHONPATH. `env`: added
    on top (R12974: guard_env, the privacy scan's plan folder and base for tests/test_push_guard_commits.py).
    R15025: a pytest command runs each test under `limit` seconds (with_limit); `timeout` stays the whole run's.
    R15512: a pytest command first waits for the machine's turn (test_turn); the wait is not part of `timeout`."""
    import subprocess
    from ..winproc import quiet_kw
    env = dict({k: v for k, v in os.environ.items() if not k.startswith('AB_')}, **(env or {}))
    src = os.path.join(cwd, 'src')
    env['PYTHONPATH'] = src if os.path.isdir(src) else ''
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    if limit and with_limit(cmd, cwd) is not cmd:
        cmd = with_limit(cmd, cwd)
        env['BRICKYARD_TEST_LIMIT'] = str(limit)
        if not os.path.isdir(os.path.join(src, 'brickyard')):    # another repo: the plugin from the daemon's own
            env['PYTHONPATH'] = os.pathsep.join(p for p in (env['PYTHONPATH'], _own_src()) if p)
    turn = test_turn(cmd, env, cwd)
    waited = None
    try:
        with turn:
            waited = turn.waited
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=timeout, stdin=subprocess.DEVNULL, env=env, shell=isinstance(cmd, str),
                               **quiet_kw(low_priority=True))
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or '') if isinstance(e.stdout, str) else ''
        return 124, out + TEXT('run.timeout', timeout=timeout) + _waited_line(waited)
    except OSError as e:
        return 127, TEXT('run.not-started', cmd=f'{cmd!r}', error=e)
    out = (p.stdout or '') + (p.stderr or '') + _waited_line(waited)
    if p.returncode != 0 and 'No module named pytest' in out:
        # R8802: not the branch's fault -- the interpreter running the suite (the daemon's, the [release] run
        # copy's venv when one is configured) lacks the test extras
        out += TEXT('run.no-pytest', python=sys.executable)
    return p.returncode, out


def _sha(run, cwd, ref):
    rc, out = run(['-C', cwd, 'rev-parse', '--verify', '-q', ref + '^{commit}'])
    return out.strip() if rc == 0 and out.strip() else None


def _commits(run, cwd, rng):
    rc, out = run(['-C', cwd, 'rev-list', '--reverse', rng])
    return out.split() if rc == 0 else []


def precheck(info, run=worktrees.git):
    """Cheap, in the tick. -> (state, tip): 'gone' | 'dirty' | 'nothing' (no commits beyond base) | 'ready'."""
    path, repo = info['path'], info['repo']
    if not os.path.isdir(path):
        return 'gone', None
    rc, out = run(['-C', path, 'status', '--porcelain'])
    if rc != 0 or out.strip():
        return 'dirty', None
    tip = _sha(run, repo, info['branch'])
    if not tip:
        return 'gone', None
    rc, out = run(['-C', repo, 'rev-list', '--count', f'{info["base"]}..{tip}'])
    if rc != 0 or not out.strip().isdigit() or int(out.strip()) == 0:
        return 'nothing', tip
    if worktrees.in_base(info, run):     # its changes landed another way (redone in another worktree)
        return 'nothing', tip
    return 'ready', tip


def rerun_cmd(cmd, names):
    """The suite's command limited to `names` (pytest node ids): what `pytest --lf` would run, without needing
    pytest's cache (the default command turns the cache off so the worktree stays clean). Serial (R2221)."""
    return with_targets(serial_cmd(cmd), names)


def with_targets(cmd, names):
    """`cmd` limited to the pytest targets `names` (test files or node ids), parallelism as in `cmd`."""
    if isinstance(cmd, list):
        return list(cmd) + list(names)
    if os.name == 'nt':                 # a str command runs under cmd.exe: double quotes
        import subprocess
        return str(cmd) + ' ' + subprocess.list2cmdline(list(names))
    import shlex
    return str(cmd) + ' ' + ' '.join(shlex.quote(n) for n in names)


DURATIONS_FILE = 'test_durations.json'
_DUR = re.compile(r'^\s*(\d+(?:\.\d+)?)s\s+(?:call|setup|teardown)\s+(\S+)\s*$', re.M)


def with_durations(cmd):
    """R11500: a pytest command plus `--durations=0` (pytest's own per-test timing report), else `cmd` unchanged."""
    s = str(cmd)
    if 'pytest' not in s or '--durations' in s:
        return cmd
    return list(cmd) + ['--durations=0'] if isinstance(cmd, list) else s + ' --durations=0'


def durations(out, top=30):
    """R11500: pytest's `--durations` lines in `out` -> {'files': [[test file, seconds, tests timed]...] slowest
    first, 'tests': the `top` slowest [node id, seconds]}, or None when there are none."""
    files, tests = {}, {}
    for secs, node in _DUR.findall(out or ''):
        tests[node] = tests.get(node, 0.0) + float(secs)
    if not tests:
        return None
    for node, s in tests.items():
        f = node.split('::', 1)[0]
        tot, n = files.get(f, (0.0, 0))
        files[f] = (tot + s, n + 1)
    return {'files': [[f, round(t, 2), n] for f, (t, n) in sorted(files.items(), key=lambda kv: -kv[1][0])],
            'tests': [[k, round(v, 2)] for k, v in sorted(tests.items(), key=lambda kv: -kv[1])[:top]]}


def save_durations(d, path):
    """R11500: the last passing full suite's timings into `_runtime/test_durations.json` beside the running train's
    record (Reflect reads it to find the slowest test files). No train in this thread or no timings: nothing."""
    rec = getattr(_STAGE, 'rec', None)
    if not d or rec is None:
        return
    p = os.path.join(os.path.dirname(rec['path']), DURATIONS_FILE)
    try:
        with open(p + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump(dict(d, t=time.strftime('%Y-%m-%dT%H:%M:%S'), worktree=path), fh, indent=0)
        os.replace(p + '.tmp', p)
    except OSError:
        pass


FAILURE_MAX = 8000      # R13183-1: the most of a failing run's failure section a card carries
_HEADER = re.compile(r'^=+ (.*?) =+$')
_DROP = ('slowest', 'durations', 'warnings summary')     # sections that are no failure detail (the timing table)
_KEEP = ('FAILURES', 'ERRORS', 'short test summary info')


def failure_text(out, limit=FAILURE_MAX):
    """R13183-1: what a card shows of a failing run: pytest's FAILURES / ERRORS sections (test name, assertion,
    traceback) and its short summary, without the `--durations` timing table that follows them (it pushed them out
    of the old last-3000-characters tail). Over `limit`: its start and its end. No such section (no pytest, a
    timeout): the output's tail, timing table removed."""
    secs, cur = [], ['', []]
    for line in (out or '').splitlines():
        m = _HEADER.match(line.strip())
        if m:
            secs.append(cur)
            cur = [m.group(1), [line]]
        else:
            cur[1].append(line)
    secs.append(cur)
    keep = [s for s in secs if any(k in s[0] for k in _KEEP)]
    if keep:
        text = '\n'.join(x for s in keep for x in s[1])
        tail = [x for x in secs[-1][1] if x.strip()][-1:]    # pytest -q's own last line: "1 failed, 9 passed in …"
        if tail and tail[0] not in text:
            text += '\n' + tail[0]
    else:
        text = '\n'.join(x for s in secs if not any(d in s[0] for d in _DROP) for x in s[1])[-OUTPUT_TAIL:]
    text = text.strip()
    if len(text) > limit:
        head = int(limit * 0.7)
        text = text[:head] + TEXT('output.cut') + text[-(limit - head):]
    return text


OUTPUT_DIR = 'merge_test_output'
OUTPUT_KEEP_DAYS = 14


def save_output(out, branch, part):
    """R13183-1: the whole output of a failing run (timing table included) in `_runtime/merge_test_output/`
    beside the running train's record, one file per branch and part, files older than OUTPUT_KEEP_DAYS removed.
    -> the path, or None (no train in this thread, or not writable)."""
    rec = getattr(_STAGE, 'rec', None)
    if rec is None or not out:
        return None
    d = os.path.join(os.path.dirname(rec['path']), OUTPUT_DIR)
    p = os.path.join(d, re.sub(r'[^\w.-]+', '_', f'{branch}-{part}') + '.txt')
    try:
        os.makedirs(d, exist_ok=True)
        old = time.time() - OUTPUT_KEEP_DAYS * 86400
        for f in os.listdir(d):
            try:
                if os.path.getmtime(os.path.join(d, f)) < old:
                    os.remove(os.path.join(d, f))
            except OSError:
                pass
        with open(p, 'w', encoding='utf-8') as fh:
            fh.write(out)
    except OSError:
        return None
    return p


def _counts(pr):
    return {k: pr.get(k) for k in ('passed', 'failed', 'errors', 'skipped')} if pr else None


def _failed(out, trc, tout, pr, info, part):
    """A failing run's dict: the failure section for the card, the whole output kept in a file (R13183-1)."""
    names = list(dict.fromkeys((pr.get('failed_names') or []) + limit_names(tout)))     # R15025: a stopped test
    return dict(out, ok=False, returncode=trc, failed_names=names, output=failure_text(tout),
                output_file=save_output(tout, (info or {}).get('branch') or 'branch', part), part=part)


def add_counts(a, b):
    """R13200: the test counts of the quick stage and the rest of the suite together."""
    if not a or not b:
        return a or b
    return {k: (a.get(k) or 0) + (b.get(k) or 0) for k in set(a) | set(b)}


def suite(info, path, tests, timeout, targets=None, prior=''):
    """One full-suite run in `path`, failures not rerun (R11189). -> dict with ok, `part` ('full', or 'rest'),
    and tests / failed_names (the failed tests' node ids; [] when none could be read: collection error, timeout) /
    returncode / output (the failure section, failure_text) / output_file (the whole output, save_output).
    R11500: a pytest suite runs with `--durations=0`; a passing run's timings go to save_durations() (with
    `prior`: the quick stage's timing lines). R13200: `targets` (test files): only those, the rest of the suite
    after a passing quick stage; [] = nothing left to run, passed without a run."""
    if targets is not None and not targets:
        return {'ok': True, 'tests': None, 'part': 'rest', 'ran': False}
    cmd = test_cmd(info)
    part = 'full' if targets is None else 'rest'
    run = with_durations(cmd)
    trc, tout = tests(run if targets is None else with_targets(run, targets), path, timeout)
    pr = pytest_run(str(cmd), tout) or {}
    out = {'tests': _counts(pr), 'part': part}
    if not (trc != 0 or pr.get('failed') or pr.get('errors')):
        save_durations(durations(tout + '\n' + (prior or '')), path)
        return dict(out, ok=True)
    return _failed(out, trc, tout, pr, info, part)


QUICK_SHARE = 0.5   # R9754-3: a selection of at least this share of the test files is no quicker than the suite


def quick_targets(infos, stack):
    """R9754-3 -> the pytest targets of the quick stage for the stack (top last), or [] when there is none worth
    running: what `ab precheck` picks on the top worktree against base (GUARDS, the test files for every file the
    stack changes) plus the files of the tests each branch of the stack last failed in the queue
    (precheck.merge_failed). [] too when that is half the test files or more (a change to board.py / core.py
    picks 50 of 91): then the full suite alone is as quick."""
    return _quick_plan(infos, stack)[0]


def _quick_plan(infos, stack):
    """-> (quick_targets, every test file of the top worktree); ([], []) when the plan cannot be made."""
    sel = selection(infos, stack)
    if sel is None:
        return [], []
    if not sel['files'] and not sel['guards'] or sel['big']:
        return [], sel['test_files']
    return list(sel['guards']) + sel['files'], sel['test_files']


def selection(infos, stack):
    """R19224 -> precheck.plan of the whole stack (its top worktree against base) plus `files`: the test files picked
    with those each branch last failed, `last`: the latter, `big`: they are QUICK_SHARE of all or more. None when it
    cannot be made."""
    from .. import precheck as pc
    top = infos[stack[-1]]
    try:
        pl = pc.plan(top['path'], top['base'])
    except OSError:
        return None
    if pl is None:
        return None
    every, last = set(pl['test_files']), set()
    for j in stack[:-1]:
        last |= {n.split('::', 1)[0] for n in pc.merge_failed(infos[j]['path'])} & every
    files = set(pl['tests']) | last
    return dict(pl, files_changed=pl['files'], files=sorted(files), last=sorted(last),
                big=len(files) >= QUICK_SHARE * max(len(every), 1))


PROGRAM_EXT = ('.py', '.js', '.ts', '.css', '.html')
TEXT_EXT = ('.md', '.txt')


def merge_config(path):
    """R19224: `[tool.brickyard.merge]` of `path`/pyproject.toml, None when the repo declares none: `core`, the files
    whose break would keep the daemon from sending out a repair card, and `light`, the settings files that are data."""
    m = _own_config(path).get('merge')
    return m if isinstance(m, dict) else None


def full_before(info, sel):
    """R19224 (the user's choice in R19220): why the stack whose top is `info` waits for the full suite before it lands,
    or None: it lands on its quick stage. None for a plan's branch: not live, the plan waits once when it goes into
    base. Else None only in a repo that declares its core files (merge_config), when the picked tests (`sel`,
    selection()) are under QUICK_SHARE and nothing in it is core, deleted, without tests or of an unknown kind."""
    import fnmatch
    from .. import plans
    if sel is None:
        return 'no selection'
    if plans.plan_id(info['base']):
        return None
    cfg = merge_config(info['path'])
    if cfg is None or 'pytest' not in str(test_cmd(info)):
        return 'repo'

    def among(f, key):
        return any(fnmatch.fnmatchcase(f, p) for p in cfg.get(key) or [])
    if sel['gone']:
        return 'deleted ' + sel['gone'][0]
    for f in sel['files_changed']:
        if among(f, 'core'):
            return 'core ' + f
        if f == 'tests/conftest.py' or not (f.startswith('tests/') or f.endswith(PROGRAM_EXT + TEXT_EXT)
                                           or among(f, 'light')):
            return 'settings ' + f
        if f in sel['untested'] and not f.endswith(TEXT_EXT):
            return 'no test for ' + f
    if not sel['files']:
        return 'no tests picked'
    return f'{len(sel["files"])} of {len(sel["test_files"])} test files' if sel['big'] else None


# R13200: tests whose result depends on the commits (messages, authors), not on the content the fingerprint is
# taken of: never skipped because they passed on the same content
NEVER_SKIP = ('tests/test_commit_privacy.py',)


def _is_test_file(t):
    return t.split('::', 1)[0].rsplit('/', 1)[-1].startswith('test_')


def quick(infos, stack, tests, timeout, sel=None, only=False):
    """R9754-3: before the full suite, the selected tests (quick_targets) on the top of the stack, in parallel like
    the suite. -> None when skipped (no selection, or a test command that is not pytest: then the whole suite
    runs), else a dict like suite()'s with quick=True, `targets`, `ran` (what it ran) and `rest`: the test files
    the suite still has to run after it. Failures are not rerun (R11189). A failure with its tests named stands
    for the full suite's failure: the train goes on with it (base probe, bisection) without running the full
    suite; one without names (collection error, timeout) is not judged here, the whole suite runs.
    R13200 (user's choice in R13200): on one and the same content nothing that passed runs again. What passed on
    exactly this content of the top worktree (precheck.passed_on_this_state: the instance's precheck and own runs,
    a single-card train on an unmoved base) is left out of this stage and of the rest; the rest is every test file
    but those and this stage's. NEVER_SKIP always runs.
    R19224: `sel` = selection(), when made already. `only`: the stack lands on this stage, no suite follows: NEVER_SKIP
    runs in it, and a selection of half the suite is narrowed (precheck.narrow_targets) instead of left to the suite."""
    from .. import precheck as pc
    info = infos[stack[-1]]
    cmd = test_cmd(info)
    if 'pytest' not in str(cmd):
        return None
    sel = sel or selection(infos, stack)
    if not sel or not sel['test_files']:
        return None
    every, targets = sel['test_files'], [] if sel['big'] else list(sel['guards']) + sel['files']
    if only:
        targets = targets or pc.narrow_targets(sel, sel['last'])
        targets += [f for f in NEVER_SKIP if f in every and f not in targets]
    try:
        files, nodes = pc.passed_on_this_state(info['path'])
    except OSError:
        files, nodes = set(), set()
    files -= set(NEVER_SKIP)
    if not targets:
        # R15465-2: no quick stage (the selection is half the suite or more); the instance's precheck then ran every
        # test file on this content, so the suite runs only what did not pass on it (NEVER_SKIP always)
        if not files & set(every):
            return None
        rest = sorted(f for f in every if f not in files or f in NEVER_SKIP)
        return {'quick': True, 'targets': [], 'ran': [], 'rest': rest, 'skipped': len(every) - len(rest),
                'ok': True, 'tests': None}

    def done(t):
        return t in nodes or t.split('::', 1)[0] in files

    ran = [t for t in targets if not done(t)]
    sel = {t for t in targets if '::' not in t}
    rest = sorted(f for f in every if f not in sel and (f not in files or f in NEVER_SKIP))
    out = {'quick': True, 'targets': targets, 'ran': ran, 'rest': rest, 'skipped': len(targets) - len(ran)}
    if not any(_is_test_file(t) for t in ran):
        return dict(out, ok=True, tests=None)
    rc, tout = tests(with_targets(with_durations(cmd), ran), info['path'], timeout)
    pr = pytest_run(str(cmd), tout) or {}
    out.update(tests=_counts(pr), dur='\n'.join(m.group(0) for m in _DUR.finditer(tout)))
    if rc == 0 and pr and not pr.get('failed') and not pr.get('errors'):
        return dict(out, ok=True)
    return _failed(out, rc, tout, pr, info, 'quick')


def _ff(run, repo, base, tip):
    """ff-only `base` (checked out in `repo`) to `tip`. -> None, or why not. R16244: a plan's branch (plans.py)
    is checked out nowhere: it moves with `update-ref`, only from the sha it had and only forward."""
    from .. import plans
    if plans.plan_id(base):
        return _ff_ref(run, repo, base, tip)
    rc, head = run(['-C', repo, 'symbolic-ref', '--short', '-q', 'HEAD'])
    if rc != 0 or head.strip() != base:
        return f'the main checkout {repo} is on {head.strip() or "a detached HEAD"}, not {base}; nothing merged'
    rc, out = run(['-C', repo, 'merge', '--ff-only', '-q', tip], timeout=120)
    return None if rc == 0 else (out[-OUTPUT_TAIL:] or 'git merge --ff-only failed')


def _ff_ref(run, repo, base, tip):
    """R16244: fast-forward branch `base`, checked out in no worktree, to `tip`: `git update-ref` with the old sha
    (git refuses when the branch moved meanwhile), after `merge-base --is-ancestor` (forward only). -> None, or
    why not."""
    ref = f'refs/heads/{base}'
    old = _sha(run, repo, ref)
    if not old:
        return f'branch {base} is not in {repo}; nothing merged'
    rc, _ = run(['-C', repo, 'merge-base', '--is-ancestor', old, tip])
    if rc != 0:
        return f'{tip[:10]} does not build on {base} ({old[:10]}): not a fast-forward; nothing merged'
    rc, out = run(['-C', repo, 'update-ref', '-m', 'merge queue: fast-forward', ref, tip, old])
    return None if rc == 0 else (out[-OUTPUT_TAIL:] or f'git update-ref {ref} failed')


def probe(info, path, tests, names, timeout):
    """R2219: only the tests `names` (node ids) in `path`, serially, once: seconds, not a full suite.
    -> dict like suite()'s; failed_names are those of `names` that failed (all of them when none could be read).
    R14830: a name that does not exist in `path` (pytest: `ERROR: not found`; base, or a stack prefix before the
    branch that added the test) cannot fail there: it is left out (`missing`) and the rest asked again, since
    pytest runs none of the names when one is not found. All missing: ok."""
    cmd, missing = test_cmd(info), []
    while True:
        ask = [n for n in names if n not in missing]
        if not ask:
            return {'ok': True, 'tests': None, 'returncode': 0, 'failed_names': [], 'missing': missing,
                    'output': ''}
        rc, out = tests(rerun_cmd(cmd, ask), path, timeout)
        pr = pytest_run(str(cmd), out) or {}
        ok = rc == 0 and bool(pr) and not pr.get('failed') and not pr.get('errors')
        gone = [] if ok else not_found(out, path, ask)
        if not gone:
            break
        missing += gone
    left = [] if ok else (list(dict.fromkeys(n for n in (pr.get('failed_names') or []) + limit_names(out)
                                             if n in ask)) or ask)
    return {'ok': ok, 'tests': _counts(pr), 'returncode': rc, 'failed_names': left, 'missing': missing,
            'output': '' if ok else failure_text(out)}


_NOT_FOUND_RE = re.compile(r'^ERROR: (?:file or directory )?not found: (.+?)\s*$', re.M)


def not_found(out, path, names):
    """R14830: those of `names` pytest reports as `ERROR: not found:` (absolute, or relative to `path`): tests
    that do not exist in that checkout (a branch added them). pytest then runs none of the names (exit 4).
    R14835: also `ERROR: file or directory not found: <file>`, a test file the branch adds: all names in it."""
    root = os.path.abspath(path).replace('\\', '/').rstrip('/').lower() + '/'
    seen = set()
    for m in _NOT_FOUND_RE.finditer(out or ''):
        s = m.group(1).replace('\\', '/')
        seen.add(s[len(root):] if s.lower().startswith(root) else s)
    def gone(n):
        n = n.replace('\\', '/')
        return n in seen or n.split('::', 1)[0] in seen
    return [n for n in names if gone(n)]


def base_path(repo):
    """R8890: the throw-away checkout of base the queue runs failed tests in, beside the repo."""
    r = os.path.abspath(repo).rstrip('/\\')
    return os.path.join(os.path.dirname(r), os.path.basename(r) + '-basecheck')


def base_probe(info, run, tests, names, timeout):
    """R8890: run the tests `names` (node ids; None: the full suite) on base itself, in a detached worktree made
    for it and removed after. A test that fails there is not any branch's fault (the base or the environment is
    broken). -> dict like probe()'s / suite()'s plus `base_sha`, or None when no checkout of base could be made."""
    path = base_path(info['repo'])
    with checkout(run, info['repo'], path, info['base']) as ok:
        if not ok:
            return None
        if not names:
            return dict(suite(info, path, tests, timeout), base_sha=_sha(run, path, 'HEAD'))
        return dict(probe(info, path, tests, names, timeout), base_sha=_sha(run, path, 'HEAD'))


@contextlib.contextmanager
def checkout(run, repo, path, ref):
    """A throw-away detached worktree of `ref` at `path`, removed after. -> whether git made it."""
    import shutil

    def clean():
        run(['-C', repo, 'worktree', 'remove', '--force', path])
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        run(['-C', repo, 'worktree', 'prune'])
    clean()         # one a dead run left behind
    rc, _ = run(['-C', repo, 'worktree', 'add', '--detach', '-q', path, ref], timeout=300)
    if rc != 0:
        yield False
        return
    try:
        yield True
    finally:
        clean()


# R19224: the full suite after landing. What landed on its quick stage alone (full_before) gets it here, on base, off
# the tick and off the train. In parts, each taking the machine's test turn by itself: a train or a precheck that comes
# meanwhile waits for one part at most (it goes before the next one), and a part that passed is recorded for this
# content (precheck.record_run), so a daemon restart goes on where it was.
AFTER_PARTS = 10
AFTER_GAP = 2.0         # s between two parts: over YIELD_POLL, so a waiting precheck gets the turn


def after_suite(info, run=worktrees.git, tests=run_tests, timeout=TEST_TIMEOUT):
    """Every test file on `info['sha']` (a commit of base) but those that passed on this content. -> {'status': 'ok' |
    'failed' | 'error', 'base_sha', 'ran': test files run, 'tests', 'secs'}; failed: also failed_names, returncode,
    output, output_file. Every part runs, so one card names all that fails."""
    from .. import precheck as pc
    t0, sha = time.monotonic(), info['sha']
    path = os.path.abspath(info['repo']).rstrip('/\\') + '-aftercheck'
    with checkout(run, info['repo'], path, sha) as ok:
        if not ok:
            return {'status': 'error', 'base_sha': sha, 'output': f'no checkout of {sha[:10]} at {path}'}
        every = [f for f in pc._test_files(path) if _is_test_file(f)]
        passed = pc.passed_on_this_state(path)[0] - set(NEVER_SKIP)
        left = sorted((f for f in every if f not in passed), key=lambda f: -os.path.getsize(os.path.join(path, f)))
        out = {'status': 'ok', 'base_sha': sha, 'ran': len(left), 'tests': None}
        cmd, names, texts_ = test_cmd(info), [], []
        for i, part in enumerate(p for p in (left[k::AFTER_PARTS] for k in range(AFTER_PARTS)) if p):
            if i:
                time.sleep(AFTER_GAP)
            rc, tout = tests(with_targets(cmd, part), path, timeout)
            pr = pytest_run(str(cmd), tout) or {}
            out['tests'] = add_counts(out['tests'], _counts(pr))
            if rc in (0, 5) and not pr.get('failed') and not pr.get('errors'):      # 5: no test in these files
                continue
            r = _failed({}, rc, tout, pr, {'branch': info['base']}, f'after-{i + 1}')
            out.update(status='failed', returncode=rc, output_file=out.get('output_file') or r['output_file'])
            names += r['failed_names']
            texts_.append(r['output'])
        if texts_:
            out.update(failed_names=list(dict.fromkeys(names)), output='\n'.join(texts_)[:FAILURE_MAX])
        return dict(out, secs=round(time.monotonic() - t0, 1))


def landed_since(repo, old, new, run=worktrees.git, limit=20):
    """The commits a failing after_suite may be due to: `<sha> <subject>` lines, newest first."""
    rc, out = run(['-C', repo, 'log', '--format=%h %s', f'-{limit}', f'{old}..{new}' if old else new])
    return out.splitlines() if rc == 0 else []


# R769: the queue's rebases record conflicts and replay resolutions git has seen (an instance resolved the same
# conflict in this repo before: worktrees.enable_rerere); what rerere stages still goes through the full suite.
RERERE = ['-c', 'rerere.enabled=true', '-c', 'rerere.autoUpdate=true']

# R7221 (user approved in R7186): files the repo makes from its own code (a test's word-for-word baseline):
# `[tool.brickyard.regenerate]` in the worktree's pyproject.toml maps such a path to the command that writes
# it again ("{python}" = the daemon's Python), run in the worktree after the file is deleted. A rebase that
# stops on conflicts in such files only is not handed back: they are made again from the merged code, staged,
# and the rebase goes on; the full suite still compares against them. Any other file in conflict: as before.
# R11634: an entry may also be a table `{ cmd = [...], keep = true }`: the command rewrites the file in place (a
# generated part of a hand-written file, docs/daemon.md's settings table), so the file is not deleted first.
# `ab done`'s precheck makes every such file again in the branch's worktree (precheck.regenerate_stale).
REGEN_TIMEOUT = 600


def _regen_entry(v):
    """A `[tool.brickyard.regenerate]` value -> (command list, keep) or None when malformed."""
    keep = False
    if isinstance(v, dict):
        keep, v = bool(v.get('keep')), v.get('cmd')
    cmd = [v] if isinstance(v, str) else v
    if isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd):
        return [sys.executable if a == '{python}' else a for a in cmd], keep
    return None


def regen_keep(path):
    """-> the declared paths whose command rewrites the file in place (`keep = true`): not deleted first."""
    return {f for f, e in _regen_entries(path).items() if e[1]}


def regen_config(path):
    """-> {repo-relative path: command list} declared in `path`/pyproject.toml, {} when none."""
    return {f: e[0] for f, e in _regen_entries(path).items()}


def _own_config(path):
    """-> the `[tool.brickyard]` table of `path`/pyproject.toml, {} when none."""
    import tomllib
    try:
        with open(os.path.join(path, 'pyproject.toml'), 'rb') as fh:
            d = tomllib.load(fh)
    except (OSError, ValueError):
        return {}
    tool = d.get('tool') if isinstance(d.get('tool'), dict) else {}
    return tool.get('brickyard') if isinstance(tool.get('brickyard'), dict) else {}


def _regen_entries(path):
    r = _own_config(path).get('regenerate') or {}
    if not isinstance(r, dict):
        return {}
    out = {}
    for k, v in r.items():
        e = _regen_entry(v)
        if e:
            out[str(k).replace('\\', '/')] = e
    return out


def regen_file(path, f, cmd, keep=False):
    """Make `f` (repo-relative) again in worktree `path` with `cmd`, deleted first unless `keep`.
    -> None, or why not (the file may then be missing or half-written: the caller restores or hands back)."""
    p = os.path.join(path, f)
    if not keep:
        try:
            if os.path.exists(p):
                os.remove(p)
        except OSError as e:
            return TEXT('regen.not-removed', f=f, why=e)
    rc, out = run_tests(cmd, path, REGEN_TIMEOUT)      # its return code is not asked: only the file
    try:
        with open(p, encoding='utf-8', errors='replace') as fh:
            text = fh.read()
    except OSError:
        return TEXT('regen.not-written', cmd=" ".join(cmd), f=f, rc=rc, out=out[-500:])
    if '\n<<<<<<< ' in '\n' + text:
        return TEXT('regen.markers', f=f, cmd=" ".join(cmd))
    return None


def _regenerate(run, path, files, regen, done):
    """Write `files` (keys of `regen`) again in the stopped rebase's worktree and stage them. -> None, or why not."""
    keep = regen_keep(path)
    for f in files:
        why = regen_file(path, f, regen[f], f in keep)
        if why:
            return why
        rc, out = run(['-C', path, 'add', '--', f])
        if rc != 0:
            return f'git add {f}: {out[-300:]}'
        done.append(f)
    return None


def _resume(run, path, res):
    """The rebase in `path` stopped: -> True when it can go on (`rebase --continue`, or `--skip` when nothing
    is left to commit, see _go_on): every conflict rerere resolved, or the ones left are all files the repo
    regenerates (R7221), now written again from the merged code."""
    rc, gp = run(['-C', path, 'rev-parse', '--git-path', 'rebase-merge'])
    gp = gp.strip()
    if rc != 0 or not gp:
        return False
    if not os.path.isabs(gp):
        gp = os.path.join(path, gp)
    if not os.path.isdir(gp):
        return False
    rc, files = run(['-C', path, 'diff', '--name-only', '--diff-filter=U'])
    if rc != 0:
        return False
    left = [f for f in files.splitlines() if f.strip()]
    regen = regen_config(path)
    if any(f not in regen for f in left):
        return False
    # the stopped commit's own regenerated files too: rerere may have staged an old resolution of one
    rc, touched = run(['-C', path, 'diff', '--name-only', 'REBASE_HEAD^', 'REBASE_HEAD'])
    todo = sorted(set(left) | {f for f in (touched.splitlines() if rc == 0 else []) if f in regen})
    if not todo:
        return True
    why = _regenerate(run, path, todo, regen, res.setdefault('regenerated', []))
    if why:
        res['regen_error'] = why
        return False
    return True


def _go_on(run, path):
    """`rebase --continue`; `--skip` when the resolved commit changes nothing (its content is in base already)."""
    rc, _ = run(['-C', path, 'diff', '--cached', '--quiet'])
    step = '--skip' if rc == 0 else '--continue'
    return run(['-C', path] + RERERE + ['-c', 'core.editor=true', 'rebase', step], timeout=300)


SIDES_MAX = 8       # commits listed per side in a conflict item


def _item_of(subject):
    """-> the board item id a commit subject starts with ("R1151: ..."), else None."""
    import re
    m = re.match(r'\s*(R\d+)\b', subject or '')
    return m.group(1) if m else None


def _log_side(run, repo, rng, files):
    rc, out = run(['-C', repo, 'log', '--no-merges', f'-n{SIDES_MAX}', '--format=%H%x09%s', rng, '--'] + list(files))
    if rc != 0:
        return []
    res = []
    for line in out.splitlines():
        sha, _, subj = line.partition('\t')
        if len(sha) == 40:
            res.append({'sha': sha, 'subject': subj.strip(), 'item': _item_of(subj)})
    return res


def sides(run, repo, base, tip0, files):
    """R1151: -> (ours, theirs) of a conflict with base: the commits since the fork point that touched the
    conflicting files, on the branch (ours) and on base (theirs, i.e. what landed first), newest first. Each
    {'sha', 'subject', 'item'}: the item id the subject starts with, so the taker can read both sides' intent."""
    rc, mb = run(['-C', repo, 'merge-base', tip0, base])
    mb = mb.strip()
    if rc != 0 or not mb or not files:
        return [], []
    return _log_side(run, repo, f'{mb}..{tip0}', files), _log_side(run, repo, f'{mb}..{base}', files)


def _place(run, info, res, onto):
    """Rebase the branch (put back on its own commits `tip0` first) onto `onto` (None = base). -> True when it
    sits there now; else False with the conflict noted in `res` (the rebase aborted, the branch on tip0)."""
    path, repo, base, tip0 = info['path'], info['repo'], info['base'], res['tip0']
    if _sha(run, path, 'HEAD') != tip0:
        run(['-C', path, 'reset', '-q', '--hard', tip0])
    old = res.get('old_commits')
    if old is None:
        old = _commits(run, repo, f'{base}..{tip0}')
    rc, out = run(['-C', path] + RERERE + ['rebase', onto or base], timeout=300)
    res.pop('regenerated', None)
    res.pop('regen_error', None)
    for _ in range(len(old) + 1):     # R769 rerere replayed / R7221 regenerated every conflict of it: go on
        if rc == 0 or not _resume(run, path, res):
            break
        rc, out = _go_on(run, path)
    if rc != 0:
        rcu, files = run(['-C', path, 'diff', '--name-only', '--diff-filter=U'])
        run(['-C', path, 'rebase', '--abort'])
        res.update(tip=_sha(run, repo, info['branch']) or tip0, commits=old, old_commits=old,
                   files=[f for f in files.splitlines() if f.strip()] if rcu == 0 else [],
                   output=((res['regen_error'] + '\n') if res.get('regen_error') else '') + out[-OUTPUT_TAIL:])
        if not onto:            # R1151: a conflict with base: name what landed first and what this branch wanted
            ours, theirs = sides(run, repo, base, tip0, res['files'])
            res.update(ours=ours, theirs=theirs)
        return False
    tip = _sha(run, path, 'HEAD')
    new = _commits(run, repo, f'{onto or base}..{tip}')
    res.update(tip=tip, commits=new, old_commits=old)
    res.pop('files', None)
    res.pop('output', None)
    return True


def _locate(infos, stack, full, tests, timeout):
    """-> (n, report): the first prefix length n of `stack` that fails, and the run to report for it.
    R2219: with the failing tests known (they failed the full run), each bisection step runs only those tests
    (seconds); without them (collection error, timeout) each step is a full suite run."""
    names = full.get('failed_names')
    runs = {len(stack): full}
    lo, hi = 0, len(stack)                        # prefix lo passes (0 = base), prefix hi fails
    while hi - lo > 1:
        mid = (lo + hi) // 2
        j = stack[mid - 1]
        runs[mid] = (probe(infos[j], infos[j]['path'], tests, names, timeout) if names
                     else dict(suite(infos[j], infos[j]['path'], tests, timeout), full=True))
        lo, hi = (mid, hi) if runs[mid]['ok'] else (lo, mid)
    return hi, runs[hi], sum(1 for k, r in runs.items() if k != len(stack) and not r.get('full')), \
        sum(1 for k, r in runs.items() if k != len(stack) and r.get('full'))


# R9012 (plan R9007): with Cooperate on, the train keeps base in step with the branch base tracks on GitHub:
# fetch and join the remote into base before stacking, push base after (no force). The fetch is here, not at
# card start: a worktree cut from an older base is fixed at merge time like any conflict. The join is a merge
# commit, never a rebase: shas on the board (merge_done, restart waits) must stay valid. Remote unreachable or a
# push refused (someone pushed in between): merging goes on locally, the next round tries again; nothing lost.
# Only the remote base tracks (`branch.<base>.remote/merge`, else origin's branch of that name).
#
# R10653: the train no longer goes online. The push thread (cloudsync) fetches every PULL_EVERY with Cooperate on,
# fast-forwards base when the cloud is only newer and pushes base when base is newer; the train joins what that
# last fetch brought (join(): the tracking ref) only when both sides moved, so the joined code gets the suite.
SYNC_TIMEOUT = 120
SYNC_OK = ('same', 'pulled', 'joined', 'ahead')      # base contains the remote tip: a push can go
TRAIN_SYNC_OK = SYNC_OK + ('unfetched',)             # R10653: no fetch yet (offline since the start): land locally


def upstream(run, repo, base):
    """-> (remote, ref on it) that `base` tracks (git config); without that, `origin`'s branch of the same name
    when the repo has an `origin` (a plain `git push origin master` setup has no tracking config); else None."""
    rc, remote = run(['-C', repo, 'config', '--get', f'branch.{base}.remote'])
    rc2, ref = run(['-C', repo, 'config', '--get', f'branch.{base}.merge'])
    remote, ref = remote.strip(), ref.strip()
    if not rc and not rc2 and remote and ref and remote != '.':
        return remote, ref
    rc, url = run(['-C', repo, 'remote', 'get-url', 'origin'])
    return ('origin', f'refs/heads/{base}') if rc == 0 and url.strip() else None


def tracking_ref(remote, ref):
    """The local ref a sync fetch writes the remote branch to (the usual remote-tracking name)."""
    name = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
    return f'refs/remotes/{remote}/{name}'


def _ancestor(run, repo, a, b):
    rc, _ = run(['-C', repo, 'merge-base', '--is-ancestor', a, b])
    return rc == 0


def fetch(run, info):
    """Fetch the remote branch base tracks into its tracking ref (no lock: base is not touched). -> sync dict:
    status fetched | no_upstream | fetch_failed; `remote`, `ref`, `fetch_secs`."""
    repo, base = info['repo'], info['base']
    up = upstream(run, repo, base)
    if not up:
        return {'status': 'no_upstream'}
    remote, ref = up
    s = {'remote': remote, 'ref': ref}
    t = time.monotonic()
    rc, out = run(['-C', repo, 'fetch', '-q', remote, f'+{ref}:{tracking_ref(remote, ref)}'], timeout=SYNC_TIMEOUT)
    s['fetch_secs'] = round(time.monotonic() - t, 1)
    if rc != 0:
        return dict(s, status='fetch_failed', output=out[-OUTPUT_TAIL:])
    return dict(s, status='fetched')


def relate(run, info, s=None):
    """R10653: base against the remote tip of the LAST fetch (the tracking ref; no network). -> sync dict: status
    same | ahead (base has more) | behind | diverged | unfetched (never fetched) | no_upstream | error, with
    `remote_sha`, `sha` (base)."""
    repo, base = info['repo'], info['base']
    if s is None:
        up = upstream(run, repo, base)
        if not up:
            return {'status': 'no_upstream'}
        s = {'remote': up[0], 'ref': up[1]}
    s = {k: v for k, v in s.items() if k not in ('status', 'output')}
    theirs, ours = _sha(run, repo, tracking_ref(s['remote'], s['ref'])), _sha(run, repo, base)
    if not ours:
        return dict(s, status='error', output=f'no commit for {base}')
    if not theirs:
        return dict(s, status='unfetched', sha=ours)
    s.update(remote_sha=theirs, sha=ours)
    if theirs == ours:
        return dict(s, status='same')
    if _ancestor(run, repo, theirs, ours):
        return dict(s, status='ahead')
    if _ancestor(run, repo, ours, theirs):
        return dict(s, status='behind')
    return dict(s, status='diverged')


def sync_in(run, info):
    """Fetch the remote branch base tracks and join it into base (in the main checkout). -> sync dict:
    status same | pulled (base fast-forwarded) | joined (merge commit) | ahead (base has more) | no_upstream |
    fetch_failed | conflict (`files`; the join was aborted, base left as it was) | join_failed | error."""
    s = fetch(run, info)
    if s['status'] != 'fetched':
        return s
    return join(run, info, s)


def join(run, info, s=None):
    """R10653: join the LAST fetched remote tip into base (in the main checkout; the caller holds the base lock):
    ff when base is behind, a merge commit when both moved. No network: the push thread (cloudsync) fetches.
    -> sync dict as sync_in's, or status unfetched (no fetch yet: base is left as it is)."""
    repo, base = info['repo'], info['base']
    s = relate(run, info, s)
    if s['status'] in ('same', 'ahead', 'unfetched', 'no_upstream', 'error'):
        return s
    remote, ref, theirs = s['remote'], s['ref'], s['remote_sha']
    if s['status'] == 'behind':
        why = _ff(run, repo, base, theirs)
        return dict(s, status='join_failed', output=why) if why else dict(s, status='pulled', sha=theirs)
    rc, head = run(['-C', repo, 'symbolic-ref', '--short', '-q', 'HEAD'])
    if rc != 0 or head.strip() != base:
        return dict(s, status='join_failed',
                    output=f'the main checkout {repo} is on {head.strip() or "a detached HEAD"}, not {base}')
    name = ref[len('refs/heads/'):] if ref.startswith('refs/heads/') else ref
    rc, out = run(['-C', repo, 'merge', '--no-ff', '--no-edit', '-q', '-m',
                   f'Merge {remote}/{name} into {base} (merge queue sync)', theirs], timeout=SYNC_TIMEOUT)
    if rc == 0:
        return dict(s, status='joined', sha=_sha(run, repo, base))
    _, files = run(['-C', repo, 'diff', '--name-only', '--diff-filter=U'])
    run(['-C', repo, 'merge', '--abort'])
    files = [f for f in files.splitlines() if f.strip()]
    return dict(s, status='conflict' if files else 'join_failed', files=files, output=out[-OUTPUT_TAIL:])


# R11349 (R11310-2): the code repository's origin becomes the public repository, so every push publishes. Before
# any push of a code repo (push thread, Cooperate on/off) the commits the remote does not have yet are scanned:
# their added lines, the paths they add or change, their messages and author/committer lines (forbid words only there: user.email is every author). Only those commits:
# the old history (already up there) is not judged again. Words: the plan folder's push_guard.json `forbid`
# (case-insensitive; private family names must not be written into the code), `allow` the files whose content
# is not scanned for them; the home folder and git user.email (guard_patterns) are always looked for. `ab publish`
# (publish.py) runs this same scan (R11624): one check for every way code goes up.
# The knowledge repository is not scanned: it is private and names paths and families by design.
PUSH_GUARD = 'push_guard.json'
SCAN_HITS = 20


def push_guard(plan_dir):
    """-> the guard dict for sync_out: {'forbid': [...], 'allow': [...]} from the plan folder's push_guard.json
    ({} lists when there is none; `error` when it cannot be read: then nothing is pushed)."""
    p = os.path.join(plan_dir, PUSH_GUARD)
    if not os.path.isfile(p):
        return {'forbid': [], 'allow': []}
    try:
        with open(p, encoding='utf-8') as fh:
            cfg = json.load(fh)
        if not isinstance(cfg, dict):
            raise ValueError('not a JSON object')
    except (OSError, ValueError) as e:
        return {'forbid': [], 'allow': [], 'error': f'{PUSH_GUARD}: {e}'}
    return {'forbid': [str(w) for w in cfg.get('forbid') or [] if str(w).strip()],
            'allow': [str(a) for a in cfg.get('allow') or []]}


def guard_patterns(run, repo, home=None):
    """-> the strings that must not go up whatever push_guard.json says: the home folder (Windows, forward-slash,
    escaped, Git Bash forms) and repo's git user.email."""
    h = os.path.normpath(home or os.path.expanduser('~'))
    pats = {h, h.replace('\\', '/'), h.replace('\\', '\\\\')}
    m = re.match(r'^([A-Za-z]):[\\/](.*)$', h)
    if m:
        pats.add('/' + m.group(1).lower() + '/' + m.group(2).replace('\\', '/'))
    rc, out = run(['-C', repo, 'config', 'user.email'])
    if rc == 0 and out.strip():
        pats.add(out.strip())
    return sorted(p for p in pats if len(p) >= 6)


def push_scan(run, repo, rng, words=(), pats=(), allow=()):
    """-> (hits, error): up to SCAN_HITS strings '<commit> <where>: <word> | <text>' for the forbid `words` and the
    private `pats` in the commits of rng (git rev-list syntax): added lines (files in `allow` skip the words),
    added/changed paths, messages, author and committer. error: the scan could not run (then push nothing)."""
    needles = [(w, w.lower(), True) for w in words] + [(p, p.lower(), False) for p in pats]
    if not needles:
        return [], ''
    hits = []

    def look(text, where, commit, word_ok=True, pat_ok=True):
        low = text.lower()
        for w, lw, is_word in needles:
            if lw in low and (word_ok if is_word else pat_ok):
                hits.append(f'{commit} {where}: {w} | {text.strip()[:160]}')
                return

    def allowed(path):
        return any(path == a or (a.endswith('/') and path.startswith(a)) for a in allow)

    rc, out = run(['-C', repo, 'log', '--format=%x1e%h%x1f%an <%ae>%x1f%cn <%ce>%x1f%B', rng], timeout=SYNC_TIMEOUT)
    if rc != 0:
        return [], f'git log {rng}: {out[-300:]}'
    for rec in out.split('\x1e'):
        parts = rec.split('\x1f')
        if len(parts) < 4:
            continue
        c = parts[0].strip()
        # author/committer: the forbid words only. user.email IS the author of every commit made here: whether
        # it may be public is the git identity's choice (a noreply address), not something a scan can judge
        look(parts[1], '作者', c, pat_ok=False)
        look(parts[2], '提交者', c, pat_ok=False)
        for ln in parts[3].splitlines():
            look(ln, '提交说明', c)
    rc, out = run(['-C', repo, 'log', '-p', '--no-color', '--no-ext-diff', '--format=commit %h', rng],
                  timeout=SYNC_TIMEOUT)
    if rc != 0:
        return [], f'git log -p {rng}: {out[-300:]}'
    commit, path, head = '', '', False
    for ln in out.splitlines():
        if len(hits) >= SCAN_HITS:
            break
        if ln.startswith('commit ') and not head:
            commit, path = ln[7:].strip(), ''
        elif ln.startswith('diff --git '):
            head, path = True, ''
        elif head and ln.startswith('+++ '):
            path = ln[4:].strip()
            path = path[2:] if path.startswith('b/') else ('' if path == '/dev/null' else path)
            if path:
                look(path, '路径', commit)
        elif head and ln.startswith('rename to '):
            path = ln[len('rename to '):].strip()
            look(path, '路径', commit)
        elif ln.startswith('@@'):
            head = False
        elif not head and ln.startswith('+') and path:
            look(ln[1:], path, commit, word_ok=not allowed(path))
    return hits[:SCAN_HITS], ''


def guard_check(run, info, rng):
    """-> (hits, error) for info['guard'] (none: ([], ''))."""
    g = info.get('guard')
    if g is None:
        return [], ''
    if g.get('error'):
        return [], g['error']
    pats = g['pats'] if 'pats' in g else guard_patterns(run, info['repo'], g.get('home'))
    return push_scan(run, info['repo'], rng, g.get('forbid') or (), pats, g.get('allow') or ())


# R12974: the same scan as an ordinary test (tests/test_push_guard_commits.py), so a branch whose commits hold a
# forbidden word fails the merge train like any failing test (bisected, sent back to its card) instead of landing
# on base and stopping every push after it. The suite learns the plan folder and base from these variables: the
# train sets them (guard_env, core_merges), a worker's own run gets them from its AB_FAMILY_DIR /
# AB_WORKTREE_BASE (tests/conftest.py). Neither set (a clone elsewhere, CI): the test skips.
GUARD_DIR_ENV = 'BRICKYARD_GUARD_DIR'
GUARD_BASE_ENV = 'BRICKYARD_GUARD_BASE'


def guard_env(plan_dir, base):
    """-> the variables run_tests adds so the suite's privacy test scans like the push thread."""
    return {GUARD_DIR_ENV: os.path.abspath(plan_dir), GUARD_BASE_ENV: base or 'master'}


def unpushed_scan(run, repo, plan_dir, base, head='HEAD'):
    """-> (hits, error, skip): guard_check over the commits of `head` the remote branch `base` tracks does not have
    (the range the push thread scans). skip: why nothing was scanned (no remote, never fetched), else ''."""
    up = upstream(run, repo, base)
    if not up:
        return [], '', f'{base} has no remote branch'
    tracked = tracking_ref(*up)
    if not _sha(run, repo, tracked):
        return [], '', f'{tracked} not fetched'
    hits, err = guard_check(run, {'repo': repo, 'guard': push_guard(plan_dir)}, f'{tracked}..{head}')
    return hits, err, ''


def sync_out(run, info, s):
    """Push base to the remote branch (no force) when base holds the remote tip and more. -> `s` updated:
    `push` = pushed | nothing | rejected | failed | skipped (the join did not happen) | blocked (R11349: the new
    commits hold a forbidden word or a private string, `hits`; nothing pushed)."""
    if s.get('status') not in SYNC_OK:
        return dict(s, push='skipped')
    repo, base = info['repo'], info['base']
    tip = _sha(run, repo, base)
    if not tip or tip == s.get('remote_sha'):
        return dict(s, push='nothing')
    hits, err = guard_check(run, info, f'{s["remote_sha"]}..{tip}' if s.get('remote_sha') else tip)
    if err:
        return dict(s, push='failed', output=f'privacy scan failed, nothing pushed: {err}')
    if hits:
        return dict(s, push='blocked', hits=hits, sha=tip)
    t = time.monotonic()
    rc, out = run(['-C', repo, 'push', '-q', '--porcelain', s['remote'], f'{tip}:{s["ref"]}'], timeout=SYNC_TIMEOUT)
    s = dict(s, push_secs=round(time.monotonic() - t, 1))
    if rc == 0:     # R10653: the tracking ref follows, so relate() (no network) sees base == remote
        run(['-C', repo, 'update-ref', tracking_ref(s['remote'], s['ref']), tip])
        return dict(s, push='pushed', pushed=tip)
    rejected = 'rejected' in out or 'non-fast-forward' in out or 'fetch first' in out
    return dict(s, push='rejected' if rejected else 'failed', output=out[-OUTPUT_TAIL:])


# R9104-1 (R9104 + R9119): the Cooperate switch is turned by the daemon in the merge lock (no train runs beside it):
# the console only records the request (members.request_switch). On: every code repo needs an origin; the local
# base wins (the remote's own commits are kept under OVERWRITTEN_REF, then a --force-with-lease push). Off: the
# delivered cards land first (a train with sync), then a full sync (pull + join, push), so local base == remote;
# never a reset of local to the remote. A failure leaves the switch where it was, with the reason.
OVERWRITTEN_REF = 'refs/brickyard/overwritten/'


def family_repos(pol, raw=None):
    """-> sorted distinct (repo, base) of the family's Code repos (policy `worktrees.*.repo`)."""
    return sorted(family_configs(pol, raw))


def family_configs(pol, raw=None):
    """-> {(repo, base): worktrees.config of the first workload using it} (its `test`, `test_timeout`)."""
    allw = (pol or {}).get('worktrees') or (raw or {}).get('worktrees') or {}
    out = {}
    for wl in sorted(allw if isinstance(allw, dict) else {}):
        c = worktrees.config(pol, raw, wl)
        if c:
            out.setdefault((c['repo'], c['base']), c)
    return out


def _origin(run, repo):
    rc, url = run(['-C', repo, 'remote', 'get-url', 'origin'])
    return url.strip() if rc == 0 else ''


def _enable_repo(run, repo, base, stamp, guard=None):
    """-> per-repo dict: ok, how (same | pushed | overwritten), overwritten (commit count), ref, error, hits
    (R11349: the commits the remote lacks failed the privacy scan of `guard`, see push_guard)."""
    remote, ref = upstream(run, repo, base) or ('origin', f'refs/heads/{base}')
    r = {'repo': repo, 'base': base, 'remote': remote, 'ref': ref}
    ours = _sha(run, repo, base)
    if not ours:
        return dict(r, ok=False, error=f'{repo} 没有 {base} 分支')
    rc, out = run(['-C', repo, 'ls-remote', remote, ref], timeout=SYNC_TIMEOUT)
    if rc != 0:
        return dict(r, ok=False, error=f'{repo}：连不上 {remote}：{out.strip()[-300:]}')
    theirs = out.split()[0] if out.strip() else None
    if theirs == ours:
        return dict(r, ok=True, how='same', overwritten=0)
    lease, how, n = None, 'pushed', 0
    if theirs:
        rc, out = run(['-C', repo, 'fetch', '-q', remote, f'+{ref}:{tracking_ref(remote, ref)}'], timeout=SYNC_TIMEOUT)
        if rc != 0:
            return dict(r, ok=False, error=f'{repo}：从 {remote} 拉取失败：{out.strip()[-300:]}')
        if not _ancestor(run, repo, theirs, ours):
            _, cnt = run(['-C', repo, 'rev-list', '--count', f'{ours}..{theirs}'])
            n = int(cnt.strip()) if cnt.strip().isdigit() else 0
            keep = OVERWRITTEN_REF + stamp
            rc, out = run(['-C', repo, 'update-ref', keep, theirs])
            if rc != 0:
                return dict(r, ok=False, error=f'{repo}：存不下云端旧 tip（{keep}）：{out.strip()[-300:]}')
            r['kept'] = keep
            lease, how = theirs, 'overwritten'
    hits, err = guard_check(run, {'repo': repo, 'guard': guard}, f'{theirs}..{ours}' if theirs else ours)
    if err or hits:
        return dict(r, ok=False, hits=hits, error=f'{repo}：推送前的隐私扫描' + (
            f'没跑成（{err}），没推' if err else '在云端还没有的提交里找到禁用词或私人信息，没推：' + '；'.join(hits[:5])))
    cmd =['-C', repo, 'push', '-q', '--porcelain']
    if lease:
        cmd.append(f'--force-with-lease={ref}:{lease}')
    rc, out = run(cmd + [remote, f'{ours}:{ref}'], timeout=SYNC_TIMEOUT)
    if rc != 0:
        return dict(r, ok=False, error=f'{repo}：推送到 {remote} 失败：{out.strip()[-300:]}')
    return dict(r, ok=True, how=how, overwritten=n, pushed=ours)


def cooperate_enable(run, repos, stamp=None, guard=None):
    """R9104-1 (a): -> {'op': 'enable', 'ok', 'message', 'repos', 'overwritten'}. `guard`: R11349, push_guard."""
    stamp = stamp or time.strftime('%Y%m%d-%H%M%S')
    res = {'op': 'enable', 'status': 'switch', 'repos': [], 'overwritten': 0}
    if not repos:
        return dict(res, ok=False, message='本族没有代码仓库（设置里 worktrees 没配 repo），没有代码可以协作：没开启')
    missing = [repo for repo, _ in repos if not _origin(run, repo)]
    if missing:
        return dict(res, ok=False, missing=missing, message='这些代码仓库没有 origin 远程，没开启：' + '、'.join(missing)
                    + '。在每个仓库里运行 gh repo create <名字> --private --source . --push 建一个私有云端仓库后再开')
    for repo, base in repos:
        r = _enable_repo(run, repo, base, stamp, guard)
        res['repos'].append(r)
        if not r['ok']:
            return dict(res, ok=False, message='推送没成功，没开启：' + r['error'])
        res['overwritten'] += r.get('overwritten') or 0
    over = [r for r in res['repos'] if r.get('how') == 'overwritten']
    msg = '已开启：云端已和本地一致' + (
        '；云端有本地没有的提交，已用本地覆盖：' + '；'.join(
            f'{r["repo"]} 覆盖了 {r["overwritten"]} 个提交（旧 tip 存在 {r["kept"]}）' for r in over) if over else '')
    return dict(res, ok=True, message=msg)


def cooperate_disable(run, repos, infos=(), train=None, guard=None):
    """R9104-1 (c): the delivered branches (`infos`, one repo) land first through `train(infos)` (merge_train with
    sync), then every repo gets a full sync (sync_in + sync_out). -> the train's results + one switch result
    {'op': 'disable', 'ok', 'message', 'repos'}: ok only when every repo's base equals its remote tip."""
    results = list(train(list(infos))) if infos and train else []
    res = {'op': 'disable', 'status': 'switch', 'repos': []}
    bad = []
    for repo, base in repos:
        info = {'repo': repo, 'base': base, 'guard': guard}
        try:
            with base_lock(repo):
                s = sync_out(run, info, sync_in(run, info))
        except LockTimeout:
            s = {'status': 'error', 'output': f'base of {repo} stayed locked', 'push': 'skipped'}
        tip = _sha(run, repo, base)
        ok = s['status'] in SYNC_OK and s.get('push') in ('pushed', 'nothing') and tip in (s.get('pushed'), s.get('remote_sha'))
        res['repos'].append(dict({k: v for k, v in s.items() if k != 'output'}, repo=repo, base=base, ok=ok))
        if not ok:
            why = {'no_upstream': '没有 origin 远程', 'fetch_failed': '拉取失败（断网或云端不可达）',
                   'conflict': '和云端的改动冲突（' + '、'.join(s.get('files') or []) + '）',
                   'join_failed': '并入云端失败'}.get(s['status'], s['status'])
            if s.get('push') == 'blocked':
                why = '推送前的隐私扫描找到禁用词或私人信息，没推：' + '；'.join((s.get('hits') or [])[:5])
            elif s['status'] in SYNC_OK:
                why = f'推送失败（{s.get("push")}）'
            out = (s.get('output') or '').strip()[-300:]
            bad.append(f'{repo}：{why}' + (f'：{out}' if out else ''))
    if bad:
        return results + [dict(res, ok=False, message='同步没成功，没关闭：' + '；'.join(bad))]
    if not repos:
        return results + [dict(res, ok=True, message='已关闭（本族没有代码仓库，没有要同步的）')]
    return results + [dict(res, ok=True, message='已关闭：本地未推的提交已推上，本地和云端一致')]


_STAGE_OF = {quick: 'quick', suite: 'suite', base_probe: 'base_probe', _locate: 'bisect'}   # R11071: timed() -> stage


def as_train(fn):
    """R18874: `fn` runs inside train_turn: its test runs go before prechecks and keep the turn until it returns."""
    import functools

    @functools.wraps(fn)
    def wrapped(*a, **kw):
        with train_turn():
            return fn(*a, **kw)
    return wrapped


@as_train
def merge_train(infos, run=worktrees.git, tests=run_tests, timeout=TEST_TIMEOUT, sync=False):
    """Land several branches of one repo and base with ONE full-suite run (R532 merge train). -> one result
    per info, in order, each with `status`: merged | conflict | tests_failed | merge_failed | requeued |
    base_broken (R8890: the failed tests fail on base too; `failed_names`, `base_sha`) | dirty | nothing | gone | error.

    Each ready branch is rebased in its own worktree onto the one before it (the first onto base), so the last
    worktree holds all of them; the suite runs there once. 0 failures (none rerun, R11189) -> base is fast-forwarded to that tip and every branch is merged. Otherwise the first branch
    that breaks it is found by bisection (R2219: running only the failed tests at each step, see _locate) and
    gets tests_failed; the ones after it, and the ones that conflicted with a branch of the train, are rebased
    again without it at once and the full suite runs once more on that stack (R2219: not pushed to the next
    round), and so on until a stack passes or none is left. Only a branch that still conflicts with what lands
    is `requeued` (the next round takes it again, against the new base). Branches not merged are reset to the
    commits they had (`tip0`), so nothing of the stack is left in them.

    `sync` (R9012, Cooperate on): join() first (R10653: the last fetch of the push thread, cloudsync; no network,
    no push here); every result then carries `sync`."""
    results, ready = [None] * len(infos), []
    # R3127: where the train's time went, on every result; R13200: the quick stage apart from the (rest of the) suite
    secs = {'rebase': 0.0, 'quick': 0.0, 'suite': 0.0, 'ff': 0.0}

    def timed(key, fn, *a):
        stage(_STAGE_OF.get(fn, key))     # R11071: what the train does now, for the console's overview
        t = time.monotonic()
        try:
            return fn(*a)
        finally:
            secs[key] += time.monotonic() - t

    # R9012, R10653: join what the push thread last fetched (no network here); the push is that thread's too
    if sync and infos:
        stage('sync')
    synced =dict(_locked_join(run, infos[0]), repo=infos[0]['repo']) if sync and infos else None

    def out():
        for r in results:
            r['secs'] = {k: round(v, 1) for k, v in secs.items()}
            if synced is not None:
                r['sync'] = synced
        return results

    if synced is not None and synced['status'] not in TRAIN_SYNC_OK:
        # R9104-1: Cooperate on and base is not in step with the remote (no origin, a join conflict, a failed join):
        # nothing lands this round, the branches stay queued (requeued) and the next round tries again.
        # R10241-3, R10653: offline (no fetch yet) is not one of them: local wins anyway, the train lands locally
        # and the push thread pushes once it is back online
        why = (f'协作开着，但这一轮和远端同步没成功（{synced["status"]}）：整趟不落地，分支留在队列里，下一轮再试'
               + (f'；{synced.get("output").strip()[-300:]}' if synced.get('output') else ''))
        for i, info in enumerate(infos):
            results[i] = {'branch': info['branch'], 'base': info['base'], 'tip0': None, 'status': 'requeued',
                          'output': why}
        return out()

    stage('rebase')
    for i, info in enumerate(infos):
        state, tip0 = precheck(info, run)
        res = {'branch': info['branch'], 'base': info['base'], 'tip0': tip0}
        results[i] = res
        if state != 'ready':
            res.update(status=state, tip=tip0)
        else:
            ready.append(i)
    stack, waiting = [], []      # stack: indexes of rebased branches, bottom first; waiting: clashed with it

    def build(cands):
        for i in cands:
            onto = results[stack[-1]]['tip'] if stack else None
            if _place(run, infos[i], results[i], onto):
                stack.append(i)
            elif stack:          # clashes with a branch of this train, which may not land: retried without it
                waiting.append(i)
            else:
                results[i]['status'] = 'conflict'

    timed('rebase', build, ready)
    full_runs = probes = quick_runs = 0
    passed = why_full = None
    base_bad, base_good, base_rep, base_whole = set(), set(), None, False     # R8890: what failed on base itself
    broken = None
    while stack:
        top = stack[-1]
        # R9754-3: the quick stage first; a failure in it (with its tests named) is the stack's failure, no full run
        sel = selection(infos, stack)
        why_full = full_before(infos[top], sel)
        q = timed('quick', quick, infos, stack, tests, timeout, sel, why_full is None)
        quick_runs += q is not None and bool(q['targets'])
        if q is not None and not q['ok'] and q.get('failed_names'):
            r = q
        elif why_full is None and (q is None or q['ok']):     # R19224: lands on the quick stage
            passed = dict(q or {'tests': None}, light=True)
            break
        else:
            # R13200: after a passing quick stage only the rest (quick()'s `rest`); else the whole suite
            rest = q.get('rest') if q is not None and q['ok'] else None
            r = timed('suite', suite, infos[top], infos[top]['path'], tests, timeout, rest,
                      q.get('dur') if rest is not None else '')
            full_runs += r.get('ran', True)
            if r['ok']:
                passed = dict(r, tests=add_counts(q.get('tests'), r.get('tests')) if rest is not None
                              else r.get('tests'))
                break
        # R8890: the failed tests on base alone first. Failing there too = base / environment broken: no branch
        # is to blame, none is handed back; they wait in the queue for the fix (one item, core.merge_done).
        names = r.get('failed_names')
        if names:
            new = [x for x in names if x not in base_bad and x not in base_good]
            if new:
                b = timed('suite', base_probe, infos[stack[0]], run, tests, new, timeout)
                probes += 1
                if b and not b['ok']:
                    bad = set(b.get('failed_names') or new) & set(new)
                    base_bad |= bad
                    base_good |= set(new) - bad
                    base_rep = b
                elif b:
                    base_good |= set(new)
            own = [x for x in names if x not in base_bad]
            if not own:
                broken = base_rep
                break
            r = dict(r, failed_names=own)
        elif r.get('returncode') != 124 and not base_whole:      # no test names (collection error, no pytest)
            base_whole = True
            b = timed('suite', base_probe, infos[stack[0]], run, tests, None, timeout)
            full_runs += 1
            if b and not b['ok']:
                broken = b
                break
        n, rep, np, nf = timed('suite', _locate, infos, stack, r, tests, timeout)
        probes, full_runs = probes + np, full_runs + nf
        b = stack[n - 1]
        res = results[b]
        _reset(run, infos[b], res)
        res.update(status='tests_failed', tests=rep.get('tests'), returncode=rep.get('returncode'),
                   failed_names=rep.get('failed_names') or [],
                   output=rep.get('output') or '', stacked_on=[infos[j]['branch'] for j in stack[:n - 1]],
                   quick=bool(r.get('quick')), part=r.get('part'),
                   output_file=rep.get('output_file') or r.get('output_file'))
        if res['failed_names']:     # R9754-3: the fixer's `ab done` and the next train run these first
            from .. import precheck as pc
            pc.record_merge_failed(infos[b]['path'], res['failed_names'])
        rest = stack[n:] + waiting
        del stack[n - 1:]
        waiting = []
        timed('rebase', build, sorted(rest))      # their train order; each is put back on tip0 before its rebase
    if broken is not None:
        bad = sorted(base_bad) or broken.get('failed_names') or []
        for i in stack + waiting:
            res = results[i]
            _reset(run, infos[i], res)
            res.update(status='base_broken', failed_names=bad, tests=broken.get('tests'),
                       returncode=broken.get('returncode'), base_sha=broken.get('base_sha'),
                       output=broken.get('output') or '', output_file=broken.get('output_file'))
        stack, waiting = [], []
    for i in ready:
        res = results[i]
        if res.get('status') in ('tests_failed', 'base_broken'):
            res.update(suite_runs=full_runs, probe_runs=probes, quick_runs=quick_runs)
    def requeue_waiting():
        for i in waiting:
            res = results[i]
            res.update(status='requeued', output=f'conflicts with {", ".join(infos[j]["branch"] for j in stack)} '
                       f'of the same train ({", ".join(res.get("files") or [])}); tried again in the next round')

    if not stack:
        requeue_waiting()
        return out()
    repo, base = infos[0]['repo'], infos[0]['base']
    stage('ff')
    try:
        lk = base_lock(repo)
        lk.__enter__()
    except LockTimeout:         # the push thread held base far longer than one join: this round lands nothing
        for i in stack + waiting:
            _reset(run, infos[i], results[i])
            results[i].update(status='requeued', output=f'base of {repo} stayed locked; tried again in the next round')
        return out()
    try:
        # R9555: base moved on while the suite ran (the push thread pulled, or a commit made outside the queue): the
        # ff cannot go and the stack cannot land untested; not the branches' fault, so `requeued` (the next round
        # tests them on it), no merge_failed item.
        moved = _commits(run, repo, f'{results[stack[-1]]["tip"]}..{base}')
        if moved:
            for i in stack:
                _reset(run, infos[i], results[i])
                results[i].update(status='requeued', output=f'{base} moved on while the suite ran ({len(moved)} '
                                  'commit(s)); tried again in the next round', tests=passed.get('tests'))
            del stack[:]
        requeue_waiting()
        if not stack:
            return out()
        land, log_sha = results[stack[-1]]['tip'], ''
        if sync:    # R13301: Cooperate on: the day's CHANGELOG.md section rides on this train (the push thread sends it)
            from .. import publish as pub
            try:
                log_sha = pub.daily_changelog(repo, land)
            except Exception as e:      # noqa: BLE001  a changelog never stops a train that passed
                print(f'mergequeue: changelog not written: {e}', file=sys.stderr)
            land = log_sha or land
        from .. import plans
        note = {}       # R19224: what core_merges.after_landed needs of a train into base
        if not plans.plan_id(base):
            note = {'landed': {'repo': repo, 'base': base, 'from': _sha(run, repo, base), 'light': bool(passed.get('light'))}}
        why = timed('ff', _ff, run, repo, base, land)
        for i in stack:
            res = results[i]
            if not why:     # R10653: core wakes the push thread once the results are in
                res.update(status='merged', commit=res['tip'], tests=passed.get('tests'),
                           train=len(stack), suite_runs=full_runs, probe_runs=probes,
                           quick_runs=quick_runs, full=None if passed.get('light') else why_full, **note)
                continue
            _reset(run, infos[i], res)
            res.update(status='merge_failed', output=why, tests=passed.get('tests'))
        return out()
    finally:
        lk.__exit__(None, None, None)


def _locked_join(run, info):
    """Join in the base lock (it moves base in the main checkout, as the push thread does)."""
    try:
        with base_lock(info['repo']):
            return join(run, info)
    except LockTimeout:
        return {'status': 'error', 'output': f'base of {info["repo"]} stayed locked'}


@as_train
def join_train(info, run=worktrees.git, tests=run_tests, timeout=TEST_TIMEOUT):
    """R10653: the train with no branch that only joins the cloud, when both sides have commits (the push thread
    saw them diverge and core started it). The merge commit is made in a detached checkout beside the repo
    (`<repo>-cloudjoin`), the full suite runs there, and only when it passes base is fast-forwarded to it (in the
    base lock); base is never moved untested. -> one result {'status': merged | nothing | conflict | tests_failed
    | requeued | error, 'sync': {...status joined | same | ahead | behind | conflict | join_tests_failed | ...}}."""
    import shutil
    repo, base = info['repo'], info['base']
    s = dict(relate(run, info), repo=repo)
    if s['status'] != 'diverged':       # settled meanwhile (a train joined it, the push thread pulled): nothing to do
        return {'status': 'nothing', 'sync': s}
    path = os.path.abspath(repo).rstrip('/\\') + '-cloudjoin'

    def clean():
        run(['-C', repo, 'worktree', 'remove', '--force', path])
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        run(['-C', repo, 'worktree', 'prune'])
    clean()     # one a dead train left behind
    rc, out = run(['-C', repo, 'worktree', 'add', '--detach', '-q', path, s['sha']], timeout=300)
    if rc != 0:
        return {'status': 'error', 'output': out[-OUTPUT_TAIL:], 'sync': dict(s, status='join_failed', output=out[-OUTPUT_TAIL:])}
    try:
        name = s['ref'][len('refs/heads/'):] if s['ref'].startswith('refs/heads/') else s['ref']
        rc, out = run(['-C', path, 'merge', '--no-ff', '--no-edit', '-q', '-m',
                       f'Merge {s["remote"]}/{name} into {base} (merge queue sync)', s['remote_sha']], timeout=SYNC_TIMEOUT)
        if rc != 0:
            _, files = run(['-C', path, 'diff', '--name-only', '--diff-filter=U'])
            files = [f for f in files.splitlines() if f.strip()]
            st = 'conflict' if files else 'join_failed'
            return {'status': st, 'sync': dict(s, status=st, files=files, output=out[-OUTPUT_TAIL:])}
        tip = _sha(run, path, 'HEAD')
        stage('suite')
        r = suite(info, path, tests, timeout)
        if not r['ok']:
            names = r.get('failed_names') or []
            return {'status': 'tests_failed', 'tests': r.get('tests'), 'failed_names': names,
                    'sync': dict(s, status='join_tests_failed', failed_names=names, output=r.get('output') or '')}
        stage('ff')
        try:
            with base_lock(repo):
                why = _ff(run, repo, base, tip)
        except LockTimeout:
            why = f'base of {repo} stayed locked (a direct commit)'
        if why:             # base moved during the suite: the push thread sees it and wakes the next round
            return {'status': 'requeued', 'output': why, 'sync': dict(s, status='join_failed', output=why)}
        return {'status': 'merged', 'commit': tip, 'tests': r.get('tests'),
                'sync': dict(s, status='joined', sha=tip)}
    finally:
        clean()


def _reset(run, info, res):
    """Put a branch that is not merged back on the commits it had before the train (its worktree was clean)."""
    tip0 = res.get('tip0')
    if tip0 and res.get('tip') != tip0:
        run(['-C', info['path'], 'reset', '-q', '--hard', tip0])
    res.update(tip=tip0, commits=res.get('old_commits') or res.get('commits'))


def follow_release(infos, results, run=worktrees.git, follow=None):
    """R9157 (merged = live): after a train landed a branch, move this machine's run copy (release.py) to the new
    base when it follows that repo and branch. Called in the train's thread, so it runs inside the family's one
    merge at a time, and the restart hold (a train is running) covers it. Every result then carries `release`."""
    if not infos or not any(isinstance(r, dict) and r.get('status') == 'merged' for r in results):
        return results
    stage('release')
    try:
        if follow is None:
            from ..release import follow
        repo, base = infos[0]['repo'], infos[0]['base']
        f = follow(repo, base, run=run)
        if f is None:           # R18242: no run copy: this program may run from the checkout whose base just moved
            from .. import promptpack
            why = promptpack.landed(repo, base)
            f = {'status': 'prompts_failed', 'path': repo, 'branch': base, 'output': why[-400:]} if why else None
    except Exception as e:      # never lose the merge results over it
        f = {'status': 'error', 'output': repr(e)[:300]}
    if f:
        for r in results:
            r['release'] = f
    return results


def merge_branch(info, run=worktrees.git, tests=run_tests, timeout=TEST_TIMEOUT):
    """Rebase, test, ff-only merge one worktree branch (a train of one). -> result dict, see merge_train."""
    return merge_train([info], run, tests, timeout)[0]


# ------------------------------------------------------------------ R9045-2: a member's card branch
# A member's runner pushes `ab/R<id>` to the host's git service (gitserve, R11648-1: it lands in the member's
# namespace of the host repository; GitHub is only the public mirror) and hands the card in with that branch and
# its tip (memberwork.done -> item `delivery` + a pending `merge` record). The hand-in is the trigger: the daemon
# puts the delivery in the next train (core.merges); nothing scans the namespaces. In the train's thread only that
# branch is read (pinned at MEMBER_REF<id>), its tip must be the handed-in commit, and it gets a worktree of its
# own (a local branch of the same name), so merge_train rebases and tests it as any instance branch. Landed: the
# host deletes the member's branch (only while it still points at that commit). Every outcome drops the local
# worktree, branch and pinned ref.
MEMBER_REF = 'refs/brickyard/member/'
RETURNED = ('rejected', 'conflict', 'tests_failed')     # the card goes back to its member (core.delivery_done)


def delivery_path(repo, item_id):
    """The worktree a member's delivery is tested in: beside the repo, as the instances' ones are."""
    repo = os.path.abspath(repo)
    return worktrees._posix(os.path.join(os.path.dirname(repo), f'{os.path.basename(repo)}-m-{item_id}'))


def host_ref(member, branch):
    """R11648-1: -> the ref a member's card branch has in the host's own repository: they push it to the host's
    git service (gitserve), which keeps it in their namespace."""
    from ..gitserve import namespace
    return f'refs/namespaces/{namespace(member)}/refs/heads/{branch}'


def fetch_delivery(run, d):
    """`d`: {item, member, repo, base, branch, commit, path, test, test_timeout}. -> (info for merge_train, None),
    or (None, result) with status rejected (`why` missing: the member never pushed that branch to the host;
    mismatch: its tip is not the handed-in commit, `got`) | error. R11648-1: the branch is read from the member's
    namespace in the host repository itself (no network; GitHub is only the public mirror); info `host_ref`."""
    repo, br, want = d['repo'], d['branch'], d['commit']
    href = host_ref(d.get('member') or '', br)
    got = _sha(run, repo, href)
    if not got:
        return None, {'status': 'rejected', 'why': 'missing'}
    if got != want:
        return None, {'status': 'rejected', 'why': 'mismatch', 'got': got}
    info = {k: d.get(k) for k in ('item', 'repo', 'base', 'root', 'branch', 'path', 'test', 'test_timeout', 'commit')}
    info['host_ref'] = href
    drop_delivery(run, info)    # one a lost thread left behind
    rc, out = run(['-C', repo, 'update-ref', MEMBER_REF + d['item'], want])
    if rc == 0:
        rc, out = run(['-C', repo, 'worktree', 'add', '-q', '-B', br, d['path'], want])
    if rc != 0:
        drop_delivery(run, info)
        return None, {'status': 'error', 'output': f'git worktree add {d["path"]}: {out[-300:]}'}
    return info, None


def drop_delivery(run, info):
    """Remove a delivery's worktree, local branch and pinned ref (the member's branch in their namespace stays)."""
    repo, path = info['repo'], info['path']
    if os.path.isdir(path):
        run(['-C', repo, 'worktree', 'remove', '--force', path])
        if os.path.isdir(path):
            worktrees._rm_tree(path)
    run(['-C', repo, 'worktree', 'prune'])
    if _sha(run, repo, f'refs/heads/{info["branch"]}'):
        run(['-C', repo, 'branch', '-D', info['branch']])
    run(['-C', repo, 'update-ref', '-d', MEMBER_REF + info['item']])


def delete_member_branch(run, info):
    """After the landing: the host deletes the member's branch in their namespace, only while it still is the
    commit that landed (update-ref's old value: a newer push of theirs stays). -> (ok, output)."""
    rc, out = run(['-C', info['repo'], 'update-ref', '-d', info['host_ref'], info['commit']])
    return rc == 0, out[-OUTPUT_TAIL:]


def with_deliveries(train, run=worktrees.git):
    """-> a train function that also takes members' deliveries: infos with `delivery` set (see fetch_delivery)
    are taken from the host repository first; the ones found go into `train` after the instances' branches. One result per
    info, in order; a delivery's result carries `item`, and `branch_deleted` once it landed."""
    def fn(infos):
        results = [None] * len(infos)
        go, own = [], []
        for k, i in enumerate(infos):
            if not i.get('delivery'):
                own.append(k)
                continue
            stage('fetch')
            info, res = fetch_delivery(run, i)
            if info:
                go.append((k, info))
            else:
                results[k] = dict(res, item=i['item'], branch=i['branch'], base=i['base'], commit=i['commit'])
        todo = [infos[k] for k in own] + [info for _, info in go]
        got = list(train(todo)) if todo else []
        for k, r in zip(own, got):
            results[k] = r
        for (k, info), r in zip(go, got[len(own):]):
            r = dict(r, item=info['item'], commit_in=info['commit'])
            if r.get('status') in ('merged', 'nothing'):
                r['branch_deleted'], out = delete_member_branch(run, info)
                if not r['branch_deleted']:
                    r['branch_output'] = out
            drop_delivery(run, info)
            results[k] = r
        return results
    return fn


WAIT_STATE = 'wait_commits.json'      # _runtime: restart waits whose commit is not on base (the console shows them)


# ------------------------------------------------------------------ is a card merged? (R11095-4)
# One rule (worktrees.content_in): a card is merged when merging each commit it recorded into its base would change
# nothing. Used for awaiting cards and for dropped ones (a drop only means "stop waiting"), for deleting branches
# and worktrees, and for a train lost in a daemon restart (core.merge_recover).

def _same(a, b):
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def card_merged(repo, base, shas, run=worktrees.git):
    """-> True when the content of every one of `shas` is in `base` (content_in); False for no shas or when git
    cannot tell for one of them (an unknown sha: nothing shows it landed). Only the shas no other recorded one
    contains are checked (merge-base --independent): an earlier commit whose lines the card's own later commit
    changed again conflicts with base on its own, though the card landed (R11914: R11635 dropped that way)."""
    if not shas:
        return False
    rc, out = run(['-C', repo, 'merge-base', '--independent', *shas])
    tips = out.split() if rc == 0 and out.strip() else shas
    return all(worktrees.content_in(repo, base, s, run) is True for s in tips)


def landed_commit(repo, base, ref, run=worktrees.git):
    """R12135: -> the first commit on `base` (first-parent, after the fork point of `ref`) whose content holds
    `ref`'s (worktrees.content_in), found by bisecting as `git bisect` does; None when `base` itself does not hold
    it or git cannot tell. For a branch the train rebased and fast-forwarded, that is its rebased tip."""
    if worktrees.content_in(repo, base, ref, run) is not True:
        return None
    rc, fork = run(['-C', repo, 'merge-base', base, ref])
    if rc != 0 or not fork.strip():
        return None
    rc, out = run(['-C', repo, 'rev-list', '--first-parent', '--reverse', f'{fork.strip()}..{base}'])
    shas = out.split() if rc == 0 else []
    if not shas:
        return fork.strip()           # nothing on base since the fork: the fork point is ref's own commit
    lo, hi = 0, len(shas) - 1         # shas[hi] (base) holds it; find the first that does
    while lo < hi:
        mid = (lo + hi) // 2
        if worktrees.content_in(repo, shas[mid], ref, run) is True:
            hi = mid
        else:
            lo = mid + 1
    return shas[lo]


def branches(repo, run=worktrees.git):
    """-> the set of local branch names of `repo`, or None when git cannot list them (no such repo)."""
    rc, out = run(['-C', repo, 'for-each-ref', '--format=%(refname:short)', 'refs/heads'])
    return set(out.split()) if rc == 0 else None


def only_recorded(repo, base, branch, known, run=worktrees.git):
    """-> True when every commit of base..branch is one of `known` (the shas recorded by cards that gave the
    branch up): deleting it loses nobody's other work. Compared by sha, nothing else."""
    rc, out = run(['-C', repo, 'rev-list', f'{base}..{branch}'])
    if rc != 0:
        return False
    return all(any(_same(s.strip(), k) for k in known) for s in out.splitlines() if s.strip())


def drop_branch(repo, branch, run=worktrees.git, dirty_ok=False):
    """Remove `branch`'s worktree (if any; uncommitted tracked changes keep it unless `dirty_ok`: its cards are
    merged, R11095-4) and the branch. -> (ok, message)."""
    rc, out = run(['-C', repo, 'worktree', 'list', '--porcelain'])
    path = None
    if rc == 0:
        cur = None
        for line in out.splitlines():
            if line.startswith('worktree '):
                cur = line[9:]
            elif line.strip() == f'branch refs/heads/{branch}':
                path = cur
    if path:
        if os.path.isdir(path) and not dirty_ok:
            rc, out = run(['-C', path, 'status', '--porcelain', '--untracked-files=no'])
            if rc == 0 and out.strip():
                return False, f'kept {path}: {len(out.strip().splitlines())} uncommitted change(s) on {branch}'
        rc, out = run(['-C', repo, 'worktree', 'remove', '--force', path])
        if rc != 0:
            run(['-C', repo, 'worktree', 'prune'])
            if os.path.isdir(os.path.join(path, '.git')) or os.path.isfile(os.path.join(path, '.git')):
                return False, f'kept {path}: git worktree remove failed: {out[-200:]}'
    rc, out = run(['-C', repo, 'branch', '-D', branch])
    if rc != 0:
        return False, f'branch {branch} not deleted: {out[-200:]}'
    return True, f'removed branch {branch}' + (f' and its worktree {path}' if path else '')


def wait_state_path(family_dir):
    return os.path.join(runtime_dir(family_dir), WAIT_STATE)


def load_wait_state(family_dir):
    try:
        with open(wait_state_path(family_dir), encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_wait_state(family_dir, state):
    p = wait_state_path(family_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, indent=0)
    os.replace(tmp, p)


# ------------------------------------------------------------------ R11071: what the running train does now
TRAIN_FILE = 'merge_train.json'
_STAGE = threading.local()      # .rec: the running train's record, in the train's own thread only
STAGES = ('start', 'fetch', 'sync', 'rebase', 'quick', 'suite', 'base_probe', 'bisect', 'ff', 'release')


def train_path(family_dir):
    return os.path.join(runtime_dir(family_dir), TRAIN_FILE)


def _write_train(rec):
    p = rec['path']
    tmp = f'{p}.{os.getpid()}.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump({k: v for k, v in rec.items() if k != 'path'}, fh)
        os.replace(tmp, p)
    except OSError:
        pass


def stage(name):
    """The train in this thread moves on to step `name` (STAGES): `_runtime/merge_train.json` says so, with since
    when, so the console can show where a train is. No-op outside a train Runner started; never raises."""
    rec = getattr(_STAGE, 'rec', None)
    if rec is None or rec.get('stage') == name:
        return
    rec.update(stage=name, stage_t=time.time())
    rec.setdefault('stages', []).append([name, rec['stage_t']])
    _write_train(rec)


def read_train(family_dir):
    """-> {pid, t, insts, branches, stage, stage_t, stages} of the train running now, or None. A file whose
    process is gone (a daemon killed mid-train) is left behind: the reader checks `pid` against the daemon."""
    try:
        with open(train_path(family_dir), encoding='utf-8') as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get('t') else None


def _train_begin(family_dir, insts, infos):
    if not os.path.isdir(runtime_dir(family_dir)):
        return None      # a key that is no family folder: nothing to show
    rec = {'path': train_path(family_dir), 'pid': os.getpid(), 't': time.time(), 'insts': list(insts),
           'branches': [i.get('branch') for i in infos], 'stage': None, 'stage_t': None}
    _STAGE.rec = rec
    stage('start')
    return rec


def _train_end(rec):
    _STAGE.rec = None
    if rec is not None:
        try:
            os.remove(rec['path'])
        except OSError:
            pass


# ------------------------------------------------------------------ one merge at a time, off the tick
def _run_train(fn, infos):
    try:
        res = fn(infos)
        if isinstance(res, list) and len(res) == len(infos):
            return res
        raise ValueError(f'merge function returned {res!r:.200}')
    except Exception as e:     # never lose the queue over one branch
        return [{'status': 'error', 'branch': i.get('branch'), 'output': repr(e)[:500]} for i in infos]


class Runner:
    """Runs one merge train (merge_train) in a thread. One per family per process; `poll()` hands back the
    finished results once."""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = {}       # family_dir -> {'insts', 'thread', 'result', 't', 'end'}
        self.ended = 0       # R3127: trains finished in this process; the run loop ticks at once when it grows

    def busy(self, family_dir):
        with self.lock:
            return family_dir in self.jobs

    def running_for(self, family_dir):
        """-> the instance ids whose branches the running train lands (empty when none runs)."""
        with self.lock:
            j = self.jobs.get(family_dir)
            return set(j['insts']) if j else set()

    def train_started(self, family_dir):
        """R826: -> start time of the train still running for family_dir, None when none runs (a finished train
        not yet polled counts as not running: nothing is lost if the process goes now)."""
        with self.lock:
            j = self.jobs.get(os.path.abspath(family_dir))
            return j.get('t') if j and j['thread'].is_alive() else None

    def start(self, family_dir, insts, infos, fn=merge_train):
        job = {'insts': list(insts), 'result': None, 't': time.time()}

        def work():
            rec = _train_begin(family_dir, insts, infos)
            try:
                job['result'] = _run_train(fn, infos)
            finally:             # R3127: the wake-up signal (cli._wait_next_tick): results are applied by a tick
                _train_end(rec)
                job['end'] = time.time()
                with self.lock:
                    self.ended += 1
                wakeup.notify()     # R14207: the run loop sleeps until rung

        # not a daemon thread: a `tick --once` process waits for its merge instead of dying mid-rebase
        job['thread'] = threading.Thread(target=work, name=f'merge-{insts[0][:8]}')
        with self.lock:
            self.jobs[family_dir] = job
        job['thread'].start()

    def poll(self, family_dir):
        """-> [(inst, result), ...] of a finished train (removed from the runner), else None. Finished = its
        work is done (`end` set; the thread may still be returning: the tick its signal woke must not miss it).
        Each result gets `ended_t`, when the train ended (R3127: merge_done logs how long it waited for a tick)."""
        with self.lock:
            j = self.jobs.get(family_dir)
            if not j or (j.get('end') is None and j['thread'].is_alive()):
                return None
            self.jobs.pop(family_dir)
        res = j['result'] or [{'status': 'error', 'output': 'merge thread ended without a result'}] * len(j['insts'])
        for r in res:
            if isinstance(r, dict) and j.get('end') is not None:
                r.setdefault('ended_t', j['end'])
        return list(zip(j['insts'], res))


RUNNER = Runner()


class AfterRunner(Runner):
    """R19224: runs after_suite. A daemon thread: a restart does not wait for it (the registry still says it is owed)."""

    def start(self, family_dir, insts, infos, fn=None):
        job = {'insts': list(insts), 'result': None, 't': time.time()}

        def work():
            _STAGE.rec = {'path': train_path(family_dir)}       # where save_output puts a failing part's output
            job['result'] = _run_train(fn, infos)
            job['end'] = time.time()
            with self.lock:
                self.ended += 1
            wakeup.notify()

        job['thread'] = threading.Thread(target=work, name='after-suite', daemon=True)
        with self.lock:
            self.jobs[family_dir] = job
        job['thread'].start()


AFTER = AfterRunner()


def ended():
    """Trains and after-landing suites finished in this process: a change wakes a tick, which applies the results."""
    return getattr(RUNNER, 'ended', 0) + AFTER.ended


class _Done:
    @staticmethod
    def is_alive():
        return False


class SyncRunner(Runner):
    """Runs the merge inside start() (tests)."""

    def start(self, family_dir, insts, infos, fn=merge_train):
        res = _run_train(fn, infos)
        with self.lock:
            self.jobs[family_dir] = {'insts': list(insts), 'result': res, 'thread': _Done(), 'end': time.time()}
            self.ended += 1


SIDE_RESULT_MAX = 400


def _side_text(commits, items):
    """The lines for one side of a conflict: each commit, and its item's title and result when known."""
    lines, seen = [], set()
    for c in commits:
        lines.append(f'- {c["sha"][:10]} {c["subject"]}')
        it = (items or {}).get(c.get('item')) if c.get('item') else None
        if it and c['item'] not in seen:
            seen.add(c['item'])
            r = ' '.join(str(it.get('result') or '').split())
            r = r[:SIDE_RESULT_MAX] + ('…' if len(r) > SIDE_RESULT_MAX else '')
            r = inline(r, carried_by(it, items))      # R16637: a member's words say so
            lines.append(TEXT('side.item', id=c["item"], title=inline(it.get("title"), posted_by(it)) or "", result=r))
    return '\n'.join(lines) or TEXT('side.none')


def _output_text(res, tests):
    """The output part of a card. A failed test run (`tests`): its failure section (R13183-1: test names,
    assertions, tracebacks; failure_text) and where its whole output, timing table included, is kept; else (git's
    output) the tail."""
    out = (res.get('output') or '').strip()
    if not tests:
        return TEXT('output.tail', out=out[-OUTPUT_TAIL:])
    f = res.get('output_file')
    return TEXT('output.failure', out=out, file=f)


def base_item_text(info, res, branch):
    """R8890: -> (title, body) of the ONE item for a base (or environment) that fails tests by itself."""
    base, names = info['base'], res.get('failed_names') or []
    sha = (res.get('base_sha') or '')[:10]
    if 'since' in res:        # R19224: found by after_suite, on what is live already
        return TEXT('after.title', base=base, names=names, some=', '.join(names[:3]), more=len(names) > 3,
                    code=res.get('returncode'))[:200], TEXT(
            'after.body', base=base, sha=sha, names='\n'.join(f'- {n}' for n in names) or TEXT('base.no-names'),
            commits='\n'.join(f'- {c}' for c in res['since']), output=_output_text(res, True), repo=info['repo'])
    title = TEXT('base.title', base=base, names=names, some=', '.join(names[:3]), more=len(names) > 3,
                 code=res.get("returncode"))
    body = TEXT('base.body', branch=branch, base=base, sha=sha,
                names='\n'.join(f'- {n}' for n in names) or TEXT('base.no-names'), output=_output_text(res, True),
                repo=info["repo"])
    return title[:200], body


def item_text(rec, info, res, items=None, how=None):
    """-> (title, body) of the request item for a failed merge. `items`: the board's items by id (R1151: a
    conflict item names both sides' items, their titles and results, so the taker resolves by intent). `how`
    (R16253): the how-to-repair part, instead of the one for an instance's branch (its worktree is taken over)."""
    name = rec.get('name') or rec['id']
    br, base = info['branch'], info['base']
    st = res['status']
    commits = res.get('commits') or []
    if st == 'conflict':
        title = TEXT('item.conflict.title', br=br, base=base,
                     files=", ".join(res.get("files") or []) or TEXT('item.conflict.see-body'))
        what = TEXT('item.conflict.what', br=br, name=name, n=len(commits), base=base,
                    files='\n'.join(f'- {f}' for f in res.get('files') or [TEXT('item.conflict.no-files')]))
        if 'theirs' in res or 'ours' in res:
            what += TEXT('item.conflict.sides', base=base, br=br, theirs=_side_text(res.get('theirs'), items),
                         ours=_side_text(res.get('ours'), items))
        what += TEXT('item.conflict.how')
    elif st == 'tests_failed':
        names = res.get('failed_names') or []
        q = res.get('quick')
        rest = res.get('part') == 'rest'
        title = TEXT('item.tests.title', br=br, quick=q, rest=rest, names=names, some=', '.join(names[:3]),
                     more=len(names) > 3, code=res.get("returncode"))
        stack = res.get('stacked_on') or []
        what = TEXT('item.tests.what', br=br, name=name, base=base, quick=q, rest=rest, stack=stack,
                    under=", ".join(stack),
                    names='\n'.join(f'- {n}' for n in names) or TEXT('item.tests.no-names'))
        if names:
            what += TEXT('item.tests.how')
    else:
        title = TEXT('item.refused.title', br=br)
        what = TEXT('item.refused.what', br=br, name=name, base=base)
    body = (what + _output_text(res, st == 'tests_failed') + (how or
            TEXT('item.how', base=base, br=br, path=info["path"], name=name, id=rec["id"])))
    return title[:200], body
