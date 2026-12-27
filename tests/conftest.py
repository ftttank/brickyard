"""Tests never act on the environment they run in. A daemon instance runs the suite with its own AB_* vars set
(AB_REPOS = its worktree): a test's `ab done` then auto-committed that instance's uncommitted work (R299,
2026-11-18). Clear them before any test starts; tests that need one set it explicitly.

WinError 6 (R315, 2026-11-18): pytest's default fd capture puts /dev/null on fd 0 with os.dup2 before every test
phase and puts the saved handle back after it. On Windows dup2 closes the OS handle that fd 0 had, but the
process's STD_INPUT_HANDLE still names it. subprocess with no stdin= argument duplicates STD_INPUT_HANDLE for the
child, so it fails with "[WinError 6] The handle is invalid", unless that handle number happens to have been
reused by another object (then it passes). That is why the count moved between runs (4, 21, 28) and a single test
rerun alone often passed: it was never the environment, it was the stale handle. Fix: inside each phase, after
capture has redirected fd 0, point STD_INPUT_HANDLE at fd 0's current handle.

Child output encoding (R369, 2026-11-18): tests read `ab` subprocess output as UTF-8, but a child Python writes
piped stdout/stderr in the locale codepage (cp936 here) unless PYTHONUTF8/PYTHONIOENCODING is set. An interactive
shell had PYTHONUTF8 set, a daemon instance did not, so `ab done`'s refusal ('怎么验证: ...') failed to decode and
test_cli_rejects_done_without_verify_line_on_user_items failed only under the daemon. Force UTF-8 for children."""
import os
import sys

import pytest

# R19479: the code under test is this checkout's src, whatever PYTHONPATH or an install names (an instance's names the
# installed copy). Before anything here imports brickyard: pytest_sessionstart does so in an unfiltered run, ahead of
# the test files' own sys.path lines, so a whole file run serially tested the installed code, and with -k this one's.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

# R9590: a daemon worker's own test run (AB_INSTANCE set; the merge queue strips AB_* before its run) yields the CPU:
# below-normal priority (inherited by its xdist workers, as the merge train's suite in mergequeue.run_tests), so the
# agents and the daemon come first, and `-n auto` takes at most half the cores (pytest_xdist_auto_num_workers below),
# so several workers' runs and the train share the machine. Not idle priority: under a full train that would starve
# the tests that wait on real processes for a bounded time.
_IN_WORKER = bool(os.environ.get('AB_INSTANCE'))
if _IN_WORKER and os.name == 'nt':
    import ctypes as _ct
    _ct.windll.kernel32.SetPriorityClass(_ct.windll.kernel32.GetCurrentProcess(), 0x00004000)   # BELOW_NORMAL
elif _IN_WORKER and hasattr(os, 'nice'):
    os.nice(10)

# R12974: a worker's own run keeps where its family's push_guard.json is and its base (only for
# tests/test_commit_privacy.py, which reads files and git, never acts); the merge train sets these itself.
if os.environ.get('AB_FAMILY_DIR') and os.environ.get('AB_WORKTREE'):
    os.environ.setdefault('BRICKYARD_GUARD_DIR', os.environ['AB_FAMILY_DIR'])
    os.environ.setdefault('BRICKYARD_GUARD_BASE', os.environ.get('AB_WORKTREE_BASE') or 'master')
for _k in [k for k in os.environ if k.startswith('AB_')] + ['PYTHONPATH', 'CONTEXT_GUARD_WINDOW']:
    os.environ.pop(_k, None)
os.environ['PYTHONIOENCODING'] = 'utf-8'
os.environ['AB_MEMORY_SNAPSHOT'] = '0'   # R1172: no daemon tick in a test snapshots the real ~/.claude/projects
os.environ['AB_GLOBAL_POLICY'] = 'off'   # R3122: no test reads the user's ~/.config/brickyard/policy.json
os.environ['AB_ACCOUNTS'] = 'off'        # R478: nor the user's ~/.config/brickyard/accounts.json
# R18242: the prompts are read from this checkout's prompts/ folder, never from a pack taken for it
os.environ['AB_PROMPTS'] = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'prompts')
os.environ['AB_RELEASE'] = 'off'         # R8698-2: nor its [release] run copy (processes start from this checkout)
os.environ['AB_FUNNEL_AUTO'] = 'off'     # R10169: no daemon tick turns the machine's real Tailscale Funnel on / off
os.environ['AB_BOARDSVC'] = 'off'        # R14782: no daemon tick / watchdog starts a real board service process
os.environ['AB_WATCHDOG_TASK'] = 'off'   # R14498: no member executor launcher registers the real scheduled task
os.environ['AB_TOAST'] = 'off'           # R19954: no test shows a real Windows notification
# R14784: the owner's `ab` goes through the board service; a test's board calls are answered in its own process
# (boardclient: same calls, through JSON, memberwork.board_call), so a bare test board and AB_NOW still work. The
# tests of the real service process (test_boardsvc) clear it for their `ab`.
os.environ['AB_BOARD_TRANSPORT'] = 'inproc'
# R12076: a clean machine (CI) has no git user.name / user.email, so a test's `git commit` failed there with
# "Author identity unknown" while passing here; every test commits under a test identity (one already set wins).
# R18800: every launcher and launched child (board service, console, daemon) a test starts writes itself into this
# session's folder (launcher.note_for_tests); the session ends those still running when it finishes, so a test cut
# off before its teardown leaves none behind. xdist workers inherit the controller's folder; the controller ends them.
_OWN_PROCS = not os.environ.get('BRICKYARD_TEST_PROCS')
if _OWN_PROCS:
    import tempfile as _tempfile
    os.environ['BRICKYARD_TEST_PROCS'] = _tempfile.mkdtemp(prefix='ab-test-procs-')
for _k, _v in (('GIT_AUTHOR_NAME', 'ab-test'), ('GIT_AUTHOR_EMAIL', 'ab@test.invalid'),
               ('GIT_COMMITTER_NAME', 'ab-test'), ('GIT_COMMITTER_EMAIL', 'ab@test.invalid')):
    os.environ.setdefault(_k, _v)


@pytest.fixture(autouse=True)
def _inline_reconcile_upkeep(monkeypatch):
    """R10660: the daemon's reconcile puts the dashboard + plan upkeep on a background thread; in tests that thread
    would outlive the test's temp dir and race its asserts, so the job runs inline (tests of the thread turn it on)."""
    import importlib
    monkeypatch.setattr(importlib.import_module('brickyard.control.reconcile'), 'INLINE', True)


@pytest.fixture(autouse=True)
def _fresh_board_events(monkeypatch):
    """R14986: the events a process holds per board (boardclient.SvcBoard.scan) start empty in each test, so a test
    that makes a board again at a path another test used never reads that one's events."""
    import importlib
    mod = importlib.import_module('brickyard.boardclient')
    monkeypatch.setattr(mod, '_EVENTS', {}, raising=False)
    monkeypatch.setattr(mod, '_SNAPS', {}, raising=False)


@pytest.fixture(autouse=True)
def _no_sibling_families(monkeypatch):
    """R12171: a test's family sits in the system temp dir, beside other tests' families; the daemon and console count
    a recheck over every family beside theirs (famcount.family_dirs), so each test sees only its own (a test of the
    cross-family count sets AB_FAMILIES_ROOT itself)."""
    monkeypatch.setenv('AB_FAMILIES_ROOT', 'off')


@pytest.fixture(autouse=True)
def _own_watch_list(tmp_path, monkeypatch):
    """R14498: the machine's watchdog list (~/.brickyard/watchdog.json) is each test's own file."""
    monkeypatch.setenv('AB_WATCHLIST', str(tmp_path / 'ab_watchdog' / 'watchdog.json'))


@pytest.fixture(autouse=True)
def _own_policy_file(tmp_path, monkeypatch):
    """R4805: the policy lives in one file only (no `<family>/policy.json`), so each test gets its own empty one
    (not created until a test writes it; tests/polfile.py writes a family's section). Restored after the test."""
    monkeypatch.setenv('AB_GLOBAL_POLICY', str(tmp_path / 'ab_policy.json'))


def _sync_std_handles(fds=(0,)):
    if os.name != 'nt':
        return
    import _winapi
    import ctypes
    import msvcrt
    which = {0: _winapi.STD_INPUT_HANDLE, 1: _winapi.STD_OUTPUT_HANDLE, 2: _winapi.STD_ERROR_HANDLE}
    for fd in fds:
        try:
            h = msvcrt.get_osfhandle(fd)
        except OSError:
            continue
        ctypes.windll.kernel32.SetStdHandle(which[fd], ctypes.c_void_p(h))


def _sync_stdin_handle():
    _sync_std_handles((0,))


# R9590: the same stale-handle bug on fd 1/2 kept pytest-xdist from starting in a daemon worker. A shell that runs
# `pytest ... 2>&1` hands the process ONE OS handle for both stdout and stderr; fd capture's dup2 onto fd 1 closes
# it, so STD_ERROR_HANDLE names a closed handle and execnet's Popen of each xdist worker (stderr inherited) fails:
# "[WinError 6] The handle is invalid" or "EOFError: couldn't load message header". The merge queue passes
# separate pipes, so it never hit this. Before the nodes start, point all three std handles at the current fds.
@pytest.hookimpl(optionalhook=True)
def pytest_xdist_setupnodes(config, specs):
    _sync_std_handles((0, 1, 2))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_auto_num_workers(config):
    """R9590: `-n auto` in a daemon worker = half the cores, at most 8 (the slowest file's run is bound by its
    longest tests, not by more workers); elsewhere (the merge queue, a person, CI) xdist's own default."""
    if not _IN_WORKER:
        return None
    return max(2, min(8, (os.cpu_count() or 2) // 2))


# trylast wrappers run inside the capture plugin's wrappers, i.e. after it has redirected fd 0 for this phase
@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_setup(item):
    _sync_stdin_handle()
    return (yield)


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_call(item):
    _sync_stdin_handle()
    return (yield)


@pytest.hookimpl(wrapper=True, trylast=True)
def pytest_runtest_teardown(item, nextitem):
    _sync_stdin_handle()
    return (yield)


# R2221: the merge queue runs the suite with pytest-xdist (`-n auto --dist loadgroup`) when it is installed. Tests
# that start real long-lived processes (supervisors, daemons, consoles), bind ports from a fixed range or assert
# wall-clock bounds on them go into ONE xdist group, so they run one after another on a single worker instead of
# against each other. Everything else uses temp dirs and ephemeral ports and runs in parallel. Without xdist the
# marker does nothing. Add a module (file name) or a test (function name) here when it needs the same.
SERIAL_MODULES = {
    'test_resident.py',          # real supervisor + agent processes, ports 47200-47299 / 47600+, 15 s waits
    'test_daemon_restart.py',    # real `brickyard.daemon run` processes, run.lock takeover, timing
}
SERIAL_TESTS = {
    'test_restart_a_real_console',   # test_console_ux.py: a real `brickyard.ui` process restarted
}


def pytest_configure(config):
    config.addinivalue_line('markers', 'always: a complete flow or a fault that set off an automatic rollback; the merge train '
                            'runs it whatever changed (precheck.always_tests, R19888-4)')
    config.addinivalue_line('markers', 'xdist_group(name): run in one pytest-xdist worker (--dist loadgroup)')


# R9588: a session that passes records what ran against the worktree's content (precheck.record_run: a tree id,
# R10301); the merge train leaves out what passed on exactly that content. Only when the code under
# test is this checkout's src (a plugin given with -p may have imported another brickyard before the path was set
# above) and nothing was filtered out; on the xdist controller only (it gets every worker's reports).
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUN = {}


def _same_checkout():
    import brickyard
    here = os.path.normcase(os.path.realpath(os.path.join(_REPO, 'src')))
    return os.path.normcase(os.path.realpath(brickyard.__file__)).startswith(here + os.sep)


def _filtered(config):
    opt = lambda name: config.getoption(name, None)   # noqa: E731
    return bool(opt('keyword') or opt('markexpr') or opt('deselect') or opt('lf'))


def pytest_sessionstart(session):
    _RUN.clear()
    if hasattr(session.config, 'workerinput') or _filtered(session.config):
        return
    try:
        if not _same_checkout():
            return
        from brickyard import precheck
        fp = precheck.fingerprint(_REPO)
    except Exception:
        return
    if fp:
        _RUN.update(fp=fp, nodes=set(), dropped=set())


def pytest_deselected(items):
    if _RUN:
        _RUN['dropped'].update(str(i.path) for i in items)


def pytest_runtest_logreport(report):
    if _RUN:
        _RUN['nodes'].add(report.nodeid)


def _rel(path):
    return os.path.relpath(os.path.abspath(path), _REPO).replace(os.sep, '/')


def end_test_procs(d=None, own=None):
    """R18800: end every process recorded in this session's folder (BRICKYARD_TEST_PROCS) that still runs (same pid,
    creation time and exe), then remove the folder. Only the session that made the folder does it."""
    d = d or os.environ.get('BRICKYARD_TEST_PROCS')
    if not (_OWN_PROCS if own is None else own) or not d or not os.path.isdir(d):
        return []
    import json
    import shutil
    from brickyard.procs import same_process
    ended = []
    for fn in sorted(os.listdir(d)):
        try:
            with open(os.path.join(d, fn), encoding='utf-8') as fh:
                rec = json.load(fh)
            pid = int(rec['pid'])
            if pid != os.getpid() and same_process(pid, rec.get('ctime'), rec.get('exe')):
                os.kill(pid, 15)
                ended.append(pid)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    shutil.rmtree(d, ignore_errors=True)
    return ended


def pytest_sessionfinish(session, exitstatus):
    if not hasattr(session.config, 'workerinput'):
        end_test_procs()
    if not _RUN or exitstatus != 0 or not _RUN['nodes']:
        return
    cfg = session.config
    root, here = str(cfg.rootpath), str(cfg.invocation_params.dir)
    dropped = {_rel(p) for p in _RUN['dropped']}
    nodes = {_rel(os.path.join(root, n.split('::', 1)[0])) + ('::' + n.split('::', 1)[1] if '::' in n else '')
             for n in _RUN['nodes']}
    whole = [_rel(os.path.join(here, a)) for a in cfg.args if '::' not in a]   # files / dirs given as a whole
    files = set()
    for n in nodes:
        f = n.split('::', 1)[0]
        if f not in dropped and f.startswith('tests/') and any(w in ('.', '') or f == w or f.startswith(w + '/')
                                                               for w in whole):
            files.add(f)
    try:
        from brickyard import precheck
        precheck.record_run(_REPO, _RUN['fp'], files, nodes)
    except Exception:
        pass


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.name in SERIAL_MODULES or getattr(item, 'originalname', item.name) in SERIAL_TESTS:
            item.add_marker(pytest.mark.xdist_group('serial'))
