"""One way to restart brickyard's long-lived processes (R10306-4): the daemon, the console and a member's executor.

`python -m brickyard.daemon run`, `python -m brickyard.ui` (serving) and `python -m brickyard.daemon executor
--member` (R14574: a member's machine; `python -m brickyard.runner run` starts the same, memberhome.supervise) are
each a small launcher. It starts the program proper as a child process and waits for it. A child that wants to run
newer code exits with RESTART; the launcher then starts a fresh child, the command worked out again (the configured
run copy, the member's code clone), so the new code is what loads. A crash on a version that has not worked here yet:
the child is started again, after rollback.FAILS of them on the last good version (R19954, rollback.py: `guard`). Any
other exit code ends the launcher with that code (a crash is left to the machine's watchdog, daemon/watchdog.py, R14498:
it restarts the daemon, console, board service and every executor of this machine, an executor at most CRASH_LIMIT
times in a row; or a container's restart policy).

One at a time: the launcher holds a lock file for its whole life, and it starts the next child only after the
previous one exited, so there is never a hand-over between two live copies. The launcher's own code is what was on
disk when it started and never changes under it, so it is kept small.

The child learns it runs under a launcher from ENV (= the launcher's pid); `child_of()` takes the variable out of
the environment, so the processes the child starts (instances, tests) do not inherit it.
"""
import os
import subprocess
import sys

from . import rollback
from .lock import FileLock, LockTimeout

RESTART = 75            # the child's exit code asking its launcher to start it again on the new code
BUSY = 3                # another launcher of the same program holds the lock
NOT_CODE = 4            # the child could not start or go on for a reason outside its code (a port taken, no host)
BACK = 78               # the child's ticks fail on a new version: it put the copy back, start it on that (R19954)
QUIET = (0, BUSY, NOT_CODE, 5, 0xC000013A, 0x40010004, -2, -9, -15)     # no fault of the version: stopped, Ctrl-C,
#                         logged off, a signal; 5: the board service is not there
ENV = 'BRICKYARD_LAUNCHER'
COPY_ENV = 'BRICKYARD_COPY'     # '<commit>|<checkout>' the child runs ('': none); absent: a launcher from before R19954
COPY = None             # in the child: {'sha', 'path'} of it (child_of)
OLD = False             # in the child: its launcher is from before R19954 and cannot go back (renew)
LOCK_WAIT = 10.0        # s: a launcher whose child was just stopped may take this long to exit


def child_of(environ=None):
    """In the child: -> the launcher's pid (int; 0 when the value is not a number) or None when this process was not
    started by a launcher. Removes the variable, so nothing this process starts sees it."""
    global COPY, OLD
    env = os.environ if environ is None else environ
    v, copy = env.pop(ENV, None), env.pop(COPY_ENV, None)
    if v is None:
        return None
    if environ is None:
        sha, _, path = (copy or '').partition('|')
        COPY, OLD = {'sha': sha, 'path': path} if sha and path else None, copy is None
        note_for_tests(os.getpid())
    try:
        return int(v)
    except ValueError:
        return 0


# R18800: a test session (tests/conftest.py) names a folder here; every launcher and launched child started under it
# writes {pid, ctime, exe} there, and the session ends the ones still running when it finishes (a test that failed
# or was cut off before its teardown left board services and consoles running for days).
TEST_PROCS_ENV = 'BRICKYARD_TEST_PROCS'


def note_for_tests(pid):
    d = os.environ.get(TEST_PROCS_ENV)
    if not d:
        return
    try:
        import json
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f'{pid}.json'), 'w', encoding='utf-8') as fh:
            json.dump(info(pid), fh)
    except Exception:
        pass


FAMILY_LOOK_S = 60.0    # s between two looks of a launched child at the family it serves (watch_family)


def family_gone(fdir):
    """R18800: -> True when family folder `fdir` is no longer there: the folder is gone, or neither its board
    (_board/board.jsonl) nor its task_plan.md is left (a test's temp folder deleted around files still held open)."""
    if not os.path.isdir(fdir):
        return True
    return not (os.path.isfile(os.path.join(fdir, '_board', 'board.jsonl'))
                or os.path.isfile(os.path.join(fdir, 'task_plan.md')))


def watch_family(fdir, stop, every=FAMILY_LOOK_S):
    """R18800: in a launched child (board service, console): a daemon thread that calls stop() once the family it
    serves is gone (family_gone); the child then exits 0 and its launcher with it, instead of serving a deleted
    folder for ever. Nothing when the family is not there at start (nothing to lose). -> the thread or None."""
    import threading
    import time
    if family_gone(fdir):
        return None

    def run():
        while True:
            time.sleep(every)
            try:
                if family_gone(fdir):
                    stop()
                    return
            except Exception:
                pass
    t = threading.Thread(target=run, daemon=True, name='family-watch')
    t.start()
    return t


def info(pid):
    """-> {pid, ctime, exe} of a launcher, for the child's record (same_process checks it later)."""
    from .procs import proc_ctime, proc_exe
    return {'pid': pid, 'ctime': proc_ctime(pid), 'exe': proc_exe(pid)}


SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the src folder this copy runs from


def module_command(module, args, cwd=None, environ=None):
    """-> (argv, env, cwd) of `python -m <module> <args>` on the configured run copy (release.retarget, R8698-2;
    this copy when there is none), its src first on PYTHONPATH and this copy's own src off it."""
    from . import detach, release
    rec = release.retarget({'argv': [sys.executable, '-m', module] + list(args), 'pythonpath': SRC_DIR,
                            'cwd': detach.steady_cwd(cwd or os.getcwd())})
    env = dict(os.environ if environ is None else environ)
    pp = rec.get('pythonpath') or SRC_DIR
    rest = [x for x in (env.get('PYTHONPATH') or '').split(os.pathsep) if x and x not in (pp, SRC_DIR)]
    env['PYTHONPATH'] = os.pathsep.join([pp] + rest)
    return rec['argv'], env, rec.get('cwd') or None


def host_guard(name):
    """-> the rollback.Guard of a launcher of this machine's run copy, None without one."""
    from . import release
    t = release.target()
    return rollback.Guard(t['path'], name, python=t['python']) if t and rollback.is_copy(t['path']) else None


def renew(module, args, log, spawn=None, command=None):
    """R19954: a child whose launcher is from before rollbacks starts a new launcher in its place, detached and on the
    same log, and exits (NOT_CODE); the new one waits for the old one's lock. Only with a run copy (or `command`, a
    member's: memberhome.renew), and never for a launcher somebody watches in a terminal (its output is no file).
    `log`: the program's own, for a child with no output at all (an old launcher under pythonw passed it none).
    -> True: exit now."""
    from . import detach
    log = detach.stdout_path() or (log if sys.stdout is None else None)
    if not OLD or not log or command is None and host_guard('') is None:
        return False
    argv, env, cwd = command or module_command(module, args)
    try:
        pid, how = (spawn or detach.spawn)(argv, log, cwd=cwd, env=env)
    except OSError as e:
        print(f'launcher: could not start a new launcher ({e}); going on under the old one', flush=True)
        return False
    print(f'launcher: replaced by a new one, pid {pid} ({how})', flush=True)
    return True


def running(rec):
    """-> True when the launcher recorded in `rec` (a daemon.json / console.json: its `launcher`) still runs."""
    from .procs import same_process
    la = (rec or {}).get('launcher')
    return bool(isinstance(la, dict) and la.get('pid')) and bool(same_process(la['pid'], la.get('ctime'), la.get('exe')))


def flush():
    for s in (sys.stdout, sys.stderr):
        try:
            s.flush()
        except Exception:
            pass


def _call(argv, env, cwd):
    """Run a child; its output goes to the end of this launcher's log when it has one. The handles are passed, not left
    to be inherited: pythonw.exe does not inherit them, so its child had no output and a crash left no error text. The
    same handles, not the file opened anew: launcher and child then write on from one position (moved to the end first:
    a log just adopted stands at its start)."""
    from . import detach
    std = {}
    if detach.stdout_path():
        os.lseek(1, 0, os.SEEK_END)
        std = {'stdout': 1, 'stderr': 1 if sys.stderr is None else 2}
    return subprocess.call(argv, env=env, cwd=cwd, **std)


def supervise(command, lock_path=None, call=None, out=print, name='launcher', lock_wait=LOCK_WAIT,
              gone=None, guard=None):
    """Run children until one exits with something other than RESTART. -> that exit code (BUSY when another
    launcher holds `lock_path`, 0 on Ctrl-C). `command(n)` -> (argv, env, cwd) of child number n (0, 1, ...): worked
    out again for every child, so it starts the newest code; ENV is added to env here. `gone()` (R18800) -> True:
    what the children serve is gone; no child is started again (-> 0). `guard` (R19954, rollback.Guard): judges a
    child that crashed, and puts the copy it runs from back on its last good version."""
    if call is None:        # a real launcher process (tests of this function pass their own call)
        note_for_tests(os.getpid())
        call = _call
    held = None
    if lock_path:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        try:
            held = FileLock(lock_path, timeout=lock_wait).__enter__()
        except LockTimeout:
            out(f'{name}: another launcher holds {lock_path}; not starting a second one')
            return BUSY
    try:
        n = 0
        while True:
            argv, env, cwd = command(n)
            env = dict(os.environ if env is None else env)
            env[ENV] = str(os.getpid())
            env[COPY_ENV] = guard.starting() if guard is not None else ''
            flush()
            try:
                rc = call(argv, env=env, cwd=cwd)
            except KeyboardInterrupt:
                return 0
            crashed = rc != RESTART
            if crashed and (rc in QUIET or guard is None or not guard.ended(rc, asked=rc == BACK)):
                return rc
            if gone is not None and gone():
                out(f'{name}: what it serves is gone; not starting it again')
                return 0
            n += 1
            out(f'{name}: child exited with {rc}; starting it again' if crashed else
                f'{name}: child exited to run new code; starting it again')
            flush()
    finally:
        if held is not None:
            held.__exit__(None, None, None)
