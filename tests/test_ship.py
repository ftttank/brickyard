"""R8728: `ab ship` publishes the mirror and moves the run copy to it; a merge into the dev repo makes no process
on the run copy stale, a ship does; restart waits naming a dev sha are checked through 'Sync with upstream <sha>'."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from brickyard import mirror, publish as pub, ship  # noqa: E402
from brickyard.daemon import loaded  # noqa: E402
from polfile import write_policy  # noqa: E402
from test_mirror import put  # noqa: E402
from test_publish import ITEMS, g  # noqa: E402

CFG = {'source': 'proj', 'branch': 'main', 'replace': [], 'forbid': [],
       'author': 'pub <pub@users.noreply.github.com>', 'message': 'Sync with upstream {sha}'}
CORE = 'src/brickyard/core.py'


class ShipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.bare, self.dev, self.plan, self.stable = (os.path.join(t, n) for n in ('pub.git', 'proj', 'plan', 'stable'))
        os.makedirs(self.plan)
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.bare], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'master', self.dev], check=True)
        g(self.dev, 'config', 'user.email', 'me@example.com')
        write_policy(self.plan, {'worktrees': {'fam': {'repo': self.dev, 'base': 'master'}}})
        with open(os.path.join(self.plan, mirror.CONFIG), 'w', encoding='utf-8') as fh:
            json.dump({'pub': dict(CFG, url=self.bare), 'other': dict(CFG, url='https://example.com/x.git')}, fh)
        for mod in (pub, mirror):
            p = mock.patch.object(mod, 'CLOUD_URL', re.compile(r'.'))
            p.start()
            self.addCleanup(p.stop)
        side = os.path.join(t, 'side')
        subprocess.run(['git', 'init', '-q', '-b', 'main', side], check=True)
        g(side, 'config', 'user.email', 'pub@example.com')
        put(side, {'README.md': 'public\n'}, 'initial public release')
        g(side, 'push', '-q', self.bare, 'main')
        subprocess.run(['git', 'clone', '-q', self.bare, self.stable], check=True)
        self.cfg = {'release': {'path': self.stable, 'python': sys.executable, 'remote': self.bare + '/', 'branch': 'main'}}
        self.pips = []

    def tearDown(self):
        self.tmp.cleanup()

    def ship(self, **kw):
        return ship.ship(self.plan, ITEMS, 'fam', 'i1', 'R1', cfg=self.cfg, home='C:/Users/somebody',
                         pip=lambda py, path: (self.pips.append(path), (True, ''))[1], **kw)

    def test_ship_moves_the_run_copy_and_only_a_ship_makes_it_stale(self):
        a = put(self.dev, {CORE: 'v = 1\n', 'docs/x.md': 'doc\n'}, 'R1: first')
        out = self.ship()
        self.assertIn('pushed', out)
        self.assertIn('run copy', out)
        tip = g(self.bare, 'rev-parse', 'main')
        self.assertEqual(g(self.stable, 'rev-parse', 'HEAD'), tip)            # run copy sha = public main
        self.assertEqual(loaded.upstream_of(tip, self.stable), a[:7])
        self.assertEqual(self.pips, [])                                       # no pyproject.toml change: no reinstall
        pkg = os.path.join(self.stable, 'src', 'brickyard')
        start = time.time()
        os.utime(os.path.join(pkg, 'core.py'), (start - 10, start - 10))
        rec = {'started_t': start, 'ctime': start, 'modules': ['core.py'], 'head': tip, 'upstream': a[:7],
               'dev_repos': [self.dev]}
        time.sleep(1.1)
        c = put(self.dev, {'docs/x.md': 'doc 2\n'}, 'R3: docs only')
        b = put(self.dev, {CORE: 'v = 2\n'}, 'R2: merged into dev')
        os.utime(os.path.join(self.dev, *CORE.split('/')), (start + 50, start + 50))
        self.assertEqual(loaded.changed_files(rec, pkg), [])                  # a dev merge: nothing to restart
        self.assertTrue(loaded.commit_loaded(a, rec, repo=self.stable, pkg=pkg))
        self.assertFalse(loaded.commit_loaded(b, rec, repo=self.stable, pkg=pkg))
        self.assertTrue(loaded.commit_loaded(c, rec, repo=self.stable, pkg=pkg))   # after it, no loaded file
        self.assertIsNone(loaded.commit_loaded(b, dict(rec, dev_repos=[]), repo=self.stable, pkg=pkg))
        put(self.dev, {'pyproject.toml': '[project]\nname = "x"\n'}, 'R4: a dependency')
        out = self.ship()
        self.assertEqual(g(self.stable, 'rev-parse', 'HEAD'), g(self.bare, 'rev-parse', 'main'))
        self.assertEqual(self.pips, [self.stable])
        self.assertIn('reinstalled', out)
        os.utime(os.path.join(pkg, 'core.py'), (start + 60, start + 60))     # the pull's write time, made sure
        self.assertEqual([f for f, _m in loaded.changed_files(rec, pkg)], ['core.py'])   # a ship: restart
        self.assertIn('already at', self.ship())

    def test_dry_run_moves_nothing(self):
        put(self.dev, {CORE: 'v = 1\n'}, 'R1: first')
        before = g(self.stable, 'rev-parse', 'HEAD')
        out = self.ship(dry_run=True)
        self.assertIn('dry run', out)
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), before)
        self.assertEqual(g(self.stable, 'rev-parse', 'HEAD'), before)

    def test_local_changes_in_the_run_copy_refuse(self):
        put(self.dev, {CORE: 'v = 1\n'}, 'R1: first')
        before = g(self.stable, 'rev-parse', 'HEAD')
        with open(os.path.join(self.stable, 'README.md'), 'a', encoding='utf-8') as fh:
            fh.write('edited\n')
        with self.assertRaisesRegex(pub.Refused, 'local changes'):
            self.ship()
        self.assertEqual(g(self.stable, 'rev-parse', 'HEAD'), before)

    def test_refusals_before_anything_moves(self):
        with self.assertRaisesRegex(pub.Refused, r'\[release\]'):
            ship.ship(self.plan, ITEMS, 'fam', 'i1', 'R1', cfg={})
        with self.assertRaisesRegex(pub.Refused, 'not posted by the user'):
            ship.ship(self.plan, ITEMS, 'fam', 'i1', 'R3', cfg=self.cfg)
        with self.assertRaisesRegex(pub.Refused, 'no mirror'):
            ship.ship(self.plan, ITEMS, 'fam', 'i1', 'R1', mirror='nope', cfg=self.cfg)
        self.assertEqual(ship.pick_mirror(self.plan, ship.release_config(self.cfg)), 'pub')


if __name__ == '__main__':
    unittest.main()
