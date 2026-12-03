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
            for part in (i, 'not authorized', 'code repo', '--result', 'ticking Allow changes'):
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

    def test_skills_wiki_policy_and_other_families_are_closed_too(self):   # R3994
        other = os.path.join(self.tmp.name, 'plans', 'other')
        other_repo = os.path.join(self.tmp.name, 'other-code')
        os.makedirs(os.path.join(other, '_board'))
        os.makedirs(os.path.join(self.tmp.name, 'plans', '_trash', '_board'))
        write_policy(other, {'worktrees': {'o': {'repo': other_repo}}})
        glob = os.path.join(self.tmp.name, 'global.json')
        with open(glob, 'w', encoding='utf-8') as fh:
            json.dump({'families': {'third': {'code_repos': {'t': os.path.join(self.tmp.name, 'third-code')}}}}, fh)
        self.item(False)
        closed = [os.path.join(self.fam, 'skills', 'x', 'RULE.md'), os.path.join(self.fam, 'wiki.md'),
                  os.path.join(other, 'wiki.md'), os.path.join(other_repo, 'a.py'),
                  os.path.join(self.tmp.name, 'other-code-wt-abcd1234', 'a.py')]
        for p in closed:
            self.assertIsNotNone(self.call(p), p)
        for p in (os.path.join(other, 'knowledge', 'k.md'), os.path.join(self.fam, 'wiki.md.bak'),
                  os.path.join(self.fam, 'skillsets', 'x.md'), os.path.join(self.tmp.name, 'third-code', 'a.py'),
                  os.path.join(self.fam, 'policy.json'), os.path.join(other, 'policy.json'),   # R4805: inert now
                  glob):
            self.assertIsNone(self.call(p), p)          # glob is not the policy file in use: no third family
        with mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': glob}):
            self.assertIsNotNone(self.call(glob))
            self.assertIsNotNone(self.call(os.path.join(self.tmp.name, 'third-code', 'a.py')))
            reason = self.call(glob)['hookSpecificOutput']['permissionDecisionReason']
            self.assertIn('skills, wiki, policy', reason)
            self.assertEqual(sorted(os.path.basename(d) for d in modifyguard.family_dirs(self.fam)),
                             ['fam', 'other', 'third'])

    def test_same_repo_warnings(self):
        write_policy(self.fam, {'worktrees': {'w': {'repo': self.repo}}, 'workdirs': {'w': os.path.join(self.repo, 'out')},
                                'repos': {'w': [os.path.join(self.repo, 'radar'), self.data]}})
        ws = modifyguard.same_repo_warnings(self.fam)
        self.assertEqual(sorted(w['what'] for w in ws), ['repos.w', 'workdirs.w'])
        self.assertEqual({w['repo'] for w in ws}, {self.repo.replace('\\', '/')})
        self.assertEqual(modifyguard.same_repo_warnings(self.fam, os.path.join(self.repo, 'p'))[0]['what'],
                         'plan folder')
        self.assertEqual(modifyguard.same_repo_warnings(None), [])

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

    def test_reference_git_write_rules(self):   # R4096: git that changes a Reference is denied by name, for all
        import runtime_claude as rc
        r = self.ref.replace('\\', '/')
        allowed = [f'Bash(git -C {r} status*)', f'Bash(git -C {r} commit *)', f'Bash(git -C {r} pull*)',
                   'Bash(git -C /elsewhere commit *)', 'Read']
        kept, deny = rc.reference_rules(allowed, [self.ref])
        self.assertEqual(kept, [allowed[0], allowed[2], allowed[3], 'Read'])
        for tool in ('Bash', 'PowerShell'):
            for v in ('add', 'commit', 'checkout', 'reset', 'stash', 'merge', 'rebase', 'rm', 'mv'):
                self.assertIn(f'{tool}(git -C {r} {v}*)', deny)
        self.assertFalse([d for d in deny if any(f' {v}' in d for v in ('clone', 'fetch', 'pull'))])
        self.assertEqual(rc.reference_rules(allowed, []), (allowed, []))
        self.assertEqual(len(rc.reference_rules([], [self.ref, self.ref + '/'])[1]), len(deny))   # no duplicates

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

    def test_no_code_repo_registered(self):
        write_policy(self.fam, {})
        self.item(False)
        self.assertIsNone(self.call(self.code()))            # nothing registered as Code: nothing is closed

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
