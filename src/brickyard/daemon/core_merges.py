"""Step 10 of a daemon tick (R373, R11632): the merge queue and what hangs on it -- trains of ready worktree
branches, members' deliveries, the Cooperate switch, the push thread's cloud sync and joins, the run copy
following a train, knowledge card branches, landings and stale awaiting-merge records.

`MergeSteps` is a mixin of core.Tick: its methods run on the tick's own state (self.reg, self.board, self.items,
self.pol, self.git, self.merge_runner ...), set up in Tick.__init__ / Tick.run. Moved out of core.py unchanged."""
import functools
import os

from ..board import AUTO, PROMPTS, Conflict, join_modify, merge_tracked
from .. import board_repair, knowledge as kn, plans, release
from ..procs import proc_ctime, proc_exe, same_process
from ..prompttext import texts
from . import console, headclock, mergequeue, worktrees
from .policy import read_policy_raw
from .registry import TERMINAL
from .core_lib import plan_dir_for

TEXT = texts(__file__)


class MergeSteps:
    def merges(self):
        """Land the ready worktree branches (of one repo and base) as one train: stacked rebases, ONE full
        suite, ff-only (mergequeue.merge_train, R532). The work runs in a thread; its results are applied on a
        later tick."""
        if self.dry:
            return
        runner = self.merge_runner
        cloud, diverged = self.cloud_sync(runner)
        if not self.pol.get('merge_queue'):       # R9104-1: the Cooperate switch still needs the merge lock
            for inst, res in runner.poll(self.family_dir) or ():
                if inst.startswith('cooperate:'):
                    self.cooperate_switch_done(res)
            if not runner.busy(self.family_dir):
                self.cooperate_switch(runner, [])
            return
        got = runner.poll(self.family_dir) or ()
        for inst, res in got:
            if inst.startswith('cooperate:'):
                self.cooperate_switch_done(res)
                continue
            if inst.startswith('member:'):
                self.delivery_done(inst[len('member:'):], res)
                continue
            if inst.startswith('plan:'):           # R16253: a whole plan's branch (core_plans)
                self.plan_done(inst[len('plan:'):], res)
                continue
            if inst.startswith('cloud:'):          # R10653: the train that only joined the cloud (join_train)
                continue
            self.merge_done(inst, res)
        self.merge_sync_done(next((r['sync'] for _, r in got if isinstance(r, dict) and r.get('sync')), None))
        if got:
            cloud.wake(self.family_dir)     # R10653: base may have moved: the push thread pushes it now
        self.after_landed(got)
        try:
            self.after_suites()
        except Exception as e:          # never hold up merging over it; what is owed stays noted
            self.log('after_suite_error', error=repr(e)[:200])
        self.release_follow_done(next((r['release'] for _, r in got if isinstance(r, dict) and r.get('release')), None))
        mine = runner.running_for(self.family_dir)
        from .. import rewind      # R2051: the console's Rewind lands its revert branch through this queue
        def elsewhere(e):             # a rewind another daemon process merges (a `tick` beside `run`)
            return e.get('pid') != os.getpid() and same_process(e.get('pid'), e.get('ctime'), e.get('exe'))
        rewind.recover(self.family_dir, {i[len('rewind:'):] for i in mine if i.startswith('rewind:')}, run=self.git,
                       alive=elsewhere)
        other = any(e.get('state') == 'merging' and elsewhere(e) for e in rewind.load(self.family_dir).values())
        other = self.plans_recover(mine, elsewhere) or other
        for rec in self.reg.instances.values():
            m = rec.get('merging')
            if not m or rec['id'] in mine:
                continue
            if m.get('pid') != os.getpid() and same_process(m.get('pid'), m.get('ctime'), m.get('exe')):   # R1196
                other = True          # a merge another daemon process runs (a `tick` beside `run`)
                continue
            rec.pop('merging')        # its process is gone (restart mid-merge)
            if self.merge_recover(rec, m):
                continue              # it had landed: finished as merged
            self.log('merge_lost', workload=rec['workload'], instance=rec['id'], branch=m.get('branch'))
        if other or runner.busy(self.family_dir):
            return
        from . import selfrestart
        if selfrestart.draining_merges(self.family_dir):
            return                    # R826: the daemon restarts itself once its last train ended; next train after
        from .. import members
        sw = members.switch_pending(self.family_dir)
        if sw == 'enable':            # R9104-1: turned at once, not on the round's cadence; no train beside it
            self.cooperate_switch(runner, [])
            return
        if sw != 'disable' and not self.merge_round_open():
            return                    # R837: not this round yet, or a restart goes first
        self.drop_barred_merges()
        order = sorted(self.reg.instances.values(),
                       key=lambda r: (r.get('stopped_t') or r.get('started_t') or 0, r['id']))
        train = []
        for rec in order:
            info = self.merge_candidate(rec)
            if info and (not train or (info['repo'], info['base']) == (train[0][1]['repo'], train[0][1]['base'])):
                train.append((rec, info))
        for key, info in rewind.candidates(self.family_dir, self.pol, run=self.git):
            if not train or (info['repo'], info['base']) == (train[0][1]['repo'], train[0][1]['base']):
                train.append(({'id': 'rewind:' + key, 'workload': 'rewind'}, info))
        for rec, info in self.delivery_candidates():  # R9045-2: members' card branches, fetched in the train
            if not train or (info['repo'], info['base']) == (train[0][1]['repo'], train[0][1]['base']):
                train.append((rec, info))
        for rec, info in self.plan_candidates():      # R16253: a finished plan's branch, into base as a whole
            if not train or (info['repo'], info['base']) == (train[0][1]['repo'], train[0][1]['base']):
                info = self.plan_worktree(rec, info)
                if info:
                    train.append((rec, info))
        if sw == 'disable':
            if not self.cooperate_switch(runner, train, check_only=True):
                return                # refused (members' cards): the switch stays on, merging goes on next tick
        elif not train:
            if diverged:              # R10653: both sides moved and no branch waits: a train only for the join
                self.cloud_join(runner, *diverged[0])
            return
        for rec, info in train:
            if rec['id'].startswith('rewind:'):
                rewind.update(self.family_dir, rec['id'][len('rewind:'):], state='merging', info=info,
                              pid=os.getpid(), ctime=proc_ctime(os.getpid()), exe=proc_exe(os.getpid()))
                self.log('merge_start', workload='rewind', instance=rec['id'], branch=info['branch'], train=len(train))
                continue
            if rec['id'].startswith('plan:'):
                self.plan_entry(rec['id'][len('plan:'):])['merging'] = {
                    'pid': os.getpid(), 'ctime': proc_ctime(os.getpid()), 'exe': proc_exe(os.getpid()), 't': self.now}
                self.log('merge_start', workload=rec['workload'], instance=rec['id'], branch=info['branch'],
                         train=len(train), plan=info['plan'])
                continue
            if rec['id'].startswith('member:'):
                self.reg.data.setdefault('deliveries', {})[info['item']] = {
                    'state': 'merging', 'commit': info['commit'], 't': self.now, 'pid': os.getpid(),
                    'ctime': proc_ctime(os.getpid()), 'exe': proc_exe(os.getpid())}
                self.log('merge_start', workload=rec['workload'], instance=rec['id'], branch=info['branch'],
                         train=len(train), member=info['member'], commit=info['commit'])
                continue
            rec['merging'] = {'pid': os.getpid(), 'ctime': proc_ctime(os.getpid()), 'exe': proc_exe(os.getpid()),
                              't': self.now, 'branch': info['branch'], 'tip0': info.get('tip0')}
            self.log('merge_start', workload=rec['workload'], instance=rec['id'], branch=info['branch'],
                     train=len(train))
        cad = self.pol.get('merge_cadence') or 0
        if cad:                       # R837: this round's start; the next one is due a cadence later
            self.reg.data['merge_round'] = {'t': self.now, 'cadence': cad, 'next': self.now + cad, 'wait': None}
        self.save()
        # R9012: pull/push only with Cooperate on; R16244: a train into a plan's branch joins nothing (only base
        # has a remote side), and its privacy test scans against the base the plan goes into (`root`)
        sync = members.cooperate_brief(self.family_dir)['enabled'] and not (
            train and plans.plan_id(train[0][1]['base']))   # an empty train: the Cooperate switch alone
        fn = self.merge_fn or (lambda infos, g=self.git, fd=self.family_dir: mergequeue.follow_release(
            infos, mergequeue.merge_train(
                infos, run=g, timeout=max(i.get('test_timeout') or mergequeue.TEST_TIMEOUT for i in infos),
                sync=sync,      # R12974: the suite's privacy test scans with this family's push_guard.json
                tests=functools.partial(mergequeue.run_tests, env=mergequeue.guard_env(
                    fd, infos[0].get('root') or infos[0]['base']))),
            run=g))                   # R9157: merged = live, the run copy moves to the new base inside the train
                                      # (a plan's branch: release.follow is no-op, it follows base only)
        if any(i.get('delivery') for _, i in train):
            fn = mergequeue.with_deliveries(fn, run=self.git)      # R9045-2: fetch those first, in the thread
        if sw == 'disable':
            self.cooperate_switch(runner, train, fn=fn)
            return
        runner.start(self.family_dir, [r['id'] for r, _ in train], [i for _, i in train], fn)

    AFTER_RETRY = 600       # R19224: seconds before an after-landing suite that could not start is tried again

    def after_landed(self, got):
        """R19224: note what a train into base left to do (registry `after_suite`, '<repo>|<base>'): landed on its quick
        stage alone, the full suite is owed; landed after the full suite, all owed before is tested with it."""
        for inst, res in got:
            n = res.get('landed') if isinstance(res, dict) and res.get('status') == 'merged' else None
            if not n:
                continue
            if n['light']:
                self.after_due(n['repo'], n['base'], n['from'], self._after_workload(inst))
            elif (self.reg.data.get('after_suite') or {}).pop(f'{worktrees._posix(n["repo"])}|{n["base"]}', None):
                self.changed = True

    def after_due(self, repo, base, old=None, workload=None):
        """The full suite is owed on `base` of `repo` (several landings: one run). `old`: base before the landing."""
        if mergequeue.merge_config(repo) is None:
            return
        repo = worktrees._posix(repo)
        e = self.reg.data.setdefault('after_suite', {}).setdefault(f'{repo}|{base}', {'repo': repo, 'base': base})
        e.setdefault('from', old)
        e.update(n=(e.get('n') or 0) + 1, t=self.now, workload=workload or e.get('workload'))
        e.pop('retry', None)
        self.changed = True

    def _after_workload(self, inst):
        """The workload whose train member `inst` was (merges' ids), None for a rewind."""
        kind, _, ref = inst.rpartition(':') if inst.startswith('member:') else inst.partition(':')
        if kind in ('member', 'plan') and ref:
            return (self.items.get(ref.split('|', 1)[0]) or {}).get('to')
        return (self.reg.instances.get(inst) or {}).get('workload')

    def after_suites(self):
        """R19224: apply a finished after-landing suite, then start the next one owed: one at a time, on base as it is
        now, so landings during a run share the next one. Failing: one repair card (base_broken_item: a train that meets
        the same failures on base points at it too), unless a full suite passed on a later base meanwhile."""
        runner, owed = mergequeue.AFTER, self.reg.data.get('after_suite') or {}
        for key, res in runner.poll(self.family_dir) or ():
            e = owed.get(key)
            item, again = None, bool(e) and e.get('n') != (e.get('run') or {}).get('n')
            if e and res['status'] == 'failed':
                cfg = self._after_cfg(e)
                res['since'] = mergequeue.landed_since(e['repo'], e.get('from'), res['base_sha'], run=self.git)
                item = self.base_broken_item({'workload': cfg[0] if cfg else os.path.basename(self.family_dir)}, e, res)
            self.log('after_suite', ok=res['status'] == 'ok', status=res['status'], commit=res.get('base_sha'),
                     base=key, tests=res.get('tests'), ran=res.get('ran'), secs=res.get('secs'), item=item,
                     failed=res.get('failed_names'), reason=res.get('output', '')[:200] if res['status'] == 'error' else None)
            self.changed = True
            if not e:
                continue
            if res['status'] == 'error':
                e['retry'] = self.now + self.AFTER_RETRY
            elif again:
                e['from'] = res['base_sha']
            else:
                owed.pop(key)
        if runner.busy(self.family_dir):
            return
        for key, e in sorted(owed.items(), key=lambda kv: kv[1].get('t') or 0):
            cfg, sha = self._after_cfg(e), mergequeue._sha(self.git, e['repo'], e['base'])
            if not cfg or not sha or (e.get('retry') or 0) > self.now:
                continue
            e['run'] = {'n': e.get('n'), 'sha': sha}
            self.changed = True
            info = {'repo': e['repo'], 'base': e['base'], 'sha': sha, 'test': cfg[1].get('test')}
            tests = functools.partial(mergequeue.run_tests, env=mergequeue.guard_env(self.family_dir, e['base']))
            timeout = cfg[1].get('test_timeout') or mergequeue.TEST_TIMEOUT
            self.save()
            runner.start(self.family_dir, [key], [info], lambda infos, g=self.git: [
                mergequeue.after_suite(infos[0], run=g, tests=tests, timeout=timeout)])
            return

    def _after_cfg(self, e):
        """-> (workload, worktree config) for entry `e`: the one that landed last, else the first that works in the repo."""
        raw = read_policy_raw(self.family_dir)
        for wl in [e.get('workload')] + sorted(self.wls):
            cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, wl) if wl else None
            if cfg and os.path.normcase(worktrees._posix(cfg['repo'])) == os.path.normcase(e['repo']):
                return wl, cfg
        return None

    def release_follow_done(self, f):
        """R9157: log how the run copy followed a train (release.follow). When it could not move (local changes,
        its own commits, a failed fetch) or the reinstall failed: ONE notice to the user per state, since nothing of
        what merged is live until it is sorted out by hand."""
        if not f:
            return
        self.log('release_follow', **{k: v for k, v in f.items() if k != 'output'},
                 output=(f.get('output') or '')[-500:] or None)
        bad = f.get('status') in release.PROBLEMS or f.get('pip') == 'failed'
        key = f"{f.get('status')}:{f.get('pip')}:{(f.get('old') or '')[:12]}" if bad else None
        prev = self.reg.data.get('release_follow') or {}
        cur = {'status': f.get('status'), 'pip': f.get('pip'), 'new': f.get('new'), 't': self.now, 'key': key}
        if bad and prev.get('key') != key:
            path = f.get('path') or '?'
            why = {'dirty': TEXT('release.why.dirty'),
                   'diverged': TEXT('release.why.diverged'),
                   'detached': TEXT('release.why.detached'),
                   'fetch_failed': TEXT('release.why.fetch-failed'),
                   'prompts_failed': TEXT('release.why.prompts'),
                   'error': TEXT('release.why.error')}.get(f.get('status'), '')
            if f.get('pip') == 'failed':
                title = TEXT('release.pip.title')
                body = TEXT('release.pip.body', path=path, new=(f.get("new") or "")[:7], output=f.get("output") or "")
            else:
                title = TEXT('release.behind.title')
                body = TEXT('release.behind.body', branch=f.get("branch"), path=path, why=why,
                            old=(f.get("old") or "")[:7], new=(f.get("new") or "")[:7] or "?",
                            output=f.get("output") or "")
            ev = self.board.post('notice', 'user', 'daemon', title[:200], body)
            cur['item'] = ev['id']
        elif bad:
            cur['item'] = prev.get('item')
        self.reg.data['release_follow'] = cur
        self.changed = True

    def merge_landings(self):
        """R8198: a card done on a worktree branch is "delivered, awaiting merge" (Board.mark_merge) until merging
        every commit it recorded into its base would change nothing (R11095-4, mergequeue.card_merged; a dropped
        card too). A merge of that branch that failed after the done marks it failed with the repair item. Each
        mark goes on the board, which posts its --after-merge step."""
        if self.dry:
            return
        try:     # R10866: plan (reads, git) and write; the run loop plans in the head thread (headclock)
            headclock.apply_merge_landings(self, headclock.plan_merge_landings(self))
        except Exception as e:          # never fail a tick over this
            self.log('merge_landings_error', error=repr(e)[:200])

    KNOWLEDGE_RETRY = 600   # R11131-1: seconds before a card branch that failed to merge is tried on an unmoved head

    def knowledge_cards(self):
        """R11131-1 (daemon/knowtrees.py): a card's knowledge branch goes into the knowledge repository when the card
        takes effect (done; a code card once its merge record is merged, R11095-4), what it left uncommitted
        committed for it; a cancelled card's branch is thrown away. A conflict, or a merge the repository's commit
        check refused (R11968-3, knowcheck: the hooks are (re)written here first), goes to the family as ONE
        knowledge-only card per card branch, and is not tried again until the repository's head moves. R19094: that
        card may change prompts when a skill file is among the files (modifyguard closes skills/ to it otherwise)."""
        if self.dry:
            return
        from . import knowtrees
        from .. import knowcheck
        seen = set()
        for wl in sorted(self.wls) or [None]:
            pd = plan_dir_for(self.family_dir, wl) if wl else self.family_dir
            repo = kn.knowledge_repo(pd) if pd else ''
            if not repo or repo in seen:
                continue
            seen.add(repo)
            try:
                if knowcheck.install(repo):     # R11968-3: the repository's commit check, written by the daemon
                    self.log('knowcheck_installed', repo=repo)
                self._knowledge_cards(knowtrees, pd, repo)
            except Exception as e:      # never fail a tick over this
                self.log('knowledge_cards_error', error=repr(e)[:200])

    def _knowledge_cards(self, knowtrees, pd, repo):
        state = self.reg.data.setdefault('knowledge_cards', {})
        todo = knowtrees.plan(pd, self.items, run=self.git)
        if not todo:
            return
        def head_now():
            rc, out = self.git(['-C', repo, 'rev-parse', 'HEAD'])
            return out.strip() if rc == 0 else ''
        head = head_now()
        for iid, what in todo:
            prev = state.get(iid) or {}
            if prev.get('head') == head and (prev.get('status') in ('conflict', 'rejected')
                                             or self.now - (prev.get('t') or 0) < self.KNOWLEDGE_RETRY):
                continue
            res = (knowtrees.land if what == knowtrees.LAND else knowtrees.drop)(pd, iid, run=self.git)
            self.log('knowledge_card', item=iid, repo=repo, **res)
            self.changed = True
            if res['status'] in ('landed', 'dropped'):
                state.pop(iid, None)
                head = head_now()       # a landing moved it: the next card's record is against the new head
                continue
            cur = {'status': res['status'], 'head': head, 't': self.now, 'item': prev.get('item')}
            if res['status'] in ('conflict', 'rejected') and not prev.get('item'):
                to = os.path.basename(os.path.normpath(self.family_dir))
                title, body = ((TEXT('knowledge.conflict.title', iid=iid), knowtrees.conflict_body)
                               if res['status'] == 'conflict' else
                               (TEXT('knowledge.rejected.title', iid=iid), knowtrees.rejected_body))
                skill = any(f.startswith('skills/') for f in res['files'])      # a path, or '<path>: <problem>'
                ev = self.board.post('request', to if to in self.wls else 'user', 'daemon', title[:200],
                                     body(repo, iid, res['files']), refs=[iid],
                                     modify=PROMPTS if skill else False)
                cur['item'] = ev['id']
            state[iid] = cur

    STALE_EVERY = 600       # R9806: seconds between two looks for stale awaiting-merge records (git work)
    STALE_AGE = 1200        # a card done this long ago had its chance in a train

    def stale_merges(self):
        """R9806 (R9754-1, R9723, R11095-4): drop the awaiting-merge records nothing will land (_stale_marks), then
        delete the branches of dropped or merged cards (_stale_branches). Every "is it merged" here is the one rule
        (mergequeue.card_merged / worktrees.content_in)."""
        if self.dry or self.now - (self.reg.data.get('stale_merge_t') or 0) < self.STALE_EVERY:
            return
        self.reg.data['stale_merge_t'] = self.now
        try:
            self._stale_marks()
            self._stale_branches()
            self._orphan_worktrees()
        except Exception as e:          # never fail a tick over this
            self.log('stale_merges_error', error=repr(e)[:200])

    def _on_branch(self, br):
        return [r for r in self.reg.instances.values() if br and (r.get('worktree') or {}).get('branch') == br]

    def _stale_marks(self):
        """A card awaiting a merge whose branch is gone and whose content is not in base (merge_landings marks it
        merged when it is, R11095-4) is dropped: nothing will land it. Should its content land later anyway,
        merge_landings still marks it merged (a drop only means "stop waiting"). R12137: a card still waiting on a
        restart with its branch recorded too (its wait is then released by release_dropped_waits)."""
        items = self.board.fold()
        heads = {}
        for it in items.values():
            m = it.get('merge') or {}
            age = self.now - (it.get('closed_t') or (it.get('waiting') or {}).get('t') or self.now)
            br = m.get('branch')
            if not (merge_tracked(it) and m.get('state') in ('pending', 'failed')) or not m.get('repo') or not br \
                    or age < self.STALE_AGE:
                continue
            repo, base = m['repo'], m.get('base') or 'HEAD'
            recs = self._on_branch(br)
            if any(r.get('merging') for r in recs) or not all(r['state'] in TERMINAL for r in recs):
                continue
            if repo not in heads:
                heads[repo] = mergequeue.branches(repo, run=self.git)
            if heads[repo] is None or br in heads[repo]:
                continue
            if mergequeue.card_merged(repo, base, m.get('shas') or [], run=self.git):
                continue        # merge_landings marks it merged
            self.board.drop_merge(it['id'], f'分支 {br} 已不存在，把它记的提交合进 {base} 仍会改变内容；'
                                            f'没有东西会再合它（daemon 自动撤销）', 'daemon', AUTO)
            self.log('merge_stale', item=it['id'], branch=br, how='gone')

    def _stale_branches(self):
        """A dropped or merged card's branch that still exists, with no live / merging / held instance on it and no
        awaiting card recording it, is deleted with its worktree when its content is in base (content_in; when all
        those cards are merged, uncommitted changes a crashed instance left go with it), or when every commit of
        it beyond base is one those cards recorded (a dropped card's branch: worktree with tracked changes kept).
        R12137: when every card recording it is merged with the commit it landed as (merge record `landed`), that
        record decides, not its content: deleted when every commit beyond base is one those cards recorded (a branch
        the train rebased has none; one merge recovery found landed still has the pre-rebase ones). Before, a branch
        whose lines base changed again after it landed was kept for good (content_in's accepted miss)."""
        items = self.board.fold()
        live = {(it.get('merge') or {}).get('branch') for it in items.values()
                if merge_tracked(it) and (it.get('merge') or {}).get('state') in ('pending', 'failed')}
        known, cand, merged, by_record = {}, {}, {}, {}
        for it in items.values():
            m = it.get('merge') or {}
            if it.get('state') != 'done' or m.get('state') not in ('merged', 'dropped'):
                continue
            for h in [m] + list(m.get('was') or []):     # R16438 `was`: the failed branches its repair took over from
                br = h.get('branch')
                if not br or br in live or not h.get('repo') or br == h.get('base'):
                    continue
                key = (h['repo'], br)
                known.setdefault(key, []).extend(h.get('shas') or [])
                cand.setdefault(key, h.get('base') or 'HEAD')
                merged[key] = merged.get(key, True) and m['state'] == 'merged'
                by_record[key] = by_record.get(key, True) and m['state'] == 'merged' and bool(m.get('landed'))
        heads = {}
        for (repo, br), base in cand.items():
            if repo not in heads:
                heads[repo] = mergequeue.branches(repo, run=self.git)
            if not heads[repo] or br not in heads[repo]:
                continue
            recs = self._on_branch(br)
            if any(r['state'] not in TERMINAL or r.get('merging') or (r.get('cancelled') or {}).get('hold')
                   or self.kept_running(r) for r in recs):     # R18386-2: not while its kept processes run
                continue
            recorded = lambda: mergequeue.only_recorded(repo, base, br, known[(repo, br)], run=self.git)
            if by_record[(repo, br)]:            # R12137: landed by the record
                # R16253: a plan's card also has its plan's commits below its own: then by content
                if not recorded() and worktrees.content_in(repo, base, br, run=self.git) is not True:
                    continue
                landed = True
            else:                                # merged before R12137 / another way, or dropped: by content
                landed = worktrees.content_in(repo, base, br, run=self.git) is True
                if not landed and not recorded():
                    continue
            ok, msg = mergequeue.drop_branch(repo, br, run=self.git, dirty_ok=landed and merged[(repo, br)])
            if ok:
                for r in recs:
                    # R15942 (R15920 A): drop_branch only sees worktrees git lists; an empty shell a Windows
                    # Permission denied left is not one, so it deleted just the branch. Released only when the
                    # folder is gone: else release_retries keeps at it (drop_shell) and Leftover lists it.
                    path = (r.get('worktree') or {}).get('path')
                    r['worktree_released'] = not (path and os.path.isdir(path))
                self.changed = True
            self.log('stale_branch', repo=repo, branch=br, ok=ok, reason=msg)

    ORPHAN_AGE = 3600       # R12496: a worktree folder this old with no record is not one a tick is still starting

    def _orphan_worktrees(self):
        """R12496: an instance worktree git lists but no instance record names: the tick that created it failed
        before the record was saved (12-08: 13 of them, after tick_errors), so release / _stale_branches / the
        console's Leftover worktrees never see it. Removed with its branch when its folder and branch carry the
        workload's worktree name pattern (worktrees.config), no instance record (any state) and no card's merge
        record names it, it is older than ORPHAN_AGE, has no uncommitted or untracked file, and its content is in
        base (content_in). Anything else is left alone."""
        raw = read_policy_raw(self.family_dir)
        raw = raw if isinstance(raw, dict) else {}
        cfgs = {}
        for wl in self.wls:
            cfg = worktrees.config(self.pol, raw, wl)
            if cfg:
                cfgs.setdefault(os.path.normcase(cfg['repo']), []).append((wl, cfg))
        if not cfgs:
            return
        paths = {os.path.normcase(os.path.normpath(r['worktree']['path']))
                 for r in self.reg.instances.values() if (r.get('worktree') or {}).get('path')}
        branches = {r['worktree'].get('branch') for r in self.reg.instances.values() if r.get('worktree')}
        branches |= {(it.get('merge') or {}).get('branch') for it in self.items.values()}
        for pats in cfgs.values():
            repo = pats[0][1]['repo']
            for path, br in worktrees.listed(repo, run=self.git):
                cfg = next((c for wl, c in pats if worktrees.named_like(c, wl, path, br)), None)
                if not cfg or br in branches or os.path.normcase(os.path.normpath(path)) in paths:
                    continue
                try:
                    if self.now - os.path.getmtime(path) < self.ORPHAN_AGE:
                        continue
                except OSError:
                    continue
                rc, out = self.git(['-C', path, 'status', '--porcelain'])
                if rc != 0 or out.strip():
                    continue
                if worktrees.content_in(repo, cfg['base'], br, run=self.git) is not True:
                    continue
                ok, msg = mergequeue.drop_branch(repo, br, run=self.git)
                self.log('orphan_worktree', repo=repo, branch=br, path=path, ok=ok, reason=msg)

    def merge_round_open(self):
        """R837 (policy merge_cadence): -> True when a train may start now. One train per round at most: the next
        starts once `merge_cadence` passed since the last one started (a train longer than that: right after it,
        never two at once) and no stale process waits to restart (the gap between trains is the restart window;
        the restart goes first, waited for one cadence at most). Records when and why the next round waits (registry `merge_round`, shown by the
        console). merge_cadence 0: always True (trains start whenever branches are ready)."""
        cad = self.pol.get('merge_cadence') or 0
        rnd = self.reg.data.get('merge_round')
        if not cad:
            if rnd:
                self.reg.data.pop('merge_round')
                self.changed = True
            return True
        rnd = dict(rnd) if isinstance(rnd, dict) else {}
        before = dict(rnd)
        nxt = (rnd.get('t') or 0) + cad
        # a restart held by running turns is waited for one cadence at most, counted from the first tick the
        # round was due (no train runs then: after the last one ended): in a busy family some turn nearly always
        # runs, and merges must not stall for restart_max_defer each round. After that the train goes; the
        # daemon restarts right after it (R826 drain), the console whenever its turns end.
        if self.now >= nxt and not rnd.get('due'):
            rnd['due'] = self.now
        upto = (rnd.get('due') or self.now) + cad
        wait = 'cadence' if self.now < nxt else (self.restart_pending() if self.now < upto else None)
        rnd.update(cadence=cad, next=max(nxt, self.now) if rnd.get('t') else None, wait=wait,
                   latest=upto if wait in ('console', 'daemon') else None)
        if rnd != before:
            self.reg.data['merge_round'] = rnd
        return wait is None

    def restart_pending(self):
        """R837: -> 'console' / 'daemon' when that process runs stale code and policy auto_restart will restart it
        (once no turn runs; restart_max_defer caps that), else None. The next merge train waits for it."""
        if not self.pol.get('auto_restart'):
            return None
        rec = console.find_record(self.family_dir)
        if rec and console.is_running(rec) and console.restarts_here(self.family_dir, rec,
                                                                      getattr(self, 'daemon_alive', None)):
            ch = self.console_changed(rec)
            if ch and self.reg.data.get('console_auto_for') != [rec['pid'], rec.get('started_t'), ch[0][1]]:
                return 'console'
        from . import selfrestart
        h = selfrestart.restart_hold(self.family_dir)
        if h and h.get('why') != 'merge':
            return 'daemon'
        return None

    def merge_candidate(self, rec):
        """-> worktree info (+ test command) when rec's branch should be merged now, else None. Also removes the
        worktree of an ended instance whose branch has nothing left to land (merged, or its content is in base)."""
        wt = rec.get('worktree')
        if not wt or rec.get('worktree_released') or rec.get('worktree_to') or rec.get('merging'):
            return None
        if rec['state'] in ('starting', 'rotating', 'stopping') or (rec.get('turn') or {}).get('running'):
            return None
        if (rec.get('cancelled') or {}).get('hold'):
            return None    # R3292: its task was cancelled mid-work: the branch waits for the user's discard/merge
        if any(i['state'] == 'claimed' and i['instance'] == rec['id'] and not i.get('waiting')
               for i in self.items.values()):
            return None    # still working on an item: its branch is not finished
        if self.code_barred(rec):
            return None    # R16744: work for a member who may not contribute code (any more)
        raw = read_policy_raw(self.family_dir)
        cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, rec['workload']) or {}
        info = dict(wt, test=cfg.get('test'), test_timeout=cfg.get('test_timeout'))
        state, tip = mergequeue.precheck(info, run=self.git)
        m = rec.get('merge') or {}
        dirty_ok = state == 'dirty' and rec['state'] in ('stopped', 'failed') and self.half_done_spent(rec)
        if dirty_ok:
            state, tip = 'nothing', mergequeue._sha(self.git, info['repo'], info['branch'])
        if state == 'nothing' and rec['state'] in ('stopped', 'failed') and m.get('kept_tip', '-') != tip:
            if self.hold_for_kept(rec):
                return None    # R18386-2: its kept processes may run from it; release_retries removes it after
            removed, msg = worktrees.release(wt, run=self.git, dirty_ok=dirty_ok,
                                             patch_dir=self.patch_dir() if dirty_ok else None)
            rec['worktree_released'] = removed
            self.retry_later(rec, removed, msg)
            if not removed:
                rec['merge'] = dict(m, kept_tip=tip)
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg)
            return None
        if state != 'ready':
            return None
        # R16438: the failed branch a repair card works on goes again once that card hands it in, not while it waits
        # on a question or went back to the queue (nor when it was cancelled, unless the user said merge anyway)
        pre = self.items.get(rec.get('preclaimed') or '') or {}
        if (pre.get('repairs') and pre['state'] != 'done' and not rec.get('cancelled')
                and (pre.get('merge') or {}).get('branch') != wt['branch']):
            return None
        if m.get('status') in mergequeue.FAILED_STATES and m.get('tip') == tip:
            return None    # failed at this tip and an item is out for it; a new commit on the branch tries again
        if m.get('status') == 'base_broken' and m.get('tip') == tip:
            if self.base_still_broken(m, info):
                return None
        return dict(info, tip0=tip)

    def base_still_broken(self, m, info):
        """R8890: base itself failed (merge result `m`); the branch stays queued: tried again once base moved (the fix
        landed) or the base item is closed (an environment fix has no commit)."""
        # R9565: the item is posted by merge_done in this very tick, after self.items was folded: read the board
        # (else the branches went straight into the next train, R9564)
        it = self.items.get(m.get('item') or '') or self.board.fold().get(m.get('item') or '')
        return bool(it and it['state'] not in ('done', 'cancelled')
                    and mergequeue._sha(self.git, info['repo'], info['base']) == m.get('base_sha'))

    def half_done_spent(self, rec):
        """-> True when what rec's ended instance left uncommitted is of no use, so it may go with its worktree
        (worktrees.release still requires the branch's commits in base, and saves a patch first). Its cards: the
        ones handed in on its branch (merge.branch), the one the daemon claimed for it at start (preclaimed), the
        ones still marked as its (instance). All of them must be settled: done and merged (R11095-4; R12436: also
        when another instance redid the card after a Stop), or cancelled (R12436, the user's pick in R12459: a card
        posted by mistake, stopped first and cancelled after). No card known: kept."""
        br = (rec.get('worktree') or {}).get('branch')
        cards = [i for i in self.items.values()
                 if (br and (i.get('merge') or {}).get('branch') == br) or i.get('instance') == rec['id']
                 or i['id'] == rec.get('preclaimed')]
        return bool(cards) and all(
            i['state'] == 'cancelled' or (i['state'] == 'done' and (i.get('merge') or {}).get('state') == 'merged')
            for i in cards)

    def merge_recover(self, rec, m):
        """R579: the process that ran rec's merge is gone (the daemon restarted itself mid-merge). When the branch
        it was merging (`tip0`) landed already -- merging it into base would change nothing (R11095-4,
        worktrees.content_in) -- finish it as merged, clean up, as merge_done would have. -> True when recovered;
        False: tried again from the start."""
        info, tip0 = rec.get('worktree') or {}, m.get('tip0')
        if not (info and tip0):
            return False
        if os.path.isdir(info.get('path') or ''):
            self.git(['-C', info['path'], 'rebase', '--abort'])     # a rebase the lost thread left half done
        repo, base = info['repo'], info['base']
        if worktrees.content_in(repo, base, tip0, run=self.git) is not True:
            return False
        commit = mergequeue.landed_commit(repo, base, tip0, run=self.git)     # R12135: not base's tip now
        self.log('merge_recovered', workload=rec['workload'], instance=rec['id'], branch=info.get('branch'),
                 commit=commit)
        if not plans.plan_id(base):     # R19224: how it was tested went with the lost thread
            self.after_due(repo, base, workload=rec['workload'])
        self.merge_done(rec['id'], {'status': 'merged', 'branch': info.get('branch'), 'tip': commit,
                                    'commit': commit, 'recovered': True})
        return True

    def merge_done(self, inst, res):
        if inst.startswith('rewind:'):      # R2051: a console Rewind's revert branch, not an instance's
            from .. import rewind
            key = inst[len('rewind:'):]
            e = rewind.finish(self.family_dir, key, (rewind.load(self.family_dir).get(key) or {}).get('info'),
                              res, run=self.git)
            self.log('merged' if e.get('state') == 'merged' else 'merge_failed', workload='rewind', instance=inst,
                     branch=res.get('branch'), status=res.get('status'), commit=res.get('commit'))
            self.changed = True
            return
        rec = self.reg.instances.get(inst)
        if rec is None:
            return
        m0 = rec.pop('merging', None) or {}
        info = rec.get('worktree') or {}
        st = res.get('status')
        m = {'status': st, 'tip': res.get('tip'), 't': self.now}
        kw = dict(workload=rec['workload'], instance=inst, branch=res.get('branch'), status=st)
        secs = self.merge_secs(rec, m0, res)
        if secs:
            kw['secs'] = secs
        if st == 'merged':
            m['commit'] = res.get('commit')
            self.log('merged', commit=res.get('commit'), tests=res.get('tests'), train=res.get('train'),
                     suite_runs=res.get('suite_runs'), probe_runs=res.get('probe_runs'),
                     quick_runs=res.get('quick_runs'), full=res.get('full'),     # R9754-3, R19224: why it waited
                     regenerated=res.get('regenerated') or None, **kw)     # R7221
            if rec['state'] in ('stopped', 'failed') and info and not self.hold_for_kept(rec):     # R18386-2
                removed, msg = worktrees.release(info, run=self.git)
                rec['worktree_released'] = removed
                self.retry_later(rec, removed, msg)
                self.log('worktree', workload=rec['workload'], instance=inst, ok=removed, reason=msg)
        elif st in mergequeue.FAILED_STATES:
            title, body = mergequeue.item_text(rec, info, res, items=self.items)
            to = 'user' if st == 'merge_failed' else rec['workload']   # the main checkout's state is the user's
            # R16438: the tag board_repair reads: whose branch it repairs (the first card, in a repair of a repair)
            items = self.board.fold()
            on = [i['id'] for i in items.values() if merge_tracked(i) and i['merge'].get('branch') == info.get('branch')
                  and i['merge'].get('state') in ('pending', 'failed')]
            # R3556: repairing a branch is work its owner was allowed (only an instance that may modify has one)
            # (R16901: a branch held to the prompts stays so in its repair)
            # R16253: a branch that goes into a plan's branch: its repair is a card of that plan (it lands there too)
            allowed = PROMPTS if join_modify(items[i].get('modify') for i in on) == PROMPTS else True
            ev = self.board.post('request', to, 'daemon', title, body, modify=allowed, parent=self.plan_parent(info),
                                 **({'repairs': board_repair.origins_of(items, on)} if on and to != 'user' else {}))
            m['item'] = ev['id']
            self.log('merge_failed', item=ev['id'], files=res.get('files'), failed=res.get('failed_names'),
                     suite_runs=res.get('suite_runs'), probe_runs=res.get('probe_runs'),
                     quick_runs=res.get('quick_runs'), quick=res.get('quick') or None, **kw)     # R9754-3
        elif st == 'base_broken':
            m.update(item=self.base_broken_item(rec, info, res), base_sha=res.get('base_sha'))
            self.log('merge_base_broken', item=m['item'], failed=res.get('failed_names'), **kw)
        else:
            self.log('merge_skipped', reason=(res.get('output') or '')[:200], **kw)
        rec['merge'] = m
        self.changed = True

    def delivery_candidates(self):
        """R9045-2: -> [(pseudo rec `member:<id>`, info)] of the cards members handed in with a branch (item
        `delivery` + a pending `merge` record, memberwork.done) that the next train takes. The hand-in is the
        trigger: nothing scans the remote. Not taken again: a delivery whose commit was already turned back
        (registry `deliveries`), or one another live daemon process is merging. One this process lost mid-train
        (a restart) is taken again; fetch_delivery clears what it left."""
        known = self.reg.data.get('deliveries') or {}
        raw = None
        out = []
        for it in sorted(self.items.values(), key=lambda i: i['seq']):
            d, m = it.get('delivery'), it.get('merge') or {}
            # R14600: a card still waiting on a restart handed its branch in too (memberwork.wait): merge_tracked
            if (not d or m.get('state') != 'pending' or not merge_tracked(it) or m.get('branch') != d.get('branch')
                    or not m.get('repo') or self.member_barred(d.get('member'))):
                continue
            e = known.get(it['id']) or {}
            if e.get('commit') == d['commit']:
                if e.get('state') in mergequeue.RETURNED:
                    continue
                if (e.get('state') == 'merging' and e.get('pid') != os.getpid()
                        and same_process(e.get('pid'), e.get('ctime'), e.get('exe'))):
                    continue
            if raw is None:
                raw = read_policy_raw(self.family_dir)
            cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, it['to']) or {}
            info = {'delivery': True, 'item': it['id'], 'member': d.get('member'), 'repo': m['repo'],
                    'base': m.get('base') or 'master', 'branch': d['branch'], 'commit': d['commit'],
                    'path': mergequeue.delivery_path(m['repo'], it['id']),
                    'test': cfg.get('test'), 'test_timeout': cfg.get('test_timeout')}
            if plans.plan_id(info['base']):     # R16255: lands in its plan's branch (memberwork.merge_record);
                info['root'] = cfg.get('base') or 'master'      # `root` as new_worktree's
            out.append(({'id': 'member:' + it['id'], 'workload': it['to']}, info))
        return out

    def delivery_done(self, item_id, res):
        """R9045-2: a member's delivery came back from the train. Landed (or its change was in base already):
        the card is marked merged (its --after-merge step goes out as for any card). Rejected (they never pushed
        that branch to the host, or its tip is not the commit handed in), a conflict with base, or failing tests: the
        card goes back to its member (reopened, still assigned to them, with a note saying why), so only their runner
        takes it again. Anything else (a git error, a sync that failed, base broken, a refused ff):
        it stays queued and the next round tries again."""
        st = res.get('status')
        known = self.reg.data.setdefault('deliveries', {})
        known[item_id] = {'state': st, 'commit': res.get('commit_in') or res.get('commit'), 't': self.now}
        it = self.board.fold().get(item_id) or {}
        d = it.get('delivery') or {}
        kw = dict(workload=it.get('to'), instance='member:' + item_id, branch=res.get('branch'), status=st,
                  member=d.get('member'))
        self.changed = True
        if st in ('merged', 'nothing'):
            known.pop(item_id, None)
            try:
                new = self.board.mark_merge(item_id, 'merged', landed=res.get('commit'))
            except Conflict:
                new = None              # merge_landings saw it first
            self.log('merged', commit=res.get('commit'), tests=res.get('tests'), train=res.get('train'),
                     branch_deleted=res.get('branch_deleted'), branch_output=res.get('branch_output'),
                     followup=new, **kw)
            return
        if st not in mergequeue.RETURNED:
            self.log('merge_skipped', reason=(res.get('output') or '')[:200], **kw)
            return
        why = delivery_return_text(it, d, res)
        try:
            self.board.drop_merge(item_id, why, 'daemon', AUTO)
            if it.get('state') == 'done':   # R14600: a card waiting on a restart goes back to open by its dropped
                self.board.reopen(item_id)  # merge (Board.release_dropped_waits, the merge-landings step)
        except Conflict as e:           # changed under us (cancelled, redone): nothing to hand back
            self.log('merge_failed', error=str(e)[:200], **kw)
            return
        self.log('merge_failed', returned=d.get('member'), files=res.get('files'), failed=res.get('failed_names'),
                 why=res.get('why'), **kw)

    def base_broken_item(self, rec, info, res):
        """R8890: -> the id of THE item for base (or the environment) failing tests by itself: an open one already
        posted for the same repo and base whose tests include these is reused (the branches of one train, and the
        trains after it, all point at it); else one is posted to rec's workload and remembered (registry
        `base_broken`)."""
        key = f'{info.get("repo")}|{info.get("base")}'
        known = self.reg.data.setdefault('base_broken', {})
        names = set(res.get('failed_names') or [])
        e = known.get(key) or {}
        it = self.items.get(e.get('item')) or self.board.fold().get(e.get('item')) if e.get('item') else None
        if it and it['state'] not in ('done', 'cancelled') and names <= set(e.get('names') or []):
            return e['item']
        title, body = mergequeue.base_item_text(info, res, info.get('branch'))
        ev = self.board.post('request', rec['workload'], 'daemon', title, body, modify=True,
                             parent=self.plan_parent(info))
        known[key] = {'item': ev['id'], 'names': sorted(names), 'base_sha': res.get('base_sha'), 't': self.now}
        self.changed = True
        return ev['id']

    def merge_secs(self, rec, m0, res):
        """R3127: -> where this branch's merge spent its time, in seconds, for the merged / merge_failed row:
        `wait` (its last turn ended -> merge_start: the cadence, a restart going first, the train before it),
        `rebase` / `suite` / `ff` (the train's own phases, mergequeue.merge_train; the same for every branch of
        one train), `poll` (the train ended -> this tick applied it) and `total` (merge_start -> now). Only the
        parts that are known."""
        secs = dict(res.get('secs') or {})
        start = m0.get('t')
        ready = (rec.get('turn') or {}).get('ended_t') or rec.get('stopped_t')
        if start and ready and ready <= start:
            secs['wait'] = round(start - ready, 1)
        now = self.wall()     # R3342: not self.now: a slow tick made poll 0 and total short by its length
        if res.get('ended_t'):
            secs['poll'] = round(max(0.0, now - res['ended_t']), 1)
        if start:
            secs['total'] = round(max(0.0, now - start), 1)
        return secs


def delivery_return_text(it, d, res):
    """R9045-2: why a member's card came back to them (the note on the reopened card; their runner reads it)."""
    br, base, st = d.get('branch') or res.get('branch'), res.get('base') or 'master', res.get('status')
    sha = (d.get('commit') or '')[:10]
    if st == 'rejected' and res.get('why') == 'missing':
        what = TEXT('return.missing', br=br, base=base)
    elif st == 'rejected':
        what = TEXT('return.other-commit', br=br, got=(res.get("got") or "?")[:10], sha=sha)
    elif st == 'conflict':
        what = TEXT('return.conflict', br=br, base=base,
                    files='、'.join(res.get('files') or [TEXT('return.no-files')]))
    else:
        names = res.get('failed_names') or []
        what = TEXT('return.tests-failed', br=br, base=base,
                    names='、'.join(names[:5]) or TEXT('return.exit-code', code=res.get("returncode")))
    out = (res.get('output') or '').strip()
    failed = st == 'tests_failed'      # R13183-1: its output is the failure section (mergequeue.failure_text): its start
    tail = out[:2000] if failed else out[-1000:]
    return TEXT('return', br=br, sha=sha, member=d.get("member") or TEXT('return.member'), what=what,
                show=tail and st != 'rejected', failed=failed, tail=tail)
