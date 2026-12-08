"""R12178 (R12144-5): guardrail metrics -- a small fixed set of daily numbers over every family, judged against the
days before, a card only when a day is above its usual range (guardrails, daemon/core_waits.guardrails)."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import famcount, guardrails  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.daemon.core import Tick  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0).timestamp()
SPEC = {'to': 'a', 'baseline_days': 14, 'min_days': 7, 'sigma': 3, 'metrics': [
    {'name': 'daemon_errors', 'label': 'daemon 步骤出错', 'source': 'actions', 'where': {'action': '_error$'},
     'min_excess': 3},
    {'name': 'failed_turns', 'label': '实例出错', 'source': 'actions',
     'where': [{'action': '^turn_end$', 'ok': '^False$'}, {'action': '^stuck_stop$'}], 'min_excess': 3},
    {'name': 'user_requests', 'label': '问用户', 'source': 'board',
     'where': {'op': '^post$', 'to': '^user$', 'kind': '^request$'}, 'min_excess': 3},
    {'name': 'cost_per_turn', 'label': '每轮花费', 'source': 'actions', 'where': {'action': '^turn_end$'},
     'mean': 'cost_usd', 'min_excess': 0.1}]}


def at(days_ago, hour=10):
    return (datetime(2026, 12, 8, hour) - timedelta(days=days_ago)).timestamp()


def write(path, recs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a', encoding='utf-8') as fh:
        for r in recs:
            fh.write(json.dumps(r, ensure_ascii=False) + '\n')


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.a, self.b = os.path.join(self.root, 'a'), os.path.join(self.root, 'b')
        old = os.environ.get('AB_FAMILIES_ROOT')
        os.environ['AB_FAMILIES_ROOT'] = self.root
        self.addCleanup(lambda: os.environ.__setitem__('AB_FAMILIES_ROOT', old) if old is not None
                        else os.environ.pop('AB_FAMILIES_ROOT', None))
        acts_a, acts_b, board_b = [], [], []
        for k in range(1, 16):           # day 1 = yesterday (judged); 2..15 = the 14 baseline days
            errs = 20 if k == 1 else 1 + k % 3
            acts_a += [{'t': at(k), 'action': 'tick_error'}] * errs
            acts_a += [{'t': at(k), 'action': 'turn_end', 'ok': True, 'cost_usd': 0.5}] * 4
            acts_b += [{'t': at(k), 'action': 'turn_end', 'ok': k % 2 == 0, 'cost_usd': 0.6}]
            board_b += [{'seq': k, 't': at(k), 'op': 'post', 'to': 'user', 'kind': 'request', 'id': f'R{k}'}]
        acts_a.append({'t': at(0), 'action': 'tick_error'})                 # today: not in any window
        # a's older days were rolled out of the hot log (famcount reads _runtime/actions/<day>.jsonl too)
        old_days = [r for r in acts_a if r['t'] < at(5, 0)]
        for r in old_days:
            write(os.path.join(self.a, '_runtime', 'actions', datetime.fromtimestamp(r['t']).strftime('%Y-%m-%d')
                               + '.jsonl'), [r])
        write(os.path.join(self.a, '_runtime', 'actions.jsonl'), [r for r in acts_a if r['t'] >= at(5, 0)])
        write(os.path.join(self.b, '_runtime', 'actions.jsonl'), acts_b)
        write(os.path.join(self.b, '_board', 'board.jsonl'), board_b)
        write(os.path.join(self.a, '_board', 'board.jsonl'), [])

    def tearDown(self):
        self.tmp.cleanup()

    def spec(self, **kw):
        p = guardrails.spec_path(self.a)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as fh:
            json.dump(dict(SPEC, **kw), fh)

    def test_judges_yesterday_over_every_family_against_the_days_before(self):
        self.spec()
        res = guardrails.run(self.a, NOW)
        self.assertEqual(res['day'], datetime.fromtimestamp(at(1)).strftime('%Y-%m-%d'))
        rows = {r['name']: r for r in res['rows']}
        err = rows['daemon_errors']
        self.assertEqual((err['value'], err['n_days']), (20, 14))          # rolled day files included
        self.assertTrue(err['over'])
        self.assertEqual(err['by'], {'a': 20})
        self.assertFalse(rows['failed_turns']['over'])                     # b: one not-ok turn every other day
        self.assertEqual(rows['failed_turns']['value'], 1)                 # yesterday b's turn was not ok
        self.assertFalse(rows['user_requests']['over'])                    # 1 a day, the other family's board
        self.assertEqual(rows['user_requests']['value'], 1)
        self.assertAlmostEqual(rows['cost_per_turn']['value'], (4 * 0.5 + 0.6) / 5)
        self.assertFalse(rows['cost_per_turn']['over'])

    def test_too_few_days_the_daemons_ran_is_not_judged(self):
        self.spec(baseline_days=3, min_days=7)
        rows = {r['name']: r for r in guardrails.run(self.a, NOW)['rows']}
        self.assertEqual(rows['daemon_errors']['n_days'], 3)
        self.assertIsNone(rows['daemon_errors']['upper'])
        self.assertFalse(rows['daemon_errors']['over'])

    def test_no_spec_no_guardrails_and_a_bad_one_is_refused(self):
        self.assertIsNone(guardrails.run(self.a, NOW))
        self.spec(metrics=[{'name': 'x', 'source': 'nope'}])
        with self.assertRaises(ValueError):
            guardrails.run(self.a, NOW)

    def test_card_text_names_the_metric_its_range_and_the_families(self):
        self.spec()
        res = guardrails.run(self.a, NOW)
        title, body = guardrails.card_text(res['day'], res['rows'], res['spec'])
        self.assertIn('daemon 步骤出错 20', title)
        self.assertNotIn('问用户', title)
        self.assertIn('按族：a 20', body)
        self.assertIn('其余指标在平时范围内', body)

    def tick(self, now=NOW):
        t = Tick.__new__(Tick)
        t.family_dir, t.now, t.dry = self.a, now, False
        t.reg = Registry(self.a)
        t.board = Board(os.path.join(self.a, '_board'))
        t.refresh_board = lambda: None
        return t

    def test_daemon_step_posts_one_card_a_day_only_when_over(self):
        t = self.tick()
        t.guardrails()                                                      # no spec: nothing, not even the day
        self.assertNotIn('guardrails_day', t.reg.data)
        self.spec()
        t.guardrails()
        t.guardrails()                                                      # same day: once
        posts = [e for e in t.board.events() if e.get('op') == 'post']
        self.assertEqual(len(posts), 1)
        self.assertEqual((posts[0]['to'], posts[0]['from'], posts[0]['kind']), ('a', 'daemon', 'request'))
        self.assertTrue(posts[0]['title'].startswith('护栏指标 '))
        logs = [a for a in t.reg.actions() if a['action'] == 'guardrails']
        self.assertEqual(len(logs), 1)
        self.assertEqual((logs[0]['over'], logs[0]['card']), (['daemon_errors'], posts[0]['id']))
        self.assertEqual(logs[0]['values']['daemon_errors'][0], 20)

    def test_daemon_step_logs_without_a_card_when_all_in_range(self):
        self.spec(metrics=[m for m in SPEC['metrics'] if m['name'] != 'daemon_errors'])
        t = self.tick()
        t.guardrails()
        self.assertEqual([e for e in t.board.events() if e.get('op') == 'post'], [])
        logs = [a for a in t.reg.actions() if a['action'] == 'guardrails']
        self.assertEqual((len(logs), logs[0]['over'], logs[0].get('card')), (1, [], None))


if __name__ == '__main__':
    unittest.main()
