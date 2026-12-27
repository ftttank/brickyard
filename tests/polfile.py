"""Test helper (R4805): a family's policy is the `families.<folder name>` section of the one policy file
(AB_GLOBAL_POLICY; conftest gives each test its own). What tests used to write to `<family>/policy.json`.

R15962: a test run outside pytest (`python -m unittest tests.test_mergequeue`, a file run directly) skips conftest,
so AB_GLOBAL_POLICY was unset and DaemonMergeQueueTest's setUp wrote its `fam` family into the user's real
~/.config/brickyard/policy.json. Importing this helper (every test file that writes a policy does, most through
test_daemon) now points an unset AB_GLOBAL_POLICY at a file of this process's own, and write_policy refuses the
real file whatever the variable says."""
import atexit
import json
import os
import shutil
import tempfile

from brickyard import confdir
from brickyard.daemon.policy import family_name, global_policy_path

if os.environ.get('AB_GLOBAL_POLICY') is None:
    _own = tempfile.mkdtemp(prefix='by-test-policy-')
    atexit.register(shutil.rmtree, _own, ignore_errors=True)
    os.environ['AB_GLOBAL_POLICY'] = os.path.join(_own, 'ab_policy.json')


def _read(p):
    try:
        with open(p, encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}


def _is_real_file(p):
    """`p` is the user's own policy file (~/.config/brickyard/policy.json of the current home)."""
    same = lambda x: os.path.normcase(os.path.realpath(x))   # noqa: E731
    return same(p) == same(confdir.config_path('policy.json'))


def write_policy(family_dir, raw):
    """Replace the family's section with `raw` (a dict) in the test's policy file. -> the file path."""
    p = global_policy_path()
    assert p, 'AB_GLOBAL_POLICY is off: no policy file to write'
    assert not _is_real_file(p), f'a test may not write the real policy file {p} (R15962)'
    glob = _read(p)
    glob.setdefault('families', {})[family_name(family_dir)] = raw
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        json.dump(glob, fh, indent=2)
    return p


