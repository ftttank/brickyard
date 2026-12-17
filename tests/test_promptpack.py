"""R18242 (R18213-2): the prompt pack (promptpack.py): made from the history, checked, put in place whole, read live."""
import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

from brickyard import actionrules, promptpack as pp, prompttext, release  # noqa: E402

X, RULE = 'prompts/brickyard/x.prompts.md', 'prompts/brickyard/actionrules/jit/go/RULE.md'
OWN = 'prompts/brickyard/actionrules/__init__.prompts.md'        # actionrules' own words, for what load() refuses


def words(**secs):
    return ''.join(f'@@ {k}\nclass: interface\nwatch: [#f]\n\n{v}\n\n' for k, v in secs.items())


def rule(body, extra=''):
    return (f'---\norder: 1\nbrief: go\nstale_if: never\nwatch: none (x)\nclass: interface\nwhen: now\nhead: Go.\n{extra}'
            f'trigger: PreToolUse Bash command go\n---\n{body}\n')


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp, self.repo = tmp.name, os.path.join(tmp.name, 'repo')
        self.git('init', '-q', '-b', 'master', self.repo, at=tmp.name)
        self.git('config', 'core.autocrlf', 'false')
        with open(os.path.join(ROOT, *OWN.split('/')), encoding='utf-8') as fh:
            own = fh.read()
        self.commit('R1: start', {'src/brickyard/x.py': '0', OWN: own, X: words(no='old {a}', bye='bye'), RULE: rule('go')})

    def git(self, *args, at=None):
        p = subprocess.run(['git', *args], cwd=at or self.repo, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def commit(self, msg, files, at=None):
        for rel, text in files.items():
            p = os.path.join(at or self.repo, *rel.split('/'))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8', newline='\n') as fh:
                fh.write(text)
        self.git('add', '-A', at=at)
        self.git('commit', '-qm', msg, at=at)
        return self.git('rev-parse', 'HEAD', at=at)

    def versions(self, key):
        return pp.build(self.repo)['texts'][key]


class Build(Repo):
    def test_which_program_each_version_needs(self):
        key = 'brickyard/x.prompts.md#no'
        self.assertEqual(self.versions(key), [[0, 'old {a}']])
        self.commit('R2: words', {X: words(no='older {a}', bye='bye')})                     # 2: words alone
        self.assertEqual(self.versions(key), [[0, 'older {a}']])
        self.commit('R3: words of a new command', {X: words(no='new {a}', bye='bye')})      # 3, its program comes in 4
        self.commit('R3: the command', {'src/brickyard/x.py': '1'})
        self.assertEqual(self.versions(key), [[4, 'new {a}'], [0, 'older {a}']])
        self.commit('R4: words', {X: words(no='newer {a}', bye='bye')})                     # 5: no higher than before
        self.assertEqual(self.versions(key), [[4, 'newer {a}'], [0, 'older {a}']])
        self.commit('R5: a value', {'src/brickyard/x.py': '2'})                             # 6
        self.commit('R6: words that ask for it', {X: words(no='newer {a} {b}')})            # 7, and `bye` goes
        self.assertEqual(self.versions(key)[0], [7, 'newer {a} {b}'])
        self.assertEqual(self.versions('brickyard/x.prompts.md#bye'), [[7, None], [0, 'bye']])
        got = pp.build(self.repo)
        self.assertEqual((got['number'], got['oldest'], got['numbers'][got['commit']]), (7, 1, 7))

    def test_a_rule_with_a_new_key_needs_the_program_of_that_day(self):
        self.commit('R2: words', {RULE: rule('go now')})
        self.commit('R3: words', {RULE: rule('go now', 'elsewhere: there\n')})
        self.assertEqual([n for n, _ in self.versions('brickyard/actionrules/jit/go/RULE.md')], [3, 0])

    def test_numbers_grow_over_a_merge_commit(self):
        self.git('checkout', '-q', '-b', 'side')
        for n in range(3):
            self.commit(f'R{n}: s', {f's{n}': 'x'})
        self.git('checkout', '-q', 'master')
        own = self.commit('R9: m', {'m': 'x'})
        self.git('merge', '-q', '--no-ff', '--no-edit', 'side')
        got = pp.build(self.repo)
        self.assertEqual((got['number'], got['numbers'][own]), (6, 2))

    def test_a_commit_before_the_prompts_had_a_folder_is_refused(self):
        self.git('rm', '-rq', 'prompts')
        self.git('commit', '-qm', 'gone')
        self.assertRaisesRegex(pp.PackError, 'no prompts/brickyard', pp.build, self.repo)


class Read(Repo):
    def test_a_process_gets_what_its_program_can_do(self):
        old = self.git('rev-parse', 'HEAD')
        new = self.commit('R2: both', {'src/brickyard/x.py': '1', X: words(no='new {a}')})
        data = pp.build(self.repo)

        def said(program, loaded=()):
            mods = {str(n): types.SimpleNamespace(__file__=os.path.join(self.repo, *f.split('/'))) for n, f in enumerate(loaded)}
            with mock.patch.object(pp.sys, 'modules', mods):
                return {k: s.body for k, s in pp.Pack(data, self.repo, program).sections('brickyard/x.prompts.md').items()}
        self.assertEqual(said(new), {'no': 'new {a}'})
        self.assertEqual(said(old, ['src/brickyard/x.py']), {'no': 'old {a}', 'bye': 'bye'})
        self.assertEqual(said(old, ['src/brickyard/y.py']), {'no': 'new {a}'})          # it loaded none of what changed
        self.git('checkout', '-q', old)                                                  # the program is not on disk yet
        self.assertEqual(said(old, ['src/brickyard/y.py']), {'no': 'old {a}', 'bye': 'bye'})

    def test_new_words_with_no_restart(self):
        """The acceptance R18213-1, in one process: a new pack, and the next text and rule are the new ones; the program
        files did not move."""
        head = self.git('rev-parse', 'HEAD')
        with mock.patch.multiple(pp, ROOT=self.repo, PROGRAM=head, _NOW={}), \
                mock.patch.dict(os.environ), mock.patch.object(actionrules, '_HAVE', {'at': None, 'rules': None}):
            del os.environ['AB_PROMPTS']
            text = prompttext.texts(os.path.join(self.repo, 'src', 'brickyard', 'x.py'))
            self.assertEqual(text('no', a=1), 'old 1')                                   # no pack taken: the folder
            self.assertEqual(pp.take(self.repo), 1)
            self.assertIsNone(pp.take(self.repo))
            self.assertEqual((text('no', a=1), actionrules.RULES['go']['body']), ('old 1', 'go'))
            tip = self.commit('R2: words', {X: words(no='new {a}', bye='bye'), RULE: rule('go now')})
            self.git('checkout', '-q', head)
            self.assertEqual(text('no', a=1), 'old 1')
            self.assertEqual(pp.take(self.repo, tip), 2)
            self.assertEqual((text('no', a=1), actionrules.RULES['go']['body']), ('new 1', 'go now'))
            self.assertIsNone(pp.take(self.repo, head))                                  # never back to an older one
            # one that does not pass: the words in use stay
            bad = self.commit('R3: words', {RULE: rule('go', 'nokey: 1\n')})
            self.assertRaisesRegex(pp.PackError, 'nokey', pp.take, self.repo, bad)
            self.assertEqual(text('no', a=1), 'old 1' if pp.read(self.repo).number == 1 else 'new 1')
            with open(pp.stored(self.repo), 'w', encoding='utf-8') as fh:
                fh.write('{')
            self.assertEqual(text('no', a=1), 'new 1')

    def test_a_program_moved_by_hand_makes_its_pack(self):
        pp.take(self.repo)
        tip = self.commit('R2: both', {'src/brickyard/x.py': '1', X: words(no='new {a}')})
        with mock.patch.multiple(pp, ROOT=self.repo, PROGRAM=tip, _NOW={}), mock.patch.dict(os.environ):
            del os.environ['AB_PROMPTS']
            with mock.patch.object(pp.Pack, 'check'):
                self.assertEqual(pp.current().number, 2)
        self.assertEqual(pp.read(self.repo).number, 2)

    def test_nothing_to_read_says_what_is_missing(self):
        with mock.patch.multiple(pp, ROOT=self.tmp, _NOW={}), mock.patch.dict(os.environ):
            del os.environ['AB_PROMPTS']
            self.assertRaisesRegex(pp.PackError, 'git clone', pp.current)

    def test_head_is_read_without_git(self):
        tip = self.git('rev-parse', 'HEAD')
        wt = os.path.join(self.tmp, 'wt')
        self.git('worktree', 'add', '-q', '-b', 'b', wt)
        self.assertEqual([pp.head_sha(self.repo), pp.head_sha(wt)], [tip, tip])
        self.git('pack-refs', '--all')
        self.assertEqual([pp.head_sha(self.repo), pp.head_sha(wt)], [tip, tip])
        self.git('checkout', '-q', tip)
        self.assertEqual(pp.head_sha(self.repo), tip)


class Upstream(Repo):
    def test_a_public_clone_takes_the_newer_words_and_keeps_its_program(self):
        """After an instance started: the pack of the upstream branch; the files on disk do not move. A clone of a local
        repository does not ask (release.follow tells it)."""
        clone = os.path.join(self.tmp, 'clone')
        self.git('clone', '-q', self.repo, clone, at=self.tmp)
        head = self.git('rev-parse', 'HEAD')
        pp.take(clone)
        self.commit('R2: words', {X: words(no='new {a}', bye='bye')})
        with mock.patch.multiple(pp, ROOT=clone, PROGRAM=head, _NOW={}, _LOOKED={'t': None}), mock.patch.dict(os.environ):
            del os.environ['AB_PROMPTS']
            pp.look_upstream(wait=True)
            self.assertEqual(pp.read(clone).number, 1)
            pp._LOOKED['t'] = None
            self.git('remote', 'set-url', 'origin', 'file:///' + self.repo.replace(os.sep, '/').lstrip('/'), at=clone)
            pp.look_upstream(wait=True)
            self.assertIsNone(pp.look_upstream(wait=True))                              # a burst of starts: one look
        self.assertEqual((pp.read(clone).number, self.git('rev-parse', 'HEAD', at=clone)), (2, head))


class Run(Repo):
    def test_follow_takes_the_pack_before_the_program_moves(self):
        stable = os.path.join(self.tmp, 'stable')
        self.git('clone', '-q', self.repo, stable, at=self.tmp)
        cfg = os.path.join(self.tmp, 'config.toml')
        with open(cfg, 'w', encoding='utf-8') as fh:
            fh.write(f'[release]\npath = "{stable}"\npython = "{sys.executable}"\n'.replace('\\', '/'))
        tip = self.commit('R2: words', {X: words(no='new {a}', bye='bye')})
        got = release.follow(self.repo, 'master', cfg_path=cfg)
        self.assertEqual((got['status'], got['prompts'], pp.read(stable).data['commit']), ('moved', 2, tip))
        self.commit('R3: broken', {RULE: 'no front matter\n'})
        got = release.follow(self.repo, 'master', cfg_path=cfg)
        self.assertEqual(got['status'], 'prompts_failed')
        self.assertIn(got['status'], release.PROBLEMS)
        self.assertEqual((self.git('rev-parse', 'HEAD', at=stable), pp.read(stable).data['commit']), (tip, tip))


class ThisRepository(unittest.TestCase):
    def test_no_prompt_is_among_the_program(self):
        """R18217-1: the program holds none; every one is under prompts/."""
        left = [os.path.join(d, n) for top in ('src', 'adapters') for d, _, names in os.walk(os.path.join(ROOT, top))
                for n in names if n == 'RULE.md' or n.endswith(prompttext.EXT)]
        self.assertEqual(left, [])


if __name__ == '__main__':
    unittest.main()
