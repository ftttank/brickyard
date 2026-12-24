"""R9109-1 (the user, R9109 / R9209, authorized R9214): a result round is stored as its fields (RESULT_FIELDS, in
that order) on the done / wait event; its text is put together from them when shown. A round stored before
(text + [details] block) is turned into the same shape when read, the log left as it is."""
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_board import ab, fields  # noqa: E402

from brickyard.board import Board  # noqa: E402
from brickyard.board_text import (RESULT_FIELDS, compose_fields, event_fields, fields_text,  # noqa: E402
                                  legacy_fields, make_fields, result_view)

LIST = ('R9-1 | 改缓存\n'
        'R9-2 | 加按钮 | after R9-1\n'
        'dropped: R8-3: 已做完')
NF = {'not_a_fix': '新功能'}          # R12148-3: every handed-in item carries a cause
ACC = {'id': 'R9-3', 'kind': 'acceptance', 'what': '页面秒开', 'decided': ['一秒内（R9）']}      # R16513: the tree
ITEMS = [ACC, {'id': 'R9-1', 'kind': 'todo', 'what': '改缓存', 'under': 'R9-3', 'cause': NF, 'files': ['src/cache.py']},
         {'id': 'R9-2', 'kind': 'todo', 'what': '加按钮', 'under': 'R9-3', 'after': ['R9-1'], 'cause': NF, 'files': []}]
DROPPED = [{'id': 'R8-3', 'why': '已做完'}]


def args(board):
    """The result handed in by these tests (R9789: a fields file)."""
    return fields(board, explain='这是阐述', conclusion='计划如此',
                  basis=[{'fact': '实测 30 分钟', 'from': 'R12 的日志'}], checklist=ITEMS, dropped=DROPPED,
                  changes='无代码改动')


class ResultFieldsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')

    def tearDown(self):
        self.tmp.cleanup()

    def card(self):
        rid = Board(self.dir).post('request', 'scripts', 'user', 'plan it', instance='ui', discuss=True)['id']
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        return rid

    def events(self, rid, op):
        with open(os.path.join(self.dir, 'board.jsonl'), encoding='utf-8') as fh:
            return [e for e in map(json.loads, fh) if e.get('id') == rid and e.get('op') == op]

    def expected(self):
        return {'conclusion': '计划如此', 'explain': '这是阐述',
                'acceptance': [], 'basis': [{'fact': '实测 30 分钟', 'from': 'R12 的日志'}],
                'checklist': [ACC, dict(ITEMS[1], after=[]), ITEMS[2]],
                'dropped': [{'id': 'R8-3', 'why': '已做完'}],
                'changes': '无代码改动', 'recheck': '', 'knowledge': 'none'}

    def test_done_stores_fields_not_text(self):
        rid = self.card()
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *args(self.dir))
        self.assertEqual(rc, 0, out)
        ev = self.events(rid, 'done')[-1]
        self.assertNotIn('result', ev)                          # no text in the log
        self.assertEqual(list(ev['fields']), list(RESULT_FIELDS))   # stored in schema order
        it = Board(self.dir).fold()[rid]
        self.assertEqual(it['fields'], self.expected())
        self.assertTrue(it['result'].startswith('计划如此\n\n这是阐述'))   # put together when read
        self.assertIn('[details]\nbasis: 实测 30 分钟', it['result'])
        for k in ('conclusion', 'basis', 'checklist'):          # R9109-3: no text copies next to the fields
            self.assertNotIn(k, it)

    def test_wait_stores_fields_and_carries_them_to_given(self):
        rid = self.card()
        Board(self.dir).post('request', 'user', 'scripts', 'A or B?', refs=[rid])    # R14066-1: a card to wait on
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', rid, '--on', 'user', *args(self.dir))
        self.assertEqual(rc, 0, out)
        ev = self.events(rid, 'wait')[-1]
        self.assertNotIn('note', ev)
        it = Board(self.dir).fold()[rid]
        self.assertEqual(it['waiting']['fields'], self.expected())
        self.assertIn('这是阐述', it['waiting']['note'])

    def test_old_and_new_rounds_have_the_same_shape(self):
        new = make_fields('计划如此', '这是阐述', '实测 30 分钟', LIST, 'R12 的日志', '无代码改动', '', 'none')
        old_text = compose_fields('计划如此\n\n这是阐述', {'basis': '实测 30 分钟', 'checklist': LIST,
                                                       'sources': 'R12 的日志', 'changes': '无代码改动',
                                                       'knowledge': 'none'})
        old_ev = {'op': 'done', 'result': old_text, 'conclusion': '计划如此', 'basis': '实测 30 分钟',
                  'checklist': LIST}
        self.assertEqual(event_fields(old_ev), new)
        self.assertEqual(event_fields({'op': 'done', 'fields': new}), new)
        self.assertEqual(fields_text(new), old_text)      # readers not yet on fields see the same text

    def test_legacy_conversion(self):
        # a user's answer: plain text, no conclusion
        f = legacy_fields('就按 A 做')
        self.assertEqual((f['explain'], f['basis'], f['checklist'], f['conclusion']), ('就按 A 做', [], [], ''))
        # an old result with only the [details] block (conclusion / basis not on the event), multi-line changes,
        # a `none (<why>)` checklist
        text = ('一句话结论\n\n正文\n\n[details]\nbasis: 前提一\nsources: a.py\nchecklist: none (无事可做)\n'
                'changes: abc123 改了 x\n  测试 3 过\nrecheck: none (不需)\nknowledge: foo\n[/details]')
        f = legacy_fields(text, conclusion='一句话结论')
        self.assertEqual(f['explain'], '正文')
        self.assertEqual(f['basis'], [{'fact': '前提一', 'from': 'a.py'}])
        self.assertEqual((f['checklist'], f['dropped']), ([], []))
        self.assertEqual(f['changes'], 'abc123 改了 x\n  测试 3 过')
        self.assertEqual((f['recheck'], f['knowledge']), ('none (不需)', 'foo'))
        # a dropped line without `<id>:` keeps its words as one item
        f = legacy_fields('x', checklist='R1-1 | a | b | c | d\ndropped: R1-2 已做完（R9）')
        self.assertEqual(f['dropped'], [{'id': '', 'why': 'R1-2 已做完（R9）'}])

    def test_old_log_event_folds_to_fields(self):
        rid = self.card()
        b = Board(self.dir)
        old = compose_fields('旧结论\n\n旧正文', {'basis': '旧前提', 'knowledge': 'none'})
        b.done(rid, None, old, True, {'conclusion': '旧结论', 'basis': '旧前提'})   # how a done was stored before
        it = b.fold()[rid]
        self.assertEqual(it['result'], old)
        self.assertEqual(it['fields']['explain'], '旧正文')
        self.assertEqual(it['fields']['basis'], [{'fact': '旧前提', 'from': ''}])
        self.assertEqual(list(it['fields']), list(RESULT_FIELDS))

    # R9109-3: the readers take the parts from the fields
    def chain(self):
        """A (done, with sources naming a file:line and a card) <- B (done) <- C (claimed): A is two rounds back,
        B the quoted one."""
        b = Board(self.dir)
        a = self.card()
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, *fields(
            self.dir, explain='A 的阐述', conclusion='A 结论',
            basis=[{'fact': 'A 的前提', 'from': 'board.py:120 和 R12 的日志'}], changes='A 改了 x',
            recheck='数 A 的次数 | 现在 1 | 预期 0', checklist=ITEMS, dropped=DROPPED))
        self.assertEqual(rc, 0, out)
        q = b.post('request', 'scripts', 'user', 'B', instance='ui', refs=[a], modify=False)['id']
        ab(self.dir, 'scripts', 's1', 'claim', q)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', q, *fields(
            self.dir, explain='B 的阐述', conclusion='B 结论', basis=[{'fact': 'B 的前提', 'from': 'cli.py:5 与 R13'}],
            changes='B 改了 y', recheck='数 B 的次数 | 现在 1 | 预期 0'))
        self.assertEqual(rc, 0, out)
        c = b.post('request', 'scripts', 'user', 'C', instance='ui', refs=[q])['id']
        return b.fold(), c

    def test_thread_carries_fields_by_round(self):
        from brickyard.thread_context import thread_lines
        items, c = self.chain()
        text = '\n'.join(thread_lines(items[c], items)[0])
        older, quoted = text.split('--- ref', 2)[1:]
        self.assertTrue(quoted.lstrip().startswith(items[c]['refs'][0]))
        # the older round: conclusion + basis facts, sources cut to card ids, no explain / changes / recheck
        self.assertIn('A 结论', older)
        self.assertIn('依据：A 的前提（出处：R12）', older)
        for no in ('board.py', ':120', 'A 的阐述', 'A 改了 x', '数 A'):
            self.assertNotIn(no, older)
        # the quoted round: conclusion, explain, basis with all its sources, changes; no recheck, no knowledge
        for want in ('B 结论', 'B 的阐述', '- B 的前提', '出处：cli.py:5 与 R13', '改动：\n> B 改了 y'):
            self.assertIn(want, quoted)
        for no in ('数 B', 'recheck', 'knowledge', '[details]'):
            self.assertNotIn(no, quoted)
        # the checklist: once, A's (the latest on the chain), whole
        self.assertEqual(text.count('R9-2 | 加按钮'), 1)
        self.assertIn('dropped: R8-3: 已做完', text)

    def test_thread_carries_notes_added_after_hand_in(self):
        """R19383-3: a later round's `ab note` on a proposal reaches the card that Quotes it, or that Quotes a round
        after it; a note from while it was worked and the daemon's own do not."""
        from brickyard.thread_context import thread_lines
        b, rid = Board(self.dir), self.card()
        rc, out = ab(self.dir, 'scripts', 's1', 'note', rid, '--text', '做到一半')
        self.assertEqual(rc, 0, out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *args(self.dir))
        self.assertEqual(rc, 0, out)
        b.note(rid, '看板自己的话', by='daemon')
        rc, out = ab(self.dir, 'scripts', 's2', 'note', rid, '--text', '取代 R9-1：改成换索引')
        self.assertEqual(rc, 0, out)
        rc, out = ab(self.dir, 'scripts', 's2', 'note', rid, '--text', '取代 R9-2：不加按钮')
        self.assertEqual(rc, 0, out)
        c = b.post('request', 'scripts', 'user', 'go', instance='ui', refs=[rid], modify=True)['id']
        later = b.post('request', 'scripts', 'user', 'side question', instance='ui', refs=[c])['id']
        items = b.fold()
        for card in (c, later):
            text = '\n'.join(thread_lines(items[card], items)[0])
            self.assertEqual(text.count('取代 R9-1：改成换索引'), 1)
            self.assertLess(text.index('R9-1 | 改缓存'), text.index('取代 R9-1'))     # after the list it changes
            self.assertLess(text.index('取代 R9-1'), text.index('取代 R9-2'))
            for no in ('做到一半', '看板自己的话'):
                self.assertNotIn(no, text)

    def test_recheck_and_knowledge_read_from_the_field(self):
        from brickyard.board_text import item_rounds, knowledge_missing, recheck_set
        self.assertTrue(recheck_set({'recheck': '数 X | 现在 1'}))
        for no in ('', 'none (不需)', '不设', 'N/A'):
            self.assertFalse(recheck_set({'recheck': no}), no)
        # an old result that wrote its recheck line in the text itself still counts (legacy_fields)
        self.assertTrue(recheck_set(legacy_fields('改好了\n复查: 数 X | 现在 1')))
        self.assertTrue(recheck_set(item_rounds({'state': 'done', 'result': '改好了\n复查: 数 X'})[-1]))
        kd = os.path.join(self.tmp.name, 'knowledge')
        os.makedirs(kd)
        self.assertEqual(knowledge_missing(self.dir, 'none'), '')
        self.assertEqual(knowledge_missing(self.dir, '正文\nknowledge: none'), kd)    # a text line is not the field

    def test_no_details_split_outside_the_legacy_conversion(self):
        """Only legacy_fields (board_text) cuts the old [details] text into parts."""
        src = os.path.join(os.path.dirname(HERE), 'src', 'brickyard')
        hits = []
        for root, _, files in os.walk(src):
            for fn in files:
                if not fn.endswith('.py'):
                    continue
                with open(os.path.join(root, fn), encoding='utf-8') as fh:
                    for i, ln in enumerate(fh, 1):
                        if re.search(r'split_details\(|_DETAIL_BLOCK|recheck_line\(|\bKNOWLEDGE_RE\b', ln):
                            hits.append((fn, ln.strip()))
        self.assertEqual({fn for fn, _ in hits}, {'board_text.py'}, hits)
        calls = [ln for _, ln in hits if 'split_details(' in ln and not ln.startswith('def ')]
        self.assertEqual(calls, ['answer, details = split_details(text)'])     # in legacy_fields alone
        calls = [ln for _, ln in hits if 'recheck_line(' in ln and not ln.startswith('def ')]
        self.assertEqual(len(calls), 2, calls)       # has_recheck_line's body and legacy_fields

    def test_old_knowledge_receipt_line_is_the_knowledge_field(self):
        # R9109-4: a result from before R6802 ends its answer with `knowledge: …` (the page's KN_LINE hid it)
        f = legacy_fields('答完了\n> 引用\n\nknowledge: Some entry\n这是知识: 保留')
        self.assertEqual(f['knowledge'], 'Some entry')
        self.assertEqual(f['explain'], '答完了\n> 引用\n\n这是知识: 保留')   # a mid-line mention stays

    def test_result_view_rounds_item_and_settled_text(self):
        # R9109-4: what the console draws: rounds of fields (given, then the current one), the checklist item a
        # code card was posted for on a round with changes, the board's own text around a settled wait's note
        body = 'R9-4 | 按栏显示 | app.js | 一份拆法 | 测试过 | after R9-1'
        rid = Board(self.dir).post('request', 'scripts', 'user', 'R9-4 按栏显示', body=body, instance='ui')['id']
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        b = Board(self.dir)
        self.assertEqual(result_view(b.fold()[rid]), [])                  # working: nothing to draw
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, *fields(
            self.dir, explain='这是阐述', conclusion='计划如此', basis=[{'fact': '实测 30 分钟', 'from': 'R12 的日志'}],
            changes='无代码改动'))
        self.assertEqual(rc, 0, out)
        (r,) = result_view(b.fold()[rid])
        self.assertEqual({k: r[k] for k in RESULT_FIELDS}, dict(self.expected(), checklist=[], dropped=[]))
        # an old five-part item line (before R9665): its id, what and after alone
        self.assertEqual(r['item'], {'id': 'R9-4', 'what': '按栏显示', 'after': ['R9-1']})
        self.assertNotIn('more', r)
        note = fields_text(r)
        it = {'id': 'R1', 'state': 'done', 'title': 't', 'fields': r, 'result_added': '(settled by the board)\n' + note,
              'waited': {'note': note}, 'given': [{'text': '上一轮\n\n其正文', 'conclusion': '上一轮'}]}
        old, cur = result_view(it)
        self.assertEqual((old['conclusion'], old['explain']), ('上一轮', '其正文'))
        self.assertNotIn('item', old)                                     # no changes in that round
        self.assertEqual(cur['more'], '(settled by the board)')
        self.assertEqual(result_view({'id': 'R2', 'state': 'cancelled', 'result': '不要了'}), [])


if __name__ == '__main__':
    unittest.main()
