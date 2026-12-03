"""VS Code support (R1540, ported from PR #1): editor variables kept away from headless agents and from what
detach.spawn starts, and the CLI bundled with the Claude Code extension for VS Code."""
import os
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


if __name__ == '__main__':
    unittest.main()
