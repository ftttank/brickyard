"""Daemon tick steps (R11632): instance lifecycle -- 1. observe (turns ended, resident health, plan limits),
2. status files, 6. stopping paused instances. A mixin of core.Tick sharing its state; helpers and constants
from core_lib, never from core. Moved out of core.py unchanged (R11693)."""
from .. import hostrun
from ..board import CLAIMABLE, HUMAN
from ..control.common import iso
from ..control.status import write_status
from ..prompttext import texts
from . import clocks, plnclean
from .registry import TERMINAL, instance_status, merge_plan_windows, plan_limit_current, plan_usage_of
from .core_lib import (DEFAULT_ACCOUNT, MAX_FAILS, MAX_HEALTH_MISSES, PLAN_LIMIT_FALLBACK, _posix,
                       ended_with_host,
                       hit_plan_limit, plan_dir_for)

TEXT = texts(__file__)


class LifecycleSteps:
    def observe(self):
        # R10651: a health request per instance only on a turn end / control change; R14987: or when HEALTH_DUE came
        # (clocks.due_moments: HEALTH_EVERY, HEALTH_RETRY after a miss), no longer on the hourly sweep
        health = self.wants(clocks.HEALTH) or self.due_now(clocks.HEALTH_DUE)
        if health and self.gated and not self.dry:
            self.reg.data['health_t'] = self.now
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
            self.finish(rec, 'stopped', 'idle with no claim held (one task per instance)')
            self.changed = True

    def ended_while_down(self, rec):
        """First tick of a `run` (R464): a turn whose process is gone without a result was not a failed turn: it
        ended with the process tree it ran in (2026-11-18: a desktop agent app update took the daemon and #9/#15 with it)
        while no daemon ran. -> True when recorded as stopped. R20016: its card goes back by itself (auto_back)."""
        tele = self.rt.telemetry(rec['handle']) or {}
        if tele.get('ok', True) is not False or tele.get('result'):
            return False             # it finished (well or with its own error) while the daemon was away: ordinary path
        if self.dry:
            return True
        rec['turn'].update(running=False, ended_t=self.now)
        rec['proc_gone'] = True
        self.finish(rec, 'stopped', f'{ended_with_host()}; turn {rec["turn"].get("n")} had no result'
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
        rec['proc_gone'] = True      # R20016: its card goes back to the queue by itself (core_starts.auto_back)
        if self.startup and h.get('ok') is False:   # gone while no daemon ran (R464): not a crash of its own
            self.finish(rec, 'stopped', f'{ended_with_host()}; {why}')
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

    def own_jobs_running(self, rec):
        """R17952: -> True while a background job of the agent's own, or the turn it woke the agent for, is in flight
        (rec['bg'] busy): it is not idle, so rotations() leaves it alone (a worker whose `ab done` was queued in the
        background was told to hand off, and its successor queued the same command again). The runtime is asked now:
        the tick that records a turn's end has not asked its health yet. Only `busy` counts, not the 30 minutes
        instance_status still shows 'background' after its last output: by then nothing runs any more."""
        try:
            h = getattr(self.rt, 'health', lambda _h: None)(rec['handle'])
        except Exception:       # no answer: what the last health check said; check_resident judges a dead one
            h = None
        if h and h.get('ok'):
            self.note_background(rec, h)
        return bool((rec.get('bg') or {}).get('busy'))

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
            # R12547: a subagent's failure notice ends 'success' having run nothing (0 turns, no cost); 15 of
            # them right after a refusal cleared the cut, so neither the switch nor the reset woke R6914's
            # instance. Only a turn that ran shows the limit is gone (no num_turns: a supervisor before R12547).
            # R13056: the turn count alone decides; a notice carries its subagent's cost (R7127), not a turn.
            if last.get('num_turns') is None or last['num_turns'] > 0:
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
        if tele.get('model'):    # R14213: the model the CLI says it ran (the card's record, record_runs)
            rec['model_seen'] = tele['model']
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
        self.record_runs(rec)    # R14213: the cards it worked this turn (and the model its CLI reported)
        if not ok:      # R20016: did the turn end because the process died? (auto_back asks again before it acts)
            try:
                h = getattr(self.rt, 'health', lambda _h: None)(rec['handle'])
            except Exception:
                h = None
            rec['proc_gone'] = bool(h and h.get('ok') is False)
        if t['n'] == 1 and not ok and not tele.get('session'):
            self.finish(rec, 'failed', f'first turn failed: {rec["last_error"]}')
            return
        if rec['fails'] >= MAX_FAILS:
            self.finish(rec, 'failed', f'{rec["fails"]} failed turns in a row: {rec["last_error"]}')
            return
        if self.done_worker(rec):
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
                why = TEXT('limit.moved.why', old=old, until=iso(other["until"]), cur=cur)
                line = TEXT('limit.moved.line', old=old, cur=cur)
                if self.hand_on(rec, [line], why, TEXT('limit.moved.note', old=old, cur=cur)):
                    rec.pop('limit_cut', None)
                continue
            if rec['kind'] != 'long' or not self.holds_claims(rec):
                rec.pop('limit_cut', None)
                continue
            if self.slots() <= 0 or self.over_budget():
                return
            line = TEXT('limit.resume')
            if self.deliver(rec, [line]):
                rec.pop('limit_cut', None)

    def finish(self, rec, state, why):
        if not self.dry and self.holds_process(rec):
            self.rt.stop(rec['handle'])
        self.bill_own_turns(rec)
        rec.update(state=state, stopped_t=self.now, stop_reason=why)
        self.log('stop' if state == 'stopped' else 'failed', workload=rec['workload'], instance=rec['id'], reason=why)
        self.drop_worktree(rec)
        self.clear_pointers(rec)
        self.drop_remote(rec['id'])     # R14555: a member instance's AB_REMOTE file (it holds the token)
        if rec.get('host_run') and not self.dry:
            hostrun.drop(self.family_dir, rec['id'])
        # R15193: the stop above cannot be undone (process stopped, logged, worktree gone), so its state is saved
        # here, not left to a caller's later save: the console's attach refuses a no-longer-active instance and a
        # tick step raising after observe both skip that save, and the next health check then read `active` with
        # no process and recorded it failed "resident process gone" (R15183). Registry.save is a no-op in dry run.
        self.reg.save()

    def bill_own_turns(self, rec):
        """R19758: turns the agent ran by itself are billed with the next turn we send; an instance that ends first
        (a queued `ab done` closed its card) has no next turn, and their cost was in no total."""
        if self.dry or (rec.get('turn') or {}).get('running'):   # a turn in flight reports it itself
            return
        try:
            usd = getattr(self.rt, 'unreported_usd', lambda _h: 0.0)(rec['handle'])
        except Exception:       # bookkeeping: never keeps an instance from ending
            return
        if usd:
            rec['cost_usd'] = round((rec.get('cost_usd') or 0) + usd, 6)
            self.reg.add_spend(rec['id'], 'own', usd, self.now)
            self.log('own_turns_cost', workload=rec['workload'], instance=rec['id'], cost_usd=usd)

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

    def write_statuses(self):
        """R10659/R16145: a status file is rewritten only when what it says changes (every tick calls this twice,
        and most ticks change nothing). Its report time is no heartbeat: readers judge the daemon's instances by
        the registry record and the supervisor process (control.status.classify)."""
        if self.dry:
            return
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
                         note=f'daemon: {rec["state"]}', now=self.now, keep_same=True)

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
