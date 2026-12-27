"""The gate command every arm lands through: `python gate_run.py <suite.json>` in the checkout to test.

A file of its own so that the trial family's merge queue runs exactly this and does not pick a part of the suite, as it
does for a plain test command (mergequeue: only related tests)."""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import grade  # noqa: E402


def main(argv):
    with open(argv[0], encoding='utf-8') as fh:
        s = json.load(fh)
    cwd = os.getcwd()
    return subprocess.run(grade.gate_cmd(s['suite']), cwd=cwd, env=grade.test_env(cwd, s.get('env'))).returncode


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
