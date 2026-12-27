"""R10651 (R10370-3, R10596, R10626): which steps of a tick have something to do now.

The run loop used to run all ~30 steps of Tick.run every `interval` (60 s) whether or not anything had happened; the
git-heavy ones (waits on commits, restart waits, merge landings) made a tick 10-90 s under load and held up
dispatch. Each step only has work after one kind of event, so in the run loop (`tick(..., gated=True)`) a step runs
only when one of its triggers fired since the last tick of this process:

  board    the board changed (its last seq moved): answers, cancels, grants, posts, done/wait cards, notes.
           R14987: the run loop learns it from the board service (boardwatch.py: a held /api/member/watch), not
           from a file under _board
  turn     a resident turn ended (R17952: one the agent ran by itself too) or an instance stopped (the
           supervisors' turn_poke; an instance process or a
           kept process (`ab proc add --keep`, a proc: wait) that exits writes it too, procwatch.py; R19938: so does
           the owner executor once it saved an instance as ended or idle, core.ended_wakes)
  control  a file the console or the operator writes for the daemon changed (decisions, the policy file, the
           instance registry, rewinds, the Cooperate switch, the plan file)
  head     a family code repo's HEAD moved (a merge landed, a direct commit), a merge train ended, the cloud push
           thread saw base and the cloud move, this family's or a sibling family's console restarted, or the set
           of waits on commits changed
  due      the step's own next due moment (due_moments below) has come
  sweep    R14987: the watchdog wake (at least SWEEP_S between two): it runs NO step. It only makes the tick
           self-check its event sources (Tick.selfcheck: the board watch thread alive, the wake socket's port
           files in place) and look at every marker once, so a change nobody rang about (a hand edit of the plan
           or the policy, a commit made by hand in a code repo) is still seen -- as the control / head event it
           is, which then runs the steps that event triggers. No step has `sweep` as its only way to run: every
           periodic step has a due moment instead (R14491: before, kept_procs, eta_holds and the idle health checks
           ran only on the full sweep, and merges missed turn ends)
  startup  the first tick of this daemon process: every step runs (restart waits are met after a restart)

Per step, its inputs and the events that change them (R14491; keep this table and STEPS in step):
  rotations           an idle instance's context / plan limit (set at turn end), no    turn, control
                      background job of its own in flight (R17952)
  cancelled_claims    a cancelled card still held                                       board, control
  cancelled_branches  a cancelled card's branch                                         board, control
  stopping            instances asked to stop (pause, policy) and their turns           board, turn, control
  merges              ready branches (a turn ends / instance stops with one), done      board, turn, head,
                      cards, deliveries, rewinds, the Cooperate switch, a train ended,  control, due
                      the merge round's cadence (due)
  merge_landings      merge records vs the code repo HEAD                               board, head
  knowledge_cards     a card took effect (done / merged / cancelled)                    board
  stale_merges        awaiting-merge records, looked at every STALE_EVERY               due
  release_retries     worktrees not released yet (retry time)                           turn, due
  lost_handovers      answers handed to an instance that then ended                     board, turn, control
  wakes               replies for a holder; needs it idle and a free slot               board, turn, control
  authorizations      a grant for an instance without a worktree; needs a free slot     board, turn, control
  limit_resumes       plan-limit cut turns; the limit's reset (due)                     turn, control, due
  orphan_replies      answers whose asker has no live instance left                     board, turn, control
  kept_procs          kept processes and proc: waits: their exit (procwatch -> turn),   board, turn, due
                      a new proc: wait (board); a pid this machine can not watch: due
  eta_holds           claimed cards of instances held by a plan limit; its reset (due)  board, turn, control, due
  consoles            console restart cards, the console record (own and siblings')     board, head, control
  wait_commits        commit waits vs the code repo HEAD                                head
  restart_waits       restart waits vs the processes' start                             head
  gate_waits          merges:/count: gates and rechecks; a recheck's deadline and the   board, head, due
                      count over other families' boards (no event of ours: COUNT_EVERY)
  deadline_waits      wait deadlines                                                    due
  user_waits          user waits whose asker ended and whose answer was read            board, turn, control
  denials             the turns that ended                                              turn
  health (observe)    an idle resident process: its exit (procwatch -> turn); a hung    turn, control, due
                      one answers no health request (HEALTH_EVERY, HEALTH_RETRY)
A step that only moves its own clock (compact, archive, retire marks, memory snapshot, guardrails) and the dispatch
are ALWAYS.

Steps marked ALWAYS run every tick: reading the board, observing running turns, reconcile and the dispatch
(proposals) are what a tick exists for; the periodic upkeep steps (compact, archive, retire marks, memory snapshot)
check their own period first and return at once (R14207: compact, archive and the memory snapshot then also skip
when nothing they work on changed since their last run; the period is only how often at most). `tick()` outside the run loop (`daemon tick`, the tests, the
console) is not gated: every step runs, as before.

Each tick compares the markers below with those kept in this process (STATE); a daemon restart starts with a full
tick. board, turn (R19938: before the registry) and head are kept as read at the start of the tick (R19594: a train
that ends while a tick runs is the next tick's event); control as it is after the tick, which writes some of those files itself (instances.json).
`wake_token(fdir)` is what the run loop reads between ticks besides the board and turn pokes, each time it is woken
(R14207: wakeup.py; it no longer reads them on a timer)."""
import hashlib
import os
import time

from ..control.common import paths
from .registry import runtime_dir

BOARD, TURN, CONTROL, HEAD, DUE, SWEEP, STARTUP = 'board', 'turn', 'control', 'head', 'due', 'sweep', 'startup'
ALWAYS = frozenset({'always'})
FULL = frozenset({STARTUP})        # every step runs on this (R14987: the sweep no longer does)
SWEEP_S = 3600.0    # the watchdog wake's period at least (R10596; R14145 Q7a: an hour, was 5 min; R14987: it runs no
                    # step, only the self-check): a policy `interval` under it (e.g. a 60s one kept in an older global
                    # policy file) does not wake the run loop more often while its wake socket is open (cli.cmd_run)
HEALTH_EVERY = 3600.0   # R14987: an idle resident instance is asked for its health this often at least (a hung one;
                        # a process that ends is seen at once through procwatch)
HEALTH_RETRY = 60.0     # ... and this soon again while one did not answer (MAX_HEALTH_MISSES in a row = gone)
COUNT_EVERY = 3600.0    # R14987: count: gates and rechecks count other families' boards, whose changes ring nothing here
KEPT_POLL = 3600.0      # R14987: a kept process this machine can not wait on (procwatch.unwatchable) is looked at so often
HEARTBEAT_RETRY = 30.0  # R15611: s after a failed lease renewal (the lease is 10 min) the owner executor tries again
START_RETRY = 60.0      # R18251: s until a member's executor tries a ready card again that it could not start (start_retry)
HEALTH_DUE = 'health'   # the due_moments key of the idle health checks (observe; not a step of STEPS)

# (step, triggers) in the order Tick.run runs them (R10596: the order inside a group is kept)
STEPS = (
    ('proposals', ALWAYS),                                   # dispatch: what every tick is for
    ('rotations', {TURN, CONTROL}),
    ('cancelled_claims', {BOARD, CONTROL}),
    ('cancelled_branches', {BOARD, CONTROL}),
    ('stopping', {BOARD, TURN, CONTROL}),
    ('merges', {BOARD, TURN, HEAD, CONTROL, DUE}),           # R14491: a turn end makes a branch ready
    ('merge_landings', {BOARD, HEAD}),
    ('knowledge_cards', {BOARD}),                            # R11131-1: a card took effect (done / merged / cancelled)
    ('stale_merges', {DUE}),
    ('release_retries', {TURN, DUE}),
    ('lost_handovers', {BOARD, TURN, CONTROL}),              # R14987: turn: the instance handed to ended
    ('wakes', {BOARD, TURN, CONTROL}),                       # R14987: turn: the holder idle / a slot free now
    ('authorizations', {BOARD, TURN, CONTROL}),              # R14987: turn: a slot free now
    ('limit_resumes', {TURN, CONTROL, DUE}),
    ('orphan_replies', {BOARD, TURN, CONTROL}),              # R14987: turn: the asker's last instance ended
    ('kept_procs', {BOARD, TURN, DUE}),                      # R14987: procwatch writes turn_poke when one exits
    ('eta_holds', {BOARD, TURN, CONTROL, DUE}),              # R14987: the hold starts at a turn end, ends when due
    ('consoles', {BOARD, HEAD, CONTROL}),
    ('wait_commits', {HEAD}),
    ('restart_waits', {HEAD}),
    ('gate_waits', {BOARD, HEAD, DUE}),                      # R14987: recheck deadlines, other families' counts
    ('deadline_waits', {DUE}),
    ('user_waits', {BOARD, TURN, CONTROL}),                  # R14987: turn: the asking instance ended
    ('denials', {TURN}),
    ('compact_board', ALWAYS),
    ('archive', ALWAYS),
    ('retire_marks', ALWAYS),
    ('memory_snapshot', ALWAYS),
    ('guardrails', ALWAYS),                                  # R12178: once a day, its own day key
)
# R14519: a member's executor (Tick executor=True, core_executor) runs only these, in this order; the rest of STEPS
# is the host daemon's global work. A member's executor runs them all every tick; what wakes it for one (R18251): the
# call it holds on the host (boardwatch.HostWatch), its instances' turn ends and exits, the moments of
# executor_due_moments. R15611 (R15527-1): the owner's executor runs gated (cli.cmd_executor --owner, Tick gated=True), each
# step by the triggers above as in the daemon -- STEPS' rows for the shared steps, EXECUTOR_TRIGGERS for its own --,
# with its markers kept apart from a daemon's of the same family (slot EXECUTOR).
EXECUTOR_STEPS = ('heartbeats', 'executor_starts', 'rotations', 'cancelled_claims', 'cancelled_branches', 'stopping',
                  'release_retries', 'wakes', 'authorizations', 'limit_resumes', 'kept_procs', 'eta_holds',
                  'member_restarts')     # R14600
EXECUTOR_TRIGGERS = {
    'heartbeats': {DUE},                 # the leases' renewal, HEARTBEAT_S apart (a start renews at once itself)
    'executor_starts': ALWAYS,           # the dispatch: the daemon's start / scale proposals (it rings after its tick)
    'member_restarts': ALWAYS,           # a member's only (no-op on the owner's machine)
}
EXECUTOR = 'executor'                    # the STATE slot of the owner executor's gated ticks
TRIGGERS = {**dict(STEPS), **EXECUTOR_TRIGGERS}
HOLD_PREFIX = {'rotations': 'rotate:', 'wakes': 'wake:'}   # held-action keys of a step (Tick.hold) besides proposals'
NOTE_STATUSES = {BOARD, TURN, CONTROL}      # registry instance status (R8254): claims and turns decide it
HEALTH = {TURN, CONTROL}                    # + due (HEALTH_DUE): a hung resident process (R10626, R14987)

STATE = {}       # normcase family dir -> markers after this process's last gated tick


def _key(fdir, slot=''):
    k = os.path.normcase(os.path.abspath(fdir))
    return f'{k}#{slot}' if slot else k


def runs(step, fired, due=None, now=0.0):
    """-> True when `step` runs in a tick where `fired` (a set of trigger names) fired; `due` = its due moment."""
    trig = TRIGGERS.get(step, ALWAYS)
    if trig is ALWAYS or fired & FULL:
        return True
    if fired & trig:
        return True
    return DUE in trig and due is not None and now >= due


def _mtime(p):
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return 0


def control_files(fdir):
    from .policy import global_policy_path
    p, rt = paths(fdir), runtime_dir(fdir)
    return [p['decisions'], p['plan'], global_policy_path() or '', os.path.join(rt, 'instances.json'),
            os.path.join(rt, 'rewinds.json'), os.path.join(rt, 'cooperate.json'), os.path.join(rt, 'own_devices.json')]


def control_token(fdir):
    return tuple(_mtime(f) for f in control_files(fdir) if f)


def read_head(repo, ref=None):
    """-> the commit `repo`'s HEAD points at, read from its files (no git process: this is polled every poke_poll);
    '' when it can not be read. A worktree's `.git` file and packed refs are followed. `ref` (refs/heads/<branch>):
    that ref's commit instead of HEAD's; a bare repository is read too."""
    try:
        gd = os.path.join(repo, '.git')
        if not os.path.exists(gd):
            gd = repo
        if os.path.isfile(gd):
            with open(gd, encoding='utf-8') as fh:
                line = fh.read().strip()
            gd = os.path.normpath(os.path.join(repo, line.split(':', 1)[1].strip())) if line.startswith('gitdir:') else gd
        if not ref:
            with open(os.path.join(gd, 'HEAD'), encoding='utf-8') as fh:
                head = fh.read().strip()
            if not head.startswith('ref:'):
                return head
            ref = head[4:].strip()
        common = gd
        cd = os.path.join(gd, 'commondir')
        if os.path.isfile(cd):
            with open(cd, encoding='utf-8') as fh:
                common = os.path.normpath(os.path.join(gd, fh.read().strip()))
        for base in (gd, common):
            f = os.path.join(base, *ref.split('/'))
            if os.path.isfile(f):
                with open(f, encoding='utf-8') as fh:
                    return fh.read().strip()
        with open(os.path.join(common, 'packed-refs'), encoding='utf-8') as fh:
            for ln in fh:
                parts = ln.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except (OSError, IndexError):
        pass
    return ''


_REPOS = {}


def code_repos(fdir):
    """The family's code repos (its Code repos and the repo this code runs from), looked up once per process."""
    k = _key(fdir)
    if k not in _REPOS:
        from . import loaded
        repos = list(loaded.dev_repos(fdir))
        try:
            own = loaded.repo_root()
        except Exception:
            own = None
        repos += [own] if own else []
        _REPOS[k] = sorted({os.path.normcase(os.path.abspath(r)) for r in repos if r})
    return _REPOS[k]


def head_token(fdir):
    """The code repos' HEADs, the merge trains ended in this process and the console record's mtime (a console
    restart: its `restart:console` waits, R10626). R14987: also the sibling families' console records (one console
    serves them all and writes only its home family's record; console.write_record rings every sibling's runtime
    dir) and the cloud push thread's changes (base and the cloud moved: merges joins them)."""
    from . import cloudsync, console, mergequeue
    return (tuple(read_head(r) for r in code_repos(fdir)), mergequeue.ended(),
            _mtime(console.record_path(fdir)), tuple(_mtime(console.record_path(d)) for d in console._sibling_dirs(fdir)),
            getattr(cloudsync.PUSHER, 'changes', 0))


def wake_token(fdir):
    """What the run loop watches between ticks besides the board and turn pokes (R10651): a change from
    wake_base ends the wait. R10866: so does a plan the head thread finished since the last
    tick applied its plans (headclock seq vs taken), and the removals of merged worktrees that ended (treedrop)."""
    from . import headclock, treedrop
    return control_token(fdir), head_token(fdir), headclock.seq(fdir), treedrop.seq(fdir)


def wake_base(fdir, heads):
    """Called after the tick; `heads` = head_token as read before it, so a HEAD that moved during it wakes the loop
    (R19594). The control files are read now: the tick writes some of them itself."""
    from . import headclock, treedrop
    return control_token(fdir), heads, headclock.taken(fdir), treedrop.taken(fdir)


def wait_token(items):
    """A digest of the waits a head step acts on (claimed cards waiting with a commit or a restart gate):
    a new or settled one counts as a head event (R10626: '或有新等待'). R12137: so does a waiting card's merge
    record marked merged / dropped (its restart wait is judged by the commit it landed as)."""
    h = hashlib.sha1()
    for it in sorted(items.values(), key=lambda i: i['seq']):
        w = it.get('waiting') if it.get('state') == 'claimed' else None
        if w:
            m = it.get('merge') or {}
            h.update(repr((it['id'], w.get('commit'), w.get('pending'), m.get('state'), m.get('landed'))
                          ).encode('utf-8', 'replace'))
    return h.hexdigest()


def head_mark(fdir, items):
    """What the head trigger compares. A tick reads it once, for `fired` and `record` alike (R19594)."""
    return head_token(fdir), wait_token(items)


def fired(fdir, now, board_seq, turn_tok, head, sweep_s, slot=""):
    """-> the set of triggers that fired since this process's last gated tick of `fdir` (all of FULL on the first).
    SWEEP (R14987): SWEEP_S since the last one -- the tick self-checks, no step runs for it (runs)."""
    st = STATE.get(_key(fdir, slot))
    if st is None:
        return {STARTUP, SWEEP, BOARD, TURN, CONTROL, HEAD}
    out = set()
    if board_seq != st.get('board'):
        out.add(BOARD)
    if turn_tok != st.get('turn'):
        out.add(TURN)
    if control_token(fdir) != st.get('control'):
        out.add(CONTROL)
    if head != st.get('head'):
        out.add(HEAD)
    if now - (st.get('sweep_t') or 0) >= sweep_s:
        out.add(SWEEP)
    return out


def dues(fdir, slot=""):
    """-> {step: due moment} kept by the last gated tick."""
    return dict((STATE.get(_key(fdir, slot)) or {}).get('due') or {})


def record(fdir, now, board_seq, turn_tok, head, fired_now, due, slot=""):
    """After a gated tick: keep the due moments and the markers -- board, turn and head as given to `fired` (what
    changed since is the next tick's), control as it is now (the tick's own writes included)."""
    k = _key(fdir, slot)
    prev = STATE.get(k) or {}
    STATE[k] = {'board': board_seq, 'turn': turn_tok, 'control': control_token(fdir), 'head': head, 'due': due,
                'sweep_t': now if fired_now & (FULL | {SWEEP}) else prev.get('sweep_t', now)}


def record_due(fdir, due, slot=""):
    """R18251: only the due moments, after a member executor's tick: it is not gated and compares no markers."""
    STATE[_key(fdir, slot)] = {'due': due}


def due_now(due, now):
    """-> True when the due moment `due` (of a step, or HEALTH_DUE) has come."""
    return isinstance(due, (int, float)) and now >= due


def next_due(fdir, after, slot=""):
    """-> the earliest due moment after `after` (the run loop sleeps until it at most), None when none."""
    ts = [t for t in ((STATE.get(_key(fdir, slot)) or {}).get('due') or {}).values()
          if isinstance(t, (int, float)) and t > after]
    return min(ts) if ts else None


def due_moments(tick):
    """-> {step: the next moment it has work by the clock alone} (R10626: 等截止、额度续做、删除重试、未落地清理, and
    the next merge round; R14987: a plan-limit hold's end (eta_holds), a recheck's deadline and the next count over
    other families (gate_waits), a kept process that can not be waited on (kept_procs), the idle health checks
    (HEALTH_DUE)), from what the tick has in memory; a step with nothing pending is left out."""
    from ..board import merge_tracked
    from ..board_waits import wait_deadline_at
    from .core_lib import release_due
    out = {}
    dflt = tick.pol.get('wait_deadline_default')
    ts = [wait_deadline_at(it['waiting'], dflt) for it in tick.items.values()
          if it.get('state') == 'claimed' and (it.get('waiting') or {}).get('pending')]
    ts = [t for t in ts if t is not None]
    if ts:
        out['deadline_waits'] = min(ts)
    pl = tick.reg.data.get('plan_limit')
    if isinstance(pl, dict) and pl.get('until') and any(r.get('limit_cut') for r in tick.reg.active()):
        out['limit_resumes'] = pl['until']
    ts = [release_due(r) for r in tick.reg.instances.values()]
    ts = [t for t in ts if t is not None]
    if ts:
        out['release_retries'] = min(ts)
    if any(merge_tracked(it) and (it.get('merge') or {}).get('state') in ('pending', 'failed')
           for it in tick.items.values()):     # R12137: a waiting card's branch too
        out['stale_merges'] = (tick.reg.data.get('stale_merge_t') or 0) + tick.STALE_EVERY
    rnd = tick.reg.data.get('merge_round')
    if isinstance(rnd, dict) and rnd.get('wait'):
        t = rnd.get('latest') if rnd.get('wait') in ('console', 'daemon') else rnd.get('next')
        if isinstance(t, (int, float)):
            out['merges'] = t
    # R14987 (R14491): the steps that ran only on the full sweep get a moment of their own
    from ..eta import held
    data = tick.reg.data
    if isinstance(pl, dict) and isinstance(pl.get('until'), (int, float)) and any(
            held(tick.reg.instances.get(it.get('instance')), data, tick.now)
            for it in tick.items.values() if it.get('state') == 'claimed' and it.get('instance') in tick.reg.instances):
        out['eta_holds'] = pl['until']      # the hold's last moment is when the limit resets
    ts, counted = [], False
    for it in tick.items.values():
        r = it.get('recheck')
        if it.get('state') == 'done' and isinstance(r, dict) and not r.get('fired'):
            ts.append(wait_deadline_at(r, dflt))
            counted = counted or any(str(o).startswith('count:') for o in r.get('on') or ())
    ts = [t for t in ts if t is not None]
    if counted:
        ts.append((data.get('gate_waits_t') or 0) + COUNT_EVERY)
    if ts:
        out['gate_waits'] = min(ts)
    if data.get('kept_unwatched'):
        out['kept_procs'] = (data.get('kept_procs_t') or 0) + KEPT_POLL
    if getattr(tick.rt, 'health', None) is not None and not getattr(tick, 'split', False):
        idle = [r for r in tick.reg.active() if r.get('state') in ('active', 'rotating', 'stopping')
                and not (r.get('turn') or {}).get('running')]
        if idle:
            gap = HEALTH_RETRY if any(r.get('health_misses') for r in idle) else HEALTH_EVERY
            out[HEALTH_DUE] = (data.get('health_t') or 0) + gap
    return out


def executor_due_moments(tick):
    """R15611: -> due_moments for the owner executor's gated tick: only its own steps' moments and the idle health
    checks (observe is its), plus the leases' renewal (heartbeats, HEARTBEAT_S after the last one while instances
    live); the daemon's steps' moments (merges, deadline_waits ...) are the daemon's to wake for. R18251: a member's
    executor also has a moment for a ready card it could not start (start_retry)."""
    from .boardport import HEARTBEAT_S
    out = {k: t for k, t in due_moments(tick).items() if k in EXECUTOR_STEPS or k == HEALTH_DUE}
    if tick.reg.active():
        t = (tick.reg.data.get('heartbeat_t') or 0) + HEARTBEAT_S
        out['heartbeats'] = t if t > tick.now else tick.now + HEARTBEAT_RETRY   # the last one failed: try again
    if getattr(tick, 'member_exec', False):
        t = start_retry(tick)
        if t is not None:
            out['executor_starts'] = t
    return out


def start_retry(tick):
    """R18251: -> when a member's executor looks again at a ready card it did not start, None when nothing of the
    kind waits. What held it may end without ringing this machine: the plan limit (its reset), today's budget (the
    next day), the host's refusal (Cooperate off; another machine of theirs worked on it and counts as online) or
    another family's turns (START_RETRY). Its own turns filling the slots: none, a turn end rings."""
    if not tick.member_ready():
        return None
    until = tick.plan_limit()
    if until:
        return until
    if tick.over_budget():
        d = time.localtime(tick.now)
        return time.mktime((d.tm_year, d.tm_mon, d.tm_mday + 1, 0, 0, 0, 0, 0, -1))
    cap = tick.pol['max_concurrent_turns']
    if cap is not None and sum(1 for r in tick.reg.active() if r['turn'].get('running')) >= cap:
        return None
    return tick.now + START_RETRY
