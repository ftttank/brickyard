"""R16253 (R16179-1): a finished plan's branch goes into base as a whole. Part of the merge step (core_merges.merges).

The cards of a plan land in `plan/<plan card>` (plans.py). Before each train, every such branch is looked at
(plan_candidates): once plans.status says the plan is ready and the branch holds something base does not, it joins
the train into base like any branch (rebase, tests, fast-forward, the run copy follows), from a worktree made
for that train only (plan_worktree). Afterwards:
  landed       every card's merge record says base and the commit the plan landed as (Board.land_plan), so restart
               waits are judged by it and --after-merge steps go out; the branch goes, unless an instance worktree
               still lands in it: then it is moved to the landed commit, and what comes later is the plan's next round.
  failed       one [merge] card under the plan card. Its worktree starts from base, not from the plan's branch
               (card_plan): it brings the plan's commits over, repairs them and lands them in base itself. The plan has
               landed once every commit of its branch has its counterpart in base by subject (plan_carried).
  cancelled    a cancelled plan whose branch holds merged changes goes live only if the user says so (_plan_answer).
State: registry `plans` {'<plan card>|<repo>': {merging, status, tip, fix, item, base_sha, ask}}.

`PlanSteps` is a mixin of core.Tick, like MergeSteps."""
import os

from .. import plans, rewind
from ..board import Conflict
from ..board_options import picked_option
from ..prompttext import texts
from . import mergequeue, worktrees
from .registry import TERMINAL

TEXT = texts(__file__)


def _same_path(a, b):
    return bool(a and b) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


class PlanSteps:
    PLAN_OPTIONS = [{'key': 'discard', 'label': '丢弃这些改动',
                     'desc': '删掉 plan 分支，上面已合进的改动都不上线'},
                    {'key': 'merge', 'label': '照样上线',
                     'desc': '把 plan 分支整个交给合并队列，跑完测试后合进主分支'}]

    # ------------------------------------------------------------ which plan a card works in
    def plan_entry(self, key):
        return self.reg.data.setdefault('plans', {}).setdefault(key, {})

    def card_plan(self, iid):
        """-> the plan card id whose branch card `iid` starts from and lands in, else None (base): plans.card_plan."""
        return plans.card_plan(self.items, iid)

    def plan_parent(self, info):
        """-> the plan card the [merge] card of a branch that lands in a plan's branch goes under, else None."""
        pid = (info or {}).get('plan')
        return pid if pid in self.items else None

    # ------------------------------------------------------------ into the train
    def plan_candidates(self):
        """-> [(pseudo rec `plan:<key>`, info)] of the plan branches to land in base now. What needs no train (already
        in base, a landed repair, a cancelled plan) is settled here. Goes by the branches there are, so a plan begun
        before `plan_branches` was switched off still lands."""
        out = []
        for cfg in rewind.repo_cfgs(self.pol).values():
            rc, txt = self.git(['-C', cfg['repo'], 'for-each-ref', '--format=%(refname:short)',
                                'refs/heads/' + plans.PREFIX])
            for br in txt.split() if rc == 0 else ():
                pid = plans.plan_id(br)
                if pid not in self.items:
                    continue
                key = f'{pid}|{worktrees._posix(cfg["repo"])}'
                try:
                    info = self._plan_candidate(cfg, pid, br, key)
                except Exception as e:          # never fail a tick over one plan
                    self.log('plan_error', plan=pid, branch=br, error=repr(e)[:200])
                    continue
                if info:
                    out.append((self._plan_rec(key, pid, self.items[pid], cfg, br), info))
        return out

    def _plan_rec(self, key, pid, card, cfg, br):
        """The plan as a train member. `workload` (its repair card goes there) must get worktrees of this repo: the
        plan card's, else that of the last part merged into the branch."""
        wls = [card['to']] + [it['to'] for it in reversed(self._plan_cards(cfg, br))]
        wl = next((w for w in wls if _same_path((worktrees.config(self.pol, {}, w) or {}).get('repo'), cfg['repo'])),
                  card['to'])
        return {'id': 'plan:' + key, 'workload': wl, 'name': f'plan {pid}'}

    @staticmethod
    def _plan_path(cfg, pid):
        return worktrees._posix(os.path.join(cfg['dir'], f'{os.path.basename(cfg["repo"])}-plan-{pid}'))

    def _plan_candidate(self, cfg, pid, br, key):
        repo, base, git = worktrees._posix(cfg['repo']), cfg['base'], self.git
        e = (self.reg.data.get('plans') or {}).get(key) or {}
        if e.get('merging') or any(r.get('merging') for r in self._plan_users(cfg, br)):
            return None
        tip = mergequeue._sha(git, repo, br)
        # R19512: plan_done posts the repair in the tick that looks for the next train; self.items is older than it
        fix = e.get('fix') and (self.items.get(e['fix']) or self.board.fold().get(e['fix']))
        if fix:
            m = fix.get('merge') or {}
            landed = m.get('landed') if m.get('state') == 'merged' else None
            if landed and self.plan_carried(repo, base, br):
                self.plan_landed(cfg, pid, br, key, landed)
                return None
            if fix['state'] not in ('done', 'cancelled') or m.get('state') in ('pending', 'failed'):
                return None
            if fix['state'] == 'cancelled' and tip == e.get('tip'):
                return None         # the repair was called off: held until the plan's branch changes
        if plans.status(self.items, pid)['blocking']:
            return None
        rc, n = git(['-C', repo, 'rev-list', '--count', f'{base}..{br}'])
        if rc != 0 or not tip:
            return None
        if n.strip() == '0' or worktrees.content_in(repo, base, br, run=git) is True:
            # nothing (left) to land: a train a daemon restart lost, or a branch no card has landed in
            self.plan_landed(cfg, pid, br, key, mergequeue.landed_commit(repo, base, br, run=git)
                             or mergequeue._sha(git, repo, base))
            return None
        if self.items[pid]['state'] == 'cancelled' and not self._plan_answer(cfg, pid, br, key):
            return None
        info = {'branch': br, 'base': base, 'repo': repo, 'plan': pid, 'tip0': tip, 'path': self._plan_path(cfg, pid),
                'test': cfg.get('test'), 'test_timeout': cfg.get('test_timeout')}
        if e.get('status') == 'base_broken' and e.get('tip') == tip and self.base_still_broken(e, info):
            return None
        return info

    def plan_carried(self, repo, base, br):
        """Every commit of plan branch `br` has one with its subject on `base` since they parted: the repair card
        rewrote the commits, so neither their shas nor their content can be compared."""
        rc, mb = self.git(['-C', repo, 'merge-base', base, br])
        if rc != 0:
            return False

        def subjects(ref):
            rc, out = self.git(['-C', repo, 'log', '--format=%s', f'{mb.strip()}..{ref}'])
            return set(out.splitlines()) if rc == 0 else None
        want, have = subjects(br), subjects(base)
        return want is not None and have is not None and want <= have

    def plan_worktree(self, rec, info):
        """The worktree the train rebases and tests the plan's branch in, made anew each time (nothing lands in the
        branch while its own train runs). -> info, or None when git refuses."""
        self._plan_tree_gone(info['repo'], info['path'])
        rc, out = worktrees.add(info['repo'], info['path'], [info['path'], info['branch']], self.git)
        if rc == 0:
            return info
        self.log('plan_error', plan=info['plan'], branch=info['branch'], error=out[-300:])
        return None

    def _plan_tree_gone(self, repo, path):
        if os.path.isdir(path):
            self.git(['-C', repo, 'worktree', 'remove', '--force', path])
        self.git(['-C', repo, 'worktree', 'prune'])

    def plans_recover(self, mine, elsewhere):
        """Plan trains whose process is gone (a daemon restart) are looked at afresh: landed already, or tried again.
        -> True when another live daemon process runs one."""
        other = False
        for key, e in (self.reg.data.get('plans') or {}).items():
            if not e.get('merging') or 'plan:' + key in mine:
                continue
            if elsewhere(e['merging']):
                other = True
                continue
            e.pop('merging')
            self.changed = True
        return other

    # ------------------------------------------------------------ the train's result
    def plan_done(self, key, res):
        pid, _, repo = key.partition('|')
        e = self.plan_entry(key)
        e.pop('merging', None)
        self.changed = True
        cfg = rewind.repo_cfgs(self.pol).get(os.path.normcase(os.path.normpath(repo)))
        card = self.items.get(pid) or self.board.fold().get(pid)
        if not cfg or not card:
            return
        br, st = plans.branch(pid), res.get('status')
        rec = self._plan_rec(key, pid, card, cfg, br)
        info = {'branch': br, 'base': cfg['base'], 'repo': repo, 'path': self._plan_path(cfg, pid)}
        kw = dict(workload=rec['workload'], instance=rec['id'], branch=br, status=st, plan=pid)
        self._plan_tree_gone(repo, info['path'])
        if st == 'merged':
            self.log('merged', commit=res.get('commit'), tests=res.get('tests'), train=res.get('train'),
                     suite_runs=res.get('suite_runs'), full=res.get('full'), secs=res.get('secs'), **kw)
            try:
                self.plan_landed(cfg, pid, br, key, res['commit'])
            except Exception as err:    # the train's other results still count; the next tick finds it in base
                self.log('plan_error', plan=pid, branch=br, error=repr(err)[:200])
            return
        e.update(status=st, tip=mergequeue._sha(self.git, repo, br), t=self.now)
        e.pop('fix', None)
        if st in mergequeue.FAILED_STATES:
            title, body = mergequeue.item_text(rec, info, res, items=self.items, how=self._repair_how(info))
            to = 'user' if st == 'merge_failed' else rec['workload']     # the main checkout's state is the user's
            # R16536 `carries`: its hand-in records every commit it brings over, so its merge record says when they landed
            e['fix'] = self.board.post('request', to, 'daemon', title, body, parent=pid, modify=True, carries=pid)['id']
            self.log('merge_failed', item=e['fix'], files=res.get('files'), failed=res.get('failed_names'), **kw)
        elif st == 'base_broken':
            e.update(item=self.base_broken_item(rec, info, res), base_sha=res.get('base_sha'))
            self.log('merge_base_broken', item=e['item'], failed=res.get('failed_names'), **kw)
        else:
            self.log('merge_skipped', reason=(res.get('output') or '')[:200], **kw)

    @staticmethod
    def _repair_how(info):
        br, base = info['branch'], info['base']
        return TEXT('repair.how', br=br, base=base)

    def plan_landed(self, cfg, pid, br, key, commit):
        """The plan's branch is in base as `commit`: its cards are live, the branch goes."""
        cards, follow = [], []
        for it in self._plan_cards(cfg, br):
            try:
                new = self.board.land_plan(it['id'], cfg['base'], landed=commit)
            except Conflict:
                continue
            cards.append(it['id'])
            follow += [new] if new else []
        gone = self._plan_branch_end(cfg, br, commit)
        self.reg.data.get('plans', {}).pop(key, None)
        if cards or gone:
            self.changed = True
            self.log('plan_landed', plan=pid, branch=br, commit=commit, items=cards, followups=follow or None,
                     branch_deleted=gone)

    def _plan_cards(self, cfg, br):
        return [it for it in self.board.fold().values()
                if (it.get('merge') or {}).get('base') == br and it['merge'].get('state') in ('merged', 'dropped')
                and _same_path(it['merge'].get('repo'), cfg['repo'])]

    def _plan_users(self, cfg, br):
        return [r for r in self.reg.instances.values()
                if (r.get('worktree') or {}).get('base') == br and _same_path(r['worktree'].get('repo'), cfg['repo'])
                and not r.get('worktree_released') and not r.get('worktree_to')]

    def _plan_branch_end(self, cfg, br, commit):
        """Delete plan branch `br`, or, while an instance's worktree still lands in it, move it to `commit`.
        -> True when deleted."""
        repo = cfg['repo']
        if not self._plan_users(cfg, br):
            return self.git(['-C', repo, 'branch', '-D', br])[0] == 0
        old = mergequeue._sha(self.git, repo, br)
        if old and old != commit:
            self.git(['-C', repo, 'update-ref', '-m', 'merge queue: the plan landed', f'refs/heads/{br}', commit, old])
        return False

    # ------------------------------------------------------------ a cancelled plan
    def _plan_answer(self, cfg, pid, br, key):
        """A cancelled plan whose branch holds changes: ask the user once, act on the pick. -> True: land it. No
        option picked, or the question cancelled: the branch is kept, not merged."""
        e = self.plan_entry(key)
        q = self.items.get(e.get('ask') or '') or self.board.fold().get(e.get('ask') or '')
        if not q:
            cards = [f'- {it["id"]} {it.get("title") or ""}' for it in self._plan_cards(cfg, br)]
            e['ask'] = self.board.post(
                'request', 'user', 'daemon', f'已取消的 plan {pid} 有改动还没上线：丢弃还是照样上线？'[:200],
                f'你取消了 plan {pid}「{self.items[pid].get("title") or ""}」。它的子卡已经把改动合进了 plan 分支 {br}，'
                f'但还没合进 {cfg["base"]}，所以都没有上线。已合进的卡：\n' + ('\n'.join(cards) or '（没有记录）')
                + '\n\n不回答也没关系：分支一直保留、不上线。',
                refs=[pid], options=self.PLAN_OPTIONS, recommend='discard', type='cancelled_plan')['id']
            self.changed = True
            self.log('plan_ask', plan=pid, branch=br, item=e['ask'])
            return False
        pick = picked_option(q) if q['state'] == 'done' else None
        if pick == 'discard':
            self._plan_discard(cfg, pid, br, key)
        return pick == 'merge'

    def _plan_discard(self, cfg, pid, br, key):
        tip, cards = mergequeue._sha(self.git, cfg['repo'], br), []
        for it in self._plan_cards(cfg, br):
            try:
                self.board.land_plan(it['id'], cfg['base'], reason=f'plan {pid} 已取消，用户选了丢弃它的改动')
                cards.append(it['id'])
            except Conflict:
                continue
        for r in self._plan_users(cfg, br):     # their commits are the discarded ones: released, or held for the user
            if r['state'] in TERMINAL:
                r['worktree_released'], _ = worktrees.release(r['worktree'], run=self.git)
            if not r.get('worktree_released'):
                r['cancelled'] = dict(r.get('cancelled') or {'items': [pid], 't': self.now}, hold=True)
        ok = self.git(['-C', cfg['repo'], 'branch', '-D', br])[0] == 0
        self.reg.data.get('plans', {}).pop(key, None)
        self.changed = True
        self.log('plan_discarded', plan=pid, branch=br, tip=tip, items=cards, branch_deleted=ok)
