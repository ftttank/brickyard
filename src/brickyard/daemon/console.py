"""Console restarts, carried out by the daemon (board R47 -> R55 -> R74).

An instance can't restart the console itself (its tools are limited, and a board approval is not a tool
permission), so the flow is: someone posts a request to the user with `--type restart-console` (an instance
with `ab post`, or the daemon itself when the console's code changed after it started); the user answers it
in Waiting on you (approve / reject buttons); at its next tick the daemon stops the recorded console process
and starts it again with the same arguments, and reports back on the board.

  _runtime/console.json   written by `python -m brickyard.ui` when it starts:
                          {pid, ctime, started_t, argv, cwd, pythonpath, host, port, url, launcher}
  _runtime/console.log    stdout / stderr of a console the daemon started
  _runtime/console.restart  R10306-4: {pid}, the daemon asking that console to restart

R10306-4: `python -m brickyard.ui` (serving) is a launcher (brickyard/launcher.py) and the console proper its child.
A restart is then the same as the daemon's: the daemon writes console.restart and rings the console (R14211:
wakeup.ring_console; it no longer looks every second), the child stops serving and exits with launcher.RESTART,
and the launcher starts the new code on the same port. A console
without a launcher (started before R10306-4) is stopped and started again as before; it comes back with one.

Only a process whose creation time matches the record is stopped (a reused pid is left alone).
"""
import json
import os
import signal
import sys
import time

from .. import detach
from ..control.common import atomic_write, read_json
from ..procs import CTIME_SLACK, pid_alive, proc_ctime, proc_exe, same_process  # noqa: F401  (CTIME_SLACK re-exported)
from .registry import runtime_dir

TYPE = 'restart-console'
OPTIONS = [{'key': 'approve', 'label': 'Restart the console',
            'desc': 'the daemon stops this console and starts it again with the same arguments'},
           {'key': 'reject', 'label': 'Not now', 'desc': 'nothing happens'}]
PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def record_path(family_dir):
    return os.path.join(runtime_dir(family_dir), 'console.json')


def log_path(family_dir):
    return os.path.join(runtime_dir(family_dir), 'console.log')


def request_path(family_dir):
    return os.path.join(runtime_dir(family_dir), 'console.restart')


def launcher_lock(family_dir):
    return os.path.join(runtime_dir(family_dir), 'console.launcher.lock')


def _without_family_dir(args):
    """The record adds --family-dir itself; a restarted console's argv already has it (it piled up: 3 copies)."""
    out, skip = [], False
    for x in args:
        if skip:
            skip = False
        elif x == '--family-dir':
            skip = True
        elif not x.startswith('--family-dir='):
            out.append(x)
    return out


def write_record(family_dir, args, host, port, url=None, pid=None, now=None, launcher=None):
    """Called by the console at start. `args` = its command-line arguments (without the program); `launcher` =
    the pid of the launcher that started it (R10306-4)."""
    pid = os.getpid() if pid is None else pid
    fdir = os.path.abspath(family_dir)
    rec = {'pid': pid, 'ctime': proc_ctime(pid), 'exe': proc_exe(pid), 'started_t': time.time() if now is None else now,
           'argv': [sys.executable, '-m', 'brickyard.ui'] + _without_family_dir(args) + ['--family-dir', fdir],
           'cwd': detach.steady_cwd(os.getcwd()), 'pythonpath': SRC_DIR, 'host': host, 'port': port, 'url': url}
    if launcher:
        from .. import launcher as la
        rec['launcher'] = la.info(launcher)
    try:                                   # the commit its code is from: `ab wait --commit` checks against it (R331)
        from .loaded import current_head
        rec['head'] = current_head()
    except Exception:
        pass
    if pid == os.getpid():                 # the code it loaded (R397): only those files make it stale
        from .loaded import loaded_files
        rec['modules'] = loaded_files()
    save_record(fdir, rec)
    from .. import wakeup
    wakeup.ring(runtime_dir(fdir))     # R14207: a console (re)start meets `restart:console` waits; wake the daemon
    for d in _sibling_dirs(fdir):      # R14987: and the sibling families' daemons (their clocks.head_token reads
        wakeup.ring(runtime_dir(d), (wakeup.PORT_FILE,))   # this record), instead of their hourly sweep
    return rec


def save_record(family_dir, rec):
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    atomic_write(record_path(family_dir), json.dumps(rec, ensure_ascii=False, indent=1) + '\n')


def restart_asked(family_dir, rec):
    """R14211: in the console process, when it is rung (wakeup.ring_console from `restart` below): -> True once
    console.restart names this console (the request file is removed). Before R14211 a thread looked every second."""
    try:
        if (read_json(request_path(family_dir), None) or {}).get('pid') != rec['pid']:
            return False
    except Exception:
        return False
    try:
        os.remove(request_path(family_dir))
    except OSError:
        pass
    return True


def modules_keeper(family_dir, rec):
    """R14211: in the console process -> a function that adds lazily imported modules to console.json (R397) when
    sys.modules grew since its last call. The console calls it after each request it served and when it is rung
    (what imports a module lazily is a request); before R14211 a thread rewrote the list every 30 seconds."""
    import threading
    seen = [len(sys.modules)]
    lock = threading.Lock()

    def keep():
        n = len(sys.modules)
        if n == seen[0]:
            return
        with lock:
            seen[0] = n
            try:
                from .loaded import refresh_modules
                cur = read_record(family_dir)
                if cur and cur.get('pid') == rec['pid']:   # else a newer console owns the record now
                    refresh_modules(cur, lambda r: save_record(family_dir, r))
            except Exception:
                pass
    return keep


def read_record(family_dir):
    rec = read_json(record_path(family_dir), None)
    return rec if isinstance(rec, dict) and rec.get('pid') else None


def is_running(rec):
    """The recorded console still runs (same pid AND same creation time, so a reused pid doesn't count)."""
    return bool(rec) and same_process(rec.get('pid'), rec.get('ctime'), rec.get('exe'))   # R1196


def _sibling_dirs(family_dir):
    """Board families next to `family_dir` (same parent folder, not `<family>--<workload>` plan dirs), by name."""
    fdir = os.path.abspath(family_dir)
    parent = os.path.dirname(fdir.rstrip('\\/'))
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return []
    out = []
    for n in names:
        d = os.path.join(parent, n)
        if '--' in n or os.path.normcase(d) == os.path.normcase(fdir) or not os.path.isdir(os.path.join(d, '_board')):
            continue
        out.append(d)
    return out


def find_record(family_dir):
    """R60: the console that serves this family. One console process serves its home family and the sibling
    families next to it (R1537), but writes console.json into its home family only; a sibling family's daemon
    that read just its own record never saw a console, so its `restart:console` waits never settled and it never
    restarted a stale console. -> the own record when that console runs, else a running console recorded in a
    sibling family (with `home` = that family's dir), else the own record (maybe not running) or None."""
    own = read_record(family_dir)
    if own and is_running(own):
        return own
    for d in _sibling_dirs(family_dir):
        rec = read_record(d)
        if rec and is_running(rec):
            return dict(rec, home=os.path.abspath(d))
    return own


def home_of(family_dir, rec):
    """The family dir whose console.json holds `rec` (find_record's `home`, else `family_dir` itself)."""
    return (rec or {}).get('home') or os.path.abspath(family_dir)


def restarter(family_dir, rec, daemon_alive=None):
    """R60: which family's daemon restarts the shared console `rec`, so two daemons never restart it at once:
    its home family's daemon while that runs, else the first sibling family (by name) whose daemon runs.
    -> that family dir, or None when no daemon runs. `daemon_alive(dir)` -> bool (tests swap it)."""
    if daemon_alive is None:
        from . import selfrestart

        def daemon_alive(d):
            r = selfrestart.read_record(d)
            return bool(r) and same_process(r.get('pid'), r.get('ctime'), r.get('exe'))
    home = home_of(family_dir, rec)
    for d in [home] + _sibling_dirs(home):
        try:
            if daemon_alive(d):
                return os.path.abspath(d)
        except Exception:
            continue
    return None


def restarts_here(family_dir, rec, daemon_alive=None):
    """-> True when this family's daemon is the one that restarts console `rec` (see restarter). A console
    recorded in this family is always restarted here (the daemon asking is running, so it is the restarter or
    the home daemon is)."""
    if not rec.get('home'):
        return True
    who = restarter(family_dir, rec, daemon_alive)
    return who is None or os.path.normcase(who) == os.path.normcase(os.path.abspath(family_dir))


def code_mtime(root=PKG_DIR):
    """Newest modification time of the Python code the console has loaded (the whole brickyard package: the
    console imports daemon/ and control/ too). Not ui/static: the server reads those files from disk on every
    request, so a page reload is enough and a restart would be noise (board R282)."""
    best = 0.0
    for d, _, files in os.walk(root):
        if '__pycache__' in d:
            continue
        for f in files:
            if f.endswith('.py'):
                try:
                    best = max(best, os.path.getmtime(os.path.join(d, f)))
                except OSError:
                    pass
    return best


def code_newer(rec, root=PKG_DIR):
    """-> True when the console's code changed after the recorded console started. With a module list in the
    record (R397) only the files it loaded count; without one, the whole package (R282)."""
    from .loaded import changed_files
    ch = changed_files(rec, root)
    if ch is not None:
        return bool(ch)
    start = (rec or {}).get('ctime') or (rec or {}).get('started_t')
    return bool(start) and code_mtime(root) > start + 1


def changed(rec, root=PKG_DIR):
    """-> [(file, mtime)] that make the recorded console stale, newest first ([] = up to date). A record without a
    module list (a console from before R397) is stale when anything in the package changed."""
    from .loaded import changed_files
    ch = changed_files(rec, root)
    if ch is not None:
        return ch
    start = (rec or {}).get('ctime') or (rec or {}).get('started_t')
    m = code_mtime(root)
    return [('brickyard/**.py', m)] if start and m > start + 1 else []


def _stop(pid, wait_s):
    try:
        os.kill(pid, signal.SIGTERM)   # Windows: TerminateProcess
    except OSError:
        pass
    end = time.time() + wait_s
    while time.time() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.1)
    return not pid_alive(pid)


def _spawn(rec, family_dir):
    from .. import release
    rec = release.retarget(rec)            # R8698-2: the restarted console runs the configured run copy
    env = dict(os.environ)
    pp = rec.get('pythonpath')
    if pp:
        rest = [x for x in (env.get('PYTHONPATH') or '').split(os.pathsep) if x and x not in (pp, SRC_DIR)]
        env['PYTHONPATH'] = os.pathsep.join([pp] + rest)   # R8698-2: not this process's own src as well
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    with open(log_path(family_dir), 'a', encoding='utf-8') as log:
        log.write(f'\n--- {time.strftime("%Y-%m-%d %H:%M:%S")} restart: {rec["argv"]}\n')
    # outside the daemon's tree and job (R464): the console must not end with whatever started the daemon
    pid, _how = detach.spawn(rec['argv'], log_path(family_dir), cwd=rec.get('cwd') or None, env=env)
    return pid


def restart(family_dir, wait_s=10.0, stop=_stop, spawn=_spawn):
    """Stop the recorded console (if it still runs) and start it again. -> (ok, message)."""
    rec = read_record(family_dir)
    if not rec or not rec.get('argv'):
        return False, 'no console record (_runtime/console.json): start the console once with python -m brickyard.ui'
    old = rec['pid']
    from .. import launcher
    if is_running(rec) and launcher.running(rec):     # R10306-4: the console exits, its launcher starts the new code
        atomic_write(request_path(family_dir), json.dumps({'pid': old}) + '\n')
        from .. import wakeup
        wakeup.ring_console(runtime_dir(family_dir))   # R14211: it looks when rung (one from before looks every 1 s)
        end = time.time() + wait_s + 5
        while time.time() < end:
            cur = read_record(family_dir)
            if cur and cur.get('pid') != old:
                return True, (f'console restarted by its launcher (pid {rec["launcher"]["pid"]}): pid {old} exited, '
                              f'now pid {cur["pid"]} at {cur.get("url") or rec.get("url") or "?"}')
            if not launcher.running(rec):
                return False, f'console pid {old} was asked to restart and its launcher ended: see _runtime/console.log'
            time.sleep(0.2)
        return False, f'console pid {old} was asked to restart; no new console reported within {wait_s + 5:.0f}s'
    if is_running(rec):
        if not stop(old, wait_s):
            return False, f'console pid {old} did not stop within {wait_s:.0f}s; nothing started'
        how = f'stopped pid {old}'
    else:
        how = f'pid {old} was not running'
    try:
        new = spawn(rec, family_dir)
    except Exception as e:
        return False, f'{how}; starting it again failed: {e}'
    end = time.time() + wait_s
    while time.time() < end:   # the new console rewrites the record once it listens (`new` is its launcher)
        cur = read_record(family_dir)
        if cur and new in (cur.get('pid'), (cur.get('launcher') or {}).get('pid')):
            new = cur['pid']
            return True, f'console restarted: {how}, now pid {new} at {cur.get("url") or rec.get("url") or "?"}'
        if not pid_alive(new):
            return False, f'{how}; the new console (pid {new}) exited at once: see _runtime/console.log'
        time.sleep(0.2)
    return True, f'{how}; started pid {new} (it has not reported yet: see _runtime/console.log)'
