"""R8198 (user, R8191): a card done on a worktree branch is "delivered, awaiting merge" until the merge queue
lands the branch; the daemon marks it merged (or failed) and posts its --after-merge step as a card under it.

Run: python -m pytest tests/test_merge_pending.py   (from the repo root)
"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import gittrack  # noqa: E402
from brickyard.board import (Board, Conflict, awaiting_merge, card_waits, deps_done,  # noqa: E402
                             unmet_deps)
from brickyard.daemon import clocks, headclock, treedrop, worktrees  # noqa: E402
from brickyard.daemon.core import tick  # noqa: E402
from test_board import Clock  # noqa: E402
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

    def test_a_train_of_cards_is_marked_in_one_write(self):
        # R20694 (R21316 A): 22 cards marked one by one took 104 s, each write replaying and rendering the board
        a, b, step, bad = (self.done_on_branch(x) for x in (None, None, 'restart it', None))
        gone = self.done_on_branch()
        self.b.mark_merge(gone, 'merged')
        with mock.patch('brickyard.view.render_md') as render:
            got = self.b.mark_merges([[a, 'merged', 'c1'], [b, 'merged', None], [bad, 'failed', 'R99'],
                                      [gone, 'merged', 'c1'], [a, 'merged', 'c2']])
            self.assertEqual(render.call_count, 1)
        self.assertEqual(got, {a: None, b: None, bad: None})        # not the one marked before, `a` once
        got = self.b.mark_merges([[step, 'merged', 'c1'], [bad, 'failed', 'R98']])
        items = self.b.fold()
        self.assertEqual(list(got), [step])                         # a failed one is not marked failed again
        self.assertEqual((items[got[step]]['parent'], items[step]['merge']['followup']), (step, got[step]))
        self.assertEqual([(items[i]['merge']['state'], items[i]['merge'].get('landed')) for i in (a, b, step, bad)],
                         [('merged', 'c1'), ('merged', None), ('merged', 'c1'), ('failed', None)])
        self.assertEqual(items[bad]['merge']['fix'], 'R99')
        seqs = [e['seq'] for e in self.b.events()]
        self.assertEqual(seqs, sorted(set(seqs)))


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

    # ---- R20694 (R21316 A): in the run loop merged worktrees are removed in a thread, not in the tick
    def gated(self):
        self.now += 60
        return tick(self.fam, self.rt, now=self.now, gated=True)

    cut_off = False

    def merged_behind(self):
        """-> (instance, worktree, the event that lets its removal go on) after the gated tick that applied its
        merge, the removal still running."""
        a, wt = self.started()
        rid = self.done_on_branch(a, wt)
        self.rt.finish(a)
        self.assertIn('merge_start', self.kinds(self.tick()))
        go, real = threading.Event(), worktrees.release
        self.addCleanup(go.set)

        def slow(*args, **kw):
            self.assertTrue(go.wait(30))
            return (False, 'cut off') if self.cut_off else real(*args, **kw)
        patch = mock.patch.object(worktrees, 'release', slow)
        patch.start()
        self.addCleanup(patch.stop)
        acts = self.gated()                     # would hang 30 s with the removal in the tick
        self.assertIn('merged', self.kinds(acts))
        self.assertNotIn('worktree', self.kinds(acts))
        self.assertTrue(headclock.join(self.fam))
        self.assertIn('merge_landed', self.kinds(self.gated()))     # the card does not wait for the removal
        self.assertEqual(self.board.fold()[rid]['merge']['state'], 'merged')
        self.assertTrue(os.path.isdir(wt))
        self.assertIsNot(self.inst(a).get('worktree_released'), True)
        self.assertIn('releasing', self.inst(a))
        return a, wt, go

    def test_a_merged_worktree_is_removed_beside_the_tick(self):
        a, wt, go = self.merged_behind()
        base = clocks.wake_base(self.fam, clocks.head_token(self.fam))
        go.set()
        self.assertTrue(treedrop.join(self.fam))
        self.assertNotEqual(clocks.wake_token(self.fam), base)       # its end wakes the run loop
        acts = [e for e in self.gated() if e['action'] == 'worktree']
        self.assertEqual([(e['instance'], e['ok']) for e in acts], [(a, True)])
        rec = self.inst(a)
        self.assertIs(rec['worktree_released'], True)
        self.assertNotIn('releasing', rec)
        self.assertFalse(os.path.exists(wt))
        self.assertEqual(git('-C', self.repo, 'branch', '--list', rec['worktree']['branch']), '')

    def test_a_removal_the_daemon_stopped_before_is_taken_up_again(self):
        a, wt, go = self.merged_behind()
        self.cut_off = True                     # the process ends before the removal did anything ...
        go.set()
        self.assertTrue(treedrop.join(self.fam))
        treedrop._JOBS.clear()                  # ... and the next one knows only the record
        clocks.STATE.clear()
        self.cut_off = False
        self.gated()
        self.assertTrue(treedrop.join(self.fam))
        self.gated()
        self.assertIs(self.inst(a)['worktree_released'], True)
        self.assertFalse(os.path.exists(wt))

    # ---- R12496: a worktree the daemon made but whose instance record a failed tick never saved
    def orphan(self, short, name=None):
        """A worktree named as the daemon names one for `scripts` (repo-wt-<short>, scripts/<short>), no record."""
        path = os.path.join(self.tmp.name, name or f'repo-wt-{short}')
        git('-C', self.repo, 'worktree', 'add', '-q', '-b', f'scripts/{short}', path, 'master')
        return path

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


if __name__ == '__main__':
    unittest.main()
