"""P3: hand-off records, the daemon's token guard (Claude adapter). Zero tokens, temp dirs only."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, 'src')
ADAPTER = os.path.join(REPO, 'adapters', 'claude_code')
sys.path.insert(0, SRC)
sys.path.insert(0, ADAPTER)

import handoff_hook  # noqa: E402
from brickyard import handoff  # noqa: E402
from brickyard.board import Board, Conflict  # noqa: E402


def run(args, **env_extra):
    env = dict(os.environ, PYTHONPATH=SRC, AB_CONFIG=os.path.join(HERE, 'no-such-config.toml'))
    for k in ('AB_BOARD', 'AB_WORKLOAD', 'AB_INSTANCE', 'AB_PLAN_DIR', 'AB_CMD', 'AB_RULES', 'AB_CAP', 'AB_PREDECESSOR'):
        env.pop(k, None)
    env.update(env_extra)
    r = subprocess.run([sys.executable] + list(args), capture_output=True, text=True, encoding='utf-8', env=env)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.family_dir = os.path.join(self.root, '.planning', 'fam')
        self.board = Board(os.path.join(self.family_dir, '_board'))
        self.board.ensure()

    def tearDown(self):
        self.tmp.cleanup()


class HandoffCoreTests(Tmp):
    def _setup_claims(self):
        b = self.board
        r1 = b.post('request', 'scripts', 'female', 'mirror retry')['id']
        r2 = b.post('request', 'scripts', 'male', 'pathing fix')['id']
        r3 = b.post('request', 'scripts', 'male', 'someone else holds this')['id']
        b.claim(r1, 'scripts', 'old')
        b.claim(r2, 'scripts', 'old')
        b.claim(r3, 'scripts', 'other')
        return r1, r2, r3

    def test_write_releases_claims_and_posts_marked_notice(self):
        r1, r2, r3 = self._setup_claims()
        rec = handoff.write_handoff(self.board, 'scripts', 'old', 'fixing mirror', 'run the retry test',
                                    ['ask female about map ids'], plan_dir='/p/fam--scripts')
        items = self.board.fold()
        self.assertEqual([e['id'] for e in rec['released']], [r1, r2])
        self.assertEqual(items[r1]['state'], 'open')
        self.assertEqual(items[r2]['state'], 'open')
        self.assertEqual(items[r3]['state'], 'claimed', "another instance's claim is untouched")
        note = items[rec['id']]
        self.assertEqual((note['kind'], note['to'], note['from'], note['type']), ('notice', 'scripts', 'scripts', 'handoff'))
        self.assertEqual(json.loads(note['body'])['handoff'], 1)

    def test_successor_reads_latest_and_reclaims_immediately(self):
        r1, r2, _ = self._setup_claims()
        handoff.write_handoff(self.board, 'scripts', 'old', 'first', 'n1')
        rec = handoff.write_handoff(self.board, 'scripts', 'old', 'second', 'n2')
        latest = handoff.latest_handoff(self.board, 'scripts')
        self.assertEqual(latest['id'], rec['id'])
        self.assertEqual(latest['next'], 'n2')
        self.assertIsNone(handoff.latest_handoff(self.board, 'female'))
        # first hand-off released both; the second had nothing left to release
        first = handoff.handoffs(self.board, 'scripts')[0]
        self.board.done(r2, None, 'finished meanwhile', force=True)
        res = handoff.reclaim(self.board, first, 'scripts', 'new')
        self.assertEqual(res, {'claimed': [r1], 'lost': [], 'gone': [r2]})
        it = self.board.fold()[r1]
        self.assertEqual((it['state'], it['instance']), ('claimed', 'new'))
        with self.assertRaises(Conflict):
            self.board.claim(r1, 'scripts', 'third')

    def test_reclaim_reports_lost_when_someone_else_was_faster(self):
        r1, _, _ = self._setup_claims()
        rec = handoff.write_handoff(self.board, 'scripts', 'old', 'x', 'y')
        self.board.claim(r1, 'scripts', 'racer')
        res = handoff.reclaim(self.board, rec, 'scripts', 'new')
        self.assertIn(r1, res['lost'])

    def test_keep_claims_and_ack(self):
        r1, r2, _ = self._setup_claims()
        rec = handoff.write_handoff(self.board, 'scripts', 'old', 'x', 'y', release=False)
        self.assertEqual(rec['released'], [])
        self.assertEqual([e['id'] for e in rec['kept']], [r1, r2])
        self.assertEqual(self.board.fold()[r1]['state'], 'claimed')
        latest = handoff.latest_handoff(self.board, 'scripts')
        handoff.ack(self.board, latest, 'scripts', 'new')
        self.assertIn('scripts', handoff.latest_handoff(self.board, 'scripts')['readers'])
        self.assertIsNone(handoff.ack(self.board, handoff.latest_handoff(self.board, 'scripts'), 'scripts'))

    def test_latest_of_a_writer_when_two_hand_off_at_once(self):   # R4571
        r1, r2, _ = self._setup_claims()
        self.board.claim(self.board.post('request', 'scripts', 'user', 'other work')['id'], 'scripts', 'old2')
        h1 = handoff.write_handoff(self.board, 'scripts', 'old', 'd1', 'n1')
        h2 = handoff.write_handoff(self.board, 'scripts', 'old2', 'd2', 'n2')
        self.assertEqual(handoff.latest_handoff(self.board, 'scripts')['id'], h2['id'])
        self.assertEqual(handoff.latest_handoff(self.board, 'scripts', writer='old')['id'], h1['id'])
        self.assertEqual(handoff.latest_handoff(self.board, 'scripts', writer='old2')['id'], h2['id'])
        # a predecessor that wrote none: the newest, as before
        self.assertEqual(handoff.latest_handoff(self.board, 'scripts', writer='nobody')['id'], h2['id'])

    def test_cli_latest_follows_the_predecessor_env(self):   # R4571
        r1 = self.board.post('request', 'scripts', 'female', 'mirror retry')['id']
        r2 = self.board.post('request', 'scripts', 'male', 'pathing fix')['id']
        self.board.claim(r1, 'scripts', 'old')
        self.board.claim(r2, 'scripts', 'old2')
        handoff.write_handoff(self.board, 'scripts', 'old', 'd1', 'n1')
        handoff.write_handoff(self.board, 'scripts', 'old2', 'd2', 'n2')
        base = ['-m', 'brickyard.handoff', '--board', self.board.root, '--as', 'scripts']
        rc, out, err = run(base + ['--instance', 'new', 'show', '--latest', '--json', '--no-ack'],
                           AB_PREDECESSOR='old')
        self.assertEqual((rc, json.loads(out)['next']), (0, 'n1'), err)
        rc, out, err = run(base + ['--instance', 'new', 'reclaim', '--latest'], AB_PREDECESSOR='old')
        self.assertEqual((rc, out.split('\n')[0]), (0, f'claimed: {r1}'), err)
        rc, out, err = run(base + ['--instance', 'new2', 'reclaim', '--latest'], AB_PREDECESSOR='old2')
        self.assertEqual((rc, out.split('\n')[0]), (0, f'claimed: {r2}'), err)

    def test_plain_notice_is_not_a_handoff(self):
        self.board.post('notice', 'scripts', 'scripts', 'just a note', '{"x": 1}')
        self.assertIsNone(handoff.latest_handoff(self.board, 'scripts'))

    def test_successor_brief_is_self_contained(self):
        text = handoff.successor_brief('scripts', self.board.root, '/p/fam--scripts', 'ab', 'hb')
        for want in ('show --latest', 'reclaim --latest', '/p/fam--scripts', 'scripts', 'inbox'):
            self.assertIn(want, text)

    def test_successor_brief_reads_word_for_word_as_before_the_move(self):
        """R2086: the text moved into the start skill `start-successor`; `_before` is the function as it was."""
        import itertools

        def _before(workload, board_root, plan_dir=None, ab_cmd='ab', handoff_cmd='python -m brickyard.handoff',
                    setup_steps=(), rules=None, pending_message=None):
            hb = f'{handoff_cmd} --board "{board_root}" --as {workload}'
            steps = list(setup_steps)
            steps += [
                f'Read the hand-off your predecessor left: `{hb} show --latest`.',
                f'Claim back the work it released: `{hb} reclaim --latest` (anything reported as lost was taken by '
                'another instance; leave it). It prints each card you get back as a fresh claim does: its fields, '
                'one line per linked card and its "Thread so far" (the earlier rounds of its Quote chain: the '
                'quoted one in full, the others\' conclusion + basis); '     # R7936
                'read that, not more.',
                f'Check the board: `{ab_cmd} --board "{board_root}" --as {workload} inbox` (one line per item). '
                '`ab show <id>` only a card whose line is not enough, never the children of a parent one by one: '
                'their conclusions are its `child result:` lines.',
            ]
            if plan_dir:     # R7481: no full task_plan.md / progress.md read at the start
                from brickyard.knowledge import knowledge_dir
                know = ("read the entries under knowledge/ that the hand-off's work touches; "
                        if knowledge_dir(plan_dir) else 'read findings.md where the work needs it; ')
                steps.append(f'Plan `{plan_dir}`: {know}open task_plan.md only for a section the work needs, and do '
                             'not read progress.md (the board\'s log: the hand-off and the cards carry the state).')
            steps += [
                "Continue from the hand-off's next step (if the board shows it done already, take the next ready "
                "item). "
                'Record progress on the board as you go (`ab note <id>`, the result you hand in with `ab done` / `ab wait`).',   # R9220
            ]
            if pending_message:
                steps.append(f'The user also asked your predecessor, and it did not get to it: {pending_message}')
            head = (f'You are the next instance of the workload `{workload}` on the card(s) your predecessor held; '
                    'it retired to keep its context small (rolling replace). You have no memory of its conversation: the '
                    'hand-off and the board cards below are the whole state.')
            out = [head, ''] + [f'{n}. {s}' for n, s in enumerate(steps, 1)]
            if rules:
                out += ['', f'Coordination rules: {rules}']
            return '\n'.join(out)

        know = os.path.join(self.root, 'know').replace(os.sep, '/')
        os.makedirs(know + '/knowledge')
        flat = os.path.join(self.root, 'flat').replace(os.sep, '/')
        os.makedirs(flat)
        odd = 'names {plan}, {setup} and {if plan}x{end}\n#. on a second line'    # never read as the skill's own
        setups = ((), ['Arm the plan.', 'Start in /repo.'], ['', odd])
        n = 0
        for plan, setup, rules, pending, (ab, hb) in itertools.product(
                (None, '', know, flat), setups, (None, '', 'ask before a push', odd), (None, '', 'R7?', odd),
                (('ab', 'hb'), ('python /c/abx.py ab', 'python /c/abx.py handoff'))):
            args = ('wl', '/b', plan, ab, hb, setup, rules, pending)
            self.assertEqual(handoff.successor_brief(*args), _before(*args), args)
            n += 1
        self.assertEqual(n, 384)
        self.assertEqual(handoff.successor_brief('wl', '/b'), _before('wl', '/b'))     # the defaults

    def test_cli_brief_prints_the_successor_brief(self):
        rc, out, err = run(['-m', 'brickyard.handoff', '--board', self.board.root, '--as', 'scripts', 'brief',
                            '--step', 'Arm the plan.', '--rules', 'ask first'])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, handoff.successor_brief('scripts', self.board.root, None, setup_steps=['Arm the plan.'],
                                                      rules='ask first'))
        self.assertIn('\n1. Arm the plan.\n2. Read the hand-off', out)
        self.assertTrue(out.endswith('\n\nCoordination rules: ask first'))

    def test_cli_write_show_reclaim(self):
        r1 = self.board.post('request', 'scripts', 'female', 'mirror retry')['id']
        self.board.claim(r1, 'scripts', 'old')
        base = ['-m', 'brickyard.handoff', '--board', self.board.root, '--as', 'scripts']
        rc, out, err = run(base + ['--instance', 'old', 'write', '--doing', 'd', '--next', 'n', '--thread', 't1'])
        self.assertEqual(rc, 0, err)
        self.assertIn(f'released: {r1}', out)
        rc, out, err = run(base + ['--instance', 'new', 'show', '--latest', '--json'])
        self.assertEqual(rc, 0, err)
        rec = json.loads(out)
        self.assertEqual((rec['next'], rec['threads']), ('n', ['t1']))
        rc, out, err = run(base + ['--instance', 'new', 'reclaim', '--latest'])
        self.assertEqual((rc, out.split('\n')[0]), (0, f'claimed: {r1}'), err)
        # R7481: each card it got back, as `ab claim` prints it, so the successor needs no show / full inbox
        self.assertIn(f'\n\nid: {r1}\n', out)
        self.assertIn('title: mirror retry', out)
        self.assertIn('by: scripts', out)
        rc, out, err = run(['-m', 'brickyard.handoff', '--board', self.board.root, '--as', 'female', 'show', '--latest'])
        self.assertEqual(rc, 4)


def transcript(path, used, model='claude-opus-5-5', garbage=False):
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(json.dumps({'type': 'user', 'message': {'content': 'hi'}}) + '\n')
        fh.write(json.dumps({'type': 'assistant', 'message': {'model': model, 'usage': {
            'input_tokens': 10, 'cache_read_input_tokens': used - 10, 'cache_creation_input_tokens': 0}}}) + '\n')
        # sidechain messages must not count
        fh.write(json.dumps({'type': 'assistant', 'isSidechain': True, 'message': {'model': model, 'usage': {
            'input_tokens': 5}}}) + '\n')
        if garbage:
            fh.write('{"usage": torn')


class HookTests(Tmp):
    def setUp(self):
        super().setUp()
        self.plan = os.path.join(self.root, '.planning', 'fam--scripts')
        os.makedirs(self.plan)
        with open(os.path.join(self.plan, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# plan\n')
        self.tp = os.path.join(self.root, 'sess-1.jsonl')
        self.state = os.path.join(self.root, 'state')
        self._env = {k: os.environ.pop(k, None) for k in ('AB_HANDOFF_WINDOW', 'CONTEXT_GUARD_WINDOW')}

    def tearDown(self):
        for k, v in self._env.items():
            if v is not None:
                os.environ[k] = v
        super().tearDown()

    def test_usage_and_window_same_method_as_guard(self):
        transcript(self.tp, 500_000, garbage=True)   # sidechain and a torn last line do not count
        used, model = handoff_hook.last_usage(self.tp)
        self.assertEqual((used, handoff_hook.window_for(model)), (500_000, 1_000_000))
        self.assertEqual(handoff_hook.window_for('claude-sonnet-4-5'), 200_000)

    def test_interactive_rotation_is_gone(self):   # R1305: only the daemon's token guard is left
        for name in ('render', 'rotation_lines', 'successor_lines', 'RULES'):
            self.assertFalse(hasattr(handoff_hook, name), name)
        for fn in ('rules_interactive.md', 'ab_inbox.py'):
            self.assertFalse(os.path.exists(os.path.join(ADAPTER, fn)), fn)
        for flag in ('--checkpoint', '--token-guard'):   # R4615: the old flag is gone; both fail open, silent
            r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'handoff_hook.py'), flag],
                               input='not json', capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ''))
        src = open(os.path.join(ADAPTER, 'handoff_hook.py'), encoding='utf-8').read()
        self.assertNotIn("'--token-guard'", src)

    def test_token_checkpoint_fires_once_past_the_limit(self):   # R299, R4513: said once
        env = {'AB_WORKLOAD': 'scripts', 'AB_BOARD': self.board.root, 'AB_PLAN_DIR': self.plan}
        guard = lambda: handoff_hook.checkpoint_text(self.tp, ['sess-1'], 150_000, env, self.state)
        transcript(self.tp, 120_000)
        self.assertEqual(guard(), '')
        transcript(self.tp, 155_000)
        text = guard()
        self.assertIn('155k tokens, past the 150k limit', text)
        self.assertIn('handoff --board', text)
        self.assertIn('--as scripts write --plan-dir', text)
        self.assertEqual(guard(), '', 'same level: silent')
        transcript(self.tp, 201_000)
        self.assertEqual(guard(), '', 'higher: still silent, said once')
        transcript(self.tp, 40_000)   # cleared / compacted: re-armed
        self.assertEqual(guard(), '')
        transcript(self.tp, 160_000)
        self.assertIn('160k tokens', guard())

    def test_no_time_checkpoint(self):   # R6530: a long turn under the token limit says nothing
        env = {'AB_WORKLOAD': 'scripts', 'AB_BOARD': self.board.root, 'AB_TURN_T': '1',
               'AB_CHECKPOINT_S': '600'}   # an old daemon's env: read past
        transcript(self.tp, 50_000)
        self.assertEqual(handoff_hook.checkpoint_text(self.tp, ['sess-1'], 150_000, env, self.state), '')

    def test_token_guard_hook_prints_additional_context(self):
        transcript(self.tp, 160_000)
        r = subprocess.run([sys.executable, os.path.join(ADAPTER, 'handoff_hook.py'), '--checkpoint'],
                           input=json.dumps({'transcript_path': self.tp, 'session_id': 'tg-1',
                                             'hook_event_name': 'PostToolUse'}),
                           capture_output=True, text=True, encoding='utf-8',
                           env=dict(os.environ, PYTHONPATH=SRC, AB_ROTATE_TOKENS='150000', AB_WORKLOAD='scripts',
                                    AB_HANDOFF_STATE_DIR=self.state, AB_INSTANCE='tg-1'))
        out = json.loads(r.stdout)['hookSpecificOutput']
        self.assertEqual(out['hookEventName'], 'PostToolUse')
        self.assertIn('160k tokens', out['additionalContext'])

    def test_token_guard_fails_open(self):   # torn transcript, missing file, unwritable state dir: never raises
        guard = lambda tp, sd: handoff_hook.checkpoint_text(tp, ['s'], 150_000, {}, sd)
        self.assertEqual(guard(os.path.join(self.root, 'missing.jsonl'), self.state), '')
        with open(self.tp, 'w', encoding='utf-8') as fh:
            fh.write('not json\n{"usage": \n\x00\x01')
        self.assertEqual(guard(self.tp, self.state), '')
        blocker = os.path.join(self.root, 'blocker')
        open(blocker, 'w').close()
        transcript(self.tp, 160_000, garbage=True)
        self.assertIn('160k tokens', guard(self.tp, os.path.join(blocker, 'sub')))

    def test_abx_shim_runs_core_modules(self):
        abx = os.path.join(ADAPTER, 'abx.py')
        r1 = self.board.post('request', 'scripts', 'female', 'mirror retry')['id']
        self.board.claim(r1, 'scripts', 'old')
        rc, out, err = run([abx, 'handoff', '--board', self.board.root, '--as', 'scripts', '--instance', 'old',
                            'write', '--next', 'n'])
        self.assertEqual(rc, 0, err)
        self.assertIn(r1, out)
        rc, out, err = run([abx, 'ab', '--board', self.board.root, '--as', 'scripts', 'list'])
        self.assertEqual(rc, 0, err)
        self.assertIn(r1, out)
        self.assertEqual(run([abx, 'jobs', '--board', self.board.root, 'pending'])[0], 2)   # R2108: no jobs module


if __name__ == '__main__':
    unittest.main()
