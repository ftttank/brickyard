"""Board R652: how long a claimed item has run, and whether it now looks slow or stuck.

Every claimed item is expected to take the policy's `eta_default` (10m). R4440/R4513: there are no estimates
any more: `ab claim --eta` and `ab eta` are gone (778 daemon claims carried none, `ab eta` was run 6 times in
the board's history), and claim events / `eta` events of older boards are read past. The console shows
"已用 Y" on the item and grades it:

  ok     still inside the expected time
  over   past it, not yet `eta_overrun` times it
  slow   past `eta_overrun` x the expected time, but the instance did something in the last `eta_quiet`
  stuck  past `eta_overrun` x the expected time and nothing from the instance for `eta_quiet` or longer:
         red on the card, and an alert in Waiting on you (look at it / stop it)

On slow or stuck the daemon also posts one check card per claim to the same workload (R329,
daemon/core.py Tick.eta_checks; policy eta_check: false turns it off): a fresh instance looks at the
claimant's output and worktree and asks the user to stop it only when it is really stuck. R6127: when the
user picks `stop` there, the daemon stops that instance itself (Tick.stuck_stops) and its item goes back to
the queue; no second Stop on the console alert.

"Something" is the newest of: its board writes (any `ab` call), its status file, its turn start/end and
the runtime's newest turn output.

The claimant's own time checkpoint (R2787 "continue or split?", later the hook's AB_CHECKPOINT_S, R4440) is
gone (R6530: in 3 days it led to no mid-task split, R6495); only the token checkpoint is left (the sent
skill `hook-checkpoint`). The default is AI-paced (R2787: 32 claims on 2026-11-24
took a median ~2.5m to their first done/wait, the longest ~10m), so 10m, not the earlier 30m.

R7217 (R7183): a claim whose instance's account is held by the plan usage limit (registry `plan_limit` of that
account, or the instance still `limit_cut`, waiting for its resume turn) is not graded at all: no time counts,
no check card, no alert. Once it runs again its time counts from that moment: the daemon records the last held
moment per claim in registry `eta_held` (Tick.eta_checks) and grading starts there (start_t). In 11-22..11-30
6 of 12 check cards were such holds, not stuck instances.
"""

DEFAULT_ETA_S = 10 * 60.0


def held(rec, data, now):
    """R7217: the instance `rec` (registry record) can not run now because of a plan usage limit: its account's
    hold has not reset yet, or the limit cut its turn and the resume turn was not delivered yet."""
    from .daemon.registry import plan_limit_current
    rec = rec or {}
    if rec.get('limit_cut'):
        return True
    return plan_limit_current((data or {}).get('plan_limit'), now, rec.get('account')) is not None


def start_t(it, data):
    """R7217: when the item's time starts counting: its claim, or the last moment its instance was held by a
    plan usage limit during this claim (registry `eta_held`, written by the daemon), whichever is later."""
    claim_t = it.get('claim_t')
    h = ((data or {}).get('eta_held') or {}).get(it.get('id'))
    if isinstance(h, dict) and h.get('claim_t') == claim_t and claim_t and (h.get('t') or 0) > claim_t:
        return h['t']
    return claim_t
DEFAULT_OVERRUN = 2.0
DEFAULT_QUIET_S = 10 * 60.0


def settings(pol):
    """(expected s, overrun factor, quiet s) from a loaded daemon policy (None: the defaults)."""
    pol = pol or {}
    return (float(pol.get('eta_default') or DEFAULT_ETA_S), float(pol.get('eta_overrun') or DEFAULT_OVERRUN),
            float(pol.get('eta_quiet') or DEFAULT_QUIET_S))


def grade(it, now, last_t=None, default_eta_s=DEFAULT_ETA_S, overrun=DEFAULT_OVERRUN, quiet_s=DEFAULT_QUIET_S):
    """-> None (not claimed, or waiting on something: not being worked on), else
    {eta_s, elapsed_s, limit_s, last_t, quiet_s, level}. `eta_s` is the expected time from the claim."""
    if it.get('state') != 'claimed' or it.get('waiting') or not it.get('claim_t'):
        return None
    claim_t = it['claim_t']
    eta_s = float(default_eta_s)
    elapsed = max(0.0, now - claim_t)
    last = max(claim_t, last_t or 0)
    quiet = max(0.0, now - last)
    limit = eta_s * overrun
    if elapsed <= eta_s:
        level = 'ok'
    elif elapsed <= limit:
        level = 'over'
    else:
        level = 'stuck' if quiet >= quiet_s else 'slow'
    return {'eta_s': eta_s, 'elapsed_s': elapsed, 'limit_s': limit, 'last_t': last, 'quiet_s': quiet,
            'level': level}


def fmt(s):
    """Seconds -> '45s' / '12m' / '1h05m'."""
    s = max(0, int(s))
    if s < 60:
        return f'{s}s'
    if s < 3600:
        return f'{s // 60}m'
    return f'{s // 3600}h{s % 3600 // 60:02d}m'
