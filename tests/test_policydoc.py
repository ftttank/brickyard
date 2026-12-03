"""R7222 (user answer R7185=A): the settings table in docs/daemon.md is made from daemon/policy.py only."""
import os
import tempfile
import unittest

from brickyard.daemon import policy as P
from brickyard.daemon import policydoc


class PolicyDocTest(unittest.TestCase):
    def test_docs_table_matches_policy_py(self):
        with open(policydoc.DOC, encoding='utf-8', newline='') as fh:
            text = fh.read()
        self.assertEqual(text, policydoc.render(text),
                         f'docs/daemon.md settings table differs from src/brickyard/daemon/policy.py: '
                         f'run `{policydoc.CMD}` (edit a setting\'s text in policy.py only)')

    def test_every_key_has_a_row(self):
        t = policydoc.table()
        for k in list(P.DEFAULT_POLICY) + list(P.REMOVED_DOC):
            self.assertIn(f'`{k}` |', t)
        self.assertEqual(set(P.FILE_ONLY_DOC), set(P.PANEL_HIDDEN))
        self.assertEqual(set(P.REMOVED_DOC) & set(P.DEFAULT_POLICY), set())

    def test_only_the_marked_part_is_rewritten(self):
        doc = 'intro | kept\n<!-- policy-table -->\n| old | row |\n<!-- /policy-table -->\nafter\n'
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'daemon.md')
            with open(p, 'w', encoding='utf-8', newline='') as fh:
                fh.write(doc)
            self.assertEqual(policydoc.main(['--doc', p, '--check']), 1)
            self.assertEqual(policydoc.main(['--doc', p]), 0)
            with open(p, encoding='utf-8', newline='') as fh:
                new = fh.read()
            self.assertTrue(new.startswith('intro | kept\n' + policydoc.BEGIN + '\n| Key |'))
            self.assertTrue(new.endswith('\n' + policydoc.END + '\nafter\n'))
            self.assertNotIn('| old | row |', new)
            self.assertEqual(policydoc.main(['--doc', p, '--check']), 0)

    def test_crlf_checkout_stays_crlf(self):
        # R7366: with core.autocrlf=true the checked-out docs/daemon.md has CRLF; an up-to-date table must match
        lf = 'intro\n<!-- policy-table -->\n<!-- /policy-table -->\nafter\n'
        crlf = policydoc.render(lf).replace('\n', '\r\n')
        self.assertEqual(policydoc.render(crlf), crlf)

    def test_no_markers_is_an_error(self):
        with self.assertRaises(ValueError):
            policydoc.render('no table here\n')


if __name__ == '__main__':
    unittest.main()
