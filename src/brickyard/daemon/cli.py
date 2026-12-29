"""`python -m brickyard.daemon`: run / tick / status / init-policy / approve / reject / stop / clear /
start / watchdog / install-watchdog / uninstall-watchdog (R464, daemon/watchdog.py).

Exit codes: 0 ok, 2 usage, 3 another tick is running, 4 not found.
"""
import argparse
import json
import os
import sys
import time
import traceback

from ..board import BoardError, read_poke
from ..boardclient import ServiceError
from ..control.common import (ControlError, family_from_plan, fmt_age, iso, now as _now, one_line, paths, read_json,
                              read_jsonl)
from ..control.reconcile import decide
from ..lock import FileLock, LockTimeout
from ..resident import TURN_POKE_FILE, read_turn_poke
from ..runtime import RuntimeError_, load_runtime
from .. import wakeup
from . import clocks, progress, selfrestart, treedrop
from .boardport import owner_port
from .core import LAST_PHASES, Busy, slowest, summary, tick
from .policy import load_policy, read_policy_raw, write_template
from .registry import Registry, plan_usage_current, plan_windows_text, runtime_dir


def _plan_pcts(pu):
    """R661: every limit of the reading by name ('5h 40%, week 16%'), else its single figure."""
    return ', '.join(f'{label} {p:.0f}%' for label, p in plan_windows_text(pu)) or f'{pu["pct"]:.0f}%'


REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _family_dir(a):
    if a.family_dir:
        return os.path.abspath(a.family_dir)
    plan = os.environ.get('AB_PLAN_DIR')
    if plan:
        return family_from_plan(plan)[0]
    return os.getcwd()


def _opt(kv):
    k, sep, v = kv.partition('=')
    if not sep:
        raise argparse.ArgumentTypeError(f'--runtime-opt wants key=value, got {kv!r}')
    try:
        return k, json.loads(v)
    except ValueError:
        return k, v


def make_runtime(a, pol):
    pol_rt = pol.get('runtime') or {}
    spec = a.runtime or pol_rt.get('adapter')
    opts = dict(pol_rt.get('options') or {})
    if not spec:
        # No --runtime and no runtime.adapter in policy.json (e.g. a never-ticked family with no policy.json at
        # all, R2732): fall back to the repo's default adapter (adapters/default_runtime.json), the same one
        # init-policy/write_template seed. Lets the console Start button (R2701) actually bring such a family up
        # instead of the daemon exiting at once with "no runtime". A real adapter in policy.json still wins.
        from .policy import default_runtime
        dflt = default_runtime()
        if dflt:
            spec = dflt['adapter']
            merged = dict(dflt['options'])
            merged.update(opts)
            opts = merged
    if not spec:
        raise RuntimeError_('no runtime: pass --runtime (e.g. adapters/<vendor>/runtime_<vendor>.py:<Class>, or '
                            '"fake") or set runtime.adapter in policy.json')
    opts = {k: v for k, v in opts.items() if not k.startswith('_')}
    opts.update(dict(a.runtime_opt or []))
    target = spec.rpartition(':')[0]
    base = os.getcwd()
    if target.endswith('.py') and not os.path.isabs(target) and not os.path.isfile(os.path.join(base, target)):
        base = REPO
    return load_runtime(spec, opts, base)


def fmt_action(e, show_text=False):
    a = e['action']
    tag = '[dry-run] ' if e.get('dry_run') else ''
    who = f'`{e.get("workload")}`' if e.get('workload') else ''
    if a == 'approve':
        line = f'approve {e["id"]} (by {e.get("by")}): {e.get("note") or ""}'
    elif a == 'start':
        line = (f'start {who} as {e["instance"]} name={e.get("name")} reason={e.get("reason")}'
                + (f' after {e["predecessor"]}' if e.get('predecessor') else ''))
    elif a == 'send':
        line = f'send turn {e.get("turn")} ({e.get("kind")}) to {who} {e["instance"]}'
    elif a == 'held':
        line = f'held {e["id"]}: {e.get("reason")}  [{one_line(e.get("summary"), 80)}]'
    elif a == 'turn_end':
        line = (f'turn {e.get("turn")} of {who} {e["instance"]} ended ok={e.get("ok")}'
                + (f' ${e["cost_usd"]:.4f}' if e.get('cost_usd') is not None else '')
                + (f' ctx {e["context_pct"]:.0f}%' if e.get('context_pct') is not None else '')
                + (f' error: {e["error"]}' if e.get('error') else ''))
    else:
        line = f'{a} {who} {e.get("instance") or e.get("id") or ""}: {e.get("reason") or e.get("error") or ""}'
    out = [tag + line.rstrip(': ')]
    if e.get('cmd'):
        out.append(f'    $ {e["cmd"]}')
    if show_text and (e.get('brief') or e.get('text')):
        out += ['    | ' + ln for ln in (e.get('brief') or e.get('text')).splitlines()]
    return '\n'.join(out)


def _print_actions(acts, a):
    if a.json:
        print(json.dumps(acts, ensure_ascii=False, indent=1))
        return
    if not acts:
        print('nothing to do')
    for e in acts:
        print(fmt_action(e, getattr(a, 'show_text', False)))


def mark_live(fdir, proc, started_t=None):
    """This process (daemon / console) now runs every commit merged so far: items waiting on its restart
    (`ab wait --on restart:<proc>`) are met and settle to done (board R300). Never fails the start."""
    try:
        from .boardport import owner_port      # R14985: through the board service
        b = owner_port(fdir)
        if b.exists():
            from .loaded import card_loaded, current_head
            start = _now() if started_t is None else started_t
            rec = {'head': current_head(), 'started_t': start}     # the code this process just loaded (R331: by commit)
            # R12137: by the commit the card landed as (its merge record), plain ancestry
            n = b.resolve_restarts(proc, start,
                                   loaded=lambda it: card_loaded(it, rec) if rec['head'] else None)
            if n:
                print(f'{proc}: {n} item(s) waiting on this restart are live now', flush=True)
    except Exception as e:
        print(f'{proc}: could not settle restart waits ({e!r})', file=sys.stderr, flush=True)


def launcher_lock(fdir):
    return os.path.join(runtime_dir(fdir), 'daemon.launcher.lock')


def launch(fdir, raw_argv, call=None):
    """R10306-4, `run`: the launcher (brickyard/launcher.py). The daemon proper runs as its child on the run copy; a
    child that exits with RESTART (its code changed, a restart was approved) is started again on the new code. The
    lock keeps one launcher -- so one daemon -- per family. `AB_DAEMON_TAKEOVER` tells a child it follows another
    daemon (its first tick is then no cold `startup`): a restarted child gets the previous child's pid; the first
    child only what this launcher was given (a daemon from before launchers handing over). -> the last exit code."""
    from .. import launcher
    took_over = os.environ.pop(selfrestart.TAKEOVER_ENV, None)

    def command(n):
        argv, env, cwd = launcher.module_command('brickyard.daemon', raw_argv)
        prev = took_over if n == 0 else str((selfrestart.read_record(fdir) or {}).get('pid') or '')
        if prev:
            env[selfrestart.TAKEOVER_ENV] = prev
        return argv, env, cwd
    kw = {'call': call} if call else {}
    return launcher.supervise(command, launcher_lock(fdir), name='daemon launcher',
                              guard=launcher.host_guard(f'daemon ({os.path.basename(fdir)})'),
                              out=lambda m: print(f'{iso(_now())} {m}', flush=True), **kw)


def install_spechooks(fdir, log):
    """R17650: the commit check on Goal / Direction / Workloads goes into this family's plan folder and the ones
    beside it whenever it is missing or differs. Once per daemon process (R17541: a restart on new code is no
    `startup`, so it does not hang on that flag). Never fails the start."""
    try:
        from ..control import spechook
        done = spechook.install_all(fdir)
        if done:
            log({'action': 'spechook_installed', 'dirs': done})
    except Exception as e:
        print(f'daemon: could not install the plan commit check ({e!r})', file=sys.stderr, flush=True)


def cmd_run(a, fdir):
    from .. import launcher
    under = launcher.child_of()                 # the launcher's pid, None when this process is not its child
    if under is None and not (a.once or a.cmd == 'tick' or a.dry_run):
        return launch(fdir, getattr(a, 'raw_argv', None) or sys.argv[1:])
    if launcher.renew('brickyard.daemon', getattr(a, 'raw_argv', None) or sys.argv[1:],
                      selfrestart.default_log(fdir)):
        return launcher.NOT_CODE
    from . import goodversion, watchdog      # noqa: F401 - R19954: a version whose watchdog does not load is a bad one
    pol = load_policy(fdir)
    rt = make_runtime(a, pol)
    if a.once or a.cmd == 'tick':
        _print_actions(tick(fdir, rt, dry_run=a.dry_run), a)
        return 0
    interval = a.interval or pol['interval']
    if isinstance(interval, str):
        from ..control.common import dur
        interval = dur(interval)
    # R14987: the board's changes come from the board service (boardwatch: a held watch call in a thread that rings
    # this loop), not from _board/poke: `board_tok()` is the seq it last heard
    from . import boardwatch
    boardwatch.start(fdir)
    board_tok = boardwatch.reader(fdir)
    from . import proposer
    if not a.dry_run:       # R15621: a new card's start proposal written at the board event, not after this tick
        proposer.start(fdir)
    poke_poll = pol.get('poke_poll') or 0.0   # R2424: 0 = no poke channel, plain sleep(interval)
    os.makedirs(runtime_dir(fdir), exist_ok=True)
    lock_path = os.path.join(runtime_dir(fdir), 'run.lock')
    took_over = os.environ.pop(selfrestart.TAKEOVER_ENV, None)   # set by a predecessor handing over (R195)
    held = {}
    try:
        held['lock'] = FileLock(lock_path, timeout=selfrestart.TAKEOVER_LOCK_WAIT if took_over else 0.5).__enter__()
    except LockTimeout:
        print(f'daemon: another `run` is active for {fdir}', file=sys.stderr)
        return 3
    if not a.dry_run:
        _own_prompts()
    rec = None if a.dry_run else selfrestart.write_record(fdir, getattr(a, 'raw_argv', None) or sys.argv[1:],
                                                          launcher=under or None)
    # R14207 (R14137-3): between ticks the loop sleeps on a local socket that turn ends, console actions, instance
    # exits and its own threads (the board watch, R14987) ring (wakeup.py), instead of re-reading the token files
    # every poke_poll; with it the plain wait is the watchdog wake, at least clocks.SWEEP_S (an hour), whose tick
    # runs no step, only the self-check (clocks SWEEP). R14987: its port is no longer written under _board.
    listener = None
    if poke_poll > 0 and not a.dry_run:
        try:
            listener = wakeup.Listener([runtime_dir(fdir)])
        except OSError as e:
            print(f'daemon: no wake socket ({e!r}); reading the tokens every {poke_poll}s instead', flush=True)
    if listener is not None:
        interval = max(interval, clocks.SWEEP_S)
    print(f'daemon: {fdir} every {interval:.0f}s with runtime {getattr(rt, "name", "?")}'
          + (f' (woken on 127.0.0.1:{listener.port})' if listener is not None else '')
          + (' (dry run)' if a.dry_run else '') + (f' (took over from pid {took_over})' if took_over else '')
          + (f' (launcher pid {under})' if under else ''), flush=True)
    outw = None
    if not a.dry_run:
        mark_live(fdir, 'daemon')
        from . import outwatch       # R14997: a running turn's output growing rings the console
        outw = outwatch.Watcher(fdir).start()

    def release():
        held.pop('lock').__exit__(None, None, None)

    def log(e):
        e.setdefault('t', _now())
        e.setdefault('ts', iso(e['t']))
        Registry(fdir).log(e)
        return e

    first = True
    turn_poke = os.path.join(runtime_dir(fdir), TURN_POKE_FILE)
    chained = False
    version = None if a.dry_run else goodversion.Watch(fdir, f'daemon ({os.path.basename(fdir)})')     # R19954
    if not a.dry_run:
        install_spechooks(fdir, log)
        progress.enable(fdir)     # R10370-1: each step's name and start, for the watchdog and the console
    try:
        while True:
            progress.mark(fdir, 'tick')
            # R2955: tokens before the tick. A poke written during the tick -- by another process (a post the
            # tick's observe may have missed) or by the tick itself (an orphan reply posted, a waiter released
            # with its answer, an instance stopped) -- gets one immediate follow-up tick, so that work is
            # dispatched now instead of after a full interval. R3138: read before every tick, the follow-up
            # one included; see _between_ticks for how a tick that always writes something can not spin.
            pre = (board_tok(), read_turn_poke(turn_poke))
            # R3127: the merge queue's own clock. `trains` = trains finished so far (only a train's thread
            # advances it, never the tick: read before every tick, one more tick per train at most); `since`: due
            # moments (the next merge round, a restart's eta) after it are what the wait below wakes for.
            trains, since = _train_token(), _now()
            # R19594: the code HEADs and console records too: one that moved during the tick wakes the next at once
            heads = None if a.dry_run else clocks.head_token(fdir)
            t0 = time.monotonic()
            n_acts = 0
            try:
                acts = tick(fdir, rt, dry_run=a.dry_run, startup=first and not took_over, gated=not a.dry_run)
                first = False
                n_acts = len(acts)
                for e in acts:
                    print(f'{iso(e["t"])} ' + fmt_action(e), flush=True)
                if version is not None and version.tick_ok():
                    return launcher.BACK
            except Busy as e:
                print(f'daemon: {e}', file=sys.stderr, flush=True)
                if not a.dry_run:     # R14783: the owner executor's tick holds the lock: try again shortly,
                    time.sleep(1.0)   # not after the next wake (that may be an hour away)
                    continue
            except Exception as e:   # keep running: one bad tick must not stop the family
                Registry(fdir).log({'t': _now(), 'ts': iso(_now()), 'action': 'tick_error', 'error': repr(e)})
                print(f'daemon: tick failed: {e!r}', file=sys.stderr, flush=True)
                if version is not None and version.tick_failed(traceback.format_exc()):
                    return launcher.BACK
            took = time.monotonic() - t0
            if took > SLOW_TICK:   # R3138: slow ticks delay dispatch; leave a trace in daemon.out.txt
                # R3342: which steps took the time; R16336: and the long parts of those steps
                top = slowest(LAST_PHASES.get('phases'), parts=LAST_PHASES.get('parts'))
                print(f'{iso(_now())} daemon: slow tick {took:.1f}s ({n_acts} actions'
                      + (', follow-up' if chained else '') + ')' + (f': {top}' if top else ''), flush=True)
            if under and rec is not None:
                progress.mark(fdir, 'self_restart')
                if self_restart(fdir, rec, log, rt=rt):
                    return launcher.RESTART     # run.lock is released below; the launcher starts the new code

            # R10651: also woken by what the gated tick's other clocks watch: code HEADs, compared with `heads`, and
            # console/operator files, compared with their values after this tick, so its own writes do not wake it
            wake = (lambda: (_train_token(), clocks.wake_token(fdir))) if not a.dry_run else _train_token
            base = (trains, clocks.wake_base(fdir, heads)) if not a.dry_run else trains
            if listener is not None:
                listener.add([runtime_dir(fdir)])    # R14987 self-check: its port file back if it was removed
            chained = _between_ticks(version.retry_in(interval) if version is not None else interval,
                                     board_tok, poke_poll, turn_poke, pre, chained,
                                     token=wake, token_base=base, due=lambda: _due_in(fdir, since),
                                     idle=lambda s: _idle(fdir, s),
                                     listener=listener)
    except KeyboardInterrupt:
        return 0
    finally:
        if outw is not None:
            outw.stop()
        if listener is not None:
            listener.close()
        progress.disable(fdir)
        proposer.stop(fdir)
        boardwatch.stop(fdir)
        treedrop.stop(fdir)
        if 'lock' in held:
            release()


SLOW_TICK = 5.0   # R3138: seconds; a tick longer than this is logged with its duration


def _idle(fdir, secs):
    """The run loop goes to sleep after a tick: record it (progress) and (R14211) ring the console, whose open
    pages no longer ask every second: what the tick wrote (instances, status, the Daemon card) shows now."""
    progress.mark(fdir, 'idle', until=_now() + secs)
    wakeup.ring_console(runtime_dir(fdir))


def _between_ticks(interval, board_root, poke_poll, turn_poke, pre, chained, token=None, token_base=None,
                   due=None, idle=None, listener=None):
    """R2955/R3138: wait between two ticks. `idle(seconds)` (R10370-1) is told how long it means to wait before it
    waits (0 = the next tick follows at once). `pre` = the (poke, turn_poke) tokens read before the tick
    that just ran; `chained` = that tick was itself an immediate follow-up. -> `chained` for the next tick.
    - nothing poked during the tick: wait up to `interval`, woken by any change from `pre` (so a poke
      landing between the tick's end and the wait's start is not lost either);
    - poked, after a normal tick: tick again at once;
    - poked, after a follow-up tick (R3138: these pokes used to wait a full interval): tick again after a
      short pause of 2*poke_poll. A tick that writes a poke every time thus runs at most once per
      (its own duration + 2*poke_poll) -- bounded, never a busy loop -- and that happens only while ticks
      keep changing something (stopping instances, posting cards), which runs out.
    R3127, the merge queue's wake-ups, for the first case only: `token` / `token_base` (see _wait_next_tick:
    a merge train finished) and `due()` -> seconds until the next moment the tick waits for (_due_in), which
    caps the wait below `interval`. `listener` (R14207): see _wait_next_tick."""
    idle = idle or (lambda s: None)
    if poke_poll <= 0:
        idle(interval)
        time.sleep(interval)
        return False
    if _poked_since(board_root, turn_poke, pre):
        idle(2 * poke_poll if chained else 0)
        if chained:
            time.sleep(2 * poke_poll)
        return True
    d = due() if due else None
    wait = interval if d is None else min(interval, d)
    idle(wait)
    _wait_next_tick(wait, board_root, poke_poll, turn_poke=turn_poke,
                    base=pre, token=token, token_base=token_base, listener=listener)
    return False


def _poked_since(board_root, turn_poke, pre):
    """R2955: did the board poke token advance, or the resident turn-end token change, since `pre`
    ((poke, turn_poke) read before the tick)?"""
    return _board_token(board_root) > pre[0] or (bool(turn_poke) and read_turn_poke(turn_poke) != pre[1])


def _board_token(board):
    """The board's change token: `board()` when it is a callable (R14987: the run loop passes boardwatch.reader, the
    count of board changes the service's watch answered), else the poke file of a board root (read_poke; tests)."""
    return board() if callable(board) else read_poke(board)


def _train_token():
    """R3127: how many merge trains finished in this process (mergequeue.Runner.ended). A train's results are
    applied by a tick (merged row, worktree cleanup, then the restart), so its end must wake one. R10653: so does
    the push thread when base and the cloud diverged (a train joins them) or it pulled the cloud into base."""
    from . import cloudsync, mergequeue
    return mergequeue.ended(), cloudsync.PUSHER.changes


DUE_MARGIN = 0.1    # s past a due moment, so the tick that wakes for it has `now` behind it


def _due_in(fdir, since, now=None):
    """R3127: -> seconds until the earliest moment the tick itself is waiting for, None when there is none:
    the next merge round (registry `merge_round`: `next` while it waits for the cadence and no train runs,
    `latest` while a restart goes first) and the eta of a held console / daemon restart (R610 holds). Nothing
    else wakes the loop for these: without it they are noticed up to one `interval` late. Only moments after
    `since` (the time before the last tick) count: a moment that tick already saw passed is not waited for
    again, so each one costs one tick at most."""
    now = _now() if now is None else now
    try:
        from . import mergequeue
        data = Registry(fdir).data
        rnd = data.get('merge_round')
        rnd = rnd if isinstance(rnd, dict) else {}
        holds = data.get('restart_hold')
        ts = [rnd.get('latest'), ((holds if isinstance(holds, dict) else {}).get('console') or {}).get('eta'),
              (selfrestart.restart_hold(fdir) or {}).get('eta')]
        if rnd.get('wait') == 'cadence' and not mergequeue.RUNNER.busy(os.path.abspath(fdir)):
            ts.append(rnd.get('next'))
        ts.append(clocks.next_due(fdir, since))   # R10651: wait deadlines, plan-limit resets, retries (clocks)
    except Exception:       # a wake-up hint only: the fixed interval still ticks
        return None
    ts = [t for t in ts if isinstance(t, (int, float)) and not isinstance(t, bool) and t > since]
    return max(0.0, min(ts) - now) + DUE_MARGIN if ts else None


def _wait_next_tick(interval, board_root, poke_poll, turn_poke=None, base=None, token=None, token_base=None,
                    listener=None):
    """Sleep up to `interval` between ticks, but return early when the board's poke token advances
    past its value now -- a new item was posted, or a claim ended / an item re-queued (R2424, R2856:
    board.POKE_OPS) -- or when the resident turn-end token `turn_poke` (a file in the runtime dir the
    supervisors rewrite at each turn end and stop) changes: a turn or instance slot freed (R2856).
    The fixed interval stays the resync safety net. poke_poll<=0 disables the poke channel (plain
    sleep). Without `base` both baselines are read here; `base` = (poke, turn_poke) tokens read
    earlier (R3138: cmd_run passes the pre-tick ones, already checked unchanged, so nothing written
    between that check and this read is missed). The poke only wakes; start/scale/wake still happen
    inside the next serial tick.
    R3127: `token` = a callable whose value changing also ends the wait (the merge trains finished in this
    process); `token_base` = its value before the last tick (a train that ended during the tick returns at
    once), default its value now.
    R14207: with `listener` (a wakeup.Listener) the tokens are read only when it is rung (a board write, a turn
    end, a console action, an instance exit, a thread of this process) and the loop otherwise sleeps until
    `interval` ends; without one it reads them every poke_poll as before."""
    if poke_poll <= 0:
        time.sleep(interval)
        return
    if base is not None:
        baseline, turn_base = base
    else:
        baseline = _board_token(board_root)
        turn_base = read_turn_poke(turn_poke) if turn_poke else ''
    if token and token_base is None:
        token_base = token()
    deadline = time.monotonic() + interval
    while True:
        if token and token() != token_base:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if listener is not None:
            if not listener.wait(remaining):
                return
        else:
            time.sleep(min(poke_poll, remaining))
        if _board_token(board_root) > baseline:
            return
        if turn_poke and read_turn_poke(turn_poke) != turn_base:
            return


def self_restart(fdir, rec, log, auto_due=None, rt=None):
    """Between ticks: answered restart-daemon requests; then either the automatic restart (policy auto_restart,
    R397) or the proposal when the code is newer (R195). `rt` = the runtime: turns of one that survives a
    restart (resident) do not defer it (R281).
    -> True when this daemon restarts now: the caller exits with launcher.RESTART and its launcher starts the new
    code, on the run copy (R10306-4). Nothing can half-fail here: the launcher, not this process, starts the next."""
    auto_due = auto_due or selfrestart.auto_due
    try:
        raw = read_policy_raw(fdir)   # read here: the loader keeps known keys only
        raw = raw if isinstance(raw, dict) else {}
        pol = load_policy(fdir)
        if rec is not None and rec.get('pid') == os.getpid():   # modules imported since start (lazy imports)
            from .loaded import refresh_modules
            refresh_modules(rec, lambda r: selfrestart.save_record(fdir, r))
        auto = bool(pol.get('auto_restart'))
        hit, acts = selfrestart.pending(fdir, rec, propose=not auto and raw.get('propose_daemon_restart', True))
        due = None
        if auto and not hit:
            from .autorestart import blocking_turns
            busy = blocking_turns(rt, Registry(fdir).active())
            from .mergequeue import RUNNER   # R826: a train running in this process is waited for
            due = auto_due(fdir, rec, pol, _now(), busy, merging=RUNNER.train_started(fdir))
        elif not auto:
            selfrestart.save_hold(fdir, None)    # R610: no stale reason left for the console
    except ServiceError:
        return False        # R14985: the tick logged that it waits for the board service
    except Exception as e:
        log({'action': 'tick_error', 'error': f'restart-daemon check: {e!r}'})
        return False
    for e in acts:
        e = log(e)
        print(f'{iso(e["t"])} ' + fmt_action(e), flush=True)
    if due:
        return _auto_self_restart(fdir, rec, due, log)
    if not hit:
        return False
    msg = selfrestart.restart_message(rec)
    log({'action': 'daemon_restart', 'id': hit['id'], 'ok': True, 'reason': msg})
    print(f'{iso(_now())} daemon_restart {hit["id"]}: {msg}', flush=True)
    asker = hit.get('from')
    if asker and asker not in ('user', 'daemon'):   # an agent that asked hears back
        try:
            owner_port(fdir).post('notice', asker, 'daemon', f'{hit["id"]}: {msg}'[:200], msg, refs=[hit['id']])
        except Exception as e:
            log({'action': 'tick_error', 'error': f'restart-daemon notice: {e!r}'})
    return True


def _auto_self_restart(fdir, rec, changed, log):
    from .autorestart import describe
    selfrestart.mark_auto(fdir, changed[0][1])   # once per change
    title, body = describe('daemon', rec, changed)
    msg = selfrestart.restart_message(rec)
    log({'action': 'daemon_restart', 'id': 'auto', 'ok': True, 'reason': msg})
    print(f'{iso(_now())} daemon_restart auto: {msg}', flush=True)
    try:
        owner_port(fdir).post('notice', 'user', 'daemon', title, f'{body}\n\n{msg}')
    except Exception as e:
        log({'action': 'tick_error', 'error': f'restart-daemon notice: {e!r}'})
    return True


def _own_prompts():
    """R18242: the clone this process runs from has the prompt pack of its program (promptpack.ensure)."""
    from .. import promptpack
    why = promptpack.ensure()
    if why:
        print(f'prompt pack: {why}; going on with the one there is', file=sys.stderr, flush=True)


def cmd_executor(a, fdir):
    """R14519: tick in executor mode (core_executor), each time something wakes it; the board is the host's API
    (boardport.RemoteBoard, kept across ticks: its event cursor). A host it cannot reach skips that tick.
    R14531: `--member [runner.json]` = a member's machine (memberhome.Home): the clones, the family folder, the
    member name and the settings file come from the runner's config, this machine's budget overrides the policy,
    and status.json is rewritten after every tick for the member's console. R14574: `--member` without --once is
    the launcher (memberhome.supervise) and its child the executor proper, which exits RESTART on new code
    (memberhome.Home.should_restart)."""
    from .. import launcher
    from .boardport import RemoteBoard, remote_config
    from . import boardwatch, loaded
    # R14600: the code this process runs, read before prepare() pulls the clone (what it imported is the old HEAD's)
    head = loaded.current_head()
    home, over = None, None
    if a.member:
        from .. import memberhome
        under = launcher.child_of()      # removed from the environment: the instances must not inherit it
        try:
            cfg = memberhome.load_config(a.member)
            if under is None and not (a.once or a.dry_run):
                return memberhome.supervise(cfg, getattr(a, 'raw_argv', None) or sys.argv[1:])
            if memberhome.renew(cfg, getattr(a, 'raw_argv', None) or sys.argv[1:]):
                return launcher.NOT_CODE
            home = memberhome.Home(cfg)
            fdir, a.remote, over = home.prepare(self_update=under is not None)
        except memberhome.Restart:
            return launcher.RESTART
        except (memberhome.MemberError, ValueError) as e:
            print(f'executor: {e}', file=sys.stderr)
            return launcher.NOT_CODE if under is not None else 2    # R19954: the host, the token, the settings
        if home.restart_due():           # the start's pull brought new code
            return launcher.RESTART
    elif not (a.remote or a.owner):
        print('executor: give --owner, --remote <settings file> or --member [runner.json]', file=sys.stderr)
        return 2
    keeper, under = None, None
    if a.owner and not (a.once or a.dry_run):
        # R14811: a launcher (as the board service's) whose child is the executor proper; the child exits RESTART
        # on new code (ownerexec.Keeper.restart_due) and the launcher starts it again on the configured run copy
        from . import ownerexec
        under = launcher.child_of()
        if under is None:
            raw = list(getattr(a, 'raw_argv', None) or sys.argv[1:])
            return launcher.supervise(lambda n: launcher.module_command('brickyard.daemon', raw),
                                      ownerexec.launcher_lock(fdir), name='owner executor launcher',
                                      guard=launcher.host_guard(f'owner executor ({os.path.basename(fdir)})'))
        if launcher.renew('brickyard.daemon', getattr(a, 'raw_argv', None) or sys.argv[1:],
                          ownerexec.log_path(fdir)):
            return launcher.NOT_CODE
    if not (a.once or a.dry_run):
        _own_prompts()
    pol = load_policy(fdir, over)
    rt = make_runtime(a, pol)
    if a.owner:     # R14783: the owner's machine: the board service with the owner token (ownerexec)
        from . import ownerexec
        try:
            port = RemoteBoard(ownerexec.owner_config(fdir), clock=_now)
        except ValueError as e:
            print(f'executor: {e}', file=sys.stderr)
            return launcher.NOT_CODE if under is not None else 2    # R19954: no board service yet
        if not (a.once or a.dry_run):
            rec = ownerexec.write_record(fdir, [sys.executable, '-m', 'brickyard.daemon']
                                         + list(getattr(a, 'raw_argv', None) or sys.argv[1:]), under or None)
            keeper = ownerexec.Keeper(fdir, rec)
    else:
        port = RemoteBoard(remote_config(a.remote), clock=_now)
    port.code_head = head
    outw, watch = None, None
    if not (a.once or a.dry_run):
        from . import outwatch       # R14997: a running turn's output growing rings this machine's console
        outw = outwatch.Watcher(fdir).start()
    # R15611 (R15527-1): the owner executor no longer ticks every --every: it sleeps on its own wake socket
    # (wakeup.EXECUTOR_PORT_FILE in the runtime dir) that the daemon rings after each tick (its start / scale
    # proposals; R15621: also its proposer thread the moment a board event changes them, ownerexec.ring), turn ends
    # and console actions ring (wakeup.ring of the runtime dir) and its instances' process exits ring (procwatch -> turn_poke); else until its steps' next due moment (clocks.executor_due_moments) or the
    # watchdog wake (clocks.SWEEP_S). Each tick runs only the steps whose triggers fired (gated). The stop / new-code
    # checks (Keeper) keep their own clock, KEEP_EVERY.
    # R18251 (R18232-1): a member's executor sleeps the same way; for its host, a thread that always holds one call
    # there (boardwatch.HostWatch) rings it when a card or the program changed. Its ticks run every step (not gated);
    # one that could not reach the host is made again after HOST_RETRY_S.
    listener = None
    if not (a.once or a.dry_run):
        try:
            listener = wakeup.Listener([runtime_dir(fdir)], name=wakeup.EXECUTOR_PORT_FILE)
        except OSError as e:
            print(f'executor: no wake socket ({e!r}); ticking every {EXEC_POLL_S:.0f}s instead', flush=True)
    version = None      # R19954: a member's; the owner's executor is judged by the daemon (goodversion)
    if home is not None and not (a.once or a.dry_run):
        from . import goodversion
        version = goodversion.Watch(fdir, f'executor ({os.path.basename(fdir)})', board=port, member=True,
                                    name=cfg.get('name'), moved=lambda: home.move_on())
    if keeper is not None:      # R15724: each step and the idle wait into executor_step.json, for the console
        progress.enable(fdir, progress.EXECUTOR_FILE)

    def kept():
        """-> the exit code when the owner executor stops or restarts on new code now, else None."""
        why = keeper.should_stop()
        if why:
            print(f'executor: stopping: {why}', flush=True)
            return 0
        if under and keeper.restart_due():
            print('executor: restarting on the new code', flush=True)
            keeper.restarting = True     # the record stays: its launcher runs on (ownerexec.running)
            return launcher.RESTART
        return None

    def kept_member():
        """R18251: the same for a member's executor while it sleeps: its status file says it is alive, new code the
        host named that it could not take yet is tried again. Asks the host nothing."""
        if not watch.alive():
            watch.start()
        if home is None:
            return None
        home.after_tick(watch.error, every_s=memberhome.STATUS_EVERY_S)
        if watch.error is None and version.tick_ok():
            home.restarting = True
            return launcher.BACK
        if home.should_restart(watch.error, watch.code):
            home.save_status()
            return launcher.RESTART
        port.code_head = home.started_head or head
        return None
    try:
        while True:
            port.trouble = False
            err = None
            since, t0 = _now(), time.monotonic()
            try:
                _print_actions(tick(fdir, rt, dry_run=a.dry_run, policy=load_policy(fdir, over), port=port,
                                    executor=True, lock_timeout=30.0,
                                    gated=keeper is not None and listener is not None), a)
            except Busy as e:       # R14783: the owner's daemon holds the family's tick lock: the next round
                print(f'executor: {e}', file=sys.stderr)
                if listener is not None:    # R15611: what it was rung for is still to do: again shortly
                    time.sleep(1.0)
                    continue
            except BoardError as e:
                if a.once and home is None:
                    raise
                err = e
                print(f'executor: {e}', file=sys.stderr)
            if not (a.once or a.dry_run):
                _executor_ticked(fdir)
            if home is not None:
                home.after_tick(err, every_s=memberhome.STATUS_EVERY_S)
                if version is not None and err is None and version.tick_ok():
                    home.restarting = True
                    return launcher.BACK
                if not a.once and home.should_restart(err, watch.code if watch else None):
                    home.save_status()
                    return launcher.RESTART
                port.code_head = home.started_head or head      # R18242: moves on over commits of words alone
            if a.once:
                return 0 if err is None else 1
            if keeper is not None:       # R14811: the owner executor's stop / new-code checks
                code = kept()
                if code is not None:
                    return code
            if listener is None:
                _executor_wait(fdir, rt, EXEC_POLL_S)
                continue
            listener.add([runtime_dir(fdir)])      # self-check: its port file back if it was removed
            progress.mark(fdir, 'idle')
            if keeper is not None:
                code = _owner_wait(fdir, rt, listener, since, kept)
            else:
                if watch is None:       # after the first tick: from what it read on
                    watch = boardwatch.HostWatch(port, since=port.seq, code=home.checked_code if home else '').start()
                code = _owner_wait(fdir, rt, listener, since, kept_member,
                                   most=boardwatch.HOST_RETRY_S if err or port.trouble else None)
            if code is not None:
                return code
            # rung again at once (the tick's own board writes come back through the daemon): one tick per MIN_GAP
            time.sleep(max(0.0, EXEC_MIN_GAP - (time.monotonic() - t0)))
            listener.drain()
    except KeyboardInterrupt:
        return 0
    finally:
        if keeper is not None:
            progress.disable(fdir)
        if watch is not None:
            watch.stop()
        if listener is not None:
            listener.close()
        if outw is not None:
            outw.stop()
        if home is not None and not home.restarting:   # R10582: the console says "stopped" at once
            home.stopped = True
            home.save_status()
        if keeper is not None and not keeper.restarting:   # R14783: the daemon takes the working half back
            from . import ownerexec
            ownerexec.drop_record(fdir)


def _executor_ticked(fdir):
    """R15719 (R15706-1): the executor's tick starts and stops the instances (R14783/R15611) and saves their
    registry / status: ring this machine's console now, as the daemon's _idle does after its own tick, so the open
    page's Workload row and live x / max follow the instance at once, not the daemon's next tick end."""
    wakeup.ring_console(runtime_dir(fdir))


def _executor_wait(fdir, rt, secs, event=None):
    """R14811: the executor's pause between ticks when it has no wake socket (or in a dry run), cut short the moment
    one of its instances' processes ends (procwatch, as the daemon's run loop: R14207). A runtime without real
    pids (fake) just sleeps."""
    import threading
    from . import procwatch
    if not getattr(rt, 'watch_processes', False):
        time.sleep(secs)
        return False
    ev = event or _EXEC_WAKE.setdefault('event', threading.Event())
    try:
        procwatch.watch(procwatch.instance_pids(Registry(fdir, dry_run=True).active()), ev.set)
    except Exception as e:      # an unreadable registry: a plain pause
        print(f'executor: procwatch: {e!r}', file=sys.stderr)
    woke = ev.wait(secs)
    ev.clear()
    return woke


_EXEC_WAKE = {}
EXEC_MIN_GAP = 1.0      # R15611: s between two starts of an executor's ticks at least (a burst of rings = one)
EXEC_POLL_S = 15.0      # s between an executor's ticks only when no wake socket could be opened, or in a dry run
KEEP_EVERY = 60.0       # R15611: s between the owner executor's stop / new-code checks while it sleeps (Keeper)


def _owner_wait(fdir, rt, listener, since, check, keep_every=KEEP_EVERY, most=None):
    """R15611: an executor's sleep between ticks (R18251: a member's too), `most` s at most.
    -> None to tick now: rung (listener), or its steps' next
    due moment after `since` (clocks.next_due, slot EXECUTOR) or the watchdog wake (clocks.SWEEP_S) came; else the
    exit code `check()` (the Keeper's, every `keep_every` s) returned. Its instances' processes get exit waiters
    (procwatch) that advance the turn token (resident.write_turn_poke rings the runtime dir: this listener and the
    daemon's), so an ended instance is a turn event for both, as in the daemon's own run loop."""
    from . import procwatch
    from ..resident import TURN_POKE_FILE, write_turn_poke
    if getattr(rt, 'watch_processes', False):
        tp = os.path.join(runtime_dir(fdir), TURN_POKE_FILE)
        try:
            procwatch.watch(procwatch.instance_pids(Registry(fdir, dry_run=True).active()),
                            lambda: write_turn_poke(tp))
        except Exception as e:      # an unreadable registry: the next tick arms them
            print(f'executor: procwatch: {e!r}', file=sys.stderr)
    due = clocks.next_due(fdir, since, slot=clocks.EXECUTOR)
    secs = clocks.SWEEP_S if due is None else min(clocks.SWEEP_S, max(0.0, due - _now()) + DUE_MARGIN)
    secs = secs if most is None else min(secs, most)
    t = time.monotonic()
    end = t + secs
    keep_at = t + keep_every        # R15668: the Keeper's next turn is a moment kept here, not guessed from a wait
    while True:                     # that timed out before `end` (it can wake early: timer granularity, load)
        t = time.monotonic()
        if t >= end:
            return None
        if t >= keep_at:
            code = check()
            if code is not None:
                return code
            keep_at = t + keep_every
        if listener.wait(max(0.0, min(end, keep_at) - time.monotonic())):
            return None


def _step_line(fdir, now):
    """R16146: what the daemon is doing now, from its current-step record (watchdog.daemon_state): idle with its
    wake time, or the step and how long it has run. Not the last tick's age: ticks come on events (R14207), so a
    healthy idle daemon can be an hour past its last tick."""
    from .watchdog import daemon_state
    st = daemon_state(fdir, now)
    if not st['running']:
        return 'daemon restarting' if st.get('alive') else 'daemon not running'
    until = st.get('step_until')
    if st.get('step') == 'idle' and isinstance(until, (int, float)):
        line = f'daemon idle, wakes {time.strftime("%H:%M", time.localtime(until))} (in {fmt_age(until - now)})'
    else:
        line = f'daemon {st.get("step") or "ticking"}' + (f' for {fmt_age(st["step_age"])}'
                                                          if st.get('step_age') is not None else '')
    return line + ('' if st['ok'] else f' ({st["why"]})')


def cmd_status(a, fdir):
    s = summary(fdir)
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 0
    now = _now()
    budget = f'${s["spent_today"]:.2f}' + (f' of ${s["usd_per_day"]:.2f}' if s['usd_per_day'] is not None else '')
    pu = plan_usage_current(s['plan_usage'], now, load_policy(fdir)['plan_usage_max_age'])
    print(f'family {s["family_dir"]}')
    print(f'{_step_line(fdir, now)}; spent today {budget}'
          + (f'; account {s["account"]}' if s.get('account') else '')   # R478: whose plan the next figures are
          + (f'; plan usage {_plan_pcts(pu)} ({fmt_age(now - pu["t"])} ago)' if pu else '')
          + (f'; plan limit, resumes {time.strftime("%H:%M", time.localtime(s["plan_limit"]["until"]))}'
             if s.get('plan_limit') else ''))   # R1575
    live = [r for r in s['instances'] if r['state'] not in ('stopped', 'failed')]
    print(f'\ninstances ({len(live)} active, {len(s["instances"])} known):')
    for r in s['instances'][-20:]:
        turn = r['turn']
        # R8254: the status the daemon worked out (registry.instance_status); a record from before it: '-'
        busy = (r.get('status') or {}).get('state') or '-'
        ctx = f' ctx {r["context_pct"]:.0f}%' if r.get('context_pct') is not None else ''
        port = f' port {r["port"]}' if r.get('port') and r['state'] not in ('stopped', 'failed') else ''
        print(f'  {r["name"]:<28} {r["id"]:<38} {r["state"]:<9} {busy:<10} turns {turn["n"]}{ctx} '
              f'${r.get("cost_usd") or 0:.2f}{port}' + (f'  ({r["stop_reason"]})' if r.get('stop_reason') else ''))
    held = s['held']
    print(f'\nwaiting on you ({len(held)}):' if held else '\nwaiting on you: nothing')
    for k, h in sorted(held.items()):
        print(f'  {k}: {h["reason"]}  [{one_line(h["summary"], 70)}]')
    if held:
        print('  approve: python -m brickyard.daemon approve <id>   (reconcile proposals: also '
              'python -m brickyard.control approve <id>)')
    if s['recent']:
        print('\nrecent actions:')
        for e in s['recent']:
            print(f'  {iso(e["t"])} ' + fmt_action(e).replace('\n', '\n  '))
    return 0


PAST = {'approve': 'approved', 'reject': 'rejected'}


def cmd_decide(a, fdir):
    decision = 'approve' if a.cmd == 'approve' else 'reject'
    try:
        ev = decide(fdir, a.id, decision, by=a.by, note=a.note)
        print(f'{a.id}: {PAST[decision]} (reconcile proposal)')
        return 0
    except ControlError:
        pass
    reg = Registry(fdir)
    held = reg.data['held'].get(a.id)
    if not held:
        print(f'daemon: no proposal or held action {a.id} (see `status`)', file=sys.stderr)
        return 4
    p = paths(fdir)
    log = read_jsonl(p['decisions'])
    t = _now()
    ev = {'seq': (log[-1].get('seq', len(log)) + 1) if log else 1, 't': t, 'ts': iso(t), 'id': a.id,
          'decision': decision, 'by': a.by, 'note': a.note,
          'proposal': {'kind': a.id.split(':', 1)[0], 'subject': a.id, 'summary': held['summary'],
                       'reason': held['reason']}}
    os.makedirs(p['board'], exist_ok=True)
    with FileLock(p['lock']):
        with open(p['decisions'], 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + '\n')
    print(f'{a.id}: {PAST[decision]} (daemon action; used once, at the next tick)')
    return 0


def _parser():
    p = argparse.ArgumentParser(prog='python -m brickyard.daemon',
                                description='Local daemon: actuates the control plane inside policy.json.')
    p.add_argument('--family-dir', help='<project>/.planning/<family> (default: from $AB_PLAN_DIR, else cwd)')
    p.add_argument('--runtime', help='fake | module:Class | path/to/adapter.py:Class (default: policy runtime.adapter)')
    p.add_argument('--runtime-opt', action='append', type=_opt, metavar='KEY=VALUE',
                   help='adapter option (JSON value), overrides policy runtime.options')
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('run', 'tick'):
        s = sub.add_parser(name, help='tick every interval' if name == 'run' else 'one tick (= run --once)')
        if name == 'run':
            s.add_argument('--once', action='store_true', help='one tick, then exit')
            s.add_argument('--interval', help='tick period, e.g. 60s (default: policy interval)')
        s.add_argument('--dry-run', action='store_true', help='print the actions and commands; write nothing, run nothing')
        s.add_argument('--show-text', action='store_true', help='also print the brief / message of each start / send')
        s.add_argument('--json', action='store_true')
    s = sub.add_parser('executor', help="R14519: a member's executor: only the working half of the daemon, every "
                                        "board call over the host's /api/member/* (core_executor)")
    s.add_argument('--remote', help='JSON file: url, family, token, member (root optional)')
    s.add_argument('--owner', action='store_true',
                   help="R14783: the owner's machine: this family's board service with the owner token; while it "
                        "runs the daemon leaves the working half to it (ownerexec)")
    s.add_argument('--member', nargs='?', const=os.path.join('~', '.brickyard', 'runner.json'), metavar='CONFIG',
                   help="R14531: a member's machine: set up from the runner's config (default "
                        "~/.brickyard/runner.json; memberhome)")
    s.add_argument('--once', action='store_true', help='one tick, then exit')
    s.add_argument('--dry-run', action='store_true')
    s.add_argument('--show-text', action='store_true')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('status', help='instances, spend, what waits on you, recent actions')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('init-policy', help='write the default policy template to ~/.config/brickyard/policy.json '
                                           '(every family; refuses an existing file without --force)')
    s.add_argument('--force', action='store_true')
    for name in ('approve', 'reject'):
        s = sub.add_parser(name, help=f'{name} a held daemon action or a reconcile proposal')
        s.add_argument('id')
        s.add_argument('--by', default='user')
        s.add_argument('--note')
    s = sub.add_parser('stop', help='stop one instance: its cards go back to the queue, it ends as stopped (not failed)')
    s.add_argument('instance', help='instance id, id prefix, or name (e.g. skills-setup#8)')
    s.add_argument('--by', default='user')
    s.add_argument('--why', help='recorded in its stop reason')
    s = sub.add_parser('clear', help='hide a failed instance from the console (the record and log stay); on a '
                                     'failed start also retry that start (R18798)')
    s.add_argument('instance')
    s.add_argument('--by', default='user')
    s = sub.add_parser('start', help='start the daemon (`run`) and the console detached, outside the process tree '
                                     'and job of whoever runs this (R464), unless they already run')
    s.add_argument('--console-port', type=int, help='first console start (no _runtime/console.json yet): its port')
    s.add_argument('--no-console', action='store_true', help='only the daemon')
    sub.add_parser('watchdog', help='one family\'s check: restart the daemon when its process is gone or one '
                                    'step has run for watchdog_stale (30m), and the console, board service and '
                                    'owner executor when gone; notify the user (the machine\'s task runs it for '
                                    'every watched family, R14498)')
    s = sub.add_parser('install-watchdog', help='put this family on the machine\'s watchdog list and register the '
                                                'machine\'s scheduled task (at logon and every 5 minutes); the '
                                                'console\'s Start does the same by itself')
    s.add_argument('--every', type=int, default=5, help='minutes between checks (default 5)')
    sub.add_parser('uninstall-watchdog', help='take this family off the list (the task goes when the list is empty)')
    return p


def cmd_watchdog(a, fdir):
    from . import watchdog
    if a.cmd == 'watchdog':
        return watchdog.run(fdir)
    if a.cmd == 'install-watchdog':
        ok, msg = watchdog.install(fdir, every_min=a.every)
    elif a.cmd == 'uninstall-watchdog':
        ok, msg = watchdog.uninstall(fdir)
    else:   # start
        first = [sys.executable, '-m', 'brickyard.daemon', '--family-dir', fdir]
        if a.runtime:
            first += ['--runtime', a.runtime]
        for k, v in (a.runtime_opt or []):
            first += ['--runtime-opt', f'{k}={json.dumps(v) if not isinstance(v, str) else v}']
        first.append('run')
        cargv = None
        if a.console_port and not a.no_console:
            cargv = [sys.executable, '-m', 'brickyard.ui', '--port', str(a.console_port), '--family-dir', fdir]
        res = watchdog.ensure(fdir, first_argv=first, console_argv=cargv, with_console=not a.no_console)
        watchdog.report(fdir, res, notify=False, by='start')
        for r in res:
            print(f'{r["proc"]}: {r["message"]}')
        return 0 if all(r['ok'] for r in res) else 1
    print(msg)
    return 0 if ok else 1


def cmd_operator(a, fdir):
    from . import operator
    if a.cmd == 'stop':
        r = operator.stop(fdir, a.instance, by=a.by, why=a.why)
    else:
        r = operator.clear(fdir, a.instance, by=a.by)
    print(r['message'])
    return 0


def main(argv=None):
    from ..detach import adopt_log
    adopt_log()   # started detached (R464): stdout/stderr go to the log it was given
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    a = _parser().parse_args(raw_argv)
    a.raw_argv = raw_argv
    fdir = _family_dir(a)
    try:
        if a.cmd in ('run', 'tick'):
            if a.cmd == 'tick':
                a.once = True
            return cmd_run(a, fdir)
        if a.cmd == 'executor':
            return cmd_executor(a, fdir)
        if a.cmd == 'status':
            return cmd_status(a, fdir)
        if a.cmd == 'init-policy':
            print(write_template(a.force))
            return 0
        if a.cmd in ('stop', 'clear'):
            return cmd_operator(a, fdir)
        if a.cmd in ('start', 'watchdog', 'install-watchdog', 'uninstall-watchdog'):
            return cmd_watchdog(a, fdir)
        return cmd_decide(a, fdir)
    except Busy as e:
        print(f'daemon: {e}', file=sys.stderr)
        return 3
    except RuntimeError_ as e:
        print(f'daemon: {e}', file=sys.stderr)
        return 2
    except BoardError as e:
        print(f'daemon: {e}', file=sys.stderr)
        return e.code
