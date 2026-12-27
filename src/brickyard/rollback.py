"""R19954: every machine goes back by itself to its last good version when a new one does not work there.

A "copy" is the git checkout a machine's brickyard processes run from: the owner's run copy (release.py), a member's
clone (memberhome.Repo). What is known of its versions is one file in it, <copy>/.git/brickyard-versions.json, so
every machine judges for itself:

  good      the last commit that did a real job here (daemon/goodversion.py: an instance it started ended a turn well)
  fails     {commit: {process: {n, text}}} of the version on trial (the checked-out commit, while it is not `good`)
  pin       set when the copy went back: {bad, good, t, proc, text, key, repeat, still, item, ask, family}. While it is
            there nothing moves the copy forward (release.follow, memberhome.Repo.pull); goodversion.py reports it, and
            takes it away once the repair has merged
  history   the faults it went back for ([{key, bad, t}]): the same one again gets no second repair card
  cannot    a version it could not leave (local changes in the way): not tried again

Who notices: the launcher (launcher.supervise: the child crashed FAILS times), the process itself (its ticks or its
starts fail, goodversion.py) and the watchdog (a stuck daemon). A version is never judged by how long it ran. No version
confirmed yet (`good` missing), or the good one itself failing: nothing to go back to; the crash is the watchdog's.

Loaded by the launcher when it starts, so a broken version on disk cannot break it: use only modules imported here at
the top."""
import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import time

from . import detach
from .lock import FileLock, LockTimeout
from .winproc import quiet_kw

STORE = 'brickyard-versions.json'
FAILS = 3               # failures of one process on one version
AGAIN_S = 2.0           # s before a crashed child is started again (times the failure's number)
TAIL = 4000             # characters of a child's output kept as the error
HISTORY = 50
PACK = os.path.join('.promptpack', 'pack.json')     # promptpack.STORE: the old version makes its own again
PROGRAM = ('src/', 'adapters/', 'pyproject.toml')
TOAST_ENV = 'AB_TOAST'  # 'off': no Windows notification (tests)


def git(root, *args, timeout=120):
    """-> (exit code, output)."""
    try:
        p = subprocess.run(['git', '-C', root, *args], capture_output=True, text=True, encoding='utf-8',
                           errors='replace', timeout=timeout, stdin=subprocess.DEVNULL, **quiet_kw())
    except (OSError, subprocess.SubprocessError) as e:
        return 1, repr(e)
    return p.returncode, (p.stdout if p.returncode == 0 else p.stderr or p.stdout).strip()


def head(root):
    rc, out = git(root, 'rev-parse', 'HEAD')
    return out if rc == 0 else None


def is_copy(root):
    return bool(root) and os.path.isdir(os.path.join(root, '.git'))


def _path(root):
    return os.path.join(root, '.git', STORE)


def read(root):
    try:
        with open(_path(root), encoding='utf-8') as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return {}
    return st if isinstance(st, dict) else {}


@contextlib.contextmanager
def edit(root):
    """The state of `root`, written back when the block ends; one process at a time."""
    with FileLock(_path(root) + '.lock', timeout=60):
        st = read(root)
        yield st
        tmp = f'{_path(root)}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(st, fh, ensure_ascii=False, indent=1)
        for i in range(20):
            try:
                os.replace(tmp, _path(root))
                break
            except PermissionError:         # Windows: a reader has it open
                if i == 19:
                    raise
                time.sleep(0.05)


def pinned(root):
    """-> the pin while the copy at `root` stays on its good version, else None."""
    return (read(root).get('pin') or None) if is_copy(root) else None


def _on_trial(root, sha, st):
    good = st.get('good')
    return bool(good and sha and sha != good and st.get('cannot') != sha
                and git(root, 'merge-base', '--is-ancestor', good, sha)[0] == 0)


def on_trial(root, sha):
    """-> True when `sha` has not done a job here yet and there is a good version to go back to."""
    return _on_trial(root, sha, read(root))


def same_program(root, a, b):
    """-> True when nothing a running process loads differs between two commits."""
    if a == b:
        return True
    rc, out = git(root, 'diff', '--name-only', a, b)
    return rc == 0 and not any(n.startswith(PROGRAM) for n in out.splitlines())


def confirm(root, sha, proc):
    """`sha` did a real job here. -> True when it is the good version now (False: another process failed on it)."""
    with edit(root) as st:
        if st.get('pin') or any(p != proc for p in (st.get('fails') or {}).get(sha) or ()):
            return False
        st.update(good=sha, good_t=time.time())
        st.pop('fails', None)
        st.pop('cannot', None)
    return True


def release(root):
    """The repair has merged: the copy may move forward again."""
    with edit(root) as st:
        st.pop('pin', None)
        st.pop('fails', None)


def fault_key(text):
    """The fault in an error text: the last exception line and the last brickyard function it came through, without
    numbers and paths, so the same fault on another version has the same key."""
    lines = [x.strip() for x in (text or '').splitlines() if x.strip()]
    err = next((x for x in reversed(lines) if re.match(r'[\w.]*(Error|Exception|Exit)\b', x)),
               lines[-1] if lines else '')
    at = re.findall(r'[\\/]brickyard[\\/]([\w\\/]+\.py)", line \d+, in (\S+)', text or '')
    at = ' '.join(at[-1]).replace('\\', '/') if at else ''
    err = re.sub(r"[A-Za-z]:[\\/][^\s'\"]*|/[^\s'\"]*/[^\s'\"]*|0x[0-9a-fA-F]+|\b[0-9a-f]{7,40}\b|\d+", '#', err)
    return hashlib.sha1(f'{err}|{at}'.encode('utf-8')).hexdigest()[:16]


def failed(root, sha, proc, text, python=None, times=1, toaster=None):
    """Process `proc` failed while it ran `sha`. -> 'again' (start it again: too few failures yet, or the copy has
    moved), 'back' (the copy is on its good version now: start it on that), None (not the version's fault, or nowhere
    to go back to). `python`: the copy's own, to install the old dependencies again."""
    said, step = None, None
    with edit(root) as st:
        now = head(root)
        if not now or not sha:
            return None
        if now != sha and not same_program(root, sha, now):
            return 'again'
        pin, good = st.get('pin'), st.get('good')
        went_back = bool(pin) and now == good
        if went_back and pin.get('still') or not went_back and not _on_trial(root, now, st):
            return None
        fails = st['fails'] = {now: (st.get('fails') or {}).get(now) or {}}
        f = fails[now].setdefault(proc, {'n': 0})
        f.update(n=f['n'] + times, text=(text or '')[-TAIL:])
        if f['n'] < FAILS:
            return 'again'
        why = None if went_back else _back(root, now, good, python)
        if went_back:
            pin['still'] = {'t': time.time(), 'proc': proc, 'text': f['text']}
            said = ('退回旧版后仍然出错', f'{proc} 退回 {good[:8]} 后还是起不来或一直出错，多半不是新版的问题。'
                                     '不会再自动换版本，请查看日志。')
        elif why:
            st['cannot'] = now
            said = ('新版出错，退回旧版没有成功', f'{proc} 在新版 {now[:8]} 上一直出错，但换不回 {good[:8]}：{why}')
        else:
            step, key, past = 'back', fault_key(f['text']), st.get('history') or []
            st['pin'] = {'bad': now, 'good': good, 't': time.time(), 'proc': proc, 'text': f['text'], 'key': key,
                         'repeat': any(h.get('key') == key for h in past)}
            st['history'] = (past + [{'key': key, 'bad': now, 't': time.time()}])[-HISTORY:]
            said = ('新版出错，已自动退回上一个好版本', f'{proc} 在新版 {now[:8]} 上一直出错，这台电脑已换回 {good[:8]}，'
                                                '继续干活。修好之前不会再换新版。')
        st.pop('fails', None)
    print(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} rollback: {said[0]}: {said[1]}', flush=True)
    (toaster or toast)(said[0], said[1][:250])
    return step


def _back(root, bad, good, python):
    """Move the copy's branch and files from `bad` to `good`; local changes are never lost (--keep refuses).
    -> what went wrong, or None."""
    for _ in range(5):
        rc, out = git(root, 'reset', '-q', '--keep', good)
        if rc == 0 or 'index.lock' not in out:
            break
        time.sleep(1.0)         # another git works in the copy
    if rc or head(root) != good:
        return out[-300:] or 'git reset'
    try:
        os.remove(os.path.join(root, PACK))
    except OSError:
        pass
    if python and git(root, 'diff', '--quiet', good, bad, '--', 'pyproject.toml')[0]:
        try:
            subprocess.run([python, '-m', 'pip', 'install', '-q', '-e', root + '[test]'], timeout=600,
                           stdin=subprocess.DEVNULL, **quiet_kw())
        except (OSError, subprocess.SubprocessError) as e:
            print(f'rollback: installing the old dependencies failed: {e!r}', flush=True)
    return None


class Guard:
    """In a launcher: which version each child runs, and what to do when it ends badly. `runs()` -> False while the
    child does not run from the copy (a member's clone of another repository)."""

    def __init__(self, root, proc, python=None, runs=None, toaster=None, sleep=time.sleep):
        self.root, self.proc, self.python = root, proc, python
        self.runs, self.toaster, self.sleep = runs or (lambda: True), toaster, sleep
        self.sha, self.log, self.at = None, None, 0

    def starting(self):
        """-> the version the next child runs, as launcher.COPY_ENV carries it ('' none)."""
        self.sha = head(self.root) if is_copy(self.root) and self.runs() else None
        self.log = detach.stdout_path()
        try:
            self.at = os.path.getsize(self.log) if self.log else 0
        except OSError:
            self.at = 0
        return f'{self.sha}|{self.root}' if self.sha else ''

    def output(self):
        """The end of what the child wrote, the user's home folder left out."""
        try:
            with open(self.log, 'rb') as fh:
                fh.seek(max(self.at, os.path.getsize(self.log) - 4 * TAIL))
                return no_home(fh.read().decode('utf-8', 'replace'))[-TAIL:]
        except (OSError, TypeError):
            return ''

    def ended(self, rc, asked=False):
        """The child ended with exit code `rc`, neither a stop nor a restart (`asked`: it put the copy back itself).
        -> True: start the next one."""
        if not self.sha:
            return False
        if asked:
            return True
        try:
            step = failed(self.root, self.sha, self.proc, f'{self.output()}\nexit code {rc}', self.python,
                          toaster=self.toaster)
        except (OSError, LockTimeout) as e:
            print(f'rollback: {e!r}', flush=True)
            return False
        if step == 'again':
            f = ((read(self.root).get('fails') or {}).get(self.sha) or {}).get(self.proc) or {}
            self.sleep(AGAIN_S * f.get('n', 1))
        return step is not None


def no_home(text):
    home = os.path.expanduser('~')
    for h in (home.replace('\\', '\\\\'), home, home.replace('\\', '/')):
        text = text.replace(h, '~')
    return text


def toast(title, text):
    """A Windows notification (best effort, no window). -> True when shown."""
    if os.name != 'nt' or os.environ.get(TOAST_ENV) == 'off':
        return False
    esc = lambda s: s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(text)}</text></binding></visual></toast>');"
          "$t = [Windows.UI.Notifications.ToastNotification]::new($x);"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)")
    try:
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                            base64.b64encode(ps.encode('utf-16-le')).decode('ascii')],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL, **quiet_kw())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
