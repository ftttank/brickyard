"""Start a long-lived process (the daemon, the console) outside the caller's process tree and job object
(board R464).

The incident: 2026-11-18 06:06 the desktop agent app updated itself and restarted. The daemon, the console and
the instances had all been started from a session inside the app, so they belonged to the app's process tree and
job object, and ended with it. Nothing ran for 3.5 hours and nothing noticed.

On Windows the process is created by WMI (Win32_Process.Create, run through PowerShell's Invoke-CimMethod): its
parent is WmiPrvSE.exe, so it is in no job object of the caller and survives the caller, its app and its console.
Its window is hidden (Win32_ProcessStartup.ShowWindow = SW_HIDE): it gets its own hidden console, which the
console programs it starts later (git, agent CLIs, python) inherit, so no windows flash (winproc.py, R88).

WMI cannot redirect stdout, and Win32_ProcessStartup.EnvironmentVariables replaces the whole environment (checked:
a process given two variables saw five), so the full environment is passed, plus LOG_ENV = the log file;
`adopt_log()`, called first thing by the daemon's and the console's main(), points fds 1 and 2 at that file.

If WMI fails (no PowerShell, WMI service off), it falls back to CreateProcess with CREATE_BREAKAWAY_FROM_JOB, then
without it; the result says which way it went. Elsewhere: Popen in a new session.
"""
import base64
import json
import os
import stat
import subprocess
import sys
import tempfile

from .winproc import background_kw, quiet_kw

LOG_ENV = 'AB_STDIO_LOG'
# a session's own variable: a process that outlives the session must not claim to be it (vendor session variables
# are dropped by each runtime adapter when it starts an agent: see its DROP_ENV)
DROP_ENV = ('AB_INSTANCE', 'AB_HOSTRUN')

_PS = r"""
$s = Get-Content -Raw -Encoding UTF8 -LiteralPath '%SPEC%' | ConvertFrom-Json
$envs = [string[]]@($s.env | ForEach-Object { $_ })
$si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0; EnvironmentVariables=$envs}
$a = @{CommandLine=[string]$s.cmdline; ProcessStartupInformation=$si}
if ($s.cwd) { $a.CurrentDirectory = [string]$s.cwd }
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments $a
Write-Output ("RESULT {0} {1}" -f $r.ReturnValue, $r.ProcessId)
"""


def child_env(env=None, log=None):
    # R1540: nor the editor's IPC handles / git helpers (runtime.editor_env): a daemon started from VS Code would
    # otherwise run its own git (merges) through helpers that die with the editor window
    from .runtime import editor_env
    e = editor_env(os.environ if env is None else env, drop=DROP_ENV)
    if log:
        e[LOG_ENV] = log
    return e


def _wmi(argv, cwd, env, timeout=60):
    """-> pid. Raises OSError with the reason."""
    fd, spec = tempfile.mkstemp(prefix='ab-detach-', suffix='.json')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump({'cmdline': subprocess.list2cmdline(argv), 'cwd': cwd or None,
                       'env': [f'{k}={v}' for k, v in sorted(env.items()) if k and '=' not in k[1:]]}, fh)
        script = _PS.replace('%SPEC%', spec.replace("'", "''"))
        enc = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                            '-EncodedCommand', enc], capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, stdin=subprocess.DEVNULL, **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        raise OSError(f'WMI create via PowerShell failed: {e}') from e
    finally:
        try:
            os.unlink(spec)
        except OSError:
            pass
    for line in (r.stdout or '').splitlines():
        if line.startswith('RESULT '):
            parts = line.split()
            if len(parts) == 3 and parts[1] == '0' and parts[2].isdigit() and int(parts[2]):
                return int(parts[2])
            raise OSError(f'Win32_Process.Create returned {line[7:]}')
    raise OSError(f'WMI create gave no result (exit {r.returncode}): {(r.stderr or r.stdout or "").strip()[-300:]}')


def _popen(argv, cwd, env, log, flags_kw):
    os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
    env = {k: v for k, v in env.items() if k != LOG_ENV}
    with open(log, 'a', encoding='utf-8') as fh:
        p = subprocess.Popen(argv, cwd=cwd or None, env=env, stdin=subprocess.DEVNULL, stdout=fh,
                             stderr=subprocess.STDOUT, close_fds=True, **flags_kw)
    return p.pid


def in_linked_worktree(path):
    """-> True when `path` lies in a linked git worktree (its nearest `.git` is a file naming .../worktrees/...)."""
    d = os.path.abspath(path)
    while True:
        g = os.path.join(d, '.git')
        if os.path.isdir(g):
            return False
        if os.path.isfile(g):
            try:
                with open(g, encoding='utf-8', errors='replace') as fh:
                    head = fh.read(4096)
            except OSError:
                return False
            return '/worktrees/' in head.replace('\\', '/')
        up = os.path.dirname(d)
        if up == d:
            return False
        d = up


def steady_cwd(cwd):
    """The working directory for a long-lived process (R5497). A process holds its working directory open for its
    whole life, so on Windows that folder cannot be deleted while it runs. The yhmud console had been started from
    an instance's worktree; its record kept that cwd and every restart went back into it, so the worktree's empty
    folder could not be removed for a day. A cwd inside a linked worktree (they come and go) or one that no longer
    exists -> the home folder; anything else is kept."""
    if not cwd:
        return cwd
    if not os.path.isdir(cwd) or in_linked_worktree(cwd):
        return os.path.expanduser('~')
    return cwd


def spawn(argv, log, cwd=None, env=None, wmi=None, popen=None):
    """Start `argv` detached, stdout+stderr appended to `log`. `env` = the complete environment (default: this
    process's, minus DROP_ENV). -> (pid, how). Raises OSError when every way failed."""
    cwd = steady_cwd(cwd)
    env = child_env(env, log)
    os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
    popen = popen or _popen
    if os.name != 'nt':
        return popen(argv, cwd, env, log, background_kw()), 'new session'
    errs = []
    try:
        return (wmi or _wmi)(argv, cwd, env), 'WMI (parent WmiPrvSE, outside any job)'
    except OSError as e:
        errs.append(str(e))
    for breakaway in (True, False):
        try:
            pid = popen(argv, cwd, env, log, background_kw(breakaway=breakaway))
            return pid, ('CreateProcess, broke away from the job' if breakaway else
                         'CreateProcess in the caller\'s job (WMI and breakaway failed: it ends with the caller)') \
                + f'; WMI: {errs[0][:200]}'
        except OSError as e:
            errs.append(str(e))
    raise OSError('; '.join(errs))


def stdout_path():
    """The regular file this process's stdout writes to, or None (a console, a pipe, unknown)."""
    try:
        fd = sys.stdout.fileno()
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
            buf = ctypes.create_unicode_buffer(1024)
            n = k32.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(fd), buf, 1024, 0)
            if not n or n >= 1024:
                return None
            p = buf.value
            return p[4:] if p.startswith('\\\\?\\') and not p.startswith('\\\\?\\UNC\\') else p
        p = os.readlink(f'/proc/self/fd/{fd}')
        return p if os.path.isabs(p) else None
    except (OSError, ValueError, AttributeError, ImportError):
        return None


def adopt_log():
    """Called first by a process `spawn` started: point stdout/stderr (fds 1 and 2, so its children's inherited
    output goes there too) at $AB_STDIO_LOG, appending. -> the path, or None when not set."""
    path = os.environ.pop(LOG_ENV, None)
    if not path:
        return None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        for target in (1, 2):
            os.dup2(fd, target)
        os.close(fd)
        sys.stdout = open(1, 'w', encoding='utf-8', errors='replace', buffering=1, closefd=False)
        sys.stderr = open(2, 'w', encoding='utf-8', errors='replace', buffering=1, closefd=False)
    except OSError:
        return None
    return path
