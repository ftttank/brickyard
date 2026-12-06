"""R3180: the daemon brief is the single source of the rules a headless instance follows. Every rule marked
headless-must (briefs.HEADLESS_MUST) has to appear in the text both start_brief and peer_brief produce, so a rule
can no longer live only in a rules file, which headless instances do not read (R111)."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard.daemon import briefs  # noqa: E402

CMDS = {'ab': 'ab', 'handoff': 'hb', 'lint': 'py lint.py'}
POL = {'require_approval': ['irreversible']}


class HeadlessMustTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.plan = self.tmp.name.replace(os.sep, '/')
        os.makedirs(os.path.join(self.plan, 'knowledge'))
        # R1059: the brief reads the user's config.toml (preferences, ask list); measure it with
        # the defaults, not whatever this machine's config says.
        cfg = os.path.join(self.tmp.name, 'config.toml')
        open(cfg, 'w').close()
        self.env = mock.patch.dict(os.environ, {'AB_USER_CONFIG': cfg})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_every_must_rule_is_in_start_and_peer_brief(self):
        texts = {'peer_brief': briefs.peer_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan),
                 'start_brief': briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False)}
        for name, text in texts.items():
            for marker in briefs.HEADLESS_MUST:
                self.assertIn(marker, text, f'{name} lacks headless-must rule: {marker[:60]}')

    def test_generic_coding_habits_are_left_to_the_runtime_prompt(self):
        # R6184/R6228: every runtime's own system prompt says parallel calls, no re-read after an edit and "confirm
        # hard-to-reverse actions" (vertex: BASE_SYSTEM); the brief keeps only what is brickyard's own
        b = briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                               preclaim={'id': 'R1', 'lines': ['id: R1'], 'hints': [], 'answers': False})
        for gone in ('in ONE message', 're-Read', 'force-pushing', 'sending mail', 'R1422'):
            self.assertNotIn(gone, b)
        self.assertIn(self.NEEDS, b)
        self.assertIn('spends money beyond what the task states', b)
        self.assertIn('home config', b)

    def test_parallel_line_only_for_a_runtime_with_parallel_calls(self):
        # R6750: claude_code (parallel_calls) gets the parallel line back; no re-Read half, no other runtime
        pre = {'id': 'R1', 'lines': ['id: R1'], 'hints': [], 'answers': False}
        b = briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False, preclaim=pre,
                               hooks=True, parallel=True)
        self.assertIn('in ONE message', b)
        self.assertNotIn('re-Read', b)
        rules, _ = briefs.start_parts(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                      preclaim=pre, parallel=True)
        self.assertIn('in ONE message', rules)      # in the shared system-prompt part, not the item part
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        'adapters', 'claude_code'))
        import runtime_claude
        self.assertTrue(runtime_claude.ClaudeRuntime.parallel_calls)
        self.assertTrue(runtime_claude.ClaudeResidentRuntime.parallel_calls)

    def test_rotation_successor_keeps_the_tail_rules(self):
        # a successor brief has no claim/sort steps of its own, but the split/commit/answer/unblock rules reach it
        t = briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, True)
        # (R574: commit / unblock / proc / ask-dep reach it through the action pointer)
        for marker in (briefs.ANSWER_RULE, briefs.ACTION_POINTER):
            self.assertIn(marker, t)

    def test_no_triage_rule_any_more(self):
        # R2007: the R370 "type triage: only split, do not implement" rule is gone; the split step asks every
        # worker to post the parts that stand alone (R7212: the `subagent` skill that held back a sub-agent is gone)
        def brief(lines):
            return briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                      preclaim={'id': 'R1', 'lines': lines, 'hints': []})
        for b in (brief(['id: R1', 'type: triage']), brief(['id: R1']),
                  briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, True)):
            self.assertNotIn('triage', b.split('## Your item')[0])     # (the item's own lines may say it)
        self.assertIn('parts another worker could start now (another question', brief(['id: R1']))
        self.assertNotIn('`subagent`', brief(['id: R1']))

    def test_brief_stays_short(self):
        # R381: the live start brief was 15.2k chars before the item section (with real-length paths and the
        # runtime's ~1.5k of setup steps); keep it at half or less.
        ab = 'python C:/Users/someone/Documents/myfile/code/brickyard/adapters/claude_code/abx.py ab'
        cmds = {'ab': ab, 'handoff': ab.replace(' ab', ' handoff'), 'lint': ab + ' plan lint'}
        setup = ['x' * 400, 'x' * 500]     # write rule, user preferences (R574: the plan skill pointer is gone)
        pol = {'require_approval': ['spend_over_budget', 'irreversible', 'direction', 'install']}
        b = briefs.start_brief(pol, cmds, setup, 'brickyard', 'brickyard',
                               'C:/Users/someone/brickyard-plans/brickyard/_board', self.plan, False,
                               preclaim={'id': 'R1', 'lines': [], 'hints': []})
        from brickyard.daemon import worktrees
        note = worktrees.brief_note({'repo': 'C:/Users/someone/Documents/myfile/code/brickyard', 'base': 'master',
                                     'path': 'C:/Users/someone/Documents/myfile/code/brickyard-wt-8698fdc1',
                                     'branch': 'brickyard/8698fdc1'}, merge_queue=True)
        print(f'\nR381 brief length: {len(b)} chars + worktree note {len(note)} = {len(b) + len(note)}')
        # R531: the knowledge write rules left the brief (7600 -> 7300). R574: so did the rules for one moment of
        # work (plan edits, background processes, refused steps, commit/tests, waiting for an answer): measured
        # 7229 + 827 note = 8056 before, 5982 + 539 = 6521 after.
        self.assertLess(len(note), 600, len(note))
        # R585: the brief is cut to the item. Before, every item got the same 5982 chars. Measured now, with the
        # same paths, an item that cites no user's answer (`unknown` = no usable preclaim: everything goes in):
        # ask 4185, change 5097, discuss 5354, none 5259, unknown 5642.
        # R1323=A (R1348, the user's choice): the done step's closing check adds 203 chars to every kind, so each
        # limit went up by 210 (4250 / 5150 / 5400 / 5300 / 5750 before).
        # R2007: the `subagent` topic in the pointer line and the split step's "parts another worker could start
        # now" add ~50 chars to every kind (the dropped triage rule only ever went to unknown / triage items).
        # R2235: the split step's "a step that needs what you just read and fits this turn is not a part" (no
        # handing a small follow-on to a fresh worker) adds ~85 chars to every kind.
        # R2502: what the deleted principles said and no skill did: the done step's "say where you did it another
        # way or read the user's words differently" (~100 chars, every kind) and the ask/none/unknown sort step's
        # "asked why something is stuck: post a card that fixes it" (~120 chars).
        # R3578: an unauthorized item (`modify: no`) gets start-sort-unauthorized instead of the sort and live
        # steps, and no worktree note: measured 5437.
        # R4035: the `intent` field is gone; `modify` (yes / no / none) is what sorts the item now.
        # R4979 (user answer R5003=C): start-playbooks, the line saying what a Playbook is (workers wrote a Claude
        # Code SKILL.md for "manual skill"), ~155 chars for every kind: each limit up by 160. R6275 (#8, R6329 A):
        # that line is gone again (the user's pick); the limits stay as they are.
        # R6802 (the user, R6831 A): the result is handed in as fields, and what the done step said about writing
        # it sits on the fields (the last section, start-fields). The words moved; new are the section's head
        # line, one line each for --sources / --changes / --recheck and "no records in --result". Measured:
        # authorized 6151, none 6366, unknown 6473, unauthorized 6229.
        # R6927 (the user, R6957 A): the `--conclusion` field's line, ~155 chars for every kind: each limit up by 160.
        # R7512: --result-file for text with a backtick or `$` (a shell in double quotes ate a code block), ~150
        # chars on the --result line for every kind: each limit up by 160.
        # R7936 (the user, R7891 / R7895): the `--basis` field's line (~330 chars) and the `ab show` step saying
        # when to open a card in full and to check an earlier round's basis before acting on it (~220 chars), for
        # every kind: each limit up by 560.
        # R8051 (the user, R8048's proposal): the `--basis` line says a first round writes its facts too, basis is
        # not the steps taken, and no card-internal refs like "given 1" (~165 chars, every kind): each limit up by 170.
        # R8581 (the user, R8577 item 6): the `--result` line says what the body holds and that this card's own
        # conclusion, basis and to-do list are not retold (~110 chars, every kind): each limit up by 120.
        limits = {'authorized': 7380, 'none': 7600, 'unknown': 7710, 'unauthorized': 7460}
        for kind, limit in limits.items():
            pre = {'id': 'R1', 'hints': [], 'answers': False, 'lines': []}
            if kind == 'unknown':
                pre = {'id': 'R1', 'hints': [], 'lines': [], 'full': True}
            if kind == 'authorized':
                pre['lines'] = ['modify: yes (the user authorized changing what this family maintains)']
            if kind == 'unauthorized':      # R3556: `modify: no` (no worktree)
                pre['lines'] = ['modify: no (not authorized to change what this family maintains)']
            t = briefs.start_brief(pol, cmds, setup, 'brickyard', 'brickyard',
                                   'C:/Users/someone/brickyard-plans/brickyard/_board', self.plan, False,
                                   preclaim=pre)
            print(f'R585 brief length, {kind} item: {len(t)} chars')
            # R1323=A: every kind of item gets the closing check in its done step
            # R6802: it sits on the --result field now (the last section, start-fields), not in the done step
            # R8581 (R8577 item 6): reworded to "only what no other field holds"; the check and the count rule stay
            self.assertIn('each thing the item asked, answered in plain words until it is clear (checked from '
                          'first-hand records: commit, result file, child results); what is missing', t)
            self.assertIn('A number says what it counts, a small sample is "preliminary"', t)
            self.assertIn("this card's conclusion, basis and to-do list", t)
            self.assertLess(len(t), limit, (kind, len(t)))

    # --- R585: the brief is cut to the item the daemon claimed -------------------------------------------------
    FULL_POL = {'require_approval': ['spend_over_budget', 'irreversible', 'direction', 'install']}

    def item_brief(self, *lines, pol=None, **pre):
        return briefs.start_brief(pol or self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                  preclaim=dict({'id': 'R1', 'lines': list(lines), 'hints': []}, **pre))

    def test_checklist_field_only_in_a_plan_cards_brief(self):   # R8584: other briefs stay as short as before
        self.assertIn('`--checklist', self.item_brief('modify: discuss (talk it through)'))
        self.assertNotIn('--checklist', self.item_brief('modify: yes (the user authorized it)'))

    def test_rules_part_names_no_item_and_joins_to_the_brief(self):   # R4334
        wt = {'info': {'repo': '/r', 'path': '/r-wt-1', 'branch': 'ab/1', 'base': 'master'},
              'merge_queue': True, 'fix': None}
        parts = []
        for rid in ('R98761', 'R98762'):
            pre = {'id': rid, 'lines': [f'id: {rid}', 'modify: yes (…)'], 'hints': [('k.md', 'K')]}
            rules, this = briefs.start_parts(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                             preclaim=pre, worktree=dict(wt, info=dict(wt['info'], path=f'/wt-{rid}')))
            self.assertEqual(rules + '\n\n' + this,
                             briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                                preclaim=pre, worktree=dict(wt, info=dict(wt['info'],
                                                                                          path=f'/wt-{rid}'))))
            self.assertTrue(this.startswith(f'## Your item: {rid}'), this[:80])
            self.assertNotIn(rid, rules)
            parts.append(rules)
        self.assertEqual(parts[0], parts[1])    # word for word: one shared cache prefix

    SELF_SORT = 'Before you act, sort the item (R843)'
    LIVE = '`done` means live'
    HOW_WAIT = '(`ab post` prints how to wait)'    # R6275 (#14): jit/ask says how, not `--on user` here
    WAIT_ON = '`ab wait <id> --on <condition> --result "<final result>"`, the condition as the skill of that moment'
    NEEDS = 'is irreversible (merging to a shared main branch, and what your system prompt calls hard to reverse)'

    def test_item_without_modify_counts_as_authorized(self):
        # R8894 (the user, R8876): every new card carries modify, so start-sort-self is gone; an old item without
        # the line gets the `yes` step (no value always meant allowed, board_base.may_modify)
        b = self.item_brief('id: R1', 'kind: request', '---\nmodify: yes is only a word in the body', answers=False)
        for want in ("Your item's `modify:` line is `yes` (no line: the same",
                     self.NEEDS, self.HOW_WAIT, 'Everything else: do it.', self.LIVE,
                     self.WAIT_ON, 'R913', 'code map'):
            self.assertIn(want, b)
        for gone in (self.SELF_SORT, self.UNAUTH, 'intent', briefs.ANSWER_RULE):
            self.assertNotIn(gone, b)

    UNAUTH = "Your item's `modify:` line is `no`"

    def test_unauthorized_item_gets_its_own_step(self):
        # R3556 / R3578: `modify: no` = no worktree: answer or propose, never change
        b = self.item_brief('id: R1', 'modify: no (not authorized …)', answers=False)
        for want in (self.UNAUTH, 'change no code, process files, family skills', 'done <id> --qa',
                     'write what you would change and how in --result', 'ticking Allow changes with the answer',
                     self.NEEDS):
            self.assertIn(want, b)
        for gone in (self.SELF_SORT, self.LIVE, 'intent', 'restart:daemon'):
            self.assertNotIn(gone, b)
        # a successor has no item lines: the daemon says it
        b = briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, True, modify='no')
        self.assertNotIn(self.LIVE, b)

    def test_authorized_item_gets_what_needs_the_user_and_done_vs_wait(self):
        b = self.item_brief('id: R1', 'modify: yes (the user authorized …)', answers=False)
        for want in ("Your item's `modify:` line is `yes`", 'Only these go to the user first (R1446)', self.NEEDS,
                     self.HOW_WAIT, 'Everything else: do it.', self.LIVE,
                     self.WAIT_ON):
            self.assertIn(want, b)
        # R8892: the user's preference sentence says "decide technical details, write why"; not repeated here
        self.assertNotIn('technical choices included', b)
        self.assertNotIn('restart:daemon', b)    # R6275 (#5): the skill of that moment names the condition
        for gone in (self.SELF_SORT, self.UNAUTH, 'intent', 'done <id> --qa', '(a) a question',
                     briefs.ANSWER_RULE):
            self.assertNotIn(gone, b)

    def test_unknown_item_gets_everything(self):
        # no preclaim, the bare item of a failed view (`full`)
        for b in (briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False),
                  self.item_brief('title: x', '---', 'body', full=True)):
            for want in ("Your item's `modify:` line is `yes`", self.NEEDS, self.LIVE, briefs.ANSWER_RULE):
                self.assertIn(want, b)
            for gone in ('intent', self.SELF_SORT):
                self.assertNotIn(gone, b)

    def test_answer_rule_only_when_the_item_leans_on_a_users_answer(self):
        self.assertIn(briefs.ANSWER_RULE, self.item_brief('id: R1', answers=True))
        self.assertNotIn(briefs.ANSWER_RULE, self.item_brief('id: R1', answers=False))
        self.assertIn(briefs.ANSWER_RULE, self.item_brief('id: R1'))            # not told: it goes in
        from brickyard.itemview import cites_user_answer
        items = {'R1': {'id': 'R1', 'to': 'fam', 'from': 'user'}, 'R2': {'id': 'R2', 'to': 'user', 'from': 'fam'},
                 'R3': {'id': 'R3', 'to': 'fam', 'from': 'fam'}}
        self.assertFalse(cites_user_answer({'id': 'R9', 'title': 'do R3', 'parent': 'R1', 'body': 'x'}, items))
        self.assertTrue(cites_user_answer({'id': 'R9', 'title': 't', 'body': 'the user decided in R2'}, items))
        self.assertTrue(cites_user_answer({'id': 'R9', 'title': 't', 'refs': ['R2']}, items))
        self.assertTrue(cites_user_answer({'id': 'R9', 'title': 't', 'after': ['R2']}, items))
        self.assertTrue(cites_user_answer({'id': 'R9', 'title': 't', 'notes': [{'text': 'see R2'}]}, items))
        self.assertFalse(cites_user_answer({'id': 'R9', 'title': 't', 'intent': 'discuss'}, items))   # R4035
        self.assertTrue(cites_user_answer({'id': 'R9', 'title': 't', 'waiting': {'on': ['user']}}, items))

    def test_what_needs_the_user_is_said_once_and_loses_nothing(self):
        # the user's list and the family policy name the same four things: one entry each, with both's detail
        b = self.item_brief('id: R1', answers=False)
        t = briefs.needs_user_text(self.FULL_POL)
        self.assertIn(t, b)
        self.assertNotIn('family policy', t)
        for once in ('irreversible', 'home config', 'scope', 'money', 'permissions', 'hooks'):
            self.assertEqual(t.count(once), 1, once)
        for kept in ('goal', 'scope', 'direction', 'the spec', 'cancelling a branch of work',            # scope
                     'widens permissions', 'install', 'reconfigure', 'tools', 'hooks', 'home config',     # rights
                     'merging to a shared main branch', 'what your system prompt calls hard to reverse',  # undo
                     'spends money', 'paid runs or purchases', 'API/GPU/cloud spend',
                     'beyond what the task states'):                                                     # money
            self.assertIn(kept, t, kept)
        # a class only the policy names still shows; one only the user names keeps the user's words
        from unittest import mock
        from brickyard import userprefs
        prefs = dict(userprefs.DEFAULTS, ask_user_for=['scope', 'money'])
        with mock.patch.object(userprefs, 'load', return_value=prefs):
            t = briefs.needs_user_text({'require_approval': ['irreversible', 'direction']})
        self.assertEqual(t, 'it changes the goal, scope or direction (the spec, cancelling a branch of work) or '
                            'spends money (family policy: irreversible actions (merging to a shared main branch, '
                            'and what your system prompt calls hard to reverse))')
        self.assertEqual(briefs.needs_user_text({}), userprefs.ask_user_text())

    def test_split_step_is_one_sentence_and_ab_post_says_the_rest(self):
        from brickyard import actionrules
        from brickyard.cli import split_hint
        for b in (briefs.peer_brief({}, CMDS, [], 'fam', 'fam', '/b', self.plan), self.item_brief('id: R1')):
            for want in ('More than one turn of work', 'ab post --to fam --parent <id>',
                         'its output says how to go on', 'do yours as they run (R913)'):
                self.assertIn(want, b)
            self.assertNotIn('--on children', b)     # R6275 (#13): `ab post` prints how to wait (jit/split)
            self.assertNotIn('`split` (', b)     # R1853: `ab post` prints it on every runtime
        for gone in ('R2642', 'R1987', '--after <part id>', 'siblings', 'a fix for another workload'):
            self.assertNotIn(gone, b)      # (the brief of a known, non-triage item)
        items = {'R1': {'to': 'fam'}, 'R2': {'to': 'fam', 'parent': 'R1'}}
        h = split_hint(items, 'R2', 'fam', 'fam', 'R1')                         # the first part: the rules
        for want in ('R2 is a part of R1', 'go out together as siblings (R2642)',
                     '`--after <part id>` only when one reads another\'s output', 'takes `--parent <id>` (R1987)',
                     '--on children`', 'end your turn (R913)', 'final answer to the user (R601)'):
            self.assertIn(want, h)
        self.assertIn('{new-id} is a part of {parent-id}. ' + h[len('R2 is a part of R1. '):],
                      actionrules.text('split'))                                # R2187: the file's own line
        items['R3'] = {'to': 'other', 'parent': 'R1'}
        h = split_hint(items, 'R3', 'other', 'fam', 'R1')                       # later parts: one line
        self.assertIn('part 2 of R1', h)
        self.assertIn('ab wait R1 --on children`', h)
        self.assertNotIn('R2642', h)
        self.assertEqual(split_hint(items, 'R4', 'fam', 'fam', None, 'i1'), '')  # holds nothing: not a part
        items['R1'].update(state='claimed', instance='i1')
        h = split_hint(items, 'R4', 'fam', 'fam', None, 'i1')                   # no --parent while holding R1
        self.assertIn('R4 has no --parent, and you hold R1', h)
        self.assertIn('`--parent <id>` (R1987)', h)
        self.assertEqual(split_hint(items, 'R4', 'fam', 'fam', None, 'i2'), '')
        self.assertEqual(split_hint(items, 'R5', 'user', 'fam', 'R1'), '')      # a question: the ask hint's job
        self.assertEqual(split_hint(items, 'R5', 'fam', 'user', None), '')      # the user's own post

    def test_no_duplicated_paragraphs(self):
        # R139: the knowledge write step, the needs-the-user list and the rotation how-to appear once at most
        b = briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False)
        self.assertEqual(b.count('-- knowledge/<file>'), 0)   # R531: the write rules come with the first edit
        self.assertEqual(b.count('knowledge rules'), 1)
        self.assertEqual(b.count('go to the user first (R1446)'), 1)   # R8894: start-sort-change's list
        self.assertNotIn('These need the user', b)            # the sort step already lists them
        self.assertNotIn('told to rotate', b)                 # rotate_text / the hook carry their own steps
        self.assertIn('--option "A|', b)                      # the question template stays
        self.assertNotIn('in ONE message', b)                 # R6228: the runtime's own prompt says it
        s = briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, True)
        self.assertIn('These need the user', s)               # successor has no (b) step: keeps the list

    def test_no_note_rule_in_the_brief(self):
        b = briefs.peer_brief({}, CMDS, [], 'fam', 'fam', '/b', self.plan)
        self.assertNotIn('note <n>:', b)          # R381: enforced by ab done/wait and flagged by `!!` in the item


if __name__ == '__main__':
    unittest.main()
