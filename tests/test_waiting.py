"""Done means live (board R300): `ab wait` keeps an item in Active until what it waits on is met, child items
copy their result onto the parent. (The R300 how-to-verify line was dropped by R903.)"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board, Conflict  # noqa: E402
from test_board import Clock  # noqa: E402

# R2735: a recheck card is posted only when the result has a recheck line, so V carries one
V = '怎么验证: 控制台 Tasks 里 R1 卡片显示 waiting\n复查: 看板日志里数 R1 显示 waiting 的次数 | 现在 0 | 预期 ≥1 | 何时 3 次合并'
RV = V.split('复查: ', 1)[1]     # R9109-3: through `ab wait` the recheck is its own field (--recheck)


class WaitingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        self.clock = Clock()
        self.b = Board(self.dir, clock=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def user_item(self):
        rid = self.b.post('request', 'w', 'user', 'fix it')['id']
        self.b.claim(rid, 'w', 'i1')
        return rid

    def test_restart_wait_stays_live_without_lease_then_settles(self):
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['restart:daemon'], 'merged d85e183\n' + V, commit='d85e183')
        self.clock.t += 10 * 86400                   # far past any lease: still claimed, still waiting
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], ['restart:daemon'])
        self.assertEqual(self.b.resolve_restarts('daemon', self.clock.t - 20 * 86400), 0)   # started before the wait
        self.assertEqual(self.b.resolve_restarts('console', self.clock.t), 0)               # a different process
        self.assertEqual(self.b.resolve_restarts('daemon', self.clock.t), 1)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertTrue(it['result'].endswith(V))
        self.assertIn('restart:daemon', it['result'])

    def test_children_keep_parent_live_and_backfill(self):
        rid = self.user_item()
        c1 = self.b.post('request', 'other', 'w', 'half 1', parent=rid)['id']
        c2 = self.b.post('request', 'other', 'w', 'half 2', parent=rid)['id']
        self.assertEqual(self.b.fold()[rid]['children'], [c1, c2])
        with self.assertRaises(Conflict):
            self.b.done(rid, 'i1', 'all done\n' + V)
        self.b.wait(rid, 'i1', ['children'], 'both halves in\n' + V)
        self.b.claim(c1, 'other', 'o1')
        self.b.done(c1, 'o1', 'half 1 in abc')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(it['waiting']['pending'], [f'child:{c2} (open)'])
        self.assertIn('half 1 in abc', it['child_results'][0]['text'])
        self.b.claim(c2, 'other', 'o2')
        self.b.done(c2, 'o2', 'half 2 in def')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIn('half 1 in abc', it['result'])
        self.assertIn('half 2 in def', it['result'])

    def test_merges_gate_closes_the_card_and_posts_a_recheck_card_once_n_merges_land(self):
        """R2388 (was R2271): `--on merges:<n>` alone closes the card at once (the code is delivered); the gate
        lives on as its recheck, counted by the daemon with zero agent cost, and once n branches have merged
        since the wait a new card goes to a fresh worker. The closed card stays closed."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['merges:3'], 'before/after stats\n' + V, deadline_s=86400)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')
        self.assertIsNone(it['waiting'])
        self.assertTrue(it['result'].startswith('before/after stats\n' + V))
        self.assertIn('merges:3', it['result'])
        self.assertEqual((it['recheck']['on'], it['recheck']['deadline_s'], it['recheck']['fired']),
                         (['merges:3'], 86400, None))
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 2), [])      # not enough yet
        fired = self.b.fire_rechecks(self.clock.t, lambda t, i=None: 3)                    # n reached: a new card
        self.assertEqual([(a, w) for a, _, w in fired], [(rid, 'met')])
        items = self.b.fold()
        new = items[fired[0][1]]
        self.assertEqual((new['state'], new['to'], new['from'], new['refs']), ('open', 'w', 'daemon', [rid]))
        self.assertIn(rid, new['title'])
        self.assertIn('before/after stats', new['body'])
        self.assertIs(new['modify'], items[rid].get('modify') is not False)   # R8894: as the card it checks
        self.assertEqual(items[rid]['state'], 'done')
        self.assertEqual(items[rid]['recheck']['fired']['card'], new['id'])
        self.assertEqual(self.b.fire_rechecks(self.clock.t, lambda t, i=None: 9), [])      # once only

    def test_count_gate_posts_a_recheck_card_once_n_matching_records_after_the_wait(self):
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['count:board:2'], '数一下\n' + V, deadline_s=86400, count_pattern=r'R\d+ 已复查')
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'done')          # R2388: closed at once, the count runs on apart from it
        w = it['recheck']
        self.assertEqual(w['count_pattern'], r'R\d+ 已复查')
        now, seen = self.clock.t, []
        self.assertEqual(self.b.fire_rechecks(now, lambda t, i=None: 0,
                                              lambda s, p, t, c=None: seen.append((s, p, t, c)) or 1), [])
        self.assertEqual(seen, [('board', r'R\d+ 已复查', w['t'], rid)])     # R9295: told which card waits
        self.assertEqual(self.b.fire_rechecks(now, lambda t, i=None: 0), [])     # no counter given: count gates untouched
        asked = []
        fig = {'window_s': 60, 'before': 5, 'after': 1, 'before_by': {'a': 5}, 'after_by': {'a': 1}}
        fired = self.b.fire_rechecks(now, lambda t, i=None: 0, lambda s, p, t, c=None: 2,
                                     measure=lambda r, c: asked.append((r['count_pattern'], c)) or
                                     {'text': '- 改前：合计 5\n- 改后：合计 1', 'figures': fig})
        self.assertEqual([(a, why) for a, _, why in fired], [(rid, 'met')])
        self.assertEqual(asked, [(r'R\d+ 已复查', rid)])
        items = self.b.fold()
        self.assertEqual(items[rid]['state'], 'done')
        body = items[fired[0][1]]['body']
        self.assertIn('count:board:2 已够数', body)
        # R12171: the card carries the daemon's before/after figures; its worker judges, it does not count again
        self.assertIn('- 改前：合计 5\n- 改后：合计 1', body)
        self.assertIn('不要再手数', body)
        fev = [e for e in self.b.events() if e.get('op') == 'recheck_fired']
        self.assertEqual(fev[-1]['figures'], fig)

    # ---------------------------------------------------------------- R212: --resume
    def test_resume_wait_releases_to_open_with_next_step(self):
        """R184: a re-measure after a restart must not be settled done by the restart; it goes back to open."""
        rid = self.user_item()
        self.clock.t += 10
        self.b.wait(rid, 'i1', ['restart:console'], '复测耗时', commit='abc1234', resume=True)
        self.assertTrue(self.b.fold()[rid]['waiting']['resume'])
        self.assertEqual(self.b.resolve_restarts('console', self.clock.t, loaded=lambda c: True), 1)
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'open')
        self.assertIsNone(it['waiting'])
        self.assertIsNone(it['result'])
        # R6606: the note no longer copies the wait result; the card keeps it once as `given`
        self.assertTrue(any('restart:console 已满足' in n['text'] and '复测耗时' not in n['text'] for n in it['notes']))
        self.assertEqual([g['text'] for g in it['given']], ['复测耗时'])
        self.b.claim(rid, 'w', 'i2')                       # a fresh instance picks it up
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')

    def test_expired_wait_released_back_to_open(self):
        """A wait with an explicit deadline, still unmet past the deadline, is released to open with a
        note; before the deadline it is left waiting."""
        rid = self.user_item()
        self.clock.t += 10
        wt = self.clock.t
        self.b.wait(rid, 'i1', ['restart:daemon'], 'stats\n' + V, deadline_s=86400)
        self.assertEqual(self.b.resolve_expired_waits(wt + 100), 0)      # before the deadline: still waiting
        self.assertEqual(self.b.fold()[rid]['state'], 'claimed')
        self.assertEqual(self.b.resolve_expired_waits(wt + 86401), 1)    # past it, unmet: released
        it = self.b.fold()[rid]
        self.assertEqual(it['state'], 'open')
        self.assertIsNone(it['waiting'])
        self.assertTrue(any('到期放出' in n['text'] and 'restart:daemon' in n['text'] for n in it['notes']))

    # ---------------------------------------------------------------- R331: by commit, not by wait time
    def _repo(self, name='repo'):
        """A git repo with commits A then B; -> (repo, shaA, shaB)."""
        import subprocess
        repo = os.path.join(self.tmp.name, name)
        os.makedirs(repo)
        def g(*args):
            return subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t'] + list(args),
                                  capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL).stdout.strip()
        g('init', '-q')
        shas = []
        for f in ('a', 'b'):
            with open(os.path.join(repo, f), 'w') as fh:
                fh.write(f)
            g('add', f)
            g('commit', '-q', '-m', f'{f} {name}')
            shas.append(g('rev-parse', 'HEAD'))
        return repo, shas[0], shas[1]

    def test_commit_loaded_by_recorded_head(self):
        from brickyard.daemon.loaded import commit_loaded
        repo, a, b = self._repo()
        rec = {'head': a, 'started_t': 1}
        self.assertTrue(commit_loaded(a[:7], rec, repo=repo))
        self.assertFalse(commit_loaded(b[:7], rec, repo=repo))
        self.assertFalse(commit_loaded(f'{a[:7]}, {b[:7]}', rec, repo=repo))       # every named sha must be in
        self.assertIsNone(commit_loaded('deadbee', rec, repo=repo))               # unknown: can't tell
        self.assertIsNone(commit_loaded('', rec, repo=repo))

    def test_rebased_card_is_loaded_by_its_landed_commit(self):
        """R12137: the merge queue's rebase gives the waited sha a new one; the card's merge record names it
        (`landed`) and plain ancestry decides. The old sha alone is never loaded (no trial merge by content)."""
        import subprocess
        from brickyard.daemon.loaded import card_loaded, commit_loaded
        repo, a, b = self._repo()
        g = lambda *x: subprocess.run(['git', '-C', repo] + list(x), capture_output=True, text=True,
                                      check=True).stdout.strip()
        g('checkout', '-q', '-b', 'side', a)
        with open(os.path.join(repo, 'c'), 'w') as fh:
            fh.write('c')
        g('add', 'c')
        g('commit', '-q', '-m', 'c')
        old = g('rev-parse', 'HEAD')
        g('rebase', '-q', b)                                  # what the train does: old is now on no branch
        new = g('rev-parse', 'HEAD')
        self.assertNotEqual(old, new)
        self.assertFalse(commit_loaded(old[:7], {'head': new}, repo=repo))
        card = {'waiting': {'commit': old[:7]}, 'merge': {'repo': repo, 'state': 'merged', 'landed': new}}
        self.assertTrue(card_loaded(card, {'head': new}, repo=repo))
        self.assertFalse(card_loaded(card, {'head': b}, repo=repo))


if __name__ == '__main__':
    unittest.main()
