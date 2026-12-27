"""Core protocol tests. Zero tokens: real CLI in subprocesses + fake agents.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)

from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.inbox import compute  # noqa: E402

FAKE = os.path.join(HERE, 'fake_agent.py')
NF = {'not_a_fix': 'a test item'}      # R12148-3: the cause every handed-in checklist to-do carries


def tree(*todos):
    """R16513: these to-dos under one acceptance, as a Plan card hands them in."""
    return [dict(t, kind='todo', under='R9-9', cause=NF, files=[]) for t in todos] + [
        {'id': 'R9-9', 'kind': 'acceptance', 'what': 'works', 'decided': ['it works (R1)']}]


def ab(board, wl, inst, *args, now=None):
    env = dict(os.environ, PYTHONPATH=SRC)
    env.pop('AB_CONFIG', None)
    if now is not None:
        env['AB_NOW'] = str(now)
    r = subprocess.run([sys.executable, '-m', 'brickyard', '--board', board, '--as', wl, '--instance', inst] + list(args),
                       capture_output=True, text=True, encoding='utf-8', env=env, stdin=subprocess.DEVNULL)
    out = (r.stdout + r.stderr).strip()
    if r.returncode and not out:        # R18272: ended from outside or crashed; a refusal always says why
        out = f'(`ab {args[0]}` ended with exit code {r.returncode} and printed nothing)'
    return r.returncode, out


_FIELDS_N = itertools.count()


def fields(board, explain='ok', conclusion='结论', basis=None, knowledge='none', **more):
    """R9789: `ab done` / `ab wait` take the result only as one JSON fields file (result_schema.json). Writes one
    next to `board` and returns the arguments that pass it. `basis` defaults to one "none" item; `more`: the other
    keys (checklist, dropped, changes, recheck); a key given as None is left out of the file."""
    d = {'conclusion': conclusion, 'explain': explain,
         'basis': [{'fact': 'none (a test)', 'from': 'none'}] if basis is None else basis}
    d.update(more)
    d['knowledge'] = knowledge
    d = {k: v for k, v in d.items() if v is not None}
    parent = os.path.dirname(os.path.abspath(board))
    os.makedirs(parent, exist_ok=True)
    path = os.path.join(parent, f'fields-{os.getpid()}-{next(_FIELDS_N)}.json')
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(d, fh, ensure_ascii=False)
    return ['--fields-file', path]


def fake(board, wl, inst, steps, now=None):
    env = dict(os.environ, PYTHONPATH=SRC)
    if now is not None:
        env['AB_NOW'] = str(now)
    r = subprocess.run([sys.executable, FAKE, '--board', board, '--as', wl, '--instance', inst, '--scenario', '-'],
                       input=json.dumps({'steps': steps}), capture_output=True, text=True, encoding='utf-8', env=env)
    return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')

    def tearDown(self):
        self.tmp.cleanup()

    def test_shared_board_folds_as_a_plain_one_and_replays_once(self):
        """R16669: a `shared` Board (the board service's) gives the same cards as one that reads the files anew,
        through writes, a lease that runs out with the clock alone, and a compaction; an unchanged log is replayed
        once for every caller, and what one caller writes on its cards no other sees."""
        clock = Clock()
        b, plain = Board(self.dir, clock=clock, shared=True), Board(self.dir, clock=clock)

        def same():
            self.assertEqual(b.fold(), plain.fold())
            self.assertEqual(b.events(), plain.events())
        one = b.post('request', 'x', 'user', 'one', instance='ui')['id']
        kid = b.post('request', 'x', 'x', 'kid', parent=one, instance='x-1')['id']
        same()
        b.claim(one, 'x', 'x-1', lease_s=100)
        b.wait(one, 'x-1', [f'child:{kid}'], 'later')
        b.claim(kid, 'x', 'x-2', lease_s=100)
        same()
        self.assertEqual(b.fold()[one]['waiting']['pending'], [f'child:{kid} (claimed)'])
        with mock.patch.object(Board, '_replay', side_effect=AssertionError('replayed again')):
            mine = b.fold()
            mine[kid].update(state='gone')
            mine[one]['waiting']['pending'] = []
            clock.t += 1000                                    # no event: the lease runs out by the clock
            got = Board(self.dir, clock=clock, shared=True).fold()
        self.assertEqual((got[kid]['state'], got[kid]['expired_from']), ('open', 'x'))
        same()
        b.touch('x-2')                                         # no event either: the claim is live again
        self.assertEqual(b.fold()[kid]['state'], 'claimed')
        same()
        b.done(kid, 'x-2', 'made')
        plain.read(one, 'user', instance='ui')                 # another process' write (its own Board)
        same()
        clock.t += 10 ** 6
        self.assertTrue(b.compact(1)['items'])
        same()
        b.note(one, 'after the compaction', by='x')
        same()

    def test_modify_is_inherited_never_self_granted(self):
        """R3556: only a person's post states `modify`; a worker's card takes what the item it holds has."""
        b = Board(self.dir)
        no = b.post('request', 'scripts', 'user', 'why x', instance='ui', modify=False)['id']
        yes = b.post('request', 'scripts', 'user', 'fix y', instance='ui', modify=True)['id']
        seq = b.last_seq(b.events())
        old = f'R{seq + 1}'                     # a card from before the field: written without it
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps({'seq': seq + 1, 't': 1.0, 'op': 'post', 'id': old, 'kind': 'request',
                                 'to': 'scripts', 'from': 'user', 'title': 'old z', 'instance': 'ui'}) + '\n')
        b.claim(no, 'scripts', 's1')
        b.claim(yes, 'scripts', 's2')
        b.claim(old, 'scripts', 's3')
        mod = lambda ev: b.fold()[ev['id']]['modify']   # noqa: E731
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s1', parent=no)), False)
        # naming an authorized item as the parent, or passing modify, does not lift it
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s1', parent=yes, modify=True)),
                      False)
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s1', modify=True)), False)
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s2', parent=yes)), True)
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s2')), True)
        # R8894: holding only an old card without the field: True, what no value always meant
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s3', parent=old)), True)
        self.assertIsNone(mod(b.post('request', 'user', 'scripts', 'may I?', instance='s1', refs=[no])))
        # the daemon's own card (no instance holds anything): the parent's
        self.assertIs(mod(b.post('request', 'scripts', 'daemon', '[merge] x', parent=no)), False)
        # R3578: what the daemon itself states is kept (Python callers only); a worker's stated value is not
        self.assertIs(mod(b.post('request', 'scripts', 'daemon', '[merge] y', modify=True)), True)
        self.assertIs(mod(b.post('request', 'scripts', 'daemon', 'answer for x', parent=yes, modify=False)), False)
        self.assertIs(mod(b.post('request', 'scripts', 'daemon', 'as s1', instance='s1', modify=True)), False)
        # R8894: reconcile states its value like the daemon; a person's card with none stated gets True
        self.assertIs(mod(b.post('request', 'scripts', 'reconcile', 'knowledge: x', modify=False)), False)
        self.assertIs(mod(b.post('request', 'scripts', 'user', 'typed', instance='cli')), True)
        self.assertIs(mod(b.post('request', 'scripts', 'daemon', 'nothing to inherit')), True)
        self.assertNotIn('modify', b.post('notice', 'scripts', 'daemon', 'fyi'))     # not a card a worker takes
        self.assertIn('modify: no (not authorized', ab(self.dir, 'scripts', 's1', 'show', no)[1])
        self.assertIn('modify: yes', ab(self.dir, 'scripts', 's2', 'show', yes)[1])
        self.assertNotIn('modify:', ab(self.dir, 'scripts', 's3', 'show', old)[1])
        self.assertNotEqual(ab(self.dir, 'scripts', 's1', 'grant', no)[0], 0)      # no such command
        self.assertIsNotNone(b.grant(no, 'ui'))
        self.assertIsNone(b.grant(no, 'ui'))                                        # already authorized
        self.assertIs(b.fold()[no]['modify'], True)
        self.assertIs(mod(b.post('request', 'scripts', 'scripts', 'part', instance='s1', parent=no)), True)
        b.done(yes, 's2', 'ok', force=True)
        with self.assertRaises(Conflict):
            b.grant(yes, 'ui')

    def test_cards_changing_the_same_file_are_merged_or_held(self):
        """R13205 (R13176/R13183; the repro: R13074 posted R13077 and R13079, both changing server.py and app.js,
        both ran at once and collided at merge, R13125 redid one): a part that changes a file an open card of the
        same workload changes is merged into it (its ask appended, itself closed once that card is done); one
        whose file a started card changes waits --after it; other files, the poster's own item and `--touches -`
        are left alone."""
        b = Board(self.dir)
        par = b.post('request', 'bk', 'user', 'parent', instance='ui')['id']
        b.claim(par, 'bk', 'p1')
        a = b.post('request', 'bk', 'bk', 'family ids', 'change server.py', instance='p1', parent=par,
                   touches=['src/brickyard/ui/server.py', 'src/brickyard/ui/static/app.js'])
        self.assertNotIn('folded_into', a)                          # the parent it is split from is never a target
        bb = b.post('request', 'bk', 'bk', 'drawer like Tasks', 'the drawer in app.js', instance='p1', parent=par)
        self.assertEqual((bb.get('folded_into'), bb.get('fold_files')), (a['id'], ['app.js']))  # inferred, by tail
        other = b.post('request', 'bk', 'bk', 'board only', instance='p1', parent=par, touches=['src/brickyard/board.py'])
        none = b.post('request', 'bk', 'bk', 'no code, app.js only cited', instance='p1', parent=par, touches=[])
        items = b.fold()
        self.assertNotIn('folded_into', other)
        self.assertNotIn('folded_into', none)
        merged, held = items[a['id']], items[bb['id']]
        self.assertIn(f'--- {bb["id"]} merged into this card', merged['body'])
        self.assertIn('the drawer in app.js', merged['body'])
        self.assertEqual(merged['folded'], [bb['id']])
        self.assertEqual((held['state'], held['waiting']['on'], held['waiting']['pending']),
                         ('claimed', [f'after:{a["id"]}'], [f'after:{a["id"]} (open)']))
        # started: a new card on the same file waits until it lands
        b.claim(a['id'], 'bk', 'w1')
        c = b.post('request', 'bk', 'user', 'tweak app.js again', instance='ui')
        self.assertNotIn('folded_into', c)
        self.assertEqual((c['after'], c['after_overlap']['ids']), ([a['id']], [a['id']]))
        # the merged card closes once the one it joined is done (nothing to merge here)
        b.done(a['id'], 'w1', 'did both', force=True)
        b.settle()
        items = b.fold()
        self.assertEqual(items[bb['id']]['state'], 'done')
        self.assertIn(f'merged into {a["id"]}', items[bb['id']]['result'])

    def test_wait_cycle_refused_on_every_path(self):
        """R15489 (R15470-2): a wait that closes a cycle is refused on every path that adds one, the cycle named;
        before, only the overlap placement avoided one (R15225) and A --after B, then B `ab wait --on after:A`
        were both taken without a word."""
        b = Board(self.dir)
        x = b.post('request', 'bk', 'user', 'B', instance='ui', touches=[])['id']
        a = b.post('request', 'bk', 'user', 'A', instance='ui', after=[x], touches=[])['id']   # A waits on B
        b.claim(x, 'bk', 'w1')
        with self.assertRaises(BoardError) as e:                                            # B waits on A
            b.wait(x, 'w1', [f'after:{a}'], 'n')
        self.assertIn(f'{x} -> {a} -> {x}', str(e.exception))
        self.assertIsNone(b.fold()[x].get('waiting'))
        # a new child of B --after A: B holds its child, the child holds on A, A on B
        with self.assertRaises(BoardError) as e:
            b.post('request', 'bk', 'bk', 'part', instance='w1', parent=x, after=[a], touches=[])
        self.assertIn(f'(new card) -> {a} -> {x} -> (new card)', str(e.exception))
        # a child --after its own parent, and a wait on a child that waits on the card (child:)
        with self.assertRaises(BoardError):
            b.post('request', 'bk', 'bk', 'next', instance='w1', parent=x, after=[x], touches=[])
        c = b.post('request', 'bk', 'bk', 'part', instance='w1', parent=x, touches=[])['id']
        b.claim(c, 'bk', 'w2')
        with self.assertRaises(BoardError) as e:               # c on A, A on B, B on its child c
            b.wait(c, 'w2', [f'after:{a}'], 'n')
        self.assertIn(f'{c} -> {a} -> {x} -> {c}', str(e.exception))

    def test_discuss_only_is_inherited_and_never_granted(self):
        """R7652: a person's Discuss only post is modify False + discuss; a worker's card from an instance holding
        it is Discuss only too (a question to the user: discuss, no modify); Board.grant never lifts it."""
        b = Board(self.dir)
        d = b.post('request', 'scripts', 'user', 'talk x', instance='ui', modify=True, discuss=True)['id']
        it = b.fold()[d]
        self.assertEqual((it['modify'], it.get('discuss')), (False, True))
        b.claim(d, 'scripts', 's1')
        part = b.post('request', 'scripts', 'scripts', 'part', instance='s1', modify=True)['id']
        part = b.fold()[part]
        self.assertEqual((part['modify'], part.get('discuss')), (False, True))
        q = b.post('request', 'user', 'scripts', 'which?', instance='s1', refs=[d])['id']
        q = b.fold()[q]
        self.assertTrue(q.get('discuss'))
        self.assertIsNone(q.get('modify'))
        self.assertIsNone(b.grant(d, 'ui'))
        self.assertIs(b.fold()[d]['modify'], False)
        self.assertIn('modify: discuss', ab(self.dir, 'scripts', 's1', 'show', d)[1])

    def test_user_note_after_claim_must_be_answered(self):
        """R532: a note the user adds after the claim is shown with !! and blocks done/wait until answered."""
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'fix it')
        ab(self.dir, 'user', 'console', 'note', rid, '--text', 'before the claim')          # seq 2: seen at claim
        self.assertEqual(ab(self.dir, 'scripts', 's1', 'claim', rid)[0], 0)
        ab(self.dir, 'user', 'console', 'note', rid, '--text', 'and also the docs')        # seq 4: late
        ab(self.dir, 'scripts', 's1', 'note', rid, '--text', 'progress: halfway')          # an instance's own note
        _, out = ab(self.dir, 'scripts', 's1', 'show', rid)
        self.assertIn('!! note 4 (user): and also the docs', out)
        self.assertIn('note 2 (user): before the claim', out)
        self.assertNotIn('!! note 2', out)
        _, inbox = ab(self.dir, 'scripts', 's1', 'inbox')
        self.assertIn('!! user note 4 on ' + rid, inbox)
        ok = '\n怎么验证: run the tool'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed' + ok))
        self.assertNotEqual(rc, 0)
        self.assertIn('note 4: and also the docs', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', rid, '--on', 'user', *fields(self.dir, 'asked' + ok))
        self.assertNotEqual(rc, 0)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed\nnote 4: docs updated too' + ok))
        self.assertEqual(rc, 0, out)
        _, inbox = ab(self.dir, 'scripts', 's1', 'inbox')
        self.assertNotIn('!!', inbox)

    def test_fields_file_keeps_code_blocks(self):
        """R7512: the result comes in from a file (R9789: the fields file), so backticks and $ reach the board
        untouched (a shell in double quotes ran the code block of pc-family R76 as a command and stored it empty)."""
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'q')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        text = '查看命令：\n\n```\nGet-CimInstance Win32_PageFileUsage | Select $x\n```'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', os.path.join(self.tmp.name, 'missing.json'))
        self.assertNotEqual(rc, 0)
        self.assertIn('cannot read', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, text))
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(self.dir).fold()[rid]['fields']['explain'], text)

    def test_delete_card_is_held_back_once_at_done(self):
        """R3054: done (or a delivering wait) on a user's card asking to delete is refused once with the user's
        sentence; the same call again goes through. Not for agent cards, cards without the words, other families.
        R3438: the skill is the family's own (<family dir>/skills/), as the brickyard family has delete-scope."""
        fam = os.path.join(self.tmp.name, 'brickyard', '_board')
        skill = os.path.join(self.tmp.name, 'brickyard', 'skills', 'delete-scope')
        os.makedirs(skill)
        with open(os.path.join(skill, 'RULE.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\norder: 65\nbrief: you close a card that removes\nwhen: w\ntrigger:\n  - ab-done delete\n'
                     '---\nnot closed yet, once (R3054): {item-id} asks to remove:\n{user-words}\nSay what went.\n')
        res = fields(fam, '已删')
        _, rid = ab(fam, 'user', 'console', 'post', '--to', 'brickyard', '--title', 'x',
                    '--body', 'principles 过时了，删掉')
        ab(fam, 'brickyard', 's1', 'claim', rid)
        Board(fam).post('request', 'user', 'brickyard', 'A or B?', refs=[rid])    # R14066-1: a card to wait on
        rc, out = ab(fam, 'brickyard', 's1', 'wait', rid, '--on', 'user', *res)
        self.assertEqual(rc, 0, out)                     # a wait on the user delivers nothing: not held
        ab(fam, 'brickyard', 's1', 'claim', rid)
        rc, out = ab(fam, 'brickyard', 's1', 'done', rid, *res)
        self.assertNotEqual(rc, 0)
        self.assertIn('R3054', out)
        self.assertIn('principles 过时了，删掉', out)
        rc, out = ab(fam, 'brickyard', 's1', 'done', rid, *res)
        self.assertEqual(rc, 0, out)
        _, rid = ab(fam, 'user', 'console', 'post', '--to', 'brickyard', '--title', 'y', '--body', 'remove page Z')
        ab(fam, 'brickyard', 's2', 'claim', rid)
        rc, out = ab(fam, 'brickyard', 's2', 'wait', rid, '--on', 'merges:1', *res)
        self.assertNotEqual(rc, 0)
        self.assertIn('> remove page Z', out)
        for poster, body, board in (('brickyard', '删掉 X', fam), ('user', '加一个 X', fam),
                                    ('user', '删掉 X', os.path.join(self.tmp.name, 'other', '_board'))):
            _, rid = ab(board, poster, 'p', 'post', '--to', 'brickyard', '--title', 'z', '--body', body)
            ab(board, 'brickyard', 's3', 'claim', rid)
            rc, out = ab(board, 'brickyard', 's3', 'done', rid, *res)
            self.assertEqual(rc, 0, (poster, body, board, out))

    def test_concurrent_posts_gapless(self):
        def worker(k):
            return [ab(self.dir, f'w{k}', f'i{k}', 'post', '--to', 'x', '--kind', 'notice', '--title', f'{k}-{j}')[0]
                    for j in range(25)]
        with ThreadPoolExecutor(8) as ex:
            rcs = [rc for rs in ex.map(worker, range(8)) for rc in rs]
        self.assertEqual(set(rcs), {0})
        evs = Board(self.dir).events()
        self.assertEqual([e['seq'] for e in evs], list(range(1, 201)))
        self.assertEqual(len({e['id'] for e in evs}), 200)
        self.assertEqual(len({e['title'] for e in evs}), 200)

    def test_claim_race_one_winner(self):
        rc, rid = ab(self.dir, 'female', 'f1', 'post', '--to', 'scripts', '--title', 'add retry')
        self.assertEqual(rc, 0)
        with ThreadPoolExecutor(6) as ex:
            res = list(ex.map(lambda k: ab(self.dir, 'scripts', f's{k}', 'claim', rid), range(6)))
        self.assertEqual(sorted(r[0] for r in res), [0] + [3] * 5, res)

    def test_wrong_addressee_cannot_claim(self):
        _, rid = ab(self.dir, 'female', 'f1', 'post', '--to', 'scripts', '--title', 't')
        self.assertEqual(ab(self.dir, 'male', 'm1', 'claim', rid)[0], 4)
        Board(self.dir).assign(rid, 'bob', 'x')     # a member's card: only that member's runner takes it, on their quota
        self.assertEqual(ab(self.dir, 'scripts', 's1', 'claim', rid)[0], 3)

    def test_lease_expiry_returns_item_after_crash(self):
        t0 = 1_000_000
        _, rid = ab(self.dir, 'female', 'f1', 'post', '--to', 'scripts', '--title', 't', now=t0)
        log = fake(self.dir, 'scripts', 'crashy', [{'claim': rid, 'lease': '60s'}, {'exit': 9}], now=t0)
        self.assertEqual(log[0]['rc'], 0)
        self.assertEqual(ab(self.dir, 'scripts', 's2', 'claim', rid, now=t0 + 30)[0], 3)   # lease still valid
        self.assertEqual(ab(self.dir, 'scripts', 's2', 'claim', rid, now=t0 + 61)[0], 0)   # expired -> open
        self.assertEqual(ab(self.dir, 'scripts', 'crashy', 'done', rid, *fields(self.dir, 'x'), now=t0 + 62)[0], 3)

    def test_activity_renews_lease(self):
        c = Clock()
        b = Board(self.dir, clock=c)
        rid = b.post('request', 'scripts', 'female', 't')['id']
        b.claim(rid, 'scripts', 's1', lease_s=60)
        c.t += 50
        compute(b, 'scripts', 's1')          # a turn by the holder touches alive/
        c.t += 50
        self.assertEqual(b.fold()[rid]['state'], 'claimed')
        c.t += 61
        self.assertEqual(b.fold()[rid]['state'], 'open')

    def test_reply_reaches_poster_without_a_message(self):
        log = fake(self.dir, 'female', 'f1', [{'post': {'to': 'scripts', 'title': 'restart bot'}}])
        rid = log[0]['out']
        fake(self.dir, 'scripts', 's1', [{'claim': 'first_open'}, {'done': 'held', 'result': '脚本/bot.py fixed'}])
        _, out = ab(self.dir, 'female', 'f1', 'inbox')
        self.assertIn(f'{rid} done: ', out)            # R9789: the conclusion line, then the explain
        self.assertIn('脚本/bot.py fixed', out)

    def test_dependencies_hide_unready_items(self):
        _, r1 = ab(self.dir, 'main', 'm', 'post', '--to', 'scripts', '--title', 'calibrate')
        _, r2 = ab(self.dir, 'main', 'm', 'post', '--to', 'scripts', '--title', 'ablation', '--after', r1)
        _, out = ab(self.dir, 'scripts', 's1', 'inbox')
        self.assertIn(f'1 open for scripts: {r1}', out)
        self.assertIn(f'waits on {r1}', out)
        ab(self.dir, 'scripts', 's1', 'claim', r1)
        ab(self.dir, 'scripts', 's1', 'done', r1, *fields(self.dir))
        _, out = ab(self.dir, 'scripts', 's1', 'inbox')
        self.assertIn(f'1 open for scripts: {r2}', out)

    def test_torn_last_line_is_ignored(self):
        b = Board(self.dir)
        b.post('notice', 'x', 'y', 'ok')
        with open(b.log, 'a', encoding='utf-8') as fh:
            fh.write('{"seq": 2, "op": "po')
        self.assertEqual(len(b.fold()), 1)
        # R13890 (R13868-4): the next event starts its own line instead of being glued onto the half line
        rid = b.post('notice', 'x', 'y', 'after the torn line')['id']
        self.assertEqual(rid, 'N2')
        self.assertIn(rid, b.fold())
        b.post('notice', 'x', 'y', 'and the next')
        self.assertEqual(len(b.fold()), 3)

    def test_cas_in_process(self):
        b = Board(self.dir, clock=Clock())
        rid = b.post('request', 'scripts', 'female', 't')['id']
        b.claim(rid, 'scripts', 'a')
        with self.assertRaises(Conflict):
            b.claim(rid, 'scripts', 'b')

# --- R8586 (the user, R8573-2, authorized R8581; was test_checklist_chain.py): handing in a checklist, every item of
# the nearest list along the Quote chain must be copied or named on the `dropped:` line, else `ab done` / `ab wait`
# refuse it.
OLD_CHECKLIST = ('R8524-1 | 设置里地址写死成固定地址\n'
                 'R8524-2 | 左上角加 join 按钮，点了出申请 | after R8524-1\n'
                 'dropped: none')


if __name__ == '__main__':
    unittest.main()
