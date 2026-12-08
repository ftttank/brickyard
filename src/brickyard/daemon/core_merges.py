"""Step 10 of a daemon tick (R373, R11632): the merge queue and what hangs on it -- trains of ready worktree
branches, members' deliveries, the Cooperate switch, the push thread's cloud sync and joins, the run copy
following a train, knowledge card branches, landings and stale awaiting-merge records.

`MergeSteps` is a mixin of core.Tick: its methods run on the tick's own state (self.reg, self.board, self.items,
self.pol, self.git, self.merge_runner ...), set up in Tick.__init__ / Tick.run. Moved out of core.py unchanged."""
import os
import threading
import time

from ..board import AUTO, Conflict, awaiting_merge
from .. import knowledge as kn, release
from ..procs import proc_ctime, proc_exe, same_process
from . import console, headclock, mergequeue, worktrees
from .policy import read_policy_raw
from .registry import TERMINAL, action
from .core_lib import plan_dir_for

_FUNNEL_STARTED, _FUNNEL_DUE = set(), set()   # R10169: families (normcase dir) checked in this process / to recheck
_INLINE_CLOUD = {}      # R10653: tests (SyncRunner): family_dir -> cloudsync.InlinePusher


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
            if inst.startswith('cloud:'):          # R10653: the train that only joined the cloud (join_train)
                continue
            self.merge_done(inst, res)
        self.merge_sync_done(next((r['sync'] for _, r in got if isinstance(r, dict) and r.get('sync')), None))
        if got:
            cloud.wake(self.family_dir)     # R10653: base may have moved: the push thread pushes it now
        self.release_follow_done(next((r['release'] for _, r in got if isinstance(r, dict) and r.get('release')), None))
        mine = runner.running_for(self.family_dir)
        from .. import rewind      # R2051: the console's Rewind lands its revert branch through this queue
        def elsewhere(e):             # a rewind another daemon process merges (a `tick` beside `run`)
            return e.get('pid') != os.getpid() and same_process(e.get('pid'), e.get('ctime'), e.get('exe'))
        rewind.recover(self.family_dir, {i[len('rewind:'):] for i in mine if i.startswith('rewind:')}, run=self.git,
                       alive=elsewhere)
        other = any(e.get('state') == 'merging' and elsewhere(e) for e in rewind.load(self.family_dir).values())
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
        sync = members.cooperate_brief(self.family_dir)['enabled']    # R9012: pull/push only with Cooperate on
        fn = self.merge_fn or (lambda infos, g=self.git: mergequeue.follow_release(
            infos, mergequeue.merge_train(
                infos, run=g, timeout=max(i.get('test_timeout') or mergequeue.TEST_TIMEOUT for i in infos),
                sync=sync),
            run=g))                   # R9157: merged = live, the run copy moves to the new base inside the train
        if any(i.get('delivery') for _, i in train):
            fn = mergequeue.with_deliveries(fn, run=self.git)      # R9045-2: fetch those first, in the thread
        if sw == 'disable':
            self.cooperate_switch(runner, train, fn=fn)
            return
        runner.start(self.family_dir, [r['id'] for r, _ in train], [i for _, i in train], fn)

    def cloud_sync(self, runner):
        """R10653 (R10603-1): pull and push run in their own thread (cloudsync.PUSHER; the tests' SyncRunner gets an
        InlinePusher), not in the train. Each tick: tell it the repos and whether Cooperate is on, log what it did
        (`cloud_sync`, through merge_sync_done). -> (the pusher, [(repo, base, config)] whose base and cloud both
        moved: a train joins them)."""
        from .. import members
        from . import cloudsync
        if isinstance(runner, mergequeue.SyncRunner):
            cloud = _INLINE_CLOUD.get(self.family_dir) or _INLINE_CLOUD.setdefault(
                self.family_dir, cloudsync.InlinePusher(run=self.git))
        else:
            cloud = cloudsync.PUSHER
        if self.dry:
            return cloud, []
        raw = read_policy_raw(self.family_dir)
        cfgs = mergequeue.family_configs(self.pol, raw if isinstance(raw, dict) else {})
        from .. import knowledge as kn
        kr = kn.knowledge_repo(self.family_dir)        # R11095-1: synced with Cooperate on or off
        cloud.update(self.family_dir, list(cfgs), members.cooperate_brief(self.family_dir)['enabled'],
                     knowledge=[(kr, kn.repo_branch(kr))] if kr else [], guard=mergequeue.push_guard(self.family_dir))
        for e in cloud.events(self.family_dir):
            if e.get('knowledge'):
                self.knowledge_sync_done(e)
            else:
                self.merge_sync_done(e, kind='cloud_sync')
        st = cloud.state(self.family_dir)
        last = self.reg.data.get('merge_sync') or {}

        def tried(s):     # this very pair failed to join already (conflict, suite): not again until one side moves
            return (last.get('status') in ('conflict', 'join_tests_failed')
                    and (last.get('sha'), last.get('remote_sha')) == (s.get('sha'), s.get('remote_sha')))
        return cloud, [(repo, base, c) for (repo, base), c in sorted(cfgs.items())
                       if (st.get(repo) or {}).get('status') == 'diverged' and not tried(st[repo])]

    def cloud_join(self, runner, repo, base, cfg):
        """R10653: start the train that only joins the cloud into base (mergequeue.join_train: merge commit, full
        suite, then ff); its result comes back as the pseudo instance `cloud:<repo>`."""
        info = {'repo': repo, 'base': base, 'branch': 'cloud', 'test': cfg.get('test'),
                'test_timeout': cfg.get('test_timeout')}
        g = self.git
        cad = self.pol.get('merge_cadence') or 0
        if cad:
            self.reg.data['merge_round'] = {'t': self.now, 'cadence': cad, 'next': self.now + cad, 'wait': None}
            self.changed = True
        self.log('merge_start', workload='cloud', instance='cloud:' + repo, branch='cloud', train=0)
        runner.start(self.family_dir, ['cloud:' + repo], [info], lambda infos: mergequeue.follow_release(
            infos, [mergequeue.join_train(infos[0], run=g, timeout=infos[0].get('test_timeout') or mergequeue.TEST_TIMEOUT)], run=g))

    def cooperate_switch(self, runner, train, check_only=False, fn=None):
        """R9104-1: carry out a pending Cooperate on/off request (members.request_switch) in the merge lock: in the
        runner's thread, as a train is, so no train runs beside it. On: mergequeue.cooperate_enable. Off: refused
        while a member holds a claimed card (named in the answer); else the delivered branches (`train`, already
        marked merging) land first with sync on, then mergequeue.cooperate_disable syncs every repo. Results come
        back through poll as the pseudo instance `cooperate:<op>` (cooperate_switch_done). -> False when refused."""
        from .. import members
        op = members.switch_pending(self.family_dir)
        if not op:
            return False
        if op == 'disable':
            names = {m['name'].lower() for m in members.listing(self.family_dir) if not m.get('revoked')}
            held = sorted(it['id'] for it in self.items.values()
                          if it.get('state') == 'claimed' and str(it.get('by') or '').lower() in names)
            if held:
                msg = ('有成员已领还没交的卡，没关闭：' + '、'.join(held)
                       + '。等它们交卡，或在成员列表里吊销那个成员后再关')
                members.finish_switch(self.family_dir, op, False, msg, now=self.now, held=held)
                self.log('cooperate_switch', op=op, ok=False, held=held)
                self.changed = True
                return False
            if check_only:
                return True
        raw = read_policy_raw(self.family_dir)
        repos = mergequeue.family_repos(self.pol, raw if isinstance(raw, dict) else {})
        g, guard = self.git, mergequeue.push_guard(self.family_dir)       # R11349: scan before pushing
        if op == 'enable':
            runner.start(self.family_dir, ['cooperate:enable'], [{'cooperate': 'enable'}],
                         lambda infos: [mergequeue.cooperate_enable(g, repos, guard=guard)])
        else:
            insts = [r['id'] for r, _ in train] + ['cooperate:disable']
            infos = [i for _, i in train] + [{'cooperate': 'disable'}]
            runner.start(self.family_dir, insts, infos,
                         lambda infos: mergequeue.cooperate_disable(g, repos, infos[:-1], fn, guard=guard))
        self.log('cooperate_switch_start', op=op, repos=[r for r, _ in repos], train=len(train))
        return True

    def funnel_checks(self):
        """R10169: once at this daemon process's start and after each share switch it turned, members.funnel_sync
        (Funnel on while any family on this machine shares, off when none does), in a thread: a tailscale call
        can wait up to members.FUNNEL_RUN_TIMEOUT and the tick must not."""
        key = os.path.normcase(os.path.abspath(self.family_dir))
        if self.dry or os.environ.get('AB_FUNNEL_AUTO') == 'off' or key in _FUNNEL_STARTED and key not in _FUNNEL_DUE:
            return
        _FUNNEL_STARTED.add(key)
        _FUNNEL_DUE.discard(key)
        from .. import members
        fdir, reg = self.family_dir, self.reg

        def go():
            try:
                res = members.funnel_sync(fdir)
            except Exception as e:
                res = {'action': 'error', 'ok': False, 'message': repr(e)[:300]}
            if res.get('action') not in ('none', 'skip') or not res.get('ok'):   # the actions log only (a thread)
                reg.log(action(time.time(), 'funnel_sync', False,
                               **{k: res.get(k) for k in ('action', 'ok', 'want', 'sharing', 'message', 'url')}))
        threading.Thread(target=go, name='funnel-sync', daemon=True).start()

    def cooperate_switch_done(self, res):
        """R9104-1: the daemon's answer to a switch request goes into cooperate.json (the console shows it)."""
        from .. import members
        op = res.get('op')
        if op not in ('enable', 'disable'):       # the thread died: the request stays and is tried again
            self.log('cooperate_switch', ok=False, error=(res.get('output') or '')[:300])
            return
        members.finish_switch(self.family_dir, op, res.get('ok'), res.get('message'), now=self.now,
                              overwritten=res.get('overwritten'), missing=res.get('missing') or [])
        _FUNNEL_DUE.add(os.path.normcase(os.path.abspath(self.family_dir)))     # R10169: Funnel follows sharing
        self.funnel_checks()           # R10626: called here and at the process's start only, not every tick
        self.log('cooperate_switch', op=op, ok=bool(res.get('ok')), message=(res.get('message') or '')[:500],
                 repos=[{k: r.get(k) for k in ('repo', 'how', 'overwritten', 'kept', 'status', 'push', 'ok')}
                        for r in res.get('repos') or []])
        self.changed = True

    def merge_sync_done(self, s, kind='merge_sync'):
        """R9012: log a train's join with GitHub (`merge_sync`: mergequeue.join / join_train) or what the push thread
        did (`cloud_sync`, R10653: pulled, pushed, a failed push with its back-off, diverged). A join that conflicts
        or fails the suite is the user's to settle (two people changed the same lines): ONE request item when it
        starts, not one per round; fetch/push failures retry by themselves, so they are only logged."""
        if not s:
            return
        self.log(kind, **{k: v for k, v in s.items() if k != 'output'},
                 output=(s.get('output') or '')[-500:] or None)
        if kind == 'cloud_sync' and s.get('status') == 'diverged':
            return                    # the train that joins it says how that went
        if kind == 'cloud_sync' and s.get('push'):
            self.push_guard_notice(s)
        prev = self.reg.data.get('merge_sync') or {}
        cur = {'status': s.get('status'), 'push': s.get('push'), 'remote_sha': s.get('remote_sha'), 'sha': s.get('sha'),
               't': self.now}
        if s.get('status') in ('conflict', 'no_upstream', 'join_tests_failed'):   # R9104-1: wait for the user
            cur['item'] = prev.get('item') if prev.get('status') == s.get('status') else None
            if not cur['item']:
                name = str(s.get('ref') or '').replace('refs/heads/', '')
                repo = s.get('repo') or '主仓库'
                if s.get('status') == 'join_tests_failed':
                    failed = ', '.join((s.get('failed_names') or [])[:10]) or '?'
                    title = f'[merge] 并入 GitHub 上的 {name} 后测试失败，没有并入'
                    body = (f"本地主分支和 GitHub 上的 {s.get('remote')}/{name} 各有新提交。合并队列在旁边的检出里把两边合起来"
                            f"跑了全量测试，失败了：{failed}。主分支没动，本地的提交暂时推不上去。请在 {repo} 里手动 "
                            f"`git merge {s.get('remote')}/{name}`、修好测试并提交；之后推送线程会照常推送。")
                elif s.get('status') == 'conflict':
                    files = ', '.join(s.get('files') or []) or '?'
                    title = f'[merge] 与 GitHub 上的 {name} 冲突，解决前不合并'
                    body = (f"合并队列在合并前把 GitHub 上的 {s.get('remote')}/{name} 拉下来并入本地主分支时冲突了"
                            f"（别人推上去的改动和这边的改动改了同一处）：{files}。已撤销这次并入；解决前不合并，"
                            f"排队的分支都留在队列里。请在 {repo} 里手动 `git merge {s.get('remote')}/{name}`、"
                            f"解决冲突并提交；下一轮合并就照常合并并推送。")
                else:
                    title = f'[merge] {repo} 没有 origin 远程，协作开着时不合并'
                    body = (f"协作开着，但 {repo} 找不到要同步的远程（origin 被删了，或没有跟踪配置）："
                            f"合并队列停了，排队的分支都留在队列里。把 origin 加回来"
                            f"（`git -C {repo} remote add origin <云端仓库地址>`）后下一轮自动恢复。"
                            f"关协作也要先和云端同步一次，所以没有 origin 时关不掉。")
                ev = self.board.post('request', 'user', 'daemon', title, body)
                cur['item'] = ev['id']
        self.reg.data['merge_sync'] = cur
        self.changed = True

    def push_guard_notice(self, s):
        """R11349: a push of a code repo the privacy scan stopped (push = blocked, mergequeue.push_scan) -> ONE notice
        to the user per repo and set of hits (the push thread scans again after each back-off or base move: not one
        card per try); a later push that goes through forgets it, so a new block notifies again."""
        repo = s.get('repo') or '?'
        seen = self.reg.data.setdefault('push_guard', {})
        if s.get('push') != 'blocked':
            if s.get('push') == 'pushed' and seen.pop(repo, None):
                self.changed = True
            return
        hits = list(s.get('hits') or [])
        if (seen.get(repo) or {}).get('hits') == hits:
            return
        name = str(s.get('ref') or '').replace('refs/heads/', '')
        remote, guard = s.get('remote') or 'origin', mergequeue.PUSH_GUARD
        listing = '\n'.join(f'- {h}' for h in hits)
        ev = self.board.post(
            'request', 'user', 'daemon', f'[push] {os.path.basename(os.path.normpath(repo))} 推送被隐私扫描拦下，没推到 {remote}/{name}'[:200],
            f'推送线程要把 {repo} 的主分支推到 {remote}/{name}，推送前扫描了云端还没有的那些提交（改动的内容、路径、'
            f'提交说明、作者），找到了禁用词或私人信息（家目录路径、邮箱），这次没推，本地合并照常进行：\n{listing}\n\n'
            f'每行是：提交号 在哪（文件、路径、提交说明或作者）: 命中的词 | 那一行。处理办法：\n'
            f'1. 真不该公开：改写这些还没推的本地提交把它去掉（只删在新提交里没用：旧提交照样会被推上去）。\n'
            f'2. 这个词其实可以公开：从计划文件夹的 {guard} 的 forbid 里删掉它，或把那个文件加进 allow。\n'
            f'改完后推送线程会自己重扫并推送；同样的命中不会再发卡。')
        seen[repo] = {'hits': hits, 'item': ev['id'], 't': self.now}
        self.changed = True

    def knowledge_sync_done(self, s):
        """R11095-1: log what the push thread did with the knowledge repository (`knowledge_sync`). A merge with the
        cloud that conflicts (two sides changed the same entry) goes to the family as ONE item per pair of tips: it
        only edits knowledge, so a worker settles it, not the user."""
        self.log('knowledge_sync', **{k: v for k, v in s.items() if k not in ('output', 'knowledge')},
                 output=(s.get('output') or '')[-500:] or None)
        if s.get('status') != 'conflict':
            return
        pair = [s.get('sha'), s.get('remote_sha')]
        prev = self.reg.data.get('knowledge_sync') or {}
        if prev.get('pair') == pair:
            return
        name = str(s.get('ref') or '').replace('refs/heads/', '')
        repo, remote = s.get('repo') or '?', s.get('remote') or 'origin'
        to = os.path.basename(os.path.normpath(self.family_dir))
        to = to if to in self.wls else 'user'
        files = ', '.join(s.get('files') or []) or '?'
        ev = self.board.post(
            'request', to, 'daemon', f'[knowledge] 知识仓库与云端 {remote}/{name} 冲突，未推送'[:200],
            f'推送线程把云端 {remote}/{name} 并入本机知识仓库 {repo} 时冲突（两边改了同一条知识）：{files}。'
            f'已撤销这次并入，本机的知识提交暂时推不上去。请在 {repo} 里 `git merge {remote}/{name}`，'
            f'按两边的意思合并这些条目并提交；推送线程随后推上去。只改知识，不碰代码。', modify=True)
        self.reg.data['knowledge_sync'] = {'pair': pair, 'item': ev['id'], 't': self.now}
        self.changed = True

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
            why = {'dirty': '运行版里有未提交的改动',
                   'diverged': '运行版有开发 master 里没有的提交（分叉了）',
                   'detached': '运行版不在跟踪的分支上',
                   'fetch_failed': '从本机开发仓库取 master 失败',
                   'error': '快进时出错'}.get(f.get('status'), '')
            if f.get('pip') == 'failed':
                title = '[release] 运行版已前移，但 pip install -e 失败'
                body = (f'合并列车落地后运行版 {path} 已快进到 {(f.get("new") or "")[:7]}，pyproject.toml 变了，'
                        f'但重新安装失败（代码照样生效，新依赖/入口没装上）。请手动运行：\n\n'
                        f'"<运行版 python>" -m pip install -e "{path}[test]"\n\n{f.get("output") or ""}')
            else:
                title = '[release] 运行版没跟上开发 master：合并的改动还没生效'
                body = (f'合并列车落地了 {f.get("branch")}，但运行版 {path} 没有前移：{why}。'
                        f'运行版停在 {(f.get("old") or "")[:7]}，开发 master 在 {(f.get("new") or "")[:7] or "?"}。'
                        f'在运行版目录里清掉改动或多出的提交（git status / git log）后，下一趟合并会自动快进；'
                        f'这期间新合并的 brickyard 代码都不会生效。\n\n{f.get("output") or ""}')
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
        committed for it; a cancelled card's branch is thrown away. A conflict goes to the family as ONE
        knowledge-only card per card branch, and is not tried again until the repository's head moves."""
        if self.dry:
            return
        from . import knowtrees
        seen = set()
        for wl in sorted(self.wls) or [None]:
            pd = plan_dir_for(self.family_dir, wl) if wl else self.family_dir
            repo = kn.knowledge_repo(pd) if pd else ''
            if not repo or repo in seen:
                continue
            seen.add(repo)
            try:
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
            if prev.get('head') == head and (prev.get('status') == 'conflict'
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
            if res['status'] == 'conflict' and not prev.get('item'):
                to = os.path.basename(os.path.normpath(self.family_dir))
                ev = self.board.post('request', to if to in self.wls else 'user', 'daemon',
                                     f'[knowledge] 卡 {iid} 的知识合进知识主干时冲突'[:200],
                                     knowtrees.conflict_body(repo, iid, res['files']), refs=[iid], modify=False)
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
        except Exception as e:          # never fail a tick over this
            self.log('stale_merges_error', error=repr(e)[:200])

    def _on_branch(self, br):
        return [r for r in self.reg.instances.values() if br and (r.get('worktree') or {}).get('branch') == br]

    def _stale_marks(self):
        """A card awaiting a merge whose branch is gone and whose content is not in base (merge_landings marks it
        merged when it is, R11095-4) is dropped: nothing will land it. Should its content land later anyway,
        merge_landings still marks it merged (a drop only means "stop waiting")."""
        items = self.board.fold()
        heads = {}
        for it in items.values():
            m = it.get('merge') or {}
            age = self.now - (it.get('closed_t') or self.now)
            br = m.get('branch')
            if not awaiting_merge(it) or not m.get('repo') or not br or age < self.STALE_AGE:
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
        it beyond base is one those cards recorded (a dropped card's branch: worktree with tracked changes kept)."""
        items = self.board.fold()
        live = {(it.get('merge') or {}).get('branch') for it in items.values() if awaiting_merge(it)}
        known, cand, merged = {}, {}, {}
        for it in items.values():
            m = it.get('merge') or {}
            br = m.get('branch')
            if it.get('state') != 'done' or m.get('state') not in ('merged', 'dropped') or not br or br in live \
                    or not m.get('repo') or br == m.get('base'):
                continue
            key = (m['repo'], br)
            known.setdefault(key, []).extend(m.get('shas') or [])
            cand.setdefault(key, m.get('base') or 'HEAD')
            merged[key] = merged.get(key, True) and m['state'] == 'merged'
        heads = {}
        for (repo, br), base in cand.items():
            if repo not in heads:
                heads[repo] = mergequeue.branches(repo, run=self.git)
            if not heads[repo] or br not in heads[repo]:
                continue
            recs = self._on_branch(br)
            if any(r['state'] not in TERMINAL or r.get('merging') or (r.get('cancelled') or {}).get('hold')
                   for r in recs):
                continue
            landed = worktrees.content_in(repo, base, br, run=self.git) is True
            if not landed and not mergequeue.only_recorded(repo, base, br, known[(repo, br)], run=self.git):
                continue
            ok, msg = mergequeue.drop_branch(repo, br, run=self.git, dirty_ok=landed and merged[(repo, br)])
            if ok:
                for r in recs:
                    r['worktree_released'] = True
                self.changed = True
            self.log('stale_branch', repo=repo, branch=br, ok=ok, reason=msg)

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
        raw = read_policy_raw(self.family_dir)
        cfg = worktrees.config(self.pol, raw if isinstance(raw, dict) else {}, rec['workload']) or {}
        info = dict(wt, test=cfg.get('test'), test_timeout=cfg.get('test_timeout'))
        state, tip = mergequeue.precheck(info, run=self.git)
        m = rec.get('merge') or {}
        # R11095-4: the card this instance worked on is done and merged: what a crashed instance left uncommitted
        # is of no use and goes with the worktree (release still requires the branch's content in base)
        cards = [i for i in self.items.values() if (i.get('merge') or {}).get('branch') == wt.get('branch')]
        dirty_ok = (state == 'dirty' and bool(cards)
                    and all(i['state'] == 'done' and i['merge'].get('state') == 'merged' for i in cards))
        if dirty_ok:
            state, tip = 'nothing', mergequeue._sha(self.git, info['repo'], info['branch'])
        if state == 'nothing' and rec['state'] in ('stopped', 'failed') and m.get('kept_tip', '-') != tip:
            removed, msg = worktrees.release(wt, run=self.git, dirty_ok=dirty_ok)
            rec['worktree_released'] = removed
            self.retry_later(rec, removed, msg)
            if not removed:
                rec['merge'] = dict(m, kept_tip=tip)
            self.log('worktree', workload=rec['workload'], instance=rec['id'], ok=removed, reason=msg)
            return None
        if state != 'ready':
            return None
        if m.get('status') in mergequeue.FAILED_STATES and m.get('tip') == tip:
            return None    # failed at this tip and an item is out for it; a new commit on the branch tries again
        if m.get('status') == 'base_broken' and m.get('tip') == tip:
            # R8890: base itself failed; the branch stays queued: tried again once base moved (the fix landed)
            # or the base item is closed (an environment fix has no commit)
            # R9565: the item is posted by merge_done in this very tick, after self.items was folded: read the board
            # (else the branches went straight into the next train, R9564)
            it = self.items.get(m.get('item') or '') or self.board.fold().get(m.get('item') or '')
            if (it and it['state'] not in ('done', 'cancelled')
                    and mergequeue._sha(self.git, info['repo'], info['base']) == m.get('base_sha')):
                return None
        return dict(info, tip0=tip)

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
        commit = mergequeue._sha(self.git, repo, base)
        self.log('merge_recovered', workload=rec['workload'], instance=rec['id'], branch=info.get('branch'),
                 commit=commit)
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
                     quick_runs=res.get('quick_runs'),     # R9754-3
                     regenerated=res.get('regenerated') or None, **kw)     # R7221
            if rec['state'] in ('stopped', 'failed') and info:
                removed, msg = worktrees.release(info, run=self.git)
                rec['worktree_released'] = removed
                self.retry_later(rec, removed, msg)
                self.log('worktree', workload=rec['workload'], instance=inst, ok=removed, reason=msg)
        elif st in mergequeue.FAILED_STATES:
            title, body = mergequeue.item_text(rec, info, res, items=self.items)
            to = 'user' if st == 'merge_failed' else rec['workload']   # the main checkout's state is the user's
            # R3556: repairing a branch is work its owner was allowed (only an instance that may modify has one)
            ev = self.board.post('request', to, 'daemon', title, body, modify=True)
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
            if not d or awaiting_merge(it) != 'pending' or m.get('branch') != d.get('branch') or not m.get('repo'):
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
            out.append(({'id': 'member:' + it['id'], 'workload': it['to']}, info))
        return out

    def delivery_done(self, item_id, res):
        """R9045-2: a member's delivery came back from the train. Landed (or its change was in base already):
        the card is marked merged (its --after-merge step goes out as for any card). Rejected (no such branch on
        the remote, or its tip is not the commit handed in), a conflict with base, or failing tests: the card goes
        back to its member (reopened, still assigned to them, with a note saying why), so only their runner
        takes it again. Anything else (the remote unreachable, a sync that failed, base broken, a refused ff):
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
                new = self.board.mark_merge(item_id, 'merged')
            except Conflict:
                new = None              # merge_landings saw it first
            self.log('merged', commit=res.get('commit'), tests=res.get('tests'), train=res.get('train'),
                     remote_deleted=res.get('remote_deleted'), remote_output=res.get('remote_output'),
                     followup=new, **kw)
            return
        if st not in mergequeue.RETURNED:
            self.log('merge_skipped', reason=(res.get('output') or '')[:200], **kw)
            return
        why = delivery_return_text(it, d, res)
        try:
            self.board.drop_merge(item_id, why, 'daemon', AUTO)
            self.board.reopen(item_id)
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
        ev = self.board.post('request', rec['workload'], 'daemon', title, body, modify=True)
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
        what = f'云端没有分支 {br}：交卡前先把它推上去（只推 {br}，不推 {base}）'
    elif st == 'rejected':
        what = (f'云端 {br} 的最新提交是 {(res.get("got") or "?")[:10]}，不是交卡时写的 {sha}：'
                f'推完再交，交卡时填推上去的那个提交号')
    elif st == 'conflict':
        what = (f'{br} 变基到 {base} 时冲突（' + '、'.join(res.get('files') or ['git 没列出文件'])
                + f'）：在你的 clone 里 pull {base}、把 {br} rebase 上去解决冲突，推上去后再交卡')
    else:
        names = res.get('failed_names') or []
        what = (f'{br} 变基到 {base} 后全量测试没过（' + ('、'.join(names[:5]) or f'退出码 {res.get("returncode")}')
                + f'）：修好、推上去后再交卡')
    tail = (res.get('output') or '').strip()[-1000:]
    return (f'合并队列没合 {br}（{sha}），卡退回给 {d.get("member") or "成员"}：{what}。'
            + (f'\n输出末尾：\n```\n{tail}\n```' if tail and st != 'rejected' else ''))
