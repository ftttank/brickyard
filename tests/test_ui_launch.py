"""R1814: one-click launch (start what is down, open the window) and the Windows shortcut that runs it."""
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from brickyard.ui import __main__ as uimain
from brickyard.ui import launch as L


class Launch(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_starts_then_opens_window(self):
        seen = {}

        def ensure(fdir, first_argv=None, console_argv=None, with_console=True):
            seen.update(fdir=fdir, first=first_argv, cargv=console_argv, wc=with_console)
            return [{'proc': 'daemon', 'ok': True, 'message': 'daemon started'},
                    {'proc': 'console', 'ok': True, 'message': 'console started'}]
        recs = iter([None, {'pid': 5, 'url': 'http://127.0.0.1:9/'}])
        opened = []
        code, lines = L.launch(self.d, port=9, ensure=ensure, open_window=lambda u: opened.append(u) or 'app window',
                               find_record=lambda f: next(recs), is_running=lambda r: True, sleep=lambda s: None)
        self.assertEqual((code, opened), (0, ['http://127.0.0.1:9/']))
        self.assertTrue(seen['wc'])
        self.assertEqual(seen['first'][-1], 'run')
        self.assertEqual(seen['cargv'][2:5], ['brickyard.ui', '--port', '9'])
        self.assertIn('opened http://127.0.0.1:9/ in app window', lines[-1])

    def test_already_running_only_opens(self):
        ens = lambda fdir, **kw: [{'proc': 'daemon', 'ok': True, 'message': 'daemon pid 1 ok'},
                                  {'proc': 'console', 'ok': True, 'message': 'console pid 2 runs'}]
        opened = []
        code, _ = L.launch(self.d, ensure=ens, open_window=lambda u: opened.append(u) or 'w',
                           find_record=lambda f: {'pid': 2, 'url': 'http://u/'}, is_running=lambda r: True)
        self.assertEqual((code, opened), (0, ['http://u/']))

    def test_no_console_url_fails_without_window(self):
        ens = lambda fdir, **kw: [{'proc': 'console', 'ok': False, 'message': 'exited at once'}]
        code, lines = L.launch(self.d, ensure=ens, open_window=self.fail, find_record=lambda f: None,
                               is_running=lambda r: False, wait_s=0, sleep=lambda s: None)
        self.assertEqual(code, 1)
        self.assertIn('no running console', lines[-1])

    def test_main_launch_does_not_serve(self):
        with mock.patch('brickyard.ui.launch.launch', return_value=(0, ['ok'])) as la, \
                mock.patch('brickyard.ui.server.make_server') as ms:
            self.assertEqual(uimain.main(['--family-dir', self.d, '--launch']), 0)
        la.assert_called_once()
        ms.assert_not_called()

    def test_launch_flag_not_recorded(self):
        self.assertIn('--launch', uimain._OPEN_FLAGS)
        self.assertIn('--ensure', uimain._OPEN_FLAGS)

    def test_ensure_prints_url_opens_nothing(self):   # R12785: the desktop shell's call
        ens = lambda fdir, **kw: [{'proc': 'daemon', 'ok': True, 'message': 'daemon pid 1 ok'}]
        code, lines = L.launch(self.d, ensure=ens, open_window=self.fail, show=False,
                               find_record=lambda f: {'pid': 2, 'url': 'http://u/'}, is_running=lambda r: True)
        self.assertEqual((code, lines[-1]), (0, 'url: http://u/'))

    def test_main_ensure_does_not_serve(self):
        with mock.patch('brickyard.ui.launch.launch', return_value=(0, ['url: http://u/'])) as la, \
                mock.patch('brickyard.ui.server.make_server') as ms:
            self.assertEqual(uimain.main(['--family-dir', self.d, '--ensure']), 0)
        self.assertFalse(la.call_args.kwargs['show'])
        ms.assert_not_called()


class Tell(unittest.TestCase):
    def test_pythonw_failure_shows_box(self):
        boxes = []
        with mock.patch('sys.stdout', None), mock.patch.object(L.os, 'name', 'nt'):
            L.tell(['bad'], True, msgbox=lambda *a: boxes.append(a[1]))
            L.tell(['fine'], False, msgbox=lambda *a: boxes.append(a[1]))
        self.assertEqual(boxes, ['bad'])


class Shortcut(unittest.TestCase):
    def test_gui_python(self):
        exe = os.path.join('C:', os.sep, 'Py', 'python.exe')
        want = os.path.join('C:', os.sep, 'Py', 'pythonw.exe')
        self.assertEqual(L.gui_python(exe, isfile=lambda p: p == want), want)
        self.assertEqual(L.gui_python(exe, isfile=lambda p: False), exe)

    def test_script_quotes_and_folder(self):
        s = L.shortcut_script('desktop', "it's", 'C:\\P\\pythonw.exe', '-m x', 'C:\\src', 'C:\\P\\pythonw.exe,0', 'd')
        self.assertIn("GetFolderPath('Desktop')", s)
        self.assertIn("'it''s.lnk'", s)
        self.assertIn('WScript.Shell', s)
        self.assertIn("$s.Arguments = '-m x'", s)

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_make_shortcut_runs_powershell(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout='C:\\SM\\brickyard.lnk\n', stderr='')
        d = tempfile.mkdtemp()
        ok, msg = L.make_shortcut(d, 'startmenu', run=run)
        self.assertTrue(ok, msg)
        self.assertEqual(calls[0][0], 'powershell')
        self.assertIn("GetFolderPath('Programs')", calls[0][-1])
        self.assertIn('--launch', calls[0][-1])
        self.assertIn('brickyard.lnk', msg)

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_make_shortcut_reports_failure(self):
        run = lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout='', stderr='denied')
        ok, msg = L.make_shortcut(tempfile.mkdtemp(), run=run)
        self.assertEqual((ok, 'denied' in msg), (False, True))


if __name__ == '__main__':
    unittest.main()
