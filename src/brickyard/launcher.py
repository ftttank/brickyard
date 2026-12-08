"""One way to restart brickyard's long-lived processes (R10306-4): the daemon, the console and a member's runner.

`python -m brickyard.daemon run`, `python -m brickyard.ui` (serving) and `python -m brickyard.runner run` are each a
small launcher. It starts the program proper as a child process and waits for it. A child that wants to run newer
code exits with RESTART; the launcher then starts a fresh child, the command worked out again (the configured run
copy, the runner's clone), so the new code is what loads. Any other exit code ends the launcher with that code (a
crash is left to whatever started the launcher: the watchdog, a container's restart policy).

One at a time: the launcher holds a lock file for its whole life, and it starts the next child only after the
previous one exited, so there is never a hand-over between two live copies. The launcher's own code is what was on
disk when it started and never changes under it, so it is kept small.

The child learns it runs under a launcher from ENV (= the launcher's pid); `child_of()` takes the variable out of
the environment, so the processes the child starts (instances, tests) do not inherit it.
"""
import os
import subprocess
import sys

from .lock import FileLock, LockTimeout

RESTART = 75            # the child's exit code asking its launcher to start it again on the new code
BUSY = 3                # another launcher of the same program holds the lock
ENV = 'BRICKYARD_LAUNCHER'
LOCK_WAIT = 10.0        # s: a launcher whose child was just stopped may take this long to exit


def child_of(environ=None):
    """In the child: -> the launcher's pid (int; 0 when the value is not a number) or None when this process was not
    started by a launcher. Removes the variable, so nothing this process starts sees it."""
    env = os.environ if environ is None else environ
    v = env.pop(ENV, None)
    if v is None:
        return None
    try:
        return int(v)
    except ValueError:
        return 0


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


def supervise(command, lock_path=None, call=subprocess.call, out=print, name='launcher', lock_wait=LOCK_WAIT):
    """Run children until one exits with something other than RESTART. -> that exit code (BUSY when another
    launcher holds `lock_path`, 0 on Ctrl-C). `command(n)` -> (argv, env, cwd) of child number n (0, 1, ...): worked
    out again for every child, so it starts the newest code; ENV is added to env here."""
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
            flush()
            try:
                rc = call(argv, env=env, cwd=cwd)
            except KeyboardInterrupt:
                return 0
            if rc != RESTART:
                return rc
            n += 1
            out(f'{name}: child exited to run new code; starting it again')
            flush()
    finally:
        if held is not None:
            held.__exit__(None, None, None)
