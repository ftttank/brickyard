"""VS Code support (R1540, ported from PR #1): editor variables kept away from headless agents and from what
detach.spawn starts, the CLI bundled with the Claude Code extension for VS Code, `python -m brickyard.ui --detach`,
and the console page inside a VS Code webview."""
import io
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ADAPTER = os.path.join(REPO, 'adapters', 'claude_code')
sys.path.insert(0, os.path.join(REPO, 'src'))
sys.path.insert(0, ADAPTER)

import runtime_claude as rc  # noqa: E402
from brickyard import detach  # noqa: E402
from brickyard.runtime import editor_env  # noqa: E402

HELPER = r'C:\Program Files\Microsoft VS Code\resources\app\extensions\git\dist'


class EditorEnvTests(unittest.TestCase):
    def test_editor_variables_do_not_reach_an_agent(self):
        env = {'PATH': 'p', 'AB_ACCOUNTS': 'off', 'VSCODE_GIT_IPC_HANDLE': r'\\.\pipe\vscode-git',
               'VSCODE_IPC_HOOK_CLI': 'x', 'ELECTRON_RUN_AS_NODE': '1', 'CLAUDE_CODE_SSE_PORT': '1234',
               'AB_ACCOUNT': 'someone', 'GIT_ASKPASS': HELPER + r'\askpass.sh',
               'TERM_PROGRAM': 'vscode', 'TERM_PROGRAM_VERSION': '1.147.0'}
        with mock.patch.dict(os.environ, env, clear=True):
            kept = rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({})
        for k in ('VSCODE_GIT_IPC_HANDLE', 'VSCODE_IPC_HOOK_CLI', 'ELECTRON_RUN_AS_NODE', 'CLAUDE_CODE_SSE_PORT',
                  'AB_ACCOUNT', 'GIT_ASKPASS', 'TERM_PROGRAM', 'TERM_PROGRAM_VERSION'):
            self.assertNotIn(k, kept)
        self.assertEqual(kept['PATH'], 'p')

    def test_users_own_askpass_and_terminal_stay(self):
        env = {'PATH': 'p', 'AB_ACCOUNTS': 'off', 'GIT_ASKPASS': r'C:\tools\my-askpass.exe', 'TERM_PROGRAM': 'WezTerm'}
        with mock.patch.dict(os.environ, env, clear=True):
            kept = rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({})
        self.assertEqual(kept['GIT_ASKPASS'], r'C:\tools\my-askpass.exe')
        self.assertEqual(kept['TERM_PROGRAM'], 'WezTerm')

    def test_core_editor_env(self):
        env = {'PATH': 'p', 'VSCODE_GIT_EDITOR_NODE': 'node', 'ELECTRON_RUN_AS_NODE': '1',
               'ENABLE_IDE_INTEGRATION': '1', 'TERM_PROGRAM': 'vscode', 'TERM_PROGRAM_VERSION': '1.147.0',
               'GIT_ASKPASS': HELPER + r'\askpass.sh', 'GIT_EDITOR': f'"{HELPER}\\git-editor.sh"',
               'MY_SESSION': 'x', 'MY_SESSION_PORT': '1', 'KEEP': 'k'}
        out = editor_env(env, drop=('MY_SESSION',), drop_prefixes=('MY_SESSION_',))
        self.assertEqual(out, {'PATH': 'p', 'GIT_EDITOR': 'true', 'KEEP': 'k'})
        self.assertIn('GIT_ASKPASS', env)   # a copy: the input is untouched
        mine = {'GIT_ASKPASS': '/usr/bin/ksshaskpass', 'GIT_EDITOR': 'nano', 'TERM_PROGRAM': 'iTerm.app'}
        self.assertEqual(editor_env(mine), mine)

    def test_instance_env_wins_over_the_filtered_one(self):
        env = {'PATH': 'p', 'AB_ACCOUNTS': 'off', 'CLAUDECODE': '1', 'CLAUDE_CODE_ENTRYPOINT': 'claude-vscode',
               'CLAUDE_CODE_GIT_BASH_PATH': r'C:\Git\usr\bin\bash.exe', 'GIT_EDITOR': f'"{HELPER}\\git-editor.sh"'}
        with mock.patch.dict(os.environ, env, clear=True):
            kept = rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({})
            own = rc.ClaudeRuntime(dry_run=True, git_bash=False).child_env({'GIT_EDITOR': 'vim'})
        self.assertEqual(kept['GIT_EDITOR'], 'true')
        self.assertEqual(own['GIT_EDITOR'], 'vim')
        self.assertNotIn('CLAUDECODE', kept)
        self.assertNotIn('CLAUDE_CODE_ENTRYPOINT', kept)
        self.assertEqual(kept['CLAUDE_CODE_GIT_BASH_PATH'], r'C:\Git\usr\bin\bash.exe')

    def test_detached_process_gets_no_editor_variables(self):
        """The daemon / console started by detach.spawn from a VS Code terminal: its own git must not use the
        editor's helpers either."""
        env = {'PATH': 'p', 'AB_INSTANCE': 'sess', 'VSCODE_GIT_IPC_HANDLE': 'x', 'GIT_ASKPASS': HELPER + r'\a.sh',
               'TERM_PROGRAM': 'vscode', 'KEEP': 'k'}
        self.assertEqual(detach.child_env(env, log='L'), {'PATH': 'p', 'KEEP': 'k', detach.LOG_ENV: 'L'})


class FindExeTests(unittest.TestCase):
    def _ext(self, home, ver, rel, mtime, root='.vscode'):
        d = os.path.join(home, root, 'extensions', f'anthropic.claude-code-{ver}-win32-x64')
        p = os.path.join(d, 'resources', *rel)
        os.makedirs(os.path.dirname(p))
        open(p, 'w').close()
        os.utime(p, (mtime, mtime))
        return p

    def test_newest_extension_in_either_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(os.path.realpath(tmp), 'resources', 'me')   # `\resources` in the home path too
            t = time.time()
            self._ext(home, '2.1.99', ('native-binary', 'claude.exe'), t)   # newest mtime, older version
            new = self._ext(home, '2.1.330', ('native-binaries', 'win32-x64', 'claude.exe'), t - 100)
            self._ext(home, '2.0.1000', ('native-binary', 'claude.exe'), t - 50, root='.vscode-insiders')
            self.assertEqual(rc.vscode_extension_exe(home, plat='win32', arch='x64'), new)
            newer = self._ext(home, '2.2.0', ('native-binaries', 'win32-x64', 'claude.exe'), t - 200,
                              root='.vscode-server')
            self.assertEqual(rc.vscode_extension_exe(home, plat='win32', arch='x64'), newer)
            with mock.patch.dict(os.environ, {'LOCALAPPDATA': os.path.join(home, 'none'), 'USERPROFILE': home,
                                              'HOME': home}), \
                    mock.patch('shutil.which', return_value=None):
                os.environ.pop('AB_CLAUDE_EXE', None)
                self.assertEqual(rc.find_exe(), rc.vscode_extension_exe(home))

    def test_lookup_order_inside_one_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.realpath(tmp)
            res = os.path.join(d, 'resources')
            for rel in (('native-binary', 'claude.exe'), ('native-binaries', 'win32-x64', 'claude.exe'),
                        ('native-binaries', 'linux-arm64', 'claude'),
                        ('native-binaries', 'linux-arm64-musl', 'claude')):
                os.makedirs(os.path.join(res, *rel[:-1]), exist_ok=True)
                open(os.path.join(res, *rel), 'w').close()
            nb = os.path.join(res, 'native-binaries')
            self.assertEqual(rc.extension_binary(d, 'win32', 'x64'), os.path.join(nb, 'win32-x64', 'claude.exe'))
            self.assertEqual(rc.extension_binary(d, 'win32', 'arm64'), os.path.join(nb, 'win32-x64', 'claude.exe'))
            self.assertEqual(rc.extension_binary(d, 'linux', 'arm64', musl=False),
                             os.path.join(nb, 'linux-arm64', 'claude'))
            self.assertEqual(rc.extension_binary(d, 'linux', 'arm64', musl=True),
                             os.path.join(nb, 'linux-arm64-musl', 'claude'))
            os.remove(os.path.join(nb, 'win32-x64', 'claude.exe'))
            self.assertEqual(rc.extension_binary(d, 'win32', 'x64'), os.path.join(res, 'native-binary', 'claude.exe'))
            self.assertIsNone(rc.extension_binary(d, 'darwin', 'arm64'))


class DetachConsoleTests(unittest.TestCase):
    def test_detach_starts_the_same_console_without_the_flag(self):
        from brickyard.ui.__main__ import detach_console
        calls = []

        def spawn(argv, log, cwd=None, env=None):
            calls.append((argv, log, cwd, env))
            return 4242, 'test'
        with tempfile.TemporaryDirectory() as tmp:
            fdir = os.path.join(tmp, 'fam')
            pid, how, log = detach_console(fdir, ['--port', '0', '--detach', '--open', '--family-dir', fdir],
                                           spawn=spawn)
        self.assertEqual((pid, how), (4242, 'test'))
        argv, log2, cwd, env = calls[0]
        self.assertEqual(argv[1:], ['-m', 'brickyard.ui', '--port', '0', '--family-dir', fdir])
        self.assertEqual(log, log2)
        self.assertTrue(log.endswith(os.path.join('_runtime', 'console.log')), log)
        self.assertIn(os.path.join(REPO, 'src'), env['PYTHONPATH'].split(os.pathsep))
        self.assertEqual(env['AB_UI_DETACHED'], '1')

    def test_abbreviated_flags_do_not_reach_the_child(self):
        from brickyard.ui.__main__ import _parser, detach_console
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            argv = ['--det', '--port', '0', '--o', '--no-attach']
            self.assertTrue(_parser().parse_args(argv).detach)   # argparse takes the abbreviation
            detach_console(tmp, argv, spawn=lambda a, log, cwd=None, env=None: calls.append(a) or (1, 'test'))
        child = calls[0][3:]
        self.assertEqual(child, ['--port', '0', '--no-attach', '--family-dir', tmp])
        a = _parser().parse_args(child)
        self.assertFalse(a.detach or a.open)

    def test_a_detached_console_does_not_detach_again(self):
        from brickyard.ui import __main__ as ui

        class Served(Exception):
            pass
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {'AB_UI_DETACHED': '1'}), \
                mock.patch.object(ui, 'detach_console') as dc, \
                mock.patch('brickyard.launcher.supervise', side_effect=Served) as sv, \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(Served):   # went on to run as the console's launcher (R10306-4)
                ui.main(['--family-dir', tmp, '--det', '--no-attach'])
            self.assertNotIn('AB_UI_DETACHED', os.environ)   # not passed on to what the console starts
            command = sv.call_args[0][0]
            self.assertNotIn('--det', command(1)[0])   # a restarted console drops --detach too
        dc.assert_not_called()
        sv.assert_called_once()

    def _detach_open(self, rec, wait=5.0):
        from brickyard.daemon.console import save_record
        from brickyard.ui import __main__ as ui
        with tempfile.TemporaryDirectory() as tmp:
            def fake(fdir, argv):
                if rec:
                    save_record(fdir, dict(rec, started_t=rec.get('started_t', time.time())))
                return 4242, 'test', os.path.join(fdir, '_runtime', 'console.log')
            with mock.patch.object(ui, 'detach_console', side_effect=fake), \
                    mock.patch.object(ui, 'OPEN_WAIT_S', wait), \
                    mock.patch.object(ui.webbrowser, 'open') as wb, \
                    mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                os.environ.pop('AB_UI_DETACHED', None)
                self.assertEqual(ui.main(['--family-dir', tmp, '--detach', '--open']), 0)
        return [c.args[0] for c in wb.call_args_list], err.getvalue()

    def test_detach_open_opens_the_page_once_the_console_listens(self):
        opened, err = self._detach_open({'pid': 4242, 'url': 'http://127.0.0.1:5555/', 'started_t': 1.0})
        self.assertEqual(opened, ['http://127.0.0.1:5555/'])
        # a venv's launcher pid differs from the interpreter's: a record written after the start counts too
        opened, err = self._detach_open({'pid': 777, 'url': 'http://127.0.0.1:5556/'})
        self.assertEqual(opened, ['http://127.0.0.1:5556/'])

    def test_detach_open_says_so_when_no_console_answers(self):
        opened, err = self._detach_open({'pid': 777, 'url': 'http://127.0.0.1:9/', 'started_t': 1.0}, wait=0.3)
        self.assertEqual(opened, [])
        self.assertIn('no page was opened', err)


class EmbeddedConsoleTests(unittest.TestCase):
    """The console in a VS Code webview (?embed=vscode): the webview sandbox blocks confirm / prompt / alert and new
    windows, so the page draws its own dialogs and posts links and copies to the webview around it."""
    @classmethod
    def setUpClass(cls):
        static = os.path.join(REPO, 'src', 'brickyard', 'ui', 'static')
        with open(os.path.join(static, 'app.js'), encoding='utf-8') as fh:
            cls.js = fh.read()
        with open(os.path.join(static, 'index.html'), encoding='utf-8') as fh:
            cls.html = fh.read()

    def test_no_browser_dialog_outside_the_wrappers(self):
        bare = [line for line in self.js.splitlines() if re.search(r'\b(confirm|prompt|alert)\(', line)
                and not line.lstrip().startswith('//') and not re.match(r'function (ask|askText|tell)\(', line)]
        self.assertEqual(bare, [])
        self.assertRegex(self.html, r'<dialog id="ask-dlg"[\s\S]*id="ask-input"[\s\S]*id="ask-ok"')
        # OK / Cancel settle the dialog themselves; a late close event must not cancel the next one
        self.assertIn("$('#ask-ok').addEventListener('click', () => closeAsk(true));", self.js)
        self.assertIn("addEventListener('close', () => { if (!$('#ask-dlg').open) closeAsk(false); });", self.js)

    def test_only_a_vscode_webview_parent_gets_messages(self):
        self.assertIn(r"/^vscode-webview:\/\//.test(a[0])", self.js)
        self.assertIn("const EMBED = PARENT && new URLSearchParams(location.search).get('embed')", self.js)
        self.assertIn('function toFrame(msg) { if (PARENT) window.parent.postMessage(msg, PARENT); }', self.js)
        self.assertNotRegex(self.js, r"postMessage\([^)]*'\*'\)")
        self.assertIn("toFrame({ type: 'brickyard.open', url: a.href })", self.js)
        self.assertIn("toFrame({ type: 'brickyard.copy', text: path })", self.js)


if __name__ == '__main__':
    unittest.main()
