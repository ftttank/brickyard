"""R1085: the console in a window of its own (Edge/Chrome app mode), and --open/--window on a running console."""
import os
import unittest
from unittest import mock

from brickyard.ui import __main__ as uimain
from brickyard.ui import window


class FindBrowser(unittest.TestCase):
    def test_path_first(self):
        self.assertEqual(window.find_app_browser(env={}, which=lambda n: '/x/' + n if n == 'chrome' else None,
                                                 isfile=lambda p: False), '/x/chrome')

    def test_windows_install_dir(self):
        root = os.path.join('C:', os.sep, 'PF86')
        want = os.path.join(root, r'Microsoft\Edge\Application\msedge.exe')
        got = window.find_app_browser(env={'ProgramFiles(x86)': root}, which=lambda n: None,
                                      isfile=lambda p: p == want)
        self.assertEqual(got, want)

    def test_none(self):
        self.assertIsNone(window.find_app_browser(env={}, which=lambda n: None, isfile=lambda p: False))


class OpenWindow(unittest.TestCase):
    def test_app_mode(self):
        calls = []
        how = window.open_window('http://127.0.0.1:1/', find=lambda: '/b/msedge',
                                 popen=lambda argv, **kw: calls.append(argv), fallback=self.fail)
        self.assertEqual(calls, [['/b/msedge', '--app=http://127.0.0.1:1/', '--new-window']])
        self.assertIn('msedge', how)

    def test_fallback_without_browser(self):
        seen = []
        how = window.open_window('http://u/', find=lambda: None, popen=self.fail, fallback=seen.append)
        self.assertEqual((seen, how), (['http://u/'], 'default browser'))

    def test_fallback_when_start_fails(self):
        def boom(argv, **kw):
            raise OSError('gone')
        seen = []
        window.open_window('http://u/', find=lambda: '/b/chrome', popen=boom, fallback=seen.append)
        self.assertEqual(seen, ['http://u/'])


class RunningConsole(unittest.TestCase):
    def test_window_on_running_console_only_opens_it(self):
        import tempfile
        d = tempfile.mkdtemp()
        rec = {'pid': 1, 'url': 'http://127.0.0.1:8765/'}
        with mock.patch('brickyard.daemon.console.find_record', return_value=rec), \
                mock.patch('brickyard.daemon.console.is_running', return_value=True), \
                mock.patch('brickyard.ui.window.open_window', return_value='app window (msedge.exe)') as ow, \
                mock.patch('brickyard.ui.server.make_server') as ms:
            self.assertEqual(uimain.main(['--family-dir', d, '--window']), 0)
        ow.assert_called_once_with('http://127.0.0.1:8765/')
        ms.assert_not_called()

    def test_open_flags_not_recorded(self):
        self.assertEqual([x for x in ['--port', '1', '--window', '--open'] if x not in uimain._OPEN_FLAGS],
                         ['--port', '1'])


if __name__ == '__main__':
    unittest.main()
