"""tools/replay_bench/select_tasks.py (R19920) on a small repository and board made here: the reference branch, the
hidden tests (fails before, passes after), what a worker is told of them, and the text a task gets."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'replay_bench'))

import select_tasks as st  # noqa: E402


class SelectTasks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name.replace('\\', '/')
        self.repo = f'{self.tmp}/repo'
        os.makedirs(self.repo)
        self.git('init', '-q', '-b', 'master')
        self.base = self.commit('start', {'pkg.py': 'def one():\n    return 1\n', 'tests/test_pkg.py': self.file_of_tests('')})
        self.git('update-ref', 'refs/dev/master', self.base)
        self.two = self.commit('R2: two', {
            'pkg.py': 'def one():\n    return 1\n\n\ndef two(times=1):\n    return "two of them" * times\n',
            'tests/test_pkg.py': self.file_of_tests('\n\ndef wo(n):\n    return pkg.two(times=n)\n\n\ndef test_two():\n    assert wo(1) == "two of them"\n')})
        self.three = self.commit('R3: other two', {
            'pkg.py': 'def one():\n    return 1\n\n\ndef two(times=2):\n    return "2" * times\n'})
        for p in (mock.patch.object(st, 'CUTOVER', self.base),
                  mock.patch.object(st, 'python_of', lambda scratch: sys.executable.replace('\\', '/'))):
            p.start()
            self.addCleanup(p.stop)
        self.ref = st.Ref(f'{self.tmp}/rb', self.repo)

    @staticmethod
    def file_of_tests(more):
        return ('import os\nimport sys\nsys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))\n'
                'import pkg\n\n\ndef test_one():\n    assert pkg.one() == 1\n' + more)

    def git(self, *a):
        return subprocess.run(['git', '-C', self.repo, '-c', 'core.autocrlf=false', *a], check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, msg, files):
        for f, text in files.items():
            os.makedirs(os.path.dirname(f'{self.repo}/{f}'), exist_ok=True)
            with open(f'{self.repo}/{f}', 'w', encoding='utf-8', newline='\n') as fh:
                fh.write(text)
        self.git('add', '-A')
        self.git('commit', '-q', '-m', msg)
        return self.git('rev-parse', 'HEAD')

    def test_pick_judge_and_interface(self):
        self.assertEqual(dict(self.ref.commits), {'R2': [self.two], 'R3': [self.three]})
        self.assertIsNone(self.ref.pick(self.base, [self.three], 'R3'), 'R3 changes lines R2 wrote: a conflict')
        new = self.ref.pick(self.base, [self.two], 'R2')
        v = st.judge(self.ref, self.base, new)
        self.assertEqual((v['reason'], v['fail_to_pass'], v['pass_to_pass']),
                         (None, ['tests/test_pkg.py::test_two'], ['tests/test_pkg.py::test_one']))
        start = st.tree_text(self.ref, self.base, tests=True)
        lines, why = st.interface(self.ref, self.base, new, v, 'add two()', start)
        self.assertIsNone(why)
        self.assertEqual(lines, ['name `times` - pkg.py: parameter `times` of def two(times=1)',
                                 'text in the code: "two of them"'])
        self.assertEqual(os.listdir(f'{self.tmp}/rb/wt'), [], 'every checkout is removed')

    def test_a_run_that_was_cut_off_is_no_result(self):
        new = self.ref.pick(self.base, [self.two], 'R2')
        with mock.patch.object(st, 'TIMEOUT', 0), mock.patch.object(st.run_tests, '__defaults__', (2, 0)):
            self.assertEqual(st.judge(self.ref, self.base, new)['reason'], 'timeout')
        self.assertFalse(os.path.exists(f'{self.tmp}/rb/cache') and os.listdir(f'{self.tmp}/rb/cache'), 'not kept')

    def test_skeleton_sees_code_not_wording(self):
        a = 'def f():\n    """Old."""\n    return "a b"  # x\n'
        self.assertEqual(st.skeleton('a.py', a), st.skeleton('a.py', a.replace('Old', 'New').replace('a b', 'c')))
        self.assertNotEqual(st.skeleton('a.py', a), st.skeleton('a.py', a.replace('return', 'yield')))
        self.assertEqual(st.skeleton('a.js', "f('a') // x"), st.skeleton('a.js', "f('b')"))

    def test_text_holds_what_a_new_worker_cannot_see(self):
        fam = f'{self.tmp}/fam'
        os.makedirs(f'{fam}/_board')
        quote = '\n\nQuoting {} (x): its ask and result, and the rounds before it, are under "Thread so far" in the ' \
                'brief / `ab show`.'
        long = 'a request that says everything it needs, in more than sixty characters of its own words'
        ev = [{'op': 'post', 'id': 'R1', 'title': 'first ask', 'body': ''},
              {'op': 'done', 'id': 'R1', 'fields': {'conclusion': 'first result', 'explain': 'why'}},
              {'op': 'post', 'id': 'R3', 'title': 'short', 'body': 'short' + quote.format('R1'), 'refs': ['R1']},
              {'op': 'done', 'id': 'R1', 'fields': {'conclusion': 'changed later'}},
              {'op': 'post', 'id': 'R5', 'title': long, 'body': long + quote.format('R3'), 'refs': ['R3']}]
        with open(f'{fam}/_board/board.jsonl', 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(dict(e, seq=n)) + '\n' for n, e in enumerate(ev, 1))
        b = st.Board(fam)
        self.assertEqual(b.root('R5'), 'R1')
        text, embedded = st.task_text(b, 'R3')
        self.assertIn('first result', text)
        self.assertNotIn('changed later', text)
        self.assertNotIn('Thread so far', text)
        self.assertEqual(embedded, [], 'R1 is not a step of the chain')
        self.assertEqual(st.task_text(b, 'R3', ['R1'])[1], ['R1'], 'too short to be understood without it')
        self.assertEqual(st.task_text(b, 'R5', ['R3']), (long, []), 'a step of the chain: left to memory')


if __name__ == '__main__':
    unittest.main()
