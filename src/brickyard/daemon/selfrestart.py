"""Daemon self-restarts: when brickyard's code changed after the daemon started, ask the user once (or, with
policy auto_restart, restart on its own), and on approval exit for its launcher to start the new code (board
R47 -> R183 -> R195 -> R10306-4).

  1. `run` is a launcher (brickyard/launcher.py); the daemon proper is its child. The child writes
     _runtime/daemon.json once it holds _runtime/run.lock:
         {pid, ctime, started_t, argv, cwd, pythonpath, log, launcher: {pid, ctime, exe}}
     `log` = the file its stdout goes to (the launcher and every child it starts share it).
  2. After every tick, `pending()` looks at the board:
       - a done `--type restart-daemon` request (from the user's answer in Waiting on you, or one an agent
         posted with `ab post --to user --type restart-daemon`): approve -> restart, anything else -> nothing;
         each such request is acted on once (_runtime/daemon_restart.json `done`);
       - brickyard's code (src/brickyard/**/*.py, ui/ excluded: the console has its own restart) newer than
         this process -> one request to the user. Asked once per code version (`proposed_for` = newest mtime):
         a reject is not re-asked until the code changes again.
  3. A restart: the child releases run.lock and exits with launcher.RESTART; the launcher starts a new child (on the
     run copy, brickyard/release.py) only once the old one is gone, so two daemons never overlap and no hand-over
     can half-fail. The launcher's lock (_runtime/daemon.launcher.lock) keeps one launcher per family.
     AB_DAEMON_TAKEOVER is left from the older hand-over (a successor started by a pre-launcher daemon waits up to
     60s for run.lock): a launcher passes it to its first child.

Resident instances are not touched: their supervisors are separate processes and the registry keeps their
ports, so the successor talks to the same ports again (docs/daemon.md, "Resident instances across a daemon
restart"). Ticks in progress are not interrupted: the check runs between ticks.
"""
import json
import os
import stat
import sys
import time

from .. import detach
from ..board import CLAIMABLE, picked_option
from ..control.common import atomic_write, now as _now, read_json
from ..procs import proc_ctime, proc_exe
from .registry import runtime_dir

TYPE = 'restart-daemon'
OPTIONS = [{'key': 'approve', 'label': 'Restart the daemon',
            'desc': 'it exits and its launcher starts it again on the new code; instances keep running'},
           {'key': 'reject', 'label': 'Not now', 'desc': 'nothing happens; asked again after the next code change'}]
TAKEOVER_ENV = 'AB_DAEMON_TAKEOVER'
TAKEOVER_LOCK_WAIT = 60.0
PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # src/brickyard
SRC_DIR = os.path.dirname(PKG_DIR)


def record_path(family_dir):
    return os.path.join(runtime_dir(family_dir), 'daemon.json')


def state_path(family_dir):
    return os.path.join(runtime_dir(family_dir), 'daemon_restart.json')


def default_log(family_dir):
    return os.path.join(runtime_dir(family_dir), 'logs', 'daemon.out.txt')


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


def write_record(family_dir, args, pid=None, now=None, log=None, launcher=None):
    """Called by `run` once it holds run.lock. `args` = its command-line arguments (without the program);
    `launcher` = the pid of the launcher that started it (R10306-4), recorded with its creation time."""
    pid = os.getpid() if pid is None else pid
    fdir = os.path.abspath(family_dir)
    rec = {'pid': pid, 'ctime': proc_ctime(pid), 'exe': proc_exe(pid), 'started_t': _now() if now is None else now,
           'argv': [sys.executable, '-m', 'brickyard.daemon'] + list(args), 'cwd': detach.steady_cwd(os.getcwd()),
           'pythonpath': SRC_DIR, 'log': log or stdout_path() or default_log(fdir)}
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
    return rec


def save_record(family_dir, rec):
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    atomic_write(record_path(family_dir), json.dumps(rec, ensure_ascii=False, indent=1) + '\n')


def read_record(family_dir):
    rec = read_json(record_path(family_dir), None)
    return rec if isinstance(rec, dict) and rec.get('pid') else None


def code_mtime(root=PKG_DIR):
    """Newest modification time of the daemon's code: *.py under src/brickyard, without ui/ (console code)."""
    best = 0.0
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != '__pycache__' and not (d == root and x == 'ui')]
        for f in files:
            if f.endswith('.py'):
                try:
                    best = max(best, os.path.getmtime(os.path.join(d, f)))
                except OSError:
                    pass
    return best


def code_newer(rec, root=PKG_DIR):
    """-> the newest code mtime when it is newer than the recorded daemon process, else None. With a module
    list in the record (R397) only the files it loaded count; without one, the whole tree minus ui/."""
    from .loaded import changed_files
    ch = changed_files(rec, root)
    if ch is not None:
        return ch[0][1] if ch else None
    start = (rec or {}).get('ctime') or (rec or {}).get('started_t')
    m = code_mtime(root)
    return m if start and m > start + 1 else None


def changed(rec, root=PKG_DIR):
    """-> [(file, mtime)] that make the recorded daemon stale, newest first ([] = up to date)."""
    from .loaded import changed_files
    ch = changed_files(rec, root)
    if ch is not None:
        return ch
    m = code_newer(rec, root)
    return [('brickyard/**.py (ui/ excluded)', m)] if m else []


def _load_state(family_dir):
    st = read_json(state_path(family_dir), None)
    st = st if isinstance(st, dict) else {}
    st.setdefault('done', {})
    st.setdefault('proposed_for', None)
    return st


def pending(family_dir, rec, now=None, newer=code_newer, propose=True, humans=('user',)):
    """Look at the board between ticks. -> (approved request or None, [log entries]). Posts the proposal
    and the notices for rejected requests; marks each answered request as handled."""
    t = _now() if now is None else float(now)
    from .boardport import owner_port      # R14985: through the board service, never the board files
    board = owner_port(family_dir, clock=lambda: t)
    items = board.fold()
    st = _load_state(family_dir)
    before = json.dumps(st, sort_keys=True)
    out, hit = [], None
    for it in sorted(items.values(), key=lambda i: i['seq']):
        if it.get('type') != TYPE or it['kind'] not in CLAIMABLE or it['id'] in st['done']:
            continue
        if it['state'] == 'cancelled':
            st['done'][it['id']] = t
            continue
        if it['state'] != 'done':
            continue
        st['done'][it['id']] = t
        if picked_option(dict(it, options=it.get('options') or OPTIONS)) == 'approve':
            hit = hit or it
            continue
        msg = f'not restarted: the answer was {(it.get("result") or "").strip()[:80]!r}'
        out.append({'action': 'daemon_restart', 'id': it['id'], 'ok': True, 'reason': msg})
        asker = it.get('from')
        if asker and asker not in humans and asker != 'daemon':
            board.post('notice', asker, 'daemon', f'{it["id"]}: {msg}'[:200], msg, refs=[it['id']])
    m = None if hit or not propose or not rec else newer(rec)
    if m and st['proposed_for'] != m and not any(
            i.get('type') == TYPE and i['state'] in ('open', 'claimed') for i in items.values()):
        st['proposed_for'] = m
        ev = board.post('request', 'user', 'daemon', 'Restart the daemon? brickyard code changed after it started',
                        f'The daemon (pid {rec["pid"]}) runs brickyard code older than the files in '
                        f'{PKG_DIR} (newest change {time.strftime("%Y-%m-%d %H:%M", time.localtime(m))}), so '
                        'recent changes are not live yet. Approve and, after its current tick, it exits and its '
                        'launcher starts it again on the new code. Running instances are not '
                        'restarted. Not now: asked again only after the next code change.',
                        type=TYPE, options=OPTIONS, recommend='approve')
        out.append({'action': 'daemon_restart_proposed', 'id': ev['id'],
                    'reason': f'daemon pid {rec["pid"]} older than its code'})
    if json.dumps(st, sort_keys=True) != before:
        os.makedirs(runtime_dir(family_dir), exist_ok=True)
        atomic_write(state_path(family_dir), json.dumps(st, ensure_ascii=False, indent=1) + '\n')
    return hit, out


def auto_due(family_dir, rec, pol, now, turns_running, changed_fn=None, newest=None, merging=None):
    """policy auto_restart (R397): -> the changed files [(file, mtime)] when the daemon should restart itself now,
    else None. Once per change: `mark_auto` records the attempt, so a failed hand-over is not retried.
    `merging` = start time of the merge train this process runs (R826), None when none runs. A 'merge' hold
    carries this pid: while it is on, this daemon starts no new train (draining_merges)."""
    from . import autorestart
    ch = (changed_fn or changed)(rec) if rec else []
    due = bool(ch) and _load_state(family_dir).get('auto_for') != ch[0][1]
    h = autorestart.hold(pol, now, ch, turns_running, newest=newest, merging=merging) if due else None
    if h and h['why'] == 'merge':
        h['pid'] = os.getpid()
    save_hold(family_dir, h)
    return ch if due and not h else None


def draining_merges(family_dir, pid=None):
    """R826: -> True when this daemon process waits for its merge train to end before restarting itself, so it
    must not start another one (trains run back to back; each would defer the restart again)."""
    h = restart_hold(family_dir)
    return bool(h) and h.get('why') == 'merge' and h.get('pid') == (os.getpid() if pid is None else pid)


def save_hold(family_dir, h):
    """R610: why a stale daemon still waits ({'why', 'eta', ...} from autorestart.hold, or None), for the
    console. Written only when it changes."""
    st = _load_state(family_dir)
    if st.get('hold') == h:
        return
    st['hold'] = h
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    atomic_write(state_path(family_dir), json.dumps(st, ensure_ascii=False, indent=1) + '\n')


def restart_hold(family_dir):
    """-> the daemon's last recorded hold (see save_hold), or None."""
    h = _load_state(family_dir).get('hold')
    return h if isinstance(h, dict) else None


def mark_auto(family_dir, m):
    st = _load_state(family_dir)
    st['auto_for'] = m
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    atomic_write(state_path(family_dir), json.dumps(st, ensure_ascii=False, indent=1) + '\n')


def restart_message(rec):
    """The line logged and posted when the daemon exits for its launcher to start the new code (R10306-4)."""
    la = ((rec or {}).get('launcher') or {}).get('pid')
    return (f'daemon pid {(rec or {}).get("pid")} exits; its launcher (pid {la}) starts it again on the new code '
            f'(log: {(rec or {}).get("log")})')
