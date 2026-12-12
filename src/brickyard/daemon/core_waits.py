"""Daemon tick steps (R11632): waits settling (commits, restarts, gates, deadlines, the user) and housekeeping
(board compaction, memory snapshot, runtime archive, status marks). A mixin of core.Tick sharing its state;
helpers and constants from core_lib, never from core."""
import os

from ..board import AUTO, Conflict, answer_taken, claim_questions, delivered_to, merges_after, own_merge_start
from ..control.status import MARK_KEEP_S, mark_keepers, retire_marks
from .. import famcount, memsnap
from . import headclock
from .core_lib import _user_pending
from .registry import action, day_of


class WaitSteps:
    MARK_KEEP_S = MARK_KEEP_S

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
        # R14207 (R14145-2): nothing happened since the last run (no board write, no instance added) -> skip; the day
        # is only how often at most. Records that age meanwhile go with the next run after a change
        mark = [self.board_seq(), len(self.reg.instances)]
        if self.reg.data.get('archive_mark') == mark:
            return
        keep = {i['instance'] for i in self.items.values() if i['state'] == 'claimed' and i.get('instance')}
        try:
            moved = self.reg.archive_instances(self.now, keep_s, keep)
            rolled = self.reg.roll_actions(self.now, keep_s)
        except OSError as e:   # retried tomorrow; whatever was copied already is repeated, never lost
            self.reg.log(action(self.now, 'archive_error', error=repr(e)[:300]))
            return
        self.reg.data['archive_day'] = today
        self.reg.data['archive_mark'] = [self.board_seq(), len(self.reg.instances)]
        if moved or rolled:
            self.reg.log(action(self.now, 'archive', instances=len(moved), action_lines=rolled, keep_s=keep_s))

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

    def guardrails(self):
        """R12178 (R12144-5): once a day, the family's guardrail metrics (its .brickyard/guardrails.json; none = no
        step) for yesterday over every family, logged as one `guardrails` action; a request card to the set's
        workload only when a metric is above its usual range. Judged once per day whatever happens (a bad file is
        logged and tried again tomorrow), so it never repeats. Never fails the tick."""
        from .. import guardrails
        fdir = getattr(self, 'family_dir', None)
        today = day_of(self.now)
        if self.dry or not fdir or self.reg.data.get('guardrails_day') == today \
                or not os.path.isfile(guardrails.spec_path(fdir)):
            return
        self.reg.data['guardrails_day'] = today
        try:
            res = guardrails.run(fdir, self.now)
            if res is None:
                return
            over = [r for r in res['rows'] if r['over']]
            card = None
            if over:
                title, body = guardrails.card_text(res['day'], res['rows'], res['spec'], res['errors'])
                # the daemon's own check card: a worker finds out why and proposes; a fix is its own card (R8894)
                ev = self.board.post('request', res['spec'].get('to') or os.path.basename(fdir), 'daemon', title,
                                     body, modify=False)
                card = ev['id']
                self.refresh_board()
            self.reg.log(action(self.now, 'guardrails', day=res['day'], card=card,
                                over=[r['name'] for r in over],
                                values={r['name']: [r['value'], r['upper']] for r in res['rows']},
                                errors=res['errors'] or None))
        except Exception as e:
            self.reg.log(action(self.now, 'guardrails_error', error=repr(e)[:300]))

    def compact_board(self):
        """R1024: fold long-finished items into the board's snapshot, their events into the cold archive
        (Board.compact), at most every board_compact_every. Never fails the tick."""
        keep = self.pol.get('board_compact_after') or 0
        last = self.reg.data.get('board_compact_t') or 0
        if self.dry or not keep or self.now - last < (self.pol.get('board_compact_every') or 21600.0):
            return
        # R14207 (R14145-2): the board did not change since the last compaction -> nothing new to fold; skip (the
        # period is only how often at most)
        seq = self.board_seq()
        if self.reg.data.get('board_compact_seq') == seq:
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
        self.reg.data['board_compact_seq'] = self.board_seq()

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
        # R14207 (R14145-2): no memory file changed since the last snapshot (stat only) -> no git runs at all
        try:
            fp = memsnap.fingerprint(root)
        except Exception:
            fp = None
        if fp is not None and fp == self.reg.data.get('memory_snapshot_fp'):
            return
        try:
            res = memsnap.snapshot(root, self.now)
        except Exception as e:   # retried next period
            self.reg.log(action(self.now, 'memory_snapshot_error', root=root, error=repr(e)[:300]))
            return
        if fp is not None and res['status'] in ('committed', 'unchanged', 'missing'):
            self.reg.data['memory_snapshot_fp'] = fp
        if res['status'] in ('committed', 'refused'):
            self.reg.log(action(self.now, 'memory_snapshot', **res))

    def wait_commits(self):
        """R579 / R12137: where each `restart:*` wait's change stands (merged / unmerged / missing / unknown), by
        the card's merge record and plain ancestry, in _runtime/wait_commits.json for the console; a card whose
        branch was given up is released back to open (headclock.plan_wait_commits)."""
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

            # R12171 (R12144-2): every family's board and action log, not only this one's: brickyard's changes run
            # in all families. The own board with its archive (famcount.board_records), so a window back in time
            # is whole.
            fams = famcount.Families(getattr(self, 'family_dir', None),
                                     own_board=lambda s: famcount.board_records(self.board.root, s),
                                     own_actions=actions_since)

            def count_in(source, pattern, since, until=None, card=None):
                # R2323: `count:<source>:<n>` — a bounded regex count, never a command. An error is logged and
                # counts 0, so the card is not met wrongly; its required --deadline still releases it.
                try:
                    res = fams.count(source, pattern, since, until, card)
                except Exception as e:
                    self.log('count_gate_error', source=source, pattern=str(pattern)[:80], error=repr(e)[:200])
                    return None
                for fam, err in res['errors'].items():
                    self.log('count_gate_error', source=source, family=fam, pattern=str(pattern)[:80], error=err)
                return res

            def count_since(source, pattern, t, card=None):
                res = count_in(source, pattern, t, None, card)
                return res['total'] if res else 0

            def measure(r, card):
                # R12171: a recheck card's before/after figures, the same regex over the same length of time on
                # each side of the moment the change went live (its own merge), counted here, not by its worker
                g = next((o for o in r.get('on') or [] if o.startswith('count:')), None)
                if not g or not r.get('count_pattern'):
                    return None
                source = g.split(':')[1]
                start, branch = own_start(r.get('t'), r.get('instance'))
                if branch:
                    return {'text': f'改动的分支 {branch} 还没合进主分支，改后没有数可比。', 'figures': None}
                try:
                    m = famcount.before_after(fams, source, r['count_pattern'], start, self.now, card)
                except Exception as e:
                    self.log('count_gate_error', source=source, pattern=str(r['count_pattern'])[:80],
                             error=repr(e)[:200])
                    return None
                return {'text': famcount.before_after_text(m, source, r['count_pattern']),
                        'figures': {'window_s': m['window_s'], 'before': m['before']['total'],
                                    'after': m['after']['total'], 'before_by': m['before']['by'],
                                    'after_by': m['after']['by']}}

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
                                                           self.pol.get('wait_deadline_default'), own_start,
                                                           measure):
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
                qs = claim_questions(self.items, it)     # R14066-1: the same list `ab wait --on user` requires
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
