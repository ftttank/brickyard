"""R2006=A (R1886): the user's cross-family habits live in one [user] section of ~/.config/brickyard/config.toml
and every family's daemon puts them into the brief."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import userprefs  # noqa: E402
from brickyard.daemon import briefs  # noqa: E402

CMDS = {'ab': 'ab', 'handoff': 'hb'}


class UserPrefsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, 'config.toml')

    def env(self, text=None):
        if text is not None:
            with open(self.cfg, 'w', encoding='utf-8') as fh:
                fh.write(text)
        return mock.patch.dict(os.environ, {'AB_USER_CONFIG': self.cfg})

    def test_missing_file_keeps_the_old_text(self):
        with self.env():
            p = userprefs.load()
            self.assertEqual(p, userprefs.DEFAULTS)
            self.assertIn("in the item's language", userprefs.prefs_text())
            self.assertIn('not in a new .md file', userprefs.prefs_text())
            self.assertTrue(userprefs.prefs_text().endswith('unless a file is asked for.'))   # R13678: no style
            self.assertEqual(userprefs.ask_user_text(),
                             'it changes the goal or scope, widens permissions or touches hooks / home config, is '
                             'irreversible (deleting data or history, publishing, sending) or spends money')

    def test_section_values_reach_the_brief(self):
        with self.env('[user]\nlanguage = "zh"\nask_user_for = ["scope", "money"]\nstyle = "Be brief."\n'):
            self.assertIn('in Chinese, whatever', userprefs.prefs_text())
            self.assertIn('Be brief.', userprefs.prefs_text())
            b = briefs.peer_brief({}, CMDS, [], 'fam', 'fam', '/b', '/plan')
            self.assertIn('Only these go to the user first (R1446', b)
            self.assertIn('it changes the goal or scope or spends money: post the options', b)
            self.assertNotIn('widens permissions', b)

    def test_old_default_style_counts_as_empty(self):
        """R13678: the old built-in style sentence moved into the principle skills; a file still holding it (even
        re-wrapped) is read as no extra notes, so the brief does not say it twice."""
        old = ('Write the answer itself to the user, in plain words, not just a pointer;  do not ask the user '
               'technical details: decide them yourself and write the reason.')
        with self.env(f'[user]\nstyle = "{old}"\n'):
            self.assertEqual(userprefs.load()['style'], '')
            self.assertNotIn('technical details', userprefs.prefs_text())

    def test_broken_file_or_bad_types_fall_back(self):
        with self.env('[user\nlanguage = '):
            self.assertEqual(userprefs.load(), userprefs.DEFAULTS)
        with self.env('[user]\nlanguage = 3\nask_user_for = "money"\nexplain_in = "file"\n'):
            p = userprefs.load()
            self.assertEqual(p['language'], 'item')
            self.assertEqual(p['ask_user_for'], userprefs.DEFAULTS['ask_user_for'])
            self.assertIn('may go in a file', userprefs.prefs_text(p))

    def test_principles_no_longer_reach_the_brief(self):
        """R2472: neither an old `[user] principles` line nor a task_plan.md `## Principles` goes into a brief."""
        plan = os.path.join(self.tmp.name, 'plan')
        os.makedirs(plan)
        with open(os.path.join(plan, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write('# Task Plan: fam\n\n## Principles\n- family line\n\n## Goal\n- x\n')
        with self.env('[user]\nprinciples = ["global line"]\n'):
            self.assertNotIn('principles', userprefs.load())
            for b in (briefs.peer_brief({}, CMDS, [], 'fam', 'fam', '/b', plan),
                      briefs.start_brief({}, CMDS, [], 'fam', 'fam', '/b', plan, False)):
                for s in ('global line', 'family line', 'Judge by these principles'):
                    self.assertNotIn(s, b)

    def test_other_sections_do_not_leak(self):
        with self.env('instance_env = "X"\n[other]\nlanguage = "en"\n'):
            self.assertEqual(userprefs.load()['language'], 'item')

    def test_with_values_keeps_other_lines(self):
        """R13679: the form's values land in [user] only; other sections, comments and keys stay as they were."""
        t = 'instance_cmd = "x"\n[user]\n# c\nlanguage = "item"\nask_user_for = ["scope"]\n\n[other]\nstyle = "o"\n'
        new = userprefs.with_values(t, {'language': 'zh', 'style': 'Be "brief"\nplease', 'explain_in': ''})
        self.assertEqual(new, 'instance_cmd = "x"\n[user]\n# c\nlanguage = "zh"\nask_user_for = ["scope"]\n'
                              'style = "Be \\"brief\\"\\nplease"\n\n[other]\nstyle = "o"\n')
        import tomllib
        self.assertEqual(tomllib.loads(new)['user']['style'], 'Be "brief"\nplease')
        # no [user] section: appended; an empty value drops the key
        self.assertEqual(userprefs.with_values('a = 1\n', {'language': 'en'}), 'a = 1\n\n[user]\nlanguage = "en"\n')
        self.assertEqual(userprefs.with_values(new, {'style': ''}).count('style ='), 1)


if __name__ == '__main__':
    unittest.main()
