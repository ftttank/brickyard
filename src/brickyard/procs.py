"""Processes: the OS process table (read-only) and the processes an instance registers with `ab proc`.

Process table: one snapshot of {pid: parent pid, executable name, creation time} read straight from the OS
(Windows: CreateToolhelp32Snapshot via ctypes; Linux: /proc; elsewhere: `ps`). Nothing here signals or
stops a process. Never `os.kill(pid, 0)` on Windows: there, os.kill terminates the process.

Creation times guard against pid reuse: a parent link counts only when the child was created after the
parent, and a registered pid counts as alive only when its creation time still matches the recorded one.

Registrations: `_status/<workload>/<instance>.procs.json`, written by the instance itself (`ab proc add`)
for background processes it starts, so the console can show them under that instance and flag them as
orphaned once the instance has ended:

    {"workload", "instance", "procs": [{"pid", "label", "cmd", "exe", "ctime", "t", "ts",
                                        "keep"?, "on_exit"?, "log"?}]}

R1688: an entry with `keep` (`ab proc add --keep`) is a long-running process on purpose: the console lists
it in its own "long-running" block, never as an orphan; the daemon notices when it is gone and posts a
card (daemon.core.Tick.kept_procs).
"""
import json
import os
import subprocess
import sys

from .board import _safe, atomic_write

CTIME_SLACK = 2.0          # seconds of clock jitter tolerated when comparing creation times
PROCS_SUFFIX = '.procs.json'


# ---------------------------------------------------------------- liveness of a single pid
def pid_alive(pid):
    """-> True / False, or None when the pid is missing or not a number."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == 'nt':
        return _alive_nt(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True   # exists, owned by someone else
    except OSError:
        return False
    return True


def _k32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    return k32


_QUERY_LIMITED = 0x1000


def _alive_nt(pid):
    import ctypes
    from ctypes import wintypes
    k32 = _k32()
    still_active, access_denied = 259, 5
    h = k32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not h:
        return ctypes.get_last_error() == access_denied   # exists but not ours to query
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return True
        return code.value == still_active
    finally:
        k32.CloseHandle(h)


def proc_ctime(pid):
    """Creation time of a running process (epoch seconds), or None when unknown / not running."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == 'nt':
        return _ctime_nt(pid)
    if os.path.isdir('/proc'):
        return _ctime_linux(pid)
    return None


def _ctime_nt(pid):
    import ctypes
    from ctypes import wintypes
    k32 = _k32()
    h = k32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not h:
        return None
    try:
        ft = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(h, *(ctypes.byref(x) for x in ft)):
            return None
        v = (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
        return (v - 116444736000000000) / 1e7 if v else None
    finally:
        k32.CloseHandle(h)


def proc_exe(pid):
    """Executable name (basename) of a running process, or None when unknown / not ours to query."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == 'nt':
        return _exe_nt(pid)
    if os.path.isdir('/proc'):
        st = _stat_linux(pid)
        return st[1] if st else None
    return None


def _exe_nt(pid):
    import ctypes
    from ctypes import wintypes
    k32 = _k32()
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    h = k32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return None
        return os.path.basename(buf.value[:n.value]) or None
    finally:
        k32.CloseHandle(h)


_COMM_LEN = 15   # Linux truncates /proc/<pid>/stat's comm to 15 characters


def same_exe(a, b):
    """Do two executable names (basenames or paths) name the same program? Unknown on either side: True."""
    if not a or not b:
        return True
    a = os.path.basename(str(a).replace('\\', '/')).lower()
    b = os.path.basename(str(b).replace('\\', '/')).lower()
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= _COMM_LEN and long_.startswith(short)


_CTIME_OK = None


def ctimes_readable():
    """Can this platform read process creation times at all (it can for our own process)? Where it can, a
    pid whose creation time can't be read is not a process we started (R1196): on Windows our own
    processes (same user) always open with PROCESS_QUERY_LIMITED_INFORMATION; a SYSTEM service that reused
    the pid doesn't."""
    global _CTIME_OK
    if _CTIME_OK is None:
        _CTIME_OK = proc_ctime(os.getpid()) is not None
    return _CTIME_OK


def same_process(pid, ctime=None, exe=None, alive_fn=None, ctime_fn=None, exe_fn=None):
    """Is `pid` running AND still the process that was recorded with this creation time / executable?
    The one rule for every "is it still alive" check that starts from a recorded pid (R1196):
      - the pid isn't running: False;
      - a recorded `ctime` that differs from the pid's: False (pid reused);
      - a recorded `ctime` but the pid's can't be read (on a platform that reads them): False — ours are
        always readable, so this one belongs to someone else (e.g. a SYSTEM svchost.exe);
      - a recorded `exe` that differs from the pid's executable: False (agent.exe != svchost.exe).
    Nothing recorded: plain liveness."""
    alive_fn = alive_fn or pid_alive
    if not pid or not alive_fn(pid):
        return False
    if ctime is not None:
        got = (ctime_fn or proc_ctime)(pid)
        if got is None:
            if ctime_fn is not None or ctimes_readable():
                return False
        else:
            try:
                if abs(got - float(ctime)) > CTIME_SLACK:
                    return False
            except (TypeError, ValueError):
                pass
    if exe:
        if not same_exe(exe, (exe_fn or proc_exe)(pid)):
            return False
    return True


_BTIME = None


def _boot_time():
    global _BTIME
    if _BTIME is None:
        try:
            with open('/proc/stat') as fh:
                _BTIME = next(float(x.split()[1]) for x in fh if x.startswith('btime'))
        except (OSError, StopIteration, ValueError):
            _BTIME = 0.0
    return _BTIME


def _stat_linux(pid):
    """-> (ppid, comm, ctime) from /proc/<pid>/stat, or None."""
    try:
        with open(f'/proc/{pid}/stat', 'rb') as fh:
            raw = fh.read().decode('utf-8', 'replace')
    except OSError:
        return None
    lp, rp = raw.find('('), raw.rfind(')')
    if lp < 0 or rp < 0:
        return None
    rest = raw[rp + 2:].split()
    try:
        ppid = int(rest[1])
        start = int(rest[19]) / os.sysconf('SC_CLK_TCK')
    except (IndexError, ValueError, OSError):
        return None
    bt = _boot_time()
    return ppid, raw[lp + 1:rp], (bt + start) if bt else None


def _ctime_linux(pid):
    st = _stat_linux(pid)
    return st[2] if st else None


# ---------------------------------------------------------------- the process table
def read_os_rows():
    """-> [{pid, ppid, exe, ctime?}] for every process the OS shows. Raises OSError when it can't."""
    if os.name == 'nt':
        return _rows_nt()
    if os.path.isdir('/proc') and sys.platform.startswith('linux'):
        return _rows_linux()
    return _rows_ps()


def _rows_nt():
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                    ('th32DefaultHeapID', ctypes.c_size_t), ('th32ModuleID', wintypes.DWORD),
                    ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                    ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                    ('szExeFile', ctypes.c_wchar * 260)]

    k32 = _k32()
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError(f'CreateToolhelp32Snapshot failed ({ctypes.get_last_error()})')
    rows = []
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            rows.append({'pid': int(e.th32ProcessID), 'ppid': int(e.th32ParentProcessID), 'exe': e.szExeFile})
            ok = k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        k32.CloseHandle(snap)
    return rows   # creation times are read lazily (one OpenProcess each), only for pids that matter


def _rows_linux():
    rows = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        st = _stat_linux(int(name))
        if st:
            rows.append({'pid': int(name), 'ppid': st[0], 'exe': st[1], 'ctime': st[2]})
    return rows


def _rows_ps():
    from .winproc import quiet_kw as _quiet_kw
    try:
        out = subprocess.run(['ps', '-axo', 'pid=,ppid=,comm='], capture_output=True, text=True, timeout=5,
                             **_quiet_kw()).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise OSError(f'ps: {e}') from None
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            exe = os.path.basename(parts[2].strip()) if len(parts) > 2 else ''
            rows.append({'pid': int(parts[0]), 'ppid': int(parts[1]), 'exe': exe, 'ctime': None})
    return rows


class ProcTable:
    """One snapshot of the process table. `rows` = [{pid, ppid, exe, ctime?}]; a row without a `ctime` key
    has its creation time looked up lazily with `ctime_fn` (None: unknown)."""

    def __init__(self, rows=(), ctime_fn=None, error=None, ctimes_readable=True):
        self.rows = {}
        self.kids = {}
        self.ctime_fn = ctime_fn
        self.error = error
        self.ctimes_readable = ctimes_readable   # False where the OS gives no creation times (e.g. `ps` rows)
        self.merge(rows)

    @classmethod
    def read(cls):
        """The OS table now. A table that can't be read is empty with `error` set; `alive` then falls back
        to a per-pid check and nothing is discovered."""
        try:
            return cls(read_os_rows(), ctime_fn=proc_ctime, ctimes_readable=ctimes_readable())
        except OSError as e:
            return cls(error=str(e))

    def merge(self, rows):
        for r in rows or ():
            try:
                pid, ppid = int(r['pid']), int(r.get('ppid') or 0)
            except (KeyError, TypeError, ValueError):
                continue
            row = {'pid': pid, 'ppid': ppid, 'exe': r.get('exe') or ''}
            if 'ctime' in r:
                row['ctime'] = r['ctime']
            old = self.rows.get(pid)
            if old and pid in self.kids.get(old['ppid'], ()):
                self.kids[old['ppid']].remove(pid)
            self.rows[pid] = row
            if ppid != pid:
                self.kids.setdefault(ppid, []).append(pid)
        return self

    def __contains__(self, pid):
        try:
            return int(pid) in self.rows
        except (TypeError, ValueError):
            return False

    def exe(self, pid):
        r = self.rows.get(pid)
        return r['exe'] if r else None

    def ctime(self, pid):
        r = self.rows.get(pid)
        if r is None:
            return None
        if 'ctime' not in r:
            r['ctime'] = self.ctime_fn(pid) if self.ctime_fn else None
        return r['ctime']

    def alive(self, pid, ctime=None, exe=None):
        """Is this pid running and, when a `ctime` / `exe` was recorded, still the same process? Same rule
        as `same_process` (R1196): a recorded ctime the table can't read for this pid, or a different exe,
        means the pid was reused."""
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None
        if self.error:
            return same_process(pid, ctime, exe)
        if pid not in self.rows:
            return False
        if ctime is not None:
            mine = self.ctime(pid)
            if mine is None:
                if self.ctimes_readable:
                    return False   # not readable -> not ours: another user's / a system process reused the pid
            else:
                try:
                    if abs(mine - float(ctime)) > CTIME_SLACK:
                        return False   # the pid was reused by another process
                except (TypeError, ValueError):
                    pass
        if exe and not same_exe(exe, self.exe(pid)):
            return False
        return True

    def _child_ok(self, child, parent_ctime):
        if parent_ctime is None:
            return True
        c = self.ctime(child)
        if c is None:
            return not self.ctimes_readable   # R1196: unreadable = not started by us (another user / SYSTEM)
        return c + CTIME_SLACK >= parent_ctime

    def descendants(self, pid, since=None, stop=()):
        """-> [(pid, parent pid, depth)] below `pid`, breadth first. When `pid` itself is gone, its children
        still count if they were created after `since` (Windows keeps a dead parent's pid in its children;
        without `since` a dead parent has none, because the pid may have been reused). `stop` = pids that
        belong elsewhere: they and their subtrees are skipped."""
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return []
        if pid not in self.rows and since is None:
            return []
        root_ct = self.ctime(pid) if pid in self.rows else since
        out, seen = [], {pid}
        frontier = [(pid, root_ct, 0)]
        while frontier:
            nxt = []
            for p, p_ct, depth in frontier:
                for c in self.kids.get(p, ()):
                    if c in seen or c in stop or not self._child_ok(c, p_ct):
                        continue
                    seen.add(c)
                    out.append((c, p, depth + 1))
                    nxt.append((c, self.ctime(c), depth + 1))
            frontier = nxt
        return out


# ---------------------------------------------------------------- registrations (`ab proc`)
def procs_path(family_dir, workload, instance):
    return os.path.join(os.path.abspath(family_dir), '_status', _safe(workload), _safe(instance) + PROCS_SUFFIX)


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get('procs'), list) else None


def read_procs(family_dir, workload, instance):
    return (_read(procs_path(family_dir, workload, instance)) or {}).get('procs', [])


def read_all_procs(family_dir):
    """-> [{workload, instance, procs}] for every registration file in the family."""
    root = os.path.join(os.path.abspath(family_dir), '_status')
    out = []
    if not os.path.isdir(root):
        return out
    for wdir in sorted(os.listdir(root)):
        d = os.path.join(root, wdir)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(PROCS_SUFFIX):
                continue
            doc = _read(os.path.join(d, f))
            if doc is None:
                continue
            doc.setdefault('workload', wdir)
            doc.setdefault('instance', f[:-len(PROCS_SUFFIX)])
            out.append(doc)
    return out


def _write(family_dir, workload, instance, procs):
    path = procs_path(family_dir, workload, instance)
    if not procs:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, json.dumps({'workload': workload, 'instance': instance, 'procs': procs},
                                  ensure_ascii=False, indent=1) + '\n')


def add_proc(family_dir, workload, instance, pid, label, cmd=None, now=None, ctime=None, exe=None,
             keep=False, on_exit=None, log=None, cwd=None, restarts=None):
    """Register (or re-label) one process of this instance. -> the entry. `ctime`/`exe` default to what
    the OS reports for the pid now. R1688 `keep`: meant to outlive the instance (a guard, a monitor): shown
    as long-running, never orphaned; when it is gone the daemon posts a card to `on_exit` (a workload or
    `user`; default: this workload) with the last lines of `log`, and forgets the entry. R1709 `on_exit`
    'restart' (needs `cmd`): the daemon runs `cmd` again in `cwd` (default: the current directory) instead,
    at most RESTART_MAX times per RESTART_WINDOW (`restarts`: the times it did); past that it posts the card
    to this workload."""
    from .control.common import iso, now as _now
    pid = int(pid)
    t = _now() if now is None else float(now)
    if ctime is None:
        ctime = proc_ctime(pid)
    if exe is None:
        try:
            exe = ProcTable(read_os_rows()).exe(pid)
        except OSError:
            exe = None
    entry = {'pid': pid, 'label': label, 't': t, 'ts': iso(t)}
    for k, v in (('cmd', cmd), ('exe', exe), ('ctime', ctime)):
        if v is not None:
            entry[k] = v
    if keep:
        entry['keep'] = True
        if on_exit == RESTART and not cmd:
            raise ValueError('on_exit=restart needs the command (cmd)')
        for k, v in (('on_exit', on_exit), ('log', os.path.abspath(log) if log else None),
                     ('cwd', os.path.abspath(cwd or os.getcwd())), ('restarts', restarts)):
            if v:
                entry[k] = v
    procs = [p for p in read_procs(family_dir, workload, instance) if p.get('pid') != pid]
    procs.append(entry)
    _write(family_dir, workload, instance, procs)
    return entry


RESTART = 'restart'      # R1709: on_exit value: the daemon re-runs the command
RESTART_MAX = 3          # restarts allowed per entry within RESTART_WINDOW seconds
RESTART_WINDOW = 3600


def spawn_detached(cmd, cwd=None, log=None):
    """R1709: start `cmd` (a command line) detached from the caller (Windows: its own process group and a
    hidden console, via winproc so no console window flashes; POSIX: its own session), stdin closed, stdout/stderr
    appended to `log` (else discarded). -> the new pid. Raises OSError when it cannot start."""
    import shlex
    import subprocess
    from .winproc import background_kw
    kw = background_kw()
    args = cmd if os.name == 'nt' else shlex.split(cmd)
    out = open(log, 'ab') if log else subprocess.DEVNULL
    try:
        p = subprocess.Popen(args, cwd=cwd or None, stdin=subprocess.DEVNULL, stdout=out,
                             stderr=subprocess.STDOUT if log else subprocess.DEVNULL, close_fds=True, **kw)
    finally:
        if log:
            out.close()
    return p.pid


LOG_TAIL_BYTES = 4096


def log_tail(path, lines=15):
    """The last `lines` lines of a log file (at most LOG_TAIL_BYTES read), or '' when unreadable."""
    if not path:
        return ''
    try:
        with open(path, 'rb') as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - LOG_TAIL_BYTES))
            raw = fh.read()
    except OSError:
        return ''
    text = raw.decode('utf-8', 'replace')
    out = text.splitlines()
    if size > LOG_TAIL_BYTES and out:
        out = out[1:]   # the first line is cut
    return '\n'.join(out[-lines:])


def remove_proc(family_dir, workload, instance, pid):
    """-> the removed entry, or None when this instance had not registered that pid."""
    procs = read_procs(family_dir, workload, instance)
    hit = next((p for p in procs if p.get('pid') == int(pid)), None)
    if hit is not None:
        _write(family_dir, workload, instance, [p for p in procs if p is not hit])
    return hit
