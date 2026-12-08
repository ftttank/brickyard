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

    def env_for(self, wl, inst, plan_dir, wt=None, predecessor=None):
        env = {'AB_BOARD': self.board.root, 'AB_WORKLOAD': wl, 'AB_INSTANCE': inst,
               'AB_FAMILY_DIR': self.family_dir, 'AB_RUNTIME_DIR': runtime_dir(self.family_dir), 'AB_DAEMON': '1'}
        if plan_dir:
            env['AB_PLAN_DIR'] = plan_dir
        repos = (self.pol.get('repos') or {}).get(wl)
        repos = [repos] if isinstance(repos, str) else list(repos or [])
        wt = wt or (self.reg.instances.get(inst) or {}).get('worktree')
        if self.pol.get('rotate_at_tokens'):   # in-turn checkpoint: the adapter says it once past this many tokens
            env['AB_ROTATE_TOKENS'] = str(self.pol['rotate_at_tokens'])
        if wt:   # its own worktree (R261): tracked instead of the main checkout it was made from
            env.update(worktrees.env(wt))
            same = os.path.normcase(os.path.abspath(wt['repo']))
            repos = [wt['path']] + [r for r in repos if os.path.normcase(os.path.abspath(r)) != same]
        if repos:   # gittrack: per-task HEADs and commits (board R188)
            env['AB_REPOS'] = os.pathsep.join(repos)
        kh = kn.card_home(plan_dir, (self.reg.instances.get(inst) or {}).get('kcard')) if plan_dir else ''
        if kh:      # R11131-1: its card's knowledge worktree (knowledge.home reads it)
            env[kn.CARD_HOME_ENV] = kh
        mdl = (self.reg.instances.get(inst) or {}).get('model')
        if mdl:     # R883: the model of the item it was started for; the adapter reads it on every turn
            env['AB_MODEL'] = mdl
        eff = (self.reg.instances.get(inst) or {}).get('effort')
        if eff:     # R4221: likewise its effort (the item's, else the adapter's default)
            env['AB_EFFORT'] = eff
        sys_file = (self.reg.instances.get(inst) or {}).get('system_file')
        if sys_file:    # R4334: its rules, on every process (a per-turn --resume needs them again)
            env['AB_SYSTEM_PROMPT_FILE'] = sys_file
        if (self.reg.instances.get(inst) or {}).get('unauthorized'):   # R3556: for the runtime's write guard
            env['AB_MODIFY'] = 'no'
        if inst in self.reg.instances and self.pins_accounts():   # R1336: its own account on every turn
            env['AB_ACCOUNT'] = self.reg.instances[inst].get('account') or DEFAULT_ACCOUNT
        pred = predecessor or (self.reg.instances.get(inst) or {}).get('predecessor')
        if pred:    # R4571: `handoff show/reclaim --latest` reads this one's hand-off, not the newest of all
            env[PRED_ENV] = pred
        return env

    def pins_accounts(self):
        """R1336: True when the runtime has named accounts an instance can be kept on (`account_names()`)."""
        return callable(getattr(self.rt, 'account_names', None))

    def start_account(self, item_id, pred):
        """R1336: the account a new instance runs under. Work that was started under another account stays
        there: a rotation successor keeps its predecessor's account, an instance that picks up an item an
        earlier instance worked on keeps that one's (the item's model was chosen for that account, and the
        account selected since may not have it). The selected account instead when there is no earlier
        instance, or its account was removed or is over its plan limit (it would be refused again)."""
        cur = self.account()
        if not self.pins_accounts():
            return cur
        prev = pred
        if prev is None and item_id:
            # R1358: not an instance the account refused for its model: it did no work there
            was = [r for r in self.reg.instances.values()
                   if r.get('preclaimed') == item_id and not r.get('model_refused')
                   and not r.get('effort_refused')]
            prev = max(was, key=lambda r: r.get('started_t') or 0) if was else None
        if prev is None:
            return cur
        acct = prev.get('account') or None
        if acct == cur:
            return cur
        try:
            gone = acct is not None and acct not in self.rt.account_names()
        except Exception:
            gone = True
        if gone or plan_limit_current(self.reg.data.get('plan_limit'), self.now, acct):
            return cur
        return acct

    def model_blocked(self, acct, mdl):
        """R1336: True while account `acct` was refused model `mdl` less than MODEL_BLOCK_S ago."""
        t = ((self.reg.data.get('model_blocked') or {}).get(acct or '') or {}).get(mdl)
        return t is not None and self.now - t < MODEL_BLOCK_S

    def model_refused(self, rec):
        """R1336: the account may not use the model chosen for the instance's item (switched off for its
        organisation) and the instance has done nothing yet: remember the pair, give its item back and stop
        it, so the next instance for the item starts without that model (the default one). -> True when
        handled; an instance that runs on the default model already has nothing to fall back to."""
        mdl = rec.get('model')
        if not mdl or rec.get('cost_usd'):
            return False
        acct = rec.get('account')
        self.reg.data.setdefault('model_blocked', {}).setdefault(acct or '', {})[mdl] = self.now
        rec['model_refused'] = True
        back = []
        for i in list(self.items.values()):
            if i['state'] == 'claimed' and i.get('instance') == rec['id']:
                try:
                    self.board.release(i['id'], rec['id'])
                    back.append(i['id'])
                except Exception:
                    pass
        self.log('model_blocked', workload=rec['workload'], instance=rec['id'], model=mdl, account=acct,
                 reason=f'account {acct or DEFAULT_ACCOUNT} may not use model {mdl}: {", ".join(back) or "its work"} '
                        f'starts again on the default model (the next {MODEL_BLOCK_S // 3600}h)')
        self.finish(rec, 'stopped', f'model {mdl} is not available to account {acct or DEFAULT_ACCOUNT}')
        if back:
            self.refresh_board()
        return True

    def effort_blocked(self, acct, mdl, eff):
        """R4221: True while account `acct` was refused effort `eff` on model `mdl` ('' = the default model)
        less than MODEL_BLOCK_S ago."""
        t = ((self.reg.data.get('effort_blocked') or {}).get(acct or '') or {}).get(f'{mdl or ""}|{eff}')
        return t is not None and self.now - t < MODEL_BLOCK_S

    def effort_refused(self, rec):
        """R4221: the CLI refused the effort the instance was started with, before it did anything: as
        model_refused, remember (account, model, effort), give its item back and stop it; the next instance
        starts on the default effort (or without --effort when the default was the refused one)."""
        eff = rec.get('effort')
        if not eff or rec.get('cost_usd'):
            return False
        acct, mdl = rec.get('account'), rec.get('model')
        self.reg.data.setdefault('effort_blocked', {}).setdefault(acct or '', {})[f'{mdl or ""}|{eff}'] = self.now
        rec['effort_refused'] = True
        back = []
        for i in list(self.items.values()):
            if i['state'] == 'claimed' and i.get('instance') == rec['id']:
                try:
                    self.board.release(i['id'], rec['id'])
                    back.append(i['id'])
                except Exception:
                    pass
        self.log('effort_blocked', workload=rec['workload'], instance=rec['id'], effort=eff, model=mdl,
                 account=acct, reason=f'effort {eff} was refused on model {mdl or "(default)"}: '
                                      f'{", ".join(back) or "its work"} starts again on the default effort '
                                      f'(the next {MODEL_BLOCK_S // 3600}h)')
        self.finish(rec, 'stopped', f'effort {eff} is not available on model {mdl or "(default)"}')
        if back:
            self.refresh_board()
        return True

    def start_effort(self, item_id, pred, acct, mdl, wl, inst):
        """R4221: the effort a new instance runs at: its item's (or nearest parent's; a rotation successor
        keeps its predecessor's), else the adapter's default (manifest `default_effort`, medium). One the
        adapter does not offer for `mdl`, or one refused there lately, falls back to the default; a refused
        default means no --effort at all (the CLI's own). None when the adapter takes no effort."""
        from ..adapters import account_efforts, default_effort
        ad = (self.pol.get('runtime') or {}).get('adapter') if isinstance(self.pol.get('runtime'), dict) else None
        dflt = default_effort(ad, mdl)
        eff = self.item_effort(item_id) if item_id else (pred or {}).get('effort')
        if eff and eff != dflt:
            why = None
            if eff not in account_efforts(ad, mdl):
                why = f'model {mdl or "(default)"} does not offer effort {eff}'
            elif self.effort_blocked(acct, mdl, eff):
                why = f'effort {eff} was refused on model {mdl or "(default)"} lately'
            if why:
                self.log('effort_skipped', workload=wl, instance=inst, effort=eff, model=mdl, account=acct,
                         reason=f'{why}: starts on the default effort {dflt or "(the CLI default)"}')
                eff = None
        eff = eff or dflt
        if eff and eff == dflt and self.effort_blocked(acct, mdl, eff):
            eff = None
        return eff

    def item_effort(self, item_id):
        """R4221: the effort chosen for an item in the console (board `effort`), else its nearest parent's."""
        seen = set()
        while item_id and item_id not in seen:
            seen.add(item_id)
            it = self.items.get(item_id) or {}
            if it.get('effort'):
                return it['effort']
            item_id = it.get('parent')
        return None

    def refused_while_idle(self, rec):
        """R1358: an idle instance whose last turn was refused for its model, and that never did anything, is
        handled as turn_ended would have (an instance started before R1336, or one whose daemon went away right
        after the turn, sat there holding its item: no further turn comes to end it). Checked on every tick
        (R1375): the daemon's own restarts hand over, so their first tick is not a `startup` one; the cost is
        one telemetry read per tick for an idle instance that failed and spent nothing, which is rare."""
        if rec['state'] != 'active' or self.dry or not rec.get('fails') \
                or not (rec.get('model') or rec.get('effort')) or rec.get('cost_usd'):
            return
        try:
            tele = self.rt.telemetry(rec['handle']) or {}
        except Exception:
            return
        if tele.get('ok') is False and tele.get('model_unavailable') and self.model_refused(rec):
            self.changed = True
        elif tele.get('ok') is False and tele.get('effort_unavailable') and self.effort_refused(rec):   # R4221
            self.changed = True

    def item_model(self, item_id):
        """R883: the worker model chosen for an item in the console (board `model`), else its nearest
        parent's: the parts a task is split into run on the model the user picked for the task."""
        seen = set()
        while item_id and item_id not in seen:
            seen.add(item_id)
            it = self.items.get(item_id) or {}
            if it.get('model'):
                return it['model']
            item_id = it.get('parent')
        return None

    def take_worktree(self, wl, inst, pred):
        """-> the instance's worktree info (a rotation successor inherits its predecessor's), or None when the
        workload has none configured. Raises RuntimeError when git can't make one."""
        if pred and pred.get('worktree') and not pred.get('worktree_released'):
            pred['worktree_to'] = inst
            return pred['worktree']
        return self.new_worktree(wl, inst)

    def unauthorized_start(self, wl, pred, fresh):
        """R3556: -> the id of the item that keeps the instance about to start without a worktree (it works
        read-only in the project's main checkout), or None. The item it will be given decides (board.may_modify:
        only an explicit `modify: no`; an item that states nothing gets a worktree as before): for a fresh
        start (`fresh`: it preclaims) the oldest ready item, which preclaim then takes; a successor keeps its
        predecessor's item and so its judgment, unless the user authorized that item since (Board.grant)."""
        if pred is not None:
            held = pred.get('unauthorized')
            return held if held and (self.items.get(held) or {}).get('modify') is not True else None
        cands = sorted(self.ready(wl), key=lambda i: i['seq']) if fresh else []
        return cands[0]['id'] if cands and not may_modify(cands[0]) else None

    def regranted(self, rec):
        """R3556: -> the item this worktree-less instance was started for, once the user authorized it
        (Board.grant) while it is still to be done; else None. The worktree is made before an instance starts,
        so the one that goes on with the item is a new instance (deliver, authorizations), never this one."""
        it = self.items.get(rec.get('unauthorized') or '')
        return it if it and it.get('modify') is True and it['state'] in ('open', 'claimed') else None

    @staticmethod
    def modify_of(items):
        """R3556: the `modify` of a card the daemon posts to continue `items`: False when one of them is not
        authorized, True when all that say anything are, None when none says."""
        said = [i.get('modify') for i in items if i.get('modify') is not None]
        return all(said) if said else None

    @staticmethod
    def discuss_of(items):
        """R7652: is a card the daemon posts to continue `items` Discuss only? Yes when one of them is."""
        return any(is_discuss(i) for i in items)

    def ro_word(self, ro, pre):
        """R7652: the brief's `modify` for an instance started without a worktree for item `ro`: the preclaimed
        item's own line when it has one ('no' / 'discuss'), else 'discuss' for a Discuss only `ro`, else 'no'."""
        word = briefs._modify_of(pre)
        if word in ('no', 'discuss'):
            return word
        return 'discuss' if is_discuss(self.items.get(ro)) else 'no'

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

    def plan_archive_cmd(self):
        """R727: the archive command reconcile runs when a plan file is over budget: the policy's, else the
        runtime adapter's default (the core names no product path); '' = none."""
        c = self.pol.get('plan_archive_cmd')
        if c is None:
            fn = getattr(self.rt, 'plan_archive_cmd', None)
            c = fn() if callable(fn) else None
        return c or ''

    def archive(self):
        """R1024c: once a day, ended instance records older than policy board_compact_after (the same age the
        board snapshot uses) go to _runtime/instances_history.jsonl and older action-log days to
        _runtime/actions/<day>.jsonl. Nothing is deleted. Records that still hold a claim stay. Not a board
        change: no reconcile is asked for."""
        keep_s = self.pol.get('board_compact_after')
        today = day_of(self.now)
        if self.dry or not keep_s or self.reg.data.get('archive_day') == today:
            return
        keep = {i['instance'] for i in self.items.values() if i['state'] == 'claimed' and i.get('instance')}
        try:
            moved = self.reg.archive_instances(self.now, keep_s, keep)
            rolled = self.reg.roll_actions(self.now, keep_s)
        except OSError as e:   # retried tomorrow; whatever was copied already is repeated, never lost
            self.reg.log(action(self.now, 'archive_error', error=repr(e)[:300]))
            return
        self.reg.data['archive_day'] = today
        if moved or rolled:
            self.reg.log(action(self.now, 'archive', instances=len(moved), action_lines=rolled, keep_s=keep_s))

    MARK_KEEP_S = MARK_KEEP_S

    def retire_marks(self):
        """R333: once a day (own day key, so the first tick after an upgrade runs it), liveness marks
        (_board/alive/) and status files (_status/) of instances silent for MARK_KEEP_S that are not live
        in the registry (stopped/failed records still listed do not count) and hold no claim move to an _old/ subfolder. Every reconcile and console request
        opened one file of each per instance ever started (skills-setup: ~2300 after 4 days; first console
        request 11-20 s on a cold cache). Moved, not deleted. Never fails the tick."""
        today = day_of(self.now)
        if self.dry or self.reg.data.get('marks_retired_day') == today:
            return
        # Only live records: the registry keeps stopped/failed records until archive() moves them (a week),
        # so keeping every registry id kept every mark (the first live run moved nothing).
        keep = mark_keepers(self.reg.active(), self.items)
        try:
            alive, stats = retire_marks(self.family_dir, self.board, self.now, keep, self.MARK_KEEP_S)
        except Exception as e:
            self.reg.log(action(self.now, 'retire_marks_error', error=repr(e)[:300]))
            return
        self.reg.data['marks_retired_day'] = today
        if alive or stats:
            self.reg.log(action(self.now, 'retire_marks', alive=len(alive), statuses=len(stats)))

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

    def compact_board(self):
        """R1024: fold long-finished items into the board's snapshot, their events into the cold archive
        (Board.compact), at most every board_compact_every. Never fails the tick."""
        keep = self.pol.get('board_compact_after') or 0
        last = self.reg.data.get('board_compact_t') or 0
        if self.dry or not keep or self.now - last < (self.pol.get('board_compact_every') or 21600.0):
            return
        self.reg.data['board_compact_t'] = self.now
        try:
            res = self.board.compact(keep, self.now, keep_n=self.pol.get('board_compact_keep') or 0)
        except Exception as e:
            self.log('board_compact_error', error=repr(e)[:200])
            return
        if res['events']:
            self.log('board_compact', **res)
            self.refresh_board()

    def memory_snapshot_root(self):
        """R1172: policy memory_snapshot_root, else the runtime adapter's default. $AB_MEMORY_SNAPSHOT=0 turns the
        adapter default off (the test suite sets it so no test touches the real home folder); an explicit policy
        path still runs."""
        r = self.pol.get('memory_snapshot_root')
        if r is None:
            if os.environ.get('AB_MEMORY_SNAPSHOT', '1').strip().lower() in ('0', 'false', 'no', 'off'):
                return ''
            fn = getattr(self.rt, 'memory_snapshot_root', None)
            r = fn() if callable(fn) else None
        return os.path.expanduser(r) if r else ''

    def memory_snapshot(self):
        """R1172 (user R1124 = B+b): at most every memory_snapshot_every, commit <root>/*/memory/** to the local git
        repo at <root> (brickyard.memsnap: init + add + commit only, staged paths checked first). Done by the daemon
        itself, so every writer's memory is versioned without anyone remembering to commit. Never fails the tick."""
        last = self.reg.data.get('memory_snapshot_t') or 0
        if self.dry or self.now - last < (self.pol.get('memory_snapshot_every') or 3600.0):
            return
        root = self.memory_snapshot_root()
        if not root:
            return
        self.reg.data['memory_snapshot_t'] = self.now
        try:
            res = memsnap.snapshot(root, self.now)
        except Exception as e:   # retried next period
            self.reg.log(action(self.now, 'memory_snapshot_error', root=root, error=repr(e)[:300]))
            return
        if res['status'] in ('committed', 'refused'):
            self.reg.log(action(self.now, 'memory_snapshot', **res))

    def wait_commits(self):
        """R579: a `restart:*` wait whose commit is not on the code repo's HEAD and has no rewrite (it never landed
        itself: redone by a cherry-pick or a conflict fix in another branch) is matched to its twin on HEAD (same
        author, author time, subject), else to the newest commit after the wait whose message starts with the
        item's id; a match becomes a rewrite, so restart_waits settles it. Unmatched for WAIT_MISSING_AFTER:
        listed in _runtime/wait_commits.json, which the console shows in red; if it is also on no branch (a
        conflict fix dropped it with `rebase --skip`), the wait is released back to open with a note (R1963)."""
        if self.dry:
            return
        try:     # R10866: plan (reads, git) and write; the run loop plans in the head thread (headclock)
            headclock.apply_wait_commits(self, headclock.plan_wait_commits(self))
        except Exception as e:      # never fail a tick over this
            self.log('wait_commits_error', error=repr(e)[:200])

    def restart_waits(self):
        """Board R300: an item waiting on `restart:daemon` / `restart:console` is live once that process runs
        code no older than what is on disk (it started after the last change), whether the restart came before or
        after the wait was posted. The board then settles it to done. R10866: headclock plans and applies it."""
        if self.dry:
            return
        headclock.apply_restart_waits(self, headclock.plan_restart_waits(self))

    def gate_waits(self):
        """An item waiting on `merges:<n>` (board) is met once n branches have merged since the wait was posted,
        counted cheaply from the action log — no agent is spun up during the wait. R2388: a card with only such
        gates left is closed at once and the gate lives on as its recheck (Board.fire_rechecks, below); the
        resolve_gates path is left for a gate met while the card still waits on a restart."""
        if self.dry:
            return
        try:
            read = {}

            def actions_since(t):
                # R10866: the action log once per day its waits start on, not once per waiting card (every
                # caller filters by its own `t`, so the records of the rest of that day change nothing)
                k = day_of(t) if t else ''
                if k not in read:
                    read[k] = self.reg.actions(since_t=t)
                return read[k]

            def merges_since(t, inst=None):
                # R2577: from the waiting instance's own merge on (0 while its branch has not landed)
                return merges_after(actions_since(t), t, inst, self.reg.instances)[0]

            def count_since(source, pattern, t, card=None):
                # R2323: `count:<source>:<n>` — a bounded regex count, never a command. An error is logged and
                # counts 0, so the card is not met wrongly; its required --deadline still releases it.
                try:
                    if source != 'actions' and 'board' not in read:
                        read['board'] = self.board.events()
                    recs = actions_since(t) if source == 'actions' else read['board']
                    return board_count_since(source, recs, pattern, t, card)
                except Exception as e:
                    self.log('count_gate_error', source=source, pattern=str(pattern)[:80], error=repr(e)[:200])
                    return 0

            def own_start(t, inst=None):
                # R10675: count: also counts from the waiting instance's own merge on (none while it has not landed);
                # an unreadable log counts nothing (branch '?'), like count_since's error path
                try:
                    return own_merge_start(self.reg.actions(since_t=t), t, inst, self.reg.instances)
                except Exception as e:
                    self.log('count_gate_error', source='own_merge', error=repr(e)[:200])
                    return t, '?'
            n = self.board.resolve_gates(merges_since, count_since, own_start)
            if n:
                self.log('gate_waits_met', n=n)
            # R2388: a card left waiting only on merges:/count: is delivered: the board closes it (also the ones
            # parked before this rule), and its recheck is watched here; met or expired -> a new card
            self.board.settle()
            for card, new, why in self.board.fire_rechecks(self.now, merges_since, count_since,
                                                           self.pol.get('wait_deadline_default'), own_start):
                self.log('recheck_fired', item=card, card=new, why=why)
        except Exception as e:          # never fail a tick over this
            self.log('gate_waits_error', error=repr(e)[:200])

    def deadline_waits(self):
        """R2885: a wait with a deadline (`ab wait --deadline`, or policy `wait_deadline_default` for a
        `merges:` gate) that has passed with its conditions still unmet is released back to open, so a fresh
        instance concludes from what it has instead of waiting forever. Pure Python each tick, no agent spun
        up during the wait (like gate_waits)."""
        if self.dry:
            return
        try:
            n = self.board.resolve_expired_waits(self.now, self.pol.get('wait_deadline_default'))
            if n:
                self.log('wait_deadlines_released', n=n)
        except Exception as e:          # never fail a tick over this
            self.log('deadline_waits_error', error=repr(e)[:200])

    def user_waits(self):
        """Board R2536: an item that did `ab wait --on user` never lapses and nothing clears a `user` wait, so
        once its asking instance ends (one task, one instance) it sits claimed forever even after the user
        answers the question it posted. orphan_replies() delivers an answer nobody read yet; the gap this closes
        is the answer already read by the workload (orphan_replies gave up) while the task was never resumed —
        exactly the stuck R2447/R1959 (their questions R2455/R1961 carry the workload in `readers`). When every
        still-pending wait is the `user` one, no live instance holds it, and the question(s) it named are both
        answered and already read by its workload, release it back to `open` so a fresh instance re-claims it
        and acts on the answer. (Live holders, and answers not read yet, are left to wakes()/orphan_replies.)"""
        if self.dry:
            return
        try:
            live = {i for s in self.live.values() for i in s}
            n = 0
            for it in sorted(self.items.values(), key=lambda i: i['seq']):
                w = it.get('waiting')
                if not (it['state'] == 'claimed' and w and 'user' in w['on']
                        and 'user' not in (w.get('resolved') or {})):
                    continue
                if any(not _user_pending(p) for p in (w.get('pending') or [])):
                    continue   # a non-user wait (children/restart/merges) is still unmet
                if w.get('instance') in live:
                    continue   # the asking instance is still running; wakes() delivers the answer in-turn
                wl = it.get('to')
                # questions posted during this claim that were asked for it (R5644: question_owner -- an id only in
                # the text counts only when the question names no card on purpose; R305 (parent R294) mentioning
                # R237 must not hold R237's release on R305's answer)
                qs = [q for q in self.items.values()
                      if q.get('to') in HUMAN and q['kind'] in CLAIMABLE
                      and (q.get('t') or 0) >= (it.get('claim_t') or 0) and it['id'] in _mentions(q)
                      and it['id'] in question_owner(self.items, q, mentions=True, scan=False)]
                if not qs or not all(q['state'] in ('done', 'cancelled') and answer_taken(self.items, q, wl)
                                     for q in qs):
                    continue   # no question answered-and-read for its workload -> orphan_replies still owns it
                # R1584: orphan_replies posted a forward item for the answer; that item is taking it on. Releasing
                # this one too made a second instance redo it (R1522 asked the user again as R1564). Wait while the
                # forward item runs; once it ends, this item ends with its result instead of being redone.
                handled = self.reg.data.get('orphan_replies') or {}
                # R3056: likewise any other item the answer was handed to (delivered_to on the question)
                fwd = [self.items[h] for h in dict.fromkeys(
                    [handled.get(q['id']) for q in qs] + [delivered_to(q) for q in qs])
                    if h in self.items and h != it['id']]
                if fwd:
                    if any(f['state'] not in ('done', 'cancelled') for f in fwd):
                        continue
                    res = '；'.join(f'{f["id"]} {f["state"]}: {(f.get("result") or f.get("reason") or "").strip()}'
                                   for f in fwd)
                    self.board.done(it['id'], AUTO, f'用户的回答由 {", ".join(f["id"] for f in fwd)} 接着处理：{res}',
                                    force=True)
                    self.log('user_wait_closed_by_forward', id=it['id'], forward=[f['id'] for f in fwd])
                    n += 1
                    continue
                try:   # retake: a hand-over to an instance that ended without resuming this item (R2536)
                    self.board.release_user_wait(it['id'], answers=[q['id'] for q in qs], retake=True)
                except Conflict as e:
                    self.log('user_wait_skipped', id=it['id'], reason=str(e))
                    continue
                self.log('user_wait_resumed', id=it['id'], questions=[q['id'] for q in qs])
                n += 1
            if n:
                self.refresh_board()
        except Exception as e:          # never fail a tick over this
            self.log('user_waits_error', error=repr(e)[:200])

    # ------------------------------------------------------------ 1. observe
    def observe(self):
        health = self.wants(clocks.HEALTH)     # R10651: a health request per instance only on a turn end or the sweep
        for rec in self.reg.active():
            if not rec['turn'].get('running'):
                if not health:
                    continue
                self.check_resident(rec)
                self.refused_while_idle(rec)   # R1375: every tick; `startup` is False after a self-restart handover
                continue
            if self.rt.alive(rec['handle']):
                continue
            if self.startup and self.ended_while_down(rec):
                continue
            self.turn_ended(rec)
        self.stop_idle_workers()

    def done_worker(self, rec):
        """One task per instance (R299/R345; fixed since R5253 removed the worker_one_task switch): a long instance
        holding no claim and no hand-off of its own has no task left -> it ends (the next ready item gets a fresh
        instance). Shared by turn_ended and stop_idle_workers (R326)."""
        return (rec['kind'] == 'long' and rec['state'] == 'active'
                and not self.holds_claims(rec) and not self.own_handoff(rec))

    def stop_idle_workers(self):
        """R326: an idle instance whose turn ended while it still held a claim (a `wait --on children`) stays when
        the board later settles that item; nothing then ended it, and reconcile's backlog scale counted it a free
        slot, so '1 ready <= 1 idle' never started anyone and nothing woke it either (R313 sat 11 min). Each tick
        ends such an idle worker as turn_ended would; not one whose branch the merge queue is landing right now."""
        for rec in self.reg.active():
            if rec['turn'].get('running') or rec.get('merging') or not self.done_worker(rec):
                continue
            if self.warm(rec):
                continue     # R4353: kept for a Quote of the card it just closed
            self.finish(rec, 'stopped', 'idle with no claim held (one task per instance)'
                        + (f'; kept warm for a Quote of {rec["warm"]}, none came' if rec.get('warm') else ''))
            self.changed = True

    def warm(self, rec):
        """R4353 (policy quote_resume_hot): -> the id of the user's card this idle, claimless instance closed, while
        a Quote of that card may still go to its session instead of a fresh instance; else None. Warm = the same
        bar as cold() the other way round: its turn ended under cold_wake_idle_s ago (the conversation cache is
        still there) and its context is under cold_wake_tokens. Only a card from the user: only those get quoted."""
        idle_s, tok = self.pol.get('cold_wake_idle_s'), self.pol.get('cold_wake_tokens')
        ended = (rec.get('turn') or {}).get('ended_t')
        if (self.dry or not self.pol.get('quote_resume_hot') or not idle_s or not tok or not ended
                or rec['kind'] != 'long' or rec['state'] != 'active' or rec['turn'].get('running')
                or rec.get('limit_cut') or rec.get('last_error') or (rec.get('context_tokens') or 0) >= tok
                or self.now - ended >= idle_s):
            return None
        done = [i for i in self.items.values() if i['state'] == 'done' and i.get('done_instance') == rec['id']
                and i.get('from') in HUMAN]
        return max(done, key=lambda i: i.get('closed_t') or 0)['id'] if done else None

    def ended_while_down(self, rec):
        """First tick of a `run` (R464): a turn whose process is gone without a result was not a failed turn: it
        ended with the process tree it ran in (2026-11-18: a desktop agent app update took the daemon and #9/#15 with it)
        while no daemon ran. -> True when recorded as stopped. Its claims follow the usual rules (lease lapses)."""
        tele = self.rt.telemetry(rec['handle']) or {}
        if tele.get('ok', True) is not False or tele.get('result'):
            return False             # it finished (well or with its own error) while the daemon was away: ordinary path
        if self.dry:
            return True
        rec['turn'].update(running=False, ended_t=self.now)
        self.finish(rec, 'stopped', f'{ENDED_WITH_HOST}; turn {rec["turn"].get("n")} had no result'
                    + (f' ({tele["error"]})' if tele.get('error') else ''))
        return True

    def check_resident(self, rec):
        """Between turns: an instance whose resident process died is failed (reconcile then proposes a
        replacement, as for any lost instance). Runtimes without resident processes answer None."""
        if rec['state'] not in ('active', 'rotating', 'stopping'):
            return
        try:
            h = getattr(self.rt, 'health', lambda _h: None)(rec['handle'])
        except Exception as e:
            h = {'ok': None, 'error': f'health check failed: {e}'}
        if h is None or h.get('ok'):
            rec.pop('health_misses', None)
            if h is not None:
                rec['health_ok_t'] = self.now     # its last heartbeat, shown when it goes (R343)
                self.note_background(rec, h)
                self.note_background_turn(rec, h)
            return
        if h.get('ok') is None:
            rec['health_misses'] = rec.get('health_misses', 0) + 1
            if rec['health_misses'] < MAX_HEALTH_MISSES:
                return
        why = f'resident process gone: {h.get("error") or "no answer"}'
        if self.dry:
            rec['last_error'] = why
            return
        if rec['state'] == 'stopping':   # asked to stop (pause, `daemon stop`): its process ending is the stop
            self.stop_paused(rec, rec.get('stop_reason') or why)
            return
        if self.startup and h.get('ok') is False:   # gone while no daemon ran (R464): not a crash of its own
            self.finish(rec, 'stopped', f'{ENDED_WITH_HOST}; {why}')
            return
        # R343: say what the user needs to tell a crash from a process stopped from outside: when it last
        # answered and whether it held anything. An idle one holding nothing lost no work.
        claims = sorted(i['id'] for i in self.items.values() if i['state'] == 'claimed' and i['instance'] == rec['id'])
        last = rec.get('health_ok_t') or (rec.get('turn') or {}).get('ended_t')
        rec['gone'] = {'last_ok_t': last, 'claims': claims, 'idle': True}
        why += (f'; last answered {iso(last)}' if last else '; never answered a health check')
        why += (f'; it held {", ".join(claims)}' if claims
                else '; idle, no claim held (nothing lost: if it was stopped from outside, Clear it)')
        rec['last_error'] = why
        self.finish(rec, 'failed', why)

    def note_background(self, rec, h):
        """R7702: between our turns the agent may run turns of its own (a background command or subagent it
        started finished and woke it). We send none of them, so the record said 'turn ended' and the console
        showed idle while it worked (R7695: the user thought it waited for a Quote). Keep what the runtime's
        health says about them: rec['bg'] = {t: its newest such output, turns: how many it closed, busy: one in
        flight}; only output after our last turn ended counts (dropped when we start a turn: start_turn)."""
        t = h.get('unsolicited_t')
        ended = (rec.get('turn') or {}).get('ended_t') or 0
        busy = bool(h.get('unsolicited_busy'))
        if not t or (t <= ended and not busy):
            rec.pop('bg', None)
            return
        rec['bg'] = {'t': t, 'turns': int(h.get('unsolicited_turns') or 0), 'busy': busy}

    def note_background_turn(self, rec, h):
        """R9960: a turn the agent ran by itself (woken by its own background job) is judged like one of ours for
        the plan limit. Before, only our turns were: one refused there left the instance holding its claim, not
        cut off, so neither the move to a switched account nor the resume after the reset (limit_resumes) saw it
        (R6493 sat 4h). Each such result once (rec['bg_seen_t'], its end time); not while a turn of ours runs
        (that turn's own end decides)."""
        last = h.get('unsolicited_last')
        if not isinstance(last, dict) or not last.get('ended_t') or rec['turn'].get('running'):
            return
        if last['ended_t'] <= (rec.get('bg_seen_t') or 0):
            return
        rec['bg_seen_t'] = last['ended_t']
        if last.get('session'):
            rec['handle']['session'] = last['session']
        if last.get('ok', True):
            rec.pop('limit_cut', None)
            return
        if not hit_plan_limit(last):
            return
        rec['last_error'] = last.get('error') or 'turn failed'
        self.log('turn_end', workload=rec['workload'], instance=rec['id'], turn=f'bg{last.get("n")}', ok=False,
                 error=rec['last_error'], reason='a turn the agent ran by itself hit the plan usage limit')
        until = last.get('plan_usage_resets_t')
        if not isinstance(until, (int, float)):
            until = last['ended_t'] + PLAN_LIMIT_FALLBACK   # counted from the refusal, not from when we saw it
        if until > self.now:   # a refusal seen only after its window reset (a daemon restart) holds nothing
            self.hold_plan_limit(rec, dict(last, plan_usage_resets_t=until))
        rec['limit_cut'] = True   # limit_resumes: resumed once the window reset, or moved to a switched account

    def note_statuses(self):
        """R8254: every tick, each instance record gets its `status` (registry.instance_status), the one place
        working / background / waiting / idle / ended is worked out; the console and `daemon status` only show it.
        Waiting on: its questions to the user still open, and items it parked with `ab wait`. Ended records that
        already have one are left alone (nothing about them changes). R10659: a record's status is replaced only
        when it differs; -> how many changed (0 = nothing to save for it)."""
        changed = 0
        humans = set((getattr(self, 'view', None) or {}).get('human') or ()) | set(HUMAN)
        asks, parked = {}, {}
        for i in sorted(self.items.values(), key=lambda i: i['seq']):
            if i['state'] not in ('open', 'claimed'):
                continue
            if i.get('poster') and i['kind'] in CLAIMABLE and i.get('to') in humans:
                asks.setdefault(i['poster'], []).append(i['id'])
            w = i.get('waiting') if i['state'] == 'claimed' else None
            if w and w.get('instance'):
                parked.setdefault(w['instance'], []).append(i['id'])
        for rec in self.reg.instances.values():
            ended = rec['state'] in TERMINAL
            if ended and (rec.get('status') or {}).get('state') == 'ended':
                continue
            last = None if ended else self.last_activity(rec['id'])
            st = instance_status(rec, self.now, asks.get(rec['id'], []) + parked.get(rec['id'], []), last)
            if st != rec.get('status'):
                rec['status'] = st
                changed += 1
        return changed

    def turn_ended(self, rec):
        tele = self.rt.telemetry(rec['handle']) or {}
        t = rec['turn']
        t.update(running=False, ended_t=self.now)
        if tele.get('session'):
            rec['handle']['session'] = tele['session']
        for k in ('context_pct', 'tokens', 'context_tokens'):
            if tele.get(k) is not None:
                rec[k] = tele[k]
        if tele.get('cost_usd') is not None:
            rec['cost_usd'] = round((rec.get('cost_usd') or 0) + float(tele['cost_usd']), 6)
            self.reg.add_spend(rec['id'], t['n'], tele['cost_usd'], self.now)
        if tele.get('plan_usage_pct') is not None:
            pu = {'pct': float(tele['plan_usage_pct']), 't': self.now, 'resets_t': tele.get('plan_usage_resets_t'),
                  'account': rec.get('account')}   # R478: the reading is that account's, not the family's
            wins = merge_plan_windows(plan_usage_of(self.reg.data, rec.get('account')),
                                      tele.get('plan_usage_windows'), self.now)
            if wins:
                pu['windows'] = wins   # R661: each window by name (whole account and model-specific)
            self.reg.data['plan_usage'] = pu
            self.reg.data.setdefault('plan_usage_by', {})[rec.get('account') or ''] = pu
        ok = tele.get('ok', True)
        limited = hit_plan_limit(tele)
        rec['last_error'] = None if ok else (tele.get('error') or 'turn failed')
        rec['fails'] = 0 if ok else rec.get('fails', 0) + (0 if limited else 1)   # R1575: the limit is no fault
        if ok:
            rec.pop('limit_cut', None)
        self.log('turn_end', workload=rec['workload'], instance=rec['id'], turn=t['n'], ok=ok,
                 error=rec['last_error'], cost_usd=tele.get('cost_usd'), context_pct=tele.get('context_pct'))
        if limited:
            self.hold_plan_limit(rec, tele)
        if rec['state'] == 'starting':
            self.finish(rec, 'failed', 'launch not confirmed (the daemon stopped between recording and launching)')
            return
        if limited:
            rec['limit_cut'] = True
            if t['n'] == 1 and not tele.get('session'):
                # nothing to resume: stopped, not failed; its item gets a fresh instance once the window resets
                self.finish(rec, 'stopped', f'plan usage limit hit on its first turn: {rec["last_error"]}')
                return
        if not ok and tele.get('model_unavailable') and self.model_refused(rec):
            return
        if not ok and tele.get('effort_unavailable') and self.effort_refused(rec):   # R4221
            return
        if t['n'] == 1 and not ok and not tele.get('session'):
            self.finish(rec, 'failed', f'first turn failed: {rec["last_error"]}')
            return
        if rec['fails'] >= MAX_FAILS:
            self.finish(rec, 'failed', f'{rec["fails"]} failed turns in a row: {rec["last_error"]}')
            return
        if self.done_worker(rec):
            card = self.warm(rec)
            if card:   # R4353: a Quote of the card it just closed goes on in this session (hot_quotes)
                rec['warm'] = card
                self.log('warm', workload=rec['workload'], instance=rec['id'],
                         reason=f'kept up to {self.pol["cold_wake_idle_s"] // 60}m for a Quote of {card} (context '
                                f'{(rec.get("context_tokens") or 0) / 1000:.0f}k < '
                                f'{self.pol["cold_wake_tokens"] / 1000:.0f}k)')
                return
            # one task, one fresh context (R299), for every instance (R345: no resident role): the next ready item
            # gets a new instance, not this one's history
            self.finish(rec, 'stopped', 'turn ended with no claim held (one task per instance)')

    def hold_plan_limit(self, rec, tele):
        """R1575: a turn hit the plan usage limit -> hold every start and turn until the window resets
        (its resetsAt, else PLAN_LIMIT_FALLBACK from now)."""
        until = tele.get('plan_usage_resets_t')
        if not isinstance(until, (int, float)) or until <= self.now:
            until = self.now + PLAN_LIMIT_FALLBACK
        acct = rec.get('account')   # R478: the hold is for the account the instance runs under
        prev = plan_limit_current(self.reg.data.get('plan_limit'), self.now, acct)
        self.reg.data['plan_limit'] = {'since': prev['since'] if prev else self.now, 'until': float(until),
                                       'error': rec['last_error'], 'instance': rec['id'], 'account': acct}
        if not prev:
            self.log('plan_limit', workload=rec['workload'], instance=rec['id'], until=float(until),
                     reason=f'plan usage limit: no start or turn until {iso(until)}: {rec["last_error"]}')

    def limit_resumes(self):
        """R1575: once the window reset, one turn for an idle instance the limit cut off while it held a claim
        (nothing else would wake it: its item is claimed, so no new-work wake names it)."""
        if self.plan_limit():
            return
        other = plan_limit_current(self.reg.data.get('plan_limit'), self.now)   # R478: another account's hold
        for rec in self.reg.active():
            if not rec.get('limit_cut') or rec['state'] != 'active' or rec['turn'].get('running'):
                continue
            if other and (other.get('account') or None) == (rec.get('account') or None):
                # its own account is still over the limit: a resume there would be refused again. R1686: the
                # selected account is not (else plan_limit() held above), so the user switched to go on: a
                # successor under the selected one takes the claim and the worktree (start_account skips an
                # account over its limit). A resident process keeps the token it started with, so a new instance.
                if rec['kind'] != 'long' or not self.holds_claims(rec) or rec.get('merging') \
                        or not self.pins_accounts():
                    continue
                if self.slots() <= 0 or self.over_budget():
                    return
                old, cur = rec.get('account') or DEFAULT_ACCOUNT, self.account() or DEFAULT_ACCOUNT
                why = (f'account {old} is over its plan limit until {iso(other["until"])}; '
                       f'the work continues under the selected account {cur}')
                line = (f'your predecessor was cut off by the plan usage limit of account {old}; you run under '
                        f'account {cur}: continue its item')
                if self.hand_on(rec, [line], why, f'its account {old} hit the plan usage limit; moved to {cur}'):
                    rec.pop('limit_cut', None)
                continue
            if rec['kind'] != 'long' or not self.holds_claims(rec):
                rec.pop('limit_cut', None)
                continue
            if self.slots() <= 0 or self.over_budget():
                return
            line = ('resume: your last turn was cut off by the plan usage limit, which has reset now; '
                    'continue the item you hold')
            if self.deliver(rec, [line]):
                rec.pop('limit_cut', None)

    def finish(self, rec, state, why):
        if not self.dry and self.holds_process(rec):
            self.rt.stop(rec['handle'])
        rec.update(state=state, stopped_t=self.now, stop_reason=why)
        self.log('stop' if state == 'stopped' else 'failed', workload=rec['workload'], instance=rec['id'], reason=why)
        self.drop_worktree(rec)
        self.clear_pointers(rec)

    def clear_pointers(self, rec):
        """R1169: remove the pln registry/pointer files the instance armed (only ones naming its plan)."""
        if self.dry:
            return
        try:
            home = self.pln_home
            if home is None:   # the core names no product path: the adapter says where pointers live
                fn = getattr(self.rt, 'plan_pointer_home', None)
                home = fn() if callable(fn) else None
            gone = plnclean.clear(rec, plan_dir_for(self.family_dir, rec['workload']), home, self.pln_chain)
        except Exception as e:   # housekeeping: never let it break a tick
            gone, err = [], str(e)
        else:
            err = None
        if gone or err:
            self.log('pln_clear', workload=rec['workload'], instance=rec['id'], ok=not err,
                     reason=err or f'removed {len(gone)}: ' + ', '.join(_posix(g) for g in gone))

    def holds_process(self, rec):
        """A turn in flight, or (resident runtimes) a long-lived process of the instance still running."""
        if self.rt.alive(rec['handle']):
            return True
        try:
            h = getattr(self.rt, 'health', lambda _h: None)(rec['handle'])
        except Exception:
            return False
        return bool(h and h.get('process'))

    # ------------------------------------------------------------ 2. status
    def write_statuses(self):
        """R10659: a status file is rewritten only when what it says changes, or its report time nears
        `stale_after` (the report time is the heartbeat that keeps the instance live): every tick calls this
        twice, and most ticks change nothing."""
        if self.dry:
            return
        refresh = float((getattr(self, 'pol', None) or {}).get('stale_after') or 1800.0) / 3
        for rec in self.reg.instances.values():
            if rec['state'] in ('stopped', 'failed'):
                if rec.get('status_closed'):
                    continue
                state = 'ending'
                rec['status_closed'] = True
            else:
                state = 'running' if rec['turn'].get('running') else 'idle'
            write_status(self.family_dir, rec['workload'], rec['id'], state=state,
                         context_pct=rec.get('context_pct'), tokens=rec.get('tokens'), cost_usd=rec.get('cost_usd'),
                         note=f'daemon: {rec["state"]}', now=self.now, refresh_after=refresh)

    # ------------------------------------------------------------ 3/4. proposals
    def proposals(self):
        for p in self.doc['proposals']:
            pid = p['id']
            if p['state'] == 'rejected':
                continue
            if pid in self.reg.data['actuated'] and not self.recheck(p):
                continue
            if p['kind'] not in ACTUATED_KINDS:
                # notify kinds have nothing to approve: not a held action (R465); the console shows an
                # abnormal one (unowned) as an alert and the rest on the items themselves
                if p['state'] == 'open' and CLASS_OF_KIND.get(p['kind']) != 'notify':
                    self.hold(pid, f'{CLASS_OF_KIND.get(p["kind"], p["kind"])}: the daemon does not act on '
                              f'`{p["kind"]}` proposals', p['summary'], p.get('workload'))
                continue
            by_user = p['state'] == 'approved' and p.get('decided_by') != 'policy'
            if not by_user and p['state'] == 'open' and p['kind'] in ('start', 'scale'):
                by_user = self.carry_approval(p)
            if p['kind'] in ('start', 'scale'):
                self.do_start(p, by_user)
            elif p['kind'] == 'pause':
                self.do_pause(p, by_user)
            else:
                self.do_point(p, by_user)
        # a cleared proposal never comes back under the same id (it gets #<gen>), so its record can go
        current = {p['id'] for p in self.doc['proposals']}
        self.reg.data['actuated'] = {k: v for k, v in self.reg.data['actuated'].items() if k in current}

    def carry_approval(self, p):
        """A start/scale the user approved can be cleared before it ran (no free turn slot that tick, or the
        backlog dipped), and reconcile then proposes the same key again under a new id. Within
        `approval_ttl` of that approval, and if it started nothing, the new proposal carries it: the user is
        not asked twice for the same scale-up (board R248)."""
        ttl = self.pol.get('approval_ttl')
        if not ttl:
            return False
        used = {r.get('proposal') for r in self.reg.data['instances'].values()}
        for c in reversed(self.doc.get('cleared') or []):
            if (c.get('key') == p['key'] and c.get('state') == 'approved' and c.get('decided_by') not in (None, 'policy')
                    and c.get('decided_t') and self.now - c['decided_t'] <= ttl and c['id'] not in used):
                note = f'carried over from {c["id"]} (approved by {c["decided_by"]}, not started yet)'
                if not self.dry:
                    decide(self.family_dir, p['id'], 'approve', by=c['decided_by'], note=note, now=self.now,
                           refresh=False)
                p.update(state='approved', decided_by=c['decided_by'])
                self.log('approve', id=p['id'], workload=p.get('workload'), by=c['decided_by'], note=note)
                return True
        return False

    def approve(self, p, note):
        if p['state'] == 'approved':
            return   # approved by policy on an earlier tick (actuation was interrupted)
        if self.dry:
            self.log('approve', id=p['id'], workload=p.get('workload'), by='policy', note=note)
            return
        decide(self.family_dir, p['id'], 'approve', by='policy', note=note, now=self.now, refresh=False)
        self.log('approve', id=p['id'], workload=p.get('workload'), by='policy', note=note)

    def mark(self, pid, what, insts=()):
        prev = self.reg.data['actuated'].get(pid) or {}
        if prev and not insts:   # a re-check tried to start and launched nothing: stop re-checking it
            prev['stalled_t'] = self.now
            return
        keep = [i for i in prev.get('instances', []) if i not in insts]
        self.reg.data['actuated'][pid] = {'t': self.now, 'action': what, 'instances': keep + list(insts)}

    def recheck(self, p):
        """R470: a start/scale is acted on from the current state every tick (target minus live), not once
        per proposal id. A proposal keeps its id while its condition holds, and since R299/R368 a worker exits
        after one task, so skipping an already-actuated id left the family at one worker with a backlog
        waiting. `actuated` still guards against restarting an instance that failed (no respawn loop) and
        a start that launched nothing."""
        if p['kind'] not in ('start', 'scale'):
            return False
        a = self.reg.data['actuated'][p['id']]
        if not a.get('instances'):
            why = 'its start launched nothing'
        elif a.get('stalled_t'):
            why = 'a later refill launched nothing'
        elif any(r.get('proposal') == p['id'] and r['state'] == 'failed' for r in self.reg.data['instances'].values()):
            why = 'an instance it started failed (no respawn loop)'
        else:
            return True
        if a.get('skipped') != why:   # shown on the dashboard next to the approved proposal
            a['skipped'] = why
            self.log('skip', id=p['id'], workload=p.get('workload'), reason=f'not refilled: {why}')
        return False

    def total_live(self):
        return sum(len(ids) for wl, ids in self.live.items()
                   if (self.wls.get(wl, {}).get('executor') or 'ai') == 'ai')

    def do_start(self, p, by_user):
        wl = p['workload']
        w = self.wls.get(wl)
        if not w or w['executor'] != 'ai':
            self.hold(p['id'], f'executor {w and w["executor"]}: not started by the daemon', p['summary'], wl)
            self.no_start(wl, f'executor {w and w["executor"]}: not started by the daemon')
            return
        have = len(self.live.get(wl, ()))
        if p['kind'] != 'start':
            want = p['detail'].get('to', have + 1)
        elif self.pol['scale_by_backlog'] and w['kind'] == 'long':   # R345: one instance per ready item, not Desired
            want = max(1, p['detail'].get('count', 1))
        else:
            want = max(w['desired'], 1, p['detail'].get('count', 1))
        n_new = max(0, want - have)
        if wl in self.hot_taken:   # R4353: reconcile counted the Quote a warm session took this tick as ready
            n_new = min(n_new, len(self.ready(wl)))
        if n_new == 0:
            return   # already satisfied (e.g. the registry knows instances reconcile can't see yet)
        if self.plan_limit():
            self.no_start(wl, self.no_slot())
            return   # R1575: the plan usage limit holds; status and the console header say until when
        n_new = min(n_new, self.slots())
        if n_new <= 0:   # every turn slot is busy: try again next tick; an approved one says why it waits
            self.no_start(wl, self.no_slot())
            if by_user:
                self.hold(p['id'], f'approved; waiting for a free turn slot (max_concurrent_turns '
                          f'{self.pol["max_concurrent_turns"]}, counted over all families)', p['summary'], wl)
            return
        cls = CLASS_OF_KIND[p['kind']]
        cap, per = self.pol['max_total'], w['max']   # R3732: the plan's Max column is the per-workload cap
        if self.pol['scale_by_backlog'] and w['kind'] == 'long' and not by_user:
            # R345: a backlog burst starts as many as the caps allow (min(N, Max)), not all or nothing
            room = per - have if cap is None else min(per - have, cap - self.total_live())
            n_new = min(n_new, max(room, 1))   # room <= 0: one, so the over_cap hold below says why
        if not by_user:
            why = []
            if cap is not None and self.total_live() + n_new > cap:
                why.append(f'over_cap: {self.total_live()} live + {n_new} > max_total {cap}')
            if have + n_new > per:
                why.append(f'over_cap: `{wl}` {have} live + {n_new} > max {per}')
            if self.over_budget():
                why.append(f'spend_over_budget: ${self.spent_today():.2f} spent today >= usd_per_day '
                           f'{self.pol["usd_per_day"]:.2f}')
            if cls in self.pol['require_approval'] or p['kind'] in self.pol['require_approval']:
                why.append(f'{cls}: listed in require_approval')
            if why:
                self.hold(p['id'], '; '.join(why), p['summary'], wl)
                self.no_start(wl, '; '.join(why))
                return
            self.approve(p, f'in policy: +{n_new} `{wl}`,{self.total_live() + n_new}/{self.pol["max_total"]} live, '
                            f'${self.spent_today():.2f} spent today')
        started = []
        for _ in range(n_new):
            rec = self.start_instance(wl, w, reason=p['kind'], proposal=p['id'])
            if rec:
                started.append(rec['id'])
        if started or wl not in self.itemless:   # R7216: nothing to claim is not a failed start (no_item)
            self.mark(p['id'], p['kind'], started)

    def do_pause(self, p, by_user):
        wl = p['workload']
        w = self.wls.get(wl) or {}
        ours = [r for r in self.reg.active(wl) if r['state'] in ('starting', 'active', 'rotating')]
        foreign = sorted({s['instance'] for s in w.get('live', [])} - {r['id'] for r in self.reg.active(wl)})
        if not by_user:
            why = []
            if foreign:
                why.append(f'instances not started by the daemon: {", ".join(foreign)}')
            if (w.get('desired') or 0) > 0 and 'cap' not in p['reason']:
                why.append('spec says running: an idle instance costs nothing between turns; set Desired to paused '
                           'in the spec to stop it (else it is started again)')
            if 'pause' in self.pol['require_approval']:
                why.append('pause: listed in require_approval')
            if why:
                self.hold(p['id'], '; '.join(why), p['summary'], wl)
                return
            self.approve(p, f'in policy: pause `{wl}` ({p["reason"]})')
        for r in ours:
            self.request_stop(r, p['reason'])
        self.mark(p['id'], 'pause', [r['id'] for r in ours])

    def do_point(self, p, by_user):
        """unblock / stale: wake an idle daemon instance of the workload about that item."""
        wl = p['workload']
        recs = [r for r in self.reg.active(wl) if r['state'] == 'active' and not r.get('warm')]   # R4353
        idle = [r for r in recs if not r['turn'].get('running')]
        if not recs:
            if p['kind'] == 'stale' and by_user and self.give_back(p['subject']):
                self.mark(p['id'], p['kind'], [])
                return
            self.hold(p['id'], f'wake: no daemon instance of `{wl}` to point at it', p['summary'], wl)
            return
        if not idle or self.slots() <= 0:
            return   # busy: try again next tick
        if not by_user:
            why = []
            if self.over_budget():
                why.append(f'spend_over_budget: ${self.spent_today():.2f} spent today')
            if 'wake' in self.pol['require_approval']:
                why.append('wake: needs approval by policy')
            if why:
                self.hold(p['id'], '; '.join(why), p['summary'], wl)
                return
            self.approve(p, f'in policy: point an idle `{wl}` instance at {p["subject"]}')
        rec = self.idlest(idle)
        steal = (f' Its holder looks gone: take it over with `claim {p["subject"]} --steal`.'
                 if p['kind'] == 'stale' and self.items.get(p['subject'], {}).get('state') == 'claimed' else '')
        self.deliver(rec, [f'reconcile: {p["summary"]} ({p["reason"]}).{steal}'])
        self.mark(p['id'], p['kind'], [rec['id']])

    def give_back(self, iid):
        """R11199 (R11148 fix A): the user approved taking over card `iid` whose holder looks gone, and the workload
        has no instance to point at it (R630 sat held 'no daemon instance to point at it' for hours). The card
        goes back to open, so the next tick starts a fresh instance that claims it like any ready card. Only while
        its holder is not live (a live one is pointed at instead). -> True when it was given back."""
        it = self.items.get(iid) or {}
        holder = it.get('instance')
        if it.get('state') != 'claimed' or holder in {i for s in self.live.values() for i in s}:
            return False

        def check(items):
            cur = items.get(iid) or {}
            if cur.get('state') != 'claimed' or cur.get('instance') != holder:
                raise Conflict(f'{iid} is no longer claimed by {holder}')
        try:
            self.board.append({'op': 'release', 'id': iid, 'instance': AUTO, 'drop_wait': True}, check)
        except Conflict:
            return False
        self.board.note(iid, f'持有它的实例 {holder} 失联，用户批准接管，而这个族当时没有能指派的实例：'
                             f'守护进程把它放回队列（{iso(self.now)}），由新实例接着做。', instance=AUTO)
        self.log('stale_given_back', id=iid, instance=holder, reason='approved stale, no instance to point at it')
        return True

    # ------------------------------------------------------------ actuation primitives
    def idlest(self, recs):
        return min(recs, key=lambda r: (r['turn'].get('ended_t') or r.get('started_t') or 0, r['id']))

    def start_instance(self, wl, w, reason, proposal=None, predecessor=None):
        plan_dir = plan_dir_for(self.family_dir, wl)
        workdir = self.workdir_for(wl)
        pred = self.reg.instances.get(predecessor) if predecessor else None
        setup = self.rt.setup_steps(wl, plan_dir, workdir)
        # every instance is a peer with the same brief (R345)
        last = [h for h in handoffs(self.board, wl, self.items) if h.get('state') != 'cancelled']
        # R3596: an unread hand-off whose own successor this daemon starts (or is starting) is not this one's
        # R4571: a successor's own hand-off is its predecessor's, even when another one was written after it
        has_ho = bool(last) and (predecessor is not None and any(h.get('instance') == predecessor for h in last)
                                 or wl not in (last[-1].get('readers') or [])
                                 and not successor_pending(last[-1], self.reg.instances, self.now))
        wrec = self.reg.wl(wl)
        n = max(wrec['count'], self.wls.get(wl, {}).get('seen_instances', 0)) + 1
        inst = self.rt.new_instance_id()
        for _ in range(100):   # never reuse an id the registry knows (it is also the conversation id)
            if inst not in self.reg.instances:
                break
            inst = self.rt.new_instance_id()
        else:
            raise RuntimeError(f'runtime keeps returning known instance ids ({inst})')
        name =f'{self.p["name"]}/{wl}#{n}'
        wt = None
        # R240: a fresh instance starts with an item already claimed for it; R7216: none to claim, no instance
        # (it used to start anyway and look in the inbox itself, and found nothing there either). A rotation
        # successor (`pred`) is not gated: its predecessor still holds the work, and it starts from the plan.
        will_pre = not has_ho and not self.dry
        if will_pre and pred is None and not self.ready(wl):
            self.no_item(wl)
            return None
        fix = self.merge_fix(wl) if will_pre and pred is None and self.pol.get('merge_queue') else None
        src = pred or (fix[1] if fix else None)    # whose worktree it takes over (R769: a failed merge's owner)
        # R3556: an item the user did not authorize (`modify: no`) gets no worktree
        ro = None if fix else self.unauthorized_start(wl, pred, will_pre)
        if not self.dry and not ro:
            try:
                wt = self.take_worktree(wl, inst, src)
            except RuntimeError as e:   # no worktree, no start: it would edit a shared checkout (R261)
                self.no_worktree(wl, inst, name, reason, e)
                return None
        env = self.env_for(wl, inst, plan_dir, wt, predecessor)
        pre = None
        if will_pre:
            # R3556: an instance takes an item of its own kind only (with a worktree: one that may modify)
            pre = self.preclaim(wl, inst, env, plan_dir, only=fix[0]['id'] if fix else None, modify=not ro)
            if ro and not pre and pred is None:   # the unauthorized item went to someone else: start as any other
                ro = None
                try:
                    wt = self.new_worktree(wl, inst)
                except RuntimeError as e:
                    self.no_worktree(wl, inst, name, reason, e)
                    return None
                env = self.env_for(wl, inst, plan_dir, wt, predecessor)
                pre = self.preclaim(wl, inst, env, plan_dir)
            if fix and not pre:     # someone else got the [merge] item: give the worktree back, take a new one
                fix[1].pop('worktree_to', None)
                src = None
                try:
                    wt = self.new_worktree(wl, inst)
                except RuntimeError as e:
                    self.no_worktree(wl, inst, name, reason, e)
                    return None
                env = self.env_for(wl, inst, plan_dir, wt, predecessor)
                fix = None
                pre = self.preclaim(wl, inst, env, plan_dir)
            elif fix:
                worktrees.enable_rerere(wt['repo'], run=self.git)
                self.log('worktree_adopted', workload=wl, instance=inst, owner=src['id'], item=fix[0]['id'],
                         branch=wt.get('branch'))
            if not pre and pred is None:   # R7216: every claim lost its race (or failed): no instance, the worktree goes back
                self.unstart(wl, inst, name, reason, wt, src)
                return None
        kcard = pre['id'] if pre else (pred or {}).get('kcard')
        if kcard and not self.dry:     # R11131-1: the card's own knowledge worktree, before its brief names it
            kh = self.knowledge_worktree(plan_dir, kcard, wl, inst)
            if kh:
                env[kn.CARD_HOME_ENV] = kh
        wt_brief = dict(info=wt, merge_queue=bool(self.pol.get('merge_queue')),
                        fix=fix[0]['id'] if fix else None) if wt else None
        # R2049: the start skills, once the item and the worktree are known
        if ro:
            env['AB_MODIFY'] = 'no'     # as env_for gives it on later turns
        rules, this = briefs.start_parts(self.pol, self.cmds, setup, self.family_dir, wl, self.board_root,
                                         _posix(plan_dir), has_ho, preclaim=pre, worktree=wt_brief,
                                         modify=self.ro_word(ro, pre) if ro else None,
                                         hooks=getattr(self.rt, 'action_rule_hooks', False),
                                         parallel=getattr(self.rt, 'parallel_calls', False))
        brief = rules + '\n\n' + this if rules and this else rules or this
        # R4334: a runtime that takes a system prompt gets the rules there (shared 1-hour cache prefix)
        # (policy rules_in_system: false keeps the whole brief in the first message); `first` is what is sent
        first = brief
        split = bool(rules and this and getattr(self.rt, 'system_prompt_file', False)
                     and self.pol.get('rules_in_system', True))
        if split:
            first = this
        lim = self.limits()
        # R883: the item's model (a rotation successor keeps its predecessor's)
        mdl = self.item_model(pre['id']) if pre else (pred or {}).get('model')
        acct = self.start_account(pre['id'] if pre else None, pred)   # R1336: earlier work keeps its account
        if self.pins_accounts():
            env['AB_ACCOUNT'] = acct or DEFAULT_ACCOUNT
        if acct != self.account():
            self.log('account_kept', workload=wl, instance=inst, account=acct,
                     reason=f'runs under account {acct or DEFAULT_ACCOUNT} (where '
                            f'{pre["id"] if pre else predecessor} was worked on before), not the selected '
                            f'{self.account() or DEFAULT_ACCOUNT}')
        if mdl and self.model_blocked(acct, mdl):   # R1336: refused there lately: the default model instead
            self.log('model_skipped', workload=wl, instance=inst, model=mdl, account=acct,
                     reason=f'account {acct or DEFAULT_ACCOUNT} may not use model {mdl}: starts on the default model')
            mdl = None
        if mdl:
            env['AB_MODEL'] = mdl
        eff = self.start_effort(pre['id'] if pre else None, pred, acct, mdl, wl, inst)   # R4221
        if eff:
            env['AB_EFFORT'] = eff
        rec = {'id': inst, 'workload': wl, 'kind': 'long', 'role': 'peer',
               'name': name, 'reason': reason,
               'proposal': proposal, 'predecessor': predecessor, 'successor': None, 'state': 'starting',
               'handle': {'instance': inst, 'runtime_dir': runtime_dir(self.family_dir)},   # placeholder until launched
               'started_t': self.now, 'stopped_t': None, 'stop_reason': None,
               'turn': {'n': 1, 'running': True, 'started_t': self.now, 'ended_t': None, 'kind': 'start'},
               'context_pct': None, 'tokens': None, 'cost_usd': 0.0, 'last_error': None,
               'start_seq': self.board_seq(), 'rotate_attempts': 0, 'status_closed': False,
               'workdir': workdir}
        if mdl:
            rec['model'] = mdl
        if eff:
            rec['effort'] = eff
        if acct:
            rec['account'] = acct   # R478: whose plan its usage readings and limit holds belong to
        if kcard:
            rec['kcard'] = kcard
        if wt:
            rec['worktree'] = wt
            if src and src.get('worktree_to') == inst:
                rec['worktree_from'] = src['id']
        if ro:      # R3556: no worktree, so no branch: the merge queue and the worktree clean-up pass it by
            rec['unauthorized'] = ro
        # R4375: what its rules were built from, and their fingerprint (quote_misfit: changed -> no Quote to it)
        rec['rules_args'] = {'setup': list(setup or []), 'plan_dir': _posix(plan_dir), 'has_ho': bool(has_ho),
                             'preclaim': _slim_preclaim(pre), 'worktree': wt_brief,
                             'modify': self.ro_word(ro, pre) if ro else None}
        rec['rules_print'] = self.rules_print(wl, rec['rules_args'])
        if self.dry:
            cmd = self.rt.describe_start(inst, wl, first, workdir, env, name, lim)
            self.log('start', workload=wl, instance=inst, name=name, reason=reason, cmd=cmd, brief=brief)
            self.live.setdefault(wl, set()).add(inst)
            self.dry_starts += 1
            return rec
        if split:   # R4334: the rules file, named on every process of this instance (env_for)
            rec['system_file'] = env['AB_SYSTEM_PROMPT_FILE'] = self.write_brief(inst, 'system', rules)
        wrec['count'] = n
        self.reg.instances[inst] = rec
        self.save()                              # record first: a crash can't leave an unrecorded process
        self.write_brief(inst, 1, brief)         # the whole brief, as the instance reads it (rules + first)
        try:
            handle = self.rt.start(inst, wl, first, workdir, env, name, lim)
        except Exception as e:   # launch failed: record it, never retry blindly
            rec['turn']['running'] = False
            if pre:   # R240: give the item back, nobody will work on it
                try:
                    self.board.release(pre['id'], inst)
                except Exception:
                    pass
            self.finish(rec, 'failed', f'start failed: {e}')
            self.save()
            return None
        if pre:
            rec['preclaimed'] = pre['id']
        rec['handle'] = dict(handle, instance=inst)
        rec.update({k: handle[k] for k in RESIDENT_KEYS if handle.get(k) is not None})
        rec['state'] = 'active'
        wrec['seq'] = self.board_seq()
        self.live.setdefault(wl, set()).add(inst)
        self.log('start', workload=wl, instance=inst, name=name, reason=reason, proposal=proposal,
                 predecessor=predecessor, cmd=handle.get('cmd'))
        self.clear_start_failures(wl, name)
        self.save()
        return rec

    def clear_start_failures(self, wl, name):
        """R522: a launch that failed before any turn ran (`start failed: …`) held no work, and the workload has
        now started again: nothing is left for the user to do, so its console alert goes (as the Clear button
        would; the record and actions.jsonl keep it). Other failures stay until the user clears them."""
        for r in self.reg.instances.values():
            if (r['workload'] == wl and r['state'] == 'failed' and not r.get('cleared_t')
                    and (r.get('stop_reason') or '').startswith('start failed:')):
                r.update(cleared_t=self.now, cleared_by='daemon')
                self.log('cleared', workload=wl, instance=r['id'], by='daemon',
                         reason=f'start failure cleared: {name} started after it (was: {r["stop_reason"]})')

    def unstart(self, wl, inst, name, reason, wt, src):
        """R7216: preclaim got no item for the instance about to start, so it does not start: a worktree taken
        over from its predecessor stays with it, a new one is removed again (it is clean and has nothing on it)."""
        if src and src.get('worktree_to') == inst:
            src.pop('worktree_to', None)
        elif wt:
            removed, msg = worktrees.release(wt, run=self.git)
            if not removed:
                self.log('worktree', workload=wl, instance=inst, ok=False, reason=msg)
        self.log('no_item', workload=wl, instance=inst, name=name,
                 reason=f'{reason}: not started, no ready item could be claimed for it')
        self.no_item(wl)

    def no_item(self, wl):
        """R7216: a start found no item to claim. Not a start that launched nothing (do_start does not mark its
        proposal for it): a proposal keeps its id while its condition holds, and once marked it would never be
        refilled, so a ready item posted later would wait until the proposal clears."""
        self.itemless.add(wl)
        self.no_start(wl, 'no ready item it could claim')

    def no_worktree(self, wl, inst, name, reason, e):
        self.log('failed', workload=wl, instance=inst, name=name, reason=f'start failed: {e}')
        self.board.post('notice', 'user', 'daemon', f'{name} not started: no worktree'[:200],
                        f'Starting {name} ({reason}) needs its own git worktree (policy worktrees), and '
                        f'git refused: {e}')

    def knowledge_worktree(self, plan_dir, iid, wl, inst):
        """R11131-1: -> card `iid`'s knowledge worktree (daemon/knowtrees.ensure), made when missing; '' without a
        knowledge repository, or when git refuses (logged; the instance then reads and writes the main checkout)."""
        from . import knowtrees
        try:
            return knowtrees.ensure(plan_dir, iid, run=self.git) if plan_dir else ''
        except RuntimeError as e:
            self.log('knowledge_worktree_failed', workload=wl, instance=inst, item=iid, error=str(e)[:300])
            return ''

    def preclaim(self, wl, inst, env, plan_dir, only=None, modify=None):
        """R240: claim the oldest ready item for the instance about to start and hand back what its brief shows
        ({'id', 'lines', 'hints'}), so it starts work without an inbox -> claim -> show round. None when nothing
        is ready or every claim lost its race; never raises (the instance then claims by itself).
        `only`: try just that item (R769: the [merge] item whose worktree it took over).
        `modify` (R3556): True / False = only items that may / may not modify (board.may_modify); None = any."""
        from .. import gittrack
        from ..board import BoardError
        from ..itemview import cites_user_answer, item_lines, knowledge_related
        from ..knowledge import knowledge_dir
        cands = [i for i in sorted(self.ready(wl), key=lambda i: i['seq'])
                 if modify is None or only or may_modify(i) == modify]
        for it in ([i for i in cands if i['id'] == only] if only else cands[:3]):
            try:
                self.board.claim(it['id'], wl, inst, extra=gittrack.at_claim(dict(os.environ, **env)))
            except BoardError:
                continue
            except Exception as e:
                self.log('preclaim', workload=wl, instance=inst, ok=False, reason=repr(e)[:200])
                return None
            try:
                self.items = self.board.fold()
                cur = self.items.get(it['id']) or it
                strong, more = knowledge_related(_posix(plan_dir) if plan_dir else None, cur,
                                                 self.items)   # R3403; R5559: items for a Quote's quoted card
                if plan_dir and knowledge_dir(plan_dir):   # R4423: file hook's bar (R9083-2: where it lives)
                    from .. import knowhints
                    knowhints.save_scores(knowhints.scores_path(runtime_dir(self.family_dir), inst),
                                          _posix(plan_dir), cur, self.items)
                    # R6275 (#15): what the brief lists, the file hook does not name again
                    knowhints.save_listed(runtime_dir(self.family_dir), inst, [n for n, _t in strong + more])
                if plan_dir:        # R9911: the file hook names pending rechecks on a file the instance touches
                    from .. import recheckfiles
                    recheckfiles.save(runtime_dir(self.family_dir), inst, _posix(plan_dir), self.items, it['id'])
                pre ={'id': it['id'], 'lines': item_lines(cur, self.items), 'hints': strong, 'more': more,
                       'answers': cites_user_answer(cur, self.items)}   # R585: the brief fits the item
            except Exception as e:   # the claim stands; the brief then shows the bare item (and every rule)
                pre = {'id': it['id'], 'lines': [f'title: {it.get("title")}', '---', it.get('body') or ''],
                       'hints': [], 'full': True}
                self.log('preclaim', workload=wl, instance=inst, ok=False, reason=f'view: {e!r}'[:200])
            self.log('preclaim', workload=wl, instance=inst, ok=True, reason=it['id'])
            return pre
        return None

    def write_brief(self, inst, n, text):
        d = os.path.join(runtime_dir(self.family_dir), 'briefs')
        os.makedirs(d, exist_ok=True)
        safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in inst)
        path = os.path.join(d, f'{safe}-{n}.md')
        with open(path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
        return path

    def send(self, rec, kind, text):
        wl = rec['workload']
        if rec.get('merging'):      # its branch is being rebased and tested (R373): no turn until that ends
            self.log('send_deferred', workload=wl, instance=rec['id'], kind=kind, reason='merge in progress')
            return False
        plan_dir = plan_dir_for(self.family_dir, wl)
        env = self.env_for(wl, rec['id'], plan_dir)
        lim = self.limits()
        n = rec['turn']['n'] + 1
        if self.dry:
            cmd = self.rt.describe_send(rec['handle'], text, rec.get('workdir') or self.workdir_for(wl), env, lim)
            self.log('send', workload=wl, instance=rec['id'], turn=n, kind=kind, cmd=cmd, text=text)
            rec['turn'] = dict(rec['turn'], running=True)   # in-memory only: no double sends within this dry tick
            return True
        self.write_brief(rec['id'], n, text)
        try:
            handle = self.rt.send(rec['handle'], text, rec.get('workdir') or self.workdir_for(wl), env, lim)
        except Exception as e:
            rec['last_error'] = f'send failed: {e}'
            self.log('send_failed', workload=wl, instance=rec['id'], error=str(e))
            return False
        rec['handle'] = dict(handle, instance=rec['id'])
        rec.update({k: handle[k] for k in RESIDENT_KEYS if handle.get(k) is not None})
        rec['turn'] = {'n': n, 'running': True, 'started_t': self.now, 'ended_t': None, 'kind': kind}
        rec.pop('bg', None)   # R7702: a turn of ours runs now
        self.log('send',workload=wl, instance=rec['id'], turn=n, kind=kind, cmd=handle.get('cmd'))
        self.save()
        return True

    def request_stop(self, rec, why):
        if rec['state'] in ('stopping', 'stopped', 'failed'):
            return
        rec['state'] = 'stopping'
        rec['stop_reason'] = why
        self.live.get(rec['workload'], set()).discard(rec['id'])
        self.log('stop_requested', workload=rec['workload'], instance=rec['id'], reason=why)

    # ------------------------------------------------------------ 5. rotation
    def own_handoff(self, rec):
        for h in reversed(handoffs(self.board, rec['workload'], self.items)):
            if h.get('instance') == rec['id'] and h['seq'] > rec.get('start_seq', 0):
                return h
        return None

    def over_threshold(self, rec):
        """-> why this instance is due for rotation ('' if it isn't): its context tokens past rotate_at_tokens
        (R299). The % of the window threshold is gone (R4530): on a 1M window it never came before the tokens."""
        tok = self.pol.get('rotate_at_tokens')
        if tok and (rec.get('context_tokens') or 0) >= tok:
            return f'context {rec["context_tokens"] / 1000:.0f}k tokens >= {tok / 1000:.0f}k'
        return ''

    def cold(self, rec):
        """R241: -> why a wake for this idle instance should go to a fresh successor instead ('' if not). Past the
        conversation cache's 5m life (R429, R1777) a wake rewrites the whole context into the cache ($5/M: 60k is
        ~$0.30), while a new instance starts on the shared cached prefix (~$0.02) and re-reads its task from a
        hand-off for $0.2-0.4. Below cold_wake_tokens the rewrite is cheaper than re-orienting, so it is woken as before."""
        idle_s, tok = self.pol.get('cold_wake_idle_s'), self.pol.get('cold_wake_tokens')
        ended = (rec.get('turn') or {}).get('ended_t')
        ctx = rec.get('context_tokens') or 0
        if not idle_s or not tok or not ended or rec['kind'] != 'long' or ctx < tok or self.now - ended < idle_s:
            return ''
        return (f'cold wake: idle {(self.now - ended) / 60:.0f}m >= {idle_s / 60:.0f}m with context '
                f'{ctx / 1000:.0f}k >= {tok / 1000:.0f}k tokens (prompt cache expired: a fresh instance is cheaper)')

    def deliver(self, rec, lines):
        """Hand `lines` to an idle long-lived instance: a wake turn, or (R241, cold()) a hand-off the daemon writes
        for it (its claims released, `lines` as the open threads) and a successor started from it, so the old
        conversation is never resumed. -> True when delivered either way."""
        wl = rec['workload']
        it = self.regranted(rec)
        if it:      # R3556: it has no worktree and its item may modify now: a successor with one goes on
            return self.hand_on(rec, [self.GRANTED_LINE.format(id=it['id'])] + list(lines),
                                f'{it["id"]} was authorized to modify and this instance has no worktree',
                                'its item was authorized after it started without a worktree, so it was not woken')
        why = self.cold(rec)
        if not why or rec.get('merging'):   # merging: send() defers it; the worktree is not to be handed on now
            return self.send(rec, 'wake', briefs.wake_text(self.cmds, self.board_root, wl, lines, self.held(rec)))
        return self.hand_on(rec, lines, why, 'the instance was idle and its context large, so it was not woken')

    GRANTED_LINE = ('the user authorized {id} (`modify: yes`): you have a worktree, your predecessor had none and '
                    'changed nothing; make the change {id} asks for or proposed')

    def authorizations(self):
        """R3556: the user authorized (Board.grant: an answer to its question sent with Allow changes, R7096) an item whose instance was
        started without a worktree and still holds it. That instance cannot be given one, so it is not left to
        go on: the daemon writes its hand-off (hand_on: the claim released) and a successor with a worktree
        continues; a turn in flight ends with the old instance. An item parked on `ab wait --on user` is not
        held by an instance: the answer re-opens it (orphan_replies) and the fresh instance that takes it gets a
        worktree by the ordinary start path; an answer for a still idle asker goes through deliver()."""
        for rec in list(self.reg.active()):
            if rec['kind'] != 'long' or rec['state'] != 'active' or rec.get('merging'):
                continue
            it = self.regranted(rec)
            if not it or it['state'] != 'claimed' or it.get('instance') != rec['id']:
                continue
            if not rec['turn'].get('running') and self.slots() <= 0:
                continue        # next tick
            self.hand_on(rec, [self.GRANTED_LINE.format(id=it['id'])],
                         f'{it["id"]} was authorized to modify and this instance has no worktree',
                         'its item was authorized after it started without a worktree')

    def hand_on(self, rec, lines, why, note):
        """The daemon writes the hand-off for an idle instance (its claims released, `lines` as the open
        threads; `note` says why it was not woken) and starts a successor from it, in the same worktree.
        Used for a cold wake (R241) and for moving work off an account over its plan limit (R1686)."""
        wl = rec['workload']
        if self.dry:
            self.log('rotate', workload=wl, instance=rec['id'], reason=why, text=lines)
            rec['turn'] = dict(rec['turn'], running=True)   # in-memory only, as send(): one action per dry tick
            return True
        held = [i['id'] for i in held_claims(self.board, rec['id'], self.items)]
        doing = (f'(written by the daemon: {note}) it held {", ".join(held)}' if held else
                 f'(written by the daemon: {note})')
        nxt = ('continue the released item(s): `ab show <id>` (its notes and thread carry the state), then handle '
               'the open threads' if held else 'handle the open threads: the wake your predecessor would have got')
        ho = write_handoff(self.board, wl, rec['id'], doing, nxt, threads=lines, notes=why,
                           plan_dir=_posix(plan_dir_for(self.family_dir, wl)))
        self.refresh_board()
        rec['state'] = 'rotating'
        self.log('rotate', workload=wl, instance=rec['id'], reason=f'{why}; hand-off {ho["id"]}')
        self.successor(rec, ho)
        self.save()
        return True

    def rotations(self):
        for rec in self.reg.active():
            if rec['kind'] != 'long' or rec['state'] not in ('active', 'rotating') or rec['turn'].get('running'):
                continue
            wl = rec['workload']
            ho = self.own_handoff(rec)
            if rec['state'] == 'active':
                if ho:
                    rec['state'] = 'rotating'
                    self.log('rotate', workload=wl, instance=rec['id'], reason=f'it posted hand-off {ho["id"]}')
                elif self.over_threshold(rec):
                    why = self.over_threshold(rec)
                    if self.slots() <= 0:
                        continue
                    if self.over_budget() and not self.approved(f'rotate:{wl}:{rec["id"]}'):
                        self.hold(f'rotate:{wl}:{rec["id"]}', f'spend_over_budget: ${self.spent_today():.2f} spent '
                                  'today; rotation turn not sent', f'rotate `{wl}` ({why})', wl)
                        continue
                    rec['state'] = 'rotating'
                    rec['rotate_attempts'] = 1
                    self.log('rotate', workload=wl, instance=rec['id'], reason=why)
                    self.send(rec, 'rotate', briefs.rotate_text(self.cmds, self.board_root, wl,
                                                                _posix(plan_dir_for(self.family_dir, wl)), why))
                    continue
                else:
                    continue
            # rotating, predecessor's turn has ended
            if self.slots() <= 0:
                continue
            if not ho and rec['rotate_attempts'] < self.pol['rotate_attempts']:
                if self.over_budget():
                    self.hold(f'rotate:{wl}:{rec["id"]}', 'spend_over_budget: rotation retry not sent',
                              f'rotate `{wl}`', wl)
                    continue
                rec['rotate_attempts'] += 1
                self.send(rec, 'rotate', briefs.rotate_text(self.cmds, self.board_root, wl,
                                                            _posix(plan_dir_for(self.family_dir, wl)),
                                                            self.over_threshold(rec) or 'its context is large'))
                continue
            self.successor(rec, ho)

    def successor(self, rec, ho):
        wl = rec['workload']
        key = f'rotate:{wl}:{rec["id"]}'
        user_ok = self.approved(key)
        why = []
        if not self.pol['autostart_handoff']:
            why.append('autostart_handoff is off')
        if 'rotate' in self.pol['require_approval']:
            why.append('rotate: listed in require_approval')
        if self.over_budget():
            why.append(f'spend_over_budget: ${self.spent_today():.2f} spent today')
        if why and not user_ok:
            self.hold(key, '; '.join(why), f'start the successor of `{wl}` {rec["id"]}'
                      + (f' (hand-off {ho["id"]})' if ho else ' (no hand-off: from the plan alone)'), wl)
            return
        if user_ok:
            self.consume(key)
        w = self.wls.get(wl) or {'kind': 'long', 'executor': 'ai', 'max': 1, 'desired': 1}
        new = self.start_instance(wl, w, reason='rotate', predecessor=rec['id'])
        if new is None:
            return
        rec['successor'] = new['id']
        self.finish(rec, 'stopped', f'rotated to {new["id"]}' + ('' if ho else ' (no hand-off)'))
        self.live.get(wl, set()).discard(rec['id'])

    # ------------------------------------------------------------ 5b. cancelled while worked on (R3292)
    def cancelled_claims(self):
        """R3292: an item an instance was working on (claimed by it, not waiting) was cancelled by someone else
        (the user's Cancel in the console, another session). Its turn is stopped now instead of running on to a
        refused `ab done`, and its branch is held out of the merge queue (`cancelled.hold`, merge_candidate):
        half-done commits must not land on base. finish() -> drop_worktree keeps the worktree when anything is
        on it and asks the user (ask_cancelled_branch). An instance that still holds another live claim is left
        running: stopping it would drop that work too; only logged. Cancels from before this code first ran
        (`cancel_watch_t`) are not acted on: an upgrade must not stop instances over long-past cancels."""
        since = self.reg.data.setdefault('cancel_watch_t', self.now)
        for rec in self.reg.active():
            seen = set((rec.get('cancelled') or {}).get('items') or [])
            hit = [i for i in self.items.values()
                   if i['state'] == 'cancelled' and i.get('instance') == rec['id'] and i['id'] not in seen
                   and i.get('cancel_by') != rec['id'] and not i.get('waiting')
                   and (i.get('closed_t') or 0) >= max(rec.get('started_t') or 0, since)]
            if not hit:
                continue
            ids = sorted(i['id'] for i in hit)
            c = rec.setdefault('cancelled', {'items': [], 't': self.now, 'hold': False})
            c['items'] = sorted(seen | set(ids))
            self.changed = True
            others = [i['id'] for i in self.items.values()
                      if i['state'] == 'claimed' and i.get('instance') == rec['id'] and not i.get('waiting')]
            if others:
                self.log('cancel_seen', workload=rec['workload'], instance=rec['id'], items=ids,
                         reason=f'still holds {", ".join(sorted(others))}: left running, branch not held')
                continue
            c['hold'] = bool(rec.get('worktree')) and not rec.get('worktree_to')
            running = (rec.get('turn') or {}).get('running')
            why = f'{", ".join(ids)} cancelled by {hit[0].get("cancel_by") or "?"}: ' + \
                  ('turn stopped' if running else 'ended')
            if self.dry:
                self.log('cancel_stop', workload=rec['workload'], instance=rec['id'], items=ids, reason=why)
                continue
            self.live.get(rec['workload'], set()).discard(rec['id'])
            self.finish(rec, 'stopped', why)     # rt.stop() ends a turn in flight: no more spend on it
            if running:
                rec['turn'] = dict(rec['turn'], running=False, ended_t=self.now)
            self.log('cancel_stop', workload=rec['workload'], instance=rec['id'], items=ids, reason=why)

    CANCEL_OPTIONS = [{'key': 'discard', 'label': '丢弃这个分支',
                       'desc': '删掉 worktree 和分支（包括未提交的改动），什么都不合并'},
                      {'key': 'merge', 'label': '仍然合并',
                       'desc': '把分支上已提交的部分交给合并队列（跑测试后合进主分支）；'
                               '有未提交的改动时要先在 worktree 里提交，否则不会合并'}]

    def ask_cancelled_branch(self, rec, msg):
        """R3292: the cancelled task's worktree was kept (commits or uncommitted changes on it): tell the user
        where it is and ask discard / merge anyway (cancelled_branches acts on the answer)."""
        c, wt = rec['cancelled'], rec['worktree']
        if c.get('ask'):
            return
        items = ', '.join(c.get('items') or [])
        ev = self.board.post(
            'request', 'user', 'daemon', f'已取消任务 {items} 的分支保留在 {wt["path"]}，未合并'[:200],
            f'你取消了 {items}，当时 {rec.get("name") or rec["id"]} 正在做它：daemon 已停掉它的 turn，'
            f'它的分支 {wt["branch"]} 不会自动合并进 {wt["base"]}。\n现状：{msg}\n'
            f'worktree：{wt["path"]}\n选“丢弃”删掉 worktree 和分支；选“仍然合并”把已提交的部分交给合并队列。'
            '不回答也没关系：分支一直保留、不合并。',
            refs=list(c.get('items') or []), options=self.CANCEL_OPTIONS, recommend='discard',
            type='cancelled_branch')
        c['ask'] = ev['id']

    def cancelled_branches(self):
        """R3292: act on the user's answer to ask_cancelled_branch: discard -> remove the worktree and branch;
        merge -> lift the hold, the merge queue takes the branch like any ended instance's."""
        for rec in self.reg.instances.values():
            c = rec.get('cancelled') or {}
            q = self.items.get(c.get('ask') or '')
            if not c.get('hold') or not q or q['state'] not in ('done', 'cancelled') or c.get('choice_seen'):
                continue
            key = picked_option(q) if q['state'] == 'done' else None
            if self.dry:
                self.log('cancelled_branch', instance=rec['id'], choice=key, reason='dry run')
                continue
            if key == 'discard':
                removed, msg = worktrees.discard(rec['worktree'], run=self.git)
                rec['worktree_released'] = removed
                c['hold'] = not removed
            elif key == 'merge':
                c['hold'] = False
                msg = 'hold lifted: the merge queue takes the branch'
            else:    # question cancelled or answered with free text: the branch stays kept and unmerged
                msg = 'no option picked: branch kept, not merged'
            c.update(choice=key, choice_seen=q['id'])
            self.changed = True
            self.log('cancelled_branch', workload=rec['workload'], instance=rec['id'], choice=key, reason=msg)

    # ------------------------------------------------------------ 6. stopping
    def stopping(self):
        for rec in self.reg.active():
            if rec['state'] != 'stopping' or rec['turn'].get('running'):
                continue
            self.stop_paused(rec, rec.get('stop_reason') or 'paused')

    def stop_paused(self, rec, why):
        """R7214 (user answer R7181): a paused / stopped instance gets no hand-off turn (the `stop_handoff` policy
        and the `daemon-pause` message are gone): the cards it still holds go back to the queue (a fresh instance
        starts them over), then it ends as stopped. A card it put on `ab wait` stays waiting: the board settles it."""
        back = []
        if not self.dry:
            for i in list(self.items.values()):
                if i['state'] == 'claimed' and i.get('instance') == rec['id'] and not i.get('waiting'):
                    try:
                        self.board.release(i['id'], rec['id'])
                        back.append(i['id'])
                    except Exception:
                        pass
        if back:
            self.log('released', workload=rec['workload'], instance=rec['id'], items=back,
                     reason=f'stopped holding {", ".join(back)}: back in the queue')
            self.refresh_board()
        self.finish(rec, 'stopped', why)

    # ------------------------------------------------------------ 6b. a Quote goes to the warm session (R4353)
    def hot_quotes(self):
        """R4353 (policy quote_resume_hot; the user picked it in R4337): a ready card from the user that quotes
        (refs) a card a warm instance just closed (warm(): same bar as cold()) is claimed for that instance and sent
        to its session as its next turn. The session still holds the earlier round (so no Thread so far) and its
        cache is alive (read at 1/10 the input price, instead of a fresh brief + thread written at 1.25x). Not when
        the card needs another instance (quote_misfit: modify vs. worktree, model, effort, a merge running): then a
        fresh instance takes it as before and a `quote_fresh` line says why. A warm instance that keeps other ready
        work from starting (the workload's Max or max_total reached) is stopped; that work starts next tick."""
        if self.dry or not self.pol.get('quote_resume_hot'):
            return
        warm = {r['id']: r for r in self.reg.active() if r.get('warm') and self.warm(r)}
        if not warm:
            return
        from .. import gittrack
        from ..board import BoardError
        from ..itemview import item_lines
        for wl in sorted({r['workload'] for r in warm.values()}):
            for it in sorted(self.ready(wl), key=lambda i: i['seq']):
                if it.get('from') not in HUMAN:
                    continue
                hit = [self.items[r] for r in it.get('refs') or []
                       if (self.items.get(r) or {}).get('state') == 'done'
                       and (warm.get(self.items[r].get('done_instance')) or {}).get('workload') == wl]
                if not hit:
                    continue
                d = hit[0]
                rec = warm[d['done_instance']]
                why = self.quote_misfit(rec, it)
                if why:
                    if it['id'] not in (rec.get('quote_skipped') or []):
                        rec.setdefault('quote_skipped', []).append(it['id'])
                        self.log('quote_fresh', workload=wl, instance=rec['id'], item=it['id'],
                                 reason=f'{it["id"]} quotes {d["id"]}, which this warm instance just finished, '
                                        f'but {why}: a fresh instance takes it')
                    continue
                if self.slots() <= 0 or self.over_budget():
                    continue      # no turn could start for it either way now: next tick
                self.fresh_worktree(rec)
                env = self.env_for(wl, rec['id'], plan_dir_for(self.family_dir, wl))
                try:
                    self.board.claim(it['id'], wl, rec['id'], extra=gittrack.at_claim(dict(os.environ, **env)))
                except BoardError:
                    continue
                self.refresh_board()
                cur = self.items.get(it['id']) or it
                pd = plan_dir_for(self.family_dir, wl)
                kh = self.knowledge_worktree(pd, it['id'], wl, rec['id'])
                if kh:      # R11131-1: the new card writes knowledge on its own branch (env_for of send names it)
                    rec['kcard'] = it['id']
                more = [r for r in it.get('refs') or [] if r != d['id']]
                lines = [f'the user quoted {d["id"]} (the card you just finished) in a new card {it["id"]}, already '
                         f'claimed for you: do not run inbox, claim or show for it. This conversation is its thread '
                         f'so far. Work on it as on {d["id"]} (same rules, same worktree), then `ab done` / `ab wait` '
                         f'it and end your turn.'
                         + (f' It also refs {", ".join(more)}: `ab show <id>` for those.' if more else '')
                         + (f' Its knowledge goes in {kh}/knowledge/ (its own knowledge worktree), not the one of '
                            f'{d["id"]}.' if kh else ''),
                         'the new card:\n' + '\n'.join(item_lines(cur))]
                idle, ctx = self.now - rec['turn']['ended_t'], (rec.get('context_tokens') or 0) / 1000
                if not self.send(rec, 'quote', briefs.wake_text(self.cmds, self.board_root, wl, lines, [it['id']])):
                    try:
                        self.board.release(it['id'], rec['id'])
                    except Exception:
                        pass
                    self.refresh_board()
                    continue
                rec.pop('warm', None)
                warm.pop(rec['id'], None)
                rec.setdefault('quoted', []).append(it['id'])
                if not may_modify(cur):
                    rec['unauthorized'] = it['id']    # regranted() now watches the card it works on
                self.hot_taken.add(wl)
                self.changed = True
                self.log('quote_resume', workload=wl, instance=rec['id'], item=it['id'],
                         reason=f'{it["id"]} quotes {d["id"]}: its session goes on (idle {idle:.0f}s < '
                                f'{self.pol["cold_wake_idle_s"]}s, context {ctx:.0f}k < '
                                f'{self.pol["cold_wake_tokens"] / 1000:.0f}k), no new instance')
        cap = self.pol['max_total']
        for rec in list(warm.values()):
            wl = rec['workload']
            left = self.ready(wl)
            per = (self.wls.get(wl) or {}).get('max') or 1
            if left and (len(self.live.get(wl, ())) >= per or (cap is not None and self.total_live() >= cap)):
                self.live.get(wl, set()).discard(rec['id'])
                self.finish(rec, 'stopped', f'warm window cut short: {len(left)} ready item(s) need its place '
                                            f'(Max {per}' + (f', max_total {cap}' if cap is not None else '') + ')')
                self.changed = True

    def quote_misfit(self, rec, it):
        """R4353: -> why the warm instance `rec` may not go on with the Quote card `it` ('' if it may): an
        unauthorized card needs an instance without a worktree and an authorized one an instance that may modify
        (R3556: AB_MODIFY and the worktree are fixed at start); a model or effort picked for the card that the
        instance does not run (R883/R4221); its branch in the merge queue right now (send() would defer it)."""
        if (not may_modify(it)) != bool(rec.get('unauthorized')):
            return ('the card may modify and this instance has no worktree' if rec.get('unauthorized') else
                    'the card is not authorized to modify and this instance may')
        mdl, eff = self.item_model(it['id']), self.item_effort(it['id'])
        if mdl and mdl != rec.get('model'):
            return f'the card asks for model {mdl}, this instance runs {rec.get("model") or "the default"}'
        if eff and eff != rec.get('effort'):
            return f'the card asks for effort {eff}, this instance runs {rec.get("effort") or "the default"}'
        if rec.get('merging'):
            return 'its branch is being merged right now'
        # R4375 (the user picked it in R4394): its session holds the rules and the moment skills as they were; one
        # changed since -> a fresh instance gets the new ones. A wake for an answer (cards it holds) is not checked.
        if rec.get('rules_print') and self.rules_print(rec['workload'], rec.get('rules_args')) != rec['rules_print']:
            return 'its rules changed since it started'
        old = actionrules.changed_given(rec['id'], self.family_dir)
        if old:
            return f'the moment skill(s) it was given changed since: {", ".join(old)}'
        return ''

    def rules_print(self, wl, args):
        """R4375: -> a fingerprint of the rules (start skills before ITEM_ORDER) an instance started with `args`
        (rec['rules_args']) would get now: the start skills, the brief code (after a restart), the user's and the
        family's policy all go into it. None when they cannot be put together (quote_misfit: counts as changed)."""
        if not args:
            return None
        try:
            rules = briefs.start_parts(self.pol, self.cmds, args['setup'], self.family_dir, wl, self.board_root,
                                       args['plan_dir'], args['has_ho'], preclaim=args['preclaim'],
                                       worktree=args['worktree'], modify=args['modify'],
                                       hooks=getattr(self.rt, 'action_rule_hooks', False),
                                       parallel=getattr(self.rt, 'parallel_calls', False))[0]
        except Exception:
            return None
        return hashlib.sha1(rules.encode('utf-8')).hexdigest()[:16]

    def fresh_worktree(self, rec):
        """R4353: before a warm instance goes on with a Quote: when its branch has nothing unlanded (HEAD is on base:
        the merge queue landed it, or nothing was committed), fast-forward it to base so the new card starts from
        the current code. Same branch name, so the merge queue keeps tracking it. Unlanded commits stay as they are
        (the merge queue rebases the branch later, as for any instance)."""
        wt = rec.get('worktree') or {}
        if not wt.get('base') or rec.get('worktree_released') or not os.path.isdir(wt.get('path') or ''):
            return
        rc, _ = self.git(['-C', wt['path'], 'merge-base', '--is-ancestor', 'HEAD', wt['base']])
        if rc != 0:
            return
        rc, out = self.git(['-C', wt['path'], 'merge', '--ff-only', '--quiet', wt['base']])
        self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=rc == 0,
                 reason=(f'fast-forwarded to {wt["base"]} for a Quote' if rc == 0 else
                         f'not fast-forwarded to {wt["base"]}: {out}')[:200])

    # ------------------------------------------------------------ 7. wakes
    def reserved(self):
        """R3596: open items a hand-off released for the successor this daemon starts (handoff.reserved_items):
        not for a preclaim or a scale start. Cached per fold of the board."""
        c = getattr(self, '_reserved', None)
        if c is None or c[0] is not self.items:
            c = (self.items, reserved_items(self.items, self.reg.instances, self.now))
            self._reserved = c
        return c[1]

    def ready(self, wl):
        resv = self.reserved()
        return [i for i in self.items.values() if i['kind'] in CLAIMABLE and i['to'] == wl and i['state'] == 'open'
                and i['id'] not in resv and not i.get('assignee')   # R9163: a member's card: their runner
                and deps_done(i, self.items)]

    def asker(self, q, ours):
        """R561: the live instance(s) to hand the user's answer to question `q`: the one that posted it, else the
        one holding a claim on an item the question names (refs, parent, ids in its title/body: R1134, questions
        are often posted without --parent). Empty -> nobody live has the context: a closed question's answer is
        left to orphan_replies (R1134), which posts it as a request instead of waking a busy unrelated instance."""
        if q.get('poster') in ours:
            return {q['poster']}
        # R4031: the cards board.question_owner gives (links, the chain back through an earlier question it refs:
        # R3714, and ids in its text only when it links none: R5644), the same answer the console's option pick and
        # orphan_replies use
        related = set(question_owner(self.items, q, mentions=True, scan=False))
        return {i['instance'] for i in self.items.values()
                if i['id'] in related and i['state'] == 'claimed' and i.get('instance') in ours}

    def parked(self, rec):
        """R1682: it holds a claim and has a question to the user it posted still unanswered (`ab post --to user`
        and keep the item claimed): its task is not over, so it does not take a second one -- the user's answer
        would otherwise wait for that other task's turn to end. (`ab wait --on user` moves the claim to the
        workload, item instance None, so that instance holds nothing and already ends: one task per instance.)"""
        return self.holds_claims(rec) and any(
            q.get('poster') == rec['id'] and q.get('to') in HUMAN and q['state'] in ('open', 'claimed')
            for q in self.items.values())

    def lost_handovers(self):
        """R5644: an answer wakes() handed to an instance ('instance:<id>' on the question) that ended without acting
        on it -- no own board event after the hand-over (the daemon's release + hand-off note when an account hits
        its usage limit do not count), and its workload never read the question -- is taken back: the hand-over is
        cleared and the registry's orphan_replies mark dropped, so orphan_replies routes the answer again (released
        to the card waiting on it). Before, delivered_to kept pointing at the gone instance: orphan_replies skipped
        it as delivered and user_waits waited for a read that never came (game-family R239 -> bfa16f63, R237 stuck from
        13:15 to 13:47). Only hand-overs within the board's event window (older ones: compacted, nothing to tell)."""
        if self.dry or not self.events:
            return
        alive = {r['id'] for r in self.reg.active()} | {i for s in self.live.values() for i in s}
        oldest = min(e['t'] for e in self.events)
        handled = self.reg.data.setdefault('orphan_replies', {})
        acts, n = None, 0
        for q in list(self.items.values()):
            d = q.get('delivered_to') or {}
            to = d.get('to') or ''
            if not to.startswith('instance:') or q['state'] not in ('done', 'cancelled') or (d.get('t') or 0) < oldest:
                continue
            iid, wl = to.split(':', 1)[1], q.get('from')
            if iid in alive or not wl or answer_taken(self.items, q, wl):
                continue
            if acts is None:   # instance -> time of its last own board event
                acts = {}
                for e in self.events:
                    if e.get('instance') and e['op'] != 'release' \
                            and not (e['op'] == 'post' and e.get('type') == 'handoff'):
                        acts[e['instance']] = max(acts.get(e['instance'], 0), e['t'])
            if acts.get(iid, 0) >= d.get('t', 0):
                continue   # it did something after taking the answer: it had it
            if self.board.hand_over(q['id'], None, to):
                handled.pop(q['id'], None)
                n += 1
                self.log('handover_lost', id=q['id'], instance=iid,
                         reason='its instance ended without acting on the answer; routed again')
        if n:
            self.refresh_board()   # orphan_replies, later this tick, must see the hand-over gone

    def wakes(self):
        """A reply / user note for an idle instance that holds the card it is about (R561, R532). R5216: there is
        no wake for new ready work any more (wake.work, and the four wake.* switches, are gone): a ready item is
        taken by a fresh instance reconcile's backlog scale starts (one task per instance), or by a running instance
        whose inbox hook shows it."""
        by_wl = {}
        for rec in self.reg.active():
            if rec['state'] == 'active' and rec['kind'] == 'long' and not rec.get('warm'):   # R4353: Quotes only
                by_wl.setdefault(rec['workload'], []).append(rec)
        for wl, recs in sorted(by_wl.items()):
            wrec = self.reg.wl(wl)
            ours = {r['id'] for r in recs}
            lines, holders, replied = [], set(), set()
            qline = {}   # R3056: line index -> the question whose answer it hands over
            for e in self.events:
                if e['seq'] <= wrec['seq']:
                    continue
                it = self.items.get(e.get('id'))
                if not it:
                    continue
                if e['op'] in ('done', 'cancel') and it.get('from') == wl \
                        and (it.get('wait') or it.get('to') in HUMAN) \
                        and e.get('instance') not in ours \
                        and it['id'] not in (self.reg.data.get('orphan_replies') or {}) \
                        and not (it.get('to') in HUMAN and answer_taken(self.items, it, wl)) \
                        and wl not in (it.get('readers') or []):
                    # R646: not one orphan_replies already handed on / marked read
                    # R561: a question to the user wakes its asker whether or not it was posted with --wait
                    takers = self.asker(it, ours)
                    if not takers:
                        continue   # R1134: its asker stopped -> orphan_replies posts it, no random idle instance
                    got = delivered_to(it)
                    if got and got not in {f'instance:{t}' for t in takers}:
                        continue   # R3056: the answer is already handed to someone else (an item resumed on it)
                    verb = 'done' if e['op'] == 'done' else 'cancelled'
                    ans = (event_text(e) if e["op"] == "done" else None) or e.get("reason") or ""
                    hint = _reply_hint(it, ans, e['op'] == 'done', self.items)[1]
                    hint = ' -- ' + hint if hint else ''
                    qline[len(lines)] = it['id']
                    lines.append(f'reply: {it["id"]} ({it["title"]}) {verb}: {ans}'.rstrip(': ') + hint)
                    holders |= takers
                    replied.add(it['id'])
                elif e['op'] == 'note' and it.get('from') == wl \
                        and it.get('to') in HUMAN and e.get('by') in HUMAN and it['state'] in ('open', 'claimed'):
                    # R561: the user answered a question to the user with a note instead of closing it
                    txt = " ".join((e.get("text") or "").split())
                    hint = (' -- reads like a question/pushback, not a decision: answer it, do not treat the '
                            'line as settled') if _looks_like_question(txt) else ''
                    lines.append(f'user note {e["seq"]} on your question {it["id"]} ({it["title"]}): '
                                 f'{txt[:300]}' + hint)
                    holders |= self.asker(it, ours)
                elif e['op'] == 'note' and it.get('by') == wl \
                        and any(n.get('seq') == e['seq'] for n in late_user_notes(it)):
                    # R532: the user added a note to an item an instance of ours already claimed
                    lines.append(f'user note {e["seq"]} on {it["id"]} you hold ({it["title"]}): '
                                 f'{" ".join((e.get("text") or "").split())[:300]} -- handle it; ab done/wait '
                                 f'need "note {e["seq"]}: <what you did>" in explain')
                    if it.get('instance'):
                        holders.add(it['instance'])
            if not lines:
                continue
            idle = [r for r in recs if not r['turn'].get('running') and not r.get('merging')]
            if not idle or self.slots() <= 0:
                continue   # delivered when one is idle / a turn slot frees up (its hooks may show it sooner)
            key = f'wake:{wl}'
            if self.over_budget() and not self.approved(key):
                self.hold(key, f'spend_over_budget: ${self.spent_today():.2f} spent today; {len(lines)} wake(s) '
                          'waiting', f'wake `{wl}`: ' + '; '.join(lines)[:200], wl)
                continue
            if self.approved(key):
                self.consume(key)
            mine = [r for r in idle if r['id'] in holders]
            if holders & ours and not mine:
                continue   # the holder is in a turn: it gets the note when that ends (its inbox hook may show it sooner)
            free = [r for r in idle if not self.parked(r)]
            rec = self.idlest(mine or free or idle)
            # R3056: hand each reply's answer to `rec` on the question itself before sending it; a line whose
            # answer another taker got first (a resumed item, a forward item) is dropped
            lost = set()
            for k, qid in qline.items():
                if not self.board.hand_over(qid, f'instance:{rec["id"]}', 'wake'):
                    lost.add(k)
                    replied.discard(qid)
            if lost:
                lines = [ln for k, ln in enumerate(lines) if k not in lost]
                if not lines:
                    continue
            if not self.deliver(rec, lines):
                for qid in replied:   # not delivered: let the next tick (or orphan_replies) hand it over again
                    self.board.hand_over(qid, None, f'instance:{rec["id"]}')
                continue
            wrec['seq'] = self.board_seq()
            # R1134: delivered to its asker -> orphan_replies must not post it again once that one stops
            handled = self.reg.data.setdefault('orphan_replies', {})
            for qid in replied:
                handled.setdefault(qid, f'woke {rec["id"]}')

    # ------------------------------------------------------------ 7b. answers nobody is left to take (R646)
    def orphan_replies(self):
        """R646: with one task per instance the instance that asked the user usually stopped long before the answer
        came; wakes() reaches live instances only, so the answer was never acted on and the user's task sat in
        Working (ui.views.awaiting_followup). For a question to the user, answered (done / cancelled) since this
        mechanism first ran, not read by its asking workload, and no live instance of that workload can take it (none
        is its poster or holds an item it names: asker(); other live instances do not count, R1134):
        R3865 (the user, R3855 A): the answer goes back to the asker's own card, never to a daemon forward item:
          - a claimed card of the workload whose wait names the question (`user` + named, after:/child:<q>,
            children with q its child) -> released to open with the answer (once nothing else holds it);
          - a card of the workload it names that is open / claimed without a wait -> the answer noted on it;
          - restart questions, and plain acknowledgements of finished work -> marked read;
          - a done card of the workload it names (parent, refs, then others) -> reopened with the answer
            (Board.reopen; an answer sent with Allow changes also authorizes it, as actions.answer would have);
          - no card of the workload at all (a plan-wide question, or one naming nothing / only others' cards)
            -> a task card of its own, from the user, poster `daemon`.
        Each question is handled once (registry `orphan_replies`)."""
        if self.dry:
            return
        handled = self.reg.data.setdefault('orphan_replies', {})
        since = self.reg.data.setdefault('orphan_since', self.now)
        # R1134: per workload, its live long instances; a question is skipped only while one of them can take the
        # answer (its poster, or the holder of an item it names: asker()), not whenever the workload has any
        live = {}
        for r in self.reg.active():
            if r['kind'] == 'long' and r['state'] == 'active' and not r.get('warm'):   # R4353: wakes() skips it too
                live.setdefault(r['workload'], set()).add(r['id'])
        humans = set(self.view.get('human') or ()) | set(HUMAN)
        ended = {}   # item id -> time of its last done / cancel
        for e in self.events:
            if e['op'] in ('done', 'cancel') and e.get('id'):
                ended[e['id']] = max(ended.get(e['id'], 0), e['t'])
        for q in sorted(self.items.values(), key=lambda i: i['seq']):
            wl = q.get('from')
            if (q['kind'] not in CLAIMABLE or q.get('to') not in humans or q['state'] not in ('done', 'cancelled')
                    or q['id'] in handled or not wl or wl in humans or wl == 'daemon' or wl not in self.wls
                    or answer_taken(self.items, q, wl) or self.asker(q, live.get(wl, set()))):
                continue
            answered = ended.get(q['id'], q.get('closed_t') or q['t'])    # compacted: no events left (R1024)
            if answered < since or self.acted_on(q, wl, answered, ended):
                continue
            if delivered_to(q):
                # R3056: another route already handed this answer on (an item resumed on it by settle(), an item
                # queued after it, a woken instance): a forward item would make a second instance take it
                handled[q['id']] = 'delivered ' + delivered_to(q)
                self.log('orphan_reply', workload=wl, id=q['id'], reason=f'already handed to {delivered_to(q)}')
                continue
            plan_q = q.get('type') in PLAN_QUESTION_TYPES   # R108: its body ids are examples, not what it asks about
            # R4031: whose question it is comes from board.question_owner (shared with the console's _askers and
            # hand_after_items): a plan question only by its links; else also ids in its text, the chain back
            # through an earlier question it refs (R3714), and the cards whose wait is on it ('wait')
            own = question_owner(self.items, q, humans, mentions=not plan_q)
            keep = ('parent', 'ref', 'after') if plan_q else ('parent', 'ref', 'after', 'mention', 'chain')
            related = [self.items[r] for r in sorted(i for i, why in own.items() if set(why) & set(keep))
                       if r in self.items]
            pending = [r for r in related if r['state'] == 'open' or (r['state'] == 'claimed' and (
                not r.get('waiting') or any(str(p).split(' ', 1)[0].split(':', 1)[0] == 'user'   # R886: user:<id>
                                            for p in (r['waiting'].get('pending') or []))))]
            restart = q.get('type') in (console.TYPE, 'restart-daemon')
            ans_text = (q.get('result') or '').strip() if q['state'] == 'done' else ''
            verb = 'answered' if q['state'] == 'done' else 'cancelled'
            ans = (q.get('result') or q.get('reason') or '').strip()
            kind, hint = _reply_hint(q, ans, q['state'] == 'done', self.items)
            note = (f'The user {verb} {q["id"]} ({q["title"]}), the question this item waited on, with:\n\n'
                    f'{ans or "(none)"}\n\nContinue this item from that answer (do not ask it again); '
                    f'`ab read {q["id"]}` and name {q["id"]} in your explain.'
                    + (f' Note (R2904/R2994): {hint}.' if hint else ''))
            if not plan_q and not restart:
                # R3865 (the user, R3855 A): the answer always goes back to the card that asked; no forward item.
                # 1) a claimed card of this workload whose wait names the question: `user` (and the card is named),
                # after:/child:<q>, or children with q its child (R3840: R3773 waited after:R3775 and the forward
                # item R3780 took the answer). Released with the answer once nothing but the answer holds it;
                # while something else is still pending (an open child, a restart) it stays parked and this
                # question is looked at again next tick (not recorded as handled).
                names = {r['id'] for r in related}
                waiting = sorted((self.items[i] for i, why in own.items()
                                  if 'wait' in why and i in self.items and self.items[i].get('to') == wl),
                                 key=lambda r: r['seq'])
                if waiting:
                    ready = [r for r in waiting
                             if all(_user_pending(p) for p in (r['waiting'].get('pending') or []))]
                    if not ready:
                        continue
                    # R4799 (R4770 D): a `user` wait is released once every question the card asked this round is
                    # answered, not on the first answer: one instance then takes all the answers (one change, one
                    # merge), like an after:<q1>,<q2> gate. Not recorded as handled: looked at again next tick.
                    if round_unanswered(self.items, ready[0], humans):
                        continue
                    also = [x for x in round_questions(self.items, ready[0], humans, mentions=True)
                            if x['id'] != q['id'] and x['state'] in ('done', 'cancelled')
                            and not answer_taken(self.items, x, wl) and x['id'] not in handled]
                    try:   # R3056: the first one holds the answer (checked under the board lock)
                        self.board.release_user_wait(ready[0]['id'], answers=[q['id']] + [x['id'] for x in also])
                    except Conflict as e:
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                        continue
                    for k, r in enumerate(ready):
                        if k:   # another card the question names: it resumes too, but the hand-over is ready[0]'s
                            try:
                                self.board.release_user_wait(r['id'])
                            except Conflict:
                                continue
                        self.board.note(r['id'], note, by='daemon', instance='daemon')
                    for x in also:   # R4799: the round's other answers ride on the same release
                        xa = (x.get('result') or x.get('reason') or '').strip()
                        self.board.note(ready[0]['id'], f'The user {"answered" if x["state"] == "done" else "cancelled"} '
                                        f'{x["id"]} ({x["title"]}) with:\n\n{xa or "(none)"}\n\n'
                                        f'Act on it with the rest; `ab read {x["id"]}`.', by='daemon', instance='daemon')
                        handled[x['id']] = 'resumed ' + ready[0]['id']
                    handled[q['id']] = 'resumed ' + ' '.join(r['id'] for r in ready)
                    self.log('orphan_reply', workload=wl, id=q['id'],
                             reason='released ' + ', '.join(r['id'] for r in ready) + ' back to open with the answer')
                    continue
                # 2) a card of this workload it names that is still to be done (open, or claimed without a wait,
                # its holder gone: the lease returns it): the answer is noted on it and handed to it
                live = [r for r in related if r.get('to') == wl and (
                    r['state'] == 'open' or (r['state'] == 'claimed' and not r.get('waiting')))]
                if live:
                    if not self.board.hand_over(q['id'], live[0]['id'], 'orphan'):
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason='already handed on')
                        continue
                    self.board.note(live[0]['id'], note, by='daemon', instance='daemon')
                    handled[q['id']] = 'noted ' + live[0]['id']
                    self.log('orphan_reply', workload=wl, id=q['id'], reason=f'answer noted on {live[0]["id"]}')
                    continue
            # R726: a finished item does not make the answer moot when the user picked one of the question's
            # options (the asker often closes its item and asks about the next step: R713 asked A/B/C after R710
            # was done) or replied with a counter-question: both still need a reply/work, so they are handed on
            # like any other; only a plain acknowledgement of a question about finished work is marked read
            needs_reply = bool(ans_text) and (bool(q.get('options')) or _looks_like_question(ans_text))
            if restart or (related and not pending and not needs_reply):
                self.board.read(q['id'], wl)
                handled[q['id']] = 'read'
                why = 'a restart the daemon acts on' if restart else \
                    'what it asked about is ' + ', '.join(f'{r["id"]} {r["state"]}' for r in related)
                self.log('orphan_reply', workload=wl, id=q['id'], reason=f'marked read: {why}')
                continue
            if not plan_q:
                # 3) R3865: the asker closed its card as done before the answer came: reopen that card (the one the
                # question hangs on: its parent, then its refs, then other ids it names) with the answer, so the
                # thread stays on the card the user reads instead of moving to a daemon card
                order = [q.get('parent')] + list(q.get('refs') or []) + [r['id'] for r in related]
                done = [self.items[i] for i in dict.fromkeys(x for x in order if x)
                        if i in self.items and self.items[i]['state'] == 'done' and self.items[i].get('to') == wl
                        and self.items[i]['id'] in names and self.items[i]['kind'] in CLAIMABLE]
                if done:
                    card = done[0]
                    try:
                        self.board.reopen(card['id'], answers=[q['id']])
                    except Conflict as e:
                        handled[q['id']] = 'delivered'
                        self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                        continue
                    self.board.note(card['id'], note.replace('the question this item waited on',
                                                             'a question asked after this item was closed'),
                                    by='daemon', instance='daemon')
                    # R7096 A: an answer sent with Allow changes authorizes the card it was asked for; actions.answer
                    # cannot grant a card that was done at the time, so the daemon applies it once the card is live
                    # (R7652: Board.grant passes a Discuss only card by)
                    if q['state'] == 'done' and q.get('allow') and card.get('modify') is False:
                        self.board.grant(card['id'], 'daemon', via=q['id'])
                    handled[q['id']] = 'reopened ' + card['id']
                    self.log('orphan_reply', workload=wl, id=q['id'], reason=f'reopened {card["id"]} with the answer')
                    continue
            # 4) R108 / R3865: the question hangs on no card of this workload (a plan-wide question, or one naming
            # nothing): the answer becomes a task card of its own (from the user, poster `daemon`), so the user
            # sees the worker's reply in its result
            body = (f'The user {verb} {q["id"]} ({q["title"]}) with:\n\n{ans or "(none)"}\n\nRead {q["id"]} '
                    f'(`ab show {q["id"]}`) for what was asked. ' + (
                        'It was a question reconcile asked about the whole plan. ' if plan_q else '') +
                    'Act on the answer (or, if it is a question/pushback, answer it: explain and say what you '
                    f'changed). Then `ab read {q["id"]}` and name {q["id"]} in your explain; this card is the '
                    'user\'s, so write the answer itself in explain.' + (f'\n\nNote (R2904/R2994): {hint}.' if hint else ''))
            # R7652: an answer to a Discuss only card's question goes on as Discuss only (and so authorizes nothing)
            discuss = is_discuss(q) or self.discuss_of(related)
            try:
                ev = self.board.post(
                    'request', wl, HUMAN[0], f'你对 {q["id"]} 的回复：{ans or "(空)"}'[:200], body,
                    refs=[q['id']], instance='daemon', hands_over=q['id'], discuss=discuss,
                    # R3556/R7096 A: an answer with Allow changes authorizes; else as the cards it names
                    # (R8894: none named or none says: False, as R7096 A has it: no tick, no authorization)
                    modify=True if (q['state'] == 'done' and q.get('allow'))
                    else self.modify_of(related) is True)
            except Conflict as e:   # R3056: another route handed the answer on since this tick's fold
                handled[q['id']] = 'delivered'
                self.log('orphan_reply', workload=wl, id=q['id'], reason=str(e))
                continue
            handled[q['id']] = ev['id']
            self.log('orphan_reply', workload=wl, id=q['id'], reason=f'posted card {ev["id"]} to {wl}')

    def holder_busy(self, ids):
        """R11199: does an instance of ours hold one of cards `ids` and is it in a turn right now? Then a met
        proc: gate waits a tick, so the card is not put back to open under a worker still on it (R8286)."""
        for iid in ids:
            it = (self.items.get(iid) or self.board.fold().get(iid)) or {}
            rec = self.reg.instances.get((it.get('waiting') or {}).get('instance') or it.get('instance') or '')
            if rec and rec.get('state') not in TERMINAL and (rec.get('turn') or {}).get('running'):
                return True
        return False

    def kept_procs(self):
        """R1688: a process registered with `ab proc add --keep` (a guard, a monitor) that is gone becomes one
        card: a request to its `on_exit` (a workload, or the user; default the workload that registered it)
        with its label, command, how long it ran and the last lines of its `log`; then its entry is forgotten,
        so it is reported once. The daemon is not its parent: it only sees that the pid is gone (or reused),
        never an exit code. An unreadable process table falls back to a per-pid check (ProcTable.alive).
        R1709: `on_exit` 'restart' runs its `cmd` again (detached, in its recorded `cwd`, output appended to its
        `log`) and registers the new pid under the same workload/instance with the same fields -- one action-log
        line, no card -- at most RESTART_MAX times per RESTART_WINDOW; past that, or when it cannot start, the
        card goes to the registering workload saying so.
        R11199 (R11172): a card waiting on `proc:<pid>` (set by `ab proc add --keep` for the card its instance
        holds, or by `ab wait --on proc:<pid>`) is the same wait as any other: the gate is met here, the card goes
        back to open with the run time and log tail as a note, and no separate card is posted (R630: the old
        card nobody could close). Only a process no card waits on keeps the old card above."""
        if self.dry:
            return
        from ..procs import (RESTART, RESTART_MAX, RESTART_WINDOW, ProcTable, add_proc, log_tail, read_all_procs,
                             remove_proc, spawn_detached)
        alldocs = read_all_procs(self.family_dir)
        docs = [(d, e) for d in alldocs for e in d['procs'] if e.get('keep')]
        gates = self.board.proc_gates()
        if not docs and not gates:
            return
        table = ProcTable.read()
        extra = getattr(self.rt, 'extra_processes', None)
        if extra is not None:
            try:
                table.merge(extra())
            except Exception:
                pass
        humans = set(self.view.get('human') or ()) | set(HUMAN)
        registered = {e.get('pid') for d in alldocs for e in d['procs']}
        for pid in sorted(set(gates) - registered):   # a gate on a pid nobody registered: met once the pid is gone
            if table.alive(pid, None, None) is False and not self.holder_busy(gates[pid]):
                met = self.board.resolve_proc(pid, f'进程 pid {pid} 已结束（{iso(self.now)} 发现；它没有用 '
                                                   f'`ab proc add` 登记，没有运行时长和日志）。')
                self.log('proc_gate_met', pid=pid, id=','.join(met), reason=f'pid {pid} gone (not registered)')
        for d, e in docs:
            if table.alive(e.get('pid'), e.get('ctime'), e.get('exe')) is not False:
                continue
            wl, inst = d['workload'], d['instance']
            label = e.get('label') or e.get('exe') or f'pid {e["pid"]}'
            started = e.get('ctime') or e.get('t')
            ran = _span(self.now - started) if started else 'unknown'
            waiters = gates.get(e['pid']) or []
            if waiters:
                if self.holder_busy(waiters):   # R8286: not back to open under an instance still in its turn
                    continue
                tail = log_tail(e.get('log'))
                met = self.board.resolve_proc(e['pid'], (
                    f'长进程 `{label}`（pid {e["pid"]}）已结束：跑了 {ran}（自 {iso(started) if started else "?"}），'
                    f'{iso(self.now)} 发现；守护进程不是它的父进程，不知道退出码。'
                    + (f'\n命令：`{e["cmd"]}`' if e.get('cmd') else '')
                    + (f'\n{e["log"]} 最后几行：\n```\n{tail}\n```' if tail else
                       f'\n日志 {e["log"]} 为空或读不了。' if e.get('log') else '')))
                remove_proc(self.family_dir, wl, inst, e['pid'])
                self.log('kept_proc_gone', workload=wl, instance=inst, pid=e['pid'], id=','.join(met),
                         reason=f'{label}: proc:{e["pid"]} met, {", ".join(met)} back to open')
                continue
            # no card waits on it (any more: its card was closed first): the card to its workload, as before
            note = ''
            if e.get('on_exit') == RESTART:
                recent = [t for t in e.get('restarts') or () if self.now - t < RESTART_WINDOW]
                why = None
                if not e.get('cmd'):
                    why = 'no command was recorded'
                elif len(recent) >= RESTART_MAX:
                    why = f'it was already restarted {len(recent)} times in the last {_span(RESTART_WINDOW)}'
                else:
                    try:
                        pid = spawn_detached(e['cmd'], e.get('cwd'), e.get('log'))
                    except (OSError, ValueError) as x:
                        why = f'running `{e["cmd"]}` failed: {x}'
                    else:
                        remove_proc(self.family_dir, wl, inst, e['pid'])
                        add_proc(self.family_dir, wl, inst, pid, e.get('label'), e['cmd'], now=self.now, keep=True,
                                 on_exit=RESTART, log=e.get('log'), cwd=e.get('cwd'), restarts=recent + [self.now])
                        self.log('kept_proc_restart', workload=wl, instance=inst, pid=pid,
                                 reason=f'{label}: pid {e["pid"]} gone, restarted as {pid} '
                                        f'({len(recent) + 1}/{RESTART_MAX} this hour)')
                        continue
                note = (f'\n\nIt was registered with `--on-exit restart`, but the daemon did not restart it: {why}.'
                        ' Fix the cause, then start it yourself and register it again.')
            to = wl if e.get('on_exit') == RESTART else (e.get('on_exit') or wl)
            started = e.get('ctime') or e.get('t')
            ran = _span(self.now - started) if started else 'unknown'
            tail = log_tail(e.get('log'))
            log = (f'\n\nLast lines of {e["log"]}:\n```\n{tail}\n```' if tail
                   else f'\n\nIts log {e["log"]} is empty or unreadable.' if e.get('log') else
                   '\n\nNo log was registered (`ab proc add --keep --log <file>` next time).')
            todo = ('Decide whether it should run again; if so, start it and register it again with '
                    '`ab proc add --keep`.' if to in humans else
                    'Find out why it stopped (its log, the command), start it again if it is still needed and '
                    're-register it with `ab proc add --keep` (the same --on-exit / --log); if it needs the user '
                    '(e.g. it stopped on purpose), ask them.')
            ev = self.board.post(
                'request', to, 'daemon', f'long-running process stopped: {label}'[:200],
                f'The long-running process `{label}` (pid {e["pid"]}, registered by {wl}/{inst} with '
                f'`ab proc add --keep`) is no longer running. It ran {ran} (since {iso(started) if started else "?"}); '
                f'noticed {iso(self.now)}. The daemon is not its parent, so the exit code is unknown.'
                + (f'\n\nCommand: `{e["cmd"]}`' if e.get('cmd') else '') + note + log + f'\n\n{todo}',
                modify=True)    # R8894: find why it stopped and fix it, as before (no value = allowed)
            remove_proc(self.family_dir, wl, inst, e['pid'])
            self.log('kept_proc_gone', workload=wl, instance=inst, pid=e['pid'], id=ev['id'],
                     reason=f'{label}: posted {ev["id"]} to {to}')

    def last_activity(self, inst):
        """R329: newest sign of life of one of its instances, like ui.views.last_activity: its board events, its
        alive/ touch (any `ab` call), its turn start / end, the runtime's newest turn output."""
        from ..board import _safe
        if not hasattr(self, '_acts'):
            acts = {}
            for e in self.events:
                i = e.get('instance')
                if i:
                    acts[i] = max(acts.get(i, 0), e.get('t') or 0)
            try:
                for name, t in self.board.alive().items():
                    acts[('alive', name)] = t
            except OSError:
                pass
            self._acts = acts
        rec = self.reg.instances.get(inst) or {}
        turn = rec.get('turn') or {}
        ts = [self._acts.get(inst), self._acts.get(('alive', _safe(inst))), turn.get('started_t'), turn.get('ended_t')]
        if rec.get('handle'):
            try:
                ts.append(self.rt.last_output_t(rec['handle']))
            except Exception:
                pass
        ts = [t for t in ts if t]
        return max(ts) if ts else None

    def eta_holds(self):
        """R7217: a claimed item whose instance is held by a plan usage limit is not graded (no time counts);
        registry eta_held[item] = {claim_t, t} keeps the last held moment, and eta.start_t counts from there once it
        runs again (daemon and console). R11095-6: this is all the daemon does about slow / stuck items; there is no
        check card or "stop it?" question any more, stuck is only red in the console with Attach / Stop."""
        if self.dry:
            return
        from ..eta import held
        holds = self.reg.data.setdefault('eta_held', {})
        claimed = {i['id']: i for i in self.items.values() if i['state'] == 'claimed'}
        for iid in [k for k, h in holds.items() if (claimed.get(k) or {}).get('claim_t') != (h or {}).get('claim_t')]:
            holds.pop(iid)
        for it in claimed.values():
            rec = self.reg.instances.get(it.get('instance'))
            if rec is not None and held(rec, self.reg.data, self.now):
                holds[it['id']] = {'claim_t': it.get('claim_t'), 't': self.now}

    def acted_on(self, q, wl, answered, ended):
        """The asking workload already acted on the answer: posted an item naming the question after it, or
        finished one whose result names it (same test as ui.views.awaiting_followup); or R2132: posted, before the
        answer, an item that runs `after` the question (still live): that item takes the answer once the question
        closes, so a forward item would make two instances answer it (R2108 re-asked as R2116, R2115 as R2121).
        I4962: never while a card of the workload still waits on this very answer ('user:<q> (answered, not acted
        on)' in its pending): a sibling child's result that only names the question (game-family R58 "R60 is for the
        parent") made it look handled and the parent R46 hung for good.
        R5289/R8252: the test itself is board_text.answer_taken, shared with the console and the board's gates;
        `wl` is q's asker."""
        return answer_taken(self.items, q, wl, answered=answered, ended=ended)


    # ------------------------------------------------------------ 8. console restarts
    def consoles(self):
        from ..board import picked_option
        done = self.reg.data.setdefault('console_restarts', {})
        humans = set(self.view.get('human') or ()) | {'user'}
        for it in sorted(self.items.values(), key=lambda i: i['seq']):
            if it.get('type') != console.TYPE or it['kind'] not in CLAIMABLE or it['id'] in done:
                continue
            if it['state'] == 'cancelled':
                done[it['id']] = self.now
                continue
            if it['state'] != 'done':
                continue
            if self.dry:
                self.log('console_restart', id=it['id'], reason='would act on the answer (dry run)')
                continue
            key = picked_option(dict(it, options=it.get('options') or console.OPTIONS))
            if key == 'approve':
                ok, msg = self.console_restart(console.home_of(self.family_dir, console.find_record(self.family_dir)))
            else:
                ok, msg = True, f'not restarted: the answer was {(it.get("result") or "").strip()[:80]!r}'
            done[it['id']] = self.now
            self.log('console_restart', id=it['id'], ok=ok, reason=msg)
            asker = it.get('from')
            if asker and asker not in humans and asker != 'daemon':
                self.board.post('notice', asker, 'daemon', f'{it["id"]}: {msg}'[:200], msg, refs=[it['id']])
        if self.dry:
            return
        if self.pol.get('auto_restart'):
            return self.auto_console()
        (self.reg.data.get('restart_hold') or {}).pop('console', None)
        raw = read_policy_raw(self.family_dir)   # read here: the loader keeps known keys only
        if not (raw.get('propose_console_restart', True) if isinstance(raw, dict) else True):
            return
        rec = console.find_record(self.family_dir)
        if not rec or not console.is_running(rec) or not self.console_code_newer(rec):
            return
        if not console.restarts_here(self.family_dir, rec, getattr(self, 'daemon_alive', None)):
            return   # R60: a sibling family's daemon asks about (and restarts) this shared console
        if any(i.get('type') == console.TYPE and i['state'] in ('open', 'claimed') for i in self.items.values()):
            return
        mark = [rec['pid'], rec.get('started_t')]
        if self.reg.data.get('console_proposed_for') == mark:
            return   # asked once for this console process; a reject is not re-asked until it restarts
        self.reg.data['console_proposed_for'] = mark
        ev = self.board.post('request', 'user', 'daemon', 'Restart the console? Its code changed after it started',
                             f'The console web server (pid {rec["pid"]}, {rec.get("url") or ""}) still runs the Python '
                             'code it loaded at start; brickyard Python files changed since, so those changes are '
                             'not live in it. Approve and the daemon stops it and starts it again with the same '
                             'arguments at its next tick (a few seconds; reload the page after). Nothing else is '
                             'affected: no instance, task or board data.',
                             type=console.TYPE, options=console.OPTIONS, recommend='approve')
        self.log('console_restart_proposed', id=ev['id'], reason=f'console pid {rec["pid"]} older than its code')


    def auto_console(self):
        """policy auto_restart (R397): restart a stale console without asking, once merges settled; a notice says
        why. Each console process and change is tried once (a failed restart is not retried every tick)."""
        from . import autorestart
        holds = self.reg.data.setdefault('restart_hold', {})   # R610: why a stale console waits, for the console
        holds.pop('console', None)
        rec = console.find_record(self.family_dir)
        if not rec or not console.is_running(rec):
            return
        changed = self.console_changed(rec)
        if not changed:
            return
        if not console.restarts_here(self.family_dir, rec, getattr(self, 'daemon_alive', None)):
            return   # R60: the console's home family's daemon (or the first running sibling's) restarts it
        mark = [rec['pid'], rec.get('started_t'), changed[0][1]]
        if self.reg.data.get('console_auto_for') == mark:
            return
        busy = autorestart.blocking_turns(self.rt, self.reg.active())
        h = autorestart.hold(self.pol, self.now, changed, busy, newest=getattr(self, 'newest_change', None))
        if h:
            holds['console'] = h                     # not yet: merges still landing or turns running
            return
        self.reg.data['console_auto_for'] = mark
        title, body = autorestart.describe('console', rec, changed)
        ok, msg = self.console_restart(console.home_of(self.family_dir, rec))
        self.log('console_restart', id='auto', ok=ok, reason=msg)
        if ok:
            self.board.post('notice', 'user', 'daemon', title, f'{body}\n\n{msg}')
        else:
            self.board.post('notice', 'user', 'daemon', f'automatic console restart failed: {msg}'[:200],
                            f'{body}\n\nIt failed: {msg}. Not retried until the code changes again; restart it '
                            'yourself (python -m brickyard.ui ...) or set "auto_restart": false to be asked.')

    # ------------------------------------------------------------ 9. repeated permission denials (R315, R423)
    def denials(self):
        """R423: only turns that end after this version first ran are read (older turns are skipped once); a
        denial the current grants would now allow (from an instance started before the policy last changed) is
        not counted. R6087 (user answer R6065): a kind that reaches 2 is written into the family's own skill
        skills/jit/denied/RULE.md (deniedskill), not asked about; the hook gives it before the next such call."""
        from . import deniedskill
        fn = getattr(self.rt, 'turn_audit', None)
        if fn is None or self.dry:
            return
        data = self.reg.data
        scan = data.setdefault('denial_scan', {})     # instance -> last ended turn already read
        kinds = data.setdefault('denials', {})        # denial_key -> {n, examples, workloads, asked, answered}
        if data.get('denials_v') != DENIALS_V:
            data['denials_v'], data['denial_since'] = DENIALS_V, self.now
            for key in [key for key, k in kinds.items() if not (k.get('asked') or k.get('written'))]:
                del kinds[key]                        # counted before: the grants given since may cover them
            for rec in self.reg.instances.values():
                t = rec.get('turn') or {}
                scan[rec['id']] = int(t.get('n') or 0) - (1 if t.get('running') else 0)
            self.changed = True         # no action-log line: denial_since in the registry records it
        rules, dirs, granted = self.grants()
        for rec in list(self.reg.instances.values()):
            t = rec.get('turn') or {}
            last = int(t.get('n') or 0) - (1 if t.get('running') else 0)
            first = int(scan.get(rec['id'], 0)) + 1
            if last < first:
                continue
            old_grants = (rec.get('started_t') or 0) < granted
            for n in range(first, last + 1):
                try:
                    a = fn(rec.get('handle') or {'instance': rec['id']}, n)
                except Exception as e:
                    self.log('denials_error', instance=rec['id'], turn=n, error=repr(e)[:200])
                    a = None
                for d in (a or {}).get('denied') or []:
                    if old_grants and allowed_by(d['tool'], d['text'], rules, dirs):
                        self.log('denials_covered', instance=rec['id'], turn=n, key=d['key'])
                        continue
                    key = (deniedskill.CHAIN_KEY if d['tool'] in ('Bash', 'PowerShell')
                           and deniedskill.chained(d['text']) else d['key'])
                    k = kinds.setdefault(key, {'n': 0, 'examples': [], 'workloads': []})
                    k['n'] += 1
                    ex = f'{rec.get("name") or rec["id"]} turn {n}: {d["tool"]} {d["text"]}'[:300]
                    if len(k['examples']) < 5:
                        k['examples'].append(ex)
                    rs = k.setdefault('reasons', [])
                    if d.get('reason') and d['reason'] not in rs and len(rs) < 3:
                        rs.append(d['reason'])
                    if rec['workload'] not in k['workloads']:
                        k['workloads'].append(rec['workload'])
            scan[rec['id']] = last
            self.changed = True
        self.denied_skill(kinds, rules)

    def denied_skill(self, kinds, rules):
        """R6087: every kind seen 2+ times and not written yet -> one trigger line + paragraph in the family's
        skills/jit/denied/RULE.md (an existing pattern is not written twice), one plan-repo commit per tick.
        A kind put to the user before R6087 (`asked`): an open question is cancelled and the kind written; one
        answered rewrite is written; one answered allow (or cancelled) is left as it is."""
        from . import deniedskill
        todo = []
        for key, k in sorted(kinds.items()):
            if k.get('written') or k['n'] < 2:
                continue
            if k.get('asked'):
                it = self.items.get(k['asked']) or {}
                if it.get('state') in ('open', 'claimed'):
                    try:
                        self.board.cancel(k['asked'], 'daemon', reason='R6087：权限拒绝不再问用户，daemon 把换法写进 '
                                                                       'skills/jit/denied/RULE.md')
                    except Exception as e:
                        self.log('denials_error', id=k['asked'], error=repr(e)[:200])
                elif k.get('answered') != 'rewrite':
                    k['written'] = 'answered ' + str(k.get('answered') or it.get('state') or 'gone')
                    self.changed = True
                    continue
            pat = deniedskill.pattern_of(key)
            if pat is None:                 # an Edit/Write refusal: no command to match; counted in the audit only
                k['written'] = 'no command'
                self.changed = True
                continue
            if deniedskill.granted_forms(key, rules):
                # R8247 (R8214 = A): the program has a grant (the brief's own `abx.py ab …`): what was refused is
                # a form, which the brief already gives; a line would fire on every granted call of it too
                k['written'] = 'granted form'
                self.changed = True
                continue
            todo.append((key, k, pat))
        if not todo:
            return
        try:
            added = deniedskill.add(self.family_dir, [(pat, deniedskill.text_of(key, k))
                                                      for key, k, pat in todo])
        except Exception as e:
            self.log('denials_error', error=repr(e)[:200], keys=[key for key, _, _ in todo])
            return
        sha, err = (None, None)
        if added:
            sha, err = deniedskill.commit(self.family_dir, 'denied skill: ' + '; '.join(key for key, _, _ in todo
                                                                                          )[:150])
        for key, k, pat in todo:
            k['written'] = (sha or 'uncommitted') if pat in added else 'already there'
        self.changed = True
        self.log('denials_written', keys=[key for key, _, _ in todo], added=len(added), commit=sha, error=err)

    def grants(self):
        """-> (allow rules, extra dirs, when the policy file last changed): the runtime's own allow rules (R8247:
        the brief's `abx.py` form, which the policy does not list) and the policy's runtime options."""
        o = (self.pol.get('runtime') or {}).get('options') or {}
        own = [r for r in (getattr(self.rt, 'allowed', None) or ()) if isinstance(r, str)]
        from .policy import global_policy_path
        t, p = 0, global_policy_path()   # R4805: the one policy file holds the grants
        try:
            t = os.path.getmtime(p) if p else 0
        except OSError:
            pass
        rules = own + [r for r in (o.get('extra_allowed_tools') or ()) if r not in own]
        return rules, list(o.get('add_dirs') or ()), t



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
