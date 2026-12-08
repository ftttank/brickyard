"""R10370-1: what the daemon's main loop is doing right now, for the watchdog and the console.

`_runtime/daemon_step.json` = {pid, step, since, until}: the run loop writes it at the start of every step of a
tick (Tick.timed's names, plus 'tick' before the tick and 'self_restart' after it) and, between ticks, 'idle' with
`until` = when it means to wake. No separate heartbeat thread (R10610): the record only moves when the loop does.

How it is read (R10596):
  - down = no process holds _runtime/run.lock (watchdog.lock_held). Only then is the daemon restarted at once.
  - stuck = the lock is held and the current step has run longer than policy `watchdog_stale` (30m): only then
    does the watchdog stop and restart it. A step running long but under that only shows in the console.
Only the run loop records (enable()): a one-off `tick` from the command line leaves the file alone.
"""
import json
import os
import time

from .registry import runtime_dir

FILE = 'daemon_step.json'
_ON = {}      # family dir -> True while this process's run loop records


def path(fdir):
    return os.path.join(runtime_dir(fdir), FILE)


def enable(fdir):
    _ON[os.path.abspath(fdir)] = True


def disable(fdir):
    _ON.pop(os.path.abspath(fdir), None)


def mark(fdir, step, until=None, now=None):
    """Record that `step` starts now. No-op unless this process's run loop enabled it; never raises."""
    if not _ON.get(os.path.abspath(fdir)):
        return
    t = time.time() if now is None else now
    rec = {'pid': os.getpid(), 'step': step, 'since': t, 'until': until}
    p = path(fdir)
    tmp = f'{p}.{os.getpid()}.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(rec, fh)
        os.replace(tmp, p)
    except OSError:
        pass


def read(fdir):
    """-> {pid, step, since, until} or None (never written / unreadable)."""
    try:
        with open(path(fdir), encoding='utf-8') as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get('since'), (int, float)) and d.get('step') else None
