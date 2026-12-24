"""The daemon's briefs (brickyard.daemon.briefs): one file for what was test_briefs_headless.py,
test_briefs_flush.py (FlushWordingTests) and test_brief_baseline.py (Baseline).

R3180: the daemon brief is the single source of the rules a headless instance follows. Every rule marked
headless-must (briefs.headless_must) has to appear in the text both start_brief and peer_brief produce, so a rule
can no longer live only in a rules file, which headless instances do not read (R111)."""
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

from brickyard import actionrules, handoff, knowhints  # noqa: E402
from brickyard.daemon import briefs, worktrees  # noqa: E402
import handoff_hook  # noqa: E402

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
            for marker in briefs.headless_must():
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
        import runtime_claude
        self.assertTrue(runtime_claude.ClaudeRuntime.parallel_calls)
        self.assertTrue(runtime_claude.ClaudeResidentRuntime.parallel_calls)

    def test_rotation_successor_keeps_the_tail_rules(self):
        # a successor brief has no claim/sort steps of its own, but the split/commit/answer/unblock rules reach it
        t = briefs.start_brief(POL, CMDS, [], 'fam', 'fam', '/b', self.plan, True)
        # (R574: commit / unblock / proc / ask-dep reach it through the action pointer)
        for marker in (briefs.answer_rule(), actionrules.pointer()):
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
        # R12642 (the user asked why R12632 proposed a patch): the unauthorized step points at `ab rules root-cause`
        # before a proposal, since the root-cause hook only fires on an edit (~90 chars): that limit up by 100.
        # R13077 (the user, R13074): start-fields says a card of another family is written `<family>:<id>`
        # (~170 chars, every kind): each limit up by 180.
        # R13678 (the user, R13675): the old default style sentence (~155 chars, in the setup step this test fakes
        # as 'x' * 500) became the explain field's "the answer itself ... (not just a pointer)" and start-headless's
        # "technical details are never asked" (~115 chars, every kind): each limit up by 120; a live brief is ~40 shorter.
        # R16030 (the user, R16025's proposal): these limits are a fixed budget now, no longer raised with each new
        # rule. A sentence added to a start brief is paid for by deleting as long a sentence elsewhere (a duplicate,
        # or one only needed at a later moment, moved there); raising a limit needs the user's yes on a card.
        # R16035 (R16025/R16030: the limits are a fixed budget now): sentences said twice (the head's "you end when
        # it is handed in", "`ab post` prints how to wait", the split step's "its output says how to go on", the
        # wait step's --fields-file, the done step's long pointer, "a refusal names the JSON path") were cut.
        # Measured before -> after: authorized 7629 -> 7394, none 7559 -> 7324, unknown 7667 -> 7432,
        # unauthorized 7830 -> 7616; each limit is the new length plus ~50.
        limits = {'authorized': 7450, 'none': 7380, 'unknown': 7490, 'unauthorized': 7670}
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
            # R8581 (R8577 item 6): the check and the count rule stay
            # R13678: "the answer itself ... not just a pointer" moved here from the user's old default style
            self.assertIn('each thing the item asked, the answer itself in plain words (not just a pointer) until '
                          'it is clear (checked from '
                          'first-hand records: commit, result file, child results); what is missing', t)
            self.assertIn('A number says what it counts, a small sample is "preliminary"', t)
            self.assertIn("this card's conclusion, basis and to-do list", t)
            # R19287-3: not retold covers every older card, not only the Quote chain; going back says why it was left
            self.assertIn('what an older card told (before raising a cost or problem, search the board', t)
            self.assertIn('Back to an old way: why it was changed then, is that solved now', t)
            self.assertNotIn('a result in Thread so far (name its id', t)
            self.assertLess(len(t), limit, (kind, len(t)))

    # --- R585: the brief is cut to the item the daemon claimed -------------------------------------------------
    FULL_POL = {'require_approval': ['spend_over_budget', 'irreversible', 'direction', 'install']}

    def item_brief(self, *lines, pol=None, **pre):
        return briefs.start_brief(pol or self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False,
                                  preclaim=dict({'id': 'R1', 'lines': list(lines), 'hints': []}, **pre))

    def test_checklist_field_only_in_a_plan_cards_brief(self):   # R8584: other briefs stay as short as before
        self.assertIn('`"checklist"', self.item_brief('modify: discuss (talk it through)'))
        self.assertNotIn('--checklist', self.item_brief('modify: yes (the user authorized it)'))

    def test_a_prompts_card_is_told_to_correct_the_prompt_itself(self):   # R16901 (R16888-3)
        b = self.item_brief('modify: prompts (you may change the prompts instances read)')
        self.assertIn("Your item's `modify:` line is `prompts`", b)
        self.assertIn('never hand in with "needs Allow changes"', b)
        self.assertNotIn('you may change what this family maintains', b)
        self.assertIn('`done` means live', b)
        self.assertIn('--kind request', b)
        self.assertNotIn('line is `prompts`', self.item_brief('modify: yes (the user authorized it)'))

    def test_plan_step_asks_root_cause_before_items(self):
        # R12698-1: a Plan round answered the four questions only at hand-in, after the items were set, and marked a
        # rule rewrite for an instance's wrong choice `not_a_fix` (R12670 item 3): the step names them up front
        b = self.item_brief('modify: discuss (talk it through)')
        step = b.index("Your item's `modify:` line is `discuss`")
        cause = b.index('`ab rules root-cause`', step)
        self.assertLess(cause, b.index('What you hand in is the `checklist`', step))
        self.assertIn('changing that text is a fix, never `not_a_fix`', b)
        self.assertIn('copied from the four answers you found before listing items', b)
        # R19387: the method is chosen when a change is proposed, so the rule stands here, not at the first code edit
        self.assertIn('Before you write a to-do (R19387): look up how others usually do it', b)
        # R16030 (R16012, namo-physical-layer:R1760): a question back, or the instance granting it, triggers it too
        self.assertIn('The user says (even as a question) or you grant that an instance or the code did something '
                      'wrong', b)

    def test_a_plan_card_asks_in_its_result_not_with_a_question_card(self):
        """R12670-3 (R12698, R12704): a Plan card has nothing half-done waiting on an answer; the user answers by
        Quoting its result. Its brief has no question-card command and no "question that keeps it claimed"; the
        other kinds keep both (the user left `modify: no` as it is, R12704)."""
        plan = self.item_brief('modify: discuss (talk it through)')
        self.assertNotIn('--kind request', plan)
        self.assertNotIn('the question that keeps it claimed', plan)
        self.assertIn("in your result's `explain`", plan)
        for line in ('modify: yes (the user authorized it)', 'modify: no (not authorized)'):
            other = self.item_brief(line)
            self.assertIn('--kind request', other)
            self.assertIn('the question that keeps it claimed', other)
            self.assertNotIn("in your result's `explain` and hand it in", other)

    def test_plan_asks_about_the_frame_before_the_details(self):
        """R16513 (R16355-1): acceptance and limits first, to-dos after; a question is about the frame, not the how.
        The old only test ("ask where the answer changes what to do") is gone."""
        b = self.item_brief('modify: discuss (talk it through)')
        frame = b.index('1. The frame: the acceptance')
        self.assertLess(frame, b.index('2. The to-dos, once nothing in the frame is open'))
        self.assertIn('a question to the user is always about the frame, never about how to do it', b)
        self.assertNotIn('ask the user questions where the answer changes what to do', b)
        self.assertIn('`under`', b)
        self.assertNotIn('The frame: the acceptance', self.item_brief('modify: yes (the user authorized it)'))

    def test_plan_frame_holds_only_what_the_user_settled(self):   # R12670-1; R16491: the to-dos are the instance's
        b = self.item_brief('modify: discuss (talk it through)')
        self.assertIn('Its frame holds only what the user has settled or is asked', b)
        self.assertIn('may be partial or empty', b)
        self.assertIn('the card where the user said it', b)
        self.assertNotIn('everything still to do', b)
        self.assertNotIn('the choices this or an earlier round settled', b)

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

    def test_stale_hint_brings_the_check_on_use_rule(self):     # R13998-1
        rule = 'marked `(stale)` had a commit on its anchor'
        for title, want in (('K', False), ('K' + knowhints.STALE_TAG, True)):
            pre = {'id': 'R1', 'lines': ['id: R1'], 'hints': [('k.md', title)]}
            b = briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False, preclaim=pre)
            self.assertEqual(rule in b, want)

    SELF_SORT = 'Before you act, sort the item (R843)'
    LIVE = '`done` means live'
    # R6275 (#14): jit/ask says how, not `--on user` here; R16035: said once, on the "To ask the user" line
    HOW_WAIT = 'its output says how to go on (R574)'
    WAIT_ON = '`ab wait <id> --on <condition>`, the condition as the skill of that moment'   # R16035: --fields-file
    #                                                 is said once, in "Handing in the result" (`wait` too)
    NEEDS = 'is irreversible (merging to a shared main branch, and what your system prompt calls hard to reverse)'

    def test_item_without_modify_counts_as_authorized(self):
        # R8894 (the user, R8876): every new card carries modify, so start-sort-self is gone; an old item without
        # the line gets the `yes` step (no value always meant allowed, board_base.may_modify)
        b = self.item_brief('id: R1', 'kind: request', '---\nmodify: yes is only a word in the body', answers=False)
        for want in ("Your item's `modify:` line is `yes` (no line: the same",
                     self.NEEDS, self.HOW_WAIT, 'Everything else: do it.', self.LIVE,
                     self.WAIT_ON, 'R913', 'code map'):
            self.assertIn(want, b)
        for gone in (self.SELF_SORT, self.UNAUTH, 'intent', briefs.answer_rule()):
            self.assertNotIn(gone, b)

    UNAUTH = "Your item's `modify:` line is `no`"

    def test_unauthorized_item_gets_its_own_step(self):
        # R3556 / R3578: `modify: no` = no worktree: answer or propose, never change
        b = self.item_brief('id: R1', 'modify: no (not authorized …)', answers=False)
        for want in (self.UNAUTH, 'change no code, process files, family skills',
                     'answer it in `explain`, `ab done <id>`', 'propose it only as a `checklist`', 'Allow changes ticked',   # R17955
                     self.NEEDS,
                     # R12642: a proposal is a change too, and the root-cause hook never fires without an edit
                     '`ab rules root-cause`'):
            self.assertIn(want, b)
        for gone in (self.SELF_SORT, self.LIVE, 'intent', 'restart:daemon', 'what you would change and how in `explain`'):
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
        for gone in (self.SELF_SORT, self.UNAUTH, 'intent', 'answer it in `explain`', '(a) a question',
                     briefs.answer_rule()):
            self.assertNotIn(gone, b)

    def test_unknown_item_gets_everything(self):
        # no preclaim, the bare item of a failed view (`full`)
        for b in (briefs.start_brief(self.FULL_POL, CMDS, [], 'fam', 'fam', '/b', self.plan, False),
                  self.item_brief('title: x', '---', 'body', full=True)):
            for want in ("Your item's `modify:` line is `yes`", self.NEEDS, self.LIVE, briefs.answer_rule()):
                self.assertIn(want, b)
            for gone in ('intent', self.SELF_SORT):
                self.assertNotIn(gone, b)

    def test_answer_rule_only_when_the_item_leans_on_a_users_answer(self):
        self.assertIn(briefs.answer_rule(), self.item_brief('id: R1', answers=True))
        self.assertNotIn(briefs.answer_rule(), self.item_brief('id: R1', answers=False))
        self.assertIn(briefs.answer_rule(), self.item_brief('id: R1'))            # not told: it goes in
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
        from brickyard.cli import split_hint
        for b in (briefs.peer_brief({}, CMDS, [], 'fam', 'fam', '/b', self.plan), self.item_brief('id: R1')):
            for want in ('More than one turn of work', 'ab post --to fam --parent <id>',
                         'do yours as they run (R913)'):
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
        # R16673 (R16623-2): a plan card split off the authorized card held: no parent is right, so no "post it again"
        its = {'P1': {'id': 'P1', 'state': 'done', 'modify': False, 'discuss': True},
               'P2': {'id': 'P2', 'from': 'user', 'refs': ['P1'], 'modify': True, 'state': 'claimed', 'instance': 'i1'},
               'P3': {'id': 'P3', 'from': 'fam', 'refs': ['P1'], 'modify': True, 'state': 'open'},
               'P4': {'id': 'P4', 'from': 'fam', 'refs': ['P2'], 'modify': True, 'state': 'open'}}
        h = split_hint(its, 'P3', 'fam', 'fam', None, 'i1')
        self.assertIn('P3 is a plan of its own, split from P2', h)
        self.assertIn('`ab wait P2 --on after:<plan card>,after:<plan card>`', h)
        self.assertNotIn('cancel it', h)
        self.assertIn('cancel it', split_hint(its, 'P4', 'fam', 'fam', None, 'i1'))   # Quotes no plan: a lost part
        its['P3'].update(state='claimed', instance='i2')                              # a part is not split again
        its['P5'] = dict(its['P3'], id='P5', state='open', instance=None)
        self.assertIn('cancel it', split_hint(its, 'P5', 'fam', 'fam', None, 'i2'))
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


# --- R725 (R710=A; was test_briefs_flush.py): under the daemon the plan has no Next Step and progress.md is
# generated, so no brief may tell an instance to flush task_plan.md's Next Step or write progress.md.
FLUSH_CMDS = {'ab': 'ab', 'handoff': 'hb'}


class FlushWordingTests(unittest.TestCase):
    def texts(self, plan_dir):
        return [briefs.rotate_text(FLUSH_CMDS, '/b', 'fam', plan_dir, 'context 160k tokens >= 150k'),
                briefs.peer_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', plan_dir),
                handoff.successor_brief('fam', '/b', plan_dir, 'ab', 'hb')]

    def test_no_brief_asks_for_next_step(self):
        for plan_dir in ('/plan', None):
            for t in self.texts(plan_dir):
                self.assertNotIn('Next Step', t)
                self.assertNotIn('Record progress in the plan', t)

    def test_rotate_flushes_to_findings_and_board(self):
        self.assertIn(briefs.flush_step('/plan'), self.texts('/plan')[0])
        step = briefs.flush_step('/plan')
        self.assertIn('findings.md', step)
        self.assertIn('ab note <id>', step)
        # R8260: the task_plan.md / progress.md rule lives only in the skill `plan`, shown when a plan file is edited
        self.assertNotIn('task_plan.md', step)
        self.assertNotIn('findings.md', briefs.flush_step(None))

    def test_peer_rule_names_user_decision_and_generated_progress(self):
        # R574: the plan rule is no longer in the brief; the brief names the `plan` topic and the text comes with
        # the edit (action_rules_hook.py) or `ab rules plan`
        b = briefs.peer_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', '/plan')
        self.assertIn('`plan` (before editing task_plan.md or progress.md)', b)
        self.assertNotIn('heading in progress.md', b)
        t = actionrules.text('plan', '/plan')
        self.assertIn('changes only on a user decision', t)              # R11567=A: one sentence
        self.assertNotIn('Direction', t)
        self.assertIn('git -C /plan commit -m "R<id>', t)            # R1129=1B: decided spec changes are committed
        self.assertIn('generated by reconcile', t)

    def test_peer_brief_sorts_before_acting(self):
        # R843/R845=A: the sort step comes before "Do it". R8894: every card carries modify, so an item not
        # known yet gets the `yes` step (no value means allowed), not a self-sort.
        b = briefs.peer_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', '/plan')
        self.assertIn("Your item's `modify:` line is `yes` (no line: the same", b)
        self.assertIn('post the options to the user.', b)   # R6275 (#14); R16035: how to wait is `ab post`'s output
        self.assertNotIn('prints how to wait', b)
        # R1446: only goal/scope, permissions, irreversible or paid steps go to the user; the rest is decided
        self.assertIn('Only these go to the user first (R1446)', b)
        self.assertIn('Everything else: do it.', b)
        self.assertNotIn('technical choices included', b)    # R8892: the user's preference sentence says it
        self.assertNotIn('Unsure whether it is (b)', b)    # R6275 (#12): the user's preference sentence says it
        self.assertNotIn('treat it as (b)', b)
        self.assertLess(b.index("Your item's `modify:`"), b.index('Do it, then'))

    def test_peer_brief_has_no_intent(self):
        # R4035: the `intent` field is gone. R8894: start-sort-self is gone too.
        b = briefs.peer_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', '/plan')
        self.assertNotIn('intent', b)
        self.assertNotIn('Before you act, sort the item', b)
        b = briefs.peer_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', '/plan', preclaimed='R7', modify='yes')
        self.assertIn("Your item's `modify:` line is `yes`", b)
        self.assertNotIn('Before you act, sort the item', b)

    def test_peer_brief_asks_for_knowledge_line_only_with_a_plan(self):
        # R1025/R2425: the brief points at the plan's findings.md; the knowledge line itself is asked for by
        # `ab done` / `wait` when it is missing, so the brief no longer spells it out.
        # R6802: it is the --knowledge field of the brief's last section (start-fields), so start_brief has it
        b = briefs.start_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', '/plan', False)
        self.assertNotIn('"knowledge: none"', b)
        self.assertIn('/plan/findings.md', b)
        self.assertIn('- `"knowledge"` (always)', b)       # R9109-2: a key of the fields file
        self.assertNotIn('knowledge', briefs.start_brief({}, FLUSH_CMDS, [], 'fam', 'fam', '/b', None, False))

    def test_user_question_template_uses_option_buttons(self):
        # R2237: the post-to-user template carries --option/--recommend so the console shows buttons.
        t = '\n'.join(briefs.headless_rules({'require_approval': ['irreversible']}, FLUSH_CMDS, '/b', 'fam', '/plan'))
        self.assertIn('--option "A|', t)
        self.assertIn('--recommend A', t)
        self.assertNotIn('<context, options>', t)

    def test_knowledge_dir_plan_gets_knowledge_wording(self):
        # R1351: a plan with knowledge/ is told to record in knowledge/. R7219: the flush step and the brief say
        # the same short text (value-knowledge); the steps (lint, stamp, commit with the path) are only in the
        # skill `knowledge`, which the hook / `knowledge rules` carry (R531)
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'knowledge'))
            cmds = dict(FLUSH_CMDS, lint='py lint.py')
            texts = [briefs.rotate_text(cmds, '/b', 'fam', d, 'context 160k tokens >= 150k'),
                     briefs.start_brief({}, cmds, [], 'fam', 'fam', '/b', d, False)]
            for t in texts:
                self.assertIn(f'{d}/knowledge/', t)
                self.assertNotIn('findings.md', t)
                self.assertIn(f'`ab plan knowledge near "{d}" <id> --text', t)     # R6636
                self.assertIn(f'`ab plan knowledge rules "{d}"`', t)
                for gone in ('-- knowledge/<file>', f'py lint.py "{d}"', 'never append', 'expires',
                             'knowledge stamp'):
                    self.assertNotIn(gone, t)
            self.assertNotIn('"knowledge: none"', texts[1])      # R2425: ab done asks for it
            # R16035: a runtime whose hook shows the knowledge rules at the first edit is not told the command too
            hooked = briefs.start_brief({}, cmds, [], 'fam', 'fam', '/b', d, False, hooks=True)
            self.assertIn(f'`ab plan knowledge near "{d}" <id> --text', hooked)
            self.assertNotIn('knowledge rules', hooked)
            s = handoff.successor_brief('fam', '/b', d, 'ab', 'hb')
            self.assertIn('knowledge/', s)
            self.assertNotIn('findings.md', s)
            self.assertNotIn('lint', briefs.flush_step(d))            # no lint command: the step skips it


# --- R2049 (Baseline; was test_brief_baseline.py): the start brief word for word. tests/data/brief_baseline.txt
# holds what start_brief / peer_brief / headless_rules / worktrees.brief_note gave before the texts moved into start
# skills (actionrules/start-*/RULE.md), for every combination below: a few in full, the rest as a sha256 of the text.
# R2084: the same for what an instance is sent mid-run, taken before those texts moved (actionrules/daemon-* and
# hook-checkpoint): wake_text / rotate_text / flush_step (pause_text went in R7214) and the hook's checkpoint_text.
#
# A wording change made on purpose: delete tests/data/brief_baseline.txt and run `tests/test_briefs.py::Baseline`
# once; it writes the new baseline and fails that one run (so a missing baseline never passes unseen); the diff of
# the file's full texts is what every instance is told differently from then on. R7221: two branches that each
# regenerate it conflict only here; the merge queue deletes it and runs that class again on the merged code
# (pyproject.toml [tool.brickyard.regenerate]) instead of handing the branch back.
BASELINE = os.path.join(HERE, 'data', 'brief_baseline.txt')
SEP = '=========='

BL_CMDS = {'long': {'ab': 'python /code/abx.py ab', 'handoff': 'python /code/abx.py handoff',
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

        for item, ans, plan, pol, cmds in itertools.product(ITEMS, ANSWERS, PLANS, POLS, BL_CMDS):
            pre = ITEMS[item] and dict(ITEMS[item])
            if pre and ANSWERS[ans] is not None:
                pre['answers'] = ANSWERS[ans]
            if pre and ans == 'yes':
                pre['hints'] = HINTS
                pre['more'] = MORE if plan == 'know' else []
            if pre and ans == 'no' and plan == 'princ':
                pre['more'] = MORE       # R3403: weaker matches only (a flat item): no "Weaker matches" line
            put(f'start item={item} answers={ans} plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], BL_CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, False,
                                             preclaim=pre))
        # R6275 (#3): a runtime with the action rules hook (claude_code) is not given the Just-in-time skill list;
        # R6750: and is given the parallel-calls line (parallel_calls)
        for item, plan in itertools.product(('yes', 'nopre'), ('know', 'noplan')):
            put(f'start hooks=yes item={item} plan={plan}', plan,
                lambda p: briefs.start_brief(POLS['full'], BL_CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p, False,
                                             preclaim=ITEMS[item], hooks=True, parallel=True))
        for pre, ans, plan, pol in itertools.product((None, 'R7'), ANSWERS, PLANS, POLS):
            put(f'peer preclaimed={pre} answer={ans} plan={plan} pol={pol}', plan,
                lambda p: briefs.peer_brief(POLS[pol], BL_CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                            preclaimed=pre, answer=ANSWERS[ans]))
        # R3578: the item's `modify`
        for modify, plan, pol in itertools.product(('yes', 'no'), PLANS, POLS):
            put(f'peer modify={modify} plan={plan} pol={pol}', plan,
                lambda p: briefs.peer_brief(POLS[pol], BL_CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                            preclaimed='R7', answer=False, modify=modify))
        for plan, pol, cmds in itertools.product(PLANS, POLS, BL_CMDS):
            put(f'successor plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], BL_CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, True,
                                             preclaim=ITEMS['yes']))     # a successor is given no item
            # R3578: the daemon says `modify: no` for a successor started without a worktree
            put(f'successor modify=no plan={plan} pol={pol} cmds={cmds}', plan,
                lambda p: briefs.start_brief(POLS[pol], BL_CMDS[cmds], SETUP[cmds], 'fam', 'wl', '/b', p, True,
                                             modify='no'))
        for note, kw in NOTES.items():
            put(f'note {note}', 'know', lambda p: worktrees.brief_note(WT, **kw))
            wt = dict({'info': WT, 'merge_queue': False, 'fix': None}, **kw)     # as core.start_instance gives it
            put(f'worktree item=yes note={note}', 'know',
                lambda p: briefs.start_brief(POLS['full'], BL_CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                             False, preclaim=ITEMS['yes'], worktree=wt))
            put(f'worktree successor note={note}', 'know',
                lambda p: briefs.start_brief(POLS['full'], BL_CMDS['long'], SETUP['long'], 'fam', 'wl', '/b', p,
                                             True, worktree=wt))
        for pol, asks, ab in itertools.product(POLS, ('yes', 'no'), ('full', 'ab')):
            put(f'headless pol={pol} asks={asks} ab={ab}', 'know',
                lambda p: briefs.headless_rules(POLS[pol], BL_CMDS['long'], '/b', 'wl', p, list_asks=asks == 'yes',
                                                ab='ab' if ab == 'ab' else None))
        # R2084: what the daemon sends mid-run (wake, rotate, its flush step) and the hook's token reminder
        for cmds, lines in itertools.product(BL_CMDS, WAKES):
            put(f'wake cmds={cmds} lines={lines}', 'know',
                lambda p: briefs.wake_text(BL_CMDS[cmds], '/b', 'wl', WAKES[lines],
                                           ['R7'] if lines == 'two' else []))     # R11630: the card it holds
        for plan, cmds in itertools.product(PLANS, BL_CMDS):
            put(f'flush plan={plan} cmds={cmds}', plan, lambda p: briefs.flush_step(p, BL_CMDS[cmds].get('lint')))
            for how, why in ROTATES.items():
                put(f'rotate plan={plan} cmds={cmds} {how}', plan,
                    lambda p: briefs.rotate_text(BL_CMDS[cmds], '/b', 'wl', p, why))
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
