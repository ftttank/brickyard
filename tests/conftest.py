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

import pytest

for _k in [k for k in os.environ if k.startswith('AB_')] + ['PYTHONPATH', 'CONTEXT_GUARD_WINDOW']:
    os.environ.pop(_k, None)
os.environ['PYTHONIOENCODING'] = 'utf-8'
os.environ['AB_MEMORY_SNAPSHOT'] = '0'   # R1172: no daemon tick in a test snapshots the real ~/.claude/projects
os.environ['AB_GLOBAL_POLICY'] = 'off'   # R3122: no test reads the user's ~/.config/brickyard/policy.json
os.environ['AB_ACCOUNTS'] = 'off'        # R478: nor the user's ~/.config/brickyard/accounts.json
os.environ['AB_RELEASE'] = 'off'         # R8698-2: nor its [release] run copy (processes start from this checkout)


@pytest.fixture(autouse=True)
def _own_policy_file(tmp_path, monkeypatch):
    """R4805: the policy lives in one file only (no `<family>/policy.json`), so each test gets its own empty one
    (not created until a test writes it; tests/polfile.py writes a family's section). Restored after the test."""
    monkeypatch.setenv('AB_GLOBAL_POLICY', str(tmp_path / 'ab_policy.json'))


def _sync_stdin_handle():
    if os.name != 'nt':
        return
    import _winapi
    import ctypes
    import msvcrt
    try:
        h = msvcrt.get_osfhandle(0)
    except OSError:
        return
    ctypes.windll.kernel32.SetStdHandle(_winapi.STD_INPUT_HANDLE, ctypes.c_void_p(h))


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
    'test_procs.py',             # real child processes (sleep 60) found and killed by pid
}
SERIAL_TESTS = {
    'test_restart_a_real_console',   # test_console_ux.py: a real `brickyard.ui` process restarted
}


def pytest_configure(config):
    config.addinivalue_line('markers', 'xdist_group(name): run in one pytest-xdist worker (--dist loadgroup)')


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.name in SERIAL_MODULES or getattr(item, 'originalname', item.name) in SERIAL_TESTS:
            item.add_marker(pytest.mark.xdist_group('serial'))
