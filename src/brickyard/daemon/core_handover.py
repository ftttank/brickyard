"""Daemon tick steps (R11632): 5. rotation and hand-offs, 5b. cards cancelled while worked on. A mixin of
core.Tick sharing its state; helpers and constants from core_lib, never from core. Moved out of core.py unchanged
(R11695). The Quote-to-a-warm-session step (6b, R4353) is gone (R12617): a Quote always gets a fresh instance."""
from ..board import picked_option
from ..handoff import handoffs, held_claims, write_handoff
from ..prompttext import texts
from . import briefs, worktrees
from .core_lib import _posix, plan_dir_for

TEXT = texts(__file__)


class HandoverSteps:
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
            return TEXT('rotate.over-threshold', used=f'{rec["context_tokens"] / 1000:.0f}', limit=f'{tok / 1000:.0f}')
        return ''

    def deliver(self, rec, lines):
        """Hand `lines` to an idle instance that still holds its card: a wake turn of the same conversation, however
        long it sat idle (R13880: the cold wake of R241 that handed it to a successor instead is gone; a large
        context is still rotated at rotate_at_tokens). Only an instance whose item was authorized after it started
        without a worktree (R3556) is handed on to a successor. -> True when delivered either way."""
        wl = rec['workload']
        it = self.regranted(rec)
        if it:      # R3556: it has no worktree and its item may modify now: a successor with one goes on
            return self.hand_on(rec, [self.granted_line(it)] + list(lines),
                                TEXT('granted.why', id=it["id"]), TEXT('granted.not-woken'))
        return self.send(rec, 'wake', briefs.wake_text(self.cmds, self.board_root, wl, lines, self.held(rec)))

    def granted_line(self, it):
        return TEXT('granted.line').format(id=it['id'])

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
            self.hand_on(rec, [self.granted_line(it)],
                         TEXT('granted.why', id=it["id"]), TEXT('granted.note'))

    def hand_on(self, rec, lines, why, note):
        """The daemon writes the hand-off for an idle instance (its claims released, `lines` as the open
        threads; `note` says why it was not woken) and starts a successor from it, in the same worktree.
        Used for an item authorized after its instance started without a worktree (R3556) and for moving work off
        an account over its plan limit (R1686)."""
        wl = rec['workload']
        if self.dry:
            self.log('rotate', workload=wl, instance=rec['id'], reason=why, text=lines)
            rec['turn'] = dict(rec['turn'], running=True)   # in-memory only, as send(): one action per dry tick
            return True
        held = [i['id'] for i in held_claims(self.board, rec['id'], self.items)]
        doing = TEXT('hand-on.doing', note=note, held=held, ids=", ".join(held))
        nxt = TEXT('hand-on.next', held=held)
        # R14733: a member's executor keeps the claims; successor() moves them to the new instance (never open)
        ho = write_handoff(self.board, wl, rec['id'], doing, nxt, threads=lines, notes=why,
                           plan_dir=_posix(plan_dir_for(self.family_dir, wl)), release=not self.member_exec, moves=self.member_exec)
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
                elif self.over_threshold(rec) and not self.own_jobs_running(rec):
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
                                                            self.over_threshold(rec) or TEXT('rotate.large')))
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
        if ho:      # R14733: a member successor's AB_REMOTE file names it (core_executor.remote_file)
            rec['handoff_id'] = ho['id']
        w = self.wls.get(wl) or {'kind': 'long', 'executor': 'ai', 'max': 1, 'desired': 1}
        new = self.start_instance(wl, w, reason='rotate', predecessor=rec['id'])
        if new is None:
            return
        if self.member_exec and not self.dry:   # R14733: the predecessor's cards become the successor's, never open
            try:
                moved = self.board.move_claims(rec['id'], new['id'])
                self.log('hand_over', workload=wl, instance=rec['id'], to=new['id'], items=moved)
            except Exception as e:      # its `handoff reclaim` asks again; the lease covers the gap
                self.log('hand_over', workload=wl, instance=rec['id'], to=new['id'], ok=False, reason=repr(e)[:200])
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
                removed, msg = worktrees.discard(rec['worktree'], run=self.git, patch_dir=self.patch_dir())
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
