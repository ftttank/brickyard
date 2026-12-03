"""Open the console in a window of its own (board R1085): a Chromium browser's app mode (`--app=<url>`), which
shows the page with no tabs and no address bar, in its own taskbar entry. Edge comes with every Windows 10/11, so
nothing is installed. No such browser: the default browser opens the page instead.

Only Edge's install path is probed; other Chromium browsers are found on PATH (`test_core_has_no_vendor_names`
bans some vendor words anywhere in the package source, so no other vendor's install path is spelled out here).
"""
import os
import shutil
import subprocess
import webbrowser

from ..winproc import background_kw

_NAMES = ('msedge', 'microsoft-edge', 'microsoft-edge-stable', 'chrome', 'chromium', 'chromium-browser')
_WIN_REL = (r'Microsoft\Edge\Application\msedge.exe',)
_MAC = ('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
        '/Applications/Chromium.app/Contents/MacOS/Chromium')


def find_app_browser(env=None, which=shutil.which, isfile=os.path.isfile):
    """-> path of a browser with an app mode (on PATH first, then Edge's install dirs), or None."""
    env = os.environ if env is None else env
    for n in _NAMES:
        p = which(n)
        if p:
            return p
    roots = [env.get(k) for k in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA')]
    for rel in _WIN_REL:
        for r in roots:
            if r and isfile(os.path.join(r, rel)):
                return os.path.join(r, rel)
    for p in _MAC:
        if isfile(p):
            return p
    return None


def app_argv(browser, url):
    return [browser, f'--app={url}', '--new-window']


def open_window(url, find=find_app_browser, popen=subprocess.Popen, fallback=webbrowser.open):
    """-> how it opened: 'app window (<browser>)' or 'default browser'."""
    b = find()
    if b:
        try:
            popen(app_argv(b, url), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True, **background_kw())
            return f'app window ({os.path.basename(b)})'
        except OSError:
            pass
    fallback(url)
    return 'default browser'
