"""Daemon tick steps (R11632): cooperation and cloud sync -- the push thread (cloud_sync / cloud_join), the
Cooperate switch, the Funnel check and what the sync results post. Called from core_merges.MergeSteps.merges.
A mixin of core.Tick sharing its state; helpers and constants from core_lib, never from core."""
import os
import threading
import time

from . import mergequeue
from .policy import read_policy_raw
from .registry import action

_FUNNEL_STARTED, _FUNNEL_DUE = set(), set()   # R10169: families (normcase dir) checked in this process / to recheck
_INLINE_CLOUD = {}      # R10653: tests (SyncRunner): family_dir -> cloudsync.InlinePusher


class CloudSteps:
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
