"""R3386: a note appended to a finished card the user already read (a late child result, another family's
reply) makes the card unread again; a note the user wrote does not."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard.board import Board  # noqa: E402
from test_board import Clock  # noqa: E402


class NoteUnreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.b = Board(os.path.join(self.tmp.name, '_board'), clock=self.clock)
        self.rid = self.b.post('request', 'w', 'user', 'ask other family')['id']
        self.b.claim(self.rid, 'w', 'i1')
        self.b.done(self.rid, 'i1', 'handed to other:R1')
        self.b.read(self.rid, 'user')

    def tearDown(self):
        self.tmp.cleanup()

    def unread(self):
        from brickyard.ui import views
        snap = views.Snapshot(self.tmp.name, now=self.clock.t)
        return next(c for c in views.tasks(snap)['tasks'] if c['id'] == self.rid)['unread']

    def test_read_card_is_not_unread(self):
        self.assertFalse(self.unread())

    def test_other_family_reply_makes_it_unread(self):
        self.b.note(self.rid, 'result of other:R1: fixed', by='other', child='other:R1')
        self.assertFalse('user' in self.b.fold()[self.rid]['readers'])
        self.assertTrue(self.unread())
        self.b.read(self.rid, 'user')
        self.assertFalse(self.unread())

    def test_user_note_keeps_it_read(self):
        self.b.note(self.rid, 'thanks', by='user', instance='ui')
        self.assertIn('user', self.b.fold()[self.rid]['readers'])

    def test_note_before_done_does_not_touch_readers(self):
        rid = self.b.post('request', 'w', 'user', 'other')['id']
        self.b.claim(rid, 'w', 'i2')
        self.b.note(rid, 'working', by='w', instance='i2')
        self.b.done(rid, 'i2', 'ok')
        self.b.read(rid, 'user')
        self.assertIn('user', self.b.fold()[rid]['readers'])


if __name__ == '__main__':
    unittest.main()
