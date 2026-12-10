"""One-click entry (board R1814): start what is down, then open the console in its own window.

`python -m brickyard.ui --family-dir <dir> --launch` (works under pythonw, so no black console box). It reuses
`daemon start`'s path (`watchdog.ensure`, which spawns detached via `detach.spawn`): a daemon or console that
already runs is left alone and only the window opens. A family the user shut down (power marker) gets its console
but not its daemon; the console's Start button is the way back. `--ensure` (the desktop shell under desktop/,
whose installer makes the Start-menu / desktop shortcuts; R13038 removed the old .lnk maker) opens no window.
"""
import os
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
