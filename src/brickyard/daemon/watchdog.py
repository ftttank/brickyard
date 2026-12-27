"""Keep this machine's long-lived brickyard processes running from outside them (board R464, R14498).

The incident: 2026-11-18 06:06 a desktop agent app update ended the daemon and the console (they ran in its process
tree); for 3.5 hours nothing ran and nothing noticed. Parts:

  `start`     start the daemon and the console detached (brickyard/detach.py) from their records
              (_runtime/daemon.json, console.json), unless they already run. The first start, before any record
              exists, takes the arguments: `start --runtime … [--console-port N]`.
  `watchdog`  the same check for one family (ensure): the daemon counts as down when nobody holds
              _runtime/run.lock (started again at once), or stuck when the step its run loop is in
              (_runtime/daemon_step.json, daemon/progress.py) has run longer than policy watchdog_stale (30m;
              R10370-1), or idle and rung (or due) with no wake record a minute later (wakeup.unanswered, R16144),
              then it is stopped and started again, and the user gets a board notice and a Windows
              notification. The console is started again when its process is gone, and beside it the board service
              and the owner executor.
  the machine's check (run_machine, R14498)  ONE scheduled task per machine ("brickyard watchdog", every 5 minutes
              and at logon) runs that check for every family on the machine's watch list (~/.brickyard/watchdog.json)
              and keeps every member executor on it up (its launcher, ensure_member). Host / member is a role per
              family, not a kind of machine: the same watchdog runs on every machine that Started something.
              An executor (a member's or the owner's) that crashes is restarted only by this (its launcher restarts it
              only on new code, exit 75, and on a version still on trial, rollback.py); after CRASH_LIMIT restarts in a row it is left down with the reason in
              the console (gate_down; a member's: its status.json problems; the owner's: one board notice).
  registering  the console's Start puts its family on the watch list and registers the task when missing
              (ensure_task: clicking Start is the approval, R10/R14469 Q9 a), Terminate takes it off (remove_task;
              the task goes when the list is empty). A member's executor launcher puts itself on the list when it
              starts and takes itself off on a clean exit (memberhome.supervise). `install-watchdog` /
              `uninstall-watchdog` do the same for a family by hand.

Nothing here kills a process unless its pid AND creation time match the record (a reused pid is left alone).
"""
import json
import os
import subprocess
import sys
import time

from .. import detach, launcher, release, rollback
from .boardport import owner_port
from ..control.common import iso, now as _now
from ..lock import FileLock, LockTimeout
from ..procs import ProcTable, pid_alive, same_process
from ..rollback import toast
from ..winproc import quiet_kw
from . import console, progress, selfrestart
from .policy import load_policy
from .registry import Registry, runtime_dir

TASK_PREFIX = 'brickyard watchdog'
HANDOVER_WAIT = selfrestart.TAKEOVER_LOCK_WAIT + 5
REPORT_WAIT = 30.0


def log_path(fdir):
    return os.path.join(runtime_dir(fdir), 'logs', 'watchdog.log')


def lock_held(fdir):
    """-> True when a `run` holds _runtime/run.lock, False when free (no file = free)."""
    p = os.path.join(runtime_dir(fdir), 'run.lock')
    if not os.path.exists(p):
        return False
    try:
        with FileLock(p, timeout=0):
            return False
    except (LockTimeout, OSError):
        return True


def stuck_after(pol):
    """R10370-1: one step of the run loop running longer than this = stuck (policy watchdog_stale, 30m). R14207: no
    longer at least 3 x policy `interval`: that is the hourly safety net now, not how long a step may take. An idle
    wait is never judged by this (R16144: rung and not woken instead, daemon_state)."""
    return float(pol.get('watchdog_stale') or STUCK_DEFAULT)


STUCK_DEFAULT = 1800.0


def current_step(fdir, now, rec=None, last_tick=None):
    """R10370-1: -> {step, since, until, age}: the run loop's current step (progress.read) and how long it has run.
    `since` is never before the running process started (a record left by its predecessor counts from the start);
    no record yet (a daemon from before R10370-1): the last tick's start stands in."""
    cur = progress.read(fdir) or {'step': None, 'since': last_tick or 0, 'until': None}
    since = max(cur['since'] or 0, (rec or {}).get('started_t') or 0)
    return {'step': cur['step'], 'since': since or None, 'until': cur.get('until'),
            'age': (now - since) if since else None, 'pid': cur.get('pid')}


def daemon_state(fdir, now=None, pol=None, held=None):
    """-> {running, pid, last_tick, step, step_since, step_age, stuck_s, ok, why}. ok False = the watchdog would
    restart it. R10370-1: down only when no process holds run.lock; holding it, stuck only when its current step
    has run longer than stuck_after (no longer: no tick for 3 minutes, which killed live daemons in slow ticks)."""
    now = _now() if now is None else now
    pol = pol or load_policy(fdir)
    rec = selfrestart.read_record(fdir)
    held = lock_held(fdir) if held is None else held
    last = Registry(fdir).data.get('last_tick')
    st = {'running': held, 'pid': (rec or {}).get('pid'), 'last_tick': last, 'stuck_s': stuck_after(pol)}
    if not held:
        # R10306-4: its launcher still running = a restart between two children: the next one takes run.lock soon
        alive = bool(rec and (console.is_running(rec) or launcher.running(rec)))
        st.update(ok=False, alive=alive, why='its process (or launcher) is still there but holds no run.lock' if alive
                  else 'not running (no process holds run.lock)')
        return st
    cur = current_step(fdir, now, rec, last)
    st.update(step=cur['step'], step_since=cur['since'], step_age=cur['age'], step_until=cur['until'])
    name = cur['step'] or 'its tick'
    if cur['step'] == 'idle':
        # R16121-2 (R16144): asleep, how long never counts; stuck = rung (or due) and no wake record since
        # (wakeup.unanswered, R16140), found a minute after the ring instead of 30m after its wake time
        from .. import wakeup
        miss = wakeup.unanswered(runtime_dir(fdir), now, cur['pid'], since=cur['since'], until=cur['until'])
        if miss:
            st.update(ok=False, alive=True, unwoken=miss,
                      why=f'stuck: idle, {miss["why"]} {_fmt(now - miss["at"])} ago and not woken')
        else:
            st.update(ok=True, why='running' + (f' (idle for {_fmt(cur["age"])})' if cur['age'] is not None else ''))
        return st
    age = cur['age']
    if age is None or age <= st['stuck_s']:
        st.update(ok=True, why='running' + (f' ({name} for {_fmt(cur["age"])})' if cur['age'] is not None else ''))
    else:
        st.update(ok=False, alive=True, why=f'stuck: {name} has run for {_fmt(cur["age"])} '
                                           f'(more than {_fmt(st["stuck_s"])})')
    return st


def _hung(fdir, rec, why):
    """R19954: the daemon of `rec` hung and was stopped: that counts against the version it ran as a crash does
    (rollback.failed; the copy may go back to its good version before the daemon is started again). -> a note or ''."""
    g = launcher.host_guard(f'daemon ({os.path.basename(fdir)})')
    if g is None or not rec.get('head'):
        return ''
    try:
        step = rollback.failed(g.root, rec['head'], g.proc, why, g.python)
    except (OSError, LockTimeout) as e:
        return f'version check failed: {e!r}; '
    return 'went back to the last good version; ' if step == 'back' else ''


def _fmt(s):
    s = int(s)
    return f'{s // 3600}h{s % 3600 // 60:02d}m' if s >= 3600 else f'{s // 60}m{s % 60:02d}s' if s >= 60 else f'{s}s'


def resident_pids(fdir):
    """R10370-4: -> the supervisor pids of this family's live resident instances (pid + creation time + exe match the
    registry). They run as children of the daemon (Windows keeps the parent pid), so a tree kill of a stuck daemon
    ended them too: 2026-12-07 17:01 seven working instances went with it (R10354). They are detached and the next
    daemon takes them over, so stopping the daemon leaves them (and the agent under each) alone."""
    try:
        recs = Registry(fdir).active()
    except Exception:   # an unreadable registry must not stop the restart; nothing is spared then
        return set()
    out = set()
    for r in recs:
        h = r.get('handle') or {}
        if h.get('supervisor_pid') and same_process(h['supervisor_pid'], h.get('supervisor_ctime'),
                                                    h.get('supervisor_exe')):
            out.add(int(h['supervisor_pid']))
    return out


def _kill(rec, wait_s=15.0, spare=()):
    """Stop the recorded process (pid + creation time must match), its tree too, and first its launcher (R10306-4:
    else the launcher would hold its lock and refuse the new one). -> True when both are gone. `spare`: pids left
    running with their subtrees (resident instances, R10370-4)."""
    la = (rec or {}).get('launcher')
    if launcher.running(rec) and not _kill_one(la, wait_s, spare):
        return False
    return _kill_one(rec, wait_s, spare)


def tree_pids(pid, spare=(), table=None):
    """-> [pid, its descendants...] minus the `spare` pids and their subtrees, and minus the processes between
    `pid` and a spared one (deepest first, the root last). R10671: the daemon runs from a venv, so each resident
    supervisor is started through the venv's python.exe redirector, which holds the real python in a job that
    kills it when the redirector ends; killing that redirector took the instance along (2026-12-07 20:16)."""
    table = table or ProcTable.read()
    spare = {int(p) for p in spare}
    parent = {p: pp for p, pp, _d in table.descendants(pid)}
    keep = set()
    for s in spare:
        p = parent.get(s)
        while p is not None and p != int(pid) and p not in keep:
            keep.add(p)
            p = parent.get(p)
    below = [x for x in table.descendants(pid, stop=spare) if x[0] not in keep]
    return [p for p, _pp, _d in sorted(below, key=lambda x: -x[2])] + [int(pid)]


def _kill_one(rec, wait_s, spare=()):
    if not console.is_running(rec):
        return True
    pid = rec['pid']
    if os.name == 'nt':
        # not `taskkill /T`: that walks parent pids and took the resident instances with it (R10370-4)
        pids = tree_pids(pid, spare)
        for i in range(0, len(pids), 50):
            args = [a for p in pids[i:i + 50] for a in ('/PID', str(p))]
            subprocess.run(['taskkill', *args, '/F'], capture_output=True, **quiet_kw())
    else:   # residents run in their own session (start_new_session): a signal to the daemon does not reach them
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    end = time.time() + wait_s
    while time.time() < end:
        if not pid_alive(pid):
            return True
        time.sleep(0.2)
    return not pid_alive(pid)


def _env(rec):
    env = dict(os.environ)
    pp = rec.get('pythonpath') or selfrestart.SRC_DIR
    rest = [x for x in (env.get('PYTHONPATH') or '').split(os.pathsep) if x and x not in (pp, selfrestart.SRC_DIR)]
    env['PYTHONPATH'] = os.pathsep.join([pp] + rest)
    env.pop(selfrestart.TAKEOVER_ENV, None)
    return env


def _wait_record(read, new, wait_s):
    """Until the record names `new` as its process, or as its launcher (R10306-4: `new` is a launcher whose child
    writes the record)."""
    end = time.time() + wait_s
    while time.time() < end:
        cur = read()
        if cur and new in (cur.get('pid'), (cur.get('launcher') or {}).get('pid')):
            return True
        if not pid_alive(new):
            return False
        time.sleep(0.3)
    return None


def start_daemon(fdir, rec, spawn=detach.spawn, wait_s=REPORT_WAIT):
    """-> (ok, message). `rec` = the daemon.json to start from (its argv / cwd / log); started with the
    configured run copy's python and source when there is one (R8698-2, brickyard/release.py)."""
    rec = release.retarget(rec)
    log = rec.get('log') or selfrestart.default_log(fdir)
    try:
        new, how = spawn(rec['argv'], log, cwd=rec.get('cwd') or None, env=_env(rec))
    except OSError as e:
        return False, f'starting the daemon failed: {e}'
    r = _wait_record(lambda: selfrestart.read_record(fdir), new, wait_s)
    if r is False:
        return False, f'the new daemon (pid {new}) exited at once: see {log}'
    return True, f'daemon started: pid {new} ({how})' + ('' if r else f'; it has not reported yet, see {log}')


def start_console(fdir, rec, spawn=detach.spawn, wait_s=REPORT_WAIT):
    rec = release.retarget(rec)            # R8698-2
    log = console.log_path(fdir)
    try:
        new, how = spawn(rec['argv'], log, cwd=rec.get('cwd') or None, env=_env(rec))
    except OSError as e:
        return False, f'starting the console failed: {e}'
    r = _wait_record(lambda: console.read_record(fdir), new, wait_s)
    if r is False:
        return False, f'the new console (pid {new}) exited at once: see {log}'
    return True, f'console started: pid {new} at {rec.get("url") or "?"} ({how})' + ('' if r else ' (not reported yet)')


def ensure(fdir, now=None, first_argv=None, console_argv=None, handover_wait=HANDOVER_WAIT, spawn=detach.spawn,
           kill=None, sleep=time.sleep, with_console=True):
    """Start what is down. -> list of {proc, action, ok, message, why}. `first_argv` / `console_argv`: argv to use
    when there is no record yet (`start` with arguments); without a record and without them, it says so."""
    from . import power
    fdir = os.path.abspath(fdir)
    if kill is None:
        def kill(r):
            return _kill(r, spare=resident_pids(fdir))
    now = _now() if now is None else now
    pol = load_policy(fdir)
    out = []
    if power.is_shutdown(fdir):
        # Plan A (R2267/R2286): the user terminated this family. Never revive the daemon and post no notice,
        # until Start removes the marker. The console is still kept alive below (the user needs the Start button).
        m = power.read_shutdown(fdir) or {}
        out.append({'proc': 'daemon', 'action': 'ok', 'ok': True,
                    'message': f'daemon stopped by the user ({m.get("ts") or "shutdown marker present"}); not starting it'})
    else:
        st = daemon_state(fdir, now, pol)
        rec = selfrestart.read_record(fdir)
        if not st['ok'] and not st['running'] and st.get('alive'):
            # alive without the lock: a self-restart hands over (the successor takes run.lock within 60s). Wait.
            end = time.time() + handover_wait
            while time.time() < end and not lock_held(fdir):
                sleep(1.0)
            if lock_held(fdir):
                st = daemon_state(fdir, _now(), pol)
        if st['ok']:
            out.append({'proc': 'daemon', 'action': 'ok', 'ok': True, 'message': f'daemon pid {st["pid"]} {st["why"]}'})
        else:
            why = st['why']
            if rec is None and first_argv:
                rec = {'argv': first_argv, 'cwd': os.getcwd(), 'pythonpath': selfrestart.SRC_DIR}
            if rec is None or not rec.get('argv'):
                out.append({'proc': 'daemon', 'action': 'none', 'ok': False, 'why': why,
                            'message': 'no _runtime/daemon.json to start it from: start it once with '
                                       '`python -m brickyard.daemon --family-dir <dir> --runtime <adapter> start`'})
            else:
                pre = ''
                if st.get('alive') and rec.get('pid'):
                    if not kill(rec):
                        out.append({'proc': 'daemon', 'action': 'none', 'ok': False, 'why': why,
                                    'message': f'daemon pid {rec["pid"]} ({why}) could not be stopped; nothing started'})
                        rec = None
                    else:
                        pre = f'stopped pid {rec["pid"]}; ' + (_hung(fdir, rec, why) if st['running'] else '')
                if rec is not None:
                    ok, msg = start_daemon(fdir, rec, spawn=spawn)
                    out.append({'proc': 'daemon', 'action': 'start', 'ok': ok, 'why': why, 'message': pre + msg})
    if not with_console:
        return out
    crec = console.read_record(fdir)
    if crec is None and console_argv:
        crec = {'argv': console_argv, 'cwd': os.getcwd(), 'pythonpath': selfrestart.SRC_DIR}
        running = False
    else:
        running = console.is_running(crec) if crec else None
    if running:
        out.append({'proc': 'console', 'action': 'ok', 'ok': True,
                    'message': f'console pid {crec["pid"]} runs at {crec.get("url")}'})
    elif crec and launcher.running(crec):    # R10306-4: between two children of its launcher
        out.append({'proc': 'console', 'action': 'ok', 'ok': True,
                    'message': f'console restarting under its launcher (pid {crec["launcher"]["pid"]})'})
    elif crec and crec.get('argv'):
        ok, msg = start_console(fdir, crec, spawn=spawn)
        out.append({'proc': 'console', 'action': 'start', 'ok': ok, 'why': 'its process is gone', 'message': msg})
    else:
        out.append({'proc': 'console', 'action': 'none', 'ok': True,
                    'message': 'no _runtime/console.json (never started): pass --console-port to start one'})
    if crec and os.environ.get('AB_BOARDSVC') != 'off':   # R14782: the board service beside the console
        from .. import boardsvc
        try:
            action, msg = boardsvc.ensure(fdir, spawn=spawn)
            out.append({'proc': 'boardsvc', 'action': action, 'ok': True, 'message': msg})
        except OSError as e:
            out.append({'proc': 'boardsvc', 'action': 'start', 'ok': False, 'why': 'its process is gone',
                        'message': f'starting the board service failed: {e}'})
        # R14811: the owner executor beside it (a board service only just started: the daemon's tick starts it)
        from . import ownerexec
        try:
            action, msg = ownerexec.ensure(fdir, spawn=spawn, pol=pol)
            if action == 'gave_up':      # R14498: the owner is told once (a board notice and a toast, report)
                g = ownerexec.read_gate(fdir)
                first = not g.get('notified')
                if first:
                    g['notified'] = True
                    ownerexec.save_gate(fdir, g)
                out.append({'proc': 'ownerexec', 'action': 'none' if first else 'ok', 'ok': not first,
                            'why': (g.get('gave_up') or {}).get('why'), 'message': msg})
            elif action not in ('off', 'wait'):
                out.append({'proc': 'ownerexec', 'action': action, 'ok': True, 'message': msg})
        except OSError as e:
            out.append({'proc': 'ownerexec', 'action': 'start', 'ok': False, 'why': 'its process is gone',
                        'message': f'starting the owner executor failed: {e}'})
    return out


def report(fdir, results, notify=True, board_post=True, toaster=toast, by='watchdog'):
    """Log what happened; for any restart (or failure to restart), a board notice to the user and a toast."""
    t = _now()
    acted = [r for r in results if r['action'] != 'ok']
    lines = [f'{iso(t)} {by}: ' + '; '.join(f'{r["proc"]}: {r["message"]}' for r in results)]
    os.makedirs(os.path.dirname(log_path(fdir)), exist_ok=True)
    with open(log_path(fdir), 'a', encoding='utf-8') as fh:
        fh.write(lines[0] + '\n')
    restarts = [r for r in acted if r['action'] == 'start' or not r['ok']]
    if not restarts:
        return None
    for r in restarts:
        try:
            Registry(fdir).log({'t': t, 'ts': iso(t), 'action': f'{by}_{r["action"]}', 'proc': r['proc'],
                                'ok': r['ok'], 'reason': f'{r.get("why") or ""}: {r["message"]}'[:400]})
        except Exception:
            pass
    if not notify:
        return None
    bad = [r for r in restarts if not r['ok']]
    title = (f'看门狗：{"、".join(r["proc"] for r in restarts if r["ok"])} 停了，已重新启动' if not bad else
             f'看门狗：{"、".join(r["proc"] for r in bad)} 停了，重启失败')
    body = '\n'.join(f'- {r["proc"]}: {r.get("why") or ""} -> {r["message"]}' for r in restarts)
    body += f'\n\n日志：{log_path(fdir)}；守护进程日志：_runtime/logs/daemon.out.txt'
    if board_post:
        try:
            # R14985: through the board service; none (it is among what stopped): the log line below
            owner_port(fdir).post('notice', 'user', 'daemon', title[:200], body)
        except Exception as e:
            with open(log_path(fdir), 'a', encoding='utf-8') as fh:
                fh.write(f'{iso(_now())} {by}: board notice failed: {e!r}\n')
    if toaster:
        toaster(title, body.split('\n\n')[0][:250])
    return title


def run(fdir, notify=True):
    """The scheduled check. One at a time (_runtime/watchdog.lock). -> exit code."""
    fdir = os.path.abspath(fdir)
    os.makedirs(runtime_dir(fdir), exist_ok=True)
    try:
        with FileLock(os.path.join(runtime_dir(fdir), 'watchdog.lock'), timeout=0):
            results = ensure(fdir)
            report(fdir, results, notify=notify)
    except LockTimeout:
        return 0
    for r in results:
        print(f'{r["proc"]}: {r["message"]}')
    return 0 if all(r['ok'] for r in results) else 1


# ------------------------------------------------------------------ R14498: one watchdog per machine
# What this machine runs and the watchdog keeps up: the families Started here (their daemon, console and, beside
# the console, the board service and the owner executor: ensure) and the member executors started here (their
# launcher, home/launcher.lock). One file for the machine, ~/.brickyard/watchdog.json ($AB_WATCHLIST: tests):
#   {"families": [<family dir>...], "members": {<runner.json>: {config, home, crashes, last_start, gave_up, notified}}}
CRASH_LIMIT = 3         # restarts after crashes in a row; the next crash: no more restarts (gave_up)
STABLE_S = 600.0        # running this long after the watchdog started it = the crash streak is over
START_GRACE_S = 60.0    # just started by the watchdog: not down yet (its launcher / record may not be there yet)
FROM_WATCHDOG_ENV = 'AB_FROM_WATCHDOG'   # set on a process the watchdog starts (its registration keeps the streak)


def watch_path():
    return os.environ.get('AB_WATCHLIST') or os.path.expanduser(os.path.join('~', '.brickyard', 'watchdog.json'))


def machine_log():
    return os.path.join(os.path.dirname(watch_path()), 'logs', 'watchdog.log')


def _key(path):
    return os.path.normcase(os.path.abspath(os.path.expanduser(path)))


def load_watch():
    from ..control.common import read_json
    data = read_json(watch_path(), None)
    data = data if isinstance(data, dict) else {}
    fams = [f for f in data.get('families') or [] if isinstance(f, str)]
    mem = {k: v for k, v in (data.get('members') or {}).items() if isinstance(k, str) and isinstance(v, dict)}
    return {'families': fams, 'members': mem}


def edit_watch(fn, timeout=30.0):
    """Change the machine's watch list under its lock: fn(data) edits `data` in place. -> fn's result."""
    from ..control.common import write_json
    path = watch_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock', timeout=timeout):
        data = load_watch()
        out = fn(data)
        write_json(path, data)
        return out


def watch_family(fdir):
    fdir = os.path.abspath(fdir)

    def add(d):
        if _key(fdir) not in {_key(f) for f in d['families']}:
            d['families'].append(fdir)
    edit_watch(add)


def unwatch_family(fdir):
    """-> True when nothing is left on the machine's watch list (the scheduled task can go)."""
    def drop(d):
        d['families'] = [f for f in d['families'] if _key(f) != _key(fdir)]
        return not d['families'] and not d['members']
    return edit_watch(drop)


def watch_member(config, home, fresh=True):
    """A member's executor launcher started on `config` (runner.json): watch it. `fresh` (started by the member, not
    by this watchdog): a crash streak and a given-up state start over."""
    def add(d):
        g = d['members'].setdefault(_key(config), {})
        g.update(config=os.path.abspath(os.path.expanduser(config)), home=os.path.abspath(home))
        if fresh:
            for k in ('crashes', 'last_start', 'gave_up', 'notified'):
                g.pop(k, None)
    edit_watch(add)


def unwatch_member(config):
    """The member stopped its executor (a clean exit): no longer watched. -> True when the list is empty."""
    def drop(d):
        d['members'].pop(_key(config), None)
        return not d['families'] and not d['members']
    return edit_watch(drop)


def gate_up(g, now):
    """The watched process runs: STABLE_S after the watchdog's last start, its crash streak is over."""
    if g.get('crashes') and now - float(g.get('last_start') or 0) >= STABLE_S:
        g['crashes'] = 0


def gate_down(g, now, why):
    """The watched process is down and should run. -> 'start' (start it: g['last_start'] is set), 'starting' (the
    watchdog started it less than START_GRACE_S ago: wait), 'give_up' (CRASH_LIMIT restarts did not help: this
    round gives up, g['gave_up'] = the reason), 'gave_up' (given up before: nothing to do until the user starts it)."""
    if g.get('gave_up'):
        return 'gave_up'
    if now - float(g.get('last_start') or 0) < START_GRACE_S:
        return 'starting'
    g['crashes'] = int(g.get('crashes') or 0) + 1
    if g['crashes'] > CRASH_LIMIT:
        g['gave_up'] = {'t': now, 'why': why}
        return 'give_up'
    g['last_start'] = now
    return 'start'


def gave_up_message(g, log):
    return (f'it crashed {CRASH_LIMIT + 1} times in a row ({(g.get("gave_up") or {}).get("why") or "?"}): the '
            f'watchdog no longer restarts it; see {log}')


def launcher_held(lock_path):
    """-> True while a launcher holds `lock_path` (its whole life; released by the OS when it ends)."""
    if not os.path.exists(lock_path):
        return False
    try:
        with FileLock(lock_path, timeout=0):
            return False
    except (LockTimeout, OSError):
        return True


def last_exit(home):
    """-> {t, rc} the member executor's launcher wrote when it ended (memberhome.supervise), or None."""
    from ..control.common import read_json
    r = read_json(os.path.join(home, 'last_exit.json'), None)
    return r if isinstance(r, dict) else None


def member_say(home, msg, now):
    """Put the watchdog's word in the member executor's status.json (problems.watchdog), which the member's console
    shows on its executor card (memberhome.console_status); a running executor rewrites the file without it."""
    from ..control.common import read_json, write_json
    path = os.path.join(home, 'status.json')
    st = read_json(path, None)
    st = st if isinstance(st, dict) else {}
    if not isinstance(st.get('t'), (int, float)):
        st['t'] = now
    st.setdefault('problems', {})['watchdog'] = msg
    st['stopped'] = True
    write_json(path, st)


def ensure_member(g, now=None, spawn=detach.spawn):
    """Keep one member executor up (`g`: its watch-list entry, edited in place). -> a result as ensure's."""
    from .. import memberhome
    now = _now() if now is None else now
    home, config = g.get('home'), g.get('config')
    if not home or not config:
        return {'proc': 'executor', 'action': 'none', 'ok': True, 'message': 'watch entry without home/config'}
    if launcher_held(os.path.join(home, 'launcher.lock')):
        gate_up(g, now)
        return {'proc': 'executor', 'action': 'ok', 'ok': True, 'message': f'executor of {config} runs'}
    ex = last_exit(home) or {}
    why = 'its launcher is gone' + (f' (last exit code {ex["rc"]})' if 'rc' in ex else '')
    step = gate_down(g, now, why)
    log = os.path.join(home, 'executor.log')
    if step == 'starting':
        return {'proc': 'executor', 'action': 'ok', 'ok': True, 'message': f'executor of {config} starting'}
    if step in ('gave_up', 'give_up'):
        msg = f'executor of {config}: {gave_up_message(g, log)}; start it again: python -m brickyard.runner run'
        if step == 'give_up':
            member_say(home, msg, now)
        first = not g.get('notified')
        g['notified'] = True
        return {'proc': 'executor', 'action': 'none' if first else 'ok', 'ok': not first, 'why': why, 'message': msg}
    argv, env, cwd = launcher.module_command('brickyard.daemon', memberhome.executor_argv(config), cwd=home)
    env[FROM_WATCHDOG_ENV] = '1'
    try:
        pid, how = spawn(argv, log, cwd=home, env=env)
    except OSError as e:
        return {'proc': 'executor', 'action': 'start', 'ok': False, 'why': why,
                'message': f'starting the executor of {config} failed: {e}'}
    return {'proc': 'executor', 'action': 'start', 'ok': True, 'why': why,
            'message': f'executor of {config} started: pid {pid} ({how}; restart {g["crashes"]} of {CRASH_LIMIT})'}


def machine_report(results, toaster=toast):
    """The machine round's member results: a log line; a restart or a give-up also a toast (no board of its own:
    the member's console shows it from status.json)."""
    path = machine_log()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a', encoding='utf-8') as fh:
        fh.write(f'{iso(_now())} watchdog: ' + '; '.join(f'{r["proc"]}: {r["message"]}' for r in results) + '\n')
    acted = [r for r in results if r['action'] == 'start' or not r['ok']]
    if acted and toaster:
        bad = [r for r in acted if not r['ok']]
        toaster('看门狗：执行端停了，' + ('不再重启' if bad else '已重新启动'), (bad or acted)[0]['message'][:250])


def run_machine(notify=True, spawn=detach.spawn, now=None, toaster=toast, run_family=None):
    """The machine's scheduled check (R14498): every family on the watch list (run: daemon, console, board service,
    owner executor) and every member executor. A family folder that is gone leaves the list. One at a time. -> exit
    code."""
    run_family = run_family or (lambda f: run(f, notify=notify))
    path = watch_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rc = 0
    try:
        with FileLock(path + '.run.lock', timeout=0):
            for fdir in load_watch()['families']:
                if os.path.isdir(fdir):
                    rc |= run_family(fdir)
                else:
                    unwatch_family(fdir)

            def members(d):
                return [ensure_member(g, now=now, spawn=spawn) for g in d['members'].values()]
            res = edit_watch(members)
            if res:
                machine_report(res, toaster=toaster if notify else None)
                for r in res:
                    print(f'{r["proc"]}: {r["message"]}')
                rc |= 0 if all(r['ok'] for r in res) else 1
    except LockTimeout:
        return 0
    return rc


def machine_main():
    """The scheduled task's entry point."""
    return run_machine()


# ------------------------------------------------------------------ the machine's scheduled task
def task_name(fdir=None):
    """R14498: one task per machine (`fdir` is not used; old_task_name is the per-family task it replaced)."""
    return TASK_PREFIX


def old_task_name(fdir):
    return f'{TASK_PREFIX} ({os.path.basename(os.path.abspath(fdir))})'


def task_command(python=None):
    """-> (program, arguments): pythonw (no window) running the machine's check (machine_main) with brickyard's src
    on sys.path and its output in the machine log (machine_log). Python and src: the configured run copy's when
    there is one (R8698-2), else this interpreter and source."""
    exe = python or release.python()
    w = os.path.join(os.path.dirname(exe), 'pythonw.exe')
    if os.name == 'nt' and os.path.isfile(w):
        exe = w
    src = selfrestart.SRC_DIR if python else release.src_dir()
    code = (f"import os,sys;sys.path.insert(0,r'{src}');"
            f"os.environ['{detach.LOG_ENV}']=r'{machine_log()}';"
            "from brickyard.daemon.watchdog import machine_main;sys.exit(machine_main())")
    args = subprocess.list2cmdline(['-c', code])
    return exe, args


def _ps(script, timeout=60):
    import base64
    r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                        '-EncodedCommand',
                        base64.b64encode(("$ProgressPreference='SilentlyContinue';" + script).encode('utf-16-le')).decode('ascii')],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                       stdin=subprocess.DEVNULL, **quiet_kw())
    return r.returncode, (r.stdout or '') + (r.stderr or '')


def _said_ok(out):
    return any(line.strip() == 'OK' for line in (out or '').splitlines())


def _q(s):
    return "'" + str(s).replace("'", "''") + "'"


def install(fdir=None, every_min=5, ps=_ps):
    """Register the machine's scheduled task (current user, only while logged on, no window): at logon (30s delay)
    and every `every_min` minutes; a failed run is retried 3 times a minute apart. `fdir`: also put that family on
    the machine's watch list. -> (ok, message)."""
    if fdir:
        watch_family(fdir)
    if os.name != 'nt':
        return False, ('only Windows is supported (use cron / a systemd user timer to run '
                       '`python -c "from brickyard.daemon.watchdog import machine_main; machine_main()"` every 5 minutes)')
    exe, args = task_command()
    name = task_name()
    desc = 'brickyard R464/R14498: restarts what this machine runs (daemon, console, board service, executors) when down'
    common = (f"$a = New-ScheduledTaskAction -Execute {_q(exe)} -Argument {_q(args)} -WorkingDirectory {_q(os.path.dirname(watch_path()))};"
              f"$rep = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes {int(every_min)});"
              "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
              "-ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew -RestartCount 3 "
              "-RestartInterval (New-TimeSpan -Minutes 1) -Hidden;"
              "$p = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited;")
    with_logon = (common + "$l = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name);"
                  "$l.Delay = 'PT30S';"
                  f"Register-ScheduledTask -TaskName {_q(name)} -Action $a -Trigger @($l, $rep) -Settings $s -Principal $p "
                  f"-Description {_q(desc)} -Force | Out-Null; 'OK'")
    code, out = ps(with_logon)
    if code == 0 and _said_ok(out):
        return True, f'scheduled task "{name}" registered: at logon (+30s) and every {every_min} min -> {exe} {args}'
    first = out.strip()[-300:]
    only_rep = (common + f"Register-ScheduledTask -TaskName {_q(name)} -Action $a -Trigger @($rep) -Settings $s -Principal $p "
                f"-Description {_q(desc)} -Force | Out-Null; 'OK'")
    code, out = ps(only_rep)
    if code == 0 and _said_ok(out):
        return True, (f'scheduled task "{name}" registered every {every_min} min (the logon trigger was refused: '
                      f'{first}; the repeating trigger also runs after a reboot once you are logged on)')
    return False, f'registering the scheduled task failed: {first} / {out.strip()[-300:]}'


def _unregister(name, ps):
    code, out = ps(f"Unregister-ScheduledTask -TaskName {_q(name)} -Confirm:$false; 'OK'")
    return (code == 0 and _said_ok(out)), (f'scheduled task "{name}" removed' if code == 0 else out.strip()[-300:])


def _drop_old_task(fdir, ps):
    """The per-family task of before R14498 (old_task_name), removed when it is there. -> a note or ''."""
    if task_info(name=old_task_name(fdir), ps=ps) is None:
        return ''
    ok, msg = _unregister(old_task_name(fdir), ps)
    return f'; old per-family task: {msg}' if ok else f'; old per-family task NOT removed: {msg}'


def uninstall(fdir=None, ps=_ps):
    """`fdir`: take that family off the watch list, and remove the machine's task only when nothing is left on it;
    no `fdir`: remove the machine's task. -> (ok, message)."""
    empty = unwatch_family(fdir) if fdir else True
    if os.name != 'nt':
        return False, 'only Windows is supported'
    old = _drop_old_task(fdir, ps) if fdir else ''
    if not empty:
        return True, f'{fdir} no longer watched; the machine\'s task stays for what else is watched{old}'
    ok, msg = _unregister(task_name(), ps)
    return ok, msg + old


def ensure_task(fdir, ps=_ps):
    """Board R10, R14498 (Q9 a): the console's Start puts the family on this machine's watch list and makes sure the
    machine's watchdog task exists, so one click means "run unattended" (back after a reboot or a crash) with no
    separate install step; on any machine that starts a family, whoever's it is. A per-family task of before goes.
    -> (ok, message)."""
    watch_family(fdir)
    if os.name != 'nt':
        return True, 'watched; scheduled task: not Windows, skipped'
    old = _drop_old_task(fdir, ps)
    if task_info(ps=ps) is not None:
        return True, f'watchdog task "{task_name()}" already installed{old}'
    ok, msg = install(ps=ps)
    return ok, msg + old


def remove_task(fdir, ps=_ps):
    """Board R36, R14498: the console's Terminate takes the family off this machine's watch list, and removes the
    machine's task when nothing else is watched, so "terminate" leaves nothing of it running on a schedule (Start
    puts it back via ensure_task). Idempotent. -> (ok, message)."""
    empty = unwatch_family(fdir)
    if os.name != 'nt':
        return True, 'no longer watched; scheduled task: not Windows, skipped'
    old = _drop_old_task(fdir, ps)
    if not empty:
        return True, f'no longer watched (the machine\'s watchdog task stays for what else runs here){old}'
    if task_info(ps=ps) is None:
        return True, f'watchdog task "{task_name()}" not installed{old}'
    ok, msg = _unregister(task_name(), ps)
    return ok, msg + old


def ensure_machine_task(ps=_ps):
    """The machine's task, registered when missing (a member's executor launcher at its start). -> (ok, message)."""
    if os.name != 'nt':
        return True, 'scheduled task: not Windows, skipped'
    if task_info(ps=ps) is not None:
        return True, f'watchdog task "{task_name()}" already installed'
    return install(ps=ps)


def task_info(fdir=None, ps=_ps, name=None):
    """-> dict {state, last_run, last_result, next_run} of the machine's task (or the task `name`), or None when not
    installed / not Windows."""
    if os.name != 'nt':
        return None
    code, out = ps(f"$t = Get-ScheduledTask -TaskName {_q(name or task_name())} -ErrorAction SilentlyContinue; if ($t) {{"
                   "$i = $t | Get-ScheduledTaskInfo; @{state=[string]$t.State; last_run=[string]$i.LastRunTime; "
                   "last_result=$i.LastTaskResult; next_run=[string]$i.NextRunTime} | ConvertTo-Json -Compress }")
    try:
        return json.loads(out.strip().splitlines()[-1]) if code == 0 and out.strip() else None
    except (ValueError, IndexError):
        return None
