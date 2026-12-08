"""R11071: the console's "what is going on now" block (ui/views_now.py), the merge train's stage file
(mergequeue.stage / read_train) and ResidentRuntime.last_tool. Zero tokens: temp family dirs, no daemon.

Run: python -m pytest tests/test_views_now.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board  # noqa: E402
from brickyard.daemon import mergequeue, power  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.resident import ResidentRuntime  # noqa: E402
from brickyard.ui import views, views_now  # noqa: E402
from test_ui import make_family  # noqa: E402

AB = 'python C:/x/adapters/claude_code/abx.py ab --board "C:/p/_board" --as scripts'


class ClassifyTest(unittest.TestCase):
    def test_steps(self):
        c = views_now.classify
        self.assertEqual(c('Bash', f'{AB} done R11 --fields-file C:/s/f.json'), 'deliver')
        self.assertEqual(c('Bash', f'{AB} wait R11 --on restart:daemon --fields-file f'), 'park')
        self.assertEqual(c('Bash', f'{AB} precheck'), 'precheck')
        self.assertEqual(c('Bash', 'python -m pytest -n auto tests/test_x.py'), 'tests')
        # a title that says "done" is not `ab done`: the subcommand is the word after ab [--board X] [--as Y]
        self.assertEqual(c('Bash', f'{AB} post --to user --title "is it done"'), 'work')
        self.assertEqual(c('Read', 'done'), 'work')
        self.assertEqual(c('Bash', 'git -C C:/w log --oneline -3'), 'work')


class TrainLengthTest(unittest.TestCase):
    def test_from_start_to_first_end(self):
        acts = [{'action': 'merge_start', 'branch': 'a', 't': 100}, {'action': 'merge_start', 'branch': 'b', 't': 100},
                {'action': 'merged', 'branch': 'b', 't': 400}, {'action': 'merged', 'branch': 'a', 't': 400},
                {'action': 'merge_start', 'branch': 'c', 't': 1000}, {'action': 'merge_failed', 'branch': 'c', 't': 1100},
                {'action': 'merge_start', 'branch': 'd', 't': 2000}]          # still running: no length
        self.assertEqual(views_now.train_lengths(acts), [300, 100])
        self.assertEqual(views_now._median([300, 100, 200]), 200)


class RT:
    """A runtime whose instances each sit in one tool call (Runtime.last_tool)."""

    def __init__(self, calls):
        self.calls = calls

    def last_tool(self, handle):
        return self.calls.get(handle['instance'])


class OverviewTest(unittest.TestCase):
    """The 12-07 22:14-22:40 evening (R11071): paused to restart the machine, three instances sat in `ab done`
    and one train ran. The block must say so, and say it is not safe yet; then, all stopped, that it is."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.fdir = make_family(self.tmp)
        self.b = Board(os.path.join(self.fdir, '_board'))
        self.now = time.time()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def snap(self, runtime=None):
        return views.Snapshot(self.fdir, now=self.now, runtime=runtime)

    def test_paused_with_three_in_ab_done_and_a_train(self):
        power.pause(self.fdir)
        ids = []
        reg = Registry(self.fdir)
        reg.data['last_tick'] = self.now
        calls = {}
        for k in range(3):
            it = self.b.post('request', 'scripts', 'user', f'card {k}', 'body')
            inst = f'inst-{k}'
            self.b.claim(it['id'], 'scripts', inst)
            ids.append(it['id'])
            reg.instances[inst] = {'id': inst, 'workload': 'scripts', 'state': 'active', 'started_t': self.now - 900,
                                   'handle': {'instance': inst}, 'turn': {'running': True, 'n': 1,
                                                                          'started_t': self.now - 900}}
            calls[inst] = {'tool': 'Bash', 'text': f'{AB} done {it["id"]} --fields-file f.json', 'pending': True,
                           't': self.now - 600}
        # the train: a stopped instance's branch in flight, the stage file of the running daemon
        reg.instances['old'] = {'id': 'old', 'workload': 'scripts', 'state': 'stopped', 'preclaimed': ids[0],
                                'merging': {'t': self.now - 300, 'branch': 'scripts/old', 'pid': 1}}
        reg.save()
        with open(mergequeue.train_path(self.fdir), 'w', encoding='utf-8') as fh:
            json.dump({'pid': 4242, 't': self.now - 300, 'insts': ['old'], 'branches': ['scripts/old'],
                       'stage': 'suite', 'stage_t': self.now - 200}, fh)
        log = os.path.join(self.fdir, '_runtime', 'actions.jsonl')
        with open(log, 'a', encoding='utf-8') as fh:       # two earlier trains: 10m and 20m -> median 15m
            for t0, t1 in ((self.now - 9000, self.now - 8400), (self.now - 7000, self.now - 5800)):
                fh.write(json.dumps({'action': 'merge_start', 'branch': f'b{t0}', 't': t0}) + '\n')
                fh.write(json.dumps({'action': 'merged', 'branch': f'b{t0}', 't': t1}) + '\n')
        with mock.patch('brickyard.ui.views_now.daemon_running', return_value=True), \
                mock.patch('brickyard.daemon.progress.read', return_value={'pid': 4242, 'step': 'idle', 'since': 1}):
            o = views.overview(self.snap(RT(calls)), RT(calls))
        self.assertEqual(o['power'], 'paused')
        self.assertEqual([i['step'] for i in o['instances']], ['deliver'] * 3)
        self.assertEqual([i['card']['id'] for i in o['instances']], ids)
        self.assertEqual(o['instances'][0]['since'], self.now - 600)
        tr = o['train']
        self.assertTrue(tr['running'])
        self.assertEqual((tr['stage'], tr['stage_label']), ('suite', 'full test suite'))
        self.assertEqual([b['branch'] for b in tr['branches']], ['scripts/old'])
        self.assertEqual(tr['branches'][0]['card']['id'], ids[0])
        self.assertEqual(tr['typical_s'], 900)
        self.assertEqual(tr['eta_at'], self.now - 300 + 900)
        self.assertFalse(o['shutdown']['safe'])
        self.assertIn('3 instance(s) still running', o['shutdown']['text'])
        self.assertIn('merge train', o['shutdown']['text'])

        # all of them stopped, the train ended: safe
        reg = Registry(self.fdir)
        for r in reg.instances.values():
            r['state'] = 'stopped'
            r.pop('merging', None)
        reg.save()
        os.remove(mergequeue.train_path(self.fdir))
        o = views.overview(self.snap())
        self.assertEqual(o['instances'], [])
        self.assertFalse(o['train']['running'])
        self.assertTrue(o['shutdown']['safe'])
        self.assertIn('Safe to shut down', o['shutdown']['text'])

    def test_stage_file_of_a_dead_daemon_is_ignored(self):
        reg = Registry(self.fdir)
        reg.data['last_tick'] = self.now
        reg.save()
        with open(mergequeue.train_path(self.fdir), 'w', encoding='utf-8') as fh:
            json.dump({'pid': 1, 't': self.now - 30, 'branches': ['x'], 'stage': 'rebase', 'stage_t': self.now}, fh)
        o = views.overview(self.snap())
        self.assertFalse(o['train']['running'])
        self.assertFalse(o['shutdown']['safe'])          # running family: pause first
        self.assertIn('Pause first', o['shutdown']['text'])

    def test_waiting_cards(self):
        it = self.b.post('request', 'scripts', 'user', 'parked', 'body')
        self.b.claim(it['id'], 'scripts', 'i1')
        self.b.wait(it['id'], 'i1', ['user'], note='asked')
        rows = views.overview(self.snap())['waits']['rows']
        self.assertEqual([(r['card']['id'], r['kind']) for r in rows], [(it['id'], 'user')])


class StageFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, '_runtime'))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_runner_writes_stage_and_removes_it(self):
        seen, go = {}, threading.Event()

        def fn(infos):
            mergequeue.stage('suite')
            seen['mid'] = mergequeue.read_train(self.tmp)
            go.wait()                     # R11189: no deadline
            return [{'status': 'merged'} for _ in infos]

        r = mergequeue.Runner()
        r.start(self.tmp, ['i1'], [{'branch': 'w/i1'}], fn)
        while 'mid' not in seen:          # R11189: wait until staged, no give-up
            time.sleep(0.02)
        go.set()
        r.jobs[self.tmp]['thread'].join()
        mid = seen['mid']
        self.assertEqual((mid['stage'], mid['branches'], mid['insts']), ('suite', ['w/i1'], ['i1']))
        self.assertEqual([s[0] for s in mid['stages']], ['start', 'suite'])
        self.assertIsNone(mergequeue.read_train(self.tmp))
        mergequeue.stage('ff')        # outside a train: nothing
        self.assertIsNone(mergequeue.read_train(self.tmp))


class FakeProto:
    def parse(self, line):
        try:
            return [json.loads(line)]
        except ValueError:
            return []

    def tool_events(self, ev):
        return [ev]


class LastToolTest(unittest.TestCase):
    def test_newest_pending_call(self):
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, 'turn-1.jsonl')
            evs = [{'kind': 'tool', 'id': 'a', 'tool': 'Bash', 'text': 'python -m pytest tests/x.py'},
                   {'kind': 'tool', 'id': 'b', 'tool': 'Bash', 'text': f'{AB} done R1'},
                   {'kind': 'tool_result', 'id': 'a', 'text': 'ok'}]
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write('\n'.join(json.dumps(e) for e in evs) + '\n')
            rt = mock.Mock(spec=['output_path', 'protocol', 'LAST_TOOL_TAIL'])
            rt.output_path.return_value = path
            rt.protocol = FakeProto()
            rt.LAST_TOOL_TAIL = ResidentRuntime.LAST_TOOL_TAIL
            got = ResidentRuntime.last_tool(rt, {'instance': 'x'})
            self.assertEqual((got['tool'], got['pending']), ('Bash', True))
            self.assertIn('done R1', got['text'])
            with open(path, 'a', encoding='utf-8') as fh:
                fh.write(json.dumps({'kind': 'tool_result', 'id': 'b', 'text': 'ok'}) + '\n')
            got = ResidentRuntime.last_tool(rt, {'instance': 'x'})
            self.assertFalse(got['pending'])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


APP = os.path.join(os.path.dirname(HERE), 'src', 'brickyard', 'ui', 'static', 'app.js')
INST_STEP = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const cut = (x, y) => src.slice(src.indexOf(x), src.indexOf(y));
global.S = { now: 1000 }; global.dur = s => s + 's';
eval(cut('function esc(', 'function age(') + cut('function badge(', 'function toast(') +
  cut('const NOW_STEP_CLS', 'function nowCard(') + cut('function instStep(', 'function instBlock(') +
  `;process.stdout.write(JSON.stringify(JSON.parse(fs.readFileSync(0, 'utf8')).map(instStep)));`);
"""


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class InstStepTest(unittest.TestCase):
    """R11164: each session row in the sessions column carries its overview step and how long it has been on it."""

    def run_js(self, rows):
        import subprocess
        r = subprocess.run(['node', '-e', INST_STEP, APP], input=json.dumps(rows), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, text=True, encoding='utf-8')
        if r.returncode:
            raise AssertionError(r.stderr)
        return json.loads(r.stdout)

    def test_step_badge_clock_and_detail(self):
        tests, park, none = self.run_js([
            {'id': 'a', 'step': 'tests', 'label': 'running tests', 'since': 900, 'detail': 'python -m pytest <x>'},
            {'id': 'b', 'step': 'restart', 'label': 'waiting for a restart', 'since': 400, 'detail': None},
            None])
        self.assertIn('b-running">running tests<', tests['head'])
        self.assertIn('data-tk="for" data-t="900"', tests['head'])
        self.assertIn('python -m pytest &lt;x&gt;', tests['detail'])
        self.assertIn('b-waiting">waiting for a restart<', park['head'])
        self.assertEqual(park['detail'], '')
        self.assertEqual(none, {'head': '', 'detail': ''})

    def test_sessions_redraw_on_a_step_change(self):
        with open(APP, encoding='utf-8') as fh:
            src = fh.read()
        # the whole overview (instances and R11161's train) is in the sessions column's redraw signature
        self.assertIn('[st.sessions, st.gateway, st.mcp, st.overview || null]', src)


if __name__ == '__main__':
    unittest.main()
