"""R9109-2 (the user, R9109 / R9172 / R9209, authorized R9214): `ab done/wait --fields-file <path>` takes the
result as one JSON file; result_schema.json is the one definition of its keys, order and checks, and of what the
brief says of each field. A refusal names the JSON path. R9789: it is the only way in; the old per-field
options (--result, --conclusion, --basis, ...) are gone."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_board import ab  # noqa: E402

from brickyard import actionrules, result_schema  # noqa: E402
from brickyard.board import Board  # noqa: E402
from brickyard.board_text import RESULT_FIELDS  # noqa: E402


def good():
    return {'conclusion': '计划如此', 'explain': '这是阐述',
            'basis': [{'fact': '实测 30 分钟', 'from': 'R12'}, {'fact': '两处读同一份', 'from': 'R13'}],
            'checklist': [{'id': 'R9-1', 'kind': 'todo', 'under': 'R9-3', 'what': '把 a|b 两栏合并',
                           'cause': {'not_a_fix': '用户要的版面'}, 'files': ['src/page.py']},
                          {'id': 'R9-2', 'kind': 'todo', 'under': 'R9-3', 'what': '左上角加按钮，点了出申请',
                           'after': ['R9-1'], 'cause': {'not_a_fix': '新功能'}, 'files': ['src/button.js']},
                          {'id': 'R9-3', 'kind': 'acceptance', 'what': '能在一页里看完并申请',
                           'decided': ['一页看完（R439）']}],
            'dropped': [{'id': 'R8-3', 'why': '已做完'}],
            'changes': '', 'recheck': '', 'knowledge': 'none'}


class FieldsFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')
        with open(os.path.join(self.tmp.name, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Plan\n')

    def tearDown(self):
        self.tmp.cleanup()

    def card(self, discuss=True):
        rid = Board(self.dir).post('request', 'scripts', 'user', 'plan it', instance='ui', discuss=discuss)['id']
        rc, out = ab(self.dir, 'scripts', 's1', 'claim', rid)
        self.assertEqual(rc, 0, out)     # R16285: a failed claim showed later only as 'open' != 'claimed'
        return rid

    def file(self, data):
        p = os.path.join(self.tmp.name, 'fields.json')
        with open(p, 'w', encoding='utf-8') as fh:
            json.dump(data, fh, ensure_ascii=False)
        return p

    def events(self, rid, op):
        with open(os.path.join(self.dir, 'board.jsonl'), encoding='utf-8') as fh:
            return [e for e in map(json.loads, fh) if e.get('id') == rid and e.get('op') == op]

    def test_schema_is_the_field_order(self):
        self.assertEqual(result_schema.keys(), RESULT_FIELDS)

    def test_done_with_a_fields_file(self):
        rid = self.card()
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(good()))
        self.assertEqual(rc, 0, out)
        ev = self.events(rid, 'done')[-1]
        self.assertEqual(list(ev['fields']), list(RESULT_FIELDS))
        self.assertNotIn('handed', ev)
        f = Board(self.dir).fold()[rid]['fields']
        self.assertEqual(f['checklist'][0]['what'], '把 a|b 两栏合并')     # a `|` in a part is kept, not refused
        self.assertEqual(f['checklist'][0]['after'], [])
        self.assertEqual(f['basis'][1], {'fact': '两处读同一份', 'from': 'R13'})

    def test_knowledge_review_names_every_listed_entry(self):
        """R13311-1: like a plan checklist, a knowledge-review card is refused until its result names every entry
        its body lists."""
        body = ('2 knowledge entries to go through\n\n- knowledge/a.md: written or changed since the last pass '
                '(anchor -)\n- knowledge/b-c.md: listed on 10 items (anchor -)\n\nGo through each entry')
        rid = Board(self.dir).post('request', 'scripts', 'reconcile', 'knowledge: 2 entries', body,
                                   type='knowledge-review', modify=False)['id']
        ab(self.dir, 'scripts', 's1', 'claim', rid)
        g = dict(good(), checklist=[], dropped=[], explain='a.md: keep — read at every merge')
        g.pop('checklist'), g.pop('dropped')
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(g))
        self.assertNotEqual(rc, 0)
        self.assertIn('b-c.md', out)
        g['explain'] += '\nb-c.md: delete — only history'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(g))
        self.assertEqual(rc, 0, out)

    def test_decided_choices_are_kept_and_read_back(self):
        """R10083: the settled choices go one per `decided` entry, shown as indented lines under the item that
        the text form reads back; a long what or entry is refused with where to move it. R16513: they stand on
        the acceptance, its to-dos under it."""
        from brickyard.board_text import checklist_text, parse_checklist
        rid = self.card()
        d = good()
        d['checklist'][2]['decided'] = ['帧距默认 0.1 秒（R439）', '总量不超过 20GB（R413）']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)
        f = Board(self.dir).fold()[rid]['fields']
        self.assertEqual(f['checklist'][2]['decided'], ['帧距默认 0.1 秒（R439）', '总量不超过 20GB（R413）'])
        self.assertNotIn('decided', f['checklist'][1])
        self.assertNotIn('after', f['checklist'][2])
        text = checklist_text(f)
        self.assertIn('验收 R9-3 | 能在一页里看完并申请\n  - 帧距默认 0.1 秒（R439）\n  - 总量不超过 20GB（R413）\n'
                      '  待办 R9-1 | 把 a|b 两栏合并\n    不是修错：用户要的版面\n  待办 R9-2', text)   # R12148-3: the cause
        items, _ = parse_checklist(text)
        self.assertEqual(items[0]['decided'], f['checklist'][2]['decided'])
        self.assertEqual([(i['id'], i['kind']) for i in items],
                         [('R9-3', 'acceptance'), ('R9-1', 'todo'), ('R9-2', 'todo')])
        rid2 = self.card()
        d['checklist'][1]['what'] = '长' * 101
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid2, '--fields-file', self.file(d))
        self.assertNotEqual(rc, 0)
        self.assertIn('checklist[1].what', out)
        self.assertIn('decided', out)

    def test_wait_with_a_fields_file(self):
        rid = self.card()
        Board(self.dir).post('request', 'user', 'scripts', 'A or B?', refs=[rid])    # R14066-1: a card to wait on
        rc, out = ab(self.dir, 'scripts', 's1', 'wait', rid, '--on', 'user', '--fields-file', self.file(good()))
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(self.dir).fold()[rid]['waiting']['fields']['conclusion'], '计划如此')

    def test_refusal_names_the_json_path(self):
        rid = self.card()
        d = good()
        del d['basis'][1]['from']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertNotEqual(rc, 0)
        self.assertIn('basis[1].from is missing', out)
        self.assertIn('This field: - `"basis"`', out)        # the brief's words for that field
        d = good()
        d['checklist'][1]['after'] = ['R9-7']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertIn('checklist[1].after[0] R9-7 is not a to-do of this checklist', out)
        d = good()
        d['sources'] = 'a.py'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertIn('sources is no field of the result', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

    def test_a_recheck_expects_a_number(self):
        """R17583: a recheck whose expected part holds no digit is refused by done and wait; none needs no number."""
        def why(line):
            return [p for p, _ in result_schema.validate(dict(good(), recheck=line))]
        for bad in ('拒绝次数 | 现在 12 | 预期 明显减少 | 何时 5 次合并', 'refusals | now 12 | expected fewer | when 5 merges',
                    'refusals｜now 12｜Expected: clearly less｜when 3 days', '下次更新后看 3 个包还在不在',
                    'unexpected exits 4 | now 2 | when 3 days'):
            self.assertEqual(why(bad), ['recheck'], bad)
        for ok in ('', 'none (proven by a test)', '不设（测试已证明）', 'x | 现在：daemon 数 | 预期：5 天内 ≥ 4 张 | 何时 5 天',
                   'x | now 3 | expected < 2 | when 5 merges', 'x | now 60% | expected 约 ３０% | when 5 merges',
                   'x, now 3, expected 0, when 5 merges'):
            self.assertEqual(why(ok), [], ok)
        rid = self.card()
        p = self.file(dict(good(), recheck='refusals | now 12 | expected fewer | when 5 merges'))
        for cmd in (('done', rid), ('wait', rid, '--on', 'merges:5', '--deadline', '3d')):
            rc, out = ab(self.dir, 'scripts', 's1', *cmd, '--fields-file', p)
            self.assertNotEqual(rc, 0)
            self.assertIn('recheck has no number in its expected part', out)
            self.assertIn('This field: - `"recheck"`', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

    def test_checklist_is_a_tree(self):
        """R16513 (R16381-1): every to-do hangs under an acceptance of the list or is shared; the frame holds the
        user's words with their card, or a question still open; a flat item (no kind) is refused."""
        def why(*items):
            return dict(result_schema.validate(dict(good(), checklist=list(items))))
        nf = {'not_a_fix': 'n'}
        acc = {'id': 'R9-1', 'kind': 'acceptance', 'what': 'a', 'decided': ['说过（R5）']}
        acc2 = dict(acc, id='R9-2')
        lim = {'id': 'R9-3', 'kind': 'limit', 'what': 'l', 'open': '能不能用？'}
        todo = {'id': 'R9-4', 'kind': 'todo', 'what': 't', 'under': 'R9-1', 'cause': nf}
        self.assertEqual(why(acc, acc2, lim, dict(todo, also=['R9-2']), dict(todo, id='R9-5', under='shared')), {})
        self.assertEqual(why({'id': 'R9-1', 'what': 'flat', 'cause': nf})['checklist[0].kind'], 'is missing')
        for bad, path in ((dict(todo, under='R9-3'), 'under'), (dict(todo, under='R9-8'), 'under'),
                          (dict(todo, also=['R9-1']), 'also[0]'), (dict(todo, decided=['选 A（R5）']), 'decided'),
                          (dict(todo, open='?'), 'open'), ({k: todo[k] for k in todo if k != 'under'}, 'under'),
                          ({k: todo[k] for k in todo if k != 'cause'}, 'cause')):
            self.assertEqual(list(why(acc, lim, bad)), [f'checklist[2].{path}'], bad)
        self.assertEqual(list(why(dict(todo, under='shared'))), ['checklist[0].under'])     # nothing it prepares
        self.assertIn('decided', why({'id': 'R9-1', 'kind': 'acceptance', 'what': 'mine'})['checklist[0]'])
        self.assertEqual(list(why(dict(acc, decided=['我觉得']))), ['checklist[0].decided[0]'])
        self.assertEqual(list(why(dict(acc, cause=nf))), ['checklist[0].cause'])
        # R17546: a refusal names only what is wrong; whose the frame is, the field's own words printed with it say
        rid = self.card()
        for bad in ([dict(acc, decided=[])], [acc, dict(todo, files=[], decided=['选 A（R5）'])]):
            rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file',
                         self.file(dict(good(), checklist=bad)))
            self.assertNotEqual(rc, 0)
            self.assertIn("The frame on top is the user's", out)
            self.assertIn('what the user settled is an acceptance or a limit', out)

    def test_two_todos_on_one_file_are_one(self):
        """R17100-6: R16888's two to-dos both changed memreview.py and were taken; now such a list is refused, unless
        the user's own limit names both (they go live apart)."""
        acc = {'id': 'R9-1', 'kind': 'acceptance', 'what': 'a', 'decided': ['说过（R5）']}
        lim = {'id': 'R9-2', 'kind': 'limit', 'what': 'R9-3 先上线，R9-4 一周后再上线', 'decided': ['分开上线（R5）']}

        def why(a, b, *frame):
            t = {'kind': 'todo', 'what': 't', 'under': 'R9-1', 'cause': {'not_a_fix': 'n'}}
            return result_schema.validate(dict(good(), checklist=[
                acc, dict(t, id='R9-3', files=a), dict(t, id='R9-4', files=b), *frame]))
        both = ['src/brickyard/control/memreview.py', 'src/brickyard/control/knowstale.py']
        [(path, text)] = why(both, both[::-1])
        self.assertEqual(path, 'checklist[2].files')
        self.assertIn('R9-4 changes the same file as R9-3', text)
        self.assertIn('memreview.py', text)
        self.assertTrue(why(both, ['Brickyard\\control\\MemReview.py']))        # the same file, written another way
        self.assertTrue(why(['src/a.py'], ['repo:src/a.py']))
        for a, b in ((both[:1], both[1:]), ([], []), (['one:src/a.py'], ['two:src/a.py'])):
            self.assertEqual(why(a, b), [])
        self.assertEqual(why(both, both, lim), [])
        self.assertTrue(why(both, both, dict(lim, what='分两次上线')))
        for bad in ('src/', 'src/*.py', 'a.py, b.py'):
            self.assertEqual([p for p, _ in why([bad], [])], ['checklist[1].files[0]'], bad)
        self.assertEqual([p for p, _ in result_schema.validate(dict(good(), checklist=[dict(acc, files=[])]))],
                         ['checklist[0].files'])

    def test_autoresearch_proposes_at_most_three_todos(self):
        """R18975 (the user): an autoresearch card hands in at most 3 to-dos; another card type has no such limit."""
        def todos(n):
            t = {'kind': 'todo', 'what': 't', 'under': 'R9-3', 'cause': {'not_a_fix': 'n'}}
            return dict(good(), checklist=[dict(t, id=f'R9-{i + 4}', files=[f'src/f{i}.py']) for i in range(n)]
                        + [good()['checklist'][2]], dropped=[])

        def card(type_):
            rid = Board(self.dir).post('request', 'scripts', 'user', 'research', instance='ui', type=type_)['id']
            ab(self.dir, 'scripts', 's1', 'claim', rid)
            return rid
        a = card('manual:autoresearch')
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, '--fields-file', self.file(todos(4)))
        self.assertNotEqual(rc, 0)
        self.assertIn('has 4 to-dos (R9-4, R9-5, R9-6, R9-7); an autoresearch round proposes at most 3', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, '--fields-file', self.file(todos(3)))
        self.assertEqual(rc, 0, out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', card('manual:reflect'), '--fields-file', self.file(todos(4)))
        self.assertEqual(rc, 0, out)

    def test_a_new_todo_names_its_files_an_old_one_need_not(self):
        """R17100-6: the key is asked for on `ab done`, not for a to-do carried on from a list without it; the files
        reach the next instance and no text the user reads."""
        a, d = self.card(), good()
        for c in d['checklist'][:2]:
            del c['files']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, '--fields-file', self.file(d))
        self.assertNotEqual(rc, 0)
        self.assertIn('does not say in `files` which files R9-1, R9-2 will change', out)
        old = dict(good(), checklist=d['checklist'])
        Board(self.dir).done(a, 's1', 'x', extra={'fields': old})          # a list from before the field
        b = Board(self.dir).post('request', 'scripts', 'user', 'more', instance='ui', discuss=True, refs=[a])['id']
        ab(self.dir, 'scripts', 's1', 'claim', b)
        d['checklist'][1]['files'] = ['src/button.js']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)
        it = Board(self.dir).fold()[b]
        self.assertNotIn('files', it['fields']['checklist'][0])
        self.assertNotIn('button.js', it['result'])
        c = Board(self.dir).post('request', 'scripts', 'user', 'go', instance='ui', refs=[b], modify=True)['id']
        rc, out = ab(self.dir, 'scripts', 's1', 'claim', c)
        self.assertIn('R9-2: src/button.js', out)

    def test_tree_text_shows_gaps_shared_and_open(self):
        from brickyard.board_text import checklist_text
        acc = {'id': 'R9-1', 'kind': 'acceptance', 'what': '推开箱子', 'decided': ['10 次成 8 次（R5）']}
        text = checklist_text({'dropped': [], 'checklist': [
            {'id': 'R9-4', 'kind': 'todo', 'what': '搭环境', 'under': 'shared', 'after': []},
            acc, dict(acc, id='R9-2', what='会停下'), dict(acc, id='R9-6', what='不伤人'),
            {'id': 'R9-5', 'kind': 'todo', 'what': '认箱子', 'under': 'R9-1', 'also': ['R9-6'], 'after': ['R9-4']},
            {'id': 'R9-3', 'kind': 'limit', 'what': '不用仿真真值', 'open': '相机能用几个？'}]})
        self.assertEqual(text, '限制 R9-3 | 不用仿真真值\n  还没定：相机能用几个？\n'
                               '验收 R9-1 | 推开箱子\n  - 10 次成 8 次（R5）\n  待办 R9-5 | 认箱子 | 也为 R9-6 | after R9-4\n'
                               '验收 R9-2 | 会停下\n  - 10 次成 8 次（R5）\n  （还没有待办）\n'
                               '验收 R9-6 | 不伤人\n  - 10 次成 8 次（R5）\n  （靠 R9-5）\n'
                               '共用\n  待办 R9-4 | 搭环境\ndropped: none')

    def test_no_new_todo_while_the_frame_is_open(self):
        """R16513 (R16355-1): the frame first, then the details: a new to-do is refused while an acceptance or limit
        has an open question; one carried on from the earlier list stays when the frame is reopened."""
        a = self.card()
        d = good()
        d['checklist'][2]['open'] = '手机上也要吗？'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, '--fields-file', self.file(d))
        self.assertNotEqual(rc, 0)
        self.assertIn('has new to-dos (R9-1, R9-2) while R9-3 still has an open question', out)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', a, '--fields-file', self.file(good()))
        self.assertEqual(rc, 0, out)
        b = Board(self.dir).post('request', 'scripts', 'user', 'more', instance='ui', discuss=True, refs=[a])['id']
        ab(self.dir, 'scripts', 's1', 'claim', b)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', b, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)
        self.assertEqual(Board(self.dir).fold()[b]['fields']['checklist'][2]['open'], '手机上也要吗？')

    def plan_made(self, checklist=None):
        """A Plan card hands in good()'s tree plus a limit; the user Quotes it with Allow changes. -> that card,
        claimed."""
        p = self.card()
        d = good()
        d['checklist'] = checklist or d['checklist'] + [
            {'id': 'R9-4', 'kind': 'limit', 'what': '不多开页面', 'decided': ['只要一页（R439）']}]
        rc, out = ab(self.dir, 'scripts', 's1', 'done', p, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)
        a = Board(self.dir).post('request', 'scripts', 'user', 'go', instance='ui', refs=[p], modify=True)['id']
        rc, out = ab(self.dir, 'scripts', 's1', 'claim', a)
        self.assertEqual(rc, 0, out)
        self.claimed = out
        return a

    def close(self, rid, *checks, cmd=('done',), **more):
        d = {'conclusion': '做完了', 'explain': '都上线了', 'basis': [{'fact': '跑过', 'from': 'R12'}], 'knowledge': 'none',
             'acceptance': [dict(zip(('id', 'state', 'evidence'), c)) for c in checks], **more}
        return ab(self.dir, 'scripts', 's1', cmd[0], rid, *cmd[1:], '--fields-file', self.file(d))

    def test_a_finished_plan_is_checked_against_its_acceptance(self):
        """R16517 (R16500-1): the card that carries out a plan closes only with every acceptance and limit checked,
        none unmet, after its cards are done; what it stores names what was checked."""
        from brickyard.thread_context import round_full
        a = self.plan_made()
        self.assertIn('check the plan against the user\'s acceptance', self.claimed)
        self.assertIn(result_schema.schema()['properties']['acceptance']['x-brief'], self.claimed)
        met, lim = ('R9-3', 'met', '打开页面，一页看完'), ('R9-4', 'unverified', '还没上线，上线后打开看')
        child = Board(self.dir).post('request', 'scripts', 'scripts', 'R9-1 | 合并', parent=a, instance='s1')['id']
        rc, out = self.close(a, met, lim)
        self.assertNotEqual(rc, 0)
        self.assertIn(f'{child} still runs', out)
        Board(self.dir).cancel(child, 's1', 'test')
        for checks, why in (((), 'has no check of R9-4 (不多开页面), R9-3'), ((met,), 'has no check of R9-4'),
                            ((met, met, lim), 'checks R9-3 twice'), ((met, lim, ('R9-1', 'met', 'x')), 'names R9-1'),
                            ((('R9-3', 'unmet', '要翻两页'), lim), 'has R9-3 unmet')):
            for cmd in (('done',), ('wait', '--on', 'restart:console')):
                rc, out = self.close(a, *checks, cmd=cmd)
                self.assertNotEqual(rc, 0, out)
                self.assertIn(why, out)
                # R17546: the refusal names only what is wrong; the field's own words, printed with it, say the rest
                self.assertIn(result_schema.schema()['properties']['acceptance']['x-brief'], out)
        self.assertIn('ab wait <id> --on children', out)         # what to do about an unmet one
        rc, out = self.close(a, met, lim)
        self.assertEqual(rc, 0, out)
        it = Board(self.dir).fold()[a]
        self.assertEqual(it['fields']['acceptance'], [
            {'id': 'R9-4', 'kind': 'limit', 'what': '不多开页面', 'state': 'unverified', 'evidence': lim[2]},
            {'id': 'R9-3', 'kind': 'acceptance', 'what': '能在一页里看完并申请', 'state': 'met', 'evidence': met[2]}])
        for text in (it['result'], round_full(it['fields'])):
            self.assertIn('验收对照：\n- 限制 R9-4 不多开页面：还没法验证。还没上线，上线后打开看\n'
                          '- 验收 R9-3 能在一页里看完并申请：达到。', text)

    def test_an_unmet_acceptance_goes_on_as_a_card_under_it(self):
        a = self.plan_made()
        b = Board(self.dir)
        c = b.post('request', 'scripts', 'scripts', '再改', 'R9-3 | 去掉第二页', parent=a, instance='s1')['id']
        body = b.fold()[c]['body']
        self.assertIn('限制 R9-4 | 不多开页面', body)
        self.assertIn('验收 R9-3 | 能在一页里看完并申请\n  - 一页看完（R439）', body)
        rc, out = self.close(a, ('R9-3', 'unmet', '要翻两页'), cmd=('wait', '--on', 'children'))
        self.assertEqual(rc, 0, out)         # not closed: a partial check may say why it goes on
        a = self.plan_made()
        Board(self.dir).post('request', 'user', 'scripts', '改成两页？', refs=[a])
        rc, out = self.close(a, ('R9-3', 'unmet', '一页放不下'), cmd=('wait', '--on', 'user'))
        self.assertEqual(rc, 0, out)         # only the user can change the acceptance
        self.assertEqual(Board(self.dir).fold()[a]['waiting']['fields']['acceptance'][0]['state'], 'unmet')

    def test_the_list_changed_by_the_authorizing_card_is_the_one_checked(self):
        from brickyard.thread_context import plan_frame
        a = self.plan_made()
        b = Board(self.dir)
        b.post('request', 'scripts', 'scripts', 'R9-1 | 合并', parent=a, instance='s1')
        lst = good()['checklist']
        rc, out = self.close(a, cmd=('wait', '--on', 'children'), checklist=lst,
                             dropped=[{'id': 'R9-4', 'why': f'{a} 里用户不要了'}])
        self.assertEqual(rc, 0, out)
        it = dict(b.fold()[a])
        it['given'] = [{'fields': it.pop('waiting')['fields']}]
        self.assertEqual([c['id'] for c in plan_frame(it, b.fold())], ['R9-3'])

    def test_no_acceptance_check_outside_a_plan_with_a_frame(self):
        """R16517: a flat list (before R16513), a card that is no plan, and a later card behind the one that carried
        the list out close as before, and may not hand in a check."""
        from brickyard.thread_context import plan_frame
        c = self.card(discuss=False)
        rc, out = self.close(c, ('R9-3', 'met', 'x'))
        self.assertIn('goes only on the card that carries out a plan', out)
        rc, out = self.close(c)
        self.assertEqual(rc, 0, out)
        flat = {'id': 'R1', 'state': 'done', 'discuss': True, 'modify': False, 'fields': {
            'conclusion': 'c', 'checklist': [{'id': 'R1-1', 'what': 'w'}]}}
        self.assertEqual(plan_frame({'id': 'R2', 'modify': True, 'refs': ['R1']}, {'R1': flat}), [])
        tree = dict(flat, fields={'conclusion': 'c', 'checklist': good()['checklist']})
        items = {'R1': tree, 'R2': {'id': 'R2', 'state': 'done', 'modify': True, 'refs': ['R1']},
                 'R3': {'id': 'R3', 'state': 'done', 'modify': False, 'refs': ['R2']}}
        self.assertEqual([x['id'] for x in plan_frame(items['R2'], items)], ['R9-3'])
        self.assertEqual(plan_frame({'id': 'R4', 'modify': True, 'refs': ['R3']}, items), [])

    def test_explain_may_name_the_acceptance_but_not_retell_the_todos(self):
        from brickyard.board_text import body_repeats_problem
        lst = good()['checklist'] + [{'id': 'R9-4', 'kind': 'limit', 'what': '不能多开一个页面', 'open': '?'}]
        self.assertEqual(body_repeats_problem('c', '- 能在一页里看完并申请\n- 不能多开一个页面', lst), '')
        self.assertIn('to-do items again', body_repeats_problem('c', '- 把 a|b 两栏合并\n- 左上角加按钮，点了出申请', lst))

    def test_unauthorized_card_proposes_a_change_only_with_its_cause(self):
        """R17955: a plain card the user did not authorize (no Plan) proposes a change as a checklist: a to-do with no
        cause, or half of one, is refused; an answer that proposes nothing needs no list."""
        b = Board(self.dir)
        rid, ask = (b.post('request', 'scripts', 'user', 'why?', instance='ui', modify=False)['id'] for _ in 'ab')
        for i in (rid, ask):
            self.assertEqual(ab(self.dir, 'scripts', 's1', 'claim', i)[0], 0)
        d = good()
        for cause, want in ((None, 'checklist[0].cause is missing'), ({'wrong': 'x'}, 'missing: first, lost, delete, repro')):
            d['checklist'][0].pop('cause', None)
            if cause:
                d['checklist'][0]['cause'] = cause
            rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
            self.assertNotEqual(rc, 0)
            self.assertIn(want, out)
        self.assertEqual(b.fold()[rid]['state'], 'claimed')
        d['checklist'][0]['cause'] = {k: 'v' for k in ('wrong', 'first', 'lost', 'delete', 'repro')}
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)
        del d['checklist'], d['dropped']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', ask, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)

    def test_plan_card_needs_the_checklist_key(self):
        rid = self.card()
        d = good()
        del d['checklist'], d['dropped']
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertNotEqual(rc, 0)
        self.assertIn('checklist is missing: a Plan card', out)
        d['checklist'] = []
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertEqual(rc, 0, out)

    def test_old_options_are_gone(self):
        """R9789: the per-field options (R6802) are no options any more."""
        rid = self.card(discuss=False)
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--result', '阐述', '--conclusion', '结论')
        self.assertNotEqual(rc, 0)
        self.assertIn('unrecognized arguments: --result', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

    def test_fields_file_is_required(self):
        rid = self.card(discuss=False)
        for args in (('done', rid), ('wait', rid, '--on', 'user')):
            rc, out = ab(self.dir, 'scripts', 's1', *args)
            self.assertNotEqual(rc, 0)
            self.assertIn('--fields-file <path> is required', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

    def test_brief_lines_come_from_the_schema(self):
        s = result_schema.schema()['properties']
        t = actionrules.field_text('basis', {'ab': 'ab'})
        self.assertIn(s['basis']['x-brief'], t)
        self.assertIn(s['basis']['x-refused'], t)
        lines = result_schema.brief_lines({'plan': True, 'checklist': False}, {'knowledge-pointer': 'P'})
        self.assertEqual([ln.split('`')[1] for ln in lines.split('\n')],
                         ['"conclusion"', '"explain"', '"basis"', '"changes"', '"recheck"', '"knowledge"'])
        self.assertIn('Record what the item taught: P.', lines)


if __name__ == '__main__':
    unittest.main()
