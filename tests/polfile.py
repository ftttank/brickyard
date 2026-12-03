"""Test helper (R4805): a family's policy is the `families.<folder name>` section of the one policy file
(AB_GLOBAL_POLICY; conftest gives each test its own). What tests used to write to `<family>/policy.json`."""
import json
import os

from brickyard.daemon.policy import family_name, global_policy_path


def _read(p):
    try:
        with open(p, encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}


def write_policy(family_dir, raw):
    """Replace the family's section with `raw` (a dict) in the test's policy file. -> the file path."""
    p = global_policy_path()
    assert p, 'AB_GLOBAL_POLICY is off: no policy file to write'
    glob = _read(p)
    glob.setdefault('families', {})[family_name(family_dir)] = raw
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        json.dump(glob, fh, indent=2)
    return p


def read_policy(family_dir):
    """The family's section of the test's policy file ({} when none)."""
    p = global_policy_path()
    return ((_read(p).get('families') or {}).get(family_name(family_dir)) or {}) if p else {}
