"""R15025: a pytest plugin the merge train loads (`-p brickyard.testlimit`, mergequeue.with_limit): one test
(setup, call and teardown together) that runs longer than BRICKYARD_TEST_LIMIT seconds is stopped and named.

Without it a test that never returns held the whole run until the train's 7200 s cap killed it, and the card
said only "timed out" with no test name (R14903). On expiry it writes `[test limit] <node id> ran over <n>s`
and every thread's stack to the real stderr (dup'd before pytest's capture takes fd 2), then ends the process
with os._exit: a blocked thread cannot be interrupted from Python, so the process is the unit that can be
stopped (the "thread" method of pytest-timeout works the same way; this repo's core takes no dependencies).
Under pytest-xdist the stopped process is a worker: xdist reports "worker 'gwN' crashed while running '<node id>'"
as a failure of that test (the FAILED line names it; the worker's own `[test limit]` line goes into the
controller's capture and is not shown), and R15510/R15470 make that end the whole run: pytest_configure sets
xdist's --max-worker-restart to 0, so xdist shuts the other workers down after their current test instead of
starting a new worker and running on (that replaced worker kept a hung train going to its whole-run
cap). R15486 adds pytest_testnodedown, in the controller: at that first node down it shuts the session down
before xdist re-queues the dead worker's work. Left to xdist, the train's --dist loadgroup put the dead worker's
whole group back, the hung test with it, on another worker: the hung test hung again, 600 s at a time, until
the 7200 s cap (R15317). Without xdist the run ends there; mergequeue.limit_names reads the name from the line.
Test code itself sets no limits (knowledge timing-tests-under-full-suite): this is the train's backstop, far
above any normal test's run time.
"""
import faulthandler
import os
import threading

import pytest

from .prompttext import texts

TEXT = texts(__file__)
ENV = 'BRICKYARD_TEST_LIMIT'
MARK = '[test limit]'
EXIT_CODE = 3           # pytest's "internal error": the run did not finish
_err = {'fd': None}


def limit():
    """The limit in seconds from BRICKYARD_TEST_LIMIT, 0 = none."""
    try:
        return max(float(os.environ.get(ENV) or 0), 0.0)
    except ValueError:
        return 0.0


def pytest_configure(config):
    # runs before xdist's own (trylast) pytest_configure builds its DSession, which reads this option
    if limit() and not hasattr(config, 'workerinput') and hasattr(config.option, 'maxworkerrestart'):
        config.option.maxworkerrestart = '0'
    if limit() and _err['fd'] is None:
        try:
            _err['fd'] = os.dup(2)      # before pytest's fd capture redirects 2 into a temp file
        except OSError:
            pass


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """R15486, xdist controller: a worker died (this plugin stopped it, or it crashed): the run is failed, end it
    now, before xdist hands the dead worker's tests, the hung one among them, to the others."""
    if not error or not limit():
        return
    ds = node.config.pluginmanager.getplugin('dsession')
    if ds is not None:
        ds.triggershutdown()


def _expire(nodeid, secs):
    fd = _err['fd'] if _err['fd'] is not None else 2
    try:
        os.write(fd, TEXT('over.stacks', mark=MARK, nodeid=nodeid, secs=f'{secs:g}').encode('utf-8', 'replace'))
        faulthandler.dump_traceback(file=fd, all_threads=True)
        os.write(fd, TEXT('over', mark=MARK, nodeid=nodeid, secs=f'{secs:g}').encode('utf-8', 'replace'))
    finally:
        os._exit(EXIT_CODE)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    secs = limit()
    if not secs:
        yield
        return
    t = threading.Timer(secs, _expire, (item.nodeid, secs))
    t.daemon = True
    t.start()
    try:
        yield
    finally:
        t.cancel()
