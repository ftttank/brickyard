"""`python -m brickyard.ui`: serve the local console.

Exit codes: 0 ok (Ctrl-C), 2 usage. Serving runs as the child of a small launcher (brickyard/launcher.py,
R10306-4): the child exits 75 to be started again on new code.
"""
import argparse
import json
import os
import sys
import threading
import time
import webbrowser

from ..control.common import family_from_plan


def _opt(kv):
    k, sep, v = kv.partition('=')
    if not sep:
        raise argparse.ArgumentTypeError(f'want key=value, got {kv!r}')
    try:
        return k, json.loads(v)
    except ValueError:
        return k, v


def _parser():
    p = argparse.ArgumentParser(prog='python -m brickyard.ui',
                                description='Local web console over a family: tasks, approvals, sessions, attach.')
    p.add_argument('--family-dir', help='<project>/.planning/<family> (default: from $AB_PLAN_DIR, else cwd)')
    p.add_argument('--host', default='127.0.0.1', help='bind address (default 127.0.0.1; anything else exposes '
                                                       'the board to your network)')
    p.add_argument('--port', type=int, default=8765)
    p.add_argument('--runtime', help='attach pane runtime: fake | module:Class | path/to/adapter.py:Class '
                                     '(default: runtime.adapter in policy.json; none = attach disabled)')
    p.add_argument('--runtime-opt', action='append', type=_opt, metavar='KEY=VALUE',
                   help='adapter option (JSON value), overrides policy runtime.options')
    p.add_argument('--no-attach', action='store_true', help='never load a runtime (attach pane disabled)')
    p.add_argument('--open', action='store_true', help='open the page in the default browser')
    p.add_argument('--detach', action='store_true',
                   help='start the console as its own process outside the caller (R464, detach.py), print '
                        '{"pid", "how", "log"} as JSON and exit; the console writes _runtime/console.json (port, '
                        'url) once it listens. With --open or --window, waits for that and then opens the page')
    p.add_argument('--window', action='store_true',
                   help='open the page in a window of its own (Edge/Chromium app mode: no tabs, no address bar; '
                        'else the default browser). With --open or --window, a console that already runs for this '
                        'family is only opened, not started again')
    p.add_argument('--launch', action='store_true',
                   help='one-click entry: start the daemon and the console detached when '
                        'they are down (as `daemon start`), then open the console in its own window')
    p.add_argument('--ensure', action='store_true',
                   help='as --launch but open no window: start what is down, print `url: <url>` as the last line '
                        '(the desktop shell under desktop/ calls this)')
    return p


_OPEN_FLAGS = ('--open', '--window', '--launch', '--ensure')   # not kept in console.json: a restart by the daemon must not pop a window


def _show(url, window):
    if window:
        from .window import open_window
        return open_window(url)
    webbrowser.open(url)
    return 'default browser'


DETACHED_ENV = 'AB_UI_DETACHED'   # set for the console --detach starts: it never detaches again
OPEN_WAIT_S = 20.0                # --detach --open/--window: how long to wait for the console's _runtime/console.json


def _is_flag(token, *names):
    """`token` is one of `names` or an abbreviation argparse accepts for it (`--det` = --detach)."""
    opt = token.split('=', 1)[0]
    return opt.startswith('--') and len(opt) > 2 and any(n.startswith(opt) for n in names)


def detach_console(fdir, argv, spawn=None):
    """`--detach`: the same command without --detach / --open / --window, started outside the caller's process tree, so an
    editor or app that started it can reload or exit while the console keeps serving. -> (pid, how, log)."""
    from .. import detach
    from ..daemon.console import SRC_DIR, log_path
    rest, skip = [], False
    for x in argv:
        if skip:
            skip = False
        elif x == '--family-dir':
            skip = True
        elif _is_flag(x, '--detach', *_OPEN_FLAGS) or x.startswith('--family-dir='):
            continue
        else:
            rest.append(x)
    cmd = [sys.executable, '-m', 'brickyard.ui'] + rest + ['--family-dir', fdir]
    env = dict(os.environ)
    env['PYTHONPATH'] = SRC_DIR + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    env[DETACHED_ENV] = '1'
    log = log_path(fdir)
    pid, how = (spawn or detach.spawn)(cmd, log, cwd=fdir, env=env)
    return pid, how, log


def wait_for_console(fdir, pid, since, timeout=None, step=0.25):
    """The url in _runtime/console.json once the console started by `--detach` wrote it: the record of `pid`, or
    one written after `since` (a venv's python.exe is a launcher, so the interpreter's pid differs). -> url or None."""
    from ..daemon.console import read_record
    end = time.time() + (OPEN_WAIT_S if timeout is None else timeout)
    while True:
        rec = read_record(fdir)
        if rec and rec.get('url') and (rec.get('pid') == pid or (rec.get('started_t') or 0) >= since):
            return rec['url']
        if time.time() >= end:
            return None
        time.sleep(step)


def load_runtime_for(fdir, spec=None, opts=None):
    """-> (runtime or None, why-not or None). Same resolution as the daemon (`--runtime`, else policy.json)."""
    from ..daemon.cli import make_runtime
    from ..daemon.policy import load_policy
    try:
        pol = load_policy(fdir)
    except Exception as e:
        return None, f'policy.json: {e}'
    if not spec and not (pol.get('runtime') or {}).get('adapter'):
        return None, None
    try:
        return make_runtime(argparse.Namespace(runtime=spec, runtime_opt=opts or []), pol), None
    except Exception as e:
        return None, f'runtime could not be loaded: {e}'


def main(argv=None):
    from ..detach import adopt_log
    adopt_log()   # started detached (R464): stdout/stderr go to the log it was given
    detached = os.environ.pop(DETACHED_ENV, None)   # popped, so what this console starts can still detach
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    argv = sys.argv[1:] if argv is None else list(argv)
    a = _parser().parse_args(argv)
    fdir = a.family_dir or (family_from_plan(os.environ['AB_PLAN_DIR'])[0] if os.environ.get('AB_PLAN_DIR')
                            else os.getcwd())
    fdir = os.path.abspath(fdir)
    if not os.path.isdir(fdir):
        print(f'ui: no such folder {fdir}', file=sys.stderr)
        return 2
    if a.ensure:   # R12785: the Electron shell starts what is down, then loads the url itself
        from .launch import launch
        code, lines = launch(fdir, a.port, show=False)
        print('\n'.join(lines), flush=True)
        return code
    if a.launch:   # R1814: start what is down, then open the console in an app window
        from .launch import launch, tell
        code, lines = launch(fdir, a.port)
        tell(lines, code != 0)
        return code
    if a.open or a.window:   # R1085: the console runs already (e.g. started detached by `daemon start`): just show it
        from ..daemon.console import find_record, is_running
        rec = find_record(fdir)
        if rec and rec.get('url') and is_running(rec):
            print(f'brickyard console already runs (pid {rec["pid"]}): {rec["url"]}; opened in '
                  f'{_show(rec["url"], a.window)}', flush=True)
            return 0
    if a.detach and not detached:
        since = time.time()
        try:
            pid, how, log = detach_console(fdir, argv)
        except OSError as e:
            print(f'ui: could not start the console: {e}', file=sys.stderr)
            return 1
        print(json.dumps({'pid': pid, 'how': how, 'log': log}), flush=True)
        if a.open or a.window:
            url = wait_for_console(fdir, pid, since)
            if url:
                _show(url, a.window)   # stdout stays the one JSON line
            else:
                print(f'ui: the console did not write _runtime/console.json within {OPEN_WAIT_S:.0f}s, so no page '
                      f'was opened; see {log}', file=sys.stderr)
        return 0
    from .. import launcher
    under = launcher.child_of()          # R10306-4: serving runs as a launcher's child, restarted by its exit code
    if under is None:
        from ..daemon.console import launcher_lock
        kept = [x for x in argv if not _is_flag(x, '--detach', *_OPEN_FLAGS)]   # a restart pops no window

        def command(n):
            return launcher.module_command('brickyard.ui', argv if n == 0 else kept)
        return launcher.supervise(command, launcher_lock(fdir), name='console launcher',
                                  gone=lambda: launcher.family_gone(fdir),
                                  guard=launcher.host_guard(f'console ({os.path.basename(fdir)})'))
    kept = [x for x in argv if not _is_flag(x, '--detach', *_OPEN_FLAGS)]
    from ..daemon.console import log_path
    if launcher.renew('brickyard.ui', kept, log_path(fdir)):
        return launcher.NOT_CODE
    rt, why = (None, 'attach disabled (--no-attach)') if a.no_attach else load_runtime_for(fdir, a.runtime, a.runtime_opt)
    if why:
        print(f'ui: {why}', file=sys.stderr)
    from .server import App, make_server

    def sibling(d):   # R1537/R2584: another board family (sibling or a registered family_root), its runtime from families.<name>
        srt, swhy = (None, 'attach disabled (--no-attach)') if a.no_attach else load_runtime_for(d)
        return App(d, srt, swhy)
    from .. import memberhome
    try:
        srv = make_server(fdir, a.host, a.port, rt, why, family_factory=sibling,
                          runner_home=memberhome.console_status().get('home'))
    except OSError as e:   # R7782: the port is taken (most often by the console already running): do not run twice
        print(f'ui: cannot bind {a.host}:{a.port} ({e}); another console (or program) holds it. '
              f'Not starting a second one.', file=sys.stderr, flush=True)
        return launcher.NOT_CODE
    host, port = srv.server_address[:2]
    url = f'http://{"127.0.0.1" if host in ("0.0.0.0", "::") else host}:{port}/'
    print(f'brickyard console for {fdir}\n  {url}\n  runtime: {getattr(rt, "name", None) or "none (attach disabled)"}'
          f'; Ctrl-C to stop', flush=True)
    restart = {}

    def on_restart():                    # the daemon asked (daemon/console.py): stop serving, exit RESTART
        restart['yes'] = True
        srv.push.close()                 # R14211: open pages hear `restart` and connect again to the new one
        threading.Thread(target=srv.shutdown, daemon=True).start()
    # R15096: the wake port opens before console.json is written: the daemon asks for a restart as soon as it
    # reads the record and rings once (daemon/console.restart); a ring before the port is open is lost for good
    try:
        print(f'  pages told of changes on 127.0.0.1:{srv.push.start()} (no timer)', flush=True)
    except OSError as e:
        print(f'ui: no wake socket ({e!r}); open pages update after their own actions only', file=sys.stderr)
    try:   # lets the daemon restart this console when the user approves it (daemon/console.py)
        from ..daemon.console import modules_keeper, restart_asked, write_record
        args = [x for x in argv if not _is_flag(x, '--detach', *_OPEN_FLAGS)]   # a restart opens no page
        rec = write_record(fdir, args, host, port, url, launcher=under or None)
        # R14211: nothing here runs on a timer: the module list is kept after requests and when rung, and a
        # restart request is read when the daemon rings (daemon/console.restart)
        srv.after_request = modules_keeper(fdir, rec)
        srv.push.hooks.append(srv.after_request)
        if under:
            srv.push.hooks.append(lambda: restart_asked(fdir, rec) and not restart and on_restart())
    except OSError as e:
        print(f'ui: could not write _runtime/console.json ({e}); the daemon cannot restart this console', file=sys.stderr)
    from ..daemon.cli import mark_live      # items waiting on a console restart are live now (board R300)
    mark_live(fdir, 'console')
    if a.host not in ('127.0.0.1', 'localhost', '::1'):
        print('  WARNING: bound beyond loopback; anyone who can reach this port can post and approve.', flush=True)
    if a.open or a.window:
        print(f'  opened in {_show(url, a.window)}', flush=True)
    if under:   # R18800: the family deleted (a test's temp folder): stop and exit 0, so the launcher ends too
        launcher.watch_family(fdir, srv.shutdown)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if srv.push.listener is not None:
            srv.push.listener.close()
    if restart:
        print('console: restarting on the new code', flush=True)
        return launcher.RESTART
    return 0


if __name__ == '__main__':
    sys.exit(main())
