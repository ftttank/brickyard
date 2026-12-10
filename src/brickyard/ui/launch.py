"""One-click entry (board R1814): start what is down, then open the console in its own window.

`python -m brickyard.ui --family-dir <dir> --launch` -- what a Start-menu / desktop shortcut runs (under pythonw,
so no black console box). It reuses `daemon start`'s path (`watchdog.ensure`, which spawns detached via
`detach.spawn`): a daemon or console that already runs is left alone and only the window opens. A family the user
shut down (power marker) gets its console but not its daemon; the console's Start button is the way back.

`make_shortcut` writes a Windows .lnk through the shell's own COM object (WScript.Shell via PowerShell): nothing is
installed. It writes into the user's Start menu or desktop, so only run it when the user asked for it.
"""
import os
import subprocess
import sys
import time

READY_WAIT = 15.0   # seconds to wait for a just-started console to report its url


def daemon_argv(fdir):
    return [sys.executable, '-m', 'brickyard.daemon', '--family-dir', fdir, 'run']


def console_argv(fdir, port):
    return [sys.executable, '-m', 'brickyard.ui', '--port', str(port), '--family-dir', fdir]


def _wait_url(fdir, find_record, is_running, wait_s, sleep):
    end = time.time() + wait_s
    while True:
        rec = find_record(fdir)
        if rec and rec.get('url') and is_running(rec):
            return rec['url']
        if time.time() >= end:
            return None
        sleep(0.3)


def launch(fdir, port=8765, ensure=None, open_window=None, find_record=None, is_running=None,
           wait_s=READY_WAIT, sleep=time.sleep, show=True):
    """-> (exit code, [lines]). Start the daemon and the console when they are down, then open the window.
    show=False (`--ensure`, the desktop shell's call): open nothing; the last line is `url: <url>`."""
    from ..daemon import console, watchdog
    ensure = ensure or watchdog.ensure
    find_record = find_record or console.find_record
    is_running = is_running or console.is_running
    if open_window is None and show:
        from .window import open_window
    fdir = os.path.abspath(fdir)
    lines = []
    try:
        res = ensure(fdir, first_argv=daemon_argv(fdir), console_argv=console_argv(fdir, port), with_console=True)
    except Exception as e:
        res = [{'proc': 'daemon', 'ok': False, 'message': f'could not check or start: {e!r}'}]
    lines += [f'{r["proc"]}: {r["message"]}' for r in res]
    url = _wait_url(fdir, find_record, is_running, wait_s, sleep)
    if not url:
        lines.append(f'console: no running console reported a url within {wait_s:g}s; see '
                     f'{console.log_path(fdir)}')
        return 1, lines
    lines.append(f'opened {url} in {open_window(url)}' if show else f'url: {url}')
    return (0 if all(r.get('ok') for r in res) else 1), lines


def tell(lines, failed, msgbox=None):
    """Print; under pythonw (no stdout) a failure also shows a message box, else a click would do nothing silently."""
    text = '\n'.join(lines)
    if sys.stdout is not None:
        print(text, flush=True)
        return
    if failed and os.name == 'nt':
        try:
            if msgbox is None:
                import ctypes
                msgbox = ctypes.windll.user32.MessageBoxW
            msgbox(None, text, 'brickyard', 0x10)
        except Exception:
            pass


# ---- shortcut ----------------------------------------------------------------------------------------------------

def gui_python(exe=None, isfile=os.path.isfile):
    """pythonw.exe next to the running python (no console window), else that python itself."""
    exe = exe or sys.executable
    d, base = os.path.split(exe)
    if base.lower() == 'python.exe':
        w = os.path.join(d, 'pythonw.exe')
        if isfile(w):
            return w
    return exe


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def shortcut_script(where, name, target, args, workdir, icon, desc):
    """PowerShell that writes <folder>\\<name>.lnk; prints the path. `where`: startmenu | desktop. Folders come
    from [Environment]::GetFolderPath, which follows OneDrive/known-folder redirection."""
    folder = {'startmenu': "[Environment]::GetFolderPath('Programs')",
              'desktop': "[Environment]::GetFolderPath('Desktop')"}[where]
    return '\n'.join([
        "$ErrorActionPreference = 'Stop'",
        f"$p = Join-Path ({folder}) {_ps_quote(name + '.lnk')}",
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($p)",
        f"$s.TargetPath = {_ps_quote(target)}",
        f"$s.Arguments = {_ps_quote(args)}",
        f"$s.WorkingDirectory = {_ps_quote(workdir)}",
        f"$s.IconLocation = {_ps_quote(icon)}",
        f"$s.Description = {_ps_quote(desc)}",
        "$s.Save()",
        "Write-Output $p",
    ])


def _arg(s):
    return '"' + s + '"' if (' ' in s or not s) else s


def make_shortcut(fdir, where='startmenu', name='brickyard', icon=None, port=None, run=subprocess.run):
    """-> (ok, message). Target: pythonw -m brickyard.ui --family-dir <fdir> --launch, started in the source dir
    (so `-m brickyard` imports the checkout that the daemon runs; merged changes apply on the next click)."""
    if os.name != 'nt':
        return False, 'shortcuts are made on Windows only'
    from ..daemon.selfrestart import SRC_DIR
    fdir = os.path.abspath(fdir)
    target = gui_python()
    args = ['-m', 'brickyard.ui', '--family-dir', fdir, '--launch'] + (['--port', str(port)] if port else [])
    icon = icon or f'{target},0'
    script = shortcut_script(where, name, target, ' '.join(_arg(a) for a in args), SRC_DIR, icon,
                             f'brickyard console for {os.path.basename(fdir)}')
    try:
        p = run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f'powershell failed: {e}'
    if p.returncode != 0:
        return False, f'powershell failed: {(p.stderr or p.stdout or "").strip()}'
    return True, f'shortcut written: {(p.stdout or "").strip()} -> {target} {" ".join(args)}'
