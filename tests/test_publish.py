"""R1464: `ab publish` pushes only a Repos-to-change repo with a cloud remote, for a user's item, never forced,
privacy-scanned by the push thread's push_guard (R11624); diverged history is refused."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))
from brickyard import publish as pub  # noqa: E402
from polfile import write_policy  # noqa: E402

ENV = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com', GIT_COMMITTER_NAME='t',
           GIT_COMMITTER_EMAIL='t@example.com')


def g(repo, *args):
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, encoding='utf-8', env=ENV)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def commit(repo, name, text, msg):
    with open(os.path.join(repo, name), 'w', encoding='utf-8') as fh:
        fh.write(text)
    g(repo, 'add', name)
    g(repo, 'commit', '-q', '-m', msg)
    return g(repo, 'rev-parse', 'HEAD')


ITEMS = {'R1': {'from': 'user', 'state': 'claimed', 'instance': 'i1', 'by': 'fam'},
         'R2': {'from': 'fam', 'state': 'claimed', 'instance': 'i1', 'by': 'fam', 'parent': 'R1'},
         'R3': {'from': 'daemon', 'state': 'claimed', 'instance': 'i1', 'by': 'fam'},
         'R4': {'from': 'user', 'state': 'claimed', 'instance': 'other', 'by': 'fam'}}


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.bare = os.path.join(t, 'remote.git')
        self.repo = os.path.join(t, 'proj')
        self.plan = os.path.join(t, 'plan')
        os.makedirs(self.plan)
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.bare], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'master', self.repo], check=True)
        g(self.repo, 'config', 'user.email', 'me@example.com')
        write_policy(self.plan, {'worktrees': {'fam': {'repo': self.repo, 'base': 'master'}}})
        cloud = mock.patch.object(pub, 'CLOUD_URL', re.compile(r'.'))   # the bare repo stands in for GitHub
        cloud.start()
        self.addCleanup(cloud.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def run_pub(self, item='R1', **kw):
        kw.setdefault('home', 'C:/Users/somebody')
        return pub.publish(self.plan, ITEMS, 'fam', 'i1', 'proj', item, **kw)

    def pushed_remote(self):
        """The remote's main holds local master's first commit (shared history, as origin does since R11310)."""
        tip = commit(self.repo, 'a.txt', 'one\n', 'c1')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        return tip

    def test_refusals(self):
        commit(self.repo, 'a.txt', 'x\n', 'one')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        for item, why in (('R3', 'not posted by the user'), ('R4', 'not claimed by you'), ('R9', 'no such item')):
            with self.assertRaisesRegex(pub.Refused, why):
                self.run_pub(item)
        with self.assertRaisesRegex(pub.Refused, 'not one of this family'):
            pub.publish(self.plan, ITEMS, 'fam', 'i1', 'other', 'R1')
        with mock.patch.object(pub, 'CLOUD_URL', re.compile(r'^https://')):
            with self.assertRaisesRegex(pub.Refused, 'not a cloud URL'):
                self.run_pub()
        with self.assertRaisesRegex(pub.Refused, 'does not exist'):   # the first push of a branch is by hand
            self.run_pub(branch='main')

    def test_no_remote(self):
        commit(self.repo, 'a.txt', 'x\n', 'one')
        with self.assertRaisesRegex(pub.Refused, 'has no remote'):
            self.run_pub()

    def test_history_push_when_remote_is_an_ancestor(self):
        base = self.pushed_remote()
        tip = commit(self.repo, 'a.txt', 'two\n', 'c2')
        out = self.run_pub('R2', dry_run=True)        # R2's parent R1 is the user's
        self.assertIn('dry run', out)
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), base)
        self.assertIn('its new commits', self.run_pub('R2'))   # default branch found from the remote's HEAD
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), tip)
        self.assertEqual(g(self.bare, 'rev-parse', 'main^'), base)
        self.assertIn('nothing to push', self.run_pub())

    def test_diverged_history_is_refused(self):
        """R11624: no snapshot commit for a remote without shared history; nothing is forced up."""
        side = os.path.join(self.tmp.name, 'side')
        subprocess.run(['git', 'init', '-q', '-b', 'main', side], check=True)
        old = commit(side, 'a.txt', 'old\n', 'other history')
        g(side, 'push', '-q', self.bare, 'main')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        commit(self.repo, 'a.txt', 'one\n', 'c1')
        with self.assertRaisesRegex(pub.Refused, 'diverged'):
            self.run_pub()
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), old)

    def test_changelog_section_goes_up_with_the_upload(self):
        """R3598: a repo with CHANGELOG.md (and the mark) gets this upload's section in the same push."""
        commit(self.repo, 'CHANGELOG.md', f'# Changelog\nintro\n\n{pub.changelog_mark()}\n\n### old\n- x\n', 'c0')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        rtip = g(self.repo, 'rev-parse', 'HEAD')
        commit(self.repo, 'a.txt', 'one\n', 'R12: a.txt says one')
        tip = commit(self.repo, 'b.txt', 'two\n', 'R13: b.txt says two')
        out = self.run_pub(dry_run=True, today='2026-11-25')
        self.assertIn('a.txt says one', out)
        self.assertEqual(g(self.repo, 'rev-parse', 'HEAD'), tip)        # dry run: master untouched
        out = self.run_pub(today='2026-11-25')
        self.assertIn('pushed', out)
        head = g(self.repo, 'rev-parse', 'HEAD')
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), head)       # local master and GitHub agree
        self.assertEqual(g(self.repo, 'rev-parse', 'HEAD^'), tip)
        self.assertEqual(g(self.repo, 'status', '--porcelain'), '')     # checkout fast-forwarded cleanly
        text = g(self.repo, 'show', 'HEAD:CHANGELOG.md')
        self.assertIn(f'### 2026-11-25 (GitHub `{rtip[:7]}` → `{tip[:7]}`; 2 commits, 2 files, +2 / −0 lines)', text)
        self.assertIn('- a.txt says one (`', text)
        self.assertNotIn('R12', text)
        self.assertLess(text.index('a.txt says one'), text.index('b.txt says two'))
        self.assertLess(text.index('2026-11-25'), text.index('### old'))
        # next upload: the changelog commit itself is not listed
        tip2 = commit(self.repo, 'a.txt', 'three\n', 'R14: a.txt says three')
        self.run_pub(today='2026-11-26')
        text = g(self.repo, 'show', 'HEAD:CHANGELOG.md')
        self.assertIn(f'`{head[:7]}` → `{tip2[:7]}`; 1 commits', text)
        self.assertNotIn('- changelog:', text)

    def test_changelog_replaces_a_section_for_the_same_start(self):
        old = f'# C\n{pub.changelog_mark()}\n\n### d (GitHub `abcdef1` → `1111111`; 1 commits)\n- a\n\n### older\n- o\n'
        new = pub.changelog_text(old, '### e (GitHub `abcdef1` → `2222222`; 2 commits)\n- a\n- b\n', 'abcdef1999')
        self.assertNotIn('1111111', new)
        self.assertEqual(new.count('### '), 2)
        self.assertIsNone(pub.changelog_text('no mark', 'x', 'abc'))

    def test_daily_changelog_covers_since_the_last_section_once_a_day(self):
        """R13301: Cooperate on, the train writes a section for what landed since CHANGELOG.md last changed."""
        self.assertEqual(pub.daily_changelog(self.repo, commit(self.repo, 'a.txt', '0\n', 'c0')), '')  # no file
        start = commit(self.repo, 'CHANGELOG.md', f'# C\n{pub.changelog_mark()}\n\n### 2026-12-05 (old)\n- x\n', 'log')
        self.assertEqual(pub.daily_changelog(self.repo, start, today='2026-12-10'), '')      # nothing since
        commit(self.repo, 'a.txt', '1\n', 'R12: a says one')
        tip = commit(self.repo, 'b.txt', '2\n', 'R13: b says two')
        sha = pub.daily_changelog(self.repo, tip, today='2026-12-10')
        self.assertEqual(g(self.repo, 'rev-parse', f'{sha}^'), tip)
        self.assertTrue(g(self.repo, 'log', '-1', '--format=%s', sha).startswith(pub.CHANGELOG_SUBJECT))
        text = g(self.repo, 'show', f'{sha}:CHANGELOG.md')
        self.assertIn(f'### 2026-12-10 (GitHub `{start[:7]}` → `{tip[:7]}`; 2 commits', text)
        self.assertIn('- a says one (`', text)
        self.assertLess(text.index('2026-12-10'), text.index('2026-12-05'))
        g(self.repo, 'merge', '--ff-only', '-q', sha)
        tip2 = commit(self.repo, 'a.txt', '3\n', 'R14: a says three')
        self.assertEqual(pub.daily_changelog(self.repo, tip2, today='2026-12-10'), '')       # one a day
        text = g(self.repo, 'show', f'{pub.daily_changelog(self.repo, tip2, today="2026-12-11")}:CHANGELOG.md')
        self.assertIn(f'(GitHub `{sha[:7]}` → `{tip2[:7]}`; 1 commits', text)             # only what is new
        self.assertNotIn('- changelog:', text)

    def test_no_changelog_file_no_extra_commit(self):
        commit(self.repo, 'a.txt', 'one\n', 'c1')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        tip = commit(self.repo, 'a.txt', 'two\n', 'c2')
        self.run_pub()
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), tip)

    def test_privacy_hit_stops_the_push(self):
        """R11624: the push thread's scan: home path forms, git user.email, push_guard.json's forbidden words."""
        old = self.pushed_remote()
        commit(self.repo, 'cfg.json', '{"dir": "C:\\\\Users\\\\somebody\\\\x"}\n', 'leaky')
        with self.assertRaisesRegex(pub.Refused, 'privacy scan'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'cfg.json', 'mail me@example.com\n', 'leaky 2')
        with self.assertRaisesRegex(pub.Refused, 'cfg.json'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'a.txt', 'see /c/Users/somebody/notes\n', 'c2')
        with self.assertRaisesRegex(pub.Refused, 'privacy scan'):
            self.run_pub()
        g(self.repo, 'reset', '-q', '--hard', old)
        commit(self.repo, 'a.txt', 'the Secretfamily plan\n', 'c3')
        self.run_pub(dry_run=True)                    # no push_guard.json: the word is fine
        with open(os.path.join(self.plan, 'push_guard.json'), 'w', encoding='utf-8') as fh:
            fh.write('{"forbid": ["secretfamily"]}')
        with self.assertRaisesRegex(pub.Refused, 'secretfamily'):
            self.run_pub()
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), old)

    def test_never_forced(self):
        commit(self.repo, 'a.txt', 'one\n', 'c1')
        g(self.repo, 'remote', 'add', 'origin', self.bare)
        g(self.repo, 'push', '-q', 'origin', 'master:main')
        calls = []
        real = pub.git

        def spy(repo, *args, **kw):
            calls.append(args)
            return real(repo, *args, **kw)
        commit(self.repo, 'a.txt', 'two\n', 'c2')
        pub.publish(self.plan, ITEMS, 'fam', 'i1', 'proj', 'R1', run=spy, home='C:/Users/somebody')
        pushes = [c for c in calls if c[0] == 'push']
        self.assertEqual(len(pushes), 1)
        self.assertFalse(any(a.startswith(('-f', '--force', '+')) or ':+' in a for a in pushes[0]))


    def test_tag_goes_on_the_remote_tip_once(self):
        """R15903: --tag pushes one annotated tag on the remote branch tip; refusals push nothing."""
        rtip = self.pushed_remote()
        commit(self.repo, 'a.txt', 'two\n', 'c2')                  # local master ahead: not what is tagged
        for bad in ('0.3.0', 'v0.3', 'v0.3.0-rc1', 'v1.2.3; x'):
            with self.assertRaisesRegex(pub.Refused, 'not vX.Y.Z'):
                self.run_pub(tag=bad)
        with self.assertRaisesRegex(pub.Refused, 'not posted by the user'):
            self.run_pub('R3', tag='v0.3.0')
        self.assertIn('dry run', self.run_pub(tag='v0.3.0', dry_run=True))
        self.assertEqual(subprocess.run(['git', '-C', self.repo, 'tag'], capture_output=True, text=True).stdout, '')
        self.assertIn('pushed', self.run_pub(tag='v0.3.0'))
        self.assertEqual(g(self.bare, 'rev-parse', 'v0.3.0^{commit}'), rtip)
        self.assertEqual(g(self.bare, 'cat-file', '-t', 'v0.3.0'), 'tag')          # annotated
        self.assertEqual(g(self.bare, 'rev-parse', 'main'), rtip)                   # the branch did not move
        with self.assertRaisesRegex(pub.Refused, 'already has tag v0.3.0'):
            self.run_pub(tag='v0.3.0')
        g(self.repo, 'tag', '-a', 'v0.4.0', '-m', 'x', 'HEAD')                    # local tag elsewhere
        with self.assertRaisesRegex(pub.Refused, 'local tag v0.4.0'):
            self.run_pub(tag='v0.4.0')
        g(self.repo, 'tag', '-a', 'v0.5.0', '-m', 'x', rtip)                      # left by a failed push: reused
        self.assertIn('pushed', self.run_pub(tag='v0.5.0'))
        self.assertEqual(g(self.bare, 'rev-parse', 'v0.5.0^{commit}'), rtip)
        self.assertNotIn('v0.4.0', g(self.bare, 'tag'))


class CloudUrlTest(unittest.TestCase):
    def test_cloud_urls(self):
        for u in ('https://github.com/a/b.git', 'git@github.com:a/b.git', 'ssh://git@host/x'):
            self.assertTrue(pub.CLOUD_URL.match(u), u)
        for u in ('C:/repos/x.git', '/srv/x.git', '../x', 'file:///x'):
            self.assertFalse(pub.CLOUD_URL.match(u), u)


if __name__ == '__main__':
    unittest.main()
