"""The test harness itself (R315): subprocess must work inside a test whatever stdin pytest was started with."""
import os
import subprocess
import sys
import tempfile
import unittest


class StdinHandleTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows std handles')
    def test_std_input_handle_is_fd0(self):
        import _winapi
        import msvcrt
        self.assertEqual(_winapi.GetStdHandle(_winapi.STD_INPUT_HANDLE), msvcrt.get_osfhandle(0))

    def test_subprocess_without_stdin_argument(self):
        r = subprocess.run([sys.executable, '-c', 'print(1)'], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), '1')

    def test_xdist_starts_when_stdout_and_stderr_are_one_handle(self):
        """R9590: `pytest -n 2 ... 2>&1` (one OS handle for both) failed to bring up the xdist nodes on Windows."""
        import importlib.util
        if importlib.util.find_spec('xdist') is None:
            self.skipTest('pytest-xdist not installed')
        import brickyard
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # R10926: the child imports the brickyard this run tests (conftest drops PYTHONPATH, so without this the
        # child got the venv's installed checkout, whose code can lack what this checkout's conftest patches; an env
        # var, not `-o pythonpath=`, as the xdist workers inherit the env and the interpreter reads it before conftest)
        src = os.path.dirname(os.path.dirname(os.path.abspath(brickyard.__file__)))
        r = subprocess.run([sys.executable, '-m', 'pytest', '-n', '2', '-q', '-p', 'no:cacheprovider',
                            'tests/test_harness.py::StdinHandleTests::test_subprocess_without_stdin_argument'],
                           cwd=root, env={**os.environ, 'PYTHONPATH': src}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, encoding='utf-8', errors='replace')   # R11189: no deadline
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertIn('1 passed', r.stdout)


class CodeUnderTest(unittest.TestCase):
    """R19479: a run tests the checkout its tests are in, not the brickyard PYTHONPATH names."""
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def test_brickyard_is_this_checkouts(self):
        import brickyard
        self.assertEqual(os.path.normcase(os.path.realpath(os.path.dirname(brickyard.__file__))),
                         os.path.normcase(os.path.realpath(os.path.join(self.ROOT, 'src', 'brickyard'))))

    def test_also_when_pythonpath_names_another(self):
        with tempfile.TemporaryDirectory() as other:
            os.makedirs(os.path.join(other, 'brickyard'))
            with open(os.path.join(other, 'brickyard', '__init__.py'), 'w', encoding='utf-8'):
                pass
            r = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider',     # no -k, no -n
                                'tests/test_harness.py::CodeUnderTest::test_brickyard_is_this_checkouts'],
                               cwd=self.ROOT, env={**os.environ, 'PYTHONPATH': other}, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                               errors='replace')
        self.assertEqual(r.returncode, 0, r.stdout[-3000:])
        self.assertIn('1 passed', r.stdout)
