"""`ab list --type`: the /unblock skill lists only the hand-overs a headless instance could not do itself."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard import cli  # noqa: E402
from brickyard.board import Board  # noqa: E402


class ListTypeTest(unittest.TestCase):
    def test_type_filter(self):
        with tempfile.TemporaryDirectory() as root:
            bdir = os.path.join(root, '_board')
            b = Board(bdir)
            b.ensure()
            b.post('request', 'user', 'w', 'Pick A or B?', '', [], [], 'i1', False, None)
            b.post('request', 'user', 'w', 'Run: Remove-Item x', 'denied by classifier', [], [], 'i1', False,
                   'unblock')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = cli.main(['--board', bdir, '--json', 'list', '--type', 'unblock'])
            self.assertEqual(rc, 0)
            sel = json.loads(out.getvalue())
            self.assertEqual([i['title'] for i in sel], ['Run: Remove-Item x'])


if __name__ == '__main__':
    unittest.main()
