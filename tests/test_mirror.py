"""R8012: `ab publish <mirror>` pushes a renamed copy of a Code repo's base (plan publish_mirrors.json) as one commit
on the target's tip: renamed paths and text, the target's own kept files and edits, scans, never forced."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from brickyard import mirror, publish as pub  # noqa: E402
from polfile import write_policy  # noqa: E402
from test_publish import ITEMS, g  # noqa: E402


def put(repo, files, msg):
    for name, data in files.items():
        p = os.path.join(repo, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, 'wb') as fh:
            fh.write(data if isinstance(data, bytes) else data.encode('utf-8'))
        g(repo, 'add', name)
    g(repo, 'commit', '-q', '-m', msg)
    return g(repo, 'rev-parse', 'HEAD')


CFG = {'source': 'proj', 'url': '', 'branch': 'main',
       'replace': [['oldname', 'newname'], ['Oldname', 'Newname'], ['secretfam', 'some-family']],
       'edits': [{'path': 'README.md', 'old': 'License: MIT', 'new': 'License: Apache-2.0'}],
       'keep': ['LICENSE'], 'forbid': ['oldname', 'secretfam'],
       'author': 'pub <pub@users.noreply.github.com>', 'message': 'Sync with upstream {sha}'}


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.bare, self.repo, self.plan = (os.path.join(t, n) for n in ('target.git', 'proj', 'plan'))
        os.makedirs(self.plan)
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.bare], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'master', self.repo], check=True)
        g(self.repo, 'config', 'user.email', 'me@example.com')
        write_policy(self.plan, {'worktrees': {'fam': {'repo': self.repo, 'base': 'master'}}})
        self.cfg = dict(CFG, url=self.bare)
        self.write_cfg()
        cloud = mock.patch.object(pub, 'CLOUD_URL', re.compile(r'.'))
        cloud.start()
        self.addCleanup(cloud.stop)
        mc = mock.patch.object(mirror, 'CLOUD_URL', re.compile(r'.'))
        mc.start()
        self.addCleanup(mc.stop)
        side = os.path.join(t, 'side')        # the target: its own history, its own LICENSE
        subprocess.run(['git', 'init', '-q', '-b', 'main', side], check=True)
        self.first = put(side, {'LICENSE': 'Apache License\n', 'README.md': 'old\n'}, 'initial public release')
        g(side, 'push', '-q', self.bare, 'main')

    def tearDown(self):
        self.tmp.cleanup()

    def write_cfg(self):
        with open(os.path.join(self.plan, mirror.CONFIG), 'w', encoding='utf-8') as fh:
            json.dump({'pub': self.cfg}, fh)

    def run_pub(self, **kw):
        return pub.publish(self.plan, ITEMS, 'fam', 'i1', 'pub', 'R1', home='C:/Users/somebody', **kw)

    def source(self, **extra):
        files = {'src/oldname/core.py': 'import oldname  # Oldname, from secretfam R1\n',
                 'README.md': '# Oldname\nLicense: MIT\n', 'LICENSE': 'MIT License\n',
                 'img.bin': b'\x00oldname\x00'}
        files.update(extra)
        return put(self.repo, files, 'private history')

    def test_renamed_snapshot_on_the_target_tip(self):
        tip = self.source()
        out = self.run_pub(dry_run=True)
        self.assertIn('dry run', out)
        self.assertIn('src/newname/core.py', out)
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), self.first)
        out = self.run_pub()
        self.assertIn('pushed', out)
        self.assertEqual(g(self.bare, 'rev-parse', 'main^'), self.first)
        self.assertEqual(g(self.bare, 'log', '-1', '--format=%an <%ae>|%s', 'main'),
                         f'pub <pub@users.noreply.github.com>|Sync with upstream {tip[:7]}')
        self.assertEqual(g(self.bare, 'ls-tree', '-r', '--name-only', 'main').split(),
                         ['LICENSE', 'README.md', 'img.bin', 'src/newname/core.py'])
        self.assertEqual(g(self.bare, 'show', 'main:src/newname/core.py'),
                         'import newname  # Newname, from some-family R1')
        self.assertEqual(g(self.bare, 'show', 'main:README.md'), '# Newname\nLicense: Apache-2.0')
        self.assertEqual(g(self.bare, 'show', 'main:LICENSE'), 'Apache License')       # the target's own
        self.assertEqual(g(self.bare, 'rev-parse', 'main:img.bin'), g(self.repo, 'rev-parse', 'master:img.bin'))
        self.assertNotIn('private history', g(self.bare, 'log', '--format=%s', 'main'))
        self.assertIn('nothing to push', self.run_pub())

    def test_refusals_push_nothing(self):
        self.source(**{'notes.txt': 'OLDNAMEs stay\n'})          # no replace rule for this spelling
        with self.assertRaisesRegex(pub.Refused, '(?s)forbidden word.*notes.txt:1:OLDNAMEs'):
            self.run_pub()
        self.source(**{'notes.txt': 'C:\\Users\\somebody\\x\n'})
        with self.assertRaisesRegex(pub.Refused, 'privacy scan'):
            self.run_pub()
        self.source(**{'notes.txt': 'fine\n', 'README.md': '# Oldname\nLicense: BSD\n'})
        with self.assertRaisesRegex(pub.Refused, 'no longer in the source'):
            self.run_pub()
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), self.first)
        self.cfg['source'] = 'elsewhere'
        self.write_cfg()
        with self.assertRaisesRegex(pub.Refused, 'not one of this family'):
            self.run_pub()

    def test_exclude_and_allow(self):
        """R8723: deliberate old-name code: a folder left out of the mirror, a file the forbid scan skips."""
        self.cfg['replace'] = [['secretfam', 'some-family']]          # the source already uses the new name
        self.write_cfg()
        self.source(**{'src/oldname/core.py': 'shim\n', 'src/newname/legacy.py': "OLD = 'oldname'\n",
                       'tests/test_old.py': 'import oldname\n', 'README.md': '# Newname\nLicense: MIT\n'})
        with self.assertRaisesRegex(pub.Refused, 'forbidden word'):
            self.run_pub()
        self.cfg.update(exclude=['src/oldname/', 'tests/test_old.py', 'img.bin'], allow=['src/newname/legacy.py'])
        self.write_cfg()
        self.assertIn('pushed', self.run_pub())
        self.assertEqual(g(self.bare, 'ls-tree', '-r', '--name-only', 'main').split(),
                         ['LICENSE', 'README.md', 'src/newname/legacy.py'])
        self.source(**{'src/newname/other.py': 'oldname\n'})          # allow is per file, not a blanket pass
        with self.assertRaisesRegex(pub.Refused, '(?s)forbidden word.*other.py'):
            self.run_pub()

    def test_private_folder_never_mirrored(self):
        """R9083-1: a .brickyard/ folder (knowledge moved into the Code repo) never goes public, config or not;
        if leaving it out fails, the publish refuses and pushes nothing."""
        self.source(**{'.brickyard/knowledge/x.md': '# private note\n'})
        self.assertIn('pushed', self.run_pub())
        self.assertEqual(g(self.bare, 'ls-tree', '-r', '--name-only', 'main').split(),
                         ['LICENSE', 'README.md', 'img.bin', 'src/newname/core.py'])
        self.source(**{'.brickyard/knowledge/y.md': '# another\n'})
        with mock.patch.object(mirror, 'ALWAYS_EXCLUDE', ()):
            with self.assertRaisesRegex(pub.Refused, r'(?s)\.brickyard/ files.*knowledge/x\.md'):
                self.run_pub()
        self.source(**{'docs/.brickyard/z.md': 'nested\n'})
        with self.assertRaisesRegex(pub.Refused, r'(?s)\.brickyard/ files.*docs/\.brickyard/z\.md'):
            self.run_pub()
        self.assertEqual(len(g(self.bare, 'log', '--format=%H', 'main').split()), 2)

    def test_item_checks_still_apply(self):
        self.source()
        with self.assertRaisesRegex(pub.Refused, 'not posted by the user'):
            pub.publish(self.plan, ITEMS, 'fam', 'i1', 'pub', 'R3')

    def test_never_forced(self):
        self.source()
        calls, real = [], pub.git

        def spy(repo, *args, **kw):
            calls.append(args)
            return real(repo, *args, **kw)
        self.run_pub(run=spy)
        pushes = [c for c in calls if c[0] == 'push']
        self.assertEqual(len(pushes), 1)
        self.assertFalse(any(a.startswith(('-f', '--force', '+')) or ':+' in a for a in pushes[0]))


if __name__ == '__main__':
    unittest.main()
