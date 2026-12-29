"""R14519 (R14507-2): the executor mode of a tick -- the working half of the daemon, for a member's machine.

Tick(executor=True, port=boardport.RemoteBoard(...)) runs only the steps that act on this machine's own instances
(clocks.EXECUTOR_STEPS): observe / status, heartbeats, starts, rotations and hand-offs, cancelled cards, stopping,
worktree release retries, wakes, authorizations, plan-limit resumes, kept processes, eta holds. Every board read
and write goes through the port (the host's /api/member/*). The global half stays with the host's daemon: reconcile
and its proposals, merges, knowledge cards, consoles, waits settling, compaction / archive, cloud sync -- and
lost_handovers / orphan_replies (they judge every workload's questions from the whole board's events, and the host
settles a stopped asker's answer for a member's card as for its own), denials (they commit to the plan repository,
which a member's machine does not write).

Starts (Q12 a, R14469): no reconcile proposal; each tick the ready cards of this member (assignee = the port's
member, deps done) are claimed for fresh instances while this machine's policy allows: max_concurrent_turns (its
turn slots, every family on this machine), usd_per_day, max_total, and no plan-limit hold (撞额度挂起: slots() is 0
until the window resets, so the card is not claimed again and again). One card per instance, as on the owner's
machine; a card is never claimed at post time. R16747: a member may run several executors, each with a token of its
own (RemoteBoard.machine); which of them gets a card is the host's to say (memberwork.claim), and the waits that are
about one machine (a process, a restart) are left to that one (RemoteBoard.here).
R14808: the owner's executor starts by the daemon's rules instead (owner_starts: the start / scale proposals the
daemon's reconcile wrote, acted on by core_starts.proposals / do_start: paused and human workloads, the plan's Max,
require_approval, holds for the user with approval_ttl carry-over, cards reserved for a hand-off's successor);
while it runs the daemon does nothing with those proposals but keep their holds (Tick.split).

Heartbeats: one call renews the leases of every live instance (HEARTBEAT_S apart, or at once after a start); when
the executor stops, the host's fold turns its claims back to open in the member's queue.

Worktrees (R14569, the runner's rule): a fresh instance's code worktree is its CARD's, `<card_dir>/<id>` on branch
ab/<id> (worktrees.card_create, made right after the preclaim; policy `worktrees` key `*` or the workload's names the
clone), and its knowledge worktree is `<plan>/_runtime/kwt/<id>` on ab/<id> of the knowledge clone (knowtrees.ensure
member=True): the host's git service and the remote `ab done` take only ab/<id>. When an instance ends
(drop_card_trees) both go if the card is done or cancelled and no live instance of ours works in them; else they
stay for the next run of the same card (no content_in check, no patch: nothing here lands on a base). What stayed
goes once the card is done or cancelled (card_trees_sweep, every tick).

R14555: the instances it starts are member instances. env_for writes each one's AB_REMOTE file (remote_file:
_runtime/remote/<inst>.json, remote.instance_file: the host settings + the host-side name wire(inst) + its
worktree / knowledge worktree) and sets AB_REMOTE beside AB_BOARD / AB_INSTANCE, so `ab` in it reaches the host
(brickyard.remote) and the hooks the runtime installs (resident and per-turn alike) ask the host for the modify
guard and the cause gate. The file holds the token: finish() removes it, and every tick removes the file of any
instance that is no longer live (a start undone before launch, a crash).

R14733: context rotation as on the owner's machine (rotate_at_tokens, AB_ROTATE_TOKENS), with the hand-off record on
the host's board (主机能看到; the owner's console shows it as any hand-off) and the cards never back in the queue:
the instance's `handoff write` (handoff.remote_write) posts the record through /api/member/post and keeps its
claims; when its turn ends, rotations() starts the successor and successor() moves every card the predecessor holds
to it (RemoteBoard.move_claims, /api/member/hand_over: one claim write each, no open state between); the
successor's AB_REMOTE file names the predecessor and the hand-off, so its `handoff show / reclaim --latest` read
that record from the host (reclaim moves anything still left on the predecessor). The daemon's own hand-offs
(hand_on: an authorized card) keep the claims the same way."""
import os

from .. import knowledge as kn
from ..board import CLAIMABLE, HUMAN, deps_done
from ..board_base import runner_of
from ..control.reconcile import read_decisions
from ..prompttext import texts
from . import clocks, worktrees
from .boardport import HEARTBEAT_S, wire
from .core_lib import plan_dir_for
from .policy import read_policy_raw
from .registry import runtime_dir
from ..resident import TURN_POKE_FILE, read_turn_poke

TEXT = texts(__file__)

SETTLED = ('done', 'cancelled')
REMOTE_DIR = 'remote'       # _runtime/remote/<inst>.json: the AB_REMOTE file of each live member instance
PLAN_FETCH_S = 120          # R16255: one fetch of a plan's branch before its card's worktree is made, at most
START_KINDS = ('start', 'scale')
START_HOLDS = tuple(k + ':' for k in START_KINDS)   # held-action keys of the start / scale proposals (their ids)


def _norm(p):
    return os.path.normcase(os.path.normpath(p)) if p else p


class ExecutorSteps:
    def run_executor(self):
        self.decisions = read_decisions(self.family_dir)
        if hasattr(self.board, 'local_ids'):      # RemoteBoard: host instance names -> this registry's ids
            self.board.local_ids = lambda: list(self.reg.instances)
            self.board.clock = lambda: self.now
        self.timed('board', self.refresh_board)
        if self.gated:      # R15611: the owner executor's run loop: each step by its triggers (clocks.EXECUTOR_*)
            seq0 = self.board_seq()
            turn0 = read_turn_poke(os.path.join(runtime_dir(self.family_dir), TURN_POKE_FILE))
            head0 = clocks.head_mark(self.family_dir, self.items)
            self.fired = clocks.fired(self.family_dir, self.now, seq0, turn0, head0, clocks.SWEEP_S,
                                      slot=clocks.EXECUTOR)
            self.dues = clocks.dues(self.family_dir, slot=clocks.EXECUTOR)
        self.view = {'workloads': [], 'human': list(HUMAN)}
        self.doc = {'proposals': []}
        self.wls = {}
        self.live = {}
        names = sorted({i['to'] for i in self.items.values() if i.get('to') and i['to'] not in HUMAN}
                       | {r['workload'] for r in self.reg.instances.values()})
        if self.member_exec:
            for wl in names:
                self.wls[wl] = {'name': wl, 'kind': 'long', 'executor': 'ai', 'desired': 1, 'live': [],
                                'max': self.pol['max_total'] or 10 ** 6}
        else:
            self.owner_view(names)
        for r in self.reg.active():
            if r['state'] != 'stopping':
                self.live.setdefault(r['workload'], set()).add(r['id'])
        self.host_upkeep()       # R16744
        self.timed('observe', self.observe)
        self.timed('statuses', self.write_statuses)
        for name in clocks.EXECUTOR_STEPS:
            if self.gated and not clocks.runs(name, self.fired, self.dues.get(name), self.now):
                pre = clocks.HOLD_PREFIX.get(name)      # a skipped step's held actions stay held (as Tick.run)
                self.held_seen.update(k for k in self.reg.data['held'] if pre and k.startswith(pre))
                continue
            self.timed(name, getattr(self, name))
        if not self.member_exec:
            # R14783: the owner's registry is the daemon's too: its held actions (proposals, merges ...) are not
            # this tick's to drop, and `last_tick` stays the daemon's. R14808:
            # the start / scale proposals' holds are this tick's (owner_starts), as rotate: / wake: are
            pre = tuple(clocks.HOLD_PREFIX.values()) + START_HOLDS
            self.held_seen.update(k for k in self.reg.data['held'] if not k.startswith(pre))
        self.reg.prune_held(self.held_seen)
        self.reg.data['not_started'] = self.unstarted
        self.reg.data['executor_tick' if not self.member_exec else 'last_tick'] = self.now
        self.timed('remote_files', self.sweep_remote_files)
        self.sweep_hostrun()
        self.timed('instance_status', self.note_statuses)
        self.timed('statuses', self.write_statuses)
        self.timed('save', self.save)
        if self.gated and not self.dry:
            clocks.record(self.family_dir, self.now, seq0, turn0, head0, self.fired,
                          clocks.executor_due_moments(self), slot=clocks.EXECUTOR)
        elif self.member_exec and not self.dry:     # R18251: what its sleep ends for by the clock
            clocks.record_due(self.family_dir, clocks.executor_due_moments(self), slot=clocks.EXECUTOR)
        return self.actions

    # ---------------------------------------------------------------- R14555: the instances' AB_REMOTE files
    def remote_path(self, inst):
        safe = ''.join(c if c.isalnum() or c in '-_.' else '_' for c in str(inst))
        return os.path.join(runtime_dir(self.family_dir), REMOTE_DIR, safe + '.json')

    def remote_file(self, inst, wt=None, knowledge=None, predecessor=None):
        """-> the AB_REMOTE file of member instance `inst`, (re)written with what is known of it now (env_for
        runs again once its knowledge worktree exists and on every turn, so the file follows it). R14733: a
        rotation successor's file also names its predecessor (host-side name) and the hand-off it left, which the
        successor's `handoff show / reclaim --latest` read from the host."""
        from ..remote import instance_file
        path = self.remote_path(inst)
        if self.dry:
            return path
        rec = self.reg.instances.get(inst) or {}
        # R20445: the start's measurements (core_starts: pull_s, agent_t) go to the remote `ab done` on every rewrite
        extra = dict(rec.get('member_timing') or {}, member=self.assignee, knowledge=knowledge or None)
        if knowledge:       # what its `ab done` compares the card's knowledge with; without it nothing is pushed
            extra['knowledge_base'] = (rec.get('kworktree') or {}).get('base')
        if predecessor:
            extra.update(predecessor=wire(predecessor),
                         handoff=(self.reg.instances.get(predecessor) or {}).get('handoff_id'))
        if wt:
            extra.update(worktree=wt.get('path'), clone=wt.get('repo'), base=wt.get('base'))
        return instance_file(path, self.board.cfg, wire(inst), **extra)

    def drop_remote(self, inst):
        if not self.member_exec or self.dry:
            return
        try:
            os.remove(self.remote_path(inst))
        except OSError:
            pass

    def sweep_remote_files(self):
        """The file of an instance that is not live (stopped, failed, never registered) goes: it holds the token."""
        d = os.path.join(runtime_dir(self.family_dir), REMOTE_DIR)
        if self.dry or not os.path.isdir(d):
            return
        live = {os.path.basename(self.remote_path(r['id'])) for r in self.reg.instances.values()
                if r['state'] not in ('stopped', 'failed')}
        for name in os.listdir(d):
            if name not in live:
                try:
                    os.remove(os.path.join(d, name))
                except OSError:
                    pass

    def heartbeats(self):
        """Renew the leases of every live instance of this executor in one call (the owner's daemon needs none:
        its instances touch alive/ themselves)."""
        if not self.executor or self.dry:
            return
        live = sorted(r['id'] for r in self.reg.active())
        last = self.reg.data.get('heartbeat_t') or 0
        if not live or (self.now - last < HEARTBEAT_S and set(live) <= set(self.reg.data.get('heartbeat_of') or ())):
            return
        try:
            self.board.heartbeat(live)
        except Exception as e:      # the host is unreachable: the next tick tries again (the lease is 10 min)
            self.log('heartbeat', ok=False, instances=live, reason=repr(e)[:200])
            return
        self.reg.data['heartbeat_t'] = self.now
        self.reg.data['heartbeat_of'] = live

    def member_ready(self):
        """-> the workloads with a ready card of this member, by name."""
        return sorted({i['to'] for i in self.items.values() if i['kind'] in CLAIMABLE and i['state'] == 'open'
                       and i['to'] in self.wls and runner_of(i) == self.assignee
                       and deps_done(i, self.items)})

    def executor_starts(self):
        """Claim this member's ready cards for fresh instances while this machine's policy allows (module doc)."""
        if not self.executor:
            return
        if not self.member_exec:
            self.owner_starts()
            return
        # R14783: a card to the user is unassigned too (the owner's executor's assignee is None): never claimed
        for wl in self.member_ready():
            for _ in range(len(self.ready(wl))):
                if not self.ready(wl):
                    break
                why = self.no_slot()
                if not why and self.over_budget():
                    why = (f'spend_over_budget: ${self.spent_today():.2f} spent today >= usd_per_day '
                           f'{self.pol["usd_per_day"]:.2f}')
                cap = self.pol['max_total']
                if not why and cap is not None and self.total_live() >= cap:
                    why = f'over_cap: {self.total_live()} live >= max_total {cap}'
                if why:
                    self.no_start(wl, why)
                    return
                if self.start_instance(wl, self.wls[wl], reason='executor') is None:
                    break
        if self.executor and not self.dry:
            self.heartbeats()   # a new instance's lease from its first minute (no-op when nothing new)

    # ---------- R14808: the owner's executor starts by the daemon's rules
    def owner_view(self, names):
        """The owner's executor starts what the daemon would (owner_starts), so it sees the workloads as the
        daemon's reconcile does: the plan's rows (kind, executor, Desired -- 0 when paused --, Max) for the
        workloads in it, executor None for one that is not (do_start holds it), and as live every instance whose
        status file reports it live (reconcile.analyze: the registry's record and process, else statuses within
        stale_after) besides the registry's. The
        proposals are the ones the daemon's last reconcile wrote (proposals.json, with the user's decisions and
        the cleared ones carry_approval reads)."""
        from ..control.common import paths, read_json
        from ..control.reconcile import load_policy as control_policy
        from ..control.spec import load_spec
        from ..control.status import classify_all, read_statuses
        doc = read_json(paths(self.family_dir)['proposals'], None)
        if isinstance(doc, dict) and isinstance(doc.get('proposals'), list):
            self.doc = doc
        spec = {w['name']: w for w in load_spec(self.family_dir)['workloads']}
        for wl in list(spec) + [n for n in names if n not in spec]:
            sw = spec.get(wl) or {}
            self.wls[wl] = {'name': wl, 'kind': sw.get('kind'), 'executor': sw.get('executor'),
                            'desired': sw.get('desired'), 'max': sw.get('max'), 'live': []}
        stale = control_policy(self.family_dir)['stale_after']
        # R16145: an instance this registry has is live by its record and process, not its status's report time
        for s in classify_all(read_statuses(self.family_dir), self.now, stale, self.reg.instances):
            if s['live'] and s['workload'] in self.wls:
                self.wls[s['workload']]['live'].append(s)
                self.live.setdefault(s['workload'], set()).add(s['instance'])

    def owner_starts(self):
        """R14808: the owner's executor starts the owner's cards as the daemon does (core_starts.proposals over the
        start / scale proposals of the daemon's reconcile): a paused workload (Desired 0) or a human one gets no
        start, the plan's Max and the policy's max_total / usd_per_day / require_approval hold a start for the
        user (held under the proposal's id, the console's approve button), a user's approval carries over
        (approval_ttl), and the cards a hand-off reserves for its successor are not taken. The daemon leaves these
        proposals to it while it runs (Tick.split) and keeps their holds."""
        self.proposals(kinds=START_KINDS)
        if not self.dry:
            self.heartbeats()

    def member_restarts(self):
        """R14600: the `restart:daemon` waits of this member's instances are this executor's (the host skips them,
        Board.resolve_restarts): once a card's branch has landed (its merge record merged) ask the host to meet the
        wait with the commit this process started on (port.code_head); the host judges it by its own repo. A card
        asked about with this head and refused is not asked again until the executor runs other code (a restart
        on a newer master, which a member's runner / launcher does)."""
        head = getattr(self.board, 'code_head', None)
        if not self.member_exec or self.dry or not head or not hasattr(self.board, 'resolve_restart'):
            return
        asked = self.reg.data.setdefault('restart_asked', {})
        live = set()
        for it in self.items.values():
            w = it.get('waiting') or {}
            m = it.get('merge') or {}
            if not (it['state'] == 'claimed' and 'restart:daemon' in (w.get('on') or ())
                    and 'restart:daemon' not in (w.get('resolved') or {}) and m.get('state') == 'merged'
                    and self.board.here(w.get('instance'))):     # R16747: not another machine's of this member
                continue
            live.add(it['id'])
            if asked.get(it['id']) == head:
                continue
            try:
                got = self.board.resolve_restart(it['id'], head)
            except Exception as e:      # the host is unreachable or the wait moved on: the next tick looks again
                self.log('member_restart', ok=False, item=it['id'], head=head, reason=repr(e)[:200])
                continue
            asked[it['id']] = head
            self.log('member_restart', ok=True, item=it['id'], head=head, met=got.get('met'), why=got.get('why'))
        for i in [i for i in asked if i not in live]:
            del asked[i]

    def own_picks(self, acct, wl, inst):
        """R14570 (R14531-2): the model and effort an executor's new instance runs at -- this machine's own
        defaults, never the card's (by the user's rule model and effort are each person's setting; the host sends
        none with a member card, memberwork._row): accounts.json `model` (none = the CLI's own; none either when
        the runtime has its own model or another vendor's endpoint) and the adapter's `default_effort`. One the
        account refused lately (model_refused / effort_refused, as on the owner's machine) is left out: the model
        then as AB_MODEL accounts.CLI_DEFAULT_MODEL (the adapter would otherwise fall back to accounts.json's
        again), the effort as no --effort. -> (model or None, cli_default, effort or None, note for the brief)."""
        from .. import accounts
        mdl = None if getattr(self.rt, 'model', None) or getattr(self.rt, 'api', None) else accounts.model()
        notes, cli = [], False
        if mdl and self.model_blocked(acct, mdl):
            self.log('model_skipped', workload=wl, instance=inst, model=mdl, account=acct,
                     reason=f'account {acct or "default"} may not use this machine\'s default model {mdl}: '
                            f'starts on the CLI\'s own default')     # not-prompt: the log
            notes.append(TEXT('picks.model-refused', model=mdl))
            mdl, cli = None, True
        eff = self.start_effort(None, None, acct, mdl, wl, inst)
        if eff is None:
            from ..adapters import default_effort
            rt = self.pol.get('runtime')
            dflt = default_effort(rt.get('adapter') if isinstance(rt, dict) else None, mdl)
            if dflt:     # start_effort left the default out: it was refused there lately
                self.log('effort_skipped', workload=wl, instance=inst, effort=dflt, model=mdl, account=acct,
                         reason=f'effort {dflt} was refused on model {mdl or "(default)"} lately: starts without '
                                f'--effort (the CLI\'s own)')     # not-prompt: the log
                notes.append(TEXT('picks.effort-refused', effort=dflt))
        note = TEXT('picks.note', notes="; ".join(notes)) if notes else ''
        return mdl, cli, eff, note

    # ---------- R14569: worktrees named after the card (module doc)
    def worktree_config(self, wl):
        raw = read_policy_raw(self.family_dir)
        return worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, wl)

    def card_worktree(self, wl, iid):
        """-> card `iid`'s worktree info (worktrees.card_create), None when no `worktrees` entry names a clone.
        Raises RuntimeError when git refuses. R16255: a card of a plan (its row's `plan`, sent by the host) starts
        from the plan's branch, fetched now: the clone's last pull may be older than the claim that made it."""
        cfg = self.worktree_config(wl)
        if not cfg:
            return None
        plan = (self.items.get(iid) or {}).get('plan')
        if plan:
            self.fetch_plan(cfg['repo'], plan, wl, iid)
        other = getattr(self.board, 'machine', None) and self.fetch_card(cfg['repo'], iid)
        info = worktrees.card_create(cfg, iid, run=self.git, plan=plan)
        if other:
            rc, out = self.git(['-C', info['path'], 'merge', '--ff-only', other])
            if rc != 0:
                self.log('card_fetch', workload=wl, item=iid, ok=False,
                         reason=f'{other} and this machine\'s {info["branch"]} both have commits: {out[-200:]}')
        return info

    def fetch_card(self, repo, iid):
        """R16747: the card's branch as an earlier run pushed it, perhaps from another machine of this member.
        -> origin/ab/<iid>, or None when the host has none (a card's first run) or cannot be reached."""
        from .. import gitserve
        br = worktrees.CARD_BRANCH + iid
        rc, _ = self.git(['-C', repo, 'fetch', '-q', 'origin', f'+refs/heads/{br}:refs/remotes/origin/{br}'],
                         timeout=PLAN_FETCH_S, env=gitserve.auth_env(self.board.cfg['url'], self.board.cfg['token']))
        return f'origin/{br}' if rc == 0 else None

    def fetch_plan(self, repo, plan, wl, iid):
        """R16255: origin/plan/<plan> of the clone as the host has it now. A failed fetch is logged: the card then
        starts from the copy the clone has, else from the base (worktrees.card_start); it lands in the plan's
        branch either way, rebased by the host's train."""
        from .. import gitserve, plans
        br = plans.branch(plan)
        rc, out = self.git(['-C', repo, 'fetch', '-q', 'origin', f'+refs/heads/{br}:refs/remotes/origin/{br}'],
                           timeout=PLAN_FETCH_S, env=gitserve.auth_env(self.board.cfg['url'], self.board.cfg['token']))
        if rc != 0:
            self.log('plan_fetch', workload=wl, item=iid, ok=False, reason=f'{br}: {out[-300:]}')

    def card_settled(self, iid):
        return (self.items.get(iid) or {}).get('state') in SETTLED

    def _busy(self, me=None):
        """-> (worktree paths, knowledge cards) the live instances other than `me` work in."""
        live = [r for r in self.reg.active() if r['id'] != me]
        return ({_norm((r.get('worktree') or {}).get('path')) for r in live} - {None},
                {r.get('kcard') for r in live} - {None})

    def drop_card_trees(self, rec):
        """At an instance's end (finish -> drop_worktree): its card's worktrees go when the card is settled and no
        other live instance works in them, else they stay for the card's next run. Either way the instance's part
        ends (worktree_released True: no merge queue, release retry or leftover list here: card_trees_sweep)."""
        if self.dry:
            return
        paths, kcards = self._busy(rec['id'])
        wt = rec.get('worktree')
        if wt and wt.get('card') and rec.get('worktree_released') is None and not rec.get('worktree_to'):
            rec['worktree_released'] = True
            card = wt['card']
            if self.card_settled(card) and _norm(wt['path']) not in paths:
                removed, msg = worktrees.card_drop(wt, run=self.git, patch_dir=self.patch_dir())
            else:
                removed, msg = False, (f'kept worktree {wt["path"]} for card {card} '
                                       f'({(self.items.get(card) or {}).get("state") or "not in view"}): its next '
                                       'run goes on there')
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg)
        kc = rec.get('kcard')
        if kc and self.card_settled(kc) and kc not in kcards:
            from . import knowtrees
            removed, msg = knowtrees.member_drop(plan_dir_for(self.family_dir, rec['workload']), kc, run=self.git,
                                                 patch_dir=self.patch_dir())
            self.log('knowledge_worktree', workload=rec['workload'], instance=rec['id'], item=kc, ok=removed,
                     reason=msg)

    def card_trees_sweep(self):
        """The card worktrees (code and knowledge) that stayed at an instance's end, or whose removal failed (a
        folder Windows held open), go once their card is done or cancelled and no live instance works in them.
        A failure is logged once per folder and message."""
        if not self.member_exec or self.dry:
            return
        from . import knowtrees
        paths, kcards = self._busy()
        seen, kept = set(), self.reg.data.setdefault('card_trees_kept', {})

        def folders(d):
            try:
                return sorted(n for n in os.listdir(d) if os.path.isdir(os.path.join(d, n)))
            except OSError:
                return []

        def note(wl, key, removed, msg, **kw):
            if removed:
                kept.pop(key, None)
            elif kept.get(key) == msg:
                return
            else:
                kept[key] = msg
            self.log('worktree', workload=wl, ok=removed, reason=msg, **kw)

        for wl in sorted(self.wls):
            cfg = self.worktree_config(wl)
            if cfg and _norm(cfg['card_dir']) not in seen:
                seen.add(_norm(cfg['card_dir']))
                for iid in folders(cfg['card_dir']):
                    path = worktrees.card_path(cfg, iid)
                    if self.card_settled(iid) and _norm(path) not in paths:
                        info = {'path': path, 'branch': worktrees.CARD_BRANCH + iid, 'base': cfg['base'],
                                'repo': worktrees._posix(cfg['repo']), 'card': iid}
                        note(wl, path, *worktrees.card_drop(info, run=self.git, patch_dir=self.patch_dir()),
                             item=iid)
            pd = plan_dir_for(self.family_dir, wl)
            kdir = os.path.join(pd, *kn.CARD_DIR) if pd else None
            if kdir and _norm(kdir) not in seen and kn.knowledge_repo(pd):
                seen.add(_norm(kdir))
                for iid in folders(kdir):
                    if self.card_settled(iid) and iid not in kcards:
                        note(wl, kn.card_path(pd, iid),
                             *knowtrees.member_drop(pd, iid, run=self.git, patch_dir=self.patch_dir()), item=iid)
