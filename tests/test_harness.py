"""The test harness itself (R315): subprocess must work inside a test whatever stdin pytest was started with."""
import os
import subprocess
import sys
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
