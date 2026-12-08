"""R9045-4: `ab` on a member's machine (AB_REMOTE): show / post / done over the host's /api/member/*, knowledge
read from the member's clone, no local board folder."""
import contextlib
import io
import json
import os
import subprocess
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import cli, members, memberwork, remote  # noqa: E402
from test_ui import ServerBase  # noqa: E402

FWD = {'X-Forwarded-For': '203.0.113.9'}
ENTRY = """---
title: Widget calibration drift on the frobnicator
keywords: [widget, calibration, frobnicator, drift]
---
The frobnicator's widget calibration drifts after a restart.
"""


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True, text=True)
    return subprocess.run(['git', '-C', cwd, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()


class RemoteAbTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        members.enable(self.fdir)
        self.member = os.path.join(self.tmp.name, 'member')       # the member's machine: no board folder
        self.clone = os.path.join(self.member, 'clone')
        # R11202: knowledge comes from the clone of the knowledge repository, never the code clone's .brickyard
        self.kclone = os.path.join(self.member, 'knowledge-repo')
        os.makedirs(os.path.join(self.kclone, 'knowledge'))
        with open(os.path.join(self.kclone, 'knowledge', 'widget-drift.md'), 'w', encoding='utf-8') as fh:
            fh.write(ENTRY)
        os.makedirs(os.path.join(self.clone, '.brickyard', 'knowledge'))
        with open(os.path.join(self.clone, '.brickyard', 'knowledge', 'stale-copy.md'), 'w', encoding='utf-8') as fh:
            fh.write(ENTRY.replace('widget', 'gadget'))
        self.cfg = {'url': self.c.base, 'family': os.path.basename(self.fdir), 'token': self.tok,
                    'instance': 'run1', 'clone': self.clone, 'knowledge': self.kclone, 'headers': FWD}
        self.write_cfg()
        env = mock.patch.dict(os.environ, {remote.ENV: self.cfg_path})
        env.start()
        self.addCleanup(env.stop)

    def write_cfg(self, **more):
        self.cfg.update(more)
        self.cfg_path = os.path.join(self.member, 'remote.json')
        with open(self.cfg_path, 'w', encoding='utf-8') as fh:
            json.dump(self.cfg, fh)
        remote._CFG_MEMO.clear()

    def ab(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(['--board', os.path.join(self.member, 'nowhere', '_board'), '--as', 'scripts', *argv])
        return rc, out.getvalue(), err.getvalue()

    def claimed_card(self, title='calibrate the frobnicator widget', body=''):
        cid = self.board.post('request', 'scripts', 'user', title, body)['id']
        memberwork.assign(self.fdir, cid, 'alice')
        memberwork.claim(self.fdir, 'alice', cid, 'run1')
        return cid

    def fields(self, **f):
        data = dict({'conclusion': 'did it', 'explain': 'all fine', 'basis': [{'fact': 'none (test)', 'from': 'none'}],
                     'knowledge': 'none'}, **f)
        p = os.path.join(self.member, 'fields.json')
        with open(p, 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
        return p

    def test_show_reads_the_card_over_the_api_without_host_paths(self):
        cid = self.claimed_card(body='see C:\\Users\\owner\\secret\\plan.md and /home/owner/x.txt')
        rc, out, err = self.ab('show', cid)
        self.assertEqual(rc, 0, err)
        self.assertIn('calibrate the frobnicator widget', out)
        self.assertNotIn('owner', out)
        self.assertIn(memberwork.HOST_PATH, out)
        self.assertFalse(os.path.exists(os.path.join(self.member, 'nowhere')))     # no local board made

    def test_post_goes_to_the_host_assigned_to_the_member(self):
        cid = self.claimed_card()
        rc, out, err = self.ab('post', '--to', 'scripts', '--parent', cid, '--title', 'a part', '--body', 'x')
        self.assertEqual(rc, 0, err)
        it = self.items()[out.strip()]
        self.assertEqual((it['parent'], it['assignee'], it['from']), (cid, 'alice', 'scripts'))

    def test_done_hands_in_fields_and_pushes_the_card_branch(self):
        origin = os.path.join(self.tmp.name, 'origin.git')
        subprocess.run(['git', 'init', '--bare', '-b', 'master', origin], check=True, capture_output=True)
        wt = os.path.join(self.member, 'wt')
        subprocess.run(['git', 'clone', origin, wt], check=True, capture_output=True)
        git(wt, 'config', 'user.email', 't@example.com')
        git(wt, 'config', 'user.name', 't')
        with open(os.path.join(wt, 'a.txt'), 'w') as fh:
            fh.write('a\n')
        git(wt, 'add', 'a.txt')
        git(wt, 'commit', '-m', 'base')
        git(wt, 'push', 'origin', 'HEAD:master')
        git(wt, 'fetch', 'origin')
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        # R9181: a hand-in with a branch needs the workload's code repo on the host (memberwork.merge_record)
        repo = os.path.join(self.tmp.name, 'repo').replace('\\', '/')
        write_policy(self.fdir, dict(read_policy_raw(self.fdir), worktrees={'scripts': {'repo': repo}}))
        cid = self.claimed_card()
        with open(os.path.join(wt, 'a.txt'), 'w') as fh:
            fh.write('b\n')
        git(wt, 'add', 'a.txt')
        sha = git(wt, 'commit', '-m', f'{cid}: change a')
        self.write_cfg(worktree=wt)
        rc, out, err = self.ab('done', cid, '--fields-file', self.fields())
        self.assertEqual(rc, 0, err)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        self.assertEqual(it['fields']['conclusion'], 'did it')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertIn('merge', it, it)
        self.assertEqual((it['merge']['state'], it['merge']['branch'], it['merge']['shas']),
                         ('pending', f'ab/{cid}', [sha]))      # a fields hand-in also awaits the merge queue
        heads = subprocess.run(['git', '-C', origin, 'for-each-ref', '--format=%(refname) %(objectname)'],
                               capture_output=True, text=True).stdout
        self.assertIn(f'refs/heads/ab/{cid} {sha}', heads)
        self.assertNotIn(sha, [ln.split()[1] for ln in heads.splitlines() if ln.startswith('refs/heads/master')])

    def test_done_checks_knowledge_against_the_clone(self):
        cid = self.claimed_card()
        rc, out, err = self.ab('done', cid, '--fields-file', self.fields(knowledge='no-such-entry'))
        self.assertEqual(rc, 2)
        self.assertIn('knowledge names no entry', err)
        self.assertEqual(self.items()[cid]['state'], 'claimed')
        rc, out, err = self.ab('done', cid, '--fields-file', self.fields(knowledge='stale-copy'))
        self.assertEqual(rc, 2)                       # R11202: an entry only in the code clone does not count
        rc, out, err = self.ab('done', cid, '--fields-file', self.fields(knowledge='widget-drift'))
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.items()[cid]['fields']['knowledge'], 'widget-drift')

    def test_done_refuses_code_names_in_explain(self):
        cid = self.claimed_card()
        rc, out, err = self.ab('done', cid, '--fields-file', self.fields(explain='changed remote_home() in remote.py'))
        self.assertEqual(rc, 2)
        self.assertIn('basis[].from or changes', err)

    def test_knowledge_reads_the_clone(self):
        rc, out, err = self.ab('plan', 'knowledge', 'list', os.path.join(self.member, 'owner-plan-not-here'))
        self.assertEqual(rc, 0, err)
        self.assertIn('widget-drift.md', out)
        self.assertNotIn('stale-copy.md', out)       # R11202: not from the code clone
        cid = self.claimed_card()
        rc, out, err = self.ab('plan', 'knowledge', 'near', 'x', cid, '--text', 'widget calibration drift')
        self.assertEqual(rc, 0, err)
        self.assertIn('widget-drift.md', out)

    def test_brief_hints_are_matched_on_the_member_machine(self):
        cid = self.claimed_card(title='widget calibration drift on the frobnicator after restart')
        pre = remote.preclaim(remote.config(), cid)
        self.assertEqual(pre['id'], cid)
        self.assertIn('widget-drift.md', [n for n, _t in pre['hints'] + pre['more']])
        self.assertTrue(any('frobnicator' in ln for ln in pre['lines']))

    def test_other_board_commands_are_refused(self):
        for argv in (('list',), ('claim', 'R1'), ('wait', 'R1', '--on', 'children')):
            rc, out, err = self.ab(*argv)
            self.assertEqual(rc, 2, argv)
            self.assertIn("not available on a member's machine", err)

    def test_host_unreachable_is_said(self):
        self.write_cfg(url='http://127.0.0.1:9')
        rc, out, err = self.ab('show', 'R1')
        self.assertEqual(rc, 5)
        self.assertIn('cannot reach the host board', err)

    def test_api_version_mismatch_is_refused(self):
        # a runner of api 1 (before show / fields) is told both numbers instead of misreading a reply
        code, res = self.c.post('/api/member/show', {'api': 1, 'id': 'R1'},
                                headers=dict(FWD, Authorization='Bearer ' + self.tok))[:2]
        self.assertEqual(code, 409, res)
        self.assertIn(f'api {memberwork.API_VERSION}', res['error'])
