"""R3580 / R3905: the PreToolUse hook that refuses file writes of an instance whose item is not authorized to
modify what its family maintains (board `modify` False) inside the family's code repos and their worktrees (a Code
blocklist; knowledge / _scratch / board stay open). Zero tokens, temp dirs only.

Run: python -m pytest tests/test_modify_guard.py   (from the repo root)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import pytest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTER = os.path.join(os.path.dirname(HERE), 'adapters', 'claude_code')
sys.path.insert(0, ADAPTER)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

import modify_guard as g  # noqa: E402

from brickyard import modifyguard  # noqa: E402
from brickyard.board import Board  # noqa: E402
from polfile import write_policy  # noqa: E402

INST = 'inst-1'


class ModifyGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.fam = os.path.join(root, 'plans', 'fam')
        self.repo = os.path.join(root, 'proj')
        self.ref = os.path.join(root, 'ref')
        self.data = os.path.join(root, 'proj-data', 'cards')          # output in its own repo
        for d in (self.data, os.path.join(self.repo, 'radar', 'fetch'), self.ref, os.path.join(self.fam, 'knowledge'),
                  os.path.join(self.fam, '_scratch')):
            os.makedirs(d)
        write_policy(self.fam, {'worktrees': {'w': {'repo': self.repo.replace('\\', '/')}},
                                'code_repos': {'ref': self.ref.replace('\\', '/')}})
        self.b = Board(os.path.join(self.fam, '_board'))
        self.b.ensure()
        self.addCleanup(self.tmp.cleanup)

    def item(self, modify, inst=INST):
        i = self.b.post('request', 'w', 'user', 't', '', modify=modify)['id']
        self.b.claim(i, 'w', inst)
        return i

    def call(self, path, tool='Edit', inst=INST, cwd=None):
        key = 'notebook_path' if tool == 'NotebookEdit' else 'file_path'
        return g.decide({'tool_name': tool, 'tool_input': {key: path}, 'cwd': cwd}, self.b.root, inst, self.fam,
                        self.fam)

    def code(self):
        return os.path.join(self.repo, 'radar', 'fetch', 'run.py')

    def test_unauthorized_item_may_not_write_in_code_repos(self):
        i = self.item(False)
        for tool in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
            out = self.call(self.code(), tool)
            self.assertIsNotNone(out, tool)
            hso = out['hookSpecificOutput']
            self.assertEqual((hso['hookEventName'], hso['permissionDecision']), ('PreToolUse', 'deny'))
            for part in (i, 'not authorized', 'code repo', 'your result\'s `checklist`', 'Allow changes ticked'):
                self.assertIn(part, hso['permissionDecisionReason'])
        wt = os.path.join(self.tmp.name, 'proj-wt-abcd1234', 'x.py')        # an instance worktree of the Code repo
        for refused in (os.path.join(self.repo, 'README.md'), os.path.join(self.ref, 'a.py'), wt,
                        os.path.join(self.repo, 'radar', 'cards', '..', 'fetch', 'run.py')):
            self.assertIsNotNone(self.call(refused), refused)
        for ok in (os.path.join(self.data, 'a.md'), os.path.join(self.data, 'sub', 'new.md'),
                   os.path.join(self.tmp.name, 'proj-data', 'x.md'),         # same name prefix, another folder
                   os.path.join(self.tmp.name, 'projX', 'x.md'),
                   os.path.join(self.fam, 'task_plan.md'), os.path.join(self.fam, 'knowledge', 'k.md'),
                   os.path.join(self.fam, '_scratch', 't.txt'), os.path.join(self.b.root, 'attachments', 'x.png'),
                   os.path.join(self.tmp.name, 'elsewhere.txt')):
            self.assertIsNone(self.call(ok), ok)
        self.assertIsNotNone(self.call(os.path.join('radar', 'fetch', 'run.py'), cwd=self.repo))   # relative
        self.assertIsNone(self.call('a.md', cwd=self.data))
        if os.name == 'nt':
            self.assertIsNotNone(self.call(self.repo.upper() + '\\a.md'))
        self.assertIsNone(self.call(self.code(), tool='Read'))
        self.assertIsNone(self.call(self.code(), tool='Bash'))

    def test_open_folders_inside_a_code_repo_stay_writable(self):
        fam = os.path.join(self.repo, 'plans')
        os.makedirs(os.path.join(fam, 'knowledge'))
        self.item(False)
        out = g.decide({'tool_name': 'Edit', 'tool_input': {'file_path': os.path.join(fam, 'knowledge', 'k.md')}},
                       self.b.root, INST, self.fam, fam)
        self.assertIsNone(out)

    def test_skills_policy_and_other_families_are_closed_too(self):   # R3994 (R8245: wiki.md no longer)
        other = os.path.join(self.tmp.name, 'plans', 'other')
        other_repo = os.path.join(self.tmp.name, 'other-code')
        os.makedirs(os.path.join(other, '_board'))
        os.makedirs(os.path.join(self.tmp.name, 'plans', '_trash', '_board'))
        write_policy(other, {'worktrees': {'o': {'repo': other_repo}}})
        glob = os.path.join(self.tmp.name, 'global.json')
        with open(glob, 'w', encoding='utf-8') as fh:
            json.dump({'families': {'third': {'code_repos': {'t': os.path.join(self.tmp.name, 'third-code')}}}}, fh)
        self.item(False)
        closed = [os.path.join(self.fam, 'skills', 'x', 'RULE.md'), os.path.join(other, 'skills', 'x', 'RULE.md'),
                  os.path.join(other_repo, 'a.py'),
                  os.path.join(self.tmp.name, 'other-code-wt-abcd1234', 'a.py')]
        for p in closed:
            self.assertIsNotNone(self.call(p), p)
        for p in (os.path.join(other, 'knowledge', 'k.md'), os.path.join(self.fam, 'wiki.md'),
                  os.path.join(self.fam, 'skillsets', 'x.md'), os.path.join(self.tmp.name, 'third-code', 'a.py'),
                  os.path.join(self.fam, 'policy.json'), os.path.join(other, 'policy.json'),   # R4805: inert now
                  glob):
            self.assertIsNone(self.call(p), p)          # glob is not the policy file in use: no third family
        with mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': glob}):
            self.assertIsNotNone(self.call(glob))
            self.assertIsNotNone(self.call(os.path.join(self.tmp.name, 'third-code', 'a.py')))
            reason = self.call(glob)['hookSpecificOutput']['permissionDecisionReason']
            self.assertIn('skills, policy', reason)
            self.assertEqual(sorted(os.path.basename(d) for d in modifyguard.family_dirs(self.fam)),
                             ['fam', 'other', 'third'])

    def test_a_prompts_item_writes_prompts_and_tests_only(self):   # R16901 (R16888-4, R16888-7)
        other = os.path.join(self.tmp.name, 'plans', 'other')
        os.makedirs(os.path.join(other, '_board'))
        wt = os.path.join(self.tmp.name, 'proj-wt-abcd1234')
        rule = ('prompts', 'brickyard', 'actionrules', 'jit', 'ask', 'RULE.md')
        from brickyard.daemon.policy import global_policy_path
        cfg, glob = os.path.join(self.tmp.name, 'config.toml'), global_policy_path()
        i = self.b.post('request', 'w', 'reconcile', 'review', '', modify='prompts')['id']
        self.b.claim(i, 'w', INST)
        with mock.patch.dict(os.environ, {'AB_USER_CONFIG': cfg}):
            # a family's code that is not the engine has no prompts in it: its tests are code
            self.assertIsNotNone(self.call(os.path.join(wt, 'tests', 'test_x.py')))
            for root in (self.repo, wt):
                os.makedirs(os.path.join(root, *rule[:-1]))
                os.makedirs(os.path.join(root, 'src', 'brickyard'))
            for ok in (os.path.join(wt, *rule), os.path.join(wt, 'tests', 'test_x.py'),
                       os.path.join(wt, 'tests', 'data', 'b.txt'), os.path.join(self.fam, 'knowledge', 'k.md'),
                       os.path.join(self.fam, 'skills', 'jit', 'x', 'RULE.md'),
                       os.path.join(self.fam, '.brickyard', 'skills', 'jit', 'x', 'RULE.md'),
                       os.path.join(self.data, 'a.md')):
                self.assertIsNone(self.call(ok), ok)
            for bad in (os.path.join(wt, 'src', 'brickyard', 'board.py'), os.path.join(self.repo, 'README.md'),
                        os.path.join(wt, 'src', 'brickyard', 'actionrules', '__init__.py'),
                        os.path.join(other, 'skills', 'jit', 'x', 'RULE.md'), cfg, glob,
                        os.path.join(self.fam, '.brickyard', 'guardrails.json'),
                        os.path.join(self.fam, '.brickyard', 'approval.json')):
                out = self.call(bad)
                self.assertIsNotNone(out, bad)
                self.assertIn(i, out['hookSpecificOutput']['permissionDecisionReason'])
            # R17242: the program's words are in their text files; a program file stays closed, its words too
            self.assertIsNone(self.call(os.path.join(wt, 'prompts', 'brickyard', 'board.prompts.md')))
            py = os.path.join(wt, 'src', 'brickyard', 'board.py')
            with open(py, 'w', encoding='utf-8') as fh:
                fh.write('def f(i):\n    return i > 3 and "do not close this card before its children"\n')
            ti = {'file_path': py, 'old_string': 'do not close', 'new_string': 'never close'}
            out = g.decide({'tool_name': 'Edit', 'tool_input': ti}, self.b.root, INST, self.fam, self.fam)
            self.assertIn(i, out['hookSpecificOutput']['permissionDecisionReason'])
            self.b.grant(i, 'ui')
            self.assertIsNone(self.call(os.path.join(wt, 'src', 'brickyard', 'board.py')))

    def test_authorized_and_unstated_items_are_untouched(self):
        self.assertIsNone(self.call(self.code()))            # holds nothing
        self.item(True)
        self.item(None, inst='other')
        self.item(False, inst='other')                       # another instance's item does not bind this one
        self.assertIsNone(self.call(self.code()))
        self.assertIsNone(self.call(self.code(), inst='unstated-only'))
        self.assertIsNotNone(self.call(self.code(), inst='other'))
        self.assertIsNone(g.decide({'tool_name': 'Edit', 'tool_input': {'file_path': self.code()}}, None, None))

    def test_reference_is_read_only_for_every_instance(self):   # R4096 (user answer R4099=A)
        ref_file = os.path.join(self.ref, 'pkg', 'a.py')
        for inst, modify in (('auth', True), ('unstated', None), (INST, False), ('holds-nothing', 'none')):
            if modify != 'none':
                self.item(modify, inst=inst)
            for tool in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
                out = self.call(ref_file, tool, inst=inst)
                self.assertIsNotNone(out, (inst, tool))
                self.assertIn('Reference', out['hookSpecificOutput']['permissionDecisionReason'])
            self.assertIsNone(self.call(ref_file, tool='Read', inst=inst))
        self.assertIsNone(self.call(self.code(), inst='auth'))          # Code: authorized may still write
        self.assertIsNone(self.call(os.path.join(self.tmp.name, 'ref2', 'a.py'), inst='auth'))   # name prefix only
        self.assertEqual(modifyguard.reference_repos(self.fam), [self.ref.replace('\\', '/')])
        write_policy(self.fam, {'worktrees': {'w': {'repo': self.ref}}, 'code_repos': {'ref': self.ref}})   # Code too
        self.assertEqual(modifyguard.reference_repos(self.fam), [])
        self.assertIsNone(self.call(ref_file, inst='auth'))

    # ---- R17510: git commands
    def git(self, command, tool='Bash', inst=INST, cwd=None, worktrees=()):
        out = g.decide({'tool_name': tool, 'tool_input': {'command': command}, 'cwd': cwd or self.tmp.name},
                       self.b.root, inst, self.fam, self.fam, None, worktrees)
        return out and out['hookSpecificOutput']['permissionDecisionReason']

    def test_git_refuses_every_spelling_the_deny_rules_named(self):
        """The list the hook replaced: `<shell>(git <verb>*)` and `<shell>(git -C <repo> <verb>*)` for each code repo,
        the worktree and its repo (unauthorized), and for each Reference (everyone)."""
        i = self.item(False)
        self.item(True, inst='auth')
        wt, src = (os.path.join(self.tmp.name, x).replace(chr(92), '/') for x in ('my-tree', 'src-repo'))
        verbs = ('add', 'commit', 'checkout', 'restore', 'apply', 'stash', 'reset', 'switch', 'merge', 'rebase',
                 'cherry-pick', 'revert', 'am', 'rm', 'mv')
        repo, ref = self.repo.replace(chr(92), '/'), self.ref.replace(chr(92), '/')
        for tool in ('Bash', 'PowerShell'):
            for v in verbs:
                for tail in ('', ' x', ' -q -- a.py', '-more x'):        # `*` is any ending, `merge-base` too
                    for at in ('', f' -C {repo}', f' -C {wt}', f' -C {src}'):
                        cmd = f'git{at} {v}{tail}'
                        self.assertIn(i, self.git(cmd, tool, worktrees=(wt, src)) or '', cmd)
                        self.assertIsNone(self.git(cmd, tool, inst='auth'), cmd)       # with a worktree: R20551
                    for inst in (INST, 'auth', 'holds-nothing'):
                        self.assertIn('Reference', self.git(f'git -C {ref} {v}{tail}', tool, inst=inst) or '')

    def test_git_is_judged_by_the_repo_it_acts_on(self):
        i = self.item(False)
        repo, data, fam = (p.replace(chr(92), '/') for p in (self.repo, self.data, self.fam))
        for cmd in (f'cd {data} && git -C {repo} commit -m x', f'git -C "{repo}" commit', f"git -C '{repo}' add .",
                    f'git -c user.name=x -C {repo} commit', f'git -C {repo}/radar commit', 'git -C proj commit',
                    'git -C proj -C radar commit', f'git --git-dir={repo}/.git commit', f'X=1 timeout 30 git -C {repo} rm a',
                    f'echo "$(git -C {repo} stash)"', f'(git -C {repo} add a; ls)', f'git -C {repo} status | git -C {repo} apply',
                    f'git -C {data} commit -F - <<EOF\ndon\'t\nEOF\ngit -C {repo} commit', f'ls # don\'t\ngit -C {repo} add a',
                    f'git.exe -C {repo} \\\n commit', f'git -C {repo}-wt-abcd1234 commit', f'git -C {data} add a && git commit'):
            self.assertIn(i, self.git(cmd) or '', cmd)
        if os.name == 'nt':
            self.assertIsNotNone(self.git(f'git -C /{repo[0].lower()}{repo[2:]} commit'))
            self.assertIsNotNone(self.git(f'& "C:\\Program Files\\Git\\cmd\\git.exe" -C {self.repo} commit', 'PowerShell'))
        self.assertIsNotNone(self.git(f"git -C {repo} commit -m @'\nit's\n'@", 'PowerShell'))
        self.assertIsNotNone(self.git(f"$m = @'\nit's\n'@\nif ($m) {{ git -C {repo} commit -m $m }}", 'PowerShell'))
        for cmd in (f'git -C {repo} status', f'git -C {repo} log --grep commit', f'git -C {data} commit -m "git add"',
                    f'git -C {repo} fetch', f'git -C {fam} commit -- knowledge/k.md', 'grep -r "git commit" .',
                    f'echo git commit', f"cat > x <<'EOF'\ngit commit\nEOF", 'python -m pytest', '',
                    f'git -C {data} commit -m "$(cat <<\'EOF\'\nsay \\"x\\"; git add\nEOF\n)"'):
            self.assertIsNone(self.git(cmd), cmd)
        self.assertIn('Reference', self.git('git commit', inst='auth', cwd=self.ref))

    def test_git_into_a_closed_repo_is_refused_when_it_cannot_be_told(self):
        from brickyard import boardclient
        repo, data = self.repo.replace(chr(92), '/'), self.data.replace(chr(92), '/')
        with mock.patch.object(boardclient, 'guard', side_effect=boardclient.BoardError('no service')):
            self.assertIn('run it again', self.git(f'git -C {repo} commit'))
            self.assertIn('run it again', self.git('git commit'))
            for ok in (f'git -C {data} commit', f'git -C {repo} status', 'ls'):      # no need to ask the board
                self.assertIsNone(self.git(ok), ok)
            self.assertIsNone(self.call(self.code()))        # a file write still goes through
        with mock.patch('brickyard.daemon.policy.read_policy_raw', side_effect=ValueError('broken')):
            self.assertIn('run it again', self.git(f'git -C {data} commit'))
            self.assertIsNone(self.git('ls'))

    # ---- R20551: a worker with its own worktree changes code only there
    def outside(self, own=None):
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        with open(os.path.join(self.repo, '.gitignore'), 'w', encoding='utf-8') as fh:
            fh.write('local/\n')
        self.item(True)
        return own or os.path.join(self.tmp.name, 'proj-wt-aaaa1111'), self.repo

    def test_a_worker_with_a_worktree_writes_code_only_there(self):
        wts = self.outside()

        def call(path, worktrees=wts, cwd=None):
            out = g.decide({'tool_name': 'Edit', 'tool_input': {'file_path': path}, 'cwd': cwd}, self.b.root, INST,
                           self.fam, self.fam, None, worktrees)
            return out and out['hookSpecificOutput']['permissionDecisionReason']
        other = os.path.join(self.tmp.name, 'proj-wt-bbbb2222', 'a.py')
        self.assertIn('the main checkout', call(self.code()))
        self.assertIn('own worktree', call('a.py', cwd=self.repo))
        self.assertIn("another worker's worktree", call(other))
        for ok in (os.path.join(wts[0], 'a.py'), os.path.join(self.repo, 'local', 'cfg.json'),
                   os.path.join(self.fam, 'knowledge', 'k.md'), os.path.join(self.data, 'a.md'),
                   os.path.join(self.tmp.name, 'x.txt')):
            self.assertIsNone(call(ok), ok)
        for none in ((), (None, None)):         # it has no worktree of its own
            self.assertIsNone(call(self.code(), none))
        self.assertIn('Reference', call(os.path.join(self.ref, 'a.py')))
        inner = (os.path.join(self.repo, 'wt', 'mine'), self.repo)     # its worktree is inside the main checkout
        self.assertIsNone(call(os.path.join(inner[0], 'a.py'), inner))

    def test_a_worker_with_a_worktree_runs_git_changes_only_there(self):
        wts = self.outside()
        repo, data, fam, own = (p.replace(chr(92), '/') for p in (self.repo, self.data, self.fam, wts[0]))
        for cmd in (f'git -C {repo} commit -m x', f'git -C {repo} merge --ff-only w/x', f'cd {repo} && git add a',
                    f'cd {self.tmp.name.replace(chr(92), "/")}; cd proj; git commit -m "x"',
                    f'git -C {own[:-8]}bbbb2222 commit', f'git -C {own} add a && git -C {repo} checkout x'):
            self.assertIn('own worktree', self.git(cmd, worktrees=wts) or '', cmd)
            self.assertIsNone(self.git(cmd), cmd)       # no worktree of its own
        self.assertIn('own worktree', self.git('git commit', cwd=repo, worktrees=wts))
        self.assertIn('own worktree', self.git(f'Set-Location {repo}; git commit', 'PowerShell', worktrees=wts))
        for cmd in (f'git -C {own} commit -m x', f'git -C {repo} merge-base a b', f'git -C {repo} log',
                    f'git -C {fam} commit -- knowledge/k.md', f'git -C {data} commit', f'cd {own} && git commit',
                    f'cd {repo} && git -C {own} commit', f'(cd {repo}; ls); git add a', 'cd "$X" && git commit',
                    'git -C "$X" commit'):
            self.assertIsNone(self.git(cmd, worktrees=wts), cmd)
        write_policy(self.fam, {'worktrees': {'w': {'repo': repo}}, 'merge_queue': False})
        self.assertIsNone(self.git(f'git -C {repo} merge --ff-only w/x', worktrees=wts))   # it lands its own branch
        self.assertIsNotNone(self.git(f'git -C {repo} commit', worktrees=wts))

    def test_letting_go_of_the_item_does_not_lift_it_but_the_users_grant_does(self):
        i = self.item(False)
        self.b.release(i, INST)
        self.assertIsNotNone(self.call(self.code()))         # released
        self.b.claim(i, 'w', INST)
        self.b.wait(i, INST, ['user'], 'parked')
        self.assertIsNotNone(self.call(self.code()))         # parked
        self.b.grant(i, 'ui')
        self.assertEqual(modifyguard.unauthorized_items(self.b.root, INST), [])
        self.assertIsNone(self.call(self.code()))

    @pytest.mark.always
    def test_as_a_hook(self):
        self.item(False)
        args = [sys.executable, os.path.join(ADAPTER, 'modify_guard.py'), '--board', self.b.root, '--instance', INST,
                '--family-dir', self.fam, '--plan-dir', self.fam]

        def run(payload, argv=args, env=None):
            return subprocess.run(argv, capture_output=True, input=payload, env=env)
        deny = json.dumps({'tool_name': 'Edit', 'tool_input': {'file_path': self.code()}}).encode()
        r = run(deny)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        # the environment does not decide: another instance / board named there changes nothing
        r = run(deny, env=dict(os.environ, AB_INSTANCE='someone-else', AB_BOARD=self.tmp.name))
        self.assertEqual(json.loads(r.stdout)['hookSpecificOutput']['permissionDecision'], 'deny')
        ok = json.dumps({'tool_name': 'Write', 'tool_input': {'file_path': os.path.join(self.data, 'a.md')}}).encode()
        self.assertEqual((run(ok).returncode, run(ok).stdout), (0, b''))
        for broken in (run(b'not json'), run(deny, argv=args[:2]), run(deny, argv=args[:2] + ['--nope'])):
            self.assertEqual((broken.returncode, broken.stdout), (0, b''))     # fails open, prints nothing


if __name__ == '__main__':
    unittest.main()
