"""R8198 (user, R8191): a card done on a worktree branch is "delivered, awaiting merge" until the merge queue
lands the branch; the daemon marks it merged (or failed) and posts its --after-merge step as a card under it.

Run: python -m pytest tests/test_merge_pending.py   (from the repo root)
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import gittrack  # noqa: E402
from brickyard.board import (AUTO, Board, BoardError, Conflict, awaiting_merge, card_waits, deps_done,  # noqa: E402
                             unmet_deps)
from brickyard.ui.views_tasks import _sub_status, task_stage  # noqa: E402
from test_board import Clock, ab, fields  # noqa: E402
from test_daemon import Base  # noqa: E402
import test_mergequeue  # noqa: E402
from test_mergequeue import commit, git  # noqa: E402

MERGE = {'repo': 'r', 'base': 'master', 'branch': 'brickyard/x', 'path': 'wt', 'shas': ['abc1234']}


class BoardMergeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.b = Board(os.path.join(self.tmp.name, '_board'), clock=Clock())

    def tearDown(self):
        self.tmp.cleanup()

    def done_on_branch(self, after=None):
        rid = self.b.post('request', 'w', 'user', 'rebuild the exe', modify=True)['id']
        self.b.claim(rid, 'w', 'i1')
        extra = {'merge': dict(MERGE)}
        if after:
            extra['after_merge'] = after
        self.b.done(rid, 'i1', 'changed the source', extra=extra)
        return rid

    def test_done_on_a_branch_awaits_merge_then_posts_the_step(self):
        rid = self.done_on_branch('build and replace modmanager.exe')
        it = self.b.fold()[rid]
        self.assertEqual((it['state'], awaiting_merge(it)), ('done', 'pending'))
        new = self.b.mark_merge(rid, 'merged', landed='def5678')
        items = self.b.fold()
        self.assertIsNone(awaiting_merge(items[rid]))
        self.assertEqual((items[rid]['merge']['followup'], items[rid]['merge']['landed']), (new, 'def5678'))
        card = items[new]
        self.assertEqual((card['parent'], card['to'], card['from'], card['state']), (rid, 'w', 'daemon', 'open'))
        self.assertIn('build and replace modmanager.exe', card['body'])
        self.assertTrue(card['modify'])                     # the step changes what the card was allowed to change
        with self.assertRaises(Conflict):                   # once only
            self.b.mark_merge(rid, 'merged')

    def test_failed_then_merged_and_no_step_no_card(self):
        rid = self.done_on_branch()
        self.b.mark_merge(rid, 'failed', fix='R99')
        it = self.b.fold()[rid]
        self.assertEqual((awaiting_merge(it), it['merge']['fix']), ('failed', 'R99'))
        n = len(self.b.fold())
        self.assertIsNone(self.b.mark_merge(rid, 'merged'))
        self.assertEqual(len(self.b.fold()), n)

    def test_children_wait_holds_until_the_child_is_merged(self):
        # R8973 (R8191, R8869): a child done on a branch is not finished for its parent's children/child: wait
        # until its branch is merged; a failed merge keeps holding until merged or dropped
        par = self.b.post('request', 'w', 'user', 'sum up', modify=True)['id']
        self.b.claim(par, 'w', 'p1')
        kid = self.b.post('request', 'w', 'w', 'change it', parent=par, modify=True)['id']
        self.b.wait(par, 'p1', ['children', f'child:{kid}'], 'waiting for the change')
        self.b.claim(kid, 'w', 'i1')
        self.b.done(kid, 'i1', 'changed', extra={'merge': dict(MERGE)})
        self.b.settle()
        it = self.b.fold()[par]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], [f'child:{kid} (awaiting merge)'] * 2)
        self.b.mark_merge(kid, 'failed', fix='R99')
        self.b.settle()
        it = self.b.fold()[par]
        self.assertEqual((it['state'], it['waiting']['pending']), ('claimed', [f'child:{kid} (merge failed)'] * 2))
        self.b.mark_merge(kid, 'merged')
        self.b.settle()
        self.assertEqual(self.b.fold()[par]['state'], 'done')

    def test_dropped_merge_releases_the_parent(self):
        par = self.b.post('request', 'w', 'user', 'sum up')['id']
        self.b.claim(par, 'w', 'p1')
        kid = self.b.post('request', 'w', 'w', 'change it', parent=par)['id']
        self.b.wait(par, 'p1', ['children'], 'waiting for the change')
        self.b.claim(kid, 'w', 'i1')
        self.b.done(kid, 'i1', 'changed', extra={'merge': dict(MERGE)})
        self.b.mark_merge(kid, 'failed', fix='R99')
        self.b.drop_merge(kid, 'redone elsewhere', 'w', 'i2')
        self.b.settle()
        self.assertEqual(self.b.fold()[par]['state'], 'done')

    def test_after_dependency_holds_until_merged(self):
        # R9554 (R9520/R9541): a card posted --after a card done on a branch starts only once that branch is
        # merged (R6307 had to merge the earlier branch in as its base); merge failed keeps holding it
        rid = self.done_on_branch()
        nxt = self.b.post('request', 'w', 'w', 'build on it', after=[rid])['id']
        items = self.b.fold()
        self.assertFalse(deps_done(items[nxt], items))
        self.assertEqual(unmet_deps(items[nxt], items), [rid])
        self.assertEqual(card_waits(items, items[nxt])[0]['pending'], [f'after:{rid} (awaiting merge)'])
        self.b.mark_merge(rid, 'failed', fix='R99')
        items = self.b.fold()
        self.assertEqual(card_waits(items, items[nxt])[0]['text'], f'{rid} merge failed')
        self.assertFalse(deps_done(items[nxt], items))
        self.b.mark_merge(rid, 'merged')
        items = self.b.fold()
        self.assertTrue(deps_done(items[nxt], items))
        self.assertEqual(card_waits(items, items[nxt]), [])

    def test_after_dependency_released_by_drop(self):
        rid = self.done_on_branch()
        nxt = self.b.post('request', 'w', 'w', 'build on it', after=[rid])['id']
        self.b.mark_merge(rid, 'failed', fix='R99')
        self.b.drop_merge(rid, 'redone elsewhere', 'w', 'i2')
        items = self.b.fold()
        self.assertTrue(deps_done(items[nxt], items))

    def test_after_wait_holds_until_merged(self):
        # R9554: a paused card's after: gate also waits for the merge (it goes on from the base)
        par = self.b.post('request', 'w', 'user', 'go on after it')['id']
        self.b.claim(par, 'w', 'p1')
        kid = self.b.post('request', 'w', 'w', 'change it')['id']
        self.b.wait(par, 'p1', [f'after:{kid}'], 'waiting for the change')
        self.b.claim(kid, 'w', 'i1')
        self.b.done(kid, 'i1', 'changed', extra={'merge': dict(MERGE)})
        self.b.settle()
        it = self.b.fold()[par]
        self.assertEqual((it['state'], it['waiting']['pending']), ('claimed', [f'after:{kid} (awaiting merge)']))
        self.b.mark_merge(kid, 'merged')
        self.b.settle()
        self.assertNotIn('pending', self.b.fold()[par].get('waiting') or {})

    def test_done_without_branch_is_live(self):
        rid = self.b.post('request', 'w', 'user', 'answer')['id']
        self.b.claim(rid, 'w', 'i1')
        self.b.done(rid, 'i1', 'answered')
        self.assertIsNone(awaiting_merge(self.b.fold()[rid]))
        with self.assertRaises(Conflict):
            self.b.mark_merge(rid, 'merged')

    def test_console_shows_it_in_progress(self):
        rid = self.done_on_branch()
        it = self.b.fold()[rid]
        c = {'state': 'done', 'unrouted': False, 'open_questions': 0, 'followups': [], 'waiting': None,
             'merge': awaiting_merge(it), 'unread': True, 'progress': None}
        self.assertEqual(task_stage(c), 'waiting')
        self.assertEqual(_sub_status(it), 'awaiting_merge')
        self.b.mark_merge(rid, 'merged')
        it = self.b.fold()[rid]
        self.assertEqual(task_stage(dict(c, merge=awaiting_merge(it))), 'needs_you')
        self.assertEqual(_sub_status(it), 'done')

    def test_merge_drop_clears_a_superseded_card(self):
        # R8746 (game-family R1691): merge failed, another card redid the change; `ab merge drop` is the way out
        rid = self.done_on_branch('rebuild the exe')
        self.b.mark_merge(rid, 'failed', fix='R99')
        other = self.b.post('request', 'w', 'user', 'redo it')['id']
        d = os.path.join(self.tmp.name, '_board')
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', '')
        self.assertNotEqual(rc, 0, out)
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'redone', '--by', 'R404')
        self.assertNotEqual(rc, 0, out)                       # no such superseding card
        n = len(self.b.fold())
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'redone without the stray edit', '--by', other)
        self.assertEqual(rc, 0, out)
        items = self.b.fold()
        it = items[rid]
        self.assertIsNone(awaiting_merge(it))
        self.assertEqual((it['merge']['state'], it['merge']['superseded_by'], it['merge']['fix']),
                         ('dropped', other, 'R99'))
        self.assertIn('redone without the stray edit', it['merge']['reason'])
        self.assertEqual(len(items), n)                        # no --after-merge card
        self.assertEqual(_sub_status(it), 'done')
        with self.assertRaises(Conflict):                      # a dropped card never fails again
            self.b.mark_merge(rid, 'failed', fix='R99')
        rc, out = ab(d, 'w', 'i2', 'merge', 'drop', rid, '--reason', 'again')
        self.assertNotEqual(rc, 0, out)                        # once only
        self.b.mark_merge(rid, 'merged')                       # R11095-4: a drop only means "stop waiting"
        self.assertEqual(self.b.fold()[rid]['merge']['state'], 'merged')

    def test_after_merge_with_nothing_to_merge_is_refused(self):
        d = os.path.join(self.tmp.name, '_board')
        rid = self.b.post('request', 'w', 'user', 'x')['id']
        self.b.claim(rid, 'w', 'i1')
        rc, out = ab(d, 'w', 'i1', 'done', rid, *fields(d), '--after-merge', 'publish it')
        self.assertNotEqual(rc, 0, out)
        self.assertIn('--after-merge', out)
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')


class MergeRecordTest(unittest.TestCase):
    def test_only_commits_on_the_worktree_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt, plan = os.path.join(tmp, 'wt'), os.path.join(tmp, 'plan')
            env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': 'repo', 'AB_WORKTREE_BASE': 'master',
                   'AB_WORKTREE_BRANCH': 'ab/1'}
            self.assertIsNone(gittrack.merge_record({plan: [['p1', 'R1: knowledge']]}, env))
            m = gittrack.merge_record({plan: [['p1', 's']], wt: [['a1', 's'], ['a2', 's']]}, env)
            self.assertEqual(m, {'repo': 'repo', 'base': 'master', 'branch': 'ab/1', 'path': wt, 'shas': ['a1', 'a2']})
            self.assertIsNone(gittrack.merge_record({wt: [['a1', 's']]}, {}))


class DaemonMergeLandingTest(Base):
    """The merge queue's set-up (not its tests: they run in test_mergequeue); here only the landing marks."""
    _q = test_mergequeue.DaemonMergeQueueTest      # module attribute, so this file does not collect its tests
    policy, inst, started, acts = _q.policy, _q.inst, _q.started, _q.acts

    def setUp(self):
        Base.setUp(self)
        self.repo = test_mergequeue.make_repo(os.path.join(self.tmp.name, 'repo'))
        self.write_policy(**self.policy, repos={'scripts': [self.repo]},
                          worktrees={'scripts': {'repo': self.repo,
                                                 'test': test_mergequeue.suite_cmd(self.tmp.name)}})
        self._runner = test_mergequeue.mergequeue.RUNNER
        test_mergequeue.mergequeue.RUNNER = test_mergequeue.mergequeue.SyncRunner()

    def tearDown(self):
        test_mergequeue.mergequeue.RUNNER = self._runner
        try:
            git('-C', self.repo, 'worktree', 'prune')
        except Exception:
            pass
        Base.tearDown(self)

    def done_on_branch(self, a, wt, after=None):
        rid = self.board.post('request', 'scripts', 'user', 'change b', modify=True)['id']
        self.board.claim(rid, 'scripts', a)
        tip = commit(wt, 'b.txt', 'b\n', msg=f'{rid}: change b')
        w = self.inst(a)['worktree']
        env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': w['repo'], 'AB_WORKTREE_BASE': w['base'],
               'AB_WORKTREE_BRANCH': w['branch']}
        extra = {'merge': gittrack.merge_record({wt: [[tip, 'change b']]}, env)}
        if after:
            extra['after_merge'] = after
        self.board.done(rid, a, 'changed b', extra=extra)
        return rid

    def test_landing_marks_merged_and_posts_the_step(self):
        a, wt = self.started()
        rid = self.done_on_branch(a, wt, 'rebuild the exe')
        self.rt.finish(a)
        self.assertEqual(awaiting_merge(self.board.fold()[rid]), 'pending')
        acts = self.acts(3)
        self.assertIn('merged', self.kinds(acts))
        self.assertIn('merge_landed', self.kinds(acts))
        it = self.board.fold()[rid]
        self.assertEqual(it['merge']['state'], 'merged')
        # R12135: the commit master holds for it, written with 'merged'
        self.assertEqual(it['merge']['landed'], git('-C', self.repo, 'rev-parse', 'master'))
        card = self.board.fold()[it['merge']['followup']]
        self.assertEqual(card['parent'], rid)
        self.assertEqual(self.kinds(self.acts(2)).count('merge_landed'), 0)     # once

    def test_head_thread_view_plans_the_landing(self):
        # R12206: the run loop plans merge_landings on head_view's read-only view; it lacked reg.data (deliveries,
        # R12135), so every plan failed with AttributeError and no card was marked merged
        from brickyard.daemon import core, headclock
        a, wt = self.started()
        rid = self.done_on_branch(a, wt)
        git('-C', self.repo, 'merge', '--ff-only', self.inst(a)['worktree']['branch'])
        t = core.Tick(self.fam, self.rt, now=self.now)
        p = headclock.plan_merge_landings(t.head_view()())
        self.assertEqual([(k, iid) for k, iid, _, _ in p['marks']], [('merged', rid)])

    def test_recorded_merge_commit_does_not_block_landing(self):
        # R9551 (R9510 point 2, R6387): the card merged a sibling branch in as its base; the train's rebase drops
        # that merge commit and no twin matches it, yet the card's work landed: it is merged, not failed
        a, wt = self.started()
        w = self.inst(a)['worktree']
        side = os.path.join(self.tmp.name, 'side')
        git('-C', self.repo, 'worktree', 'add', '-b', 'side', side, 'master')
        commit(side, 'c.txt', 'c\n', msg='sibling work')
        git('-C', wt, 'merge', '--no-ff', '-m', 'merge sibling', 'side')
        mc = git('-C', wt, 'rev-parse', 'HEAD')
        rid = self.board.post('request', 'scripts', 'user', 'change b', modify=True)['id']
        self.board.claim(rid, 'scripts', a)
        tip = commit(wt, 'b.txt', 'b\n', msg=f'{rid}: change b')
        env = {'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': w['repo'], 'AB_WORKTREE_BASE': w['base'],
               'AB_WORKTREE_BRANCH': w['branch']}
        rec = gittrack.merge_record({wt: [[mc, 'merge sibling'], [tip, 'change b']]}, env)
        self.board.done(rid, a, 'changed b', extra={'merge': rec})
        self.rt.finish(a)
        self.acts(3)
        it = self.board.fold()[rid]
        self.assertEqual(it['merge']['state'], 'merged', self.kinds(self.acts(0)))

    def test_conflict_marks_failed_with_the_repair_item(self):
        a, wt = self.started()
        commit(self.repo, 'b.txt', 'master side\n')
        rid = self.done_on_branch(a, wt)
        self.rt.finish(a)
        self.acts(4)
        it = self.board.fold()[rid]
        self.assertEqual(awaiting_merge(it), 'failed')
        self.assertEqual(it['merge']['fix'], self.inst(a)['merge']['item'])
        self.assertEqual(git('-C', self.repo, 'log', '--format=%s', '-1', 'master'), 'edit b.txt')

    def test_cancelled_repair_drops_the_merge(self):
        # R8746 B, R16438: cancelling the repair card gives the merge up, with no step of the daemon in between
        a, wt = self.started()
        commit(self.repo, 'b.txt', 'master side\n')
        rid = self.done_on_branch(a, wt)
        self.rt.finish(a)
        self.acts(4)
        fix = self.board.fold()[rid]['merge']['fix']
        self.board.cancel(fix, AUTO, 'redone elsewhere')
        it = self.board.fold()[rid]
        self.assertIsNone(awaiting_merge(it))
        self.assertEqual(it['merge']['state'], 'dropped')
        self.assertIn(fix, it['merge']['reason'])

    # ---- R16438: the repair card is tagged with the card it repairs; both have one merge record (board_repair)
    def failed(self, wait=False, live_owner=False):
        """A card whose merge failed on a conflict -> (card, its instance, its worktree, its commit, repair card).
        `wait`: it waits on restart:daemon instead of done; `live_owner`: its instance keeps its worktree."""
        if live_owner:
            self.write_spec('| scripts | long | ai | running | 2 | | |')
        a, wt = self.started()
        commit(self.repo, 'b.txt', 'master side\n')
        rid = self.board.post('request', 'scripts', 'user', 'change b', modify=True)['id']
        self.board.claim(rid, 'scripts', a)
        sha = commit(wt, 'b.txt', 'branch side\n', msg=f'{rid}: edit b.txt')
        extra = {'merge': {'repo': self.repo, 'base': 'master', 'branch': self.inst(a)['worktree']['branch'],
                           'path': wt, 'shas': [sha]}}
        if wait:
            self.board.wait(rid, a, ['restart:daemon'], 'changed b', sha, extra=extra)
        else:
            self.board.done(rid, a, 'changed b', extra=extra)
        self.rt.finish(a)
        for _ in range(6):
            if self.board.fold()[rid]['merge'].get('fix'):
                break
            self.tick()
        fix = self.board.fold()[rid]['merge']['fix']
        self.assertEqual(self.board.fold()[fix]['repairs'], [rid])
        if live_owner:
            reg = self.reg()
            reg.data['instances'][a]['worktree_to'] = 'still-held'
            reg.save()
        return rid, a, wt, sha, fix

    def repairer(self, fix):
        """-> (the instance the daemon started on repair card `fix`, its worktree info)."""
        for _ in range(4):
            if self.board.fold()[fix].get('instance'):
                break
            self.tick()
        f = self.board.fold()[fix]['instance']
        return f, self.inst(f)['worktree']

    def hand_in(self, fix, f, w):
        """`ab done` of the repair card, as its instance runs it (gittrack in its worktree)."""
        env = {'AB_WORKTREE': w['path'], 'AB_WORKTREE_REPO': w['repo'], 'AB_WORKTREE_BASE': w['base'],
               'AB_WORKTREE_BRANCH': w['branch']}
        with mock.patch.dict(os.environ, env):
            extra = gittrack.at_done(dict(self.board.fold()[fix], git_base={w['path']: 'HEAD'}))
            extra['merge'] = gittrack.merge_record(extra.get('commits'), repair=True)
        self.board.done(fix, f, 'repaired', extra=extra)
        self.rt.finish(f)

    def resolve(self, w, text='both sides\n'):
        import subprocess
        subprocess.run(['git', '-C', w['path'], 'rebase', 'master'], capture_output=True)
        with open(os.path.join(w['path'], 'b.txt'), 'w', encoding='utf-8') as fh:
            fh.write(text)
        git('-C', w['path'], 'add', 'b.txt')
        git('-C', w['path'], '-c', 'core.editor=true', 'rebase', '--continue')

    def both_landed(self, *ids):
        head = git('-C', self.repo, 'rev-parse', 'master')
        items = self.board.fold()
        self.assertEqual([(items[i]['merge']['state'], items[i]['merge'].get('landed')) for i in ids],
                         [('merged', head)] * len(ids))
        return head

    def test_repair_in_the_failed_worktree_lands_both_cards_as_one_commit(self):
        """R16144: its content was seen in base before the repair's record was read: merged, no commit, and its restart
        wait could never be judged. R14812 / R14954: the repair rewrote the change, so content never matched."""
        from brickyard.daemon.loaded import restart_target
        rid, a, wt, sha, fix = self.failed(wait=True)
        f, w = self.repairer(fix)
        self.resolve(w, 'rewritten\n')
        self.hand_in(fix, f, w)
        items = self.board.fold()
        self.assertEqual([items[i]['merge']['state'] for i in (rid, fix)], ['pending', 'pending'])
        self.assertEqual(items[rid]['merge']['shas'], items[fix]['merge']['shas'])
        self.acts(4)
        head = self.both_landed(rid, fix)
        self.assertEqual(restart_target(self.board.fold()[rid]), ('landed', [head]))

    def test_repair_while_the_owner_lives_starts_from_the_failed_branch(self):
        """R16035 / R16044: the repair's own worktree came from base and the repair copied the commits by hand, so its
        hand-in recorded nothing. Now its branch starts from the failed one, and goes with it once landed."""
        rid, a, wt, sha, fix = self.failed(wait=True, live_owner=True)
        f, w = self.repairer(fix)
        self.assertNotEqual(os.path.normcase(os.path.abspath(w['path'])), os.path.normcase(os.path.abspath(wt)))
        self.assertEqual(git('-C', w['path'], 'rev-parse', 'HEAD'), sha)
        self.assertEqual(w['base'], 'master')
        self.resolve(w)
        self.hand_in(fix, f, w)
        self.acts(4)
        self.both_landed(rid, fix)
        self.assertEqual(git('-C', self.repo, 'show', 'master:b.txt'), 'both sides')
        self.assertEqual([h['shas'] for h in self.board.fold()[rid]['merge']['was']], [[sha]])

    def test_repair_waiting_on_a_question_is_not_handed_in(self):
        rid, a, wt, sha, fix = self.failed(live_owner=True)
        f, w = self.repairer(fix)
        q = self.board.post('request', 'user', 'scripts', 'which side?', instance=f)['id']
        self.board.wait(fix, f, [f'after:{q}'], 'asked')
        self.rt.finish(f)
        acts = self.acts(4)
        self.assertNotIn('merge_start', self.kinds(acts))        # its branch is still the failed one
        self.assertEqual(self.board.fold()[rid]['merge']['state'], 'failed')

    def test_failed_repair_is_repaired_under_the_first_card(self):
        rid, a, wt, sha, fix = self.failed()
        f, w = self.repairer(fix)
        self.resolve(w)
        commit(self.repo, 'b.txt', 'master moved again\n')
        self.hand_in(fix, f, w)
        self.acts(5)
        items = self.board.fold()
        fix2 = items[rid]['merge']['fix']
        self.assertNotEqual(fix2, fix)
        self.assertEqual((items[fix]['merge']['fix'], items[fix2]['repairs']), (fix2, [rid]))
        self.assertEqual([items[i]['merge']['state'] for i in (rid, fix)], ['failed', 'failed'])
        f2, w2 = self.repairer(fix2)
        self.resolve(w2, 'third time\n')
        self.hand_in(fix2, f2, w2)
        self.acts(4)
        self.both_landed(rid, fix2)
        self.assertEqual(self.board.fold()[fix]['merge']['state'], 'merged')

    def test_repair_with_nothing_left_to_merge_lands_the_card_at_base(self):
        rid, a, wt, sha, fix = self.failed(wait=True)
        commit(self.repo, 'b.txt', 'branch side\n', msg='another card did the same')
        self.acts(1)
        self.assertEqual(self.board.fold()[rid]['merge']['state'], 'failed')      # its repair card decides
        f, w = self.repairer(fix)
        git('-C', w['path'], 'reset', '-q', '--hard', 'master')           # rebase --skip: nothing of it is left
        self.hand_in(fix, f, w)
        self.acts(2)
        self.both_landed(rid, fix)

    def test_repair_lands_the_card_and_its_step_once(self):
        """R15023 (R14954 cause 1): a parent waiting on the card is freed by the repair's landing."""
        par = self.board.post('request', 'user', 'user', 'sum up')['id']
        rid, a, wt, sha, fix = self.failed()
        f, w = self.repairer(fix)
        nxt = self.board.post('request', 'user', 'scripts', 'look at it', after=[rid], parent=par)['id']
        items = self.board.fold()
        self.assertEqual(unmet_deps(items[nxt], items), [rid])
        self.resolve(w)
        self.hand_in(fix, f, w)
        self.acts(4)
        items = self.board.fold()
        self.assertEqual(unmet_deps(items[nxt], items), [])

    def test_tag_read_from_a_log_without_it(self):
        """A card posted before the field: the failed mark names its repair, so it is tagged there; and the commit
        its repair landed as is the card's, also when the card was marked merged without one (R16144)."""
        rid = self.board.post('request', 'w', 'user', 'x')['id']
        self.board.claim(rid, 'w', 'i1')
        self.board.done(rid, 'i1', 'x', extra={'merge': dict(MERGE)})
        fix = self.board.post('request', 'w', 'daemon', '[merge] x')['id']
        self.board.mark_merge(rid, 'failed', fix=fix)
        self.assertEqual(self.board.fold()[fix]['repairs'], [rid])
        self.board.claim(fix, 'w', 'i2')
        self.board.mark_merge(rid, 'merged')
        self.board.done(fix, 'i2', 'y', extra={'merge': dict(MERGE, branch='brickyard/y')})
        self.board.mark_merge(fix, 'merged', landed='c0ffee1')
        self.assertEqual(self.board.fold()[rid]['merge']['landed'], 'c0ffee1')
        with self.assertRaises(BoardError):
            self.board.assign(fix, 'someone', 'user')

    def test_failed_card_without_a_live_repair_landed_by_another_counts_merged(self):
        # R15490 (R15470-3): its repair card closed without a branch, then another card landed the same change on
        # master (another sha and subject): landed by base's content (R11095-4), whoever landed it. A rewritten
        # change is not in base's content; only `ab merge drop --by <card>` says so.
        rid, a, wt, sha, fix = self.failed()
        f, w = self.repairer(fix)
        self.board.done(fix, f, 'no branch')
        git('-C', self.repo, 'merge', '-q', '-X', 'theirs', '-m', 'another card took it', sha)
        self.acts(1)
        it = self.board.fold()[rid]
        self.assertEqual((awaiting_merge(it), it['merge']['state']), (None, 'merged'))

    # ---- R9806 (R9754-1): stale awaiting-merge records settle by themselves; given-up branches go
    def side_card(self, msg_of=lambda rid: f'{rid}: change c', branch='stale'):
        """A card done on branch `branch` (one commit on c.txt) that no instance holds or merges."""
        side = os.path.join(self.tmp.name, branch)
        git('-C', self.repo, 'worktree', 'add', '-q', '-b', branch, side, 'master')
        rid = self.board.post('request', 'scripts', 'user', 'change c', modify=True)['id']
        self.board.claim(rid, 'scripts', 'gone1')
        sha = commit(side, 'c.txt', 'c\n', msg=msg_of(rid))
        rec = {'repo': self.repo, 'base': 'master', 'branch': branch, 'path': side, 'shas': [sha]}
        self.board.done(rid, 'gone1', 'changed c', extra={'merge': rec})
        return rid, side, sha

    def stale_tick(self, s):
        return self.tick(advance=s)

    def test_content_on_base_under_another_subject_counts_merged_and_branch_goes(self):
        """R11095-4: one rule, by content: merged as soon as it is in base; the branch goes with its worktree,
        uncommitted changes a crashed instance left included (its card is merged)."""
        rid, side, sha = self.side_card()
        git('-C', self.repo, 'cherry-pick', sha)
        git('-C', self.repo, 'commit', '-q', '--amend', '-m', 'someone else took it')     # another sha and subject
        with open(os.path.join(side, 'c.txt'), 'w', encoding='utf-8') as fh:
            fh.write('left uncommitted by a crashed instance\n')
        acts = self.tick() + self.stale_tick(1300)
        it = self.board.fold()[rid]
        self.assertEqual(it['merge']['state'], 'merged')
        self.assertIn('stale_branch', self.kinds(acts))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'stale'), '')
        self.assertFalse(os.path.isdir(side))

    def test_branch_of_a_card_merged_with_landed_goes_though_base_changed_its_lines_again(self):
        """R12137: the card is merged with the commit it landed as; base then changed the same line, so merging the
        branch would no longer be a no-op (content_in False: the branch was kept for good). The landed record
        decides: every commit beyond base is one the card recorded, so the branch goes."""
        rid, side, sha = self.side_card()
        commit(self.repo, 'm.txt', 'master moved on\n')
        git('-C', self.repo, 'cherry-pick', sha)                                   # it landed as another sha
        landed = git('-C', self.repo, 'rev-parse', 'HEAD')
        self.assertNotEqual(landed, sha)
        commit(self.repo, 'c.txt', 'changed again\n', msg='a later card')
        self.board.mark_merge(rid, 'merged', landed=landed)
        from brickyard.daemon import worktrees
        self.assertFalse(worktrees.content_in(self.repo, 'master', 'stale'))
        acts = self.stale_tick(1300)
        self.assertIn('stale_branch', self.kinds(acts))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'stale'), '')

    def on_a_sibling(self, branch):
        """A side card whose branch has a sibling card's commit below its own (merged in before it began); base then
        got both and changed the same lines again: neither every commit recorded nor content_in. -> (id, folder)"""
        side = os.path.join(self.tmp.name, branch)
        git('-C', self.repo, 'worktree', 'add', '-q', '-b', branch, side, 'master')
        commit(side, f'{branch}-sib.txt', 'sibling\n', msg='R1: a sibling card')
        rid = self.board.post('request', 'scripts', 'user', 'change c', modify=True)['id']
        self.board.claim(rid, 'scripts', 'gone1')
        sha = commit(side, f'{branch}.txt', 'c\n', msg=f'{rid}: change c')
        self.board.done(rid, 'gone1', 'changed c', extra={'merge': {
            'repo': self.repo, 'base': 'master', 'branch': branch, 'path': side, 'shas': [sha]}})
        commit(self.repo, f'{branch}-sib.txt', 'changed again\n', msg='both landed, then a later card')
        from brickyard.daemon import mergequeue, worktrees
        self.assertFalse(mergequeue.only_recorded(self.repo, 'master', branch, [sha]))
        self.assertFalse(worktrees.content_in(self.repo, 'master', branch))
        return rid, side

    def test_merged_cards_branch_goes_with_a_siblings_commit_below_its_own(self):
        """R19654-3: the tip is the commit the merged card handed in, so the whole branch landed. Not when somebody
        committed on it since, nor when the card was dropped (the sibling's commit landed with nobody then)."""
        gone, d1 = self.on_a_sibling('gone')
        more, d2 = self.on_a_sibling('more')
        dropped, d3 = self.on_a_sibling('dropped')
        commit(d2, 'e.txt', 'more\n', msg='work nobody recorded')
        head = git('-C', self.repo, 'rev-parse', 'master')
        for rid in (gone, more):
            self.board.mark_merge(rid, 'merged', landed=head)
        self.board.drop_merge(dropped, 'given up by hand', 'user', 'user')
        acts = self.stale_tick(1300)
        self.assertIn('stale_branch', self.kinds(acts))
        self.assertEqual([os.path.isdir(d) for d in (d1, d2, d3)], [False, True, True])
        self.assertEqual([bool(git('-C', self.repo, 'branch', '--list', b)) for b in ('gone', 'more', 'dropped')],
                         [False, True, True])

    def test_other_content_under_its_id_does_not_count_but_a_dropped_card_turns_merged(self):
        """R11095-4: no item-id or patch-id rule: a commit that names the card but changes other things leaves it
        awaiting; a dropped card is judged by the same rule and turns merged once its content lands."""
        rid, side, sha = self.side_card()
        commit(self.repo, 'd.txt', 'redone\n', msg=f'{rid}: redo it another way')
        acts = self.stale_tick(1300)
        self.assertEqual(awaiting_merge(self.board.fold()[rid]), 'pending', self.kinds(acts))
        self.board.drop_merge(rid, 'given up by hand', 'user', 'user')
        git('-C', self.repo, 'merge', '-q', '--no-edit', 'stale')                       # lands after all
        self.tick()
        self.assertEqual(self.board.fold()[rid]['merge']['state'], 'merged')

    def test_gone_branch_is_dropped_and_other_work_keeps_a_branch(self):
        rid, side, sha = self.side_card()
        git('-C', self.repo, 'worktree', 'remove', '--force', side)
        git('-C', self.repo, 'branch', '-D', 'stale')
        rid2, side2, _ = self.side_card(branch='keep')
        commit(side2, 'e.txt', 'more\n', msg='work nobody recorded')
        self.board.drop_merge(rid2, 'given up by hand', 'user', 'user')
        acts = self.stale_tick(1300)
        it = self.board.fold()[rid]
        self.assertEqual(it['merge']['state'], 'dropped', self.kinds(acts))
        self.assertIn('已不存在', it['merge']['reason'])
        self.assertNotEqual(git('-C', self.repo, 'branch', '--list', 'keep'), '')  # an unrecorded commit on it
        self.assertTrue(os.path.isdir(side2))

    def test_stale_branch_leaves_an_empty_shell_unreleased(self):
        """R15942 (R15920 A): Windows' Permission denied left the merged instance's worktree an empty folder git no
        longer lists, still in use while release_retries tries; _stale_branches then deletes the branch only.
        The record stays unreleased while the folder is there, so the retries (drop_shell) take it later."""
        from unittest import mock
        from brickyard.daemon import worktrees
        a, wt = self.started()
        rid = self.done_on_branch(a, wt)
        br = self.inst(a)['worktree']['branch']
        git('-C', self.repo, 'merge', '-q', '--no-edit', br)              # its content is in master
        git('-C', self.repo, 'worktree', 'remove', '--force', wt)
        os.mkdir(wt)                                                       # the empty shell
        busy = mock.patch.object(worktrees.os, 'rmdir', side_effect=PermissionError(32, 'in use'))
        with busy:
            self.rt.finish(a)
            acts = self.acts(2) + self.stale_tick(1300)
        self.assertIn('stale_branch', self.kinds(acts))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', br), '')   # the branch went
        self.assertTrue(os.path.isdir(wt))
        rec = self.inst(a)
        self.assertIs(rec['worktree_released'], False, rec)
        self.assertLess((rec.get('release_retry') or {}).get('n', 0), 5, rec)
        self.stale_tick(70)                                                # the folder is free now: the retry
        self.assertFalse(os.path.isdir(wt))
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertEqual(self.board.fold()[rid]['state'], 'done')

    # ---- R12496: a worktree the daemon made but whose instance record a failed tick never saved
    def orphan(self, short, name=None):
        """A worktree named as the daemon names one for `scripts` (repo-wt-<short>, scripts/<short>), no record."""
        path = os.path.join(self.tmp.name, name or f'repo-wt-{short}')
        git('-C', self.repo, 'worktree', 'add', '-q', '-b', f'scripts/{short}', path, 'master')
        return path

    def test_orphan_worktree_clean_and_in_base_goes(self):
        path = self.orphan('0123abcd')
        acts = self.stale_tick(1300)
        self.assertIn('orphan_worktree', self.kinds(acts))
        self.assertFalse(os.path.isdir(path))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'scripts/0123abcd'), '')

    def test_orphan_worktree_locked_by_a_killed_add_goes_another_lock_stays(self):
        """R19654-4: git removes a locked worktree only with --force twice."""
        half, held = self.orphan('66666666'), self.orphan('77777777')
        git('-C', self.repo, 'worktree', 'lock', '--reason', 'initializing', half)
        git('-C', self.repo, 'worktree', 'lock', '--reason', 'mine', held)
        self.stale_tick(1300)
        self.assertFalse(os.path.isdir(half))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', 'scripts/66666666'), '')
        self.assertTrue(os.path.isdir(held))

    def test_empty_own_worktree_folder_goes(self):
        own = os.path.join(self.tmp.name, 'own-wt')
        os.makedirs(own)
        self.write_policy(**self.policy, repos={'scripts': [self.repo]},
                          worktrees={'scripts': {'repo': self.repo, 'dir': own}})
        self.assertIn('worktree_dir_removed', self.kinds(self.stale_tick(1300)))
        self.assertFalse(os.path.isdir(own))

    def test_orphan_worktree_with_work_young_or_named_otherwise_stays(self):
        dirty = self.orphan('11111111')
        with open(os.path.join(dirty, 'new.txt'), 'w', encoding='utf-8') as fh:
            fh.write('untracked work\n')
        ahead = self.orphan('22222222')
        commit(ahead, 'x.txt', 'x\n', msg='a commit not in master')
        young = self.orphan('33333333')
        other = self.orphan('44444444', name='someone-else-55555555')     # not the configured folder name
        self.now += 1300
        os.utime(young, (self.now, self.now))
        acts = self.tick(advance=0)
        self.assertNotIn('orphan_worktree', self.kinds(acts))
        for p in (dirty, ahead, young, other):
            self.assertTrue(os.path.isdir(p), p)


class MergeHoldTest(unittest.TestCase):
    """R9806: a card held 2h+ by an awaiting-merge card (console red line, naming it)."""

    def test_after_and_child_holds(self):
        from brickyard.board import merge_holds
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = Clock()
        b = Board(os.path.join(tmp.name, '_board'), clock=clock)
        dep = b.post('request', 'w', 'user', 'first', modify=True)['id']
        b.claim(dep, 'w', 'i1')
        b.done(dep, 'i1', 'did', extra={'merge': dict(MERGE)})
        nxt = b.post('request', 'w', 'user', 'second', after=[dep])['id']
        items = b.fold()
        t = items[dep]['closed_t']
        self.assertEqual(merge_holds(items, items[nxt], t + 3600), [])
        self.assertEqual([h['id'] for h in merge_holds(items, items[nxt], t + 7300)], [dep])
        b.mark_merge(dep, 'merged')
        items = b.fold()
        self.assertEqual(merge_holds(items, items[nxt], t + 9000), [])



if __name__ == '__main__':
    unittest.main()
