"""pytest plugin (-p nodelog): one JSON line per test phase to $RB_NODELOG.<pid> (one file per
process: appends of several processes to one file mix on Windows), plus where the package under test was
imported from, so a caller can tell that the checkout's own src was tested and not an installed copy."""
import json
import os
import sys


def _write(row):
    with open(f"{os.environ['RB_NODELOG']}.{os.getpid()}", 'a', encoding='utf-8') as f:
        f.write(json.dumps(row) + '\n')


class _Log:
    def pytest_runtest_logreport(self, report):       # under xdist: the controller gets every worker's reports
        _write({'node': report.nodeid, 'when': report.when, 'outcome': report.outcome})

    def pytest_collectreport(self, report):
        if report.failed:
            _write({'collect_error': report.nodeid})

    def pytest_sessionfinish(self, exitstatus):       # absent = the run was cut off: no result at all
        _write({'finished': int(exitstatus)})


def pytest_configure(config):
    if not hasattr(config, 'workerinput'):
        config.pluginmanager.register(_Log(), 'rb-nodelog')


def pytest_sessionfinish(session):
    src = os.path.join(str(session.config.rootpath), 'src')      # the packages of the checkout, whatever their name
    for name in os.listdir(src) if os.path.isdir(src) else ():
        mod = sys.modules.get(name)
        if mod is not None and getattr(mod, '__file__', None):
            _write({'src': mod.__file__})
