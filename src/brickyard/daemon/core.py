"""One daemon tick: observe -> report status -> reconcile -> decide -> actuate. Deterministic given
(files, runtime answers, now); `run` just repeats it.

Order inside a tick:
  1. observe   finished turns (runtime.alive / telemetry): spend, context %, plan usage; an instance
               holding no claim ends (one task per instance); an idle instance whose resident process is gone (runtime.health) is marked failed
  2. status    write `_status/<wl>/<inst>.json` for every instance the daemon runs (so reconcile sees them)
  3. reconcile the core control plane (proposals.json, dashboard.md), cap = policy max_total
  4. proposals in policy -> approve `by: "policy"` and actuate; out of policy -> left for the user
               (approved by the user -> actuated even if out of policy)
  5. rotation  context tokens >= rotate_at_tokens, or the instance posted a hand-off: ask for the hand-off turn,
               then start the successor only after the hand-off exists and the predecessor's turn ended
  6. stopping  paused instances, once their turn in flight ended: the cards they hold go back to the queue, then stop
  7. wakes     an answered question / a user note for the idle instance that holds its card (plan-limit resumes
               go through deliver() too; R13913: reconcile unblock/stale wake nobody): one more turn (`send`). New ready
               work wakes no one (R5216): reconcile's backlog scale starts a fresh instance for it
  7b. orphans  R646: a question to the user answered after its asker's instance stopped (no live long instance
               of that workload): a request to the workload when what it asked about is unfinished, else marked
               read for it (ab read) so the user's task leaves Working
  7c. kept     R1688: a process registered with `ab proc add --keep` that is gone: one card to its on_exit
               (workload or user), then the entry is forgotten; R1709 on_exit=restart: its cmd runs again
               (at most 3 times an hour, then the card)
  7d. eta      R7217: a claimed item whose instance is held by a plan usage limit: the held moment is recorded
               (registry eta_held) so its time counts from the resume. R11095-6: a stuck item gets no check card
               and no question; it is only red in the console (views_tasks.eta_alerts)
  8. console   a restart-console request the user answered: approve -> stop + start the recorded console
               (daemon/console.py), then a notice back to whoever asked; and when the console's code is newer
               than the running console, one such request to the user (policy propose_console_restart, default on);
               with policy auto_restart (default on, R397) it restarts the console itself once merges settled
  9. denials   R315: tool calls a permission check refused, read from every ended turn's raw output
               (runtime.turn_audit); a kind refused 2+ times (turnaudit.denial_key; any chained command is one
               kind) is written, with what to do instead, into the family's own Just-in-time skill
               skills/jit/denied/RULE.md and committed to the plan repo (daemon/deniedskill.py; R6087, user
               answer R6065: no question to the user any more). R423: only turns ended after it first ran;
               not when the current grants would now allow it
 10. save registry, action log; refresh the dashboard if anything happened
Nothing spends while today's spend >= usd_per_day (turns in flight finish). Both usd_per_day and
max_concurrent_turns count every family next to this one (R3143, registry.sibling_registries), not just its own.

Where the steps live (R11632): this file keeps Tick's state, the shared helpers (log/hold/save, budget, turn
slots, worktree release) and run(); each block is a mixin next to it: 1/2/6 observe, status, stopping in
core_lifecycle.py; 3/4 proposals and starting instances in core_starts.py; 5/5b rotation and cancelled work in
core_handover.py; 7-7d wakes, orphans, kept, eta in core_wakes.py; 8/9 console restarts and
denials in core_console.py; waits settling and housekeeping in core_waits.py; the merge train, deliveries and
landings in core_merges.py; cooperation and cloud sync in core_cloud.py; R14519: a member's executor mode (only
the working half, the board over the host's API: boardport.RemoteBoard) in core_executor.py. Module-level helpers and constants
shared by them are in core_lib.py (re-exported here).
"""
import functools
import os
import time

from ..boardclient import ServiceError
from .boardport import owner_port
from ..control.common import iso, now as _now, paths, read_json
from ..control.reconcile import load_policy as load_control_policy, read_decisions, reconcile
from ..lock import FileLock, LockTimeout
from ..procs import pid_alive  # noqa: F401  (re-exported)
from . import clocks, console, headclock, mergequeue, plnclean, procwatch, progress, proposer, treedrop, worktrees
from ..resident import TURN_POKE_FILE, read_turn_poke, write_turn_poke
from .policy import load_policy, read_policy_raw
from .registry import (Registry, action, day_of, others_running, others_spent_on, plan_limit_current, plan_usage_of,
                       runtime_dir, sibling_registries, work_lock)
from .core_cloud import CloudSteps
from .core_console import ConsoleSteps
from .core_executor import ExecutorSteps
from .core_handover import HandoverSteps
from .core_hostrun import HostRunSteps
from .core_lib import (ACTUATED_KINDS, DEFAULT_ACCOUNT, DENIALS_V, MAX_FAILS,  # noqa: F401
                       MAX_HEALTH_MISSES, MODEL_BLOCK_S, PLAN_LIMIT_FALLBACK, RELEASE_RETRIES, RELEASE_RETRY_SECS,
                       RELEASE_RETRY_LONG_SECS, RESIDENT_KEYS, release_due, WAIT_MISSING_AFTER, Busy, _looks_like_question, _mentions, _posix, _reply_hint,
                       _span, _unpicked, _user_pending, ended_with_host, hit_plan_limit, plan_dir_for, project_root)
from .core_lifecycle import LifecycleSteps
from .core_merges import MergeSteps
from .core_plans import PlanSteps
from .core_starts import StartSteps
from .core_waits import WaitSteps
from .core_wakes import WakeSteps


class Tick(WaitSteps, LifecycleSteps, StartSteps, HandoverSteps, WakeSteps, ConsoleSteps, MergeSteps, PlanSteps,
           CloudSteps, ExecutorSteps, HostRunSteps):
    """R11632: the tick's state, helpers and dispatch (run). The steps of whole blocks live in mixins next to it
    (core_<block>.py), sharing this object's state; module-level helpers and constants in core_lib."""
    def __init__(self, family_dir, runtime, now=None, dry_run=False, policy=None, startup=False, gated=False,
                 port=None, executor=False):
        self.family_dir = os.path.abspath(family_dir)
        self.startup = startup                   # the first tick of a `run`: what died meanwhile ended with its host
        self.gated = gated                       # R10651: the run loop's tick runs only the steps with work (clocks)
        self.fired = None                        # the triggers that fired for this tick (gated only)
        self.dues = {}                           # R14987: the due moments the last gated tick kept (clocks.dues)
        self.head_steps = []                     # R10866: steps this tick handed to the head thread (headclock)
        self.p = paths(self.family_dir)
        self.rt = runtime
        self.now = _now() if now is None else float(now)
        self.t0 = time.monotonic()               # R3342: wall() = self.now + how long this tick has run
        self.phases = {}                         # R3342: seconds per step of run(), for the slow-tick line
        self.part_text = {}                      # R16336: step -> its long parts (core_lib.note_parts), same line
        self.dry = dry_run
        self.pol = policy or load_policy(self.family_dir)
        self.read_registry()
        # R14519: the board port: a member executor's host API (boardport.RemoteBoard, given with executor=True);
        # R14985: the owner's daemon's is the family's board service with the owner token (boardport.owner_port,
        # kept between ticks: each tick reads only what changed), never the _board files themselves.
        # `assignee` = whose cards this daemon starts
        self.board = port if port is not None else owner_port(self.family_dir, clock=lambda: self.now)
        # R14532: the instances' AB_BOARD (env_for) and the briefs' `--board` name this family's board path, as
        # on the owner's machine: `ab proc` registers in its parent folder, where kept_procs reads (a root of the
        # family folder itself put a member's registrations one folder up, never seen)
        self.board.root = self.p['board']
        self.executor = bool(executor)
        self.assignee = getattr(self.board, 'member', None)
        # R14783: a member's executor (assignee set) vs the owner's (assignee None, ownerexec): what differs between
        # them (card worktrees, AB_REMOTE files, own model picks, claims moved on rotation, restart waits asked of
        # the host) follows this, the rest of the working half is the same code
        self.member_exec = self.executor and self.assignee is not None
        # R14783: the owner's executor runs, so this daemon leaves the working half to it (ownerexec)
        self.split = False
        self.split_known = None                  # R15612: tick() looked whether an owner executor runs
        self.actions = []
        self.held_seen = set()
        self.unstarted = {}                      # R2658: {workload: why its ready work got no session this tick}
        self.start_side = Ellipsis               # R16744: whose cards the start under way is for (_start_instance)
        self.itemless = set()                    # R7216: workloads whose start found no item to claim this tick
        self.cmds = runtime.tool_cmds()
        self.board_root = _posix(self.board.root)
        self.changed = False
        self.dry_starts = 0
        self.console_restart = console.restart   # tests swap this out
        self.console_code_newer = console.code_newer
        self.console_changed = console.changed   # auto_restart (R397)
        from . import selfrestart
        self.restart_code_newer = {'daemon': selfrestart.code_newer, 'console': console.code_newer}   # tests swap
        self.git = worktrees.git                 # tests swap this out
        self.merge_runner = mergequeue.RUNNER    # tests swap in a SyncRunner
        self.merge_fn = None                     # tests: fn(infos) -> results, like mergequeue.merge_train
        self.pln_home = None                     # R1169: None -> runtime.plan_pointer_home() (tests: a temp dir)
        self.pln_chain = plnclean.chain          # tests swap this out
        self._others = None                      # R3143: sibling families' registries, read on first use

    # ------------------------------------------------------------ helpers
    def read_registry(self):
        """R19938: the turn token is read before the registry: an instance the owner executor ends (saved, then the
        token advanced: ended_wakes) after this read is the next tick's turn event, not one this tick has seen."""
        self.turn0 = read_turn_poke(os.path.join(runtime_dir(self.family_dir), TURN_POKE_FILE))
        self.reg = Registry(self.family_dir, self.dry)

    def log(self, what, **kw):
        e = action(self.now, what, self.dry, **kw)
        self.actions.append(e)
        self.reg.log(e)
        if what != 'held':
            self.changed = True
        return e

    def hold(self, key, reason, summary, workload=None):
        self.held_seen.add(key)
        if self.reg.set_held(key, reason, summary, self.now):
            self.log('held', id=key, workload=workload, reason=reason, summary=summary)

    def others(self):
        """R3143: the other families' registries, read once per tick (budget and turn slots are global)."""
        if self._others is None:
            self._others = sibling_registries(self.family_dir)
        return self._others

    def spent_today(self):
        """Today's spend over all families (R3143: usd_per_day is one global budget, R3124=A)."""
        day = day_of(self.now)
        return round(self.reg.spent_on(day) + others_spent_on(self.others(), day), 6)

    def over_budget(self):
        b = self.pol['usd_per_day']
        return b is not None and self.spent_today() >= b

    def limits(self):
        cap = self.pol['turn_usd_cap']
        if cap is None:
            return None
        if cap == 'remaining':
            b = self.pol['usd_per_day']
            rem = None if b is None else round(b - self.spent_today(), 2)
            return {'max_usd': rem} if rem is not None and rem > 0 else None   # <= 0: only user-approved turns run
        return {'max_usd': float(cap)}

    def plan_limit(self):
        """R1575: the epoch second the plan window resets while a turn hit the plan usage limit, else None.
        Not a ceiling (R926 removed that): it holds only after the product actually refused a turn."""
        h = self.reg.data.get('plan_limit')
        if not h:
            return None
        if not plan_limit_current(h, self.now):
            self.reg.data['plan_limit'] = None
            self.log('plan_limit_end', reason=f'plan usage window reset (held since {iso(h.get("since"))})')
            return None
        if (h.get('account') or None) != self.account():
            return None   # R478: the limit belongs to the account that hit it; the selected one is not held
        return h['until']

    def account(self):
        """R478: the account the runtime starts workers under now (a name; None = the CLI's own login, and
        every runtime without accounts)."""
        f = getattr(self.rt, 'account', None)
        try:
            return (f() if callable(f) else f) or None
        except Exception:
            return None

    def slots(self):
        """Free turn slots under max_concurrent_turns (turns are what spend, not idle instances).
        0 while the plan usage limit holds (R1575): no start, wake, rotation or stop turn before it resets."""
        if self.plan_limit():
            return 0
        cap = self.pol['max_concurrent_turns']
        if cap is None:
            return 10 ** 6
        mine = sum(1 for r in self.reg.active() if r['turn'].get('running'))
        return cap - mine - others_running(self.others()) - self.dry_starts   # R3143: all families

    def no_slot(self):
        """R2658: why no turn can start now, in one line (the plan usage limit holds / every turn slot is
        busy, split into this family's and the other families' turns), or None when one can."""
        until = self.plan_limit()
        if until:
            return f'plan usage limit, resets {iso(until)}'
        if self.slots() > 0:
            return None
        mine = sum(1 for r in self.reg.active() if r['turn'].get('running'))
        return (f'all {self.pol["max_concurrent_turns"]} turn slots busy ({mine} here, '
                f'{others_running(self.others())} in other families)')

    def no_start(self, wl, reason):
        """R2658: why ready work of `wl` got no session this tick. Saved as registry `not_started`
        ({workload: reason}, rewritten every tick) and shown as the console's queue line
        (ui.views.queue_lines), which used to guess it from this family's registry alone."""
        self.unstarted.setdefault(wl, reason or 'no free turn slot')

    def approved(self, key):
        """A user approval for this held action that hasn't been used yet."""
        d = self.decisions.get(key)
        return bool(d and d.get('decision') == 'approve' and d['t'] > self.reg.data['consumed'].get(key, -1))

    def consume(self, key):
        self.reg.data['consumed'][key] = self.now

    def holds_claims(self, rec):
        return bool(self.held(rec))

    def held(self, rec):
        """-> the ids of the items this instance holds (claimed by it)."""
        return [k for k, i in self.items.items() if i['state'] == 'claimed' and i.get('instance') == rec['id']]

    def board_seq(self):
        return self.board.last_seq(self.events)

    def refresh_board(self):
        self.events, self.items = self.board.load(self.now)

    def warn_stray_worktree_keys(self):
        """R7391: tell the user once (per set of keys) when a `worktrees` key names no workload: its repo
        never gets a worktree (worktrees.config looks up the workload name), so workers make their own."""
        stray = worktrees.stray_keys(self.pol, self.wls)
        if stray == (self.reg.data.get('worktree_stray_warned') or []):
            return
        self.reg.data['worktree_stray_warned'] = stray
        if not stray or self.dry:
            return
        self.log('worktree_keys', stray=stray, workloads=sorted(self.wls))
        self.board.post('notice', 'user', 'daemon', f'worktrees key(s) {", ".join(stray)} name no workload'[:200],
                        f'The global policy file\'s families.{os.path.basename(self.family_dir)}.worktrees has key(s) {", ".join(stray)}, '
                        f'but this family\'s workloads are {", ".join(sorted(self.wls)) or "(none)"}. The daemon '
                        'looks a worktree up by workload name, so no instance gets a worktree for those repos. '
                        'Rename the key to the workload name (console: Settings > Code), then restart the daemon.')

    def new_worktree(self, wl, inst, plan=None):
        """R16244: `plan` (a plan card id) -> the worktree starts from and lands in that plan's branch (made from
        the configured base when new); its info keeps `plan`."""
        raw = read_policy_raw(self.family_dir)
        cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, wl)
        if not cfg:
            return None
        if not plan:
            return worktrees.create(cfg, inst, wl, run=self.git)
        from .. import plans
        root = cfg['base']
        cfg = dict(cfg, base=plans.ensure_branch(cfg['repo'], plan, root, run=self.git))
        return dict(worktrees.create(cfg, inst, wl, run=self.git), plan=plan)

    def drop_worktree(self, rec):
        """At the end of an instance whose worktree no successor took: remove it if clean and merged."""
        wt = rec.get('worktree')
        if self.member_exec:     # R14569: a member's worktrees are its card's (core_executor)
            self.drop_card_trees(rec)
            if (wt or {}).get('card'):
                return
        if self.dry or not wt or rec.get('worktree_to') or rec.get('worktree_released') is not None:
            return
        pred = self.reg.instances.get(rec.get('worktree_from') or '')
        if pred and pred.get('worktree_to') == rec['id'] and pred['state'] not in ('stopped', 'failed'):
            pred.pop('worktree_to')   # a successor that never got going: the worktree stays with its predecessor
            rec['worktree_to'] = pred['id']
            return
        # R12436 (user's pick in R12459): a task cancelled mid-work whose branch has only uncommitted changes (no
        # commits of its own) goes now, its changes saved as a patch; commits on it still ask the user
        hold = (rec.get('cancelled') or {}).get('hold')
        if not hold and self.hold_for_kept(rec):
            return    # R18386-2: its kept processes may run from it; release_retries removes it after they end
        removed, msg = worktrees.release(wt, run=self.git, dirty_ok=bool(hold),
                                         patch_dir=self.patch_dir() if hold else None)
        rec['worktree_released'] = removed
        self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg)
        if self.retry_later(rec, removed, msg) and not (rec.get('cancelled') or {}).get('hold'):
            return    # release_retries tries again; the user hears of it only when that gives up
        if (rec.get('cancelled') or {}).get('hold'):
            if removed:
                rec['cancelled']['hold'] = False   # nothing was left on the branch: nothing to decide
            else:
                self.ask_cancelled_branch(rec, msg)
            return
        if not removed and self.pol.get('merge_queue') and 'not merged' in msg:
            return    # the merge queue lands it (R373), then removes the worktree
        # R20016: nothing for the user to merge or discard when its card goes back by itself: the next instance takes
        # the worktree over
        if not removed and not any(self.auto_back(rec, i) for i in self.items.values()):
            self.kept_notice(rec, msg)

    def patch_dir(self):
        """R12436: where uncommitted changes are saved (worktrees.save_patch) before a worktree is dropped with
        them; kept worktrees.PATCH_KEEP_DAYS."""
        return os.path.join(runtime_dir(self.family_dir), 'patches')

    def kept_notice(self, rec, msg):
        wt = rec['worktree']
        todo = (f'The folder is still in use. The daemon keeps trying every {RELEASE_RETRY_LONG_SECS // 60} minutes '
                'and removes it once whatever holds it lets go; a terminal, editor or file window open there holds '
                'it until closed. Nothing to do otherwise.' if worktrees.retryable(msg) else
                'Nothing was deleted: merge or discard the work there, then remove it with '
                f'`git -C {wt["repo"]} worktree remove {wt["path"]}`.')
        self.board.post('notice', 'user', 'daemon', f'{rec["name"]}: {msg}'[:200],
                        f'{rec["name"]} ({rec["id"]}) ended ({rec.get("stop_reason") or rec["state"]}). {msg}. {todo}')

    def retry_later(self, rec, removed, msg):
        """R5430: a release that failed in a way that may pass by itself (worktrees.retryable: Windows had the
        folder open) is tried again by release_retries. -> True when one is scheduled."""
        if removed or not worktrees.retryable(msg):
            rec.pop('release_retry', None)
            return False
        rec['release_retry'] = {'n': 0, 't': self.now}
        return True

    def release_tree(self, rec, dirty_ok=False, kept_tip=None):
        """Remove the worktree of an ended instance whose branch has nothing left to land (worktrees.release): in the
        run loop in treedrop's thread (R20694), its result written by a later tick (trees_apply); else here.
        `kept_tip`: the branch's commit, recorded when the worktree is kept so the same one is not tried again."""
        rec['releasing'] = {'t': self.now, 'dirty_ok': dirty_ok, 'kept_tip': kept_tip}
        job = functools.partial(worktrees.release, dict(rec['worktree']), run=self.git, dirty_ok=dirty_ok,
                                patch_dir=self.patch_dir() if dirty_ok else None)
        if self.gated:
            treedrop.queue(self.family_dir, rec['id'], job)
        else:
            self.tree_released(rec, *job())

    def tree_released(self, rec, removed, msg):
        kept_tip = (rec.pop('releasing', None) or {}).get('kept_tip')
        rec['worktree_released'] = removed
        self.retry_later(rec, removed, msg)
        if not removed and kept_tip:
            rec['merge'] = dict(rec.get('merge') or {}, kept_tip=kept_tip)
        self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg)

    def trees_apply(self):
        """R20694: write what treedrop's thread removed since the last tick."""
        for inst, res in treedrop.take(self.family_dir):
            rec = self.reg.instances.get(inst)
            if rec:
                self.tree_released(rec, *res)

    def kept_running(self, rec):
        """R18386-2: -> how many `ab proc add --keep` processes this instance still has registered (kept_procs
        forgets each one when it ends)."""
        from ..procs import read_procs
        return sum(1 for e in read_procs(self.family_dir, rec['workload'], rec['id']) if e.get('keep'))

    def hold_for_kept(self, rec):
        """R18386-2: an ended instance whose kept processes still run keeps its worktree (they may run from it, as
        namo's cloud-run control processes do: deleting it deletes their files, and Windows stops the delete half
        way anyway). -> True when held: release_retries tries RELEASE_RETRY_LONG_SECS apart, and at once when
        kept_procs has seen the last one end (kept_released)."""
        k = self.kept_running(rec)
        if not k:
            return False
        r = rec.get('release_retry') if isinstance(rec.get('release_retry'), dict) else {'n': 0}
        if not r.get('held'):
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=False,
                     reason=f'kept worktree {rec["worktree"].get("path")}: {k} kept process(es) of this instance '     # not-prompt: the log
                            'still running; removed after they end')     # not-prompt: the log
        rec['worktree_released'] = False
        rec['release_retry'] = dict(r, t=self.now, held=True)
        self.changed = True
        return True

    def kept_released(self, inst):
        """R18386-2: kept_procs forgot one of `inst`'s kept processes: when none is left, its held worktree is due
        now (release_due) instead of at the next long try."""
        rec = self.reg.instances.get(inst)
        r = (rec or {}).get('release_retry')
        if isinstance(r, dict) and r.get('held') and not self.kept_running(rec):
            r['t'] = 0
            self.changed = True

    def release_retries(self):
        """R5430: try again to release an ended instance's kept worktree when the keep was a failed removal
        (retry_later), or when its folder is now only a shell (worktrees.is_shell: what Windows' Permission denied
        leaves; also records from before this, whose reason was never stored). Common practice for files in use
        on Windows: wait and delete again. R18386-2: a folder in use is never given up on (any holder that lives
        longer than a few minutes, a kept process, a terminal, left it for good): RELEASE_RETRIES tries
        RELEASE_RETRY_SECS apart, the user told at the last, then RELEASE_RETRY_LONG_SECS apart until it goes
        (release_due). Another kind of keep stops the tries (`final`). Not while its kept processes run."""
        if self.dry:
            return
        self.card_trees_sweep()     # R14569: a member's executor (no-op on the owner's machine)
        for rec in self.reg.instances.values():
            wt = rec.get('worktree')
            if rec.get('release_retry') is None:     # a shell nobody tracked (no reason stored): due now
                if release_due(dict(rec, release_retry={})) is None or not worktrees.is_shell(wt.get('path')):
                    continue
                rec['release_retry'] = {'n': 0, 't': 0}
            due = release_due(rec)
            if due is None or self.now < due or self.hold_for_kept(rec):
                continue
            r = rec['release_retry']
            removed, msg = worktrees.release(wt, run=self.git)
            rec['worktree_released'] = removed
            again = worktrees.retryable(msg)
            n = r.get('n', 0) + 1
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg, retry=n)
            self.changed = True
            if removed:
                rec.pop('release_retry', None)
                continue
            rec['release_retry'] = {'n': n, 't': self.now, 'final': not again}
            told = r.get('n', 0) >= RELEASE_RETRIES     # told when the tries reached RELEASE_RETRIES
            if not told and (n >= RELEASE_RETRIES or not again) \
                    and not (not again and self.pol.get('merge_queue') and 'not merged' in msg):
                self.kept_notice(rec, msg)

    def workdir_for(self, wl):
        return (self.pol['workdirs'] or {}).get(wl) or self.pol['workdir'] or project_root(self.family_dir)

    def save(self):
        self.reg.save()

    # ------------------------------------------------------------ tick
    def wall(self):
        """R3342: the real time now. self.now is when the tick began; a merged row's poll/total taken from it ran
        short by however long the tick had run."""
        return self.now + (time.monotonic() - self.t0)

    def timed(self, name, fn, *a):
        """R3342: run one step of the tick, adding its seconds to self.phases (the slow-tick line names the
        biggest ones). R10370-1: also records the step as the run loop's current one (progress.mark)."""
        progress.mark(self.family_dir, name)
        t = time.monotonic()
        try:
            return fn(*a)
        finally:
            self.phases[name] = self.phases.get(name, 0.0) + time.monotonic() - t

    def wants(self, triggers):
        """R10651: ungated, or one of `triggers` (or the sweep / startup) fired for this tick."""
        return not self.gated or bool(self.fired & (set(triggers) | clocks.FULL))

    def head_apply(self):
        """R10866: write what the head thread planned since the last tick (headclock); before the board is read,
        so this tick's steps see it."""
        for name, plan in headclock.take(self.family_dir):
            try:
                headclock.apply(self, name, plan)
            except Exception as e:      # never fail a tick over this
                self.log(f'{name}_error', error=repr(e)[:200])

    def head_view(self):
        """R10866: -> make_view() for the head thread: what its plans read, without this tick's objects (a Board of
        its own, a copy of the instance records), `now` taken when the plan starts."""
        import copy
        from types import SimpleNamespace
        inst = copy.deepcopy(self.reg.instances)
        # R12206: plan_merge_landings reads reg.data['deliveries'] (R12135); a view without `data` failed every plan
        data = {'deliveries': copy.deepcopy(self.reg.data.get('deliveries') or {})}
        keep = {k: getattr(self, k) for k in ('code_repo', 'card_loaded') if hasattr(self, k)}   # tests swap
        fdir, git, newer = self.family_dir, self.git, dict(self.restart_code_newer)

        def make():
            # R14985: the head thread's own port on the board service (rows only, kept between its plans)
            return SimpleNamespace(family_dir=fdir, now=_now(), git=git, board=owner_port(fdir, head=True),
                                   reg=SimpleNamespace(instances=inst, data=data),restart_code_newer=newer, **keep)
        return make

    def due_now(self, name):
        """R14987: gated, and the due moment of `name` (a step, clocks.HEALTH_DUE) the last tick kept has come."""
        return self.gated and clocks.due_now(self.dues.get(name), self.now)

    def selfcheck(self):
        """R14987: the watchdog wake (clocks SWEEP, at least SWEEP_S apart) runs no step: it checks that what
        rings the run loop still works -- the board watch thread (boardwatch.check restarts a dead one) -- and logs
        what it found broken. The markers it compares (clocks.fired) are read by every tick anyway."""
        from . import boardwatch
        why = boardwatch.check(self.family_dir)
        if why:
            self.log('selfcheck', reason=why)

    def service_down(self, err):
        """R14985: the board service does not answer: this tick runs no global step (none reads the board files
        itself) and waits for it, as the owner executor does; one log line when the wait starts. Only the step that
        starts the service beside a live console runs (board_service; `daemon start` and the watchdog start it too)."""
        if self.family_dir not in SERVICE_DOWN:
            SERVICE_DOWN[self.family_dir] = self.now
            self.log('board_service_wait', reason=str(err)[:300])
        if not self.dry:
            self.timed('board_service', self.board_service)
        return self.actions

    def run(self):
        if self.executor:
            return self.run_executor()     # R14519: a member's executor runs only the working half (core_executor)
        self.decisions = read_decisions(self.family_dir)
        if self.gated and not self.dry:
            self.timed('head_apply', self.head_apply)
        try:
            self.timed('board', self.refresh_board)
        except ServiceError as e:
            return self.service_down(e)
        SERVICE_DOWN.pop(self.family_dir, None)
        if self.gated:
            seq0 = self.board_seq()
            turn0 = self.turn0
            head0 = clocks.head_mark(self.family_dir, self.items)
            self.fired = clocks.fired(self.family_dir, self.now, seq0, turn0, head0,
                                      max(self.pol['interval'] or 0, clocks.SWEEP_S))
            dues = self.dues = clocks.dues(self.family_dir)
            if clocks.SWEEP in self.fired and not self.dry:
                self.timed('selfcheck', self.selfcheck)     # R14987: the watchdog wake runs no step
        from . import ownerexec
        # R15612: as tick() found it when it chose the locks (the work lock only when not split)
        self.split = ownerexec.running(self.family_dir) if self.split_known is None else self.split_known
        if self.split:
            # R14783: the working half (observe, EXECUTOR_STEPS, starts) is the owner executor's; its held actions
            # (rotate:, wake:) stay held although this tick does not look at them
            pre = tuple(clocks.HOLD_PREFIX.values())
            self.held_seen.update(k for k in self.reg.data['held'] if k.startswith(pre))
        else:
            self.timed('observe', self.observe)
            # R15877: status files are the working half's too (split: the executor's, from the registry it changes;
            # this tick's copy may be older and would write a stopped instance back to running)
            self.timed('statuses', self.write_statuses)
        over = {'max_total': self.pol['max_total'], 'scale_by_backlog': int(bool(self.pol['scale_by_backlog'])),
                'plan_archive_cmd': self.plan_archive_cmd()}
        cpol = load_control_policy(self.family_dir, over)
        if not self.dry:
            proposer.note_policy(self.family_dir, over)     # R15621: the proposer thread reconciles with these
        try:
            self.doc, self.view, _ = self.timed('reconcile', lambda: reconcile(self.family_dir, self.now, cpol,
                                                                                write=not self.dry, background=True))
            if self.split and not self.dry:
                proposer.hand_over(self.family_dir, self.doc)   # R15621: new start proposals ring the executor
        except ServiceError as e:
            # R14986: reconcile reads the board through its service only: none this round, so no view to act on.
            # Skip the round (logged); keep the service started where the console runs, the next tick goes on.
            self.log('reconcile_skipped', reason=str(e)[:300])
            if not self.dry:     # R18800: a dry run starts no process (it left real board services behind)
                self.timed('board_service', self.board_service)
            return self.actions
        for k, v in (self.view.get('upkeep_secs') or {}).items():    # R3501: 'reconcile.knowledge 30.2s'
            self.phases['reconcile.' + k] = v
            if '.' not in k:     # R3634: 'knowledge.pairs' etc. are parts of 'knowledge', already taken out
                self.phases['reconcile'] = self.phases.get('reconcile', 0.0) - v
        self.wls ={w['name']: w for w in self.view['workloads']}
        self.warn_stray_worktree_keys()
        self.live = {}
        for w in self.view['workloads']:
            self.live[w['name']] = {s['instance'] for s in w['live']}
        for r in self.reg.active():
            if r['state'] != 'stopping':
                self.live.setdefault(r['workload'], set()).add(r['id'])
        if self.wants({clocks.STARTUP, clocks.CONTROL}):
            # R10626: at this process's start (and after a share switch, cooperate_switch_done); R16743: "My devices"
            self.funnel_checks()
        self.host_upkeep()       # R16744
        if self.gated and not self.dry:
            self.timed('trees_apply', self.trees_apply)
        self.head_steps.clear()
        for name, _trig in clocks.STEPS:
            if self.split and name in clocks.EXECUTOR_STEPS:
                continue
            if self.gated and not clocks.runs(name, self.fired, dues.get(name), self.now):
                # a held action of a step that did not look this tick is still held (prune_held drops unseen ones)
                pre = clocks.HOLD_PREFIX.get(name)
                self.held_seen.update(k for k in self.reg.data['held'] if pre and k.startswith(pre))
                continue
            if self.gated and name in headclock.STEPS:
                self.head_steps.append(name)     # R10866: planned in the head thread, written by a later tick
                continue
            self.timed(name, getattr(self, name))
        if self.head_steps and not self.dry:
            self.timed('head_kick', lambda: headclock.kick(self.family_dir, self.head_steps, self.head_view()))
        self.reg.prune_held(self.held_seen)
        if not self.split:      # R14783: else the owner executor's starts write why work waits
            self.reg.data['not_started'] = self.unstarted
        self.reg.data['last_tick'] = self.now
        if self.wants(clocks.NOTE_STATUSES):
            self.timed('instance_status', self.note_statuses)
        if not self.split:      # R15877: else the owner executor's (an instance this tick stopped: its next tick)
            self.timed('statuses', self.write_statuses)
        self.timed('save', self.save)
        if self.changed and not self.dry:
            try:
                doc, _v, _m = self.timed('reconcile_end', lambda: reconcile(self.family_dir, self.now, cpol,
                                                                            write=True, background=True))
                if self.split:
                    proposer.hand_over(self.family_dir, doc)
            except ServiceError as e:    # R14986: the next tick's reconcile writes it
                self.log('reconcile_skipped', reason=str(e)[:300])
        if self.gated and not self.dry:
            clocks.record(self.family_dir, self.now, seq0, turn0, head0, self.fired, clocks.due_moments(self))
            if self.split:
                # R15611 (R15527-1): the owner executor sleeps until rung: its start / scale proposals are written
                # and the board events this tick was woken for are seen, so it ticks now (not on a timer)
                from .. import wakeup
                wakeup.ring_executor(runtime_dir(self.family_dir))
            # R14207: an instance process that ends (crash included) advances the turn token at once, so the
            # next tick checks it instead of the hourly sweep finding it
            if getattr(self.rt, 'watch_processes', False) and not self.split:   # R14783: else the executor's
                tp = os.path.join(runtime_dir(self.family_dir), TURN_POKE_FILE)
                self.timed('procwatch', lambda: procwatch.watch(procwatch.instance_pids(self.reg.active()),
                                                                lambda: write_turn_poke(tp)))
        return self.actions


SERVICE_DOWN = {}   # R14985: family dir -> since when its ticks wait for the board service (one log line per wait)


def _retire_manual_note(family_dir):
    """R3319: a daemon is starting for this family, so `ab plan adopt`'s "manual mode … no daemon" note on a
    running workload is false now: drop it (power.retire_manual_note commits it, or leaves the file as it was).
    Never lets the tick fail over it."""
    try:
        from . import power
        power.retire_manual_note(family_dir, ref='R3319')
    except Exception:
        pass


LAST_PHASES = {}   # R3342: {'phases': {step: seconds}} of the last tick() in this process


def slowest(phases, n=4, parts=None):
    """R3342: 'merges 25.1s, reconcile_end 2.0s' -- the n biggest steps of a tick, for the slow-tick line.
    R16336: a step with long parts (`parts`, Tick.part_text) is followed by them: 'gate_waits 3.0s [settle 2.1s]'."""
    top = sorted((phases or {}).items(), key=lambda kv: -kv[1])[:n]
    return ', '.join(f'{k} {v:.1f}s' + (f' [{parts[k]}]' if parts and parts.get(k) else '')
                     for k, v in top if v >= 0.05)


def settled(instances):
    """R19938: -> {id: what the daemon's steps judge it by} of the instances that are not at work now (ended, or idle
    after a turn): merge_candidate's conditions on the record, and the turn whose denials are read."""
    return {i: (r.get('state'), (r.get('turn') or {}).get('n'), bool((r.get('cancelled') or {}).get('hold')),
                bool(r.get('worktree_released')), r.get('worktree_to'))
            for i, r in instances.items() if r.get('state') not in ('starting', 'rotating', 'stopping')
            and not (r.get('turn') or {}).get('running')}


def ended_wakes(family_dir, before, after):
    """R19938: the owner executor's tick saved an instance as ended or idle: a turn event for the daemon. The turn end
    itself rang both at once (the supervisor's turn_poke), and the daemon's tick for it may have read the registry
    before this save: the instance's branch was not ready to merge yet, and on a quiet board nothing else woke it.
    Only such a change rings, not every save: the daemon rings the executor after each of its ticks, so the two would
    wake each other for ever. The executor is not rung (the daemon's tick does that)."""
    if any(before.get(i) != s for i, s in after.items()):
        from .. import wakeup
        write_turn_poke(os.path.join(runtime_dir(family_dir), TURN_POKE_FILE), (wakeup.PORT_FILE,))


def tick(family_dir, runtime, now=None, dry_run=False, policy=None, lock_timeout=5.0, startup=False, gated=False,
         port=None, executor=False):
    """Run one tick. -> list of action dicts. Raises Busy if another tick holds the lock.
    `startup`: the first tick of a `run` (instances that ended while no daemon ran are stopped, not failed).
    `gated` (the run loop, R10651): only the steps whose events fired since this process's last tick (clocks)."""
    t = Tick(family_dir, runtime, now, dry_run, policy, startup, gated, port, executor)
    LAST_PHASES.clear()
    LAST_PHASES['phases'] = t.phases      # R3342: filled while it runs; read by `run` for its slow-tick line
    LAST_PHASES['head'] = t.head_steps    # R10866: handed to the head thread, not timed in the tick
    LAST_PHASES['parts'] = t.part_text    # R16336: e.g. {'gate_waits': 'settle 2.1s, ...'}
    if dry_run:
        return t.run()
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    # R15612: the two halves no longer share one lock over a whole tick. An executor's tick (the working half)
    # holds only the work lock; the daemon's holds daemon.lock (one daemon tick at a time) and, only while no owner
    # executor runs (then it does the working half itself), the work lock too -- so a card is never started by
    # both, also in the tick where the executor comes up or goes. Whatever both write in the registry is merged at
    # save (Registry.save).
    from contextlib import ExitStack
    from . import ownerexec
    try:
        with ExitStack() as held:
            if executor:
                held.enter_context(work_lock(family_dir, lock_timeout))
            else:
                held.enter_context(FileLock(os.path.join(runtime_dir(family_dir), 'daemon.lock'),
                                            timeout=lock_timeout))
                t.split_known = ownerexec.running(family_dir)
                if not t.split_known:
                    held.enter_context(work_lock(family_dir, lock_timeout))
            if startup and not executor:
                _retire_manual_note(family_dir)
            t.read_registry()
            if not executor or t.member_exec:       # a member's machine runs no daemon to wake
                return t.run()
            before = settled(t.reg.saved())
            try:
                return t.run()
            finally:        # also when a later step failed: what was saved is there to act on
                ended_wakes(family_dir, before, settled(t.reg.saved()))
    except LockTimeout:
        raise Busy(f'another tick of the same half is running for {family_dir}') from None


def summary(family_dir, now=None):
    """Registry digest for `status`."""
    now = _now() if now is None else float(now)
    reg = Registry(family_dir, dry_run=True)
    pol = load_policy(family_dir)
    acts = reg.actions()
    props = read_json(paths(family_dir)['proposals'], {}).get('proposals', [])
    from ..adapters import current_account
    acct = current_account((pol.get('runtime') or {}).get('adapter'))
    return {
        'family_dir': os.path.abspath(family_dir),
        'last_tick': reg.data.get('last_tick'),
        'spent_today': reg.spent_on(day_of(now)), 'usd_per_day': pol['usd_per_day'],
        'spent_today_all': round(reg.spent_on(day_of(now))                     # R3143: what the budget compares
                                 + others_spent_on(sibling_registries(family_dir), day_of(now)), 6),
        'account': acct,                                                      # R478: the selected worker account
        'plan_usage': plan_usage_of(reg.data, acct),
        'plan_limit': plan_limit_current(reg.data.get('plan_limit'), now, acct),   # R1575
        'instances': sorted(reg.data['instances'].values(), key=lambda r: (r.get('started_t') or 0, r['id'])),
        'held': visible_held(family_dir, reg.data['held'], props),
        'recent': acts[-15:],
        'proposals': props,
    }


def visible_held(family_dir, held, props=None):
    """The held actions still waiting on the user. The registry prunes a held entry only at the daemon's
    next tick, so one the user just rejected (or that waits while the daemon is down) would stay listed:
    drop it as soon as its proposal is rejected or a reject was recorded after it was held (R440)."""
    if props is None:
        props = read_json(paths(family_dir)['proposals'], {}).get('proposals', [])
    rejected = {p['id'] for p in props if p.get('state') == 'rejected'}
    decs = read_decisions(family_dir)
    out = {}
    for k, h in held.items():
        d = decs.get(k)
        if k in rejected or (d and d.get('decision') == 'reject' and d.get('t', 0) >= (h.get('since') or 0)):
            continue
        out[k] = h
    return out
