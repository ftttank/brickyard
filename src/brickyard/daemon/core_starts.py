"""Daemon tick steps (R11632): 3/4. proposals and starting instances -- approval, start/pause/point, accounts,
model and effort, worktree and authorization of a start, preclaim, brief, send. A mixin of core.Tick sharing
its state; helpers and constants from core_lib, never from core."""
import os
import time

from ..board import AUTO, is_discuss, join_modify, may_modify
from ..board_base import host_member
from ..control.common import iso
from ..control.reconcile import decide
from ..handoff import PRED_ENV, handoffs, successor_pending
from .. import board_repair, hostrun, knowledge as kn, members
from ..membertext import posted_by
from ..accounts import CLI_DEFAULT_MODEL
from ..prompttext import texts
from . import briefs, goodversion, mergequeue, worktrees
from .policy import CLASS_OF_KIND, read_policy_raw
from .registry import TERMINAL, plan_limit_current, runtime_dir
from .core_lib import (ACTUATED_KINDS, DEFAULT_ACCOUNT, MAX_AUTO_BACK, MODEL_BLOCK_S, RESIDENT_KEYS, _posix,
                       plan_dir_for)

TEXT = texts(__file__)

# R18795: a launch error that says the program (or a file it needs) is not there: the same start fails the same way
# until someone fixes it, so the workload's starts pause on the first one (StartSteps.pause_starts)
MISSING_EXE = ('[WinError 2]', '[WinError 3]', '[Errno 2]', 'CLI not found', 'executable not found')


def missing_exe(e):
    """R18795: True when launch error `e` is a missing executable (FileNotFoundError, or its text wrapped by a
    resident supervisor's 'could not start the agent: [WinError 2] …', or the runtime's own 'not found' /
    '找不到 … 可执行文件')."""
    s = str(e)
    return isinstance(e, FileNotFoundError) or any(m in s for m in MISSING_EXE) or ('找不到' in s and '可执行文件' in s)


class StartSteps:
    # ------------------------------------------------------------ helpers (starts)
    def env_for(self, wl, inst, plan_dir, wt=None, predecessor=None):
        env = {'AB_BOARD': self.board.root, 'AB_WORKLOAD': wl, 'AB_INSTANCE': inst,
               'AB_FAMILY_DIR': self.family_dir, 'AB_RUNTIME_DIR': runtime_dir(self.family_dir), 'AB_DAEMON': '1'}
        if plan_dir:
            env['AB_PLAN_DIR'] = plan_dir
        repos = (self.pol.get('repos') or {}).get(wl)
        repos = [repos] if isinstance(repos, str) else list(repos or [])
        wt = wt or (self.reg.instances.get(inst) or {}).get('worktree')
        # in-turn checkpoint: the adapter says it once past this many tokens (R14733: a member instance too)
        if self.pol.get('rotate_at_tokens'):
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
        elif (self.reg.instances.get(inst) or {}).get('model_cli'):   # R14570: no --model (own_picks)
            env['AB_MODEL'] = CLI_DEFAULT_MODEL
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
        if self.member_exec:   # R14555: a member instance's `ab` and hooks go to the host (core_executor.remote_file)
            env['AB_REMOTE'] = self.remote_file(inst, wt, kh, pred)
        rec = self.reg.instances.get(inst)
        host = rec.get('host_run') if rec else self.start_side if self.start_side is not Ellipsis else None
        if host:        # R16744: it works a member's card: that member's rights on the board, no owner token
            env[hostrun.ENV] = hostrun.path(self.family_dir, inst) if self.dry else \
                hostrun.issue(self.family_dir, inst, host, wl)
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
        self.unrecord_runs(rec, back)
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
        self.unrecord_runs(rec, back)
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

    def run_model(self, rec):
        """R14213: the model instance `rec` runs on: the one its CLI reported (`model_seen`, from the turn's
        telemetry), else the one it was started with (its card's), else the default its runtime falls back to
        (the runtime's own, else the settings drawer's, as the adapter's build_args); None = the CLI's own."""
        if rec.get('model_seen') or rec.get('model'):
            return rec.get('model_seen') or rec.get('model')
        if rec.get('model_cli'):     # R14570: started without --model (its default was refused)
            return None
        if getattr(self.rt, 'model', None):
            return self.rt.model
        if getattr(self.rt, 'api', None):
            return None
        from .. import accounts
        return accounts.model()

    def record_runs(self, rec, also=()):
        """R14213 (R14126-2): write on every card instance `rec` works (holds, waits on or handed in; plus the ids
        in `also`, e.g. the card it was just started for) the model and effort it runs on (Board.ran), so the
        console card and `ab show` name them; a card worked by several instances lists each."""
        if self.dry:
            return
        mdl, eff = self.run_model(rec), rec.get('effort')
        if not (mdl or eff):
            return
        ids = list(also)
        for it in self.items.values():
            if it['id'] not in ids and rec['id'] in (it.get('instance'), it.get('done_instance'),
                                                     (it.get('waiting') or {}).get('instance')):
                row = next((r for r in it.get('runs') or [] if r.get('instance') == rec['id']), None)
                if not (row and row.get('model') == mdl and row.get('effort') == eff):
                    ids.append(it['id'])
        for iid in ids:
            try:
                self.board.ran(iid, rec['id'], mdl, eff)
            except Exception as e:   # a record only: never stops the start or the turn's handling
                self.log('ran_unrecorded', instance=rec['id'], item=iid, reason=str(e)[:200])

    def unrecord_runs(self, rec, ids):
        """R14213: the cards `ids` given back because their instance's model / effort was refused before it did
        anything: its row comes off them (it did not work them)."""
        if self.dry:
            return
        for iid in ids:
            try:
                self.board.ran(iid, rec['id'], None, None)
            except Exception as e:
                self.log('ran_unrecorded', instance=rec['id'], item=iid, reason=str(e)[:200])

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
        if pred and pred.get('worktree') and not pred.get('worktree_released') and not pred.get('releasing'):
            pred['worktree_to'] = inst
            return pred['worktree']
        return self.new_worktree(wl, inst, plan=self.start_plan(wl))

    def start_plan(self, wl):
        """R16244 (policy plan_branches): -> the plan card id (card_plan) of the item a fresh instance with a
        worktree will be given -- the oldest ready one that may modify, which preclaim then takes, as
        unauthorized_start reads it -- or None (no plan: base, as before). preclaim takes only cards of that same
        plan (plan_pick), so the branch the worktree starts from is the one the card lands in."""
        if not self.pol.get('plan_branches'):
            return None
        cands = [i for i in sorted(self.ready(wl), key=lambda i: i['seq']) if may_modify(i)]
        return self.card_plan(cands[0]['id']) if cands else None

    def plan_pick(self, wt):
        """R16244: the `plan` preclaim is held to for worktree `wt`: its plan card id, '' (cards in no plan: a
        worktree on base), or Ellipsis (any card: plan_branches off, or no worktree)."""
        if not self.pol.get('plan_branches') or not wt:
            return Ellipsis
        return wt.get('plan') or ''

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
        """R3556: the `modify` of a card the daemon posts to continue `items` (board_base.join_modify)."""
        return join_modify(i.get('modify') for i in items)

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

    def repair_next(self, wl):
        """R16438: -> (item, its failed merge record) when the oldest ready item that may modify (the one preclaim
        takes) is a repair card whose origin still awaits its merge (board_repair); else None. merge_fix, the
        failed branch's own worktree, goes first."""
        cands = [i for i in sorted(self.ready(wl), key=lambda i: i['seq']) if may_modify(i)]
        m = board_repair.to_repair(self.items, cands[0]) if cands else None
        return (cands[0], m) if m else None

    def repair_worktree(self, wl, inst, m):
        """R16438: a worktree for the repair of failed merge record `m`: its own branch, started from the failed
        branch's tip (the last recorded commit when the branch is gone), never from base: it then has the change of
        the card it repairs. RuntimeError when neither is there."""
        from .. import plans
        raw = read_policy_raw(self.family_dir)
        cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, wl)
        if not cfg:
            return None
        tip = next((t for t in (mergequeue._sha(self.git, m['repo'], ref) for ref in
                                [m['branch']] + list(m.get('shas') or [])[-1:]) if t), None)
        if not tip:
            raise RuntimeError(TEXT('repair.gone', branch=m["branch"], repo=m["repo"]))
        root, pid = cfg['base'], plans.plan_id(m.get('base'))
        info = worktrees.create(dict(cfg, repo=m['repo'], base=m.get('base') or root), inst, wl, run=self.git,
                                start=tip)
        return dict(info, plan=pid) if pid else info

    # ------------------------------------------------------------ 3/4. proposals
    def proposals(self, kinds=None):
        """Act on the reconcile proposals (all, or only `kinds`: the owner's executor takes start / scale, R14808)."""
        for p in self.doc['proposals']:
            pid = p['id']
            if kinds is not None and p['kind'] not in kinds:
                continue
            if self.split and p['kind'] in ('start', 'scale'):
                # R14783/R14808: the owner executor starts the owner's cards (core_executor.owner_starts) by these
                # same rules; its holds (waiting for the user's approval) stay
                if pid in self.reg.data['held']:
                    self.held_seen.add(pid)
                continue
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
                self.do_stale(p, by_user)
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
        a start that launched nothing (but goodversion.retry_start: is it the new version's fault?)."""
        if p['kind'] not in ('start', 'scale'):
            return False
        a = self.reg.data['actuated'][p['id']]
        if not a.get('instances'):
            if goodversion.retry_start(self.reg.data):
                return True
            why = 'its start launched nothing'
        elif a.get('stalled_t'):
            why = 'a later refill launched nothing'
        elif any(r.get('proposal') == p['id'] and r['state'] == 'failed' and not r.get('gave_back')
                 for r in self.reg.data['instances'].values()):   # R20016: given back = wanted again (MAX_AUTO_BACK)
            why = 'an instance it started failed (no respawn loop)'
        else:
            a.pop('skipped', None)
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
        if n_new == 0:
            return   # already satisfied (e.g. the registry knows instances reconcile can't see yet)
        paused = self.starts_paused(wl)
        if paused:   # R18795: not marked either, so the same proposal starts once the pause lifts
            self.no_start(wl, paused)
            return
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
            elif self.starts_paused(wl, resume=False):
                break
        if self.starts_paused(wl, resume=False) and not started:
            return   # R18795: the pause holds it back, not `actuated`: its lifting (exe found, Clear) starts it again
        if started or wl not in self.itemless:   # R7216: nothing to claim is not a failed start (no_item)
            self.mark(p['id'], p['kind'], started)

    def starts_paused(self, wl, resume=True):
        """R18795: -> why `wl`'s starts are paused (a launch found no executable, pause_starts), or None. With
        `resume`, a pause lifts once the runtime says a start would find its executable now (its `start_ready()`
        is True: e.g. the owner executor restarted after the desktop app updated its bundled CLI) -- once only:
        a start that then fails the same way again waits for the user (Clear on the failed instance)."""
        sp = (self.reg.data.get('start_paused') or {}).get(wl)
        if not sp:
            return None
        if resume and sp.get('auto', True):
            ready = getattr(self.rt, 'start_ready', None)
            try:
                ok = ready() if callable(ready) else None
            except Exception:
                ok = None
            if ok:
                self.reg.data['start_paused'].pop(wl, None)
                self.reg.data.setdefault('start_resumed', {})[wl] = {'t': self.now, 'err': sp.get('err')}
                self.log('start_resumed', workload=wl, reason=f'the runtime finds its executable again (was: '
                                                              f'{sp.get("err")})'[:300])
                return None
        return f'starts paused: {sp.get("err")}'[:200]

    def pause_starts(self, wl, rec, e):
        """R18795: launch of `rec` failed with `e`. A missing executable fails every start the same way, whatever
        proposal id it comes under (12-22: ten starts of one card in two minutes, #487, #488, ... each new id passing
        `actuated`), so `wl`'s starts pause and the user is told once how to fix it and how starts go on. A
        transient error (a resident that did not report its port in time) is left to `actuated` as before."""
        if not missing_exe(e):
            return
        paused = self.reg.data.setdefault('start_paused', {})
        if wl in paused:   # a successor's start while paused: already told
            return
        again = (self.reg.data.get('start_resumed') or {}).pop(wl, None)
        err = str(e)[:300]
        paused[wl] = {'t': self.now, 'err': err, 'instance': rec['id'], 'name': rec.get('name'), 'auto': not again}
        self.log('start_paused', workload=wl, instance=rec['id'], reason=f'executable missing: {err}'[:300])
        if self.dry:
            return
        name = rec.get('name') or rec['id']
        cmd = f'python -m brickyard.daemon --family-dir "{_posix(self.family_dir)}" clear "{name}"'
        if again:
            title = f'{wl} 开工仍然暂停：自动恢复后又找不到可执行文件'
            head = (f'运行时报告已能找到可执行文件，守护进程恢复了 {wl} 的开工，但 {name} 启动时又报同样的错误：\n\n'
                    f'{err}\n\n这次不再自动恢复，以免反复启动。')
        else:
            title = f'{wl} 开工已暂停：找不到可执行文件'
            head = (f'守护进程给 {name} 开工时，要运行的程序（或它需要的文件）不存在：\n\n{err}\n\n'
                    f'这种错误每次开工都会一样失败，所以 {wl} 的开工先停下（卡已退回队列），不再按新的提案号反复启动。'
                    f'找到可执行文件后会自动恢复。')
        self.board.post('notice', 'user', 'daemon', title[:200],
                        head + '\n\n怎么修：确认这个 workload 用的 agent 程序已安装；它刚自动更新、旧版目录被删的话，'
                        '重启执行端（结束 owner executor 进程，守护进程会再把它拉起来）；'
                        '也可以在运行时设置里指定 agent 程序的完整路径。\n\n'
                        f'修好后怎么恢复：在控制台 Sessions 里对失败的 {name} 点 Clear（就是重试），或者运行：\n\n'
                        f'```\n{cmd}\n```')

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

    def do_stale(self, p, by_user):
        """R13913: a `stale` proposal (the card's holder looks gone). One card per instance: no other instance is
        free to take it over (an idle one still holds its own card), and the holder itself cannot be woken (it is
        the one that looks gone, R13880). So the card goes back to the queue and a fresh instance takes it like any
        ready card (backlog scale), and only once the user approved: a holder that went quiet may come back.
        R20016 (user's answer R20015): not asked when the holder cannot come back, an instance this daemon started
        whose process is confirmed gone (auto_back), at most MAX_AUTO_BACK times per card.
        - the card is open again (its lease ran out) or finished: nothing to do.
        - its holder is still live (a daemon instance whose status went stale, or one ending): approved and the
          instance is the daemon's -> stop it (stop_paused puts its cards back); else held with what to do.
        - its holder is not live: approved or auto_back -> give_back; else held for the user."""
        wl, iid = p['workload'], p['subject']
        it = self.items.get(iid) or {}
        if it.get('state') != 'claimed':
            self.mark(p['id'], 'stale', [])
            return
        holder = it.get('instance')
        if holder in {i for s in self.live.values() for i in s}:
            rec = next((r for r in self.reg.active() if r['id'] == holder), None)
            if by_user and rec:
                self.request_stop(rec, f'the user approved taking over {iid}: its holder looked gone')
                self.mark(p['id'], 'stale', [])
                return
            if rec and rec['state'] == 'rotating':
                return   # being replaced: its hand-off releases the card, or its successor goes on with it
            self.hold(p['id'], f'takeover: holder {holder} is still live (not woken: it is the one that looks gone); '
                               + ('approve to stop it, its cards go back to the queue' if rec else
                                  'not started by the daemon: release the card in that session or end it'),
                      p['summary'], wl)
            return
        rec = self.reg.instances.get(holder)
        if not by_user:
            if not (rec and self.auto_back(rec, it)):
                n = self.times_back(iid)
                self.hold(p['id'], f'takeover: holder {holder} looks gone; approve to put {iid} back in the queue '
                                   f'(a fresh instance takes it)'
                                   + (f'; it already lost {n} instances' if n >= MAX_AUTO_BACK else ''),
                          p['summary'], wl)
                return
            self.approve(p, f'in policy: the process of {holder} is gone, {iid} goes back to the queue')
        if self.dry:
            return
        if self.give_back(iid, by_user):
            self.mark(p['id'], 'stale', [])

    def times_back(self, iid):
        """R20016: -> how many instances card `iid` was given back from (their records' `gave_back`)."""
        return sum(iid in (r.get('gave_back') or ()) for r in self.reg.instances.values())

    def auto_back(self, rec, it):
        """R20016 (R20015=A): may card `it` go back to the queue without the user? Yes when its holder `rec`, an
        instance the daemon started, ended because its process was gone (`proc_gone`, observe) and the runtime says
        now that nothing of it runs (it cannot answer: not confirmed, the user decides). Not a card parked with
        `ab wait` (nobody has to hold it), and at most MAX_AUTO_BACK times per card: one that keeps ending its
        instances waits for the user."""
        if (rec['state'] not in TERMINAL or not rec.get('proc_gone') or it.get('state') != 'claimed'
                or it.get('instance') != rec['id'] or it.get('waiting') or self.times_back(it['id']) >= MAX_AUTO_BACK
                or {'stale', CLASS_OF_KIND['stale']} & set(self.pol['require_approval'])):
            return False
        try:
            if self.rt.alive(rec['handle']):
                return False
            h = getattr(self.rt, 'health', lambda _h: None)(rec['handle'])
        except Exception:
            return False
        return not (h and (h.get('ok') or h.get('process')))

    def give_back(self, iid, by_user=True):
        """R11199 (R11148 fix A), R13913: card `iid`, whose holder looks gone, goes back to open (the user approved
        it, or R20016 auto_back), so the next tick starts a fresh instance that claims it like any ready card. Only
        while its holder is not live (a live daemon instance is stopped instead, do_stale). R20016: a holder of this
        registry gets the card in `gave_back`: the next instance takes its worktree over with what it left there
        (left_work), and the merge queue does not land that half-done branch (merge_candidate). The record and the
        note come first: the owner executor may claim the card the moment it is open. -> True when given back."""
        it = self.board.fold().get(iid) or {}
        holder = it.get('instance')
        if it.get('state') != 'claimed' or holder in {i for s in self.live.values() for i in s} \
                or holder != (self.items.get(iid) or {}).get('instance'):
            return False
        rec = self.reg.instances.get(holder)
        if rec:
            rec['gave_back'] = [i for i in rec.get('gave_back') or () if i != iid] + [iid]
            self.save()
        text = (TEXT('given-back', holder=holder, now=iso(self.now)) if by_user
                else TEXT('given-back.gone', holder=holder, now=iso(self.now)))
        wt = (rec or {}).get('worktree')
        if wt and not rec.get('worktree_released') and not rec.get('worktree_to'):
            text += '\n' + TEXT('given-back.worktree', path=_posix(wt['path']), branch=wt['branch'])
        self.board.note(iid, text, instance=AUTO)
        if not self.board.give_back(iid, holder):     # R14985: memberwork.give_back (the board service's)
            if rec:
                rec['gave_back'] = [i for i in rec['gave_back'] if i != iid]
            return False
        self.log('stale_given_back', id=iid, instance=holder,
                 reason='approved stale: holder not live' if by_user else 'holder process gone')     # not-prompt: the log
        return True

    def left_work(self, wl):
        """R20016: -> (item, ended rec) when the oldest ready item was given back from an instance that ended
        (give_back) and whose worktree is still there: the new instance takes that worktree over, with the commits
        and uncommitted changes in it, as merge_fix does for a failed merge. The newest such instance. Else None."""
        it = min(self.ready(wl), key=lambda i: i['seq'], default=None)
        if not it or not may_modify(it):
            return None
        recs = [r for r in self.reg.instances.values()
                if it['id'] in (r.get('gave_back') or ()) and r['workload'] == wl and r['state'] in TERMINAL
                and not r.get('worktree_released') and not r.get('worktree_to') and not r.get('merging')
                and os.path.isdir((r.get('worktree') or {}).get('path') or '')]
        return (it, max(recs, key=lambda r: r.get('stopped_t') or 0)) if recs else None

    # ------------------------------------------------------------ actuation primitives
    def idlest(self, recs):
        return min(recs, key=lambda r: (r['turn'].get('ended_t') or r.get('started_t') or 0, r['id']))

    def start_instance(self, wl, w, reason, proposal=None, predecessor=None):
        """R11986: any step after the daemon claimed an item for the instance about to start (its knowledge
        worktree, the brief, the registry record, the brief file) that raises gives the claim back, removes the
        worktree taken for it and tells the user once per error (start_crashed). It used to escape the tick and
        leave a claimed item nobody works on until its lease ran out, and a worktree on disk (R11780)."""
        st = {}
        self.start_side = Ellipsis
        try:
            return self._start_instance(wl, w, reason, proposal, predecessor, st)
        except Exception as e:
            if not st.get('pre') or st.get('launched'):
                raise
            self.start_crashed(st, e)
            return None
        finally:
            self.start_side = Ellipsis

    def start_crashed(self, st, e):
        """R11986: undo a start that raised after its preclaim (see start_instance); `st` is what it had got to."""
        import traceback
        wl, inst, name, iid, step = st['wl'], st['inst'], st['name'], st['pre']['id'], st.get('step') or '?'
        err = f'{type(e).__name__}: {e}'[:500]
        tb = traceback.extract_tb(e.__traceback__)
        where = f'{_posix(tb[-1].filename)}:{tb[-1].lineno}' if tb else '?'
        try:
            self.board.release(iid, inst)
            back = True
        except Exception as e2:     # logged; the lease then frees it as before
            back = False
            self.log('release', workload=wl, instance=inst, ok=False, reason=f'{iid}: {e2!r}'[:200])
        self.reg.instances.pop(inst, None)     # registered but never launched: it held nothing
        src, wt = st.get('src'), st.get('wt')
        if src and src.get('worktree_to') == inst:     # a taken-over worktree stays with its owner
            src.pop('worktree_to', None)
        elif wt:
            removed, msg = worktrees.release(wt, run=self.git)
            self.log('worktree', workload=wl, instance=inst, ok=removed, reason=msg)
        self.log('failed', workload=wl, instance=inst, name=name, item=iid, step=step, where=where,
                 reason=f'start failed at {step}: {err}'[:300])
        self.no_start(wl, f'start failed at {step}: {err}'[:200])
        goodversion.note_start(self.reg.data, False, f'start failed at {step} ({where}): {err}')
        self.save()
        seen = self.reg.data.setdefault('start_crash_notified', {}).setdefault(wl, [])
        key = f'{step}|{err}'
        if key in seen or self.dry:
            return
        seen.append(key)
        del seen[:-20]
        self.board.post('notice', 'user', 'daemon', f'{name} 开工失败：{step}出错'[:200],
                        f'守护进程给 {name} 开工时，在“{step}”这一步出错，没有起实例：\n\n{err}\n\n'
                        f'出错的代码位置：{where}\n\n'
                        + (f'已把预先认领的 {iid} 退回队列' if back else f'{iid} 的认领没能退回（等租约到期）')
                        + '，为它新建的工作目录也已删掉。之后再给这个工作负载开工时还会再试；这个错误不改掉，每次都会同样失败，'
                          '但同一个错误只通知这一次。错误信息里提到的文件（例如某个技能文件）通常就是要改的地方。')
        self.save()

    def _start_instance(self, wl, w, reason, proposal, predecessor, st):
        plan_dir = plan_dir_for(self.family_dir, wl)
        workdir = self.workdir_for(wl)
        pred = self.reg.instances.get(predecessor) if predecessor else None
        setup = self.rt.setup_steps(wl, plan_dir, workdir)
        # every instance is a peer with the same brief (R345)
        last = [h for h in handoffs(self.board, wl, self.items) if h.get('state') != 'cancelled'
                # R16744: one left on a member's card run here is only its own successor's: the card itself goes back
                # to the queue for an instance with that member's rights
                and (self.member_exec or h.get('instance') == predecessor
                     or not posted_by(self.items.get(h['id']) or {}))]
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
        # R16744: one start is for the owner's cards or for one member's, decided by the oldest ready card: from here
        # ready() holds only that side's, and the instance gets that side's rights (env_for)
        lead = min(self.ready(wl), key=lambda i: i['seq'], default=None) if not has_ho and pred is None else None
        self.start_side = (pred or {}).get('host_run') if pred else host_member(lead)
        if will_pre and pred is None and not self.ready(wl):
            self.no_item(wl)
            return None
        fix = self.merge_fix(wl) if will_pre and pred is None and self.pol.get('merge_queue') else None
        # R20016: the oldest ready card came back from a dead instance: its worktree, with what that one left there
        left = self.left_work(wl) if will_pre and pred is None and not fix and not self.member_exec else None
        took = fix or left
        src = pred or (took[1] if took else None)    # whose worktree it takes over (R769: a failed merge's owner)
        # R3556: an item the user did not authorize (`modify: no`) gets no worktree
        ro = None if took else self.unauthorized_start(wl, pred, will_pre)
        # R14569: on a member's executor a fresh instance's worktree is its card's (ab/<id>): made once it is claimed
        per_card = self.member_exec and src is None
        fork = self.repair_next(wl) if will_pre and src is None and not ro and not per_card else None     # R16438
        if not self.dry and not ro and not per_card:
            try:
                wt = self.repair_worktree(wl, inst, fork[1]) if fork else self.take_worktree(wl, inst, src)
            except RuntimeError as e:   # no worktree, no start: it would edit a shared checkout (R261)
                self.no_worktree(wl, inst, name, reason, e)
                return None
        env = self.env_for(wl, inst, plan_dir, wt, predecessor)
        pre = None
        if will_pre:
            # R3556: an instance takes an item of its own kind only (with a worktree: one that may modify)
            # R16244: a worktree on a plan's branch takes a card of that plan only (plan_pick)
            pre = self.preclaim(wl, inst, env, plan_dir, only=(took or fork)[0]['id'] if took or fork else None,
                                modify=not ro,
                                plan=self.plan_pick(wt))
            if ro and not pre and pred is None:   # the unauthorized item went to someone else: start as any other
                ro = None
                if not per_card:
                    try:
                        wt = self.new_worktree(wl, inst, plan=self.start_plan(wl))
                    except RuntimeError as e:
                        self.no_worktree(wl, inst, name, reason, e)
                        return None
                    env = self.env_for(wl, inst, plan_dir, wt, predecessor)
                pre = self.preclaim(wl, inst, env, plan_dir, plan=self.plan_pick(wt))
            if took and not pre:     # someone else got the item: give the worktree back, take a new one
                took[1].pop('worktree_to', None)
                src = None
                try:
                    wt = self.new_worktree(wl, inst, plan=self.start_plan(wl))
                except RuntimeError as e:
                    self.no_worktree(wl, inst, name, reason, e)
                    return None
                env = self.env_for(wl, inst, plan_dir, wt, predecessor)
                fix = None
                pre = self.preclaim(wl, inst, env, plan_dir, plan=self.plan_pick(wt))
            elif fix:
                worktrees.enable_rerere(wt['repo'], run=self.git)
                self.log('worktree_adopted', workload=wl, instance=inst, owner=src['id'], item=fix[0]['id'],
                         branch=wt.get('branch'))
            elif left and wt:
                self.log('worktree_adopted', workload=wl, instance=inst, owner=src['id'], item=left[0]['id'],
                         branch=wt.get('branch'))
            elif fork and wt and pre:
                worktrees.enable_rerere(wt['repo'], run=self.git)
                self.log('worktree_from_failed', workload=wl, instance=inst, item=fork[0]['id'],
                         branch=wt.get('branch'), failed=fork[1]['branch'])
            if not pre and pred is None:   # R7216: every claim lost its race (or failed): no instance, the worktree goes back
                self.unstart(wl, inst, name, reason, wt, src)
                return None
        pull0 = time.monotonic()    # R10241-4: a member card's `pull_s`: its code and knowledge worktrees, fetches included
        if per_card and pre and not ro and not self.dry:
            try:
                wt = self.card_worktree(wl, pre['id'])
            except RuntimeError as e:     # no worktree, no start (R261): the card goes back to the queue
                try:
                    self.board.release(pre['id'], inst)
                except Exception as e2:   # logged; the lease then frees it
                    self.log('release', workload=wl, instance=inst, ok=False, reason=f'{pre["id"]}: {e2!r}'[:200])
                self.no_worktree(wl, inst, name, reason, e)
                return None
            if wt:
                env = self.env_for(wl, inst, plan_dir, wt, predecessor)
        # R11986: from here on, a step that raises undoes the claim (start_instance -> start_crashed)
        st.update(wl=wl, inst=inst, name=name, pre=pre, wt=wt, src=src, step='建卡片知识工作目录')
        kcard = pre['id'] if pre else (pred or {}).get('kcard')
        kinfo = None
        if kcard and not self.dry:     # R11131-1: the card's own knowledge worktree, before its brief names it
            kh = self.knowledge_worktree(plan_dir, kcard, wl, inst)
            if kh:
                env[kn.CARD_HOME_ENV] = kh
                if self.member_exec:      # R14569: what the remote `ab done` pushes it from (knowledge_delivery)
                    from .knowtrees import MEMBER_BRANCH, member_base
                    kinfo = {'path': kh, 'branch': MEMBER_BRANCH + kcard,
                             'base': member_base(kn.knowledge_repo(plan_dir))}
                    env['AB_REMOTE'] = self.remote_file(inst, wt, kh, predecessor)   # R14555: + knowledge worktree
        pull_s = round(time.monotonic() - pull0, 1)
        wt_brief = dict(info=wt, merge_queue=bool(self.pol.get('merge_queue')),
                        fix=(fix or fork)[0]['id'] if fix or fork else None) if wt else None
        # R2049: the start skills, once the item and the worktree are known
        if ro:
            env['AB_MODIFY'] = 'no'     # as env_for gives it on later turns
        st['step'] = '组开工说明（读技能文件）'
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
        if self.start_side:
            note = hostrun.brief(self.start_side, members.settings(self.family_dir, self.start_side)['can_code'])
            first, brief = note + '\n\n' + first, note + '\n\n' + brief
        st['step'] = '定模型、账号和档位'
        lim = self.limits()
        acct = self.start_account(pre['id'] if pre else None, pred)   # R1336: earlier work keeps its account
        if self.pins_accounts():
            env['AB_ACCOUNT'] = acct or DEFAULT_ACCOUNT
        if acct != self.account():
            self.log('account_kept', workload=wl, instance=inst, account=acct,
                     reason=f'runs under account {acct or DEFAULT_ACCOUNT} (where '
                            f'{pre["id"] if pre else predecessor} was worked on before), not the selected '
                            f'{self.account() or DEFAULT_ACCOUNT}')
        cli = False
        if self.member_exec:   # R14570: a member's executor: this machine's own model and effort, never the card's
            mdl, cli, eff, note = self.own_picks(acct, wl, inst)
            if note:        # the instance says the fallback in explain
                first, brief = first + '\n\n' + note, brief + '\n\n' + note
        else:
            # R883: the item's model (a rotation successor keeps its predecessor's)
            mdl = self.item_model(pre['id']) if pre else (pred or {}).get('model')
            if mdl and self.model_blocked(acct, mdl):   # R1336: refused there lately: the default model instead
                self.log('model_skipped', workload=wl, instance=inst, model=mdl, account=acct,
                         reason=f'account {acct or DEFAULT_ACCOUNT} may not use model {mdl}: starts on the default '
                                f'model')
                mdl = None
            eff = self.start_effort(pre['id'] if pre else None, pred, acct, mdl, wl, inst)   # R4221
        if mdl or cli:
            env['AB_MODEL'] = mdl or CLI_DEFAULT_MODEL
        if eff:
            env['AB_EFFORT'] = eff
        st['step'] = '登记实例'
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
        if cli:
            rec['model_cli'] = True     # R14570: env_for hands AB_MODEL CLI_DEFAULT_MODEL on every turn
        if eff:
            rec['effort'] = eff
        if acct:
            rec['account'] = acct   # R478: whose plan its usage readings and limit holds belong to
        if kcard:
            rec['kcard'] = kcard
        if kinfo:
            rec['kworktree'] = kinfo
        if wt:
            rec['worktree'] = wt
            if src and src.get('worktree_to') == inst:
                rec['worktree_from'] = src['id']
        if self.start_side:
            rec['host_run'] = self.start_side
        if ro:      # R3556: no worktree, so no branch: the merge queue and the worktree clean-up pass it by
            rec['unauthorized'] = ro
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
        self.record_runs(rec, [pre['id']] if pre else ())   # R14213: its card names the model / effort
        st['step'] = '写开工说明文件'
        self.write_brief(inst, 1, brief)         # the whole brief, as the instance reads it (rules + first)
        if self.member_exec:    # R10241-4: what the remote `ab done` hands in as pull_s / agent_s (remote.done)
            rec['member_timing'] = {'agent_t': time.time()}
            if per_card and pre:    # a rotation successor takes the worktrees over: no pull of its own
                rec['member_timing']['pull_s'] = pull_s
            env['AB_REMOTE'] = self.remote_file(inst, wt, env.get(kn.CARD_HOME_ENV), predecessor)
        st['launched'] = True    # R11986: from here a failure is the launch's own (below) or after it ran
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
            goodversion.note_start(self.reg.data, False, rec['stop_reason'])
            self.pause_starts(wl, rec, e)   # R18795: a missing executable pauses the workload's starts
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
        goodversion.note_start(self.reg.data, True)
        from .. import promptpack       # R18242: a public clone: has its repository newer prompts? (not waited for)
        promptpack.look_upstream(say=lambda why: print(f'prompt pack: {why}', flush=True))
        self.save()
        return rec

    def clear_start_failures(self, wl, name):
        """R522: a launch that failed before any turn ran (`start failed: …`) held no work, and the workload has
        now started again: nothing is left for the user to do, so its console alert goes (as the Clear button
        would; the record and actions.jsonl keep it). Other failures stay until the user clears them.
        R11986: a start error the user was told about may be told again once it comes back after this."""
        (self.reg.data.get('start_crash_notified') or {}).pop(wl, None)
        (self.reg.data.get('start_resumed') or {}).pop(wl, None)    # R18795: the resumed start worked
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
        goodversion.note_start(self.reg.data, False, f'start failed: {e}')
        self.board.post('notice', 'user', 'daemon', f'{name} not started: no worktree'[:200],
                        f'Starting {name} ({reason}) needs its own git worktree (policy worktrees), and '
                        f'git refused: {e}')

    def knowledge_worktree(self, plan_dir, iid, wl, inst):
        """R11131-1: -> card `iid`'s knowledge worktree (daemon/knowtrees.ensure), made when missing; '' without a
        knowledge repository, or when git refuses (logged; the instance then reads and writes the main checkout)."""
        from . import knowtrees
        try:     # R14569: a member's executor names the branch ab/<id>, as the host takes it
            return knowtrees.ensure(plan_dir, iid, run=self.git, member=self.member_exec) if plan_dir else ''
        except RuntimeError as e:
            self.log('knowledge_worktree_failed', workload=wl, instance=inst, item=iid, error=str(e)[:300])
            return ''

    def preclaim(self, wl, inst, env, plan_dir, only=None, modify=None, plan=Ellipsis):
        """R240: claim the oldest ready item for the instance about to start and hand back what its brief shows
        ({'id', 'lines', 'hints'}), so it starts work without an inbox -> claim -> show round. None when nothing
        is ready or every claim lost its race; never raises (the instance then claims by itself).
        `only`: try just that item (R769: the [merge] item whose worktree it took over).
        `modify` (R3556): True / False = only items that may / may not modify (board.may_modify); None = any.
        `plan` (R16244, plan_pick): only items of that plan (card_plan; '' = of none); Ellipsis = any.
        R16438: a repair card only as `only`: its worktree starts from the failed branch (repair_next)."""
        from .. import gittrack
        from ..board import BoardError
        from ..itemview import cites_user_answer, item_lines, knowledge_related
        from ..knowledge import knowledge_dir
        cands = [i for i in sorted(self.ready(wl), key=lambda i: i['seq'])
                 if (modify is None or only or may_modify(i) == modify)
                 and (only or not board_repair.to_repair(self.items, i))
                 and (only or plan is Ellipsis or (self.card_plan(i['id']) or '') == plan)]
        for it in ([i for i in cands if i['id'] == only] if only else cands[:3]):
            try:
                extra = gittrack.at_claim(dict(os.environ, **env))
                if host_member(it):
                    extra = dict(extra or {}, host_run=host_member(it))
                self.board.claim(it['id'], wl, inst, extra=extra)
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
                pre ={'id': it['id'], 'lines': item_lines(cur, self.items, viewer=host_member(cur) or self.board.member), 'hints': strong, 'more': more,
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
