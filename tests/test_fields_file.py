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
            'checklist': [{'id': 'R9-1', 'what': '把 a|b 两栏合并'},
                          {'id': 'R9-2', 'what': '左上角加按钮，点了出申请', 'after': ['R9-1']}],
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
        ab(self.dir, 'scripts', 's1', 'claim', rid)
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

    def test_wait_with_a_fields_file(self):
        rid = self.card()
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
        self.assertIn('checklist[1].after[0] R9-7 is not an item of this checklist', out)
        d = good()
        d['sources'] = 'a.py'
        rc, out = ab(self.dir, 'scripts', 's1', 'done', rid, '--fields-file', self.file(d))
        self.assertIn('sources is no field of the result', out)
        self.assertEqual(Board(self.dir).fold()[rid]['state'], 'claimed')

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
