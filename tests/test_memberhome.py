"""R14531: memberhome -- a member's machine set up for the executor from the runner's config."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from brickyard import memberhome  # noqa: E402
from brickyard.remote import RemoteError  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def seed(root, name, rel):
    src = os.path.join(root, name + '-src')
    os.makedirs(src)
    git(src, 'init', '-q', '-b', 'main')
    with open(os.path.join(src, rel), 'w', encoding='utf-8') as fh:
        fh.write('x\n')
    git(src, 'add', rel)
    git(src, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'v1')
    bare = os.path.join(root, name + '.git')
    git(root, 'clone', '-q', '--bare', src, bare)
    return bare


class HomeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.code, self.know = seed(root, 'code', 'a.txt'), seed(root, 'know', 'k.md')
        self.home = os.path.join(root, 'home')
        self.cfg = memberhome.load_config(os.path.join(root, 'none.json'), {
            'url': 'http://host.invalid', 'family': 'fam', 'token': 'abm_x', 'home': self.home,
            'repo': self.code, 'knowledge_repo': self.know, 'max_concurrent_turns': 2, 'usd_per_day': 5})
        self.calls = []
        self.out = []

    def host(self, member='alice'):
        def call(path, body):
            self.calls.append(path)
            return {'ready': [], 'held': [], 'host': {}, **({'member': member} if member else {})}
        return call

    def test_prepare_sets_up_clones_family_and_settings(self):
        h = memberhome.Home(self.cfg, call=self.host(), out=self.out.append)
        fdir, settings, over = h.prepare()
        self.assertEqual(fdir, os.path.join(self.home, 'fam'))      # basename = the family (plan_dir_for)
        self.assertTrue(os.path.isfile(os.path.join(self.home, 'repo', 'a.txt')))
        self.assertTrue(os.path.isfile(os.path.join(fdir, '.brickyard', 'k.md')))   # knowledge.home of the briefs
        hooks = git(os.path.join(self.home, 'repo'), 'config', 'core.hooksPath')
        with open(os.path.join(hooks, 'pre-push'), 'rb') as fh:     # R17287: byte for byte but for its words
            self.assertEqual(fh.read().decode('utf-8'), """#!/bin/sh
# brickyard member machine (R9179): this clone pushes only card branches ab/<id>, never master or another branch
while read local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/ab/*) ;;
    *) echo "<words>" >&2; exit 1;;
  esac
done
exit 0
""".replace('<words>', memberhome.shell_words(memberhome.TEXT('pre-push.refused'), 'remote_ref')))
        self.assertIn('refusing to push $remote_ref (', memberhome.pre_push())
        with open(settings, encoding='utf-8') as fh:
            s = json.load(fh)
        self.assertEqual((s['member'], s['family'], s['token'], s['root']), ('alice', 'fam', 'abm_x', os.path.join(fdir, '_board')))
        self.assertEqual((over['max_concurrent_turns'], over['usd_per_day']), (2, 5))   # this machine's budget
        self.assertEqual(over['worktrees']['*']['repo'], os.path.join(self.home, 'repo'))   # R14569's card trees
        self.assertEqual(self.calls, ['/api/member/version', '/api/member/cards'])

    def test_old_knowledge_clone_is_moved_not_downloaded_again(self):
        old = os.path.join(self.home, 'knowledge-repo')
        os.makedirs(self.home)
        git(self.home, 'clone', '-q', self.know, old)
        with open(os.path.join(old, 'mine.txt'), 'w', encoding='utf-8') as fh:
            fh.write('kept')
        h = memberhome.Home(self.cfg, call=self.host(), out=self.out.append)
        fdir, _, _ = h.prepare()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isfile(os.path.join(fdir, '.brickyard', 'mine.txt')))

    def test_older_host_naming_no_member_is_refused(self):
        h = memberhome.Home(self.cfg, call=self.host(member=None), out=self.out.append)
        with self.assertRaisesRegex(memberhome.MemberError, 'older than this executor'):
            h.prepare()

    def test_unreachable_host_is_refused_with_its_reason(self):
        def call(path, body):
            raise RemoteError('cannot reach')
        h = memberhome.Home(self.cfg, call=call, out=self.out.append)
        with self.assertRaisesRegex(memberhome.MemberError, 'did not answer'):
            h.prepare()

    def test_status_after_tick_is_what_the_console_reads(self):
        h = memberhome.Home(self.cfg, call=self.host(), out=self.out.append)
        h.prepare()
        h.after_tick(RemoteError('down'), every_s=30)
        cfgfile = os.path.join(self.tmp.name, 'runner.json')
        with open(cfgfile, 'w', encoding='utf-8') as fh:
            json.dump({'home': self.home}, fh)
        st = memberhome.console_status(cfgfile)
        self.assertTrue(st['running'])
        self.assertTrue(st['status']['executor'])
        self.assertEqual(st['status']['member'], 'alice')
        self.assertIn('host', st['status']['problems'])
        self.assertFalse(st['status']['contact']['ok'])
        h.after_tick(None, every_s=30)
        st = memberhome.console_status(cfgfile)
        self.assertNotIn('host', st['status']['problems'])
        self.assertEqual(st['status']['working'], [])
        h.stopped = True
        h.save_status()
        self.assertFalse(memberhome.console_status(cfgfile)['running'])

    def test_a_reader_of_the_status_file_does_not_end_the_executor(self):
        """R16747: on Windows the replace fails while someone (the member's console) has status.json open."""
        from unittest import mock
        h = memberhome.Home(self.cfg, call=self.host(), out=self.out.append)
        real, hits = os.replace, []

        def busy(src, dst):
            hits.append(dst)
            if len(hits) == 1:
                raise PermissionError(5, 'Access is denied', dst)
            return real(src, dst)
        with mock.patch('os.replace', busy):
            h.save_status()
        self.assertEqual(len(hits), 2)
        self.assertTrue(os.path.isfile(os.path.join(self.home, 'status.json')))

    def test_identity(self):
        self.assertFalse(memberhome.identity('')[0])
        ok, msg = memberhome.identity('me@example.com')
        self.assertFalse(ok)
        self.assertIn('noreply', msg)
        self.assertTrue(memberhome.identity('123+al@users.noreply.github.com')[0])

    def test_old_github_keys_are_refused(self):
        path = os.path.join(self.tmp.name, 'old.json')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'family': 'fam', 'token': 't', 'repo': 'https://github.com/x/y'}, fh)
        with self.assertRaisesRegex(memberhome.MemberError, 'delete repo'):
            memberhome.load_config(path)


if __name__ == '__main__':
    unittest.main()
