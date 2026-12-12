"""R10651 (R10370-3, R10596, R10626): which steps of a tick have something to do now.

The run loop used to run all ~30 steps of Tick.run every `interval` (60 s) whether or not anything had happened; the
git-heavy ones (waits on commits, restart waits, merge landings) made a tick 10-90 s under load and held up
dispatch. Each step only has work after one kind of event, so in the run loop (`tick(..., gated=True)`) a step runs
only when one of its triggers fired since the last tick of this process:

  board    the board changed (its last seq moved): answers, cancels, grants, posts, done/wait cards
  turn     a resident turn ended or an instance stopped (the supervisors' turn_poke)
  control  a file the console or the operator writes for the daemon changed (decisions, the policy file, the
           instance registry, rewinds, the Cooperate switch, the plan file)
  head     a family code repo's HEAD moved (a merge landed, a direct commit), a merge train ended, the console
           restarted, or the set of waits on commits changed
  due      the step's own next due moment (due_moments below) has come
  sweep    the hourly safety net (policy `interval`, at least SWEEP_S; R14207: was 5 minutes): every step runs,
           so nothing is missed for longer. Instance exits wake the loop themselves (procwatch.py)
  startup  the first tick of this daemon process: every step runs (restart waits are met after a restart)

Steps marked ALWAYS run every tick: reading the board, observing running turns, reconcile and the dispatch
(proposals) are what a tick exists for; the periodic upkeep steps (compact, archive, retire marks, memory snapshot)
check their own period first and return at once (R14207: compact, archive and the memory snapshot then also skip
when nothing they work on changed since their last run; the period is only how often at most). `tick()` outside the run loop (`daemon tick`, the tests, the
console) is not gated: every step runs, as before.

Each tick reads the markers below once; their values after the tick (its own writes included) are kept in this
process (STATE), so the next tick compares against them and a daemon restart starts with a full tick.
`wake_token(fdir)` is what the run loop reads between ticks besides the board and turn pokes, each time it is woken
(R14207: wakeup.py; it no longer reads them on a timer)."""
import hashlib
import os

from ..control.common import paths
from .registry import runtime_dir

BOARD, TURN, CONTROL, HEAD, DUE, SWEEP, STARTUP = 'board', 'turn', 'control', 'head', 'due', 'sweep', 'startup'
ALWAYS = frozenset({'always'})
FULL = frozenset({SWEEP, STARTUP})        # every step runs on these
SWEEP_S = 3600.0    # the safety net's period at least (R10596; R14145 Q7a: an hour, was 5 min): a policy `interval`
                    # under it (e.g. a 60s one kept in an older global policy file) neither runs a full tick nor wakes
                    # the run loop more often while its wake socket is open (cli.cmd_run)

# (step, triggers) in the order Tick.run runs them (R10596: the order inside a group is kept)
STEPS = (
    ('proposals', ALWAYS),                                   # dispatch: what every tick is for
    ('rotations', {TURN, CONTROL}),
    ('cancelled_claims', {BOARD, CONTROL}),
    ('cancelled_branches', {BOARD, CONTROL}),
    ('stopping', {BOARD, TURN, CONTROL}),
    ('merges', {BOARD, HEAD, CONTROL, DUE}),
    ('merge_landings', {BOARD, HEAD}),
    ('knowledge_cards', {BOARD}),                            # R11131-1: a card took effect (done / merged / cancelled)
    ('stale_merges', {DUE}),
    ('release_retries', {TURN, DUE}),
    ('lost_handovers', {BOARD, CONTROL}),
    ('wakes', {BOARD, CONTROL}),
    ('authorizations', {BOARD, CONTROL}),
    ('limit_resumes', {TURN, CONTROL, DUE}),
    ('orphan_replies', {BOARD, CONTROL}),
    ('kept_procs', set()),                                   # sweep only (R10626): a pid we are not the parent of
    ('eta_holds', {BOARD}),                                  # + sweep: a plan-limit hold seen on the clock
    ('consoles', {BOARD, HEAD, CONTROL}),
    ('wait_commits', {HEAD}),
    ('restart_waits', {HEAD}),
    ('gate_waits', {BOARD, HEAD}),
    ('deadline_waits', {DUE}),
    ('user_waits', {BOARD, CONTROL}),
    ('denials', {TURN}),
    ('compact_board', ALWAYS),
    ('archive', ALWAYS),
    ('retire_marks', ALWAYS),
    ('memory_snapshot', ALWAYS),
    ('guardrails', ALWAYS),                                  # R12178: once a day, its own day key
)
TRIGGERS = dict(STEPS)
HOLD_PREFIX = {'rotations': 'rotate:', 'wakes': 'wake:'}   # held-action keys of a step (Tick.hold) besides proposals'
NOTE_STATUSES = {BOARD, TURN, CONTROL}      # registry instance status (R8254): claims and turns decide it
HEALTH = {TURN, CONTROL}                    # + sweep: a resident process that died without a turn_poke (R10626)

STATE = {}       # normcase family dir -> markers after this process's last gated tick


def _key(fdir):
    return os.path.normcase(os.path.abspath(fdir))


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
            os.path.join(rt, 'rewinds.json'), os.path.join(rt, 'cooperate.json')]


def control_token(fdir):
    return tuple(_mtime(f) for f in control_files(fdir) if f)


def read_head(repo):
    """-> the commit `repo`'s HEAD points at, read from its files (no git process: this is polled every poke_poll);
    '' when it can not be read. A worktree's `.git` file and packed refs are followed."""
    try:
        gd = os.path.join(repo, '.git')
        if os.path.isfile(gd):
            with open(gd, encoding='utf-8') as fh:
                line = fh.read().strip()
            gd = os.path.normpath(os.path.join(repo, line.split(':', 1)[1].strip())) if line.startswith('gitdir:') else gd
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
    restart: its `restart:console` waits, R10626). A sibling family's console is seen by the sweep."""
    from . import console, mergequeue
    return (tuple(read_head(r) for r in code_repos(fdir)), getattr(mergequeue.RUNNER, 'ended', 0),
            _mtime(console.record_path(fdir)))


def wake_token(fdir):
    """What the run loop watches between ticks besides the board and turn pokes (R10651): a change from
    wake_base (read after the tick) ends the wait. R10866: so does a plan the head thread finished since the last
    tick applied its plans (headclock seq vs taken)."""
    from . import headclock
    return control_token(fdir), head_token(fdir), headclock.seq(fdir)


def wake_base(fdir):
    from . import headclock
    return control_token(fdir), head_token(fdir), headclock.taken(fdir)


def wait_token(items):
    """A digest of the waits a head step acts on (claimed cards waiting with a commit or a restart / merges gate):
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


def fired(fdir, now, board_seq, turn_tok, items, sweep_s):
    """-> the set of triggers that fired since this process's last gated tick of `fdir` (all of FULL on the first)."""
    st = STATE.get(_key(fdir))
    if st is None:
        return {STARTUP, SWEEP, BOARD, TURN, CONTROL, HEAD}
    out = set()
    if board_seq != st.get('board'):
        out.add(BOARD)
    if turn_tok != st.get('turn'):
        out.add(TURN)
    if control_token(fdir) != st.get('control'):
        out.add(CONTROL)
    if head_token(fdir) != st.get('head') or wait_token(items) != st.get('waits'):
        out.add(HEAD)
    if now - (st.get('sweep_t') or 0) >= sweep_s:
        out.add(SWEEP)
    return out


def dues(fdir):
    """-> {step: due moment} kept by the last gated tick."""
    return dict((STATE.get(_key(fdir)) or {}).get('due') or {})


def record(fdir, now, board_seq, turn_tok, items, fired_now, due):
    """After a gated tick: keep the markers as they are now (the tick's own writes included) and the due moments."""
    k = _key(fdir)
    prev = STATE.get(k) or {}
    STATE[k] = {'board': board_seq, 'turn': turn_tok, 'control': control_token(fdir), 'head': head_token(fdir),
                'waits': wait_token(items), 'due': due,
                'sweep_t': now if fired_now & FULL else prev.get('sweep_t', now)}


def next_due(fdir, after):
    """-> the earliest due moment after `after` (the run loop sleeps until it at most), None when none."""
    ts = [t for t in ((STATE.get(_key(fdir)) or {}).get('due') or {}).values()
          if isinstance(t, (int, float)) and t > after]
    return min(ts) if ts else None


def due_moments(tick):
    """-> {step: the next moment it has work by the clock alone} (R10626: 等截止、额度续做、删除重试、未落地清理, and
    the next merge round), from what the tick has in memory; a step with nothing pending is left out."""
    from ..board import merge_tracked
    from ..board_waits import wait_deadline_at
    from .core_lib import RELEASE_RETRIES, RELEASE_RETRY_SECS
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
    ts = [(r['release_retry'].get('t') or 0) + RELEASE_RETRY_SECS for r in tick.reg.instances.values()
          if isinstance(r.get('release_retry'), dict) and r['release_retry'].get('n', 0) < RELEASE_RETRIES
          and r.get('worktree_released') is False]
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
    return out
