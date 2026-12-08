"""R2049: the start brief word for word. tests/data/brief_baseline.txt holds what start_brief / peer_brief /
headless_rules / worktrees.brief_note gave before the texts moved into start skills
(actionrules/start-*/RULE.md), for every combination below: a few in full, the rest as a sha256 of the text.
R2084: the same for what an instance is sent mid-run, taken before those texts moved (actionrules/daemon-* and
hook-checkpoint): wake_text / rotate_text / flush_step (pause_text went in R7214) and the hook's checkpoint_text.

A wording change made on purpose: delete tests/data/brief_baseline.txt and run this file once; it writes the new
baseline and fails that one run (so a missing baseline never passes unseen); the diff of the file's full texts is
what every instance is told differently from then on. R7221: two branches that each regenerate it conflict only
here; the merge queue deletes it and runs this file again on the merged code (pyproject.toml
[tool.brickyard.regenerate]) instead of handing the branch back."""
import hashlib
import itertools
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code'))

from brickyard.daemon import briefs, worktrees  # noqa: E402
import handoff_hook  # noqa: E402

BASELINE = os.path.join(HERE, 'data', 'brief_baseline.txt')
SEP = '=========='

CMDS = {'long': {'ab': 'python /code/abx.py ab', 'handoff': 'python /code/abx.py handoff',
                 'lint': 'python /code/abx.py ab plan lint'},
        'bare': {'ab': 'ab', 'handoff': 'hb'}}
SETUP = {'long': ['Call tools so no approval is needed.', 'The user\'s preferences: answer in plain words.'],
         'bare': []}
POLS = {'full': {'require_approval': ['spend_over_budget', 'irreversible', 'direction', 'install']},
        'loop': {'require_approval': ['irreversible']},
        'empty': {'require_approval': []}}
BODY = ['---', 'Body that names {plan}, {item}, {ab} and {if plan}x{end}: none of it is a value to fill in.']
ITEMS = {'nopre': None,
         'bare': {'id': 'R1', 'lines': ['title: x'] + BODY, 'hints': [], 'full': True},
         'none': {'id': 'R1', 'lines': ['id: R1', 'kind: request', '---', 'modify: yes is only a word in the body']},
         'plain': {'id': 'R1', 'lines': ['id: R1'] + BODY},
         'empty': {'id': 'R1', 'lines': []},
         # R3556 / R3578: the item's `modify:` line (itemview.item_lines); R4035: the `intent` line is gone
         'yes': {'id': 'R1', 'lines': ['id: R1', 'modify: yes (the user authorized …)'] + BODY},
         'no': {'id': 'R1', 'lines': ['id: R1', 'modify: no (not authorized …)'] + BODY}}
ANSWERS = {'yes': True, 'no': False, 'untold': None}
HINTS = [('brief-composition.md', 'how the brief is put together'), ('bare.md', '')]
MORE = [('merge-queue-timing.md', 'how long a merge takes')]      # R3403: knowhints.related's weaker matches
PLANS = ('noplan', 'know', 'flat', 'princ')
WT = {'repo': '/code/repo', 'path': '/code/repo-wt-1', 'branch': 'fam/1', 'base': 'master'}
WAKES = {'none': [], 'two': ['R7 was answered by the user', 'a line that names {plan} and {if plan}x{end}']}
ROTATES = {'why': 'item R7 is done', 'braces': '{why}'}     # R4530: the % form (pct / nopct) is gone
NOTES = {'queue': {'merge_queue': True}, 'fix': {'merge_queue': True, 'fix': 'R77'}, 'own': {'merge_queue': False}}

# the combinations kept in full (the others as a hash): one of each kind of brief
FULL = ('start item=yes answers=no plan=know pol=full cmds=long',
        'start item=plain answers=no plan=know pol=full cmds=long',
        'start item=none answers=no plan=know pol=full cmds=long',
        'start item=nopre answers=untold plan=know pol=full cmds=long',
        'start item=yes answers=yes plan=princ pol=loop cmds=bare',
        'start item=plain answers=untold plan=flat pol=empty cmds=bare',
        'start item=none answers=yes plan=noplan pol=empty cmds=bare',
        'start item=plain answers=yes plan=know pol=full cmds=long',     # R3403: strong + weaker matches
        'start item=plain answers=no plan=princ pol=empty cmds=bare',    # R3403: weaker matches only
        'start item=no answers=no plan=know pol=full cmds=long',         # R3578: modify no
        'start hooks=yes item=yes plan=know',                            # R6275: no Just-in-time skill list
        'peer modify=no plan=know pol=full',
        'successor plan=know pol=full cmds=long',
        'successor plan=princ pol=empty cmds=bare',
        'successor modify=no plan=know pol=full cmds=long',
        'worktree item=yes note=queue', 'worktree item=yes note=fix', 'worktree item=yes note=own',
        'worktree successor note=queue',
        'note queue', 'note fix', 'note own',
        'headless pol=full asks=yes ab=full', 'headless pol=full asks=no ab=ab',
        'wake cmds=long lines=two', 'wake cmds=bare lines=none',
        'flush plan=know cmds=long', 'flush plan=know cmds=bare', 'flush plan=flat cmds=long',
        'flush plan=noplan cmds=long',
        'rotate plan=flat cmds=bare why',
        'token plan=know board=yes workload=\'wl\'', 'token plan=noplan board=no workload=\'\'')


class Baseline(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name.replace(os.sep, '/')
        self.root = root
        for name in ('know', 'flat', 'princ'):
            os.makedirs(f'{root}/{name}' + ('' if name == 'flat' else '/knowledge'))
        with open(f'{root}/princ/task_plan.md', 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n\n## Principles\n- Family first; with a semicolon.\n-   \n- 计划只留活的判断。\n\n## Goal\n- x\n')
        self.cfgs = {}
        for name, text in (('plain', ''), ('princ', '[user]\nprinciples = ["Judge by evidence, not theory."]\n'
                                                    'ask_user_for = ["scope", "money"]\n')):
            self.cfgs[name] = os.path.join(self.tmp.name, f'{name}.toml')
            with open(self.cfgs[name], 'w', encoding='utf-8') as fh:
                fh.write(text)

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, name):
        return None if name == 'noplan' else f'{self.root}/{name}'

    def texts(self):
        out = {}

        def put(name, plan, make):
            cfg = self.cfgs['princ' if plan == 'princ' else 'plain']
            with mock.patch.dict(os.environ, {'AB_USER_CONFIG': cfg}):
                text = make(self.plan(plan))
            out[name] = '\n'.join(text) if isinstance(text, list) else str(text)

        for item, ans, plan, pol, cmds in itertools.product(ITEMS, ANSWERS, PLANS, POLS, CMDS):
            pre = ITEMS[item] and dict(ITEMS[item])
            if pre and ANSWERS[ans] is not None:
                pre['answers'] = ANSWERS[ans]
            if pre and ans == 'yes':
                pre['hints'] = HINTS
                pre['more'] = MORE if plan == 'know' else []
            if pre and ans == 'no' and plan == 'princ':
                pre['more'] = MORE       # R3403: weaker matches only (a flat item): no "Weaker matches" line
            put(f'start item={item} answers={ans} plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, False,
                                             preclaim=pre))
        # R6275 (#3): a runtime with the action rules hook (claude_code) is not given the Just-in-time skill list;
        # R6750: and is given the parallel-calls line (parallel_calls)
        for item, plan in itertools.product(('yes', 'nopre'), ('know', 'noplan')):
            put(f'start hooks=yes item={item} plan={plan}', plan,
                lambda p: briefs.start_brief(POLS['full'], CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p, False,
                                             preclaim=ITEMS[item], hooks=True, parallel=True))
        for pre, ans, plan, pol in itertools.product((None, 'R7'), ANSWERS, PLANS, POLS):
            put(f'peer preclaimed={pre} answer={ans} plan={plan} pol={pol}', plan,
                lambda p: briefs.peer_brief(POLS[pol], CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                            preclaimed=pre, answer=ANSWERS[ans]))
        # R3578: the item's `modify`
        for modify, plan, pol in itertools.product(('yes', 'no'), PLANS, POLS):
            put(f'peer modify={modify} plan={plan} pol={pol}', plan,
                lambda p: briefs.peer_brief(POLS[pol], CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                            preclaimed='R7', answer=False, modify=modify))
        for plan, pol, cmds in itertools.product(PLANS, POLS, CMDS):
            put(f'successor plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, True,
                                             preclaim=ITEMS['yes']))     # a successor is given no item
            # R3578: the daemon says `modify: no` for a successor started without a worktree
            put(f'successor modify=no plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, True,
                                             modify='no'))
        for note, kw in NOTES.items():
            put(f'note {note}', 'know', lambda p: worktrees.brief_note(WT, **kw))
            wt = dict({'info': WT, 'merge_queue': False, 'fix': None}, **kw)     # as core.start_instance gives it
            put(f'worktree item=yes note={note}', 'know',
                lambda p: briefs.start_brief(POLS['full'], CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                             False, preclaim=ITEMS['yes'], worktree=wt))
            put(f'worktree successor note={note}', 'know',
                lambda p: briefs.start_brief(POLS['full'], CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                             True, worktree=wt))
        for pol, asks, ab in itertools.product(POLS, ('yes', 'no'), ('full', 'ab')):
            put(f'headless pol={pol} asks={asks} ab={ab}', 'know',
                lambda p: briefs.headless_rules(POLS[pol], CMDS['long'], '/b', 'wl', p, list_asks=asks == 'yes',
                                                ab='ab' if ab == 'ab' else None))
        # R2084: what the daemon sends mid-run (wake, rotate, its flush step) and the hook's token reminder
        for cmds, lines in itertools.product(CMDS, WAKES):
            put(f'wake cmds={cmds} lines={lines}', 'know',
                lambda p: briefs.wake_text(CMDS[cmds], '/b', 'wl', WAKES[lines],
                                           ['R7'] if lines == 'two' else []))     # R11630: the card it holds
        for plan, cmds in itertools.product(PLANS, CMDS):
            put(f'flush plan={plan} cmds={cmds}', plan, lambda p: briefs.flush_step(p, CMDS[cmds].get('lint')))
            for how, why in ROTATES.items():
                put(f'rotate plan={plan} cmds={cmds} {how}', plan,
                    lambda p: briefs.rotate_text(CMDS[cmds], '/b', 'wl', p, why))
        tp = os.path.join(self.tmp.name, 'sess.jsonl')
        with open(tp, 'w', encoding='utf-8') as fh:
            fh.write('{"type": "assistant", "message": {"model": "m", "usage": {"input_tokens": 155499}}}\n')
        for n, (plan, board, wl) in enumerate(itertools.product(('know', 'noplan'), ('yes', 'no'), ('wl', ''))):
            env = {'AB_WORKLOAD': wl, 'AB_BOARD': f'{self.root}/b' if board == 'yes' else '',
                   'AB_PLAN_DIR': self.plan(plan) or ''}
            put(f'token plan={plan} board={board} workload={wl!r}', plan,   # R6530: tokens only
                lambda p: handoff_hook.checkpoint_text(tp, ['s'], 150_000, env,
                                                       os.path.join(self.tmp.name, f'state{n}')))
        self.assertFalse([k for k, v in out.items() if not v])
        # R8012: the project's own name as <NAME>, so a rename of the project keeps this baseline valid with no
        # regeneration
        return {k: re.sub('brickyard', '<NAME>', v.replace(self.root, '<TMP>').replace(handoff_hook.ABX, '<ABX>'),
                          flags=re.I) for k, v in out.items()}

    def test_every_brief_reads_word_for_word_as_before(self):
        now = self.texts()
        self.assertFalse([n for n in FULL if n not in now])
        if not os.path.isfile(BASELINE):
            os.makedirs(os.path.dirname(BASELINE), exist_ok=True)
            with open(BASELINE, 'w', encoding='utf-8', newline='\n') as fh:
                for name, text in now.items():
                    body = text if name in FULL else 'sha256:' + hashlib.sha256(text.encode('utf-8')).hexdigest()
                    fh.write(f'{SEP} {name}\n{body}\n')
            self.fail(f'no baseline: wrote {BASELINE} ({len(now)} texts); run again')
        with open(BASELINE, encoding='utf-8') as fh:
            parts = re.split(rf'^{SEP} (.*)\n', fh.read(), flags=re.M)
        was = {parts[i]: parts[i + 1][:-1] for i in range(1, len(parts), 2)}
        self.assertEqual(sorted(was), sorted(now))
        for name in FULL:                                   # in full first: a difference shows as a diff
            self.assertEqual(now[name], was[name], name)
        differ = [n for n, t in now.items() if n not in FULL
                  and was[n] != 'sha256:' + hashlib.sha256(t.encode('utf-8')).hexdigest()]
        self.assertEqual(differ, [], f'{len(differ)} of {len(now)} texts differ from the baseline')


if __name__ == '__main__':
    unittest.main()
