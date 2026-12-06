"""Keep the daemon and the console running from outside them (board R464).

The incident: 2026-11-18 06:06 a desktop agent app update ended the daemon and the console (they ran in its process
tree); for 3.5 hours nothing ran and nothing noticed. Three parts:

  `start`     start the daemon and the console detached (brickyard/detach.py) from their records
              (_runtime/daemon.json, console.json), unless they already run. The first start, before any record
              exists, takes the arguments: `start --runtime … [--console-port N]`.
  `watchdog`  the same check, run by a scheduled task every 5 minutes (and at logon): the daemon counts as down
              when nobody holds _runtime/run.lock, or when its last tick is older than policy watchdog_stale
              (3m; at least 3 intervals), then it is (stopped and) started again, and the user gets a board
              notice and a Windows notification. The console is started again when its process is gone.
  `install-watchdog` / `uninstall-watchdog`  register / remove that scheduled task for the current user
              (an install-class change: only on the user's approval).

Nothing here kills a process unless its pid AND creation time match the record (a reused pid is left alone).
"""
import json
import os
import subprocess
import sys
import time

from .. import detach, legacy, release
from ..board import Board
from ..control.common import iso, now as _now, paths
from ..lock import FileLock, LockTimeout
from ..procs import pid_alive
from ..winproc import quiet_kw
from . import console, selfrestart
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


def stale_after(pol):
    return max(float(pol.get('watchdog_stale') or 180.0), 3 * float(pol.get('interval') or 60))


def daemon_state(fdir, now=None, pol=None, held=None):
    """-> {running, pid, last_tick, age, stale_s, ok, why}. ok False = the watchdog would restart it."""
    now = _now() if now is None else now
    pol = pol or load_policy(fdir)
    rec = selfrestart.read_record(fdir)
    held = lock_held(fdir) if held is None else held
    last = Registry(fdir).data.get('last_tick')
    st = {'running': held, 'pid': (rec or {}).get('pid'), 'last_tick': last,
          'age': (now - last) if last else None, 'stale_s': stale_after(pol)}
    if not held:
        alive = bool(rec and console.is_running(rec))
        st.update(ok=False, alive=alive, why='its process is still there but holds no run.lock' if alive
                  else 'not running (no process holds run.lock)')
        return st
    started = (rec or {}).get('started_t') or 0
    if last and now - last <= st['stale_s'] or now - started <= st['stale_s']:
        st.update(ok=True, why='ticking')
    else:
        st.update(ok=False, alive=True, why=f'no tick for {_fmt(now - last) if last else "ever"} '
                                           f'(more than {_fmt(st["stale_s"])})')
    return st


def _fmt(s):
    s = int(s)
    return f'{s // 3600}h{s % 3600 // 60:02d}m' if s >= 3600 else f'{s // 60}m{s % 60:02d}s' if s >= 60 else f'{s}s'


def _kill(rec, wait_s=15.0):
    """Stop the recorded process (pid + creation time must match), its tree too. -> True when it is gone."""
    if not console.is_running(rec):
        return True
    pid = rec['pid']
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, **quiet_kw())
    else:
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
    end = time.time() + wait_s
    while time.time() < end:
        cur = read()
        if cur and cur.get('pid') == new:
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
           kill=_kill, sleep=time.sleep, with_console=True):
    """Start what is down. -> list of {proc, action, ok, message, why}. `first_argv` / `console_argv`: argv to use
    when there is no record yet (`start` with arguments); without a record and without them, it says so."""
    from . import power
    fdir = os.path.abspath(fdir)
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
                        pre = f'stopped pid {rec["pid"]}; '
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
    elif crec and crec.get('argv'):
        ok, msg = start_console(fdir, crec, spawn=spawn)
        out.append({'proc': 'console', 'action': 'start', 'ok': ok, 'why': 'its process is gone', 'message': msg})
    else:
        out.append({'proc': 'console', 'action': 'none', 'ok': True,
                    'message': 'no _runtime/console.json (never started): pass --console-port to start one'})
    return out


def toast(title, text):
    """A Windows notification (best effort, no window). -> True when shown."""
    if os.name != 'nt':
        return False
    esc = lambda s: s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(text)}</text></binding></visual></toast>');"
          "$t = [Windows.UI.Notifications.ToastNotification]::new($x);"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($t)")
    import base64
    try:
        r = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-EncodedCommand',
                            base64.b64encode(ps.encode('utf-16-le')).decode('ascii')],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL, **quiet_kw())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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
            Board(paths(fdir)['board']).post('notice', 'user', 'daemon', title[:200], body)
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


# ------------------------------------------------------------------ scheduled task (install-class)
def task_name(fdir):
    return f'{TASK_PREFIX} ({os.path.basename(os.path.abspath(fdir))})'


def task_command(fdir, python=None):
    """-> (program, arguments): pythonw (no window) running `watchdog` with brickyard's src on sys.path and
    its output in _runtime/logs/watchdog.log. Python and src: the configured run copy's when there is one
    (R8698-2), else this interpreter and source."""
    exe = python or release.python()
    w = os.path.join(os.path.dirname(exe), 'pythonw.exe')
    if os.name == 'nt' and os.path.isfile(w):
        exe = w
    src = selfrestart.SRC_DIR if python else release.src_dir()
    code = (f"import os,sys;sys.path.insert(0,r'{src}');"
            f"os.environ['{detach.LOG_ENV}']=r'{log_path(fdir)}';"
            "from brickyard.daemon.cli import main;sys.exit(main())")
    args = subprocess.list2cmdline(['-c', code, '--family-dir', os.path.abspath(fdir), 'watchdog'])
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


def _drop_legacy(fdir):
    """PowerShell that removes this family's task under the pre-rename name, if any (R8721): installing or
    removing the task then never leaves two watchdogs."""
    old = f'{legacy.LEGACY_TASK_PREFIX} ({os.path.basename(os.path.abspath(fdir))})'
    return f"Unregister-ScheduledTask -TaskName {_q(old)} -Confirm:$false -ErrorAction SilentlyContinue;"


def install(fdir, every_min=5, ps=_ps):
    """Register the scheduled task (current user, only while logged on, no window): at logon (30s delay) and
    every `every_min` minutes; a failed run is retried 3 times a minute apart. -> (ok, message)."""
    if os.name != 'nt':
        return False, 'only Windows is supported (use cron / a systemd user timer to run `watchdog` every 5 minutes)'
    exe, args = task_command(fdir)
    name = task_name(fdir)
    common = (_drop_legacy(fdir) + f"$a = New-ScheduledTaskAction -Execute {_q(exe)} -Argument {_q(args)} -WorkingDirectory {_q(os.path.dirname(os.path.abspath(fdir)))};"
              f"$rep = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes {int(every_min)});"
              "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
              "-ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew -RestartCount 3 "
              "-RestartInterval (New-TimeSpan -Minutes 1) -Hidden;"
              "$p = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited;")
    with_logon = (common + "$l = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name);"
                  "$l.Delay = 'PT30S';"
                  f"Register-ScheduledTask -TaskName {_q(name)} -Action $a -Trigger @($l, $rep) -Settings $s -Principal $p "
                  f"-Description {_q('brickyard R464: restarts the daemon / console when they are down')} -Force | Out-Null; 'OK'")
    code, out = ps(with_logon)
    if code == 0 and _said_ok(out):
        return True, f'scheduled task "{name}" registered: at logon (+30s) and every {every_min} min -> {exe} {args}'
    first = out.strip()[-300:]
    only_rep = (common + f"Register-ScheduledTask -TaskName {_q(name)} -Action $a -Trigger @($rep) -Settings $s -Principal $p "
                f"-Description {_q('brickyard R464: restarts the daemon / console when they are down')} -Force | Out-Null; 'OK'")
    code, out = ps(only_rep)
    if code == 0 and _said_ok(out):
        return True, (f'scheduled task "{name}" registered every {every_min} min (the logon trigger was refused: '
                      f'{first}; the repeating trigger also runs after a reboot once you are logged on)')
    return False, f'registering the scheduled task failed: {first} / {out.strip()[-300:]}'


def uninstall(fdir, ps=_ps):
    if os.name != 'nt':
        return False, 'only Windows is supported'
    name = task_name(fdir)
    code, out = ps(_drop_legacy(fdir) + f"Unregister-ScheduledTask -TaskName {_q(name)} -Confirm:$false; 'OK'")
    return (code == 0 and _said_ok(out)), (f'scheduled task "{name}" removed' if code == 0 else out.strip()[-300:])


def ensure_task(fdir, ps=_ps):
    """Board R10: the console's Start also makes sure this family's watchdog task exists, so one click means
    "run unattended" (back after a reboot or a crash) with no separate install step. Clicking Start is the
    user's approval of this install-class change. -> (ok, message)."""
    if os.name != 'nt':
        return True, 'watchdog task: not Windows, skipped'
    if task_info(fdir, ps=ps) is not None:
        return True, f'watchdog task "{task_name(fdir)}" already installed'
    return install(fdir, ps=ps)


def remove_task(fdir, ps=_ps):
    """Board R36: the console's Terminate also removes this family's watchdog task, so "terminate" leaves
    nothing running on a schedule (Start puts it back via ensure_task). Idempotent. -> (ok, message)."""
    if os.name != 'nt':
        return True, 'watchdog task: not Windows, skipped'
    if task_info(fdir, ps=ps) is None:
        ps(_drop_legacy(fdir) + "'OK'")
        return True, f'watchdog task "{task_name(fdir)}" not installed'
    return uninstall(fdir, ps=ps)


def task_info(fdir, ps=_ps):
    """-> dict {state, last_run, last_result, next_run} or None when not installed / not Windows."""
    if os.name != 'nt':
        return None
    code, out = ps(f"$t = Get-ScheduledTask -TaskName {_q(task_name(fdir))} -ErrorAction SilentlyContinue; if ($t) {{"
                   "$i = $t | Get-ScheduledTaskInfo; @{state=[string]$t.State; last_run=[string]$i.LastRunTime; "
                   "last_result=$i.LastTaskResult; next_run=[string]$i.NextRunTime} | ConvertTo-Json -Compress }")
    try:
        return json.loads(out.strip().splitlines()[-1]) if code == 0 and out.strip() else None
    except (ValueError, IndexError):
        return None
