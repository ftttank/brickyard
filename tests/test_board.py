"""Core protocol tests. Zero tokens: real CLI in subprocesses + fake agents.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import contextlib
import io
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

from brickyard import cli, identity  # noqa: E402
from brickyard.board import Board, BoardError, Conflict  # noqa: E402
from brickyard.board_text import parse_checklist  # noqa: E402
from brickyard.inbox import compute  # noqa: E402
from brickyard.thread_context import checklist_missing, nearest_checklist  # noqa: E402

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

    def test_intent_is_gone(self):
        """R4035: `--intent` is no option any more, and an old event's `intent` is not read (nor shown)."""
        code, _ = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'why x', '--intent', 'ask')
        self.assertNotEqual(code, 0)
        b = Board(self.dir)
        b.post('request', 'x', 'user', 'new one', instance='ui')
        seq = b.last_seq(b.events())
        old = {'seq': seq + 1, 't': 1.0, 'op': 'post', 'id': f'R{seq + 1}', 'kind': 'request', 'to': 'x',
               'from': 'user', 'title': 'old ask', 'intent': 'ask'}       # as written before R4035
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(old) + '\n')
        self.assertNotIn('intent', b.fold()[old['id']])
        self.assertNotIn('intent:', ab(self.dir, 'x', 'x1', 'show', old['id'])[1])

    def test_events_shared_reads_only_what_was_appended(self):
        """R15797: Board.events_shared (the board service's scan) = events(), each line parsed once per process:
        appends are read on their own, a half last line is answered but read again once whole, a torn line is
        skipped, and a log rewritten by compact() (or in place) is read again whole."""
        from brickyard import board as board_mod
        b = Board(self.dir, clock=Clock())
        b.post('request', 'x', 'user', 'one', instance='ui')
        first = b.events_shared()
        self.assertEqual(first, b.events())
        b.post('request', 'x', 'user', 'two', instance='ui')
        second = b.events_shared()
        self.assertEqual(second, b.events())
        self.assertIs(second[0], first[0])                 # the old line was not parsed again
        self.assertEqual(len(first), 1)                    # an earlier answer is not changed by a later one
        half = json.dumps({'seq': 99, 't': 1.0, 'op': 'note', 'id': 'R1', 'text': 'x'})
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(half[:20])                            # a write cut off mid-line
        self.assertEqual(b.events_shared(), b.events())
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write('\n' + half + '\n')                   # Board.append starts the next event on its own line
        self.assertEqual(b.events_shared(), b.events())
        self.assertEqual(b.events_shared()[-1]['seq'], 99)
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(half[:-1])                            # a whole event, its newline not written yet
        self.assertEqual(b.events_shared(), b.events())
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write('}\n')
        self.assertEqual(b.events_shared(), b.events())
        kept = b.events()[1:]
        board_mod.atomic_write(b.log, ''.join(json.dumps(e) + '\n' for e in kept))   # as compact() rewrites it
        self.assertEqual(b.events_shared(), kept)
        with open(b.log, 'r+', encoding='utf-8', newline='\n') as fh:   # rewritten in place, longer than before
            fh.write(json.dumps(dict(kept[0], title='changed')) + '\n' + ''.join(json.dumps(e) + '\n' for e in kept))
        self.assertEqual(b.events_shared(), b.events())
        self.assertEqual(b.events_shared()[0]['title'], 'changed')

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

    def test_alive_opens_a_mark_again_only_when_it_changed(self):
        """R16669: an old mark is read once; a changed one, and one written just now, are read again."""
        clock = Clock()
        b = Board(self.dir, clock=clock)
        b.touch('old')
        path = os.path.join(self.dir, 'alive', 'old')
        os.utime(path, (1000, 1000))
        self.assertEqual(b.alive(), {'old': clock.t})
        with mock.patch('builtins.open', side_effect=AssertionError('opened again')):
            self.assertEqual(b.alive(), {'old': clock.t})
        for _ in range(3):                                     # same size, maybe the same time stamp
            clock.t += 1
            b.touch('old')
            self.assertEqual(b.alive(), {'old': clock.t})
        os.remove(path)
        self.assertEqual(b.alive(), {})

    def test_cancelled_question_releases_after(self):
        """R7525 = A: a card --after a question to the user that gets cancelled starts as if it were answered;
        one --after a cancelled task card still waits, and `ab cancel` lists it."""
        from brickyard.board import deps_done
        from brickyard.inbox import compute as _c  # noqa: F401  (inbox's _ready goes through deps_done)
        _, q = ab(self.dir, 'w', 'w1', 'post', '--to', 'user', '--title', 'which one?')
        _, task = ab(self.dir, 'w', 'w1', 'post', '--to', 'x', '--title', 'prep')
        q, task = q.split()[0], task.split()[0]
        _, a = ab(self.dir, 'w', 'w1', 'post', '--to', 'x', '--title', 'after q', '--after', q)
        _, c = ab(self.dir, 'w', 'w1', 'post', '--to', 'x', '--title', 'after task', '--after', task)
        a, c = a.split()[0], c.split()[0]
        items = Board(self.dir).fold()
        self.assertFalse(deps_done(items[a], items))
        code, out = ab(self.dir, 'w', 'w1', 'cancel', q, '--reason', 'not needed')
        self.assertEqual(code, 0)
        self.assertNotIn('wait on', out)
        code, out = ab(self.dir, 'w', 'w1', 'cancel', task, '--reason', 'dropped')
        self.assertEqual(code, 0)
        self.assertIn(f'1 open card(s) wait on {task}', out)
        self.assertIn(c, out)
        items = Board(self.dir).fold()
        self.assertTrue(deps_done(items[a], items))
        self.assertFalse(deps_done(items[c], items))

    def test_old_change_words_renamed(self):
        """R3939 / R3954: kind `change` is now `changed` (FYI). A new post with the old word is refused with what
        to use instead; events from before the rename read with the new word."""
        code, out = ab(self.dir, 'w', 'w1', 'post', '--to', 'x', '--kind', 'change', '--title', 'fix it')
        self.assertNotEqual(code, 0)
        self.assertIn('work for someone = `--kind request`', out)
        code, cid = ab(self.dir, 'w', 'w1', 'post', '--to', 'x', '--kind', 'changed', '--title', 'did it')
        self.assertEqual((code, cid[0]), (0, 'C'))
        b = Board(self.dir)
        seq = b.last_seq(b.events())
        old = {'seq': seq + 1, 't': 1.0, 'op': 'post', 'id': f'C{seq + 1}', 'kind': 'change', 'to': 'x', 'from': 'w',
               'title': 'old fyi'}       # as written before the rename
        with open(b.log, 'a', encoding='utf-8', newline='\n') as fh:
            fh.write(json.dumps(old) + '\n')
        items = b.fold()
        self.assertEqual(items[old['id']]['kind'], 'changed')
        self.assertIn(old['id'], ab(self.dir, 'x', 'x1', 'list', '--state', 'all', '--kind', 'change')[1])

    def test_modify_prompts_goes_to_the_cards_a_review_sets_off(self):
        """R16901 (R16888-7; R14110, R15980: the fixes of two reviews closed with "needs Allow changes"): what a
        review posts may correct prompts as it may, never more; the user's answer still lifts it to everything."""
        b = Board(self.dir)
        mod = lambda i: b.fold()[i]['modify']   # noqa: E731
        post = lambda **k: b.post('request', 'scripts', 'scripts', 'fix the rule', **k)['id']   # noqa: E731
        review = b.post('request', 'scripts', 'reconcile', 'knowledge: x', type='knowledge-review',
                        modify='prompts')['id']
        b.claim(review, 'scripts', 's1')
        fix = post(instance='s1', parent=review, modify=True)
        self.assertEqual((mod(review), mod(fix)), ('prompts', 'prompts'))
        self.assertIn('modify: prompts (', ab(self.dir, 'scripts', 's1', 'show', fix)[1])
        self.assertEqual(mod(b.post('request', 'scripts', 'daemon', 'goes on', parent=fix)['id']), 'prompts')
        # a worker cannot state it, and next to an unauthorized card it is not authorized
        no = b.post('request', 'scripts', 'user', 'why', instance='ui', modify=False)['id']
        b.claim(no, 'scripts', 's2')
        self.assertIs(mod(post(instance='s2', modify='prompts')), False)
        b.claim(fix, 'scripts', 's2')
        self.assertIs(mod(post(instance='s2')), False)
        self.assertIsNotNone(b.grant(fix, 'ui'))
        self.assertIs(mod(fix), True)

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

    def test_part_never_merged_into_a_card_that_waits_on_its_ancestor(self):
        """R15225 (repro: R15007/R15008, parts of R14510 under R14488, were merged into R14498, which is
        --after R14488: R14498 waited on R14488, R14488 on R14510, R14510 on its parts, the parts on R14498): a
        card whose after chain (or the children of a card in it) reaches the new card's ancestor or the poster's
        held card is neither a merge target nor an --after target."""
        b = Board(self.dir)
        top = b.post('request', 'bk', 'user', 'refactor', instance='ui')['id']
        b.claim(top, 'bk', 'p0')
        step = b.post('request', 'bk', 'bk', 'step 3', instance='p0', parent=top, touches=[])['id']
        # (not a child of top: a child --after its own parent is a cycle, refused since R15489)
        later = b.post('request', 'bk', 'user', 'after the refactor', instance='ui', after=[top],
                       touches=['src/brickyard/ui/server.py'])['id']
        sib = b.post('request', 'bk', 'user', 'after a sibling of the refactor', instance='ui', after=[step],
                     touches=['src/brickyard/runner.py'])['id']
        b.claim(step, 'bk', 'p1')
        part = b.post('request', 'bk', 'bk', 'part B', instance='p1', parent=step,
                      touches=['src/brickyard/ui/server.py', 'src/brickyard/runner.py'])
        self.assertNotIn('folded_into', part)          # later waits on top, top on step, step on part
        self.assertEqual(part.get('after') or [], [])
        b.claim(later, 'bk', 'w1')                      # started: still no --after on it (same cycle)
        b.claim(sib, 'bk', 'w2')
        part2 = b.post('request', 'bk', 'bk', 'part C', instance='p1', parent=step,
                       touches=['src/brickyard/ui/server.py', 'src/brickyard/runner.py'])
        self.assertEqual(part2.get('after') or [], [])
        # a card outside that chain is still a target
        free = b.post('request', 'bk', 'user', 'unrelated', instance='ui', touches=['src/brickyard/x.py'])['id']
        part3 = b.post('request', 'bk', 'bk', 'part D', instance='p1', parent=step, touches=['src/brickyard/x.py'])
        self.assertEqual(part3.get('folded_into'), free)

    def _two_plans(self, b):
        """-> two plan cards (each an authorized round Quoting an unauthorized one), claimed by p1 and p2."""
        out = []
        for n in ('1', '2'):
            talk = b.post('request', 'bk', 'user', 'talk ' + n, instance='ui', modify=False, touches=[])['id']
            pid = b.post('request', 'bk', 'user', 'plan ' + n, instance='ui', refs=[talk], touches=[])['id']
            b.claim(pid, 'bk', 'p' + n)
            out.append(pid)
        return out

    def test_cards_of_different_plans_are_ordered_not_merged(self):
        """R16676 (R16623-4): a plan goes live as a whole, so a card merged into another plan's card would go live
        with that plan. Same file, different plans: the later card waits --after the earlier one; a card under no
        plan differs from one in a plan; within one plan they are merged as before."""
        b = Board(self.dir)
        p1, p2 = self._two_plans(b)
        a = b.post('request', 'bk', 'bk', 'a', instance='p1', parent=p1, touches=['src/x.py'])['id']
        c = b.post('request', 'bk', 'bk', 'c', instance='p2', parent=p2, touches=['src/x.py'])
        self.assertNotIn('folded_into', c)
        self.assertEqual((c['after'], c['after_overlap']), ([a], {'ids': [a], 'files': ['src/x.py']}))
        free = b.post('request', 'bk', 'user', 'no plan', instance='ui', touches=['src/x.py'])
        self.assertNotIn('folded_into', free)
        self.assertEqual(free['after'], [a, c['id']])
        # the same plan: merged
        d = b.post('request', 'bk', 'bk', 'd', instance='p2', parent=p2, touches=['src/x.py'])
        self.assertEqual(d.get('folded_into'), c['id'])
        # a new plan card is a plan of its own: never merged into a card of no plan, nor one of no plan into it
        n = b.post('request', 'bk', 'user', 'no plan', instance='ui', touches=['src/y.py'])['id']
        talk = b.post('request', 'bk', 'user', 'talk 3', instance='ui', modify=False, touches=[])['id']
        p3 = b.post('request', 'bk', 'user', 'plan 3', instance='ui', refs=[talk], touches=['src/y.py', 'src/z.py'])
        self.assertNotIn('folded_into', p3)
        self.assertEqual(p3['after'], [n])
        m = b.post('request', 'bk', 'user', 'no plan either', instance='ui', touches=['src/z.py'])
        self.assertNotIn('folded_into', m)
        self.assertEqual(m['after'], [p3['id']])

    def test_two_plans_never_wait_on_each_other(self):
        """R16676: waiting on a card of another plan lasts until that plan is live, i.e. until all its cards are done:
        a card of plan 1 is not put --after a card of plan 2 when plan 2 already waits on plan 1 (through any
        card of it), and such a wait set by hand is refused."""
        b = Board(self.dir)
        p1, p2 = self._two_plans(b)
        a = b.post('request', 'bk', 'bk', 'a', instance='p1', parent=p1, touches=['src/x.py'])['id']
        c = b.post('request', 'bk', 'bk', 'c', instance='p2', parent=p2, touches=['src/x.py', 'src/y.py'])
        self.assertEqual(c['after'], [a])
        e = b.post('request', 'bk', 'bk', 'e', instance='p1', parent=p1, touches=['src/y.py'])
        self.assertNotIn('folded_into', e)
        self.assertEqual(e['after'], [])                      # c waits for plan 1 to land, and e is part of it
        with self.assertRaises(BoardError) as err:
            b.post('request', 'bk', 'bk', 'by hand', instance='p1', parent=p1, after=[c['id']], touches=[])
        self.assertIn(f'{c["id"]} -> plan/{p1} -> (new card)', str(err.exception))
        b.claim(e['id'], 'bk', 'w1')
        with self.assertRaises(BoardError):
            b.wait(e['id'], 'w1', [f'after:{c["id"]}'], 'n')

    def test_merge_target_never_put_after_a_card_waiting_on_it(self):
        """R16676: the new card joins `a` (no plan); a plan's card on the same file already waits on `a`, so `a`
        does not get it as --after."""
        b = Board(self.dir)
        p1, _ = self._two_plans(b)
        a = b.post('request', 'bk', 'user', 'a', instance='ui', touches=['src/x.py'])['id']
        c = b.post('request', 'bk', 'bk', 'c', instance='p1', parent=p1, touches=['src/x.py'])
        self.assertEqual(c['after'], [a])
        d = b.post('request', 'bk', 'user', 'd', instance='ui', touches=['src/x.py'])
        self.assertEqual((d.get('folded_into'), d.get('fold_after')), (a, None))
        self.assertEqual(b.fold()[a]['after'], [])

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

    def test_wait_without_cycle_still_taken(self):
        """R15489: what does not close a cycle is taken as before (after:/child:/children on unrelated cards)."""
        b = Board(self.dir)
        x = b.post('request', 'bk', 'user', 'B', instance='ui', touches=[])['id']
        a = b.post('request', 'bk', 'user', 'A', instance='ui', after=[x], touches=[])['id']
        b.claim(a, 'bk', 'w1', expect='open')
        b.wait(a, 'w1', [f'after:{x}'], 'n')                    # A on B twice over: no cycle
        b.claim(x, 'bk', 'w2')
        c = b.post('request', 'bk', 'bk', 'part', instance='w2', parent=x, touches=[])['id']
        b.wait(x, 'w2', ['children', f'child:{c}'], 'n')
        self.assertEqual(b.fold()[x]['waiting']['on'], ['children', f'child:{c}'])

    def test_merged_card_goes_back_when_its_target_is_cancelled(self):
        """R13205: the card it was merged into is cancelled, so its ask was never done: it is open again."""
        b = Board(self.dir)
        a = b.post('request', 'bk', 'user', 'x', instance='ui', touches=['src/a.py'])['id']
        m = b.post('request', 'bk', 'user', 'y', instance='ui', touches=['src/a.py'])
        self.assertEqual(m['folded_into'], a)
        b.cancel(a, 'ui', 'no')
        b.settle()
        it = b.fold()[m['id']]
        self.assertEqual((it['state'], it['waiting'], it.get('folded_into'), it.get('given')), ('open', None, None, None))

    def test_touches_inferred_from_code_paths(self):
        """R13205: the files a card names: code paths and names (a repo: prefix and :line dropped), not generic
        bare names, not docs; `--touches -` = no code."""
        from brickyard.board_overlap import infer_touches, parse_touches, same_file
        got = infer_touches('fix brickyard:src/brickyard/board.py:440', 'and app.js, __init__.py, notes.md, x/__init__.py')
        self.assertEqual(got, ['src/brickyard/board.py', 'app.js', 'x/__init__.py'])
        self.assertEqual(parse_touches('-'), [])
        self.assertIsNone(parse_touches(None))
        self.assertEqual(parse_touches('a.py, B\\c.js'), ['a.py', 'b/c.js'])
        self.assertTrue(same_file('app.js', 'src/ui/static/app.js'))
        self.assertFalse(same_file('p.js', 'src/ui/static/app.js'))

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

    def test_knowledge_line_required_next_to_findings(self):
        """R1025: a family board next to findings.md refuses done/wait (also --qa) without a 'knowledge:' line.
        R9789: the fields file needs a non-empty `knowledge` on every board (result_schema.json); findings.md alone
        takes any value, so only the empty and the missing one are refused."""
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'fix it')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='whatever'), '--qa')
        self.assertEqual(rc, 0, out)                       # no findings.md: nowhere to put knowledge, no check
        with open(os.path.join(self.tmp.name, 'findings.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Findings\n')
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'fix more')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        for args in (('done', rid, *fields(self.dir, 'fixed', knowledge=''), '--qa'),
                     ('wait', rid, '--on', 'user', *fields(self.dir, 'asked', knowledge=''))):
            rc, out = ab(self.dir, 'scripts', 's1', *args)
            self.assertNotEqual(rc, 0)
            self.assertIn('knowledge is empty', out)
            self.assertIn('This field: - `"knowledge"', out)     # R6802: that field's line of the brief, no other
            self.assertNotIn('`"basis"', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed\n知识：无', knowledge=None))
        self.assertNotEqual(rc, 0)                         # R9109-3: a line in explain is not the field
        self.assertIn('knowledge is missing', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='无'))
        self.assertEqual(rc, 0, out)
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'once more')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='none'))
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(self.dir).fold()[rid]['fields']['knowledge'], 'none')
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'again')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='### Board compaction'))
        self.assertEqual(rc, 0, out)
        from brickyard.board import knowledge_missing
        self.assertEqual(knowledge_missing(self.tmp.name, 'x'), '')    # not a _board directory

    def test_old_per_field_options_are_gone(self):
        """R9789 (R9299): `ab done/wait` take the result only as a fields file; --result is an unknown option."""
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'fix it')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        for args in (('done', rid, '--result', 'x'), ('wait', rid, '--on', 'user', '--result', 'x'),
                     ('done', rid, *fields(self.dir), '--conclusion', 'c')):
            rc, out = ab(self.dir, 'scripts', 's1', *args)
            self.assertNotEqual(rc, 0)
            self.assertIn('unrecognized arguments', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid)
        self.assertNotEqual(rc, 0)
        self.assertIn('--fields-file <path> is required', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

    def test_sources_line_in_explain_is_refused_on_plan_family_board(self):
        """R6802: on a plan family's board the sources go in basis[].from; a labelled line in explain is refused."""
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'how do others do X?')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        B = [{'fact': 'none (a lookup)', 'from': 'https://a.example'}]
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid,
                     *fields(self.dir, 'like this\n来源: https://a.example', 'so', B), '--qa')
        self.assertNotEqual(rc, 0)
        self.assertIn('explain has a line labelled sources', out)
        self.assertIn('basis[].from', out)
        self.assertIn('This field: - `"explain"', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'like this', 'so', B), '--qa')
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(self.dir).fold()[rid]['fields']['basis'], B)

    def test_result_holds_no_records_on_plan_family_board(self):
        """R6802: `--result` is what the user reads. On a plan family's board a file name, a function name or a
        commit id in it is refused (they go in --changes / --sources), unless the card's own words use the name
        or it sits in a fenced code block; the record fields are stored in the details block under the answer."""
        from brickyard.board import compose_fields, records_in_answer, split_details
        self.assertEqual(compose_fields(' a ', {}), 'a')
        whole = compose_fields('改好了', {'changes': 'c0ffee12 cli.py\ntests: 3 passed', 'recheck': 'x | now 1\n| expected 0',
                                        'knowledge': 'none'})
        self.assertEqual(whole, '改好了\n\n[details]\nchanges: c0ffee12 cli.py\ntests: 3 passed\n'
                                'recheck: x | now 1 | expected 0\nknowledge: none\n[/details]')
        from brickyard.board import has_recheck_line
        self.assertTrue(has_recheck_line(whole))           # the readers of a result still find their line
        self.assertEqual(split_details(whole + '\n\n第二轮\n\n' + compose_fields('', {'sources': 's'})),
                         ('改好了\n\n第二轮', 'changes: c0ffee12 cli.py\ntests: 3 passed\n'
                          'recheck: x | now 1 | expected 0\nknowledge: none\nsources: s'))
        self.assertEqual(records_in_answer('结论先行。数了 2026 年 11 月的 186 条，e.g. 这样；见 https://a.example/x.html'),
                         ([], []))
        self.assertEqual(records_in_answer('改了 src/ui/app.js:102 的 resMd()，提交 d38a636，量 board_compact_after\n'
                                           '```\npython tool.py --x\n```'),
                         ([], ['src/ui/app.js:102', 'resMd()', 'board_compact_after', 'd38a636']))
        self.assertEqual(records_in_answer('ok\n复查: 数 | 现在 1\n- **knowledge**: none\n[details]')[0],
                         ['recheck', 'knowledge', 'details'])
        card = {'title': '为什么 app.js 慢', 'body': 'resMd() 是什么\n\nQuoting R1: old_name', 'notes': []}
        self.assertEqual(records_in_answer('app.js 里的 resMd() 和 old_name', card), ([], ['old_name']))
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', '为什么结果难懂')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        B = [{'fact': '无（照用户的话改）', 'from': 'none'}]
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', rid, '--on', 'user',
                     *fields(self.dir, '改了 cli.py 的 main()', '改好了', B))
        self.assertNotEqual(rc, 0)
        self.assertIn('conclusion / explain name 2 thing(s)', out)
        self.assertIn('cli.py, main()', out)
        self.assertIn('This field: - `"explain"', out)
        # R19045: a name only in the conclusion is refused too, and the refusal says so
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, '分开收了', '改了 cli.py', B))
        self.assertNotEqual(rc, 0)
        self.assertIn('conclusion / explain name 1 thing(s)', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(
            self.dir, '提交结果的命令现在分开收回答和记录', '改好了', B,
            changes='cli.py main(); tests/test_board.py 1 passed'))
        self.assertEqual(rc, 0, out)
        f = Board(self.dir).fold()[rid]['fields']
        self.assertEqual((f['conclusion'], f['explain'], f['basis'], f['changes']),
                         ('改好了', '提交结果的命令现在分开收回答和记录', B, 'cli.py main(); tests/test_board.py 1 passed'))

    def test_result_that_retells_the_conclusion_or_checklist_is_refused(self):
        """R8590 (R8577 item 7): an answer opening with the conclusion again (most words shared, or its verdict
        repeated, as R8565 did), or listing the checklist's items again, is refused; a normal one is not."""
        from brickyard.board_text import body_repeats_problem
        c8565 = ('是的：授权轮只读被引用那张卡的编号清单，R8531 只列自己3项、R8524 清单在上文里只剩一行结论，'
                 '所以丢了；建议计划卡结尾写累积清单。')
        a8565 = ('是的，清单没有沿着引用链继承下来。这是看板设计上的一个漏洞，不是哪个工人一时疏忽。\n\n一、断在哪里\n'
                 '1. R8524 的界面清单写在 R8524 的结果里。')
        self.assertIn('verdict', body_repeats_problem(c8565, a8565))
        c = '已做：计划卡交卷必填清单一栏，不填或格式错会被退回并指出哪项；合并后生效。'
        self.assertIn('% of its words', body_repeats_problem(c, '计划卡交卷必填清单一栏，不填或格式错会被退回。\n\n细节'))
        # normal answers (R8584's, R8577's style): the opening adds what the conclusion does not say
        self.assertEqual(body_repeats_problem(
            '已做：计划卡交卷必填“清单”一栏（每行 编号|改什么|改哪里|为什么|算做完，另加 dropped 行），不填或格式错会被'
            '退回并指出哪项；合并后生效。',
            '做了 R8573 第 1 项：交卷多了“清单”一栏，计划卡不填交不了卷，格式不对会被退回，退回时说是哪一行、哪一项、'
            '缺了哪一部分。\n\n清单的写法：每项一行。'), '')
        self.assertEqual(body_repeats_problem(
            '不多余：每族一个守护进程加一个控制台是最少配置；唯一要修的是成员网页每秒全量重算。',
            '你担心的负担主要在两处：工人和合并。工人跑在各人机器上，主机只记账。'), '')
        self.assertEqual(body_repeats_problem('第一轮结论', '第一轮要点'), '')       # too short to judge
        cl = ('R8577-6 | 改交卷说明里正文那一条 | start-fields | 不复述 | 开工说明里能看到\n'
              'R8577-7 | 交卷检查正文复述 | cli | 机器挡住 | R8565 被退回\ndropped: none')
        self.assertIn('to-do items again', body_repeats_problem('', '要做的事：\n6. （R8577-6）改交卷说明\n'
                                                                    '7. （R8577-7）交卷检查', cl))
        self.assertIn('to-do items again', body_repeats_problem('', '- 改交卷说明里正文那一条\n- 交卷检查正文复述', cl))
        self.assertEqual(body_repeats_problem('', 'R8577-7 那一项要等 R8584 合并后才能做。', cl), '')
        # through `ab done` on a plan family's board: refused naming explain, then the fixed answer goes in
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', '清单没继承？')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        B = [{'fact': '无（试验）', 'from': 'none'}]
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, a8565, c8565, B))
        self.assertNotEqual(rc, 0)
        self.assertIn('explain opens with the conclusion\'s verdict again', out)
        self.assertIn('This field: - `"explain"', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, a8565.split('\n\n', 1)[1], c8565, B))
        self.assertEqual(rc, 0, out)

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

    def test_conclusion_field_is_what_other_cards_show(self):
        """R6927 (the user, R6957 A): on a plan family's board done / wait need a one-line --conclusion; it heads
        the stored result, and the parent's child-result note and a later card's Thread so far carry it alone."""
        from brickyard.board_text import conclusion_problem, conclusions, short_result
        from brickyard.thread_context import thread_lines
        self.assertEqual(conclusion_problem('一句话'), '')
        self.assertIn('more than one line', conclusion_problem('a\nb'))
        self.assertIn('at most 200', conclusion_problem('x' * 201))
        self.assertIsNone(short_result({'id': 'R1', 'state': 'done', 'result': 'old whole'}))
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')
        _, pid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'parent')
        ab(self.dir, 'scripts', 's1', 'claim', pid)
        cid = ab(self.dir, 'scripts', 's1', 'post', '--to', 'scripts', '--title', 'child', '--parent', pid)[1].split()[0]
        ab(self.dir, 'scripts', 's2', 'claim', cid)
        for c, why in (('', 'conclusion is empty'), ('a\nb', 'does not match')):
            rc, out = ab(self.dir, 'scripts', 's2', 'done', cid, *fields(self.dir, '要点', c))
            self.assertNotEqual(rc, 0)
            self.assertIn(why, out)
            self.assertIn('This field: - `"conclusion"', out)
        # R7936: and a basis (the premises): at least one item, each fact at most 250 chars (result_schema.json)
        for bs, why in (([], 'has 0 item(s)'), ([{'fact': 'x' * 251, 'from': 'R1'}], 'at most 250')):
            rc, out = ab(self.dir, 'scripts', 's2', 'done', cid, *fields(self.dir, '要点', '一句', bs))
            self.assertNotEqual(rc, 0)
            self.assertIn(why, out)
            self.assertIn('This field: - `"basis"', out)
        B1 = [{'fact': '出图约 1.5~7 小时', 'from': 'R163'}]
        Board(self.dir).post('request', 'user', 'scripts', 'A or B?', refs=[cid])    # R14066-1: a card to wait on
        rc, out = ab(self.dir, 'scripts', 's2', 'wait', cid, '--on', 'user', *fields(self.dir, '第一轮要点', '第一轮结论', B1))
        self.assertEqual(rc, 0, out)
        it = Board(self.dir).fold()[cid]
        self.assertEqual(it['waiting']['fields']['conclusion'], '第一轮结论')
        self.assertEqual(it['waiting']['fields']['basis'], B1)
        self.assertEqual(conclusions(it), ['第一轮结论'])
        cid = ab(self.dir, 'scripts', 's1', 'post', '--to', 'scripts', '--title', 'child2', '--parent', pid)[1].split()[0]
        ab(self.dir, 'scripts', 's2', 'claim', cid)
        rc, out = ab(self.dir, 'scripts', 's2', 'done', cid, *fields(
            self.dir, '长长的要点\n- 一\n- 二', '能做，已改好',
            [{'fact': '推翻 R163 的“出图要几小时”：实测 30 分钟', 'from': 'R163'}]))
        self.assertEqual(rc, 0, out)
        items = Board(self.dir).fold()
        self.assertTrue(items[cid]['result'].startswith('能做，已改好\n\n长长的要点'))
        self.assertEqual(items[cid]['fields']['basis'][0]['fact'], '推翻 R163 的“出图要几小时”：实测 30 分钟')
        note = [n['text'] for n in items[pid]['child_results'] if n.get('child') == cid][-1]
        self.assertIn('能做，已改好', note)
        self.assertNotIn('长长的要点', note)                       # the parent gets the line, not the whole
        self.assertNotIn('实测 30 分钟', note)                     # R7891: the parent still shows the line alone
        _, mid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'mid', '--ref', cid)
        _, nid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'next', '--ref', mid)
        items = Board(self.dir).fold()
        text = '\n'.join(thread_lines(items[nid], items)[0])
        self.assertIn('能做，已改好', text)                         # two rounds back: conclusion + basis
        self.assertIn('依据：推翻 R163 的“出图要几小时”：实测 30 分钟', text)
        self.assertNotIn('长长的要点', text)
        self.assertIn(f'ab show {cid}', text)
        text = '\n'.join(thread_lines(items[mid], items)[0])
        self.assertIn('长长的要点', text)                           # the quoted round: its full result

    def test_checklist_field_required_on_a_plan_card(self):
        """R8584 (the user, R8573-1, authorized R8581): a Plan card hands its things to do in --checklist: one
        item per line `<id> | what it is to achieve [| after <ids>]` (R9665: no where / why / done parts) and a
        `dropped:` line; done / wait refuse it empty or malformed, naming the item; other cards may leave it out.
        Stored on the round. An old five-part line still parses to its id, what and after. R9789: handed in as
        the fields file's `checklist` key (the text form is only read, from old rounds and a card's own words)."""
        from brickyard.board_text import parse_checklist
        ok = ('R8524-3 | 在左上角加 join 按钮，点了出申请\n'
              '- R9-1 | 改 start-sort-discuss 规则 | after R8524-3\n'
              'dropped: R8524-1 已做完（R8540）')
        items, dropped = parse_checklist(ok)
        self.assertEqual([i['id'] for i in items], ['R8524-3', 'R9-1'])
        self.assertEqual(items[0], {'id': 'R8524-3', 'what': '在左上角加 join 按钮，点了出申请', 'after': []})
        self.assertEqual(items[1]['after'], ['R8524-3'])
        self.assertEqual(dropped, 'R8524-1 已做完（R8540）')
        old = parse_checklist('R9-1 | 改规则 | start-sort-discuss | 清单丢了 | 有新句 | after R9-2')[0]
        self.assertEqual(old, [{'id': 'R9-1', 'what': '改规则', 'after': ['R9-2']}])
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')
        b = Board(self.dir)
        pid = b.post('request', 'scripts', 'user', 'plan it', instance='ui', discuss=True)['id']
        ab(self.dir, 'scripts', 's1', 'claim', pid)
        C = dict(explain='要点', conclusion='计划', basis=[{'fact': 'none (first round)', 'from': 'none'}])
        rc, out = ab(self.dir, 'scripts', 's1', 'done', pid, *fields(self.dir, **C))
        self.assertNotEqual(rc, 0)
        self.assertIn('checklist is missing', out)
        self.assertIn('This field: - `"checklist"', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', pid, *fields(
            self.dir, **C, checklist=tree({'id': 'R9-1', 'what': 'a'}, {'id': 'R9-1', 'what': 'b'}),
            dropped=[]))
        self.assertNotEqual(rc, 0)
        self.assertIn('checklist[1].id R9-1 is listed twice', out)
        ok = fields(self.dir, **C, checklist=tree({'id': 'R9-1', 'what': 'a'}), dropped=[])
        rc, out = ab(self.dir, 'scripts', 's1', 'done', pid, *ok)    # R12148: no once-refusal of a checklist
        self.assertEqual(rc, 0, out)
        it = Board(self.dir).fold()[pid]
        self.assertEqual([c['id'] for c in it['fields']['checklist']], ['R9-1', 'R9-9'])
        self.assertIn('R9-1 | a', it['result'])
        _, did = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'plain')   # not a Plan card
        ab(self.dir, 'scripts', 's1', 'claim', did)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', did, *fields(self.dir, **C))
        self.assertEqual(rc, 0, out)
        pid = b.post('request', 'scripts', 'user', 'plan it too', instance='ui', discuss=True)['id']
        ab(self.dir, 'scripts', 's2', 'claim', pid)     # a Plan card with an empty checklist: nothing to check
        rc, out = ab(self.dir, 'scripts', 's2', 'done', pid, *fields(self.dir, **C, checklist=[], dropped=[]))
        self.assertEqual(rc, 0, out)

    def test_knowledge_dir_line_must_name_an_entry(self):
        """R1351: with knowledge/, a knowledge line must name an entry (slug or title under knowledge/, or a
        findings.md ### heading) or say none; without findings.md the dir alone turns the check on."""
        from brickyard.board import knowledge_missing
        kd = os.path.join(self.tmp.name, 'knowledge')
        os.makedirs(kd)
        with open(os.path.join(kd, 'board-compaction.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\ntitle: "Board compaction (R700, 2026-11-01)"\nevidence: R700\n---\nbody\n')
        with open(os.path.join(kd, 'quoted.md'), 'w', encoding='utf-8') as fh:     # JSON-quoted (R1350 tool)
            fh.write('---\ntitle: "The \\"ab\\" CLI \\u2192 board"\nevidence: R1\n---\n')
        with open(os.path.join(self.tmp.name, 'findings.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Findings\n\n### Old heading kept\n')
        root = self.dir
        self.assertEqual(knowledge_missing(root, ''), kd)
        self.assertEqual(knowledge_missing(root, 'made up title'), kd)
        for ok in ('board-compaction', 'board-compaction.md', 'Board compaction (R700, 2026-11-01)',
                   '### Board compaction', 'Old heading kept', 'none', 'The "ab" CLI → board', '无',
                   'none (pure fix)'):
            self.assertEqual(knowledge_missing(root, ok), '', ok)      # R9109-3: the field's value itself
        os.remove(os.path.join(self.tmp.name, 'findings.md'))
        self.assertEqual(knowledge_missing(root, 'x'), kd)                 # knowledge/ alone turns it on
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'k')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='nope nope'))
        self.assertNotEqual(rc, 0)
        self.assertIn('knowledge names no entry under', out)
        self.assertIn('knowledge/', out)
        self.assertIn('plan knowledge near', out)       # R6802: the knowledge field's line of the brief
        self.assertIn('Choose one: merge into an entry above', out)     # R6636: merge / new / none
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, 'fixed', knowledge='board-compaction'))
        self.assertEqual(rc, 0, out)

    def test_late_user_notes_helper(self):
        from brickyard.board import late_user_notes
        it = {'state': 'claimed', 'claim_t': 10, 'waiting': None,
              'notes': [{'t': 5, 'seq': 2, 'from': 'user', 'text': 'early'},
                        {'t': 11, 'seq': 4, 'from': 'user', 'text': 'late'},
                        {'t': 12, 'seq': 5, 'from': 'human', 'text': 'later'},
                        {'t': 13, 'seq': 6, 'from': 'scripts', 'text': 'note 5: done that'}]}
        self.assertEqual([n['seq'] for n in late_user_notes(it)], [4])
        self.assertEqual(late_user_notes(it, '备注 4：改了'), [])
        self.assertEqual(late_user_notes(dict(it, state='done')), [])

    def test_answer_left_in_note(self):
        """R2630 repro (R2512): the design answer sat in an agent note; done said only '设计思路已在 note 里回答'."""
        from brickyard.board import answer_left_in_note
        long = '回答你的问题：' + '它是这样设计的。' * 40
        it = {'notes': [{'seq': 7, 'from': 'user', 'text': '4 这个功能设计的时候是怎么想的' * 20},
                        {'seq': 9, 'from': None, 'text': long},
                        {'seq': 11, 'from': 'scripts', 'text': 'short'}]}
        for ptr in ('4) PR 审查没删，设计思路已在 note 里回答', '详见 note 9', 'answered in the note above',
                    'see note 9 for the design'):
            self.assertEqual([n['seq'] for n in answer_left_in_note(it, ptr)], [9], ptr)
        for ok in ('note 7: 已回答，设计是……', '4) PR 审查没删。设计思路：守护进程轮询发卡……', ''):
            self.assertEqual(answer_left_in_note(it, ok), [], ok)   # R532 note lines and real answers pass
        self.assertEqual(answer_left_in_note({'notes': it['notes'][::2]}, '已在 note 里回答'), [])  # no long agent note
        _, rid = ab(self.dir, 'user', 'console', 'post', '--to', 'scripts', '--title', 'q')
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        ab(self.dir, 'scripts', 's1', 'note', rid, '--text', long)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, '设计思路已在 note 里回答'))
        self.assertNotEqual(rc, 0)
        self.assertIn('R2630', out)
        self.assertIn('explain points to a note', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', rid, '--on', 'user', *fields(self.dir, 'see the note'))
        self.assertNotEqual(rc, 0)
        self.assertIn('not wait', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(self.dir, '设计思路：' + long))
        self.assertEqual(rc, 0, out)

    def test_delete_words_are_the_users_own(self):
        """R3054: the sentences of the user's own words (before a Quote's block) that ask to remove something."""
        from brickyard.board import delete_words
        body = ('AI-handled by type:\n#triage 27\n#codify-review 1这个也要删掉；你的skill候选是什么意思\n\n'
                'Quoting R2860 (x), its result:\n> 现在已经整套删掉，delete all')
        self.assertEqual(delete_words({'from': 'user', 'title': 't', 'body': body}), ['#codify-review 1这个也要删掉；'])
        self.assertEqual(delete_words({'from': 'user', 'title': 'Please remove the X page. Keep Y.', 'body': ''}),
                         ['Please remove the X page.'])
        self.assertEqual(delete_words({'from': 'brickyard', 'title': '删掉 X', 'body': '删掉 X'}), [])  # not the user's
        self.assertEqual(delete_words({'from': 'user', 'title': 'q', 'body': body.split('#codify')[0]}), [])

    def test_reflect_card_template_is_not_a_delete_ask(self):
        """R3109: a Reflect card's body is the generated template (`delete` candidates, "remove mechanism", each
        skill's stale_if), posted as from=user; it is not the user asking to delete, so done is not held back."""
        from brickyard.board import delete_words
        from brickyard.plan import REFLECT_TYPE, manual_body
        from brickyard.control.planupkeep import TRIM_TYPE, BUDGET_TYPE
        from brickyard.control.knowstale import REVIEW_TYPE
        from brickyard.board_text import TEMPLATE_TYPES
        self.assertLessEqual({REFLECT_TYPE, TRIM_TYPE, BUDGET_TYPE, REVIEW_TYPE}, TEMPLATE_TYPES)
        body = manual_body('C:/x/brickyard', 'reflect')
        title = 'Reflect: review the records, propose what to delete, merge, then add (needs your approval)'
        self.assertTrue(delete_words({'from': 'user', 'title': title, 'body': body}))   # the words alone would trip
        self.assertEqual(delete_words({'from': 'user', 'title': title, 'body': body, 'type': REFLECT_TYPE}), [])
        fam = os.path.join(self.tmp.name, 'brickyard', '_board')     # the family the gate applies to
        rid = Board(fam).post('request', 'brickyard', 'user', title, body, type=REFLECT_TYPE)['id']
        ab(fam, 'brickyard', 's1', 'claim', rid)
        rc, out = ab(fam, 'brickyard', 's1', 'done', rid, *fields(fam, '无可提议'))
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(fam).fold()[rid]['state'], 'done')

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

    def test_offline_workload_gets_item_once(self):
        _, rid = ab(self.dir, 'female', 'f1', 'post', '--to', 'scripts', '--title', 'mirror pathing')
        rc, out1 = ab(self.dir, 'scripts', 'new-instance', 'inbox')
        self.assertIn(rid, out1)
        self.assertIn('new request', out1)
        _, out2 = ab(self.dir, 'scripts', 'new-instance', 'inbox')
        self.assertNotIn('new request', out2)
        self.assertIn(f'1 open for scripts: {rid}', out2)   # level-triggered reminder stays
        _, other = ab(self.dir, 'scripts', 'second-instance', 'inbox')
        self.assertIn('new request', other)                  # cursors are per instance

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

    def test_decision_read_tracking(self):
        _, d = ab(self.dir, 'main', 'm', 'post', '--to', '*', '--kind', 'decision', '--title', 'freeze map edits')
        _, out = ab(self.dir, 'female', 'f1', 'inbox')
        self.assertIn('1 decision(s) not marked read', out)
        ab(self.dir, 'female', 'f1', 'read', d)
        _, out = ab(self.dir, 'female', 'f1', 'inbox')
        self.assertNotIn('decision(s)', out)
        _, own = ab(self.dir, 'main', 'm', 'inbox')
        self.assertNotIn(d, own)   # the poster isn't told about its own broadcast

    def test_user_answer_shown_only_to_the_asking_instance(self):   # R2035: R1934 + R1938 acted on one answer
        b = Board(self.dir)
        q = b.post('request', 'user', 'scripts', 'pick A or B?', instance='s1')['id']
        compute(b, 'scripts', 's1')
        compute(b, 'scripts', 's2')
        b.claim(q, 'user', 'ui')
        b.done(q, 'ui', 'A')
        mine, _ = compute(b, 'scripts', 's1', advance=False)
        other, _ = compute(b, 'scripts', 's2', advance=False)
        self.assertIn(f'{q} done: A', '\n'.join(mine))
        self.assertNotIn(q, '\n'.join(other))

    def test_inbox_output_is_capped(self):
        b = Board(self.dir)
        for k in range(60):
            b.post('request', 'scripts', 'female', f'item {k} ' + 'x' * 80)
        lines, _ = compute(b, 'scripts', 's1')
        self.assertLessEqual(len(lines), 13)
        self.assertLessEqual(len('\n'.join(lines)), 1600)
        self.assertIn('more: ab inbox --all', lines[-1])

    def test_missing_board_is_silent(self):
        nope = os.path.join(self.tmp.name, 'nope')
        rc, out = ab(nope, 'scripts', 's1', 'inbox')
        self.assertEqual((rc, out), (0, ''))
        self.assertFalse(os.path.exists(nope), 'inbox must never create a board')

    def test_core_has_no_vendor_names(self):
        import re
        bad = re.compile(r'claude|anthropic|gemini|google|vertex|openai|gpt|llama|mistral', re.I)
        hits = []
        for root, _, files in [x for d in (SRC, os.path.join(os.path.dirname(SRC), 'prompts')) for x in os.walk(os.path.join(d, 'brickyard'))]:
            for f in files:
                if f.endswith(('.py', '.prompts.md')):
                    with open(os.path.join(root, f), encoding='utf-8') as fh:
                        for n, line in enumerate(fh, 1):
                            if bad.search(line):
                                hits.append(f'{f}:{n}: {line.strip()}')
        self.assertEqual(hits, [])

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

    def test_view_is_regenerated(self):
        ab(self.dir, 'female', 'f1', 'post', '--to', 'scripts', '--title', 'visible in md')
        with open(os.path.join(self.dir, 'board.md'), encoding='utf-8') as fh:
            self.assertIn('visible in md', fh.read())

    def test_cas_in_process(self):
        b = Board(self.dir, clock=Clock())
        rid = b.post('request', 'scripts', 'female', 't')['id']
        b.claim(rid, 'scripts', 'a')
        with self.assertRaises(Conflict):
            b.claim(rid, 'scripts', 'b')

    def test_a_second_claim_by_the_holder_succeeds_and_writes_nothing(self):   # R19343-2
        b = Board(self.dir, clock=Clock())
        rid = b.post('request', 'scripts', 'female', 't')['id']
        first = b.claim(rid, 'scripts', 'a')
        n = len(b.events())
        self.assertEqual(b.claim(rid, 'scripts', 'a'), first)
        self.assertEqual(b.claim(rid, 'scripts', 'a', expect='claimed'), first)
        self.assertEqual(len(b.events()), n)
        b.claim(rid, 'scripts', 'b', expect='claimed')      # taken over: the first holder is refused like anyone
        with self.assertRaises(Conflict):
            b.claim(rid, 'scripts', 'a')


class QuestionOwnerTests(unittest.TestCase):
    """R4031: board.question_owner, the one 'whose question is this' every answer route uses."""

    @staticmethod
    def _items(*its):
        return {it['id']: dict({'seq': n, 'state': 'open', 'kind': 'request', 'refs': [], 'after': []}, **it)
                for n, it in enumerate(its, 1)}

    def test_refs_parent_after_and_mentions(self):
        from brickyard.board import question_owner
        items = self._items({'id': 'R1', 'to': 'w', 'from': 'user'}, {'id': 'R2', 'to': 'w', 'from': 'user'},
                            {'id': 'R5', 'to': 'w', 'from': 'user'},
                            {'id': 'R3', 'to': 'user', 'from': 'w', 'parent': 'R1', 'refs': ['R2'],
                             'title': 'about R5 and R3', 'body': ''})
        q = items['R3']
        self.assertEqual(question_owner(items, q), {'R1': ['parent'], 'R2': ['ref']})
        # R5644: an id only in the text does not count while q names a card on purpose
        self.assertEqual(question_owner(items, q, mentions=True), {'R1': ['parent'], 'R2': ['ref']})
        items['R6'] = dict(items['R3'], id='R6', seq=9, parent=None, refs=[], title='about R5 and R6')
        self.assertEqual(question_owner(items, items['R6'], mentions=True), {'R5': ['mention']})   # never q itself

    def test_follow_up_chain_is_walked_to_the_task(self):   # R3714: R3687 -> R3679 -> R3676
        from brickyard.board import question_owner
        items = self._items({'id': 'R10', 'to': 'w', 'from': 'user', 'state': 'claimed'},
                            {'id': 'R11', 'to': 'user', 'from': 'w', 'refs': ['R10'], 'state': 'done'},
                            {'id': 'R12', 'to': 'user', 'from': 'w', 'refs': ['R11']},
                            {'id': 'R13', 'to': 'user', 'from': 'user', 'refs': ['R10']},    # a user's own: not walked
                            {'id': 'R14', 'to': 'user', 'from': 'w', 'refs': ['R13']})
        self.assertEqual(question_owner(items, items['R12']), {'R11': ['ref'], 'R10': ['chain']})
        self.assertEqual(question_owner(items, items['R14']), {'R13': ['ref']})

    def test_parent_only_question_and_waits(self):   # R3877: a parent counts like a ref; R3865 waits
        from brickyard.board import question_owner
        items = self._items({'id': 'R20', 'to': 'w', 'from': 'user', 'state': 'claimed',
                             'waiting': {'on': ['children']}},
                            {'id': 'R21', 'to': 'w', 'from': 'user', 'state': 'claimed',
                             'waiting': {'on': ['after:R23']}},
                            {'id': 'R22', 'to': 'w', 'from': 'user', 'state': 'claimed',
                             'waiting': {'on': ['user']}},                       # names nothing of q: not its
                            {'id': 'R23', 'to': 'user', 'from': 'w', 'parent': 'R20'},
                            {'id': 'R24', 'to': 'w', 'from': 'w', 'after': ['R23']})
        own = question_owner(items, items['R23'])
        self.assertEqual(own, {'R20': ['parent', 'wait'], 'R21': ['wait'], 'R24': ['queued']})
        self.assertEqual(question_owner(items, items['R23'], scan=False), {'R20': ['parent']})


class IdentityTests(unittest.TestCase):
    def test_plan_dir_convention(self):
        with tempfile.TemporaryDirectory() as t:
            pdir = os.path.join(t, '.planning', 'demo--female')
            old = dict(os.environ)
            try:
                for k in ('AB_BOARD', 'AB_WORKLOAD', 'AB_INSTANCE', 'AB_CONFIG'):
                    os.environ.pop(k, None)
                os.environ['AB_PLAN_DIR'] = pdir
                os.environ['AB_CONFIG'] = os.path.join(t, 'none.toml')
                w = identity.resolve()
            finally:
                os.environ.clear()
                os.environ.update(old)
            self.assertEqual(w['workload'], 'female')
            self.assertEqual(os.path.normpath(w['board']), os.path.join(t, '.planning', 'demo', '_board'))

    def test_top_plan_workload_is_family(self):
        self.assertEqual(identity.split_plan_name('demo'), ('demo', 'demo'))

    def test_instance_from_named_env_var(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = os.path.join(t, 'c.toml')
            with open(cfg, 'w', encoding='utf-8') as fh:
                fh.write('instance_env = "SOME_RUNTIME_SESSION"\n')
            old = dict(os.environ)
            try:
                os.environ.pop('AB_INSTANCE', None)
                os.environ.update(AB_CONFIG=cfg, SOME_RUNTIME_SESSION='abc123', AB_BOARD=t, AB_WORKLOAD='w')
                self.assertEqual(identity.resolve()['instance'], 'abc123')
            finally:
                os.environ.clear()
                os.environ.update(old)


class ListTypeTest(unittest.TestCase):
    """`ab list --type` (was test_unblock_list.py): the /unblock skill lists only the hand-overs a headless instance
    could not do itself."""
    def test_type_filter(self):
        with tempfile.TemporaryDirectory() as root:
            bdir = os.path.join(root, '_board')
            b = Board(bdir)
            b.ensure()
            b.post('request', 'user', 'w', 'Pick A or B?', '', [], [], 'i1', False, None)
            b.post('request', 'user', 'w', 'Run: Remove-Item x', 'denied by classifier', [], [], 'i1', False,
                   'unblock')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(['--board', bdir, '--json', 'list', '--type', 'unblock'])
            self.assertEqual(rc, 0)
            sel = json.loads(out.getvalue())
            self.assertEqual([i['title'] for i in sel], ['Run: Remove-Item x'])


# --- R8586 (the user, R8573-2, authorized R8581; was test_checklist_chain.py): handing in a checklist, every item of
# the nearest list along the Quote chain must be copied or named on the `dropped:` line, else `ab done` / `ab wait`
# refuse it.
OLD_CHECKLIST = ('R8524-1 | 设置里地址写死成固定地址\n'
                 'R8524-2 | 左上角加 join 按钮，点了出申请 | after R8524-1\n'
                 'dropped: none')


def checklist_fields(board, checklist=None, dropped=None):
    """The result these tests hand in (R9789: a fields file); `checklist`: the item objects, None: no key."""
    return fields(board, explain='要点', conclusion='计划', checklist=checklist, dropped=dropped)


def items_of(text):
    """The item objects of a list written in the `|` text form, as a tree (R16513), each with a cause (R12148-3)."""
    return tree(*parse_checklist(text)[0])


class ChecklistChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self, title, refs=()):
        rid = Board(self.dir).post('request', 'scripts', 'user', title, instance='ui', discuss=True,
                                   refs=list(refs))['id']
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        return rid

    def test_r8524_to_r8531_left_out_items_are_refused(self):
        C, OLD = checklist_fields, OLD_CHECKLIST
        a = self.plan('R8524: plan the cooperate section')
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, *C(self.dir, items_of(OLD), []))
        self.assertEqual(rc, 0, out)
        q = Board(self.dir).post('request', 'scripts', 'user', 'a side question', instance='ui', refs=[a], modify=False)['id']
        ab(self.dir, 'scripts', 's1', 'claim', q)
        self.assertEqual(ab(self.dir, 'scripts', 's1', 'done', q, *C(self.dir))[0], 0)   # no list of its own: passed
        b = self.plan('R8531: is one daemon too much?', refs=[q])
        items = Board(self.dir).fold()
        src, text = nearest_checklist(items[b], items)
        self.assertEqual((src, text.replace('\n    不是修错：a test item', '')),      # R12148-3: + causes
                         (a, '验收 R9-9 | works\n  - it works (R1)\n  ' + OLD.replace('\nR', '\n  待办 R')
                          .replace('R8524-1 | 设', '待办 R8524-1 | 设')))
        own = tree({'id': 'R9-1', 'what': '成员状态改走缓存'})
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, *C(self.dir, own, []))    # what R8531 did
        self.assertNotEqual(rc, 0)
        self.assertIn(f'leaves out R8524-1, R8524-2 of {a}', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', b, '--on', 'user', *C(self.dir, own, []))
        self.assertNotEqual(rc, 0)
        self.assertIn('leaves out', out)
        fixed = ('R8524-2 | 左上角加 join 按钮，点了出申请\n'
                 'R9-1 | 成员状态改走缓存\n'
                 'dropped: R8524-1 已做完（R9）')
        self.assertEqual(checklist_missing(items[b], items, fixed + '；R9-9 不要了'), '')
        self.assertEqual(checklist_missing(items[b], items, 'none (都做完了：R8524-1、R8524-2、R9-9)'), '')
        self.assertIn('R8524-2', checklist_missing(items[b], items, 'none (都做完了：R8524-1)'))
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, *C(self.dir, items_of(fixed),
                                                               [{'id': 'R8524-1', 'why': '已做完（R9）'}]))
        self.assertEqual(rc, 0, out)

    def test_no_earlier_list_nothing_to_check(self):
        a = self.plan('first plan')
        items = Board(self.dir).fold()
        self.assertEqual(nearest_checklist(items[a], items), (None, ''))
        self.assertEqual(checklist_missing(items[a], items, 'R9-1 | a\ndropped: none'), '')


if __name__ == '__main__':
    unittest.main()
