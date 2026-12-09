"""Daemon tick steps (R11632): 5. rotation and hand-offs, 5b. cards cancelled while worked on. A mixin of
core.Tick sharing its state; helpers and constants from core_lib, never from core. Moved out of core.py unchanged
(R11695). The Quote-to-a-warm-session step (6b, R4353) is gone (R12617): a Quote always gets a fresh instance."""
from ..board import picked_option
from ..handoff import handoffs, held_claims, write_handoff
from . import briefs, worktrees
from .core_lib import _posix, plan_dir_for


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
