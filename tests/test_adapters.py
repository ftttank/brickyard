"""R2857: adapter manifest contract, auto-discovery and the `ab adapter` CLI."""
import json
import os
import tempfile
import unittest

from brickyard import adapters
from brickyard.cli import main as ab_main
from brickyard.daemon import policy
from polfile import read_policy, write_policy


class ManifestTests(unittest.TestCase):
    def test_resolve_relative_py_to_repo_relative_spec(self):
        self.assertEqual(adapters._resolve_runtime('runtime_claude.py:ClaudeCode', 'claude_code'),
                         'adapters/claude_code/runtime_claude.py:ClaudeCode')

    def test_resolve_module_spec_unchanged(self):
        self.assertEqual(adapters._resolve_runtime('pkg.mod:Class', 'x'), 'pkg.mod:Class')

    def test_resolve_bad_runtime_errors(self):
        for bad in ('noclass.py', '', 'runtime.py:'):
            with self.assertRaises(adapters.AdapterError):
                adapters._resolve_runtime(bad, 'x')

    def test_parse_option_json_and_string(self):
        self.assertEqual(adapters._parse_option('max=5'), ('max', 5))
        self.assertEqual(adapters._parse_option('mode=resident'), ('mode', 'resident'))
        self.assertEqual(adapters._parse_option('ports=47200-47299'), ('ports', '47200-47299'))
        self.assertEqual(adapters._parse_option('on=true'), ('on', True))
        with self.assertRaises(adapters.AdapterError):
            adapters._parse_option('noequals')


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        os.makedirs(os.path.join(self.repo, 'adapters'))

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, folder, manifest, runtime_file='runtime.py'):
        d = os.path.join(self.repo, 'adapters', folder)
        os.makedirs(d, exist_ok=True)
        if runtime_file:
            with open(os.path.join(d, runtime_file), 'w', encoding='utf-8') as fh:
                fh.write('class R: pass\n')
        if manifest is not None:
            with open(os.path.join(d, 'adapter.json'), 'w', encoding='utf-8') as fh:
                fh.write(manifest if isinstance(manifest, str) else json.dumps(manifest))
        return d

    def test_discover_resolves_and_defaults_name(self):
        self.mk('foo', {'runtime': 'runtime.py:R', 'options': {'k': 1, '_hidden': 2}, 'description': 'd'})
        found = adapters.discover(self.repo)
        self.assertEqual(len(found), 1)
        a = found[0]
        self.assertEqual(a['folder'], 'foo')
        self.assertEqual(a['name'], 'foo')               # defaults to folder
        self.assertEqual(a['adapter'], 'adapters/foo/runtime.py:R')
        self.assertEqual(a['options'], {'k': 1})          # _hidden dropped
        self.assertIsNone(a['error'])

    def test_bad_manifest_is_listed_with_error(self):
        self.mk('good', {'runtime': 'runtime.py:R'})
        self.mk('broken', '{ not json')
        self.mk('noruntime', {'name': 'x'})
        found = {a['folder']: a for a in adapters.discover(self.repo)}
        self.assertIsNone(found['good']['error'])
        self.assertIsNotNone(found['broken']['error'])
        self.assertIn('runtime', found['noruntime']['error'])
        self.assertIsNone(found['noruntime']['adapter'])

    def test_folder_without_manifest_skipped(self):
        self.mk('nomani', None)
        self.assertEqual(adapters.discover(self.repo), [])

    def test_find_by_name_and_folder(self):
        self.mk('folderx', {'name': 'prettyname', 'runtime': 'runtime.py:R'})
        self.assertEqual(adapters.find('folderx', self.repo)['adapter'], 'adapters/folderx/runtime.py:R')
        self.assertEqual(adapters.find('prettyname', self.repo)['folder'], 'folderx')
        with self.assertRaises(adapters.AdapterError):
            adapters.find('missing', self.repo)

    def test_real_claude_code_matches_default_runtime(self):
        found = {a['folder']: a for a in adapters.discover()}
        self.assertIn('claude_code', found)
        self.assertIsNone(found['claude_code']['error'])
        self.assertEqual(found['claude_code']['adapter'], policy.default_runtime()['adapter'])


class PolicyWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fam = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def wpol(self, obj):
        write_policy(self.fam, obj)

    def test_set_runtime_preserves_other_keys(self):
        self.wpol({'max_total': 3, 'runtime': {'adapter': 'old', 'options': {}}, 'workdirs': {'a': 'b'}})
        adapters.set_runtime(self.fam, 'adapters/foo/r.py:R', {'mode': 'x'})
        raw = read_policy(self.fam)
        self.assertEqual(raw['max_total'], 3)
        self.assertEqual(raw['workdirs'], {'a': 'b'})
        self.assertEqual(raw['runtime'], {'adapter': 'adapters/foo/r.py:R', 'options': {'mode': 'x'}})

    def test_set_runtime_ignores_and_never_writes_a_family_file(self):
        """R4805=A: a stray <family>/policy.json is neither read nor written."""
        stray = os.path.join(self.fam, 'policy.json')
        with open(stray, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'runtime': {'adapter': 'stray:S'}}))
        self.assertIsNone(adapters.current_adapter(self.fam))
        adapters.set_runtime(self.fam, 'x:Y', {})
        self.assertEqual(json.loads(open(stray, encoding='utf-8').read()), {'runtime': {'adapter': 'stray:S'}})
        self.assertEqual(adapters.current_adapter(self.fam), 'x:Y')

    def test_set_runtime_with_the_policy_file_off_errors(self):
        os.environ['AB_GLOBAL_POLICY'] = 'off'   # conftest's fixture restores it
        with self.assertRaises(adapters.AdapterError):
            adapters.set_runtime(self.fam, 'x:Y', {})

    def test_set_runtime_missing_policy_writes_global_family_section(self):
        """R752: no family policy.json -> global families.<name>.runtime, other keys kept, no family file made."""
        gpath = os.path.join(self.tmp.name, 'g', 'policy.json')
        os.makedirs(os.path.dirname(gpath))
        name = os.path.basename(os.path.normpath(self.fam))
        with open(gpath, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'max_total': 4, 'runtime': {'adapter': 'glob:G', 'options': {'a': 1}},
                                 'families': {name: {'worktrees': {'w': {'repo': 'r'}}}, 'other': {'x': 1}}}))
        old = os.environ.get('AB_GLOBAL_POLICY')
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            self.assertEqual(adapters.set_runtime(self.fam, 'adapters/foo/r.py:R', {'mode': 'x'}), gpath)
            g = json.loads(open(gpath, encoding='utf-8').read())
            self.assertEqual(g['max_total'], 4)
            self.assertEqual(g['runtime'], {'adapter': 'glob:G', 'options': {'a': 1}})
            self.assertEqual(g['families']['other'], {'x': 1})
            self.assertEqual(g['families'][name], {'worktrees': {'w': {'repo': 'r'}},
                                                   'runtime': {'adapter': 'adapters/foo/r.py:R',
                                                               'options': {'mode': 'x'}}})
            self.assertFalse(os.path.exists(os.path.join(self.fam, 'policy.json')))
            self.assertEqual(adapters.current_adapter(self.fam), 'adapters/foo/r.py:R')
            self.assertEqual(policy.read_policy_raw(self.fam)['runtime'],
                             {'adapter': 'adapters/foo/r.py:R', 'options': {'mode': 'x'}})
        finally:
            os.environ['AB_GLOBAL_POLICY'] = old if old is not None else 'off'

    def test_current_adapter(self):
        self.wpol({'runtime': {'adapter': 'adapters/foo/r.py:R'}})
        self.assertEqual(adapters.current_adapter(self.fam), 'adapters/foo/r.py:R')
        self.wpol({})
        self.assertIsNone(adapters.current_adapter(self.fam))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.repo = os.path.join(self.root, 'repo')
        self.fam = os.path.join(self.root, 'fam')
        self.board = os.path.join(self.fam, '_board')
        os.makedirs(self.board)
        d = os.path.join(self.repo, 'adapters', 'foo')
        os.makedirs(d)
        with open(os.path.join(d, 'runtime.py'), 'w', encoding='utf-8') as fh:
            fh.write('class R: pass\n')
        with open(os.path.join(d, 'adapter.json'), 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'runtime': 'runtime.py:R', 'options': {'mode': 'resident'}}))
        write_policy(self.fam, {'max_total': 2, 'runtime': {'adapter': None, 'options': {}}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_runs(self):
        rc = ab_main(['--board', self.board, '--as', 'w', 'adapter', 'list', '--repo', self.repo])
        self.assertEqual(rc, 0)

    def test_use_writes_policy_with_option_override(self):
        rc = ab_main(['--board', self.board, '--as', 'w', 'adapter', 'use', 'foo',
                      '--option', 'mode=per_turn', '--repo', self.repo])
        self.assertEqual(rc, 0)
        raw = read_policy(self.fam)
        self.assertEqual(raw['max_total'], 2)
        self.assertEqual(raw['runtime']['adapter'], 'adapters/foo/runtime.py:R')
        self.assertEqual(raw['runtime']['options'], {'mode': 'per_turn'})

    def test_use_unknown_adapter_errors(self):
        rc = ab_main(['--board', self.board, '--as', 'w', 'adapter', 'use', 'nope', '--repo', self.repo])
        self.assertEqual(rc, 4)

    def test_add_copies_folder(self):
        ext = os.path.join(self.root, 'external', 'bar')
        os.makedirs(ext)
        with open(os.path.join(ext, 'runtime.py'), 'w', encoding='utf-8') as fh:
            fh.write('class R: pass\n')
        with open(os.path.join(ext, 'adapter.json'), 'w', encoding='utf-8') as fh:
            fh.write(json.dumps({'name': 'bar', 'runtime': 'runtime.py:R'}))
        rc = ab_main(['--board', self.board, '--as', 'w', 'adapter', 'add', ext, '--repo', self.repo])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.repo, 'adapters', 'bar', 'adapter.json')))
        self.assertIn('bar', {a['folder'] for a in adapters.discover(self.repo)})


if __name__ == '__main__':
    unittest.main()
