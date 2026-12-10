"""R12974: no commit that would go up holds a forbidden word, as an ordinary test.

The commits of this checkout the remote branch does not have yet (the range the push thread scans before a push)
are scanned with the push thread's own scan (mergequeue.unpushed_scan: push_guard.json's forbidden words, the home
folder, git user.email). A hit fails here, so the merge train sends the branch that brought it back to its card
like any failing test, instead of landing it on base and stopping every push after it.

Where push_guard.json is comes from BRICKYARD_GUARD_DIR / BRICKYARD_GUARD_BASE (the merge train sets them; a
worker's run gets them from its AB_* vars in conftest.py). Without them (a clone elsewhere, CI: the list is
private and stays on the host), or with no fetched remote branch, the test skips."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from brickyard.daemon import mergequeue, worktrees  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CommitPrivacy(unittest.TestCase):

    def test_unpushed_commits_hold_no_forbidden_word(self):
        plan = os.environ.get(mergequeue.GUARD_DIR_ENV)
        if not plan or not os.path.isdir(plan):
            self.skipTest('no plan folder with push_guard.json here (the list is private to the host)')
        if not os.path.exists(os.path.join(REPO, '.git')):
            self.skipTest('not a git checkout')
        base = os.environ.get(mergequeue.GUARD_BASE_ENV) or 'master'
        hits, err, skip = mergequeue.unpushed_scan(worktrees.git, REPO, plan, base)
        if skip:
            self.skipTest(skip)
        self.assertEqual(err, '', f'the privacy scan could not run: {err}')
        self.assertEqual(hits, [], 'commits not pushed yet hold a forbidden word or a private string '
                         f'({mergequeue.PUSH_GUARD}); rewrite those commits:\n  ' + '\n  '.join(hits))


if __name__ == '__main__':
    unittest.main()
