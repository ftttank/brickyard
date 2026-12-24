"""R16253 (R16179-1): daemon/core_plans.py -- a finished plan's branch goes into base as a whole. Real git on temp
repos, the merge queue's fake suite (test_mergequeue).

Run: python -m pytest tests/test_core_plans.py
"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import gittrack  # noqa: E402
import test_mergequeue  # noqa: E402
from test_daemon import Base  # noqa: E402
from test_mergequeue import commit, git  # noqa: E402


class PlanLandingTest(Base):
    """`plan_branches` is not set here: it is on by default."""
    rows = ('| scripts | long | ai | running | 3 | | |',)
    policy = dict(Base.policy, merge_queue=True, max_concurrent_turns=3, scale_by_backlog=True)
    acts = test_mergequeue.DaemonMergeQueueTest.acts
    inst = test_mergequeue.DaemonMergeQueueTest.inst

    def setUp(self):
        super().setUp()
        self.repo = test_mergequeue.make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, repos={'scripts': [self.repo]},
                          worktrees={'scripts': {'repo': self.repo, 'test': test_mergequeue.suite_cmd(self.tmp.name)}})
        self._runner = test_mergequeue.mergequeue.RUNNER
        test_mergequeue.mergequeue.RUNNER = test_mergequeue.mergequeue.SyncRunner()
        self.master0 = self.sha('master')

    def tearDown(self):
        test_mergequeue.mergequeue.RUNNER = self._runner
        super().tearDown()

    def sha(self, ref):
        return git('-C', self.repo, 'rev-parse', ref)

    def has(self, br):
        return bool(git('-C', self.repo, 'branch', '--list', br).strip())

    def item(self, iid):
        return self.board.fold()[iid]

    def plan(self, parts=2):
        """-> (plan card, its part cards); the plan card is held by a session outside the family's workloads."""
        r1 = self.board.post('request', 'elsewhere', 'user', 'plan it', modify=False)['id']
        pid = self.board.post('request', 'elsewhere', 'user', 'Authorized: make it', refs=[r1], modify=True)['id']
        self.board.claim(pid, 'elsewhere', 'me')
        return pid, [self.board.post('request', 'scripts', 'brickyard', f'part {n}', parent=pid, modify=True)['id']
                     for n in range(parts)]

    def worker(self, iid):
        """-> (instance, worktree info) of the started instance that holds card `iid`."""
        a = self.item(iid)['instance']
        self.assertTrue(a, f'{iid} was not started')
        return a, self.inst(a)['worktree']

    def hand_in(self, iid, name, text, wait=None, note='made it', wait_args=None, **extra):
        """The worker of `iid` commits file `name` and hands the card in (`wait`: waits on that instead of done)."""
        a, wt = self.worker(iid)
        msg = f'{iid}: {name}'
        sha = commit(wt['path'], name, text, msg=msg)
        env = {'AB_WORKTREE': wt['path'], 'AB_WORKTREE_REPO': wt['repo'], 'AB_WORKTREE_BASE': wt['base'],
               'AB_WORKTREE_BRANCH': wt['branch']}
        extra = dict(extra, merge=gittrack.merge_record({wt['path']: [[sha, msg]]}, env))
        if wait:
            self.board.wait(iid, a, wait.split(','), note, sha, extra=extra, **(wait_args or {}))
        else:
            self.board.done(iid, a, 'made it', extra=extra)
        self.rt.finish(a)
        return sha

    def in_plan(self, pid, parts, text=None):
        """Every part handed in and merged into the plan's branch."""
        self.tick()
        for n, p in enumerate(parts):
            self.hand_in(p, f'p{n}.txt', text or f'{n}\n')
        self.acts(6)
        for p in parts:
            self.assertEqual((self.item(p)['merge']['state'], self.item(p)['merge']['base']), ('merged', f'plan/{pid}'))

    def test_the_parts_land_in_the_plan_branch_and_the_whole_plan_in_master(self):
        pid, (a, b) = self.plan()
        self.tick()
        self.hand_in(a, 'p0.txt', '0\n', after_merge='rebuild the exe')
        self.acts(4)
        self.assertEqual(self.item(a)['merge']['state'], 'merged')
        self.assertIsNone(self.item(a)['merge']['followup'])            # its step waits for the plan to go live
        self.hand_in(b, 'p1.txt', '1\n')
        self.acts(4)
        self.assertEqual(self.sha('master'), self.master0)
        self.assertEqual(sorted(git('-C', self.repo, 'diff', '--name-only', f'master..plan/{pid}').split()),
                         ['p0.txt', 'p1.txt'])
        commit(self.repo, 'other.txt', 'x\n')                           # master moved meanwhile: the train rebases
        self.board.done(pid, 'me', 'all parts done')
        acts = self.acts(4)
        landed = [e for e in acts if e['action'] == 'plan_landed']
        self.assertEqual([(e['plan'], sorted(e['items'])) for e in landed], [(pid, sorted([a, b]))])
        self.assertTrue(all(os.path.exists(os.path.join(self.repo, f)) for f in ('p0.txt', 'p1.txt', 'other.txt')))
        for i in (a, b):
            m = self.item(i)['merge']
            self.assertEqual((m['state'], m['base'], m['landed'], m['plan']), ('merged', 'master', self.sha('master'), pid))
        step = self.item(self.item(a)['merge']['followup'])
        self.assertIn('rebuild the exe', step['body'])
        self.assertEqual(self.reg().data.get('plans'), {})
        self.assertFalse(os.path.isdir(os.path.join(self.tmp.name, f'repo-plan-{pid}')))

    def test_one_authorization_goes_live_as_several_plans(self):
        """R16661 (R16623-1), the whole way: one card the user authorized is split into three plan cards; each has its
        own branch and lands alone; the one `--after` the first, and a card of the third that changes the same file,
        start only once the first is in master; the authorized card wakes when all are live."""
        from brickyard import plans
        from brickyard.thread_context import thread_lines

        def post(title, inst, to='elsewhere', **kw):
            return self.board.post('request', to, 'scripts', title, instance=inst, **kw)

        talk = self.board.post('request', 'elsewhere', 'user', 'plan it', modify=False)['id']
        auth = self.board.post('request', 'elsewhere', 'user', 'Authorized', refs=[talk], modify=True)['id']
        self.board.claim(auth, 'elsewhere', 'me')
        p1 = post('plan 1', 'me', refs=[talk])['id']
        p2 = post('plan 2', 'me', to='scripts', refs=[talk], after=[p1])['id']
        p3 = post('plan 3', 'me', refs=[talk])['id']
        items = self.board.fold()
        self.assertEqual([items[p]['modify'] for p in (p1, p2, p3)], [True] * 3)      # no second authorization
        self.assertEqual([plans.plan_of(items, p) for p in (p1, p2, p3)], [p1, p2, p3])
        brief = '\n'.join(thread_lines(items[auth], items)[0])
        self.assertIn(f'already split into (R16623): {p1} (open), {p2} (open), {p3} (open)', brief)
        self.board.wait(auth, 'me', [f'after:{p}' for p in (p1, p2, p3)], 'split', resume=True)
        self.board.claim(p1, 'elsewhere', 'i1')
        self.board.claim(p3, 'elsewhere', 'i3')
        a = post('a', 'i1', to='scripts', parent=p1, touches=['a.txt'])['id']
        same = post('a too', 'i1', to='scripts', parent=p1, touches=['a.txt'])['id']
        c = post('c', 'i3', to='scripts', parent=p3, touches=['a.txt'])['id']
        items = self.board.fold()
        self.assertEqual(items[same].get('folded_into'), a)                           # one plan: merged
        self.assertEqual((items[c].get('folded_into'), items[c]['after']), (None, [a]))   # two plans: one after the other

        self.tick()
        self.assertEqual(self.worker(a)[1]['base'], f'plan/{p1}')
        self.hand_in(a, 'a.txt', '1\n')
        self.acts(4)
        self.board.done(p1, 'i1', 'plan 1 made')
        self.board.settle()
        items = self.board.fold()                                                    # done, in plan/<p1>, not live
        self.assertEqual((self.sha('master'), items[p1]['state'], items[a]['merge']['state']),
                         (self.master0, 'done', 'merged'))
        self.assertEqual([(items[i]['state'], items[i].get('instance')) for i in (p2, c)], [('open', None)] * 2)
        self.assertIn(f'after:{p1} (done, live once plan {p1} lands)', items[auth]['waiting']['pending'])
        kinds = self.kinds(self.acts(6))
        self.assertIn('plan_landed', kinds)
        self.assertNotIn('start', kinds[:kinds.index('plan_landed')])
        live1 = self.sha('master')
        for iid, p in ((p2, p2), (c, p3)):                                           # started, on what plan 1 changed
            wt = self.worker(iid)[1]
            self.assertEqual(wt['base'], f'plan/{p}')
            self.assertTrue(os.path.exists(os.path.join(wt['path'], 'a.txt')))

        self.hand_in(p2, 'b.txt', '2\n')
        self.assertIn('plan_landed', self.kinds(self.acts(6)))                        # plan 2 alone: 3 is not done
        self.assertEqual(git('-C', self.repo, 'diff', '--name-only', live1, 'master').split(), ['b.txt'])
        self.assertEqual(self.item(auth)['state'], 'claimed')
        self.hand_in(c, 'a.txt', '3\n')
        self.acts(4)
        self.board.done(p3, 'i3', 'plan 3 made')
        self.assertIn('plan_landed', self.kinds(self.acts(6)))
        self.assertEqual(git('-C', self.repo, 'show', 'master:a.txt'), '3')
        self.assertFalse(any(self.has(f'plan/{p}') for p in (p1, p2, p3)))
        self.board.settle()
        self.assertEqual(self.item(auth)['state'], 'open')                           # back, to check the whole

    def test_a_part_waiting_for_the_user_holds_the_plan(self):
        pid, parts = self.plan()
        self.in_plan(pid, parts)
        q = self.board.post('request', 'user', 'scripts', 'which one?', parent=parts[0])['id']
        self.board.done(pid, 'me', 'done', force=True)
        self.assertNotIn('merge_start', self.kinds(self.acts(3)))
        self.assertEqual(self.sha('master'), self.master0)
        self.board.done(q, 'user', 'this one', force=True)
        self.assertIn('plan_landed', self.kinds(self.acts(3)))
        self.assertNotEqual(self.sha('master'), self.master0)
        self.assertFalse(self.has(f'plan/{pid}'))

    def test_a_part_waiting_on_a_restart_is_live_with_the_plan(self):
        """Neither it nor the plan card (waiting for its children) can finish before the plan lands."""
        pid, (a,) = self.plan(1)
        self.board.wait(pid, 'me', ['children'], 'waiting for the parts')
        self.tick()
        self.hand_in(a, 'p0.txt', '0\n', wait='restart:daemon')
        acts = self.acts(6)
        self.assertIn('plan_landed', self.kinds(acts))
        m = self.item(a)['merge']
        self.assertEqual((m['base'], m['landed']), ('master', self.sha('master')))

    def test_a_recheck_does_not_hold_the_plan_whose_landing_it_counts_from(self):
        """R17724 (R17235): a part waited on a restart and, after it, on a count of records. The plan waited for the
        count, and the count starts only once the plan is live: neither moved for five hours. The whole way: the plan
        lands, the restart closes the part, its count fires the recheck card."""
        pid, (a,) = self.plan(1)
        self.board.wait(pid, 'me', ['children'], 'waiting for the parts')
        self.tick()
        self.hand_in(a, 'p0.txt', '0\n', wait='restart:daemon,count:board:1',
                     note='made it\n复查: 数 zebra 卡 | 现在 0 | 预期 1 | 何时 1 张',
                     wait_args={'count_pattern': r'zebra \d', 'deadline_s': 10 * 86400})
        self.assertIn('plan_landed', self.kinds(self.acts(6)))
        self.assertEqual(self.item(a)['state'], 'claimed')               # live in master, not loaded yet
        w = self.item(a)['waiting']
        self.assertEqual((w['on'], w['recheck']['on']), (['restart:daemon'], ['count:board:1']))
        self.assertEqual(self.board.resolve_restarts('daemon', self.now, loaded=lambda it: True), 1)
        it = self.item(a)
        self.assertEqual((it['state'], it['recheck']['on'], it['recheck']['fired']), ('done', ['count:board:1'], None))
        self.assertEqual(self.item(pid)['state'], 'done')
        self.acts(2)
        self.assertIsNone(self.item(a)['recheck']['fired'])
        self.board.post('notice', 'user', 'elsewhere', 'zebra 1')
        fired = [e for e in self.acts(2) if e['action'] == 'recheck_fired']
        self.assertEqual([(e['item'], e['why']) for e in fired], [(a, 'met')])
        self.assertEqual(self.item(fired[0]['card'])['parent'], a)

    def test_a_plan_card_without_commits_comes_back_once_the_landed_plan_is_loaded(self):
        """R17142 (R16733): it waited on a restart with the plan branch's commit; the train rebased that commit away,
        and with no merge record of its own the card was never told the new one."""
        from brickyard.daemon import loaded
        pid, parts = self.plan()
        self.in_plan(pid, parts)
        tip = self.sha(f'plan/{pid}')
        wt = os.path.join(self.tmp.name, 'sum-up')
        git('-C', self.repo, 'worktree', 'add', '-q', '-b', 'sum-up', wt, f'plan/{pid}')
        env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': self.repo, 'AB_WORKTREE_BASE': f'plan/{pid}',
               'AB_WORKTREE_BRANCH': 'sum-up'}
        merge = gittrack.merge_record({}, env)
        self.assertIsNotNone(merge, 'no merge record for a card without commits on a plan branch')
        self.assertEqual((merge['base'], merge['shas'], merge['landed']), (f'plan/{pid}', [], tip))
        commit(self.repo, 'other.txt', 'x\n')                           # master moved: the train rebases the plan
        self.board.wait(pid, 'me', ['restart:daemon'], 'check it live', tip, resume=True, extra={'merge': merge})
        landed = [e for e in self.acts(6) if e['action'] == 'plan_landed']
        self.assertEqual([sorted(e['items']) for e in landed], [sorted([pid, *parts])])
        live = self.sha('master')
        self.assertNotEqual(live, tip)
        m = self.item(pid)['merge']
        self.assertEqual((m['state'], m['base'], m['landed']), ('merged', 'master', live))
        self.assertEqual(self.item(pid)['state'], 'claimed')            # not before a restart loads it

        def restarted(head):
            self.board.resolve_restarts('daemon', self.now + 10 ** 6, loaded=lambda it: loaded.card_loaded(
                it, {'head': head}, repo=self.repo))
            return self.item(pid)['state']
        self.assertEqual(restarted(self.master0), 'claimed')
        self.assertEqual(restarted(live), 'open')

    def test_a_conflict_goes_to_one_card_that_lands_the_plan_from_master(self):
        pid, (a,) = self.plan(1)
        self.in_plan(pid, [a])
        commit(self.repo, 'p0.txt', 'master\n')
        master = self.sha('master')
        self.board.done(pid, 'me', 'done')
        self.acts(3)
        fixes = [i for i in self.board.fold().values() if i['title'].startswith('[merge]')]
        self.assertEqual([(i['parent'], i['to']) for i in fixes], [(pid, 'scripts')])
        fix = fixes[0]['id']
        self.assertIn(f'cherry-pick master..plan/{pid}', fixes[0]['body'])
        self.assertEqual(self.sha('master'), master)
        self.acts(2)
        inst, wt = self.worker(fix)
        self.assertEqual((wt['base'], wt.get('plan')), ('master', None))
        # the plan's commit over again on master, with its own subject (it names the part): the repair hands it in (R16536)
        sha = commit(wt['path'], 'p0.txt', 'both\n', msg=f'{a}: p0.txt')
        env = {'AB_WORKTREE': wt['path'], 'AB_WORKTREE_REPO': wt['repo'], 'AB_WORKTREE_BASE': wt['base'],
               'AB_WORKTREE_BRANCH': wt['branch']}
        with mock.patch.dict(os.environ, env):
            extra = gittrack.at_done(dict(self.item(fix), git_base={wt['path']: master}))
            extra['merge'] = gittrack.merge_record(extra['commits'])
        self.assertEqual(extra['merge']['shas'], [sha])
        self.board.done(fix, inst, 'repaired', extra=extra)
        self.rt.finish(inst)
        acts = self.acts(5)
        self.assertIn('plan_landed', self.kinds(acts))
        self.assertEqual(git('-C', self.repo, 'show', 'master:p0.txt'), 'both')
        self.assertEqual(self.item(a)['merge']['landed'], self.sha('master'))
        self.assertFalse(self.has(f'plan/{pid}'))
        self.assertEqual(len([i for i in self.board.fold().values() if i['title'].startswith('[merge]')]), 1)

    def test_a_failed_plan_does_not_take_the_next_train_beside_its_repair(self):
        """R19512: a train longer than the cadence is followed by the next one in the tick that posts the repair card."""
        self.write_policy(**dict(self.policy, merge_cadence=0), repos={'scripts': [self.repo]},
                          worktrees={'scripts': {'repo': self.repo, 'test': test_mergequeue.suite_cmd(self.tmp.name)}})
        pid, (a,) = self.plan(1)
        self.in_plan(pid, [a])
        commit(self.repo, 'p0.txt', 'master\n')
        self.board.done(pid, 'me', 'done')
        acts = self.acts(5)
        self.assertEqual([e['action'] for e in acts if e.get('branch') == f'plan/{pid}'
                          and e['action'] in ('merge_start', 'merge_failed')], ['merge_start', 'merge_failed'])
        self.assertEqual(len([i for i in self.board.fold().values() if i['title'].startswith('[merge]')]), 1)

    def test_a_repair_that_left_a_commit_out_does_not_count_as_the_plan(self):
        pid, (a,) = self.plan(1)
        self.in_plan(pid, [a])
        commit(self.repo, 'p0.txt', 'master\n')
        self.board.done(pid, 'me', 'done')
        self.acts(5)
        fix = next(i['id'] for i in self.board.fold().values() if i['title'].startswith('[merge]'))
        self.hand_in(fix, 'unrelated.txt', 'x\n')
        acts = self.acts(5)
        self.assertNotIn('plan_landed', self.kinds(acts))
        self.assertTrue(self.has(f'plan/{pid}'))
        self.assertEqual(self.item(a)['merge']['base'], f'plan/{pid}')

    def cancelled(self):
        pid, (a,) = self.plan(1)
        self.in_plan(pid, [a])
        self.board.cancel(pid, 'user', 'not wanted')
        self.acts(3)
        asks = [i for i in self.board.fold().values() if i.get('type') == 'cancelled_plan']
        self.assertEqual([i['to'] for i in asks], ['user'])             # once
        self.assertIn(a, asks[0]['body'])
        self.assertEqual(self.sha('master'), self.master0)
        return pid, a, asks[0]['id']

    def test_a_cancelled_plan_is_thrown_away_when_the_user_says_so(self):
        pid, a, q = self.cancelled()
        self.board.done(q, 'user', 'discard', force=True)
        self.assertIn('plan_discarded', self.kinds(self.acts(2)))
        self.assertFalse(self.has(f'plan/{pid}'))
        self.assertEqual(self.item(a)['merge']['state'], 'dropped')
        self.assertEqual(self.sha('master'), self.master0)

    def test_a_cancelled_plan_still_lands_when_the_user_says_so(self):
        pid, a, q = self.cancelled()
        self.board.done(q, 'user', 'merge', force=True)
        self.assertIn('plan_landed', self.kinds(self.acts(3)))
        self.assertEqual(self.item(a)['merge']['landed'], self.sha('master'))

    def test_a_landing_the_daemon_lost_is_finished_from_git(self):
        """A restart after the fast-forward, before its result was applied."""
        pid, (a,) = self.plan(1)
        self.in_plan(pid, [a])
        git('-C', self.repo, 'merge', '-q', '--ff-only', f'plan/{pid}')
        self.board.done(pid, 'me', 'done')
        acts = self.acts(2)
        self.assertIn('plan_landed', self.kinds(acts))
        self.assertNotIn('merge_start', self.kinds(acts))
        self.assertEqual(self.item(a)['merge']['landed'], self.sha('master'))


if __name__ == '__main__':
    unittest.main()
