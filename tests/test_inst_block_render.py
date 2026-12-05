"""Workload column session rows (board R5600): no 'turn 1 (start)' (R5605), no daemon: note (R5606), and the
model · effort the session runs on (R5607). Renders the real app.js instBlock under node (skipped without node)."""
import json
import os
import re
import shutil
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js')

RUNNER = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function esc('), b = src.indexOf("document.addEventListener('click', async e");
function el(sel) { return { sel, innerHTML: '', querySelectorAll: () => [], querySelector: () => null,
  contains: () => false, classList: { add() {}, remove() {} }, dataset: {}, style: {} }; }
global.document = { querySelector: el, querySelectorAll: () => [], activeElement: null, getElementById: () => null,
  addEventListener() {} };
global.localStorage = { getItem: () => null, setItem() {} };
global.CSS = { escape: s => s };
global.location = { search: '', pathname: '/', href: 'http://localhost/' };
const inp = JSON.parse(fs.readFileSync(0, 'utf8'));
eval('const $ = (sel) => document.querySelector(sel);' +
     'const S = { state: null, now: inp.now, sig: {}, openCards: new Set(), openSteps: new Set(), steps: {}, more: { done: [] } };' +
     src.slice(a, b) + ';process.stdout.write(JSON.stringify({html: instBlock(inp.i, {})}));');
"""


def render(i, now=2000.0):
    r = subprocess.run(['node', '-e', RUNNER, APP], input=json.dumps({'i': i, 'now': now}),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)['html']


def text(html):
    """The visible text (age() wraps its figure in a live-ticking span)."""
    return re.sub(r'<[^>]+>', '', html)


def inst(**kw):
    i = {'id': 'abc123', 'name': 'brickyard', 'source': 'daemon', 'state': 'active', 'context_pct': 12,
         'turn': {'n': 1, 'kind': 'start', 'running': True, 'started_t': 1820.0}, 'claims': [], 'asking': [],
         'note': None, 'model': None, 'model_default': True, 'effort': 'medium'}
    i.update(kw)
    return i


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class InstBlockRenderTests(unittest.TestCase):
    def test_first_turn_shows_only_its_age(self):   # R5605
        t = text(render(inst()))
        self.assertIn('started 3m ago', t)
        self.assertNotIn('turn', t)
        self.assertNotIn('(start)', t)

    def test_later_turn_shows_number_and_kind(self):   # R5605
        t = text(render(inst(turn={'n': 3, 'kind': 'answer', 'running': False, 'ended_t': 1940.0})))
        self.assertIn('turn 3 (answer) ended 1m ago', t)

    def test_model_and_effort_before_ctx(self):   # R5607
        html = render(inst(model='claude-opus-5-5', model_default=False, effort='high'))
        self.assertIn('model <b>claude-opus-5-5</b> · effort <b>high</b>', html)   # full name, as the picker
        self.assertNotIn('(default)', html)
        self.assertLess(html.index('model <b>'), html.index('ctx <b>'))

    def test_account_default_model_is_flagged(self):   # R5607
        self.assertIn('model <b>claude-sonnet-5-5</b> (default) · effort <b>medium</b>',
                      render(inst(model='claude-sonnet-5-5', model_default=True)))
        self.assertIn('model <b>default</b> · effort <b>medium</b>', render(inst()))   # CLI's own default

    def test_own_note_still_shows(self):   # R5606: the view drops only the daemon's note
        self.assertIn('“looking at R12”', render(inst(note='looking at R12')))

    def test_badge_is_the_daemons_status(self):   # R8254: shown as is, not worked out from turn / bg / asking
        idle_turn = {'n': 1, 'running': False, 'ended_t': 1900.0}
        html = render(inst(turn=idle_turn, activity={'state': 'background', 't': 1990.0,
                                                     'bg': {'t': 1990.0, 'turns': 2, 'busy': False}}))
        self.assertIn('<span class="badge b-running">background</span>', html)
        self.assertIn('waiting on its own background jobs', text(html))
        self.assertIn('2 turns of its own so far', text(html))
        # a still-running turn in the record but the daemon says waiting: the badge follows the daemon
        html = render(inst(activity={'state': 'waiting', 't': 1990.0, 'waiting_on': ['R9']}))
        self.assertIn('<span class="badge b-waiting">waiting</span>', html)
        html = render(inst(state='failed', turn=idle_turn, activity={'state': 'ended', 'detail': 'failed'}))
        self.assertIn('<span class="badge b-failed">ended · failed</span>', html)
        html = render(inst(turn=idle_turn, activity={'state': 'idle', 'bg': {'t': 100.0, 'turns': 1, 'busy': False}}))
        self.assertIn('<span class="badge b-idle">idle</span>', html)
        self.assertIn('nothing since', text(html))
        self.assertIn('<span class="badge b-active">active</span>', render(inst()))   # not ticked over yet


if __name__ == '__main__':
    unittest.main()
