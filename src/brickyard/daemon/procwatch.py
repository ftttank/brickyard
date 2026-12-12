"""R14207 (R14137-3, R14145 Q7a): the daemon learns at once that an instance's process ended, instead of at the
next safety-net sweep (it was 5 minutes, now an hour).

After each gated tick `watch(pids, on_exit)` makes sure one waiter thread blocks on the exit of every pid the
registry's live instances run as (a resident supervisor and its agent child; a per-turn process). The wait is the
operating system's own exit notification, not a poll: Windows `WaitForSingleObject` on a SYNCHRONIZE handle, Linux
`pidfd_open` + `select`, macOS/BSD a kqueue NOTE_EXIT. The daemon need not be the parent (a resident supervisor
outlives a daemon restart). When a process ends, `on_exit()` runs once for it; the daemon passes one that advances
the turn token (resident.write_turn_poke), so the next tick sees a turn event and checks that instance's health,
exactly as when a supervisor ends a turn itself. A platform without such a notification watches nothing (the
sweep still covers it).

A pid is identified with its creation time when the registry has one (pid reuse: a different process under the
same number counts as already ended). Each (pid, ctime) fires at most once per daemon process."""
import os
import select
import threading

from ..procs import CTIME_SLACK

_LOCK = threading.Lock()
_WATCHED = {}       # (pid, ctime) -> thread, while it waits
_FIRED = set()      # (pid, ctime) that already fired in this process


def _key(pid, ctime):
    return int(pid), (round(float(ctime), 3) if isinstance(ctime, (int, float)) and not isinstance(ctime, bool)
                      else None)


def watch(pids, on_exit, waiter=None):
    """`pids` = iterable of (pid, ctime-or-None). Starts a waiter for each one not yet watched or fired. ->
    the number of waiters started. `waiter(pid, ctime)` (tests) blocks until that process ended and returns True,
    or returns None when it can not be watched here."""
    waiter = waiter or wait_exit
    n = 0
    for pid, ctime in pids:
        try:
            k = _key(pid, ctime)
        except (TypeError, ValueError):
            continue
        if k[0] <= 0:
            continue
        with _LOCK:
            if k in _WATCHED or k in _FIRED:
                continue
            th = threading.Thread(target=_run, args=(k, ctime, on_exit, waiter), name=f'procwatch-{k[0]}',
                                  daemon=True)
            _WATCHED[k] = th
        th.start()
        n += 1
    return n


def _run(k, ctime, on_exit, waiter):
    try:
        ended = waiter(k[0], ctime)
    except Exception:
        ended = None
    with _LOCK:
        _WATCHED.pop(k, None)
        if ended:
            _FIRED.add(k)
    if ended:
        try:
            on_exit()
        except Exception:
            pass
    else:
        with _LOCK:       # can not be watched here: do not try again every tick
            _FIRED.add(k)


def instance_pids(records):
    """-> [(pid, ctime)] of the live registry records' processes: the handle's pid / supervisor and its child."""
    out = []
    for rec in records:
        h = rec.get('handle') or {}
        if h.get('dry_run'):
            continue
        sup = h.get('supervisor_pid') or h.get('pid')
        if sup:
            out.append((sup, h.get('supervisor_ctime') if h.get('supervisor_pid') else h.get('ctime')))
        if h.get('child_pid'):
            out.append((h['child_pid'], h.get('child_ctime')))
    return out


def wait_exit(pid, ctime=None):
    """Block until process `pid` ended. -> True when it ended (or a different process holds the pid now, or it
    was gone already), None when this platform / process can not be watched."""
    if os.name == 'nt':
        return _wait_nt(pid, ctime)
    if hasattr(os, 'pidfd_open'):
        return _wait_pidfd(pid, ctime)
    if hasattr(select, 'kqueue'):
        return _wait_kqueue(pid, ctime)
    return None


def _same(pid, ctime):
    if ctime is None:
        return True
    from ..procs import proc_ctime
    now = proc_ctime(pid)
    return now is None or abs(now - float(ctime)) <= CTIME_SLACK


def _wait_nt(pid, ctime):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    synchronize, query_limited, infinite, invalid_parameter = 0x00100000, 0x1000, 0xFFFFFFFF, 87
    h = k32.OpenProcess(synchronize | query_limited, False, int(pid))
    if not h:     # no such process: it ended; anything else (access denied): not watchable from here
        return True if ctypes.get_last_error() == invalid_parameter else None
    try:
        if ctime is not None:
            ft = [wintypes.FILETIME() for _ in range(4)]
            if k32.GetProcessTimes(h, *(ctypes.byref(x) for x in ft)):
                v = (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
                if v and abs((v - 116444736000000000) / 1e7 - float(ctime)) > CTIME_SLACK:
                    return True      # another process holds this pid now: ours ended
        return k32.WaitForSingleObject(h, infinite) == 0 or None
    finally:
        k32.CloseHandle(h)


def _wait_pidfd(pid, ctime):
    try:
        fd = os.pidfd_open(int(pid))
    except ProcessLookupError:
        return True
    except OSError:
        return None
    try:
        if not _same(pid, ctime):
            return True
        select.select([fd], [], [])
        return True
    finally:
        os.close(fd)


def _wait_kqueue(pid, ctime):
    kq = select.kqueue()
    try:
        ev = select.kevent(int(pid), filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                           fflags=select.KQ_NOTE_EXIT)
        try:
            kq.control([ev], 0, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return None
        if not _same(pid, ctime):
            return True
        kq.control(None, 1, None)
        return True
    finally:
        kq.close()
