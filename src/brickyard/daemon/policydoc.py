"""R7222 (user answer R7185=A): the settings table in docs/daemon.md, made from daemon/policy.py.

Every setting's text lives in policy.py only: POLICY_PANEL (`what`, the console's Policy panel text, plus an
optional `doc` the table adds), FILE_ONLY_DOC (keys the panel does not show) and REMOVED_DOC (keys that are gone).
The table sits between the two marker lines in docs/daemon.md; the rest of that file is written by hand.

    python -m brickyard.daemon.policydoc            # write the table into docs/daemon.md
    python -m brickyard.daemon.policydoc --check    # exit 1 when docs/daemon.md differs (tests/test_policydoc.py)
"""
import argparse
import json
import os
import sys

from . import policy as P

DOC = os.path.join(P.REPO, 'docs', 'daemon.md')
CMD = 'python -m brickyard.daemon.policydoc'
BEGIN = f'<!-- policy-table: generated from src/brickyard/daemon/policy.py by `{CMD}`; do not edit by hand -->'
END = '<!-- /policy-table -->'


def _default(v):
    if v is None:
        return 'empty'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return f'`{v}`'
    if isinstance(v, list):
        return '`[' + ', '.join(str(x) for x in v) + ']`'
    return f'`{json.dumps(v)}`'


def _cell(s):
    return ' '.join(str(s).split()).replace('|', '\\|')


def table():
    """-> the markdown table (no markers), one row per DEFAULT_POLICY key, then the removed keys."""
    rows = ['| Key | Default | Console | Meaning |', '|---|---|---|---|']
    for k, m in P.POLICY_PANEL.items():
        what = m['what'] + (' ' + m['doc'] if m.get('doc') else '')
        where = m['group'] + ('' if m.get('editable', True) else ' (read-only)')
        if m.get('applies') == 'restart':
            what += ' Read when `daemon run` starts.'
        rows.append(f'| `{k}` | {_cell(_default(P.DEFAULT_POLICY.get(k)))} | {_cell(where)} | {_cell(what)} |')
    for k in P.PANEL_HIDDEN:
        default, what = P.FILE_ONLY_DOC[k]
        rows.append(f'| `{k}` | {_cell(default)} | file only | {_cell(what)} |')
    for k, why in P.REMOVED_DOC.items():
        rows.append(f'| (removed) `{k}` | — | — | {_cell(why)} A `{k}` key left in a policy file is ignored. |')
    return '\n'.join(rows) + '\n'


def render(text):
    """`text` (docs/daemon.md) with the part between the markers made again. ValueError without both markers.
    The table takes the file's own line ending: a checkout with core.autocrlf=true has CRLF (R7366)."""
    i, j = text.find('<!-- policy-table'), text.find(END)
    if i < 0 or j < i:
        raise ValueError(f'docs/daemon.md has no {BEGIN!r} ... {END!r} lines')
    nl = '\r\n' if '\r\n' in text else '\n'
    return text[:i] + (BEGIN + '\n' + table()).replace('\n', nl) + text[j:]


def main(argv=None):
    a = argparse.ArgumentParser(prog=CMD, description=__doc__.split('\n')[0])
    a.add_argument('--check', action='store_true', help='only compare; exit 1 when docs/daemon.md differs')
    a.add_argument('--doc', default=DOC, help=argparse.SUPPRESS)
    a = a.parse_args(argv)
    with open(a.doc, encoding='utf-8', newline='') as fh:
        old = fh.read()
    new = render(old)
    if new == old:
        print('docs/daemon.md settings table is up to date')
        return 0
    if a.check:
        print(f'docs/daemon.md settings table differs from src/brickyard/daemon/policy.py: run `{CMD}`')
        return 1
    with open(a.doc, 'w', encoding='utf-8', newline='') as fh:
        fh.write(new)
    print('docs/daemon.md settings table written')
    return 0


if __name__ == '__main__':
    sys.exit(main())
