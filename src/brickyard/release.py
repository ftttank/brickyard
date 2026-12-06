"""Which brickyard copy this machine runs (R8698-2).

The machine-wide config (~/.config/brickyard/config.toml) may name a run copy in `[release]`:

    [release]
    path = ".../code/brickyard-stable"              # a clone of the published repo
    python = ".../brickyard-stable/.venv/Scripts/python.exe"   # its own venv: pip install -e ".[test]"
                                                     # (the merge queue runs the suite with this Python)

Then every process brickyard starts on its own -- the daemon's successor on a self-restart, the watchdog's
(re)starts, the console restart, the watchdog scheduled task -- runs that copy, not the checkout the starting
process happens to be loaded from (the private dev repo, where changes are made and merged). Without the
section, or when its python is missing, everything stays as it was: the current interpreter and source.

The global file is read directly, not $AB_CONFIG: that one is an adapter's identity config for agent sessions.
"""
import os
import sys

from . import legacy

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the src/ this code is loaded from
ENV = 'AB_RELEASE'   # 'off' = no run copy (the test suite sets it); a path = read [release] from that toml file


def _section(path=None):
    env = os.environ.get(ENV)
    if path is None and env == 'off':
        return {}
    p = path or env or legacy.config_path('config.toml')
    if not (tomllib and os.path.isfile(p)):
        return {}
    try:
        with open(p, 'rb') as fh:
            sec = tomllib.load(fh).get('release')
    except (OSError, ValueError):
        return {}
    return sec if isinstance(sec, dict) else {}


def target(path=None, isfile=os.path.isfile):
    """-> {'path', 'python', 'src'} of the configured run copy, or None (no [release], or its python is gone)."""
    sec = _section(path)
    root, py = sec.get('path'), sec.get('python')
    if not (isinstance(root, str) and isinstance(py, str) and root and py and isfile(py)):
        return None
    return {'path': os.path.normpath(root), 'python': os.path.normpath(py),
            'src': os.path.normpath(os.path.join(root, 'src'))}


def python(gui=False, path=None, isfile=os.path.isfile):
    """The interpreter to start brickyard processes with: the run copy's (pythonw.exe next to it when `gui`
    and it exists), else this one."""
    t = target(path, isfile)
    exe = t['python'] if t else sys.executable
    if gui:
        w = os.path.join(os.path.dirname(exe), 'pythonw.exe')
        if os.name == 'nt' and isfile(w):
            return w
    return exe


def src_dir(path=None, isfile=os.path.isfile):
    t = target(path, isfile)
    return t['src'] if t else SRC_DIR


def elsewhere(path=None, isfile=os.path.isfile, here=SRC_DIR):
    """-> True when a run copy is configured and this code is not loaded from it."""
    t = target(path, isfile)
    return bool(t) and os.path.normcase(os.path.normpath(here)) != os.path.normcase(t['src'])


def retarget(rec, path=None, isfile=os.path.isfile):
    """A start record ({argv, pythonpath, ...}: daemon.json / console.json) -> a copy that runs the run copy.
    Only `python[w] -m brickyard...` argvs are touched; the window kind (python / pythonw) is kept. Unchanged
    when there is no run copy."""
    t = target(path, isfile)
    argv = list((rec or {}).get('argv') or [])
    if not t or len(argv) < 3 or argv[1] != '-m' or not str(argv[2]).startswith('brickyard'):
        return rec
    gui = os.path.basename(str(argv[0])).lower().startswith('pythonw')
    w = os.path.join(os.path.dirname(t['python']), 'pythonw.exe')
    argv[0] = w if gui and isfile(w) else t['python']
    out = dict(rec, argv=argv, pythonpath=t['src'])
    # `python -m` puts the working directory first on sys.path: a cwd that holds a brickyard package (records
    # started from the dev checkout's src/) would load that copy whatever the interpreter
    cwd = rec.get('cwd')
    if cwd and isfile(os.path.join(cwd, 'brickyard', '__init__.py')):
        out['cwd'] = t['src']
    return out
