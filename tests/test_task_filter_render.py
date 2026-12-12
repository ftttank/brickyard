"""Tasks column filter (board R1341): a bucket whose count shows in the filter menu must show its cards.
Runs the real app.js renderTasks under node with a stub DOM; skipped when node is not installed."""
import json
import os
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js')

RUNNER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf("document.addEventListener('click', async e");
const els = {};
function el(sel) { return els[sel] = els[sel] || { sel, innerHTML: '', querySelectorAll: () => [], querySelector: () => null,
  contains: () => false, classList: { add() {}, remove() {} }, dataset: {}, style: {} }; }
global.document = { querySelector: el, querySelectorAll: () => [], activeElement: null, getElementById: () => null,
  addEventListener() {} };
global.localStorage = { getItem: () => null, setItem() {} };
global.CSS = { escape: s => s };
global.location = { search: '', pathname: '/', href: 'http://localhost/' };
const inp = JSON.parse(fs.readFileSync(0, 'utf8'));
eval('const $ = (sel) => document.querySelector(sel);' +
     'const S = { state: null, now: inp.now, sig: {}, openCards: new Set(), openSteps: new Set(), steps: {}, more: { done: [] } };' +
     src.slice(a, b) +
     ';if (inp.stored !== undefined) { localStorage.getItem = () => JSON.stringify(inp.stored); loadFilter(); }' +
     ' else S.filter = inp.filter;' +
     'if (inp.q) { process.stdout.write(JSON.stringify({q: questionBox(inp.q, "tq")})); } else {' +
     '(inp.open || []).forEach(i => S.openCards.add(i)); S.state = inp.state; renderTasks(S.state);' +
     'process.stdout.write(JSON.stringify({tasks: els["#tasks"].innerHTML, summary: els["#task-filter > summary"].innerHTML})); }');
"""


def render(state, flt, now, stored=None, open_cards=()):
    inp = {'state': state, 'filter': flt, 'now': now, 'open': list(open_cards)}
    if stored is not None:
        inp['stored'] = stored
    r = subprocess.run(['node', '-e', RUNNER, APP], input=json.dumps(inp),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


def card(i, bucket, state, t=1000.0):
    return {'id': i, 'state': state, 'bucket': bucket, 'unrouted': False, 'open_questions': 0, 'followups': [],
            'waiting': None, 'unread': False, 'title': f'task {i}', 'text': f'task {i}', 'to': 'user',
            'route': {'how': 'unrouted', 'reason': 'x', 'candidates': ['w']}, 'claim': None,
            'result': 'cancelled in the console', 'thread': [], 'questions': [], 'children': [], 'commits': [], 't': t}


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class TaskFilterRenderTests(unittest.TestCase):
    def test_card_names_the_model_and_effort_it_ran_on(self):   # R14213: board `runs`, each instance once more
        one = dict(card('R1', 'done', 'done'), model='m-pick', effort='high',
                   runs=[{'instance': 'i1', 'model': 'm-big', 'effort': 'high'}])
        two = dict(card('R2', 'done', 'done'), runs=[{'instance': 'i1', 'model': 'm-big', 'effort': 'high'},
                                                     {'instance': 'i2', 'model': None, 'effort': 'medium'}])
        picked = dict(card('R3', 'done', 'done'), model='m-pick', effort='low')
        st = {'tasks': {'tasks': [one, two, picked], 'counts': {'done': 3}, 'limit': 30, 'more': {'done': 0}}}
        html = render(st, ['done'], 2000.0, open_cards=['R1', 'R2', 'R3'])['tasks']
        r1, r2, r3 = (html.split('id="task-' + i + '"')[1].split('class="card task')[0] for i in ('R1', 'R2', 'R3'))
        self.assertIn('ran on <b>m-big</b> · effort <b>high</b></div>', r1)
        self.assertNotIn('m-pick', r1)          # what it ran on, not the pick, once it ran
        self.assertIn('<b>m-big</b> · effort <b>high</b> <span class="id">(i1)</span>; '
                      '<b>CLI default model</b> · effort <b>medium</b> <span class="id">(i2)</span>', r2)
        self.assertIn(' · m-pick · effort low', r3)   # not run yet: the pick, as before

    def test_read_cancelled_card_shows_under_done(self):   # R2064: no Cancelled bucket, it folds into Done
        st = {'tasks': {'tasks': [card('R1', 'needs_you', 'open'), card('R11', 'done', 'cancelled')],
                        'counts': {'needs_you': 1, 'done': 1}, 'limit': 30, 'more': {'done': 0}}}
        out = render(st, ['done'], 2000.0)
        self.assertIn('Done (1)', out['summary'])
        self.assertIn('id="task-R11"', out['tasks'])
        self.assertNotIn('task-R1"', out['tasks'])
        self.assertNotIn('Cancelled', out['summary'])

    def test_saved_cancelled_filter_maps_to_done(self):   # R2064: a filter saved before the change keeps working
        st = {'tasks': {'tasks': [card('R1', 'needs_you', 'open'), card('R11', 'done', 'cancelled')],
                        'counts': {'needs_you': 1, 'done': 1}, 'limit': 30, 'more': {'done': 0}}}
        out = render(st, None, 2000.0, stored=['cancelled', 'done'])
        self.assertIn('Done (1)', out['summary'])
        self.assertIn('id="task-R11"', out['tasks'])

    def test_answer_is_its_own_bubble(self):   # R2216: the answer was a plain line inside the question text
        q = {'id': 'R7', 'state': 'done', 'title': 'which way?', 'from': 'w', 't': 1000.0, 'body': 'A or B',
             'answer': 'A, but skip part 3', 'answered_t': 1500.0, 'options': [], 'replies': [], 'followup': False}
        r = subprocess.run(['node', '-e', RUNNER, APP], input=json.dumps({'q': q, 'now': 2000.0}),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        html = json.loads(r.stdout)['q']
        self.assertIn('<div class="msg user qans"><div class="who">you · answer', html)
        self.assertIn('A, but skip part 3', html.split('qans')[1])
        self.assertNotIn('<b>you:</b>', html)

    def test_cancelled_question_is_not_your_answer(self):   # R5473: the cancel reason showed as "you · answer"
        q = {'id': 'R8', 'state': 'cancelled', 'title': 'which way?', 'from': 'w', 't': 1000.0, 'body': 'A or B',
             'answer': None, 'answered_t': None, 'options': [], 'replies': [], 'followup': False,
             'cancelled': {'by': 'w', 'reason': 'bundled two changes; reposting as two cards', 't': 1500.0}}
        r = subprocess.run(['node', '-e', RUNNER, APP], input=json.dumps({'q': q, 'now': 2000.0}),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        html = json.loads(r.stdout)['q']
        self.assertNotIn('you · answer', html)
        self.assertIn('cancelled by w', html)
        self.assertIn('bundled two changes', html)


if __name__ == '__main__':
    unittest.main()
