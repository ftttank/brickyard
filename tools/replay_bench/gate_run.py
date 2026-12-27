"""The gate command every arm lands through: `python gate_run.py <suite.json>` in the checkout to test.

A file of its own so that the trial family's merge queue runs exactly this and does not pick a part of the suite, as it
does for a plain test command (mergequeue: only related tests)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import grade  # noqa: E402


def main(argv):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    with open(argv[0], encoding='utf-8') as fh:
        s = json.load(fh)
    g = grade.run_gate(os.getcwd(), s['suite'], s.get('env'), s['scratch'])
    if g['flaky']:
        with open(argv[0] + '.flaky', 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(g['flaky']) + '\n')
    print(g['out'])
    return 0 if g['ok'] else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
