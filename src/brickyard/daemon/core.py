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
  7. wakes     an answered question / a user note for the idle instance that holds its card (reconcile
               unblock/stale and plan-limit resumes go through deliver() too): one more turn (`send`). New ready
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
"""
import hashlib
import os
import time

from ..board import (AUTO, CLAIMABLE, HUMAN, Board, Conflict, delivered_to, is_discuss, late_user_notes, links,
                     may_modify)
from ..board import count_since as board_count_since
from ..board import answer_taken, deps_done, merges_after, own_merge_start,picked_option, question_owner, round_questions, round_unanswered, event_text
from ..control.common import iso, now as _now, paths, read_json
from ..control.planupkeep import PLAN_QUESTION_TYPES
from ..control.reconcile import decide, load_policy as load_control_policy, read_decisions, reconcile
from ..control.status import MARK_KEEP_S, mark_keepers, retire_marks, write_status
from ..handoff import PRED_ENV, handoffs, held_claims, reserved_items, successor_pending, write_handoff
from ..lock import FileLock, LockTimeout
from .. import knowledge as kn, memsnap
from ..procs import pid_alive  # noqa: F401  (re-exported)
from ..turnaudit import allowed_by
from .. import actionrules
from . import briefs, clocks, console, headclock, mergequeue, plnclean, progress, worktrees
from ..resident import TURN_POKE_FILE, read_turn_poke
from .policy import CLASS_OF_KIND, load_policy, read_policy_raw
from .registry import (TERMINAL, Registry, action,day_of, instance_status, merge_plan_windows, others_running,
                       others_spent_on, plan_limit_current, plan_usage_of, runtime_dir, sibling_registries)
from .core_cloud import CloudSteps
from .core_console import ConsoleSteps
from .core_handover import HandoverSteps
from .core_lib import (ACTUATED_KINDS, DEFAULT_ACCOUNT, DENIALS_V, ENDED_WITH_HOST, MAX_FAILS,  # noqa: F401
                       MAX_HEALTH_MISSES, MODEL_BLOCK_S, PLAN_LIMIT_FALLBACK, RELEASE_RETRIES, RELEASE_RETRY_SECS,
                       RESIDENT_KEYS, WAIT_MISSING_AFTER, Busy, _looks_like_question, _mentions, _posix, _reply_hint,
                       _slim_preclaim, _span, _unpicked, _user_pending, hit_plan_limit, plan_dir_for, project_root)
from .core_lifecycle import LifecycleSteps
from .core_merges import MergeSteps
from .core_starts import StartSteps
from .core_waits import WaitSteps
from .core_wakes import WakeSteps


class Tick(WaitSteps, LifecycleSteps, StartSteps, HandoverSteps, WakeSteps, ConsoleSteps, MergeSteps, CloudSteps):
    """R11632: the tick's state, helpers and dispatch (run). The steps of whole blocks live in mixins next to it
    (core_<block>.py), sharing this object's state; module-level helpers and constants in core_lib."""
    def __init__(self, family_dir, runtime, now=None, dry_run=False, policy=None, startup=False, gated=False):
        self.family_dir = os.path.abspath(family_dir)
        self.startup = startup                   # the first tick of a `run`: what died meanwhile ended with its host
        self.gated = gated                       # R10651: the run loop's tick runs only the steps with work (clocks)
        self.fired = None                        # the triggers that fired for this tick (gated only)
        self.head_steps = []                     # R10866: steps this tick handed to the head thread (headclock)
        self.p = paths(self.family_dir)
        self.rt = runtime
        self.now = _now() if now is None else float(now)
        self.t0 = time.monotonic()               # R3342: wall() = self.now + how long this tick has run
        self.phases = {}                         # R3342: seconds per step of run(), for the slow-tick line
        self.dry = dry_run
        self.pol = policy or load_policy(self.family_dir)
        self.reg = Registry(self.family_dir, dry_run)
        self.board = Board(self.p['board'], clock=lambda: self.now)
        self.actions = []
        self.held_seen = set()
        self.unstarted = {}                      # R2658: {workload: why its ready work got no session this tick}
        self.itemless = set()                    # R7216: workloads whose start found no item to claim this tick
        self.cmds = runtime.tool_cmds()
        self.board_root = _posix(self.board.root)
        self.changed = False
        self.dry_starts = 0
        self.hot_taken = set()                   # R4353: workloads where a warm session took a Quote this tick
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
        return cap - mine - others_running(self.others(), self.now) - self.dry_starts   # R3143: all families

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
                f'{others_running(self.others(), self.now)} in other families)')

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
        self.events = self.board.events()
        self.items = self.board.fold(self.events, self.now)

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

    def new_worktree(self, wl, inst):
        raw = read_policy_raw(self.family_dir)
        cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, wl)
        return worktrees.create(cfg, inst, wl, run=self.git) if cfg else None

    def merge_fix(self, wl):
        """R769: -> (item, owner rec) when one of the items preclaim would take is a failed merge's [merge] item
        whose branch's owner has ended with its worktree still there: the new instance takes that worktree over
        and fixes the branch in place (rebase there) instead of cherry-picking it into a second one. Else None."""
        ready = {i['id']: i for i in sorted(self.ready(wl), key=lambda i: i['seq'])[:3]}
        for rec in self.reg.instances.values():
            m, wt = rec.get('merge') or {}, rec.get('worktree') or {}
            it = ready.get(m.get('item'))
            if (it and rec['workload'] == wl and m.get('status') in ('conflict', 'tests_failed')
                    and rec['state'] in ('stopped', 'failed') and not rec.get('worktree_released')
                    and not rec.get('worktree_to') and not rec.get('merging') and os.path.isdir(wt.get('path') or '')):
                return it, rec
        return None

    def drop_worktree(self, rec):
        """At the end of an instance whose worktree no successor took: remove it if clean and merged."""
        wt = rec.get('worktree')
        if self.dry or not wt or rec.get('worktree_to') or rec.get('worktree_released') is not None:
            return
        pred = self.reg.instances.get(rec.get('worktree_from') or '')
        if pred and pred.get('worktree_to') == rec['id'] and pred['state'] not in ('stopped', 'failed'):
            pred.pop('worktree_to')   # a successor that never got going: the worktree stays with its predecessor
            rec['worktree_to'] = pred['id']
            return
        removed, msg = worktrees.release(wt, run=self.git)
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
        if not removed:
            self.kept_notice(rec, msg)

    def kept_notice(self, rec, msg):
        wt = rec['worktree']
        self.board.post('notice', 'user', 'daemon', f'{rec["name"]}: {msg}'[:200],
                        f'{rec["name"]} ({rec["id"]}) ended ({rec.get("stop_reason") or rec["state"]}). {msg}. '
                        'Nothing was deleted: merge or discard the work there, then remove it with '
                        f'`git -C {wt["repo"]} worktree remove {wt["path"]}`.')

    def retry_later(self, rec, removed, msg):
        """R5430: a release that failed in a way that may pass by itself (worktrees.retryable: Windows had the
        folder open) is tried again by release_retries. -> True when one is scheduled."""
        if removed or not worktrees.retryable(msg):
            rec.pop('release_retry', None)
            return False
        rec['release_retry'] = {'n': 0, 't': self.now}
        return True

    def release_retries(self):
        """R5430: try again, RELEASE_RETRY_SECS apart and RELEASE_RETRIES times, to release an ended instance's
        kept worktree when the keep was a failed removal (retry_later), or when its folder is now only an empty
        shell (worktrees.is_shell: what Windows' Permission denied leaves; also records from before this,
        whose reason was never stored). Common practice for files in use on Windows: wait and delete again."""
        if self.dry:
            return
        for rec in self.reg.instances.values():
            wt = rec.get('worktree')
            if (not wt or rec.get('worktree_released') is not False or rec.get('worktree_to') or rec.get('merging')
                    or rec['state'] not in ('stopped', 'failed') or (rec.get('cancelled') or {}).get('hold')):
                continue
            r = rec.get('release_retry')
            if r is None and not worktrees.is_shell(wt.get('path')):
                continue
            shell = worktrees.is_shell(wt.get('path'))
            if shell and r is not None and r.get('n', 0) >= RELEASE_RETRIES and not r.get('shell'):
                r = {'n': 0, 't': r.get('t') or 0}   # R8527: given up on before it was a shell (or before a shell
                #  with files in it counted as one, R8520's "not a git repository"): one more round of tries
            r = r or {'n': 0, 't': 0}
            r['shell'] = bool(r.get('shell')) or shell
            if r['n'] >= RELEASE_RETRIES or self.now - (r.get('t') or 0) < RELEASE_RETRY_SECS:
                continue
            removed, msg = worktrees.release(wt, run=self.git)
            rec['worktree_released'] = removed
            n = r['n'] + 1 if worktrees.retryable(msg) else RELEASE_RETRIES   # another kind of keep: no more tries
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg, retry=n)
            self.changed = True
            if removed:
                rec.pop('release_retry', None)
                continue
            rec['release_retry'] = {'n': n, 't': self.now, 'shell': r['shell']}
            if n >= RELEASE_RETRIES:
                self.kept_notice(rec, msg)

    def workdir_for(self, wl):
        return (self.pol['workdirs'] or {}).get(wl) or self.pol['workdir'] or project_root(self.family_dir)

    def save(self):
        self.reg.save()

    MARK_KEEP_S = MARK_KEEP_S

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
        keep = {k: getattr(self, k) for k in ('code_repo', 'commit_loaded') if hasattr(self, k)}   # tests swap
        fdir, bpath, git, newer = self.family_dir, self.p['board'], self.git, dict(self.restart_code_newer)

        def make():
            return SimpleNamespace(family_dir=fdir, now=_now(), git=git, board=Board(bpath, clock=_now),
                                   reg=SimpleNamespace(instances=inst), restart_code_newer=newer, **keep)
        return make

    def run(self):
        self.decisions = read_decisions(self.family_dir)
        if self.gated and not self.dry:
            self.timed('head_apply', self.head_apply)
        self.timed('board', self.refresh_board)
        if self.gated:
            seq0 = self.board_seq()
            turn0 = read_turn_poke(os.path.join(runtime_dir(self.family_dir), TURN_POKE_FILE))
            self.fired = clocks.fired(self.family_dir, self.now, seq0, turn0, self.items,
                                      max(self.pol['interval'] or 0, clocks.SWEEP_S))
            dues = clocks.dues(self.family_dir)
        self.timed('observe', self.observe)
        self.timed('statuses', self.write_statuses)
        cpol = load_control_policy(self.family_dir, {'max_total': self.pol['max_total'],
                                                     'scale_by_backlog': int(bool(self.pol['scale_by_backlog'])),
                                                     'plan_archive_cmd': self.plan_archive_cmd()})
        self.doc, self.view, _ = self.timed('reconcile', lambda: reconcile(self.family_dir, self.now, cpol,
                                                                            write=not self.dry, background=True))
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
        if self.wants({clocks.STARTUP}):
            self.funnel_checks()     # R10626: at this process's start (and after a share switch, cooperate_switch_done)
        self.head_steps.clear()
        for name, _trig in clocks.STEPS:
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
        self.reg.data['not_started'] = self.unstarted
        self.reg.data['last_tick'] = self.now
        if self.wants(clocks.NOTE_STATUSES):
            self.timed('instance_status', self.note_statuses)
        self.timed('statuses', self.write_statuses)
        self.timed('save', self.save)
        if self.changed and not self.dry:
            self.timed('reconcile_end', lambda: reconcile(self.family_dir, self.now, cpol, write=True,
                                                          background=True))
        if self.gated and not self.dry:
            clocks.record(self.family_dir, self.now, seq0, turn0, self.items, self.fired, clocks.due_moments(self))
        return self.actions

    # ------------------------------------------------------------ 1. observe

    # ------------------------------------------------------------ 2. status

    # ------------------------------------------------------------ 3/4. proposals

    # ------------------------------------------------------------ actuation primitives

    # ------------------------------------------------------------ 5. rotation

    # ------------------------------------------------------------ 5b. cancelled while worked on (R3292)

    # ------------------------------------------------------------ 6. stopping

    # ------------------------------------------------------------ 6b. a Quote goes to the warm session (R4353)

    # ------------------------------------------------------------ 7. wakes

    # ------------------------------------------------------------ 8. console restarts
    # ------------------------------------------------------------ 9. repeated permission denials (R315, R423)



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


def slowest(phases, n=4):
    """R3342: 'merges 25.1s, reconcile_end 2.0s' -- the n biggest steps of a tick, for the slow-tick line."""
    top = sorted((phases or {}).items(), key=lambda kv: -kv[1])[:n]
    return ', '.join(f'{k} {v:.1f}s' for k, v in top if v >= 0.05)


def tick(family_dir, runtime, now=None, dry_run=False, policy=None, lock_timeout=5.0, startup=False, gated=False):
    """Run one tick. -> list of action dicts. Raises Busy if another tick holds the lock.
    `startup`: the first tick of a `run` (instances that ended while no daemon ran are stopped, not failed).
    `gated` (the run loop, R10651): only the steps whose events fired since this process's last tick (clocks)."""
    t = Tick(family_dir, runtime, now, dry_run, policy, startup, gated)
    LAST_PHASES.clear()
    LAST_PHASES['phases'] = t.phases      # R3342: filled while it runs; read by `run` for its slow-tick line
    LAST_PHASES['head'] = t.head_steps    # R10866: handed to the head thread, not timed in the tick
    if dry_run:
        return t.run()
    os.makedirs(runtime_dir(family_dir), exist_ok=True)
    try:
        with FileLock(os.path.join(runtime_dir(family_dir), 'daemon.lock'), timeout=lock_timeout):
            if startup:
                _retire_manual_note(family_dir)
            return t.run()
    except LockTimeout:
        raise Busy(f'another daemon tick is running for {family_dir}') from None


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
