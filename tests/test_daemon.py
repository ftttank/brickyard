"""Daemon (§7d kubelet) + Claude runtime adapter. Zero tokens: FakeRuntime, temp dirs, a fixed clock,
canned CLI output. No agent process is ever started.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SRC = os.path.join(REPO, 'src')
ADAPTER = os.path.join(REPO, 'adapters', 'claude_code')
sys.path.insert(0, SRC)
sys.path.insert(0, ADAPTER)

from brickyard import handoff, itemview  # noqa: E402
from brickyard.board import Board, Conflict  # noqa: E402
from brickyard.control.common import read_json, read_jsonl  # noqa: E402
from brickyard.control.reconcile import decide  # noqa: E402
from brickyard.control.status import read_statuses, write_status  # noqa: E402
from brickyard.daemon import load_policy, tick  # noqa: E402
from brickyard.daemon.core import _looks_like_question, _reply_hint, _unpicked, summary  # noqa: E402
from brickyard.daemon.registry import (Registry, day_of, merge_plan_windows, plan_usage_current,  # noqa: E402
                                        plan_windows_text)
from brickyard.runtime import FakeRuntime, load_runtime  # noqa: E402
from polfile import write_policy as write_family_policy  # noqa: E402

T0 = 1_800_000_000.0
M = 60.0

SPEC = """# fam

## Workloads
| Workload | Kind | Executor | Desired | Max | Owns | Notes |
|---|---|---|---|---|---|---|
{rows}
"""


def spec(*rows):
    return SPEC.format(rows='\n'.join(rows))


class Base(unittest.TestCase):
    rows = ('| scripts | long | ai | running | 1 | | |',)
    policy = {'max_total': 3, 'usd_per_day': 10.0}
    backlog = ()      # workloads that get one ready item posted at set-up (one start each)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, 'proj')
        self.fam = os.path.join(self.root, '.planning', 'fam')
        os.makedirs(self.fam)
        os.makedirs(os.path.join(self.root, '.planning', 'fam--scripts'))
        self.write_spec(*self.rows)
        self.write_policy(**self.policy)
        self.board = Board(os.path.join(self.fam, '_board'), clock=lambda: self.now)
        self.board.ensure()
        self.now = T0
        self.rt = FakeRuntime()
        claim = self.board.claim

        def claim_again(item_id, by, instance, *a, **kw):   # R7216: the daemon claimed it for that instance
            it = self.board.fold().get(item_id) or {}       # already (preclaim): tests playing the worker's
            if instance and it.get('state') == 'claimed' and it.get('instance') == instance:   # own claim
                return it
            return claim(item_id, by, instance, *a, **kw)
        self.board.claim = claim_again
        for wl in self.backlog:    # R7216: an instance starts only with an item to claim
            self.board.post('request', wl, 'user', f'work for {wl}')

    def tearDown(self):
        self.tmp.cleanup()

    def write_spec(self, *rows):
        with open(os.path.join(self.fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(spec(*rows))

    def write_policy(self, **kw):
        # most tests exercise other mechanics with Desired as a warm instance count; PeerTests turn R345 on.
        kw = dict({'scale_by_backlog': False}, **kw)
        write_family_policy(self.fam, kw)

    def hold(self, inst, wl='scripts', **kw):
        """R5253: one task per instance is fixed, so only an instance whose turn ends holding a claim stays idle.
        Tests of other mechanics on an idle instance give it an item to hold first -> that item's id."""
        rid = self.board.post('request', wl, 'user', f'held by {inst}')['id']
        self.board.claim(rid, wl, inst, **kw)
        return rid

    def tick(self, advance=M, rt=None, dry_run=False):
        self.now += advance
        return tick(self.fam, rt or self.rt, now=self.now, dry_run=dry_run)

    def reg(self):
        return Registry(self.fam)

    def decisions(self):
        return read_jsonl(os.path.join(self.fam, '_board', 'decisions.jsonl'))

    def proposals(self):
        return {p['id']: p for p in read_json(os.path.join(self.fam, '_board', 'proposals.json'), {})['proposals']}

    def kinds(self, acts):
        return [a['action'] for a in acts]


class HostRunTests(Base):
    """R16744 (R16102-1, R16155-1): a member's cards worked by this computer, with that member's rights only."""
    rows = ('| scripts | long | ai | running | 4 | | |',)
    policy = {'max_total': 4, 'usd_per_day': 10.0, 'max_concurrent_turns': 4, 'scale_by_backlog': True}

    def setUp(self):
        super().setUp()
        from brickyard import members
        self.members = members
        for n in ('alice', 'bob'):
            members.add(self.fam, n)

    def set(self, name, key, value=True):
        self.members.set_setting(self.fam, name, key, value)

    def card(self, member=None, title='do it', **kw):
        """As the console posts it (actions.submit)."""
        return self.board.post('request', 'scripts', 'user', title, 'the ask', instance='ui', assignee=member,
                               trigger={'member': member} if member else None, **kw)['id']

    def state(self, cid):
        return self.board.fold()[cid]['state']

    def env_of(self, cid):
        inst = self.board.fold()[cid]['instance']
        return next(c['env'] for c in self.rt.calls if c.get('instance') == inst and c.get('env'))

    def ab(self, cid, *args):
        """`ab <args>` as the instance that holds `cid` runs it -> (exit code, output)."""
        import contextlib
        import io
        from brickyard import cli
        env = self.env_of(cid)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, dict(env, AB_NOW=str(self.now))), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                rc = cli.main(['--board', self.board.root, '--as', 'scripts', '--instance', env['AB_INSTANCE'],
                               *args])
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue() + err.getvalue()

    def test_only_cards_posted_while_the_switch_is_on_run_here(self):
        before = self.card('alice')
        self.tick()
        self.assertEqual(self.state(before), 'open')
        self.set('alice', 'host_runs')
        after, bobs = self.card('alice', modify=True), self.card('bob')
        self.tick()
        self.assertEqual([self.state(c) for c in (before, after, bobs)], ['open', 'claimed', 'open'])
        self.assertEqual(self.board.fold()[after]['assignee'], 'alice')      # still hers
        self.assertIs(self.board.fold()[after]['modify'], False)             # host_runs alone allows no code
        self.set('alice', 'host_runs', False)
        last = self.card('alice')
        self.tick()
        self.assertEqual([self.state(c) for c in (after, last)], ['claimed', 'open'])     # the started one goes on
        self.assertFalse(self.board.fold()[last].get('host_run'))

    def test_a_card_not_started_goes_back_when_the_switch_or_the_member_goes(self):
        self.set('alice', 'host_runs')
        self.set('bob', 'host_runs')
        a, b = self.card('alice'), self.card('bob')
        self.set('alice', 'host_runs', False)
        self.members.revoke(self.fam, 'bob')
        acts = self.tick()
        self.assertEqual(sorted(x['item'] for x in acts if x['action'] == 'host_off'), sorted([a, b]))
        self.assertNotIn('start', self.kinds(acts))
        items = self.board.fold()
        self.assertEqual([(items[c]['state'], items[c]['assignee'], bool(items[c].get('host_run'))) for c in (a, b)],
                         [('open', 'alice', False), ('open', 'bob', False)])
        from brickyard.ui import views
        q = views.queue_lines(views.Snapshot(self.fam, self.now))
        self.assertIn('no longer a member', q[b]['stuck'])

    def test_its_instance_has_the_members_rights_not_the_owners(self):
        self.set('alice', 'host_runs')
        self.set('bob', 'host_runs')
        own, mine, bobs = self.card(title='the owner\'s'), self.card('alice'), self.card('bob')
        self.tick()
        self.assertNotIn('AB_HOSTRUN', self.env_of(own))
        self.assertIn('AB_HOSTRUN', self.env_of(mine))
        self.assertNotEqual(self.env_of(mine)['AB_HOSTRUN'], self.env_of(bobs)['AB_HOSTRUN'])
        self.assertIn('written by alice', next(c['brief'] for c in self.rt.calls
                                               if c.get('instance') == self.board.fold()[mine]['instance']))
        rc, out = self.ab(mine, 'show', mine)
        self.assertEqual(rc, 0, out)
        for other in (own, bobs):
            for cmd in (('show', other), ('note', other, 'hi'), ('cancel', other),
                        ('post', '--to', 'scripts', '--title', 't', '--ref', other, '--body', 'b'),
                        ('post', '--to', 'scripts', '--title', 't', '--parent', other, '--body', 'b')):
                rc, out = self.ab(mine, *cmd)
                self.assertNotEqual(rc, 0, (cmd, out))
        rc, out = self.ab(mine, 'list', '--state', 'all')
        self.assertIn(mine, out)
        self.assertNotIn(own, out)
        with mock.patch.dict(os.environ, self.env_of(mine)):
            from brickyard import boardclient, hostrun
            with self.assertRaises(hostrun.HostRunError):        # another family's board
                boardclient.open_board(os.path.join(self.root, '.planning', 'other', '_board')).fold()
            for method, args in (('grant', (mine, 'x')), ('assign', (mine, None, 'x')), ('compact', ()), ('scan', ())):
                with self.assertRaises(hostrun.HostRunError):
                    boardclient.call(self.board.root, method, *args)
            with self.assertRaises(self.members.MemberError):
                self.members.owner_token(self.fam)

    def test_what_it_posts_is_the_members_and_questions_find_who_decides(self):
        self.set('alice', 'host_runs')
        mine = self.card('alice')
        self.tick()
        rc, out = self.ab(mine, 'post', '--to', 'scripts', '--title', 'a part', '--body', 'b', '--parent', mine)
        self.assertEqual(rc, 0, out)
        sub = self.board.fold()[out.split()[0]]
        self.assertEqual((sub['assignee'], sub['host_run'], sub['modify']), ('alice', True, False))
        asks = {}
        for flag in ((), ('--ask-owner',), ('--needs-changes',)):
            rc, out = self.ab(mine, 'post', '--to', 'user', '--title', f'q{flag}', '--body', 'b', '--parent', mine,
                              *flag)
            self.assertEqual(rc, 0, out)
            asks[flag] = self.board.fold()[out.split()[0]]
        self.assertEqual([q['asks'] for q in asks.values()], ['alice', '@owner', '@owner'])
        from brickyard.ui import actions, views
        for flag, who in ((('--ask-owner',), 'alice'), ((), 'bob')):
            with self.assertRaisesRegex(actions.UsageError, 'not for you to answer'):
                actions.answer(self.fam, asks[flag]['id'], 'yes', self.now, trigger={'member': who})
        snap = views.Snapshot(self.fam, self.now)

        def waiting(reader):
            return next(c for c in views.tasks(snap, reader=reader)['tasks'] if c['id'] == mine)['open_questions']
        self.assertEqual((waiting('user'), waiting('member:alice')), (2, 1))

    def test_code_needs_its_own_switch(self):
        """The two switches are independent: run here x may contribute code."""
        self.set('alice', 'host_runs')
        self.set('alice', 'can_code')
        self.set('bob', 'host_runs')
        a, b = self.card('alice', modify=True), self.card('bob', modify=True)
        self.assertEqual([self.board.fold()[c]['modify'] for c in (a, b)], [True, False])
        self.tick()
        self.assertNotIn('AB_MODIFY', self.env_of(a))
        self.assertEqual(self.env_of(b)['AB_MODIFY'], 'no')

    def test_its_credential_ends_with_the_instance(self):
        from brickyard import hostrun
        self.set('alice', 'host_runs')
        mine = self.card('alice')
        self.tick()
        path = self.env_of(mine)['AB_HOSTRUN']
        with open(path, encoding='utf-8') as fh:
            tok = json.load(fh)['token']
        self.assertEqual(hostrun.identify(self.fam, tok)['member'], 'alice')
        self.assertIsNone(self.members.check(self.fam, tok))
        inst = self.board.fold()[mine]['instance']
        self.board.done(mine, inst, 'made')
        self.rt.finish(inst)
        self.tick()
        self.tick()
        self.assertIsNone(hostrun.identify(self.fam, tok))


class StaleGiveBackTests(Base):
    def test_approved_stale_with_no_instance_gives_the_card_back(self):
        # R11199 (R11148 fix A): R630 sat held 'no daemon instance to point at it' after the user approved
        rid = self.hold('ghost')
        write_status(self.fam, 'scripts', 'ghost', 'running', now=self.now)
        self.now += 3600
        self.tick()
        self.assertIn('approve to put', self.reg().data['held'][f'stale:{rid}']['reason'])
        self.assertEqual(self.board.fold()[rid]['instance'], 'ghost')
        decide(self.fam, f'stale:{rid}', 'approve', by='user', now=self.now)
        self.tick()
        it = self.board.fold()[rid]
        self.assertNotEqual(it.get('instance'), 'ghost')
        self.assertTrue(any('ghost 失联' in n['text'] for n in it['notes']))

    def test_stale_never_points_an_idle_instance_at_the_card(self):
        # R13913: one card per instance: an idle daemon instance holds its own card, so a stale card is not handed
        # to it (`claim --steal`); it is held for the user, and on approval goes back to the queue
        self.board.post('request', 'scripts', 'user', 'own card')
        self.tick()
        inst = self.rt.started()[0]['instance']
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().instances[inst]['state'], 'active')   # idle, holding its own card
        rid = self.hold('ghost')
        write_status(self.fam, 'scripts', 'ghost', 'running', now=self.now)
        self.now += 3600
        self.tick()
        self.assertEqual(self.rt.sent(inst), [])
        self.assertIn(f'stale:{rid}', self.reg().data['held'])
        decide(self.fam, f'stale:{rid}', 'approve', by='user', now=self.now)
        self.tick()
        self.assertNotEqual(self.board.fold()[rid].get('instance'), 'ghost')


class NoBoardServiceTests(Base):
    backlog = ('scripts',)

    def test_no_board_service_skips_the_round_and_logs_it(self):
        """R14986: reconcile reads the board through its service only; with none the tick skips that round (logged,
        nothing started), and the next tick with the service goes on. R14985: the tick's own board read (owner_port)
        meets the missing service first, so the round stops there (board_service_wait) before reconcile."""
        with mock.patch.dict(os.environ, {'AB_BOARD_TRANSPORT': ''}):
            acts = self.tick()
        self.assertEqual(self.kinds(acts), ['board_service_wait'])
        self.assertIn('no board service recorded', acts[0]['reason'])
        self.assertEqual(self.rt.started(), [])
        self.assertIn('start', self.kinds(self.tick()))


class PolicyTests(Base):
    backlog = ('scripts',)
    def test_in_policy_start_is_auto_approved_and_actuated(self):
        acts = self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        call = self.rt.started()[0]
        self.assertEqual(call['workload'], 'scripts')
        self.assertEqual(call['name'], 'fam/scripts#1')
        self.assertEqual(call['env']['AB_INSTANCE'], call['instance'])
        self.assertEqual(call['env']['AB_WORKLOAD'], 'scripts')
        self.assertEqual(os.path.normcase(call['env']['AB_PLAN_DIR']),
                         os.path.normcase(os.path.join(self.root, '.planning', 'fam--scripts')))
        self.assertEqual(os.path.normcase(call['workdir']), os.path.normcase(self.root))
        self.assertIn('instance of the workload `scripts`', call['brief'])
        self.assertIn('started by the brickyard daemon for one card.', call['brief'])   # R13880
        self.assertIn('One item per instance', call['brief'])   # R16035: when it ends is said once, there
        self.assertIn('Never start, stop, resume or message other sessions', call['brief'])
        # R585: the policy's class and the user's list say it once (R6228: the short bracket)
        self.assertIn('is irreversible (merging to a shared main branch, and what your system prompt', call['brief'])
        dec = self.decisions()
        self.assertEqual([(d['id'], d['decision'], d['by']) for d in dec], [('start:scripts', 'approve', 'policy')])
        self.assertIn('approve', self.kinds(acts))
        self.assertIn('start', self.kinds(acts))
        # the daemon reports status for its instance, so the next reconcile sees it live and the proposal clears
        st = read_statuses(self.fam)
        self.assertEqual([(s['workload'], s['instance'], s['state']) for s in st],
                         [('scripts', call['instance'], 'running')])
        self.assertNotIn('start:scripts', self.proposals())

    def test_out_of_policy_is_left_for_the_user_then_actuated_on_approval(self):
        self.write_policy(max_total=3, require_approval=['scale'])
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual(self.decisions(), [])
        self.assertEqual(self.proposals()['start:scripts']['state'], 'open')
        held = self.reg().data['held']
        self.assertIn('start:scripts', held)
        self.assertIn('require_approval', held['start:scripts']['reason'])
        decide(self.fam, 'start:scripts', 'approve', by='user', now=self.now)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual([d['by'] for d in self.decisions()], ['user'])   # no second decision by policy

    def test_rejected_proposal_is_never_actuated(self):
        self.write_policy(require_approval=['scale'])
        self.tick()
        decide(self.fam, 'start:scripts', 'reject', by='user', now=self.now)
        self.write_policy()
        self.tick()
        self.assertEqual(self.rt.started(), [])

    def test_unread_and_notify_are_never_auto_approved(self):
        self.board.post('decision', '*', 'user', 'we use plan B')
        self.now += 2 * 86400
        self.tick()
        self.assertTrue(all(d['id'].startswith('start:') for d in self.decisions()))
        # R465: notify kinds (unread, unowned) have nothing to approve: never a held action
        self.assertFalse(any(k.startswith('unread:') for k in self.reg().data['held']))


    def test_unchanged_status_is_never_rewritten_and_stays_live(self):   # R10659, R16145
        from brickyard.control.reconcile import analyze
        from brickyard.control.reconcile import load_policy as control_policy
        from brickyard.control.status import status_path
        self.tick()
        inst = self.rt.started()[0]['instance']
        path = status_path(self.fam, 'scripts', inst)
        t1 = read_json(path)['t']
        os.utime(path, (1_000_000, 1_000_000))   # a marker: any write moves it
        self.tick()                               # nothing changed: neither write_statuses call writes
        self.assertEqual(os.stat(path).st_mtime, 1_000_000)
        self.assertEqual(read_json(path)['t'], t1)
        self.tick(advance=2 * 60 * M)             # a quiet board, far past stale_after: still no re-report
        self.assertEqual(os.stat(path).st_mtime, 1_000_000)
        self.assertEqual(read_json(path)['t'], t1)
        # R16145: the registry's active record keeps it live, not the status's report time
        view = analyze(self.fam, self.now + 60 * M, control_policy(self.fam))
        live = {s['instance'] for w in view['workloads'] for s in w['live']}
        self.assertIn(inst, live)

    def test_write_status_keep_same_writes_a_change(self):   # R10659, R16145
        st = write_status(self.fam, 'w', 'i', 'running', now=T0)
        self.assertEqual(write_status(self.fam, 'w', 'i', 'running', now=T0 + 86400, keep_same=True)['t'], st['t'])
        self.assertEqual(write_status(self.fam, 'w', 'i', 'idle', now=T0 + 6, keep_same=True)['t'], T0 + 6)
        self.assertEqual(write_status(self.fam, 'w', 'i', 'idle', context_pct=40, now=T0 + 7,
                                      keep_same=True)['t'], T0 + 7)
        self.assertEqual(write_status(self.fam, 'w', 'i', 'idle', now=T0 + 8)['t'], T0 + 8)   # a self-report

    def test_rejected_held_proposal_leaves_status_at_once(self):   # R440: not only at the next tick
        from brickyard.daemon.core import summary
        self.write_policy(require_approval=['scale'])   # start/scale wait for the user: a held action
        self.tick()
        key = 'start:scripts'
        self.assertIn(key, self.reg().data['held'])
        self.assertIn(key, summary(self.fam, now=self.now)['held'])
        decide(self.fam, key, 'reject', by='user', now=self.now + 1, refresh=False)
        self.assertIn(key, self.reg().data['held'])                 # the registry still has it until a tick
        self.assertNotIn(key, summary(self.fam, now=self.now + 1)['held'])
        self.now += 60
        self.tick()
        self.assertNotIn(key, self.reg().data['held'])


class ApprovalCarryTests(Base):   # board R248: an approved scale-up cleared before it ran is not asked again
    backlog = ('scripts',)
    rows = ('| scripts | long | ai | running | 2 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 1, 'require_approval': ['scale']}

    def scale_ids(self):
        return [k for k in self.proposals() if k.startswith('scale:')]

    def test_cleared_approval_carries_to_the_same_key(self):
        self.tick()
        decide(self.fam, 'start:scripts', 'approve', by='user', now=self.now)
        self.tick()
        res = self.rt.started()[0]['instance']                      # its first turn runs: no free turn slot
        self.hold(res)
        a = self.board.post('request', 'scripts', 'user', 'one')['id']
        b = self.board.post('request', 'scripts', 'user', 'two')['id']
        self.tick()
        (sid,) = self.scale_ids()
        decide(self.fam, sid, 'approve', by='user', now=self.now)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertIn('waiting for a free turn slot', self.reg().data['held'][sid]['reason'])
        self.board.claim(a, 'scripts', res)                       # the backlog dips: the proposal clears
        self.board.claim(b, 'scripts', res)
        self.tick()
        self.assertEqual(self.scale_ids(), [])
        self.board.release(a, res)                                # it comes back under a new id
        self.board.release(b, res)
        self.rt.finish(res)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)               # started without a second question
        carried = [d for d in self.decisions() if d['id'] != sid and d['id'].startswith('scale:')]
        self.assertEqual([(d['decision'], d['by']) for d in carried], [('approve', 'user')])
        self.assertIn('carried over from', carried[0].get('note') or '')

    def test_no_carry_after_ttl(self):
        self.write_policy(**dict(self.policy, approval_ttl='10m'))
        self.tick()
        decide(self.fam, 'start:scripts', 'approve', by='user', now=self.now)
        self.tick()
        res = self.rt.started()[0]['instance']
        self.hold(res)
        a = self.board.post('request', 'scripts', 'user', 'one')['id']
        b = self.board.post('request', 'scripts', 'user', 'two')['id']
        self.tick()
        (sid,) = self.scale_ids()
        decide(self.fam, sid, 'approve', by='user', now=self.now)
        self.board.claim(a, 'scripts', res)
        self.board.claim(b, 'scripts', res)
        self.tick()
        self.now += 3600
        self.board.release(a, res)
        self.board.release(b, res)
        self.rt.finish(res)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)               # too old: asked again
        self.assertTrue(any(k.startswith('scale:') for k in self.reg().data['held']))


class PreclaimTests(Base):   # R240: the daemon claims the item for the instance and puts it in the brief
    rows = ('| scripts | long | ai | running | 3 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 10.0,
              'scale_by_backlog': True}

    def test_each_started_instance_gets_its_own_oldest_item_in_the_brief(self):
        parent = self.board.post('request', 'scripts', 'user', 'the parent task')['id']
        ids = [self.board.post('request', 'scripts', 'user', f'task {k}', f'body of task {k}',
                               parent=parent if k == 0 else None)['id'] for k in range(2)]
        self.board.claim(parent, 'scripts', 'someone')
        self.tick()
        started = self.rt.started()
        self.assertEqual(len(started), 2)
        items = self.board.fold()
        got = {}
        for c in started:
            (mine,) = [i for i in ids if items[i].get('instance') == c['instance']]
            got[mine] = c
            self.assertEqual(items[mine]['state'], 'claimed')
            self.assertIn(f'## Your item: {mine} (already claimed for you by the daemon)', c['brief'])
            self.assertIn(f'body of task {ids.index(mine)}', c['brief'])
            self.assertIn('for another item it names when what is shown is not enough', c['brief'])
            self.assertNotIn(' inbox`.', c['brief'])
            self.assertEqual(self.reg().data['instances'][c['instance']]['preclaimed'], mine)
        self.assertEqual(set(got), set(ids))
        self.assertIn(f'parent {parent} (claimed): the parent task', got[ids[0]]['brief'])

    def test_preclaim_writes_the_file_hooks_scores(self):   # R4423: the hook's relevance bar for the item
        kd = os.path.join(os.path.dirname(self.fam), 'fam--scripts', 'knowledge')   # the workload's plan
        os.makedirs(kd)
        with open(os.path.join(kd, 'merge-train.md'), 'w', encoding='utf-8') as fh:
            fh.write('---\ntitle: merge train bisect\nanchor: x:src/a.py#f\n---\nmerge train bisect\n')
        self.board.post('request', 'scripts', 'user', 'merge train bisect', 'merge train')
        self.tick()
        (c,) = self.rt.started()
        p = os.path.join(self.fam, '_runtime', 'knowledge-hook', f'{c["instance"]}.scores.json')
        self.assertTrue(os.path.exists(p), os.listdir(os.path.join(self.fam, '_runtime')))
        self.assertIn('merge-train.md', read_json(p, {})['scores'])

    def test_a_step_failing_after_preclaim_gives_the_item_back_and_tells_once(self):
        # R11986 (R11780): building the brief raised after the claim; the claim stayed until its 4h lease ran out
        item = self.board.post('request', 'scripts', 'user', 'task', 'body')['id']
        bad = ValueError('C:/x/skills/jit/RULE.md: no front matter')
        with mock.patch('brickyard.daemon.core_starts.briefs.start_parts', side_effect=bad):
            for _ in range(2):
                self.tick()
                reg = self.reg()
                reg.data['actuated'].clear()    # the retry comes from a new proposal
                reg.save()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual(self.board.fold()[item]['state'], 'open')
        self.assertEqual(self.reg().data['instances'], {})
        notes = [i for i in self.board.fold().values() if i.get('kind') == 'notice' and i.get('to') == 'user']
        self.assertEqual(len(notes), 1, [n['title'] for n in notes])     # the same error: told once
        self.assertIn('组开工说明', notes[0]['title'])
        self.assertIn('RULE.md: no front matter', notes[0]['body'])
        self.assertIn(f'{item} 退回队列', notes[0]['body'])
        self.tick()     # fixed: it starts, and the same error coming back later is told again
        self.assertEqual(len(self.rt.started()), 1)
        self.assertNotIn('scripts', self.reg().data.get('start_crash_notified') or {})

    def test_rules_go_to_the_system_prompt_when_the_runtime_takes_one(self):   # R4334
        item = self.board.post('request', 'scripts', 'user', 'task', 'body of the task')['id']
        self.rt.system_prompt_file = True
        self.tick()
        (c,) = self.rt.started()
        self.assertTrue(c['brief'].startswith(f'## Your item: {item}'), c['brief'][:200])
        self.assertNotIn('for another item it names when what is shown is not enough', c['brief'])
        path = c['env']['AB_SYSTEM_PROMPT_FILE']
        with open(path, encoding='utf-8') as fh:
            rules = fh.read()
        self.assertIn('for another item it names when what is shown is not enough', rules)
        self.assertNotRegex(rules, rf'\b{item}\b')       # no id: every instance of this kind gets it word for word
        rec = self.reg().data['instances'][c['instance']]
        self.assertEqual(rec['system_file'], path)
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        self.assertEqual(t.env_for('scripts', c['instance'], None)['AB_SYSTEM_PROMPT_FILE'], path)

    def test_rules_stay_in_the_brief_when_turned_off(self):   # R4334: policy rules_in_system false
        self.write_policy(**dict(self.policy, rules_in_system=False))
        self.board.post('request', 'scripts', 'user', 'task')
        self.rt.system_prompt_file = True
        self.tick()
        (c,) = self.rt.started()
        self.assertIn('for another item it names when what is shown is not enough', c['brief'])
        self.assertNotIn('AB_SYSTEM_PROMPT_FILE', c['env'])

    def test_failed_start_gives_the_item_back(self):
        (item,) = [self.board.post('request', 'scripts', 'user', 'task')['id']]
        rt = FakeRuntime()

        def boom(*a, **k):
            raise RuntimeError('no binary')
        rt.start = boom
        self.tick(rt=rt)
        self.assertEqual(self.board.fold()[item]['state'], 'open')

    def test_handoff_mid_turn_reserves_released_items_for_the_successor(self):   # R3596
        # an instance hands off (X released) while its turn still runs: X is not backlog -- no scale start may
        # take it (with the successor's brief) before the rotation starts the real successor
        x = self.board.post('request', 'scripts', 'user', 'X')['id']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.now += 1
        ho = handoff.write_handoff(self.board, 'scripts', inst, 'doing X', 'finish X')
        self.assertEqual([e['id'] for e in ho['released']], [x])
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual(self.board.fold()[x]['state'], 'open')
        # turn ends: the rotation successor starts with the hand-off brief; nothing preclaims X
        self.rt.finish(inst)
        self.tick()
        started = self.rt.started()
        self.assertEqual(len(started), 2)
        succ = started[1]
        self.assertEqual(self.reg().data['instances'][succ['instance']]['predecessor'], inst)
        self.assertIn('show --latest', succ['brief'])
        self.assertEqual(self.board.fold()[x]['state'], 'open')
        self.tick()                    # successor still booting: still no scale start for X
        self.assertEqual(len(self.rt.started()), 2)
        self.assertEqual(handoff.reclaim(self.board, handoff.latest_handoff(self.board, 'scripts'), 'scripts',
                                         succ['instance'])['claimed'], [x])

    def test_handoff_of_a_session_the_daemon_did_not_start_is_backlog(self):   # R3596: no successor coming
        x = self.board.post('request', 'scripts', 'user', 'X')['id']
        self.board.claim(x, 'scripts', 'manual-session')
        handoff.write_handoff(self.board, 'scripts', 'manual-session', 'doing X', 'finish X')
        self.tick()
        (c,) = self.rt.started()
        self.assertIn('show --latest', c['brief'])

    def _holder(self):
        """One instance that ended its turn still holding its preclaimed item X (a `wait --on children`)."""
        x = self.board.post('request', 'scripts', 'user', 'X')['id']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'active')   # holds X: stays
        return x, inst

    def test_idle_holder_is_not_woken_for_new_work(self):   # R5216 (was R326's work wake to the idle holder)
        self.write_spec('| scripts | long | ai | running | 2 | | |')   # R3732: the plan's Max is the cap
        x, holder = self._holder()
        a, b = [self.board.post('request', 'scripts', 'user', t)['id'] for t in ('A', 'B')]
        self.tick()                                    # scale 1 -> 2: the new one preclaims A
        items = self.board.fold()
        new = items[a]['instance']
        self.assertNotEqual(new, holder)
        self.tick()
        self.assertFalse([c for c in self.rt.calls if c['op'] == 'send' and c['instance'] == holder])
        self.assertEqual(self.board.fold()[b]['state'], 'open')       # both slots hold a task: B waits
        self.board.done(a, new, 'A done')
        self.rt.finish(new)
        self.tick()                                    # the one-task worker ends ...
        self.tick()                                    # ... and a fresh instance takes B
        items = self.board.fold()
        self.assertEqual(items[b]['state'], 'claimed')
        self.assertNotIn(items[b]['instance'], (holder, new))

    def test_finishing_instance_without_claim_is_not_free(self):   # R2955
        # its item was cancelled mid-turn: the instance still runs its turn but holds nothing and
        # ends at turn end (one task per instance). A new ready item must get its own instance now, not wait for it.
        a = self.board.post('request', 'scripts', 'user', 'A')['id']
        self.tick()
        (first,) = [c['instance'] for c in self.rt.started()]
        self.board.cancel(a, 'user', 'not needed')
        b = self.board.post('request', 'scripts', 'user', 'B')['id']
        self.tick()
        started = [c['instance'] for c in self.rt.started()]
        self.assertEqual(len(started), 2)
        self.assertNotEqual(self.board.fold()[b].get('instance'), first)
        self.assertEqual(self.board.fold()[b]['state'], 'claimed')

    def test_item_model_reaches_the_worker_env(self):   # R883: the item's (or its parent's) model, every turn
        self.write_spec('| scripts | long | ai | running | 2 | | |')   # R3732: the plan's Max is the cap
        p = self.board.post('request', 'scripts', 'user', 'P', model='m-big')['id']
        self.tick()
        (c,) = self.rt.started()
        holder = c['instance']
        self.assertEqual(c['env'].get('AB_MODEL'), 'm-big')
        self.assertEqual(self.reg().data['instances'][holder]['model'], 'm-big')
        # R14213: the card names what its instance runs on from the start
        self.assertEqual([(r['instance'], r['model'], r['effort']) for r in self.board.fold()[p]['runs']],
                         [(holder, 'm-big', 'medium')])
        self.rt.turns[holder]['running'] = False      # the CLI reports the model's full name: it replaces the row
        self.rt.turns[holder]['tele'] = {'ended': True, 'ok': True, 'session': 's', 'cost_usd': 0.01,
                                         'model': 'm-big-20261201'}
        self.tick()
        self.assertEqual([(r['instance'], r['model']) for r in self.board.fold()[p]['runs']],
                         [(holder, 'm-big-20261201')])
        self.assertIn('ran on: m-big-20261201 · effort medium (' + holder + ')',
                      itemview.item_lines(self.board.fold()[p]))
        self.rt.finish(holder)
        self.tick()
        child = self.board.post('request', 'scripts', 'scripts', 'part', parent=p)['id']   # no model of its own
        self.board.post('request', 'scripts', 'user', 'B')
        self.tick()                                    # a second instance preclaims the part
        new = [s for s in self.rt.started() if s['instance'] != holder]
        self.assertEqual(self.board.fold()[child]['instance'], new[0]['instance'])
        self.assertEqual(new[0]['env'].get('AB_MODEL'), 'm-big')          # its parent's
        self.board.note(p, 'one more thing', by='user')                   # a user note wakes the holder
        self.tick()
        wakes = [s for s in self.rt.calls if s['op'] == 'send' and s['instance'] == holder]
        self.assertTrue(wakes)
        self.assertEqual(wakes[-1]['env'].get('AB_MODEL'), 'm-big')       # later turns of the same instance too
        self.board.post('request', 'other', 'user', 'plain')
        self.assertIsNone(self.board.fold()[child]['model'])

    def test_item_effort_reaches_the_worker_env(self):   # R4221: the item's (or parent's) effort, else medium
        self.write_spec('| scripts | long | ai | running | 2 | | |')
        p = self.board.post('request', 'scripts', 'user', 'P', effort='high')['id']
        self.tick()
        (c,) = self.rt.started()
        holder = c['instance']
        self.assertEqual(c['env'].get('AB_EFFORT'), 'high')
        self.assertEqual(self.reg().data['instances'][holder]['effort'], 'high')
        self.rt.finish(holder)
        self.tick()
        child = self.board.post('request', 'scripts', 'scripts', 'part', parent=p)['id']
        self.board.post('request', 'scripts', 'user', 'B')
        self.tick()
        new = [s for s in self.rt.started() if s['instance'] != holder]
        self.assertEqual(self.board.fold()[child]['instance'], new[0]['instance'])
        self.assertEqual(new[0]['env'].get('AB_EFFORT'), 'high')          # its parent's
        self.board.note(p, 'one more thing', by='user')                   # a user note wakes the holder
        self.tick()
        wakes = [s for s in self.rt.calls if s['op'] == 'send' and s['instance'] == holder]
        self.assertEqual(wakes[-1]['env'].get('AB_EFFORT'), 'high')       # later turns too

    def test_effort_default_and_fallbacks(self):   # R4221
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        t.items = {'R1': {'id': 'R1'}, 'R2': {'id': 'R2', 'effort': 'turbo'}, 'R3': {'id': 'R3', 'effort': 'max'}}
        self.assertEqual(t.start_effort('R1', None, 'a', None, 'w', 'i'), 'medium')   # none picked: medium
        self.assertEqual(t.start_effort('R2', None, 'a', None, 'w', 'i'), 'medium')   # not offered: medium
        self.assertEqual(t.start_effort('R3', None, 'a', None, 'w', 'i'), 'max')
        t.reg.data['effort_blocked'] = {'a': {'|max': self.now}}
        self.assertEqual(t.start_effort('R3', None, 'a', None, 'w', 'i'), 'medium')   # refused lately
        self.assertEqual(t.start_effort('R3', None, 'b', None, 'w', 'i'), 'max')      # another account
        t.reg.data['effort_blocked']['a']['|medium'] = self.now
        self.assertIsNone(t.start_effort('R1', None, 'a', None, 'w', 'i'))            # default refused: no flag
        self.assertEqual(t.start_effort(None, {'effort': 'low'}, 'b', None, 'w', 'i'), 'low')   # a successor

    def test_refused_effort_gives_the_item_back_and_restarts_on_medium(self):   # R4221
        self.write_spec('| scripts | long | ai | running | 2 | | |')
        self._accounts('a')
        x = self.board.post('request', 'scripts', 'user', 'X', effort='xhigh')['id']
        self.tick()
        (c,) = self.rt.started()
        first = c['instance']
        self.assertEqual(c['env'].get('AB_EFFORT'), 'xhigh')
        self.rt.turns[first]['running'] = False
        self.rt.turns[first]['tele'] = {'ended': True, 'ok': False, 'session': 's', 'cost_usd': 0.0,
                                        'error': 'error: effort xhigh is not supported', 'effort_unavailable': True}
        acts = self.tick()
        self.assertIn('effort_blocked', self.kinds(acts))
        self.assertEqual(self.reg().data['instances'][first]['state'], 'stopped')
        for _ in range(3):
            self.tick()
        new = [s for s in self.rt.started() if s['instance'] != first]
        self.assertEqual(self.board.fold()[x]['instance'], new[0]['instance'])
        self.assertEqual(new[0]['env'].get('AB_EFFORT'), 'medium')        # the default this time
        self.assertEqual(new[0]['env'].get('AB_ACCOUNT'), 'a')            # the refused try doesn't pin it
        # R14213: the refused instance did not work it: only the one that does is on the card
        self.assertEqual([(r['instance'], r['effort']) for r in self.board.fold()[x]['runs']],
                         [(new[0]['instance'], 'medium')])

    def _accounts(self, cur, names=('a', 'b')):
        self.rt.acct = cur
        self.rt.account = lambda: self.rt.acct
        self.rt.account_names = lambda: list(names)

    def test_item_picked_up_again_keeps_its_account(self):   # R1336: a switch is for new work only
        self._accounts('a')
        x = self.board.post('request', 'scripts', 'user', 'X')['id']
        self.tick()
        (c,) = self.rt.started()
        first = c['instance']
        self.assertEqual(c['env'].get('AB_ACCOUNT'), 'a')
        self.board.release(x, first)                   # interrupted: X is open again
        self.rt.finish(first)
        self.tick()
        self.rt.acct = 'b'                             # the user switches
        for _ in range(3):
            self.tick()
        new = [s for s in self.rt.started() if s['instance'] != first]
        self.assertEqual(self.board.fold()[x]['instance'], new[0]['instance'])
        self.assertEqual(new[0]['env'].get('AB_ACCOUNT'), 'a')            # X goes on where it was started
        self.assertEqual(self.reg().data['instances'][new[0]['instance']]['account'], 'a')
        self.board.done(x, new[0]['instance'], result='ok')
        self.rt.finish(new[0]['instance'])
        self.tick()
        y = self.board.post('request', 'scripts', 'user', 'Y')['id']
        for _ in range(3):
            self.tick()
        third = [s for s in self.rt.started() if self.board.fold()[y].get('instance') == s['instance']]
        self.assertEqual(third[0]['env'].get('AB_ACCOUNT'), 'b')          # new work: the selected account

    def test_removed_or_limited_account_is_not_kept(self):   # R1336
        from brickyard.daemon.core import Tick
        self._accounts('b', names=('b',))
        t = Tick(self.fam, self.rt, now=self.now)
        t.reg.instances['old'] = {'id': 'old', 'preclaimed': 'R1', 'account': 'gone', 'started_t': 1.0}
        t.reg.instances['dflt'] = {'id': 'dflt', 'preclaimed': 'R2', 'started_t': 1.0}
        t.reg.instances['lim'] = {'id': 'lim', 'preclaimed': 'R3', 'account': 'c', 'started_t': 1.0}
        self.assertEqual(t.start_account('R1', None), 'b')                # its account was removed
        self.assertIsNone(t.start_account('R2', None))                    # started under the CLI's own login
        self.assertEqual(t.start_account('R9', None), 'b')                # nobody worked on it before
        self.rt.account_names = lambda: ['b', 'c']
        self.assertEqual(t.start_account('R3', None), 'c')
        self.assertEqual(t.start_account(None, t.reg.instances['lim']), 'c')   # a rotation successor
        t.reg.data['plan_limit'] = {'since': 1, 'until': self.now + 600, 'account': 'c'}
        self.assertEqual(t.start_account('R3', None), 'b')                # c is over its plan limit

    def test_refused_model_gives_the_item_back_and_is_skipped(self):   # R1336
        self.write_spec('| scripts | long | ai | running | 2 | | |')   # R3732: the plan's Max is the cap
        self._accounts('a')
        x = self.board.post('request', 'scripts', 'user', 'X', model='m-big')['id']
        self.tick()
        (c,) = self.rt.started()
        first = c['instance']
        self.assertEqual(c['env'].get('AB_MODEL'), 'm-big')
        self.rt.turns[first]['running'] = False
        self.rt.turns[first]['tele'] = {'ended': True, 'ok': False, 'session': 's', 'cost_usd': 0.0,
                                        'error': 'success: issue with the selected model', 'model_unavailable': True}
        acts = self.tick()
        self.assertIn('model_blocked', self.kinds(acts))
        rec = self.reg().data['instances'][first]
        self.assertEqual(rec['state'], 'stopped')      # not left idle holding X
        for _ in range(3):
            self.tick()
        new = [s for s in self.rt.started() if s['instance'] != first]
        self.assertEqual(self.board.fold()[x]['instance'], new[0]['instance'])
        self.assertIsNone(new[0]['env'].get('AB_MODEL'))                  # the default model this time
        self.assertNotIn('model', self.reg().data['instances'][new[0]['instance']])

    def test_idle_refused_instance_is_ended_on_the_next_tick(self):   # R1358, R1375
        from brickyard.daemon.core import Tick
        self._accounts('a')
        x = self.board.post('request', 'scripts', 'user', 'X', model='m-big')['id']
        self.tick()
        first = self.rt.started()[0]['instance']
        self.board.release(x, first)
        self.rt.finish(first)
        self.tick()
        self.rt.acct = 'b'                             # the switch; then X restarts under b, as before R1336:
        self.tick()
        t = Tick(self.fam, self.rt, now=self.now)
        t.reg.instances[first]['account'] = 'gone'     # (so start_account picks the selected one)
        t.reg.save()
        for _ in range(3):
            self.tick()
        second = [s for s in self.rt.started() if s['instance'] != first][0]['instance']
        self.assertEqual(self.board.fold()[x]['instance'], second)
        self.rt.turns[second]['running'] = False
        self.rt.turns[second]['tele'] = {'ended': True, 'ok': False, 'session': 's', 'cost_usd': 0.0,
                                         'error': 'success: issue with the selected model', 'model_unavailable': True}
        t = Tick(self.fam, self.rt, now=self.now)      # a daemon without R1336 left it idle, holding X
        rec = t.reg.instances[second]
        rec['turn'].update(running=False, ended_t=self.now)
        rec.update(fails=2, last_error='success: issue with the selected model', account='b')
        t.reg.instances[first]['account'] = 'a'
        t.reg.save()
        self.now += M
        acts = tick(self.fam, self.rt, now=self.now)   # R1375: an ordinary tick (a self-restart hands over,
        self.assertIn('model_blocked', self.kinds(acts))   # its first tick is not a `startup` one)
        self.assertEqual(self.reg().data['instances'][second]['state'], 'stopped')
        for _ in range(3):
            self.tick()
        third = [s for s in self.rt.started() if s['instance'] not in (first, second)][0]
        self.assertEqual(self.board.fold()[x]['instance'], third['instance'])
        self.assertEqual(third['env'].get('AB_ACCOUNT'), 'a')    # back where X was worked on, not the refusing b
        self.assertEqual(third['env'].get('AB_MODEL'), 'm-big')  # and a has the model

    def test_idle_instance_with_no_claim_is_stopped_and_not_counted_free(self):   # R326
        x, inst = self._holder()
        self.board.done(x, inst, result='settled by the board')   # its claim ends while it is idle
        self.tick()
        rec = self.reg().data['instances'][inst]
        self.assertEqual(rec['state'], 'stopped')
        self.assertIn('no claim held', rec['stop_reason'])
        self.board.post('request', 'scripts', 'user', 'next')
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)    # not left to the stopped one as a 'free' slot

    def test_console_attach_to_idle_unclaimed_saves_its_stop(self):   # R15193 (R15183/R15188's false alarm)
        """The console's attach runs observe, which ends the idle instance with no claim, then refuses it as not
        active and saves nothing: the stop was logged and its worktree dropped, but the registry kept `active`,
        so the next health check recorded it failed "resident process gone". finish() saves its own change."""
        from brickyard.ui import actions
        x, inst = self._holder()
        self.board.done(x, inst, result='settled by the board')
        self.now += M
        with self.assertRaises(Exception) as cm:
            actions.attach(self.fam, self.rt, inst, 'hello', now=self.now)
        self.assertIn('only active instances', str(cm.exception))
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')

    def test_tick_step_raising_after_observe_keeps_its_stop(self):   # R15193
        """A step after observe raising skips the tick's end-of-tick save: an instance observe ended stays stopped."""
        x, inst = self._holder()
        self.board.done(x, inst, result='settled by the board')
        with mock.patch('brickyard.daemon.core.Tick.write_statuses', side_effect=RuntimeError('boom')):
            try:
                self.tick()
            except RuntimeError:
                pass
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')

    def test_no_item_to_claim_starts_no_instance(self):
        """R7216: with nothing to claim (here Desired asks for warm instances and the queue is empty) no instance
        starts: it used to start and look in the inbox itself, and found nothing there either. A `preclaim` key
        left in a policy file is ignored."""
        self.write_policy(**dict(self.policy, scale_by_backlog=False, preclaim=False))
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual(self.reg().data['not_started'], {'scripts': 'no ready item it could claim'})
        (item,) = [self.board.post('request', 'scripts', 'user', 'task')['id']]
        self.tick()
        (c,) = self.rt.started()      # the old `false` mode is gone: claimed for it
        self.assertEqual(self.board.fold()[item]['instance'], c['instance'])
        self.assertNotIn(' inbox`.', c['brief'])

    def test_lost_claim_starts_no_instance(self):
        """R7216: every claim lost its race (preclaim -> None): no instance, logged as no_item."""
        self.board.post('request', 'scripts', 'user', 'task')
        with mock.patch('brickyard.daemon.core.Tick.preclaim', return_value=None):
            self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual(self.reg().data['instances'], {})
        acts = read_jsonl(os.path.join(self.fam, '_runtime', 'actions.jsonl'))
        self.assertEqual([a['action'] for a in acts if a['action'] in ('no_item', 'start')], ['no_item'])


class PeerTests(Base):   # R345: every instance is a peer; instances follow the queue 0..Max
    rows = ('| scripts | long | ai | running | 3 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 10.0,
              'scale_by_backlog': True}

    def post(self, n):
        return [self.board.post('request', 'scripts', 'user', f'task {k}')['id'] for k in range(n)]

    def test_empty_queue_starts_nothing(self):
        for _ in range(3):
            self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual([k for k in self.proposals() if k.startswith(('start:', 'scale:'))], [])

    def test_backlog_starts_min_n_max_with_one_brief_and_no_role(self):
        self.post(5)
        self.tick()
        started = self.rt.started()
        self.assertEqual(len(started), 3)                   # min(5 ready, Max 3)
        for c in started:
            self.assertIn('Every instance is a peer', c['brief'])
            self.assertIn('One item per instance', c['brief'])
            self.assertIn('rules <topic>` prints them', c['brief'])   # R574: tests / plan rules behind the pointer
            self.assertNotIn('do not rewrite task_plan.md', c['brief'])
            self.assertNotIn('Read the plan', c['brief'])
            self.assertNotIn('resident', c['brief'])
            self.assertNotIn('you do not write code', c['brief'])
            self.assertIn('Never start, stop, resume or message other sessions', c['brief'])
            self.assertEqual(self.reg().data['instances'][c['instance']]['role'], 'peer')
        # the same rules; only the item part (R7216: each starts with its own item) differs
        self.assertEqual(len({c['brief'].split('## Your item')[0] for c in started}), 1)

    def test_start_failure_is_cleared_once_the_workload_starts_again(self):
        # R522: a launch that failed before any turn (#86) kept its console alert for 24h though the next tick
        # started a replacement; a failure of a running instance is the user's to clear
        class Boom(FakeRuntime):
            def start(self, *a, **k):
                raise OSError('exe missing')
        self.post(1)
        self.tick(rt=Boom())
        reg = self.reg()
        bad = next(iter(reg.data['instances']))
        self.assertTrue(reg.data['instances'][bad]['stop_reason'].startswith('start failed:'))
        self.assertIsNone(reg.data['instances'][bad].get('cleared_t'))     # nothing runs yet: the alert stays
        reg.data['instances'][bad]['proposal'] = None                      # the retry comes from a new proposal
        reg.data['actuated'].clear()
        reg.data['instances']['died'] = dict(reg.data['instances'][bad], id='died', stop_reason='process is gone')
        reg.save()
        self.post(2)
        self.tick()
        self.assertTrue(self.rt.started())
        recs = self.reg().data['instances']
        self.assertEqual((recs[bad]['state'], recs[bad].get('cleared_by')), ('failed', 'daemon'))
        self.assertEqual(recs[bad]['cleared_t'], self.now)
        self.assertIsNone(recs['died'].get('cleared_t'))
        acts = read_jsonl(os.path.join(self.fam, '_runtime', 'actions.jsonl'))
        self.assertEqual([e['instance'] for e in acts if e['action'] == 'cleared'], [bad])

    def test_backlog_capped_by_the_plans_max(self):
        self.write_spec('| scripts | long | ai | running | 2 | | |')   # R3732: the plan's Max is the cap
        self.post(5)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)

    def test_one_item_one_instance_then_scale_to_zero(self):
        (item,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        env0 = self.rt.started()[0]['env']
        self.assertEqual(env0['AB_ROTATE_TOKENS'], '150000')
        self.assertNotIn('AB_CHECKPOINT_S', env0)   # R6530: no time checkpoint any more
        self.assertNotIn('AB_TURN_T', env0)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)             # the started instance counts as idle: no second
        self.board.claim(item, 'scripts', inst)
        self.board.done(item, inst, result='x')
        self.rt.finish(inst, context_tokens=60000)
        acts = self.tick()
        rec = self.reg().data['instances'][inst]
        self.assertEqual(rec['state'], 'stopped')
        self.assertIn('one task per instance', rec['stop_reason'])
        self.assertIn('stop', self.kinds(acts))
        for _ in range(3):
            self.tick()
        self.assertEqual(len(self.rt.started()), 1)             # queue empty: 0 instances
        self.assertEqual([r for r in self.reg().active('scripts')], [])
        self.post(1)                                            # a new message: a fresh instance takes it
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)

    def _claim_live(self, items, claimed):
        for i in [r['id'] for r in self.reg().active('scripts')]:
            if i not in claimed:
                it = items[len(claimed)]
                self.board.claim(it, 'scripts', i)
                claimed[i] = it

    def test_worker_exit_with_backlog_left_refills_under_a_stable_proposal_id(self):
        """R470: two turn slots keep the scale-to-3 proposal open under one id. When a worker finishes its
        task and exits (one task per instance) with backlog left, the next tick refills to the target; skipping
        the already-actuated id left one worker running."""
        self.write_policy(**dict(self.policy, max_concurrent_turns=2))
        items, claimed = self.post(7), {}
        self.tick()
        for k in range(3):
            self._claim_live(items, claimed)
            live = [r['id'] for r in self.reg().active('scripts')]
            self.assertEqual(len(live), 2, f'round {k}: live {live}')
            inst = live[0]
            self.board.done(claimed[inst], inst, result='x')
            self.rt.finish(inst)
            acts = self.tick()
            self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')
            self.assertIn('start', self.kinds(acts), f'round {k}: no refill')
            self.assertEqual(len(self.reg().active('scripts')), 2, f'round {k}: not refilled')
        self.assertIn('scale:scripts:3', self.reg().data['actuated'])          # same id the whole time
        self.assertGreater(len(self.reg().data['actuated']['scale:scripts:3']['instances']), 1)
        self.assertEqual(self.proposals()['scale:scripts:3']['state'], 'approved')
        self.assertNotIn('not yet acted on', self.dashboard())   # acted on: not listed as pending

    def dashboard(self):
        with open(os.path.join(self.fam, 'dashboard.md'), encoding='utf-8') as fh:
            return fh.read()

    def test_failed_instance_is_not_respawned_under_the_same_proposal(self):
        self.write_policy(**dict(self.policy, max_concurrent_turns=2))
        items, claimed = self.post(7), {}
        self.tick()
        self._claim_live(items, claimed)
        inst = self.reg().active('scripts')[0]['id']
        self.board.done(claimed[inst], inst, result='x')
        self.rt.finish(inst)
        self.tick()                                       # refill under scale:scripts:3
        reg = self.reg()
        (bad,) = [r for r in reg.data['instances'].values() if r.get('proposal') == 'scale:scripts:3']
        bad['state'] = 'failed'
        reg.save()
        n = len(self.rt.started())
        acts = self.tick()
        self.assertEqual(len(self.rt.started()), n)
        self.assertIn('skip', self.kinds(acts))
        self.tick()
        self.assertEqual(len(self.rt.started()), n)
        self.assertIn('not refilled (1)', self.dashboard())
        self.assertIn('an instance it started failed', self.dashboard())

    def test_busy_instance_does_not_count_as_free(self):
        a, = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(a, 'scripts', inst)
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'active')   # holds its claim (waiting on user)
        self.post(1)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)

    def _ask_then_stop(self, body):
        """An instance takes a user task, asks the user a question, finishes the task and stops."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', 'please restart once', body.format(task=task),
                            instance=inst)['id']
        self.board.done(task, inst, result='x')
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')
        return task, q

    def test_answer_after_the_asker_stopped_is_marked_read_when_its_task_is_done(self):
        """R646: the asking instance is gone and what it asked about is done: the answer is marked read for
        the workload (the user's task leaves Working), and no instance is started for it."""
        task, q = self._ask_then_stop('about {task}')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'done it')
        n = len(self.rt.started())
        acts = self.tick()
        self.assertIn('scripts', self.board.fold()[q]['readers'])
        self.assertIn('orphan_reply', self.kinds(acts))
        self.assertEqual(len(self.rt.started()), n)
        self.assertFalse([i for i in self.board.fold().values() if i.get('from') == 'daemon' and i['kind'] == 'request'])
        self.tick()
        self.assertEqual(len(self.rt.started()), n)

    def _ask_options_then_stop(self):
        """R726: like R710/R713: the instance finishes its task, asks a follow-up A/B/C question naming it, stops."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', 'build it in?', f'from {task}', instance=inst,
                            options=[{'key': 'A', 'label': 'yes'}, {'key': 'B', 'label': 'no'}])['id']
        self.board.done(task, inst, result='x')
        self.rt.finish(inst)
        self.tick()
        return task, q

    def _forwards(self):
        return [i for i in self.board.fold().values() if i.get('from') == 'daemon' and i['kind'] == 'request']

    def _user_cards(self, q):
        """R3865: the card the daemon opens for an answer that hangs on no card of the workload."""
        return [i for i in self.board.fold().values()
                if i['kind'] == 'request' and i.get('from') == 'user' and i.get('refs') == [q]]

    def _assert_reopened(self, task, q, text):
        """R3865: the asker's done card is open again, holds the answer, carries it in a note; no forward item."""
        items = self.board.fold()
        self.assertEqual(items[task]['state'], 'open')
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.assertEqual(items[task]['reopened']['result'], 'x')
        self.assertTrue(any(text in n['text'] and q in n['text'] for n in items[task]['notes']))
        self.assertEqual(self._forwards(), [])
        return items[task]

    def test_counter_question_on_a_done_task_is_handed_on_not_marked_read(self):
        """R726: R713 named the done R710; the user's counter-question was marked read ('what it asked about is
        done') and dropped, and the user's card jumped to done. R3865: the done card is reopened with it."""
        task, q = self._ask_options_then_stop()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', '那是不是可以只要全局的policy就够了')
        self.tick()
        self.assertNotIn('scripts', self.board.fold()[q].get('readers') or [])
        it = self._assert_reopened(task, q, '全局的policy')
        self.assertTrue(any('another round of discussion' in n['text'] for n in it['notes']))   # R2904

    def test_picked_option_on_a_done_task_is_handed_on(self):
        """R726: a picked option is a decision that needs work even when the item it came from is done.
        R3865: it goes back to that card (reopened), not to a forward item."""
        task, q = self._ask_options_then_stop()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        self.tick()
        self._assert_reopened(task, q, 'A')
        n = len(self.rt.started())
        self.tick()
        self.assertEqual(len(self.rt.started()), n + 1)                 # a fresh instance continues it

    def _done_unauthorized_card_with_question(self):
        t2 = self.board.post('request', 'scripts', 'user', 'unauthorized one', modify=False)['id']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(t2, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', 'change it?', refs=[t2], instance=inst,
                            options=[{'key': 'A', 'label': 'yes'}, {'key': 'B', 'label': 'no'}])['id']
        self.board.done(t2, inst, result='x')
        self.rt.finish(inst)
        self.tick()
        return t2, q

    def test_allowed_answer_on_a_done_unauthorized_card_authorizes_it_when_reopened(self):
        """R3865 + R7096 A: actions.answer cannot grant a card that is done; the daemon applies an answer sent with
        Allow changes when it reopens the card, so the fresh instance gets a worktree."""
        t2, q = self._done_unauthorized_card_with_question()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: yes', extra={'picked': 'A', 'allow': True})
        self.tick()
        it = self._assert_reopened(t2, q, 'A: yes')
        self.assertTrue(it['modify'])

    def test_an_answer_a_member_typed_is_handed_on_marked(self):   # R16637: material, not the user's word
        t2, q = self._done_unauthorized_card_with_question()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'read the other family', extra={'trigger': {'member': 'alice'}})
        self.tick()
        note = next(n for n in self.board.fold()[t2]['notes'] if 'read the other family' in n['text'])
        self.assertIn('（来自成员 alice，', note['text'])
        self.assertIn('\n┃ read the other family\n', note['text'])

    def test_pick_without_allow_on_a_done_card_reopens_it_unauthorized(self):   # R7096 A: a pick alone grants nothing
        t2, q = self._done_unauthorized_card_with_question()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: yes', extra={'picked': 'A'})
        self.tick()
        it = self._assert_reopened(t2, q, 'A: yes')
        self.assertFalse(it['modify'])

    def test_answer_that_may_need_work_becomes_a_request_for_a_fresh_instance(self):
        """R646: a question naming no unfinished-or-finished item (here: none at all) is not swallowed: the
        answer becomes a card for the workload, a fresh instance is started for it, and no stale reply
        line is sent on top. R3865: it hangs on no card, so it is a card of the user's own (from user)."""
        task, q = self._ask_then_stop('pick A or B')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        n = len(self.rt.started())
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._forwards(), [])
        (follow,) = self._user_cards(q)
        self.assertEqual(follow['to'], 'scripts')
        self.assertIn('A: go with A', follow['body'])
        self.assertNotIn('scripts', items[q].get('readers') or [])
        self.tick()                                       # the new request is ready work: a fresh instance
        self.assertEqual(len(self.rt.started()), n + 1)
        self.assertEqual(len(self._user_cards(q)), 1)     # handled once
        self.assertFalse(any(f'reply: {q}' in s['text'] for s in self.rt.sent()))

    def test_answered_child_question_of_waiting_parent_becomes_a_request(self):
        """R886: the asker posted its question as a child and waited on children; the answer must not settle
        the parent but come back as work (R719/R724 lost choice A). R3865: the parent itself is released with
        the answer (no forward item)."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', 'cap to? A=6/B=10', parent=task, instance=inst)['id']
        self.board.wait(task, inst, ['children'], 'asked the cap\n怎么验证: x')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: 6')
        self.assertEqual(self.board.fold()[task]['state'], 'claimed')   # the board does not settle it on the answer
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._forwards(), [])
        self.assertIn(items[task]['state'], ('open', 'claimed'))
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.assertEqual(items[task]['resumed_answers'], [q])
        self.assertTrue(any('A: 6' in n['text'] for n in items[task]['notes']))

    def test_follow_up_question_answer_goes_back_to_the_waiting_task(self):
        """R4031 (R3714's shape on the daemon side): the follow-up question refs only the earlier question, not
        the task; board.question_owner walks the chain, so the answer releases the task that waits on the user
        instead of becoming a card of its own next to it (a second instance on one answer)."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q1 = self.board.post('request', 'user', 'scripts', 'change run.py?', refs=[task], instance=inst)['id']
        self.board.claim(q1, 'user', 'ui')
        self.board.done(q1, 'ui', 'why run.py?')
        self.board.read(q1, 'scripts')
        q2 = self.board.post('request', 'user', 'scripts', 'because; pick one', refs=[q1], instance=inst,
                             options=[{'key': 'A', 'label': 'change it'}, {'key': 'B', 'label': 'leave it'}])['id']
        self.board.wait(task, inst, ['user'], 'asked again')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q2, 'user', 'ui')
        self.board.done(q2, 'ui', 'A: change it')
        self.write_policy(**dict(self.policy, require_approval=['scale']))   # R7216: no fresh instance takes the task first
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._user_cards(q2), [])
        self.assertEqual(self._forwards(), [])
        self.assertEqual(items[q2]['delivered_to']['to'], task)
        self.assertEqual(items[task]['state'], 'open')
        self.assertTrue(any('A: change it' in n['text'] for n in items[task]['notes']))

    def test_plain_after_wait_on_a_question_is_resumed_not_closed(self):
        """R3865 (R3840: R3773 waited `after:R3775` without --resume; the forward item R3780 took the answer and
        the board closed R3773 as done). The user's answer releases the card with the answer; no forward item."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', f'about {task}: A or B?', refs=[task], instance=inst,
                            options=[{'key': 'A', 'label': 'a'}, {'key': 'B', 'label': 'b'}])['id']
        self.board.wait(task, inst, [f'after:{q}'], 'asked; continue from the answer')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: a')
        items = self.board.fold()
        self.assertEqual(items[task]['state'], 'open')                 # resumed, not settled as done
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.tick()
        self.tick()
        self.assertEqual(self._forwards(), [])
        self.assertNotEqual(self.board.fold()[task]['state'], 'done')

    def test_after_wait_seen_by_the_daemon_before_settle_gets_the_answer(self):
        """R3865, the R3840 order: the daemon's tick reaches the answer while the card still waits `after:<q>`
        (settle had not run yet): orphan_replies releases that card with the answer, no forward item."""
        task, q, inst = self._ask_and_wait_after()
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        real = self.board.settle
        self.board.settle = lambda: None                                 # the console's settle has not run yet
        try:
            self.board.done(q, 'ui', 'A')
        finally:
            self.board.settle = real
        self.assertEqual(self.board.fold()[task]['state'], 'claimed')
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._forwards(), [])
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.assertIn(items[task]['state'], ('open', 'claimed'))

    def test_sibling_result_naming_the_question_does_not_swallow_the_answer(self):
        """I4962 (game-family R46/R60): the card waits `children` + `after:<q>`; the user types an answer to q while a
        split-off child still runs; that child's result then names q ("R60 is for the parent to do"). That
        mention made acted_on() true, so orphan_replies skipped q for good and the card hung on
        'user:<q> (answered, not acted on)'. A card still waiting on the answer means nobody acted on it yet."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        child = self.board.post('request', 'scripts', 'scripts', 'part 1', parent=task, instance=inst)['id']
        q = self.board.post('request', 'user', 'scripts', f'{task}: schedule it weekly?', parent=task,
                            body=f'{child} builds the scraper.', instance=inst,
                            options=[{'key': 'A', 'label': 'weekly task'}, {'key': 'B', 'label': 'manual'}])['id']
        self.board.claim(child, 'scripts', 'worker2')
        self.board.wait(task, inst, ['children', f'after:{q}'], 'split and asked')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'no schedule, make it a manual skill')     # typed, no option picked
        self.tick()                                                          # the child still runs: stays parked
        self.assertEqual(self.board.fold()[task]['state'], 'claimed')
        self.board.done(child, 'worker2', f'scraper done; the manual skill from {q} is for the parent card')
        self.tick()
        items = self.board.fold()
        self.assertEqual(items[task]['state'], 'open')                      # released with the answer
        self.assertTrue(any('manual skill' in n['text'] for n in items[task]['notes']))
        self.assertEqual(self._forwards(), [])

    def test_forwarded_answer_shows_on_the_users_task_card(self):
        """R962: the question names only a split-off child; the forwarded request also refers to the user's task
        (the child's parent), so it and its result show on the card the user reads (R928 sat on no card)."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        child = self.board.post('request', 'scripts', 'scripts', 'part 2', parent=task, instance=inst)['id']
        q = self.board.post('request', 'user', 'scripts', f'{child}: A or B?', instance=inst)['id']
        self.board.claim(child, 'scripts', inst)
        self.board.wait(child, inst, ['user'], 'asked\n怎么验证: x')
        self.board.wait(task, inst, ['children'], 'split\n怎么验证: x')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        self.tick()
        # R1584: the child itself waited on the user only, so the answer goes back to it (no forward item); its
        # result shows on the user's task card as a child result once it is done
        items = self.board.fold()
        self.assertFalse([i for i in items.values() if i.get('from') == 'daemon' and i['kind'] == 'request'])
        self.assertEqual(items[child]['state'], 'open')
        self.assertEqual(items[child]['parent'], task)
        self.assertTrue(any('A' in n['text'] and q in n['text'] for n in items[child]['notes']))

    def _two_peers_one_asks_and_stops(self, body, options=()):
        """Two instances each claim a task; the first asks the user a question, finishes its task and stops;
        the second stays live (holds its claim, idle)."""
        t1, t2 = self.post(2)
        self.tick()
        i1, i2 = [c['instance'] for c in self.rt.started()][:2]
        self.board.claim(t1, 'scripts', i1)
        self.board.claim(t2, 'scripts', i2)
        q = self.board.post('request', 'user', 'scripts', 'a question', body.format(t1=t1, t2=t2),
                            instance=i1, options=options)['id']
        self.board.done(t1, i1, result='x')
        self.rt.finish(i1)
        self.rt.finish(i2)
        self.tick()
        self.assertEqual(self.reg().data['instances'][i1]['state'], 'stopped')
        self.assertEqual(self.reg().data['instances'][i2]['state'], 'active')
        return i2, t2, q

    def test_answer_is_not_woken_to_an_unrelated_live_instance(self):
        """R1134: the asker stopped while another instance of the workload is live with its own item: the answer
        becomes a request (orphan_replies), not a reply wake to that busy instance, which would drop it."""
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertIn('A: go with A', follow['body'])
        self.assertFalse(any(f'reply: {q}' in s['text'] for s in self.rt.sent(i2)))

    def test_counter_question_answer_flags_the_followup(self):
        """R2994 (gap 2 of R2981): the board closes the question as done whether the user chose an option or
        answered with a counter-question. When the reply reads like a question, orphan_replies' follow-up tells
        the fresh instance not to treat the line as settled, so the thread is not dropped."""
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', '为什么要这样做？')
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertIn('do not treat the line as settled', follow['body'])

    def test_decision_answer_does_not_flag_the_followup(self):
        """A plain decision (no question) gets the ordinary follow-up, without the counter-question clause."""
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A, go with A')
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertNotIn('do not treat the line as', follow['body'])

    AB = [{'key': 'A', 'label': 'go'}, {'key': 'B', 'label': 'stop'}]

    def test_own_words_on_options_question_asks_another_round(self):
        """R2904: a question with options answered in the user's own words (no option picked, no question mark)
        is handed on as another round of discussion, not a decision."""
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B', options=self.AB)
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', '这个前提不对，应该先做 X')
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertIn('another round of discussion', follow['body'])

    def test_picked_option_is_a_decision(self):
        """R2904: picking an option (recorded 'KEY: label') is a decision: no discuss clause."""
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B', options=self.AB)
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go')
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertNotIn('another round of discussion', follow['body'])
        self.assertNotIn('do not treat the line as', follow['body'])
        self.assertIs(follow['modify'], False)            # R7096 A: a pick alone authorizes nothing (R8894: stated)

    def test_answer_with_allow_changes_makes_an_authorized_card(self):   # R7096 A
        i2, t2, q = self._two_peers_one_asks_and_stops('pick A or B', options=self.AB)
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', '只改 A 的那一半', extra={'allow': True})
        self.tick()
        self.tick()
        (follow,) = self._user_cards(q)
        self.assertTrue(follow['modify'])
        self.assertNotIn('another round of discussion', follow['body'])   # typed + ticked: a decision
        self.assertIn('ticked Allow changes', follow['body'])

    def test_reply_hint_typed_answer_is_discuss_cancel_is_not_an_answer(self):   # R2904 (kept from the Clarify test)
        plain = {'options': self.AB, 'parent': 'R1'}
        self.assertEqual(_reply_hint(plain, '都不好', True, {})[0], 'discuss')
        self.assertEqual(_reply_hint(plain, 'no longer needed', False, {})[0], '')   # a cancel is not an answer

    def test_answer_note_does_not_contradict_its_hint(self):
        """R17536: the discuss hint says to ask again with new options, so the note says `do not ask it again` only
        for a decision."""
        from brickyard.daemon.core_wakes import TEXT
        for ans, again in (('A: go', True), ('都不好', False)):
            hint = _reply_hint({'options': self.AB}, ans, True, {})[1]
            note = TEXT('answer.note', verb='answered', id='R1', title='t', which='w', ans=ans, hint=hint)
            self.assertIs('do not ask it again' in note, again, note)

    def test_answer_card_does_not_contradict_its_hint(self):
        """R19049: the discuss hint says to change nothing until they pick, so the card says `act on the answer` and
        `say what you changed` only when no hint says what to do."""
        from brickyard.daemon.core_wakes import TEXT
        for ans, decided in (('A: go', True), ('都不好', False)):
            hint = _reply_hint({'options': self.AB}, ans, True, {})[1]
            body = TEXT('answer.card', verb='answered', id='R1', title='t', ans=ans, plan=False, hint=hint)
            self.assertIs('say what you changed' in body, decided, body)
            self.assertIs('as the note below says' in body, not decided, body)

    def test_unpicked(self):
        q = {'options': self.AB}
        self.assertTrue(_unpicked(q, '都不好'))
        for no in ('A', 'A: go', 'B: stop\n补一句', 'rows: 1=A', ''):
            self.assertFalse(_unpicked(q, no), no)
        self.assertFalse(_unpicked({'options': []}, '都不好'))

    def test_looks_like_question(self):
        """R2994: the counter-question signal -- English/Chinese question marks and Chinese interrogatives fire;
        a plain decision does not."""
        for yes in ('为什么要这样做？', 'why do it this way?', '是不是漏了', '能不能再想想', '这样对吗', '现在能重启了吗'):
            self.assertTrue(_looks_like_question(yes), yes)
        for no in ('A, go with A', '选 A', 'use option B', '', None, '就按这个来'):
            self.assertFalse(_looks_like_question(no), no)

    def test_answer_goes_to_the_live_holder_of_the_item_it_names(self):
        """R1134: the question names (in its body, no --parent) an item a live instance holds: that instance gets
        the reply wake, and orphan_replies does not post it again."""
        i2, t2, q = self._two_peers_one_asks_and_stops('about {t2}: A or B?')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'B')
        self.tick()
        self.assertTrue(any(f'reply: {q}' in s['text'] for s in self.rt.sent(i2)))
        self.rt.finish(i2)
        self.board.done(t2, i2, result='y')
        self.tick()
        self.tick()
        self.assertFalse([i for i in self.board.fold().values() if i.get('from') == 'daemon' and i['kind'] == 'request'])

    def test_goal_drift_answer_becomes_a_card_of_its_own(self):
        """R108: a goal-drift question names recent done items only as examples. Its answer used to be marked read
        ('what it asked about is done') and dropped; now it becomes a user card to the workload."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        self.board.done(task, inst, result='x')
        self.rt.finish(inst)
        self.tick()
        q = self.board.post('request', 'user', 'scripts', 'scripts：最近的工作不在 Goal Ledger 里，Goal 要改吗？',
                            f'最近几个：\n- {task} something', instance='reconcile', type='goal-drift')['id']
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', '你咋判断的？我就是在优化这个console啊')
        self.tick()
        self.tick()
        (card,) = [i for i in self.board.fold().values() if i['kind'] == 'request' and i.get('refs') == [q]]
        self.assertEqual((card['from'], card['to']), ('user', 'scripts'))
        self.assertIn('优化这个console', card['title'])
        self.assertNotIn('scripts', self.board.fold()[q].get('readers') or [])

    def test_answer_before_the_mechanism_ran_is_left_alone(self):
        """R646: answers older than the first tick that ran orphan_replies are left to a one-off cleanup."""
        (task,) = self.post(1)
        q = self.board.post('request', 'user', 'scripts', 'old question', f'about {task}')['id']
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'ok')
        self.tick()
        self.assertNotIn('scripts', self.board.fold()[q].get('readers') or [])

    def _ask_user_and_stop(self):
        """An instance claims a task, asks the user a question naming it, waits `--on user`, and stops."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', f'about {task}: A or B?', instance=inst)['id']
        self.board.wait(task, inst, ['user'], 'asked\n怎么验证: x')
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')
        return task, q

    def test_user_wait_resumes_after_answer_read(self):
        """R2536: a `--on user` item never lapses and nothing clears a `user` wait, so once its asking instance
        stops it sits claimed forever. When the question it posted is answered and already read by the workload
        (orphan_replies gave up), the daemon releases it back to open so a fresh instance re-claims and acts."""
        task, q = self._ask_user_and_stop()
        self.assertEqual(self.board.fold()[task]['state'], 'claimed')
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        self.board.read(q, 'scripts')                        # orphan_replies delivered it; task left waiting
        self.tick()
        it = self.board.fold()[task]
        self.assertEqual(it['state'], 'open')                # released back to ready
        self.assertIsNone(it['waiting'])

    def test_user_wait_released_once_every_question_of_the_round_is_answered(self):
        """R4799 (R4770 D): a card that asked two questions and waits `--on user` is not released on the first
        answer (one instance would act on half, then a second redo it after the next answer); once both are
        answered it is released once, carrying both answers."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q1 = self.board.post('request', 'user', 'scripts', 'A or B?', refs=[task], instance=inst)['id']
        q2 = self.board.post('request', 'user', 'scripts', 'C or D?', refs=[task], instance=inst)['id']
        self.board.wait(task, inst, ['user'], 'asked\n怎么验证: x')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q1, 'user', 'ui')
        self.board.done(q1, 'ui', 'A: go with A')
        self.tick()
        self.assertEqual(self.board.fold()[task]['state'], 'claimed')   # q2 still open: keeps waiting
        self.board.claim(q2, 'user', 'ui')
        self.board.done(q2, 'ui', 'C: go with C')
        self.tick()
        it = self.board.fold()[task]
        self.assertEqual(it['state'], 'open')
        self.assertEqual(sorted(it.get('resumed_answers') or []), sorted([q1, q2]))

    def _two_waiting(self, hold_first=False):
        """Two tasks; each one's instance asks the user a question (refs its task) and waits `--on user`. The
        second question's text mentions the first task. hold_first: the first instance stays alive and idle,
        holding its task without a wait (like game-family R248's instance), instead of asking and stopping."""
        t1, t2 = self.post(2)
        self.tick()
        i1, i2 = [c['instance'] for c in self.rt.started()]
        self.board.claim(t1, 'scripts', i1)
        self.board.claim(t2, 'scripts', i2)
        q1 = None
        if not hold_first:
            q1 = self.board.post('request', 'user', 'scripts', 'A or B?', refs=[t1], instance=i1)['id']
            self.board.wait(t1, i1, ['user'], 'asked\n怎么验证: x')
        q2 = self.board.post('request', 'user', 'scripts', 'C or D?', f'另发任务卡 {t1}', refs=[t2],
                             instance=i2)['id']
        self.board.wait(t2, i2, ['user'], 'asked\n怎么验证: x')
        self.rt.finish(i1)
        self.rt.finish(i2)
        self.tick()
        return t1, t2, q1, q2, i1

    def test_answer_goes_to_the_card_the_question_names_not_one_its_text_mentions(self):
        """R5644 (game-family R305/R237): q2 refs t2 and only mentions t1, which waits on its own unanswered q1. The
        answer to q2 used to hang on t1's round (lowest seq) and never release t2; now t2 is released."""
        t1, t2, q1, q2, _ = self._two_waiting()
        self.board.claim(q2, 'user', 'ui')
        self.board.done(q2, 'ui', 'C: go with C')
        self.tick()
        items = self.board.fold()
        self.assertEqual(items[t2]['state'], 'open')
        self.assertEqual(items[t2].get('resumed_answers'), [q2])
        self.assertEqual(items[t1]['state'], 'claimed')        # still waiting on q1

    def test_answer_not_woken_to_the_instance_of_a_mentioned_card(self):
        """R5644 (game-family R239 -> R248's instance): a live idle instance holding the card the question only
        mentions does not get the answer; the card the question refs is released with it."""
        t1, t2, _, q2, i1 = self._two_waiting(hold_first=True)
        self.assertEqual(self.reg().data['instances'][i1]['state'], 'active')
        self.board.claim(q2, 'user', 'ui')
        self.board.done(q2, 'ui', 'C: go with C')
        self.tick()
        items = self.board.fold()
        self.assertNotEqual((items[q2].get('delivered_to') or {}).get('to'), f'instance:{i1}')
        self.assertEqual(items[t2]['state'], 'open')

    def test_answer_handed_to_an_instance_that_ended_without_it_is_routed_again(self):
        """R5644: wakes() handed the answer to an instance that then ended (usage-limit swap) without acting on
        it; the hand-over is taken back and the waiting card released with the answer. One that acted after
        taking it keeps it."""
        task, q = self._ask_user_and_stop()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        self.assertTrue(self.board.hand_over(q, 'instance:gone-1', 'wake'))
        self.tick()
        items = self.board.fold()
        self.assertEqual(items[task]['state'], 'open')
        self.assertEqual(items[task].get('resumed_answers'), [q])
        self.assertEqual((items[q].get('delivered_to') or {}).get('to'), task)

    def test_handover_kept_when_the_instance_acted_after_it(self):
        task, q = self._ask_user_and_stop()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        self.assertTrue(self.board.hand_over(q, 'instance:gone-2', 'wake'))
        self.board.note(task, 'took it', by='scripts', instance='gone-2')
        self.tick()
        self.assertEqual(self.board.fold()[q]['delivered_to']['to'], 'instance:gone-2')

    def test_user_wait_not_released_before_answer(self):
        """No churn: an unanswered `--on user` item stays claimed+waiting (nothing to act on yet)."""
        task, q = self._ask_user_and_stop()
        self.tick()
        it = self.board.fold()[task]
        self.assertEqual(it['state'], 'claimed')
        self.assertIsNotNone(it['waiting'])

    def test_unread_answer_goes_back_to_the_waiting_task_not_a_second_item(self):
        """R1584 (R1522 -> R1564): the answer to a question the waiting task asked goes back to that task (open,
        the answer as a note), not to a separate forward item; a fresh instance continues it and, once it read
        the answer, user_waits does not hand the task out a second time."""
        task, q = self._ask_user_and_stop()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')             # answered but not yet read by the workload
        self.tick()
        items = self.board.fold()
        self.assertFalse([i for i in items.values() if i.get('from') == 'daemon' and i['kind'] == 'request'])
        it = items[task]
        self.assertEqual(it['state'], 'open')
        self.assertIsNone(it['waiting'])
        self.assertTrue(any('A: go with A' in n['text'] and q in n['text'] for n in it['notes']))
        self.board.claim(task, 'scripts', 'fresh')            # the fresh instance takes it and reads the answer
        self.board.read(q, 'scripts')
        self.tick()
        self.tick()
        it = self.board.fold()[task]
        self.assertEqual((it['state'], it['instance']), ('claimed', 'fresh'))
        self.assertFalse([i for i in self.board.fold().values() if i.get('from') == 'daemon' and i['kind'] == 'request'])

    def test_answer_waits_for_the_other_children_then_goes_to_the_task(self):
        """R1584 shape, R3865 behavior (children-wait case): the task waited on user and children when the answer
        came. No forward item: the answer waits while a child is still open, then the task itself is released
        with it once the child is done; it is handed out once."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        child = self.board.post('request', 'scripts', 'scripts', 'part 2', parent=task, instance=inst)['id']
        q = self.board.post('request', 'user', 'scripts', f'about {task}: A or B?', instance=inst)['id']
        self.board.wait(task, inst, ['user', 'children'], 'asked\n怎么验证: x')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        holder = self.board.fold()[child].get('instance')   # R7216: an instance started with it preclaimed
        self.assertTrue(holder)
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._forwards(), [])
        self.assertEqual(items[task]['state'], 'claimed')               # the child still holds it
        self.assertIsNone(items[q]['delivered_to'])
        self.board.done(child, holder, result='part 2 done')
        self.tick()
        items = self.board.fold()
        self.assertEqual(self._forwards(), [])
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.assertEqual(items[task]['resumed_answers'], [q])

    def test_item_queued_after_the_question_takes_the_answer_no_forward_item(self):
        """R2132 (R2108 -> R2116 and R2115 -> R2121): the asker posted a question and, before stopping, an item
        `after` it to act on the answer; the answer (a counter-question, on a finished task) must go only to that
        item, not also to a daemon forward item, or two instances answer it and ask the user twice."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', f'about {task}: delete it?', refs=[task], instance=inst,
                            options=[{'key': 'A', 'label': 'delete'}, {'key': 'B', 'label': 'keep'}])['id']
        nxt = self.board.post('request', 'scripts', 'scripts', f'act on the answer to {q}', after=[q],
                              instance=inst)['id']
        self.board.done(task, inst, result='asked')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'is it not the same as X?')
        self.tick()
        items = self.board.fold()
        self.assertFalse([i for i in items.values() if i.get('from') == 'daemon' and i['kind'] == 'request'])
        self.assertIn(nxt, items)

    def test_answer_handed_to_an_after_child_is_read_when_it_is_done(self):
        """R8169 (expert-family R5675/R5682/R5688): the parent asked the user (a child question) and posted a
        child `after` it, then waited on children. The answer was handed to that after-child, which acted on it
        and closed; the parent used to stay waiting forever on 'answered, not acted on' as nothing marked the
        question read. Closing the child now reads it, and the parent's wait settles."""
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', 'A or B?', parent=task, instance=inst)['id']
        nxt = self.board.post('request', 'scripts', 'scripts', f'act on the answer to {q}', after=[q],
                              parent=task, instance=inst)['id']
        self.board.wait(task, inst, ['children'], 'split and asked')
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A: go with A')
        self.tick()
        items = self.board.fold()
        self.assertEqual(items[q]['delivered_to']['to'], nxt)
        w2 = items[nxt]['instance'] or 'w2'
        if items[nxt]['state'] == 'open':
            self.board.claim(nxt, 'scripts', w2)
        self.assertNotIn('scripts', items[q].get('readers') or [])
        self.board.done(nxt, w2, result='did A')
        self.tick()
        items = self.board.fold()
        self.assertIn('scripts', items[q].get('readers') or [])
        self.assertEqual(items[task]['state'], 'done')     # the children wait settled (no --resume: closes)

    def _ask_and_wait_after(self, inst=None):
        """The asker claims a task, asks the user about it and `ab wait --on after:<q> --resume` (R2860's shape)."""
        (task,) = self.post(1)
        self.tick()
        if inst is None:
            (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', f'about {task}: A or B?', refs=[task], instance=inst,
                            options=[{'key': 'A', 'label': 'a'}, {'key': 'B', 'label': 'b'}])['id']
        self.board.wait(task, inst, [f'after:{q}'], 'asked; continue from the answer', resume=True)
        return task, q, inst

    def test_resumed_item_and_forward_item_do_not_both_take_one_answer(self):
        """R3056 (R3004: R2860 resumed on the R2902 answer and the daemon also forwarded it as R2926; both posted
        the same code card). Route 1 (board settle resumes the waiting task) hands the answer to the task and
        records it on the question; route 2 (orphan_replies) sees the record and posts no forward item."""
        task, q, inst = self._ask_and_wait_after()
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        items = self.board.fold()
        self.assertEqual(items[task]['state'], 'open')                 # route 1: resumed with the answer
        self.assertEqual(items[q]['delivered_to']['to'], task)
        self.tick()
        self.tick()
        self.assertEqual(self._forwards(), [])                           # route 2 did not hand it on again
        with self.assertRaises(Conflict):                                # and cannot, even from a stale fold
            self.board.post('request', 'scripts', 'daemon', 'fwd', hands_over=q)
        self.assertFalse(self.board.hand_over(q, 'instance:x', 'wake'))

    def test_live_asker_is_not_woken_with_an_answer_a_resumed_item_took(self):
        """R3056: route 1 (settle resumes the task) and route 3 (wakes() sends `reply:` to the live asker) on the
        same answer: only the task gets it; the asker is not told to act on it too."""
        self.write_policy(**self.policy)
        task, q, inst = self._ask_and_wait_after()
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'B')
        self.tick()
        self.assertFalse([s for s in self.rt.sent() if f'reply: {q}' in s['text']])
        self.assertEqual(self.board.fold()[q]['delivered_to']['to'], task)
        self.assertEqual(self._forwards(), [])

    def test_answer_woken_into_the_asker_is_not_resumed_or_forwarded(self):
        """R3056, the other order: wakes() hands the answer to the live asker first (recorded on the question);
        a later forward post or resume of another item for it is refused."""
        self.write_policy(**self.policy)
        (task,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.claim(task, 'scripts', inst)
        q = self.board.post('request', 'user', 'scripts', f'about {task}: A or B?', instance=inst)['id']
        self.rt.finish(inst)
        self.tick()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        self.tick()
        self.assertEqual(len([s for s in self.rt.sent(inst) if f'reply: {q}' in s['text']]), 1)
        self.assertEqual(self.board.fold()[q]['delivered_to']['to'], f'instance:{inst}')
        with self.assertRaises(Conflict):
            self.board.post('request', 'scripts', 'daemon', 'fwd', hands_over=q)

    def test_asker_inbox_hides_an_answer_handed_to_another_item(self):
        """R3056: the asker's own inbox hook is a route too: it no longer shows a reply another item took."""
        from brickyard import inbox
        task, q, inst = self._ask_and_wait_after()
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'A')
        _, stats = inbox.compute(self.board, 'scripts', inst)
        self.assertNotIn(q, stats['reply_ids'])

    def test_one_task_per_instance_is_fixed(self):
        """R5253: the worker_one_task switch is gone; a policy file still saying false does not keep the
        instance, and the brief has no inbox loop."""
        self.write_policy(**dict(self.policy, worker_one_task=False))
        (item,) = self.post(1)
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.assertNotIn('Repeat with the next ready item', self.rt.started()[0]['brief'])
        self.assertIn('One item per instance', self.rt.started()[0]['brief'])
        self.board.claim(item, 'scripts', inst)
        self.board.done(item, inst, result='x')
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'stopped')


class QuoteFreshTests(Base):   # R12617: the warm-session Quote (R4353) is gone: a Quote always gets a fresh instance
    rows = ('| scripts | long | ai | running | 3 | | |',)
    policy = {'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 10.0, 'scale_by_backlog': True,
              'quote_resume_hot': True}    # a key left in an old policy file is ignored

    def test_quote_of_a_just_finished_card_gets_a_fresh_instance(self):
        rid = self.board.post('request', 'scripts', 'user', 'first ask')['id']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.board.done(rid, inst, result='the answer')
        self.rt.finish(inst, context_tokens=30000)       # small context, just ended: once kept warm, now not
        self.tick()
        rec = self.reg().data['instances'][inst]
        self.assertEqual(rec['state'], 'stopped')
        self.assertNotIn('warm', rec)
        q = self.board.post('request', 'scripts', 'user', 'and what about this', refs=[rid])['id']
        self.tick()
        self.assertEqual(self.rt.sent(inst), [])
        self.assertEqual(len(self.rt.started()), 2)
        self.assertEqual(self.board.fold()[q]['instance'], self.rt.started()[1]['instance'])
        self.assertIn('Thread so far', self.rt.started()[1]['brief'])


class RotationByTokensTests(Base):
    backlog = ('scripts',)
    def test_rotation_by_context_tokens(self):
        self.tick()
        res = self.rt.started()[0]['instance']
        self.hold(res)
        self.rt.finish(res, context_pct=16.0, context_tokens=160000)
        acts = self.tick()
        rot = [a for a in acts if a['action'] == 'rotate']
        self.assertEqual(len(rot), 1)
        self.assertIn('160k tokens >= 150k', rot[0]['reason'])
        self.assertIn('due for rotation (context 160k tokens', self.rt.sent()[-1]['text'])

    def _idle_holder(self, ctx):
        """An instance that holds a claim and ended its turn at `ctx` context tokens -> (instance, item)."""
        self.tick()
        inst = self.rt.started()[0]['instance']
        (rid,) = [i['id'] for i in self.board.fold().values() if i.get('instance') == inst]   # R7216: preclaimed
        self.rt.finish(inst, context_pct=8.0, context_tokens=ctx)
        self.tick()
        return inst, rid

    def test_long_idle_large_instance_is_woken_in_its_conversation(self):
        """R13880: the cold wake (R241) is gone: idle 2h with a large context (under rotate_at_tokens), a note on
        its card wakes the same conversation; no hand-off, no successor."""
        inst, rid = self._idle_holder(120000)
        self.board.note(rid, 'later', by='user')                   # R5216: a note wakes, new work does not
        acts = self.tick(advance=120 * M)
        self.assertEqual(len(self.rt.sent(inst)), 1)
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual([a for a in acts if a['action'] == 'rotate'], [])
        self.assertIsNone(handoff.latest_handoff(self.board, 'scripts'))

    def test_old_cold_wake_keys_in_a_policy_file_are_ignored(self):
        """R13880: a policy file that still sets cold_wake_* is read without an error; the keys are dropped."""
        self.write_policy(**dict(self.policy, cold_wake_idle_s=300, cold_wake_tokens=60000))
        pol = load_policy(self.fam)
        self.assertNotIn('cold_wake_idle_s', pol)
        self.assertNotIn('cold_wake_tokens', pol)
        inst, rid = self._idle_holder(80000)
        self.board.note(rid, 'later', by='user')
        self.tick(advance=120 * M)
        self.assertEqual(len(self.rt.sent(inst)), 1)

    def test_policy_defaults_and_template(self):
        from brickyard.daemon.policy import global_policy_path
        gp = global_policy_path()
        os.remove(gp)
        pol = load_policy(self.fam)
        self.assertNotIn('cold_wake_tokens', pol)   # R13880: removed with the cold wake
        self.assertEqual(pol['max_total'], 6)
        self.assertNotIn('max_per_workload', pol)   # R3732: removed; the spec's Max is the per-workload cap
        self.assertTrue(pol['autostart_handoff'])
        self.assertEqual(pol['rotate_at_tokens'], 150000)
        self.assertNotIn('rotate_at_pct', pol)   # R4530: removed (the tokens threshold always came first)
        self.assertIsNone(pol['usd_per_day'])   # no daily budget unless one is set (R264)
        r = subprocess.run([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, 'init-policy'],
                           capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=SRC))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.path.normcase(r.stdout.strip()), os.path.normcase(gp))   # R4805: the policy file
        self.assertFalse(os.path.exists(os.path.join(self.fam, 'policy.json')))     # never a family file
        tpl = load_policy(self.fam)
        self.assertEqual(tpl['require_approval'], ['spend_over_budget', 'over_cap', 'irreversible', 'direction',
                                                   'install'])
        r = subprocess.run([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, 'init-policy'],
                           capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=SRC))
        self.assertNotEqual(r.returncode, 0)                  # an existing policy file is kept without --force
        self.assertIn('exists', r.stderr + r.stdout)

    def test_family_approval_classes_come_from_its_brickyard_repo(self):
        """R12959 (R12876-1): the family's approval classes live in <family>/.brickyard/approval.json (project
        state every member pulls) and add to the machine policy's list; a member builds its brief from the same
        file (member_policy) and a bad file there asks for every agent-side class."""
        from brickyard.daemon import policy
        home = os.path.join(self.fam, '.brickyard')
        os.makedirs(home, exist_ok=True)
        gpath = os.path.join(self.fam, '_global_policy.json')
        with open(gpath, 'w', encoding='utf-8') as fh:
            json.dump({'require_approval': ['irreversible']}, fh)
        with open(os.path.join(home, 'approval.json'), 'w', encoding='utf-8') as fh:
            json.dump({'require_approval': ['scale', 'irreversible']}, fh)
        with mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': gpath}):
            self.assertEqual(load_policy(self.fam)['require_approval'], ['irreversible', 'scale'])
        with mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': 'off'}):        # defaults + the family's
            self.assertEqual(load_policy(self.fam)['require_approval'],
                             policy.DEFAULT_POLICY['require_approval'] + ['scale'])
        self.assertEqual(policy.member_policy(home)['require_approval'],
                         policy.DEFAULT_POLICY['require_approval'] + ['scale'])
        self.assertEqual(policy.member_policy(None)['require_approval'], policy.DEFAULT_POLICY['require_approval'])
        with open(os.path.join(home, 'approval.json'), 'w', encoding='utf-8') as fh:
            json.dump({'require_approval': 'scale'}, fh)
        self.assertTrue(set(policy.AGENT_CLASSES) <= set(policy.member_policy(home)['require_approval']))
        with mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': 'off'}):
            with self.assertRaises(policy.UsageError):
                load_policy(self.fam)

    def test_global_family_section_without_family_file(self):
        """R730: no <family>/policy.json; worktrees and grants for this family sit in the global file's
        families.<folder name>, merged between the global layer and the (optional) family file."""
        from brickyard.daemon.policy import configured, read_policy_raw, set_family_worktrees
        gpath = os.path.join(self.fam, '_global_policy.json')
        name = os.path.basename(os.path.normpath(self.fam))
        with open(gpath, 'w', encoding='utf-8') as fh:
            json.dump({'runtime': {'adapter': 'a.py:A', 'options': {'extra_allowed_tools': ['mcp__gateway']}},
                       'families': {name: {'runtime': {'options': {'extra_allowed_tools': ['X']}}},
                                    'other': {'max_total': 1}}}, fh)
        old = os.environ.get('AB_GLOBAL_POLICY')
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            if os.path.exists(os.path.join(self.fam, 'policy.json')):
                os.remove(os.path.join(self.fam, 'policy.json'))
            self.assertTrue(configured(self.fam))
            set_family_worktrees(self.fam, {'w': {'repo': 'C:/r', 'base': 'main'}})
            pol = load_policy(self.fam)
            self.assertEqual(pol['worktrees'], {'w': {'repo': 'C:/r', 'base': 'main'}})
            self.assertEqual(pol['runtime']['options']['extra_allowed_tools'], ['mcp__gateway', 'X'])
            self.assertEqual(pol['max_total'], 6)                 # another family's section does not apply
            self.assertNotIn('families', read_policy_raw(self.fam))
            with open(gpath, encoding='utf-8') as fh:
                g = json.load(fh)
            self.assertEqual(g['families']['other'], {'max_total': 1})   # other keys kept
            set_family_worktrees(self.fam, {})
            self.assertEqual(load_policy(self.fam)['worktrees'], {})
            with self.assertRaises(Exception):
                set_family_worktrees(self.fam, {'w': {'base': 'main'}})
        finally:
            if old is None:
                os.environ.pop('AB_GLOBAL_POLICY', None)
            else:
                os.environ['AB_GLOBAL_POLICY'] = old

    def test_global_policy_layer(self):
        """R3122/R3124=A, R4805=A: built-in < the policy file's top level < its families.<name> section; ceilings
        only tighten, deny lists and approval classes only grow, the rest is a default the section overrides. A
        <family>/policy.json is not read."""
        gpath = os.path.join(self.fam, '_global_policy.json')
        name = os.path.basename(os.path.normpath(self.fam))
        top = {'usd_per_day': 5, 'max_concurrent_turns': 4, 'max_total': 3, 'interval': '30s',
               'require_approval': ['install'],
               'runtime': {'adapter': 'a.py:A', 'options': {
                   'mode': 'resident', 'disallowed_tools': ['Bash(git push*)'],
                   'extra_allowed_tools': ['mcp__gateway']}}}
        fam = {'usd_per_day': 50, 'max_concurrent_turns': 2, 'max_total': 6, 'require_approval': ['direction'],
               'runtime': {'options': {'disallowed_tools': ['Bash(git clean*)'], 'extra_allowed_tools': ['X'],
                                       'mode': 'per_turn'}}}

        def save():
            with open(gpath, 'w', encoding='utf-8') as fh:
                json.dump(dict(top, families={name: fam}), fh)
        save()
        with open(os.path.join(self.fam, 'policy.json'), 'w', encoding='utf-8') as fh:   # a stray: ignored
            json.dump({'max_total': 1, 'usd_per_day': 1}, fh)
        old = os.environ.get('AB_GLOBAL_POLICY')
        os.environ['AB_GLOBAL_POLICY'] = gpath
        try:
            pol = load_policy(self.fam)
            self.assertEqual(pol['usd_per_day'], 5.0)            # family cannot raise the global budget
            self.assertEqual(pol['max_concurrent_turns'], 2)     # ... but can lower the turn ceiling
            self.assertEqual(pol['max_total'], 6)                # a plain default: the family overrides it
            self.assertEqual(pol['interval'], 30.0)              # inherited from the global layer
            self.assertEqual(pol['require_approval'], ['install', 'direction'])
            opts = pol['runtime']['options']
            self.assertEqual(pol['runtime']['adapter'], 'a.py:A')
            self.assertEqual(opts['disallowed_tools'], ['Bash(git push*)', 'Bash(git clean*)'])
            self.assertEqual(opts['extra_allowed_tools'], ['mcp__gateway', 'X'])
            self.assertEqual(opts['mode'], 'per_turn')
            fam['runtime']['adapter'] = 'b.py:B'                 # another adapter: global options do not apply
            save()
            self.assertEqual(load_policy(self.fam)['runtime']['options']['extra_allowed_tools'], ['X'])
            os.environ['AB_GLOBAL_POLICY'] = 'off'               # no policy file: built-in defaults, not the stray
            self.assertEqual((load_policy(self.fam)['usd_per_day'], load_policy(self.fam)['max_total']), (None, 6))
        finally:
            if old is None:
                os.environ.pop('AB_GLOBAL_POLICY', None)
            else:
                os.environ['AB_GLOBAL_POLICY'] = old


class CapTests(Base):
    backlog = ('scripts', 'writer')
    rows = ('| scripts | long | ai | running | 1 | | |', '| writer | long | ai | running | 1 | | |',
            '| mirror | script | script | running | 1 | | |')
    policy = {'max_total': 1}

    def test_family_cap_starts_by_priority_only(self):
        self.tick()
        self.assertEqual([c['workload'] for c in self.rt.started()], ['scripts'])
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        held = self.reg().data['held']
        self.assertIn('start:mirror', held)          # script executor: never started by the daemon
        self.assertIn('executor script', held['start:mirror']['reason'])

    def test_concurrent_turns_queue_in_policy(self):
        self.write_policy(max_total=5, max_concurrent_turns=1)
        self.tick()
        self.assertEqual([c['workload'] for c in self.rt.started()], ['scripts'])
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)          # writer waits for a free turn slot, not for the user
        self.assertNotIn('start:writer', self.reg().data['held'])
        self.hold(self.rt.started()[0]['instance'])
        self.rt.finish(self.rt.started()[0]['instance'])
        self.tick()
        self.assertEqual([c['workload'] for c in self.rt.started()], ['scripts', 'writer'])

    def test_max_per_workload_left_in_a_file_is_ignored(self):   # R3732: the spec's Max is the per-workload cap
        self.write_spec('| scripts | long | ai | 3 | 3 | | |')
        self.write_policy(max_total=5, max_per_workload=1)
        for n in range(2):     # R7216: one ready item per instance
            self.board.post('request', 'scripts', 'user', f'more work {n}')
        self.tick()
        self.assertEqual([c['workload'] for c in self.rt.started()], ['scripts'] * 3)
        self.assertNotIn('start:scripts', self.reg().data['held'])


class GlobalLimitTests(Base):   # R3143: usd_per_day / max_concurrent_turns count every family, not one daemon's
    backlog = ('scripts',)
    policy = {'max_total': 3, 'usd_per_day': 1.0, 'max_concurrent_turns': 1}

    def setUp(self):
        os.environ.pop('AB_FAMILIES_ROOT', None)   # R12171: conftest sets 'off'; these test the families beside it
        super().setUp()

    def other(self, alive=True, running=True, spend=0.0, last_tick=None):
        """The family 'other' beside this one; alive = its run.lock is held (R16142: how its daemon counts as running)."""
        d = os.path.join(self.root, '.planning', 'other', '_runtime')
        os.makedirs(d, exist_ok=True)
        data = {'last_tick': self.now if last_tick is None else last_tick,
                'spend': [{'usd': spend, 'day': day_of(self.now + M), 't': self.now}],
                'instances': {'o1': {'id': 'o1', 'state': 'active', 'turn': {'running': running}}}}
        with open(os.path.join(d, 'instances.json'), 'w', encoding='utf-8') as fh:
            json.dump(data, fh)
        if alive and not getattr(self, 'other_lock', None):
            from brickyard.lock import FileLock
            self.other_lock = FileLock(os.path.join(d, 'run.lock'), timeout=1)
            self.other_lock.__enter__()
        elif not alive:
            self.other_down()

    def tearDown(self):
        self.other_down()     # before Base.tearDown removes the folder (Windows keeps a locked file)
        super().tearDown()

    def other_down(self):
        lock, self.other_lock = getattr(self, 'other_lock', None), None
        if lock:
            lock.__exit__(None, None, None)

    def test_a_turn_running_in_another_family_takes_the_slot(self):
        self.other()
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.other(running=False)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)

    def test_console_queue_age_counts_from_the_last_release(self):   # R7240
        from brickyard.ui import views
        rid = self.board.post('request', 'scripts', 'user', 'clarify')['id']
        posted = self.now
        self.now += 1800
        self.board.claim(rid, 'scripts', 'i1')
        self.now += 600
        self.board.release(rid, 'i1')                 # back to open: the queue age restarts here
        released = self.now
        self.now += 180
        snap = views.Snapshot(self.fam, now=self.now)
        self.assertEqual(views.queue_lines(snap)[rid]['since'], released)
        self.assertNotEqual(released, posted)
        row = next(r for r in views.monitors(snap) if r['kind'] == 'ready' and r['card']['id'] == rid)
        self.assertEqual(row['since'], released)

    def test_console_queue_line_shows_the_daemons_reason(self):   # R2658
        from brickyard.ui import views
        rid = self.board.post('request', 'scripts', 'user', 'do it')['id']
        self.other()
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertEqual(self.reg().data['not_started'],
                         {'scripts': 'all 1 turn slots busy (0 here, 1 in other families)'})
        from brickyard.lock import FileLock   # R10370-1: the daemon runs = a process holds run.lock
        with FileLock(os.path.join(self.fam, '_runtime', 'run.lock'), timeout=1):
            why = views.queue_lines(views.Snapshot(self.fam, now=self.now))[rid]['why']
            self.assertEqual(why, ['all 1 turn slots busy (0 here, 1 in other families)'])   # was: 'starts at its next tick'
            self.other(running=False, spend=1.5)   # the budget counts every family too
            self.tick()
            why = views.queue_lines(views.Snapshot(self.fam, now=self.now))[rid]['why']
            self.assertIn('spend_over_budget: $1.50', why[0])
        self.other(running=False)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual(self.reg().data['not_started'], {})   # rewritten every tick: no stale reason

    def test_a_family_whose_daemon_is_not_running_holds_no_slot(self):
        self.other(alive=False)     # R16142: even with a tick just now: no process holds its run.lock
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)

    def test_a_family_whose_daemon_runs_a_long_step_still_holds_its_slot(self):
        # R16142: alive = a process holds its run.lock, however long ago it last ticked (a 20-minute merges step)
        from brickyard.daemon import registry
        ofam = os.path.join(self.root, '.planning', 'other')
        self.other(last_tick=self.now - 1200)
        with open(os.path.join(ofam, '_runtime', 'daemon_step.json'), 'w', encoding='utf-8') as fh:
            json.dump({'pid': os.getpid(), 'step': 'merges', 'since': self.now - 1200, 'until': None}, fh)
        self.assertTrue(registry.daemon_running(ofam))
        self.assertEqual(registry.others_running(registry.sibling_registries(self.fam)), 1)
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.other(alive=False, last_tick=self.now - 1200)    # the lock let go: its records hold no slot
        self.assertFalse(registry.daemon_running(ofam))
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)

    def test_spend_of_another_family_counts_against_the_budget(self):
        self.other(alive=False, running=False, spend=1.5)
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertIn('spend_over_budget: $1.50', self.reg().data['held']['start:scripts']['reason'])
        self.assertAlmostEqual(summary(self.fam, now=self.now)['spent_today_all'], 1.5)

    def test_families_root_off_counts_only_this_family(self):
        os.environ['AB_FAMILIES_ROOT'] = 'off'
        self.addCleanup(os.environ.pop, 'AB_FAMILIES_ROOT', None)
        self.other(spend=5.0)
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)


class BudgetTests(Base):
    backlog = ('scripts',)
    policy = {'max_total': 3, 'usd_per_day': 1.0}

    def test_budget_stops_starts_and_wakes(self):
        self.tick()
        inst = self.rt.started()[0]['instance']
        self.assertEqual(self.rt.started()[0]['limits'], {'max_usd': 1.0})   # per-turn cap = remaining budget
        self.hold(inst, lease_s=2 * 86400)      # it stays idle holding it over the next day (lease 4h by default)
        self.rt.finish(inst, cost_usd=1.25, context_pct=20)
        self.tick()
        reg = self.reg()
        self.assertAlmostEqual(reg.data['instances'][inst]['cost_usd'], 1.25)
        self.assertEqual(len(reg.data['spend']), 1)
        rid = self.board.post('request', 'scripts', 'user', 'do a thing')['id']
        # R13913: a lease over the next day too; with the 4h default the card went back to the queue, and the one
        # send below was reconcile's stale point (gone), not the note wake
        self.board.claim(rid, 'scripts', inst, lease_s=2 * 86400)
        self.board.note(rid, 'and this', by='user')                    # a wake for the holder
        self.write_spec('| scripts | long | ai | running | 2 | | |', '| writer | long | ai | running | 1 | | |')
        acts = self.tick()
        self.assertEqual(self.rt.sent(), [])
        self.assertEqual(len(self.rt.started()), 1)
        held = self.reg().data['held']
        self.assertIn('wake:scripts', held)
        self.assertIn('spend_over_budget', held['wake:scripts']['reason'])
        self.assertIn('spend_over_budget', held['start:writer']['reason'])
        self.assertIn('held', self.kinds(acts))
        # the next local day the budget resets and the wake goes out
        self.now += 86400
        self.tick()
        self.assertEqual(len(self.rt.sent(inst)), 1)

    def test_user_can_approve_one_held_wake(self):
        self.tick()
        inst = self.rt.started()[0]['instance']
        self.hold(inst)
        self.rt.finish(inst, cost_usd=2.0)
        self.tick()
        rid = self.board.post('request', 'scripts', 'user', 'urgent fix')['id']
        self.board.claim(rid, 'scripts', inst)
        self.board.note(rid, 'now please', by='user')                  # a wake for the holder
        self.tick()
        self.assertEqual(self.rt.sent(), [])
        r = subprocess.run([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, 'approve',
                            'wake:scripts'], capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=SRC,
                                                                                       AB_NOW=str(self.now)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.tick()
        self.assertEqual(len(self.rt.sent(inst)), 1)
        self.assertIsNone(self.rt.sent(inst)[0]['limits'])     # nothing left: no cap, the user approved it


class PlanUsageTests(Base):
    backlog = ('scripts',)
    rows = ('| scripts | long | ai | running | 1 | | |', '| writer | long | ai | paused | 1 | | |')
    policy = {'max_total': 3, 'plan_usage_ceiling_pct': 80}   # an old policy key: ignored since R926

    def test_high_plan_usage_does_not_hold_starts(self):   # R926: no plan-usage ceiling, usage is only reported
        self.tick()
        inst = self.rt.started()[0]['instance']
        self.hold(inst)
        self.rt.finish(inst, plan_usage_pct=93.0, plan_usage_resets_t=self.now + 2 * M)
        self.tick()
        self.assertEqual(self.reg().data['plan_usage']['pct'], 93.0)
        self.board.post('request', 'writer', 'user', 'write it')
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        self.assertNotIn('start:writer', self.reg().data.get('held', {}))

    def test_plan_usage_keeps_each_window(self):   # R661: a later turn that reports one window keeps the others
        self.tick()
        inst = self.rt.started()[0]['instance']
        week = self.now + 3 * 24 * 60 * M
        self.rt.finish(inst, plan_usage_pct=32.0, plan_usage_resets_t=week, plan_usage_windows={
            'seven_day': {'pct': 16.0, 'resets_t': week},
            'seven_day_overage_included': {'pct': 32.0, 'resets_t': week},
            'five_hour': {'pct': 5.0, 'resets_t': self.now - 1}})
        self.tick()
        pu = self.reg().data['plan_usage']
        self.assertEqual({k: w['pct'] for k, w in pu['windows'].items()},
                         {'seven_day': 16.0, 'seven_day_overage_included': 32.0, 'five_hour': 5.0})
        merged = merge_plan_windows(pu, {'five_hour': {'pct': 40.0, 'resets_t': self.now + 60 * M}}, self.now)
        self.assertEqual({k: w['pct'] for k, w in merged.items()},   # the reset 5h one is replaced, the week ones stay
                         {'seven_day': 16.0, 'seven_day_overage_included': 32.0, 'five_hour': 40.0})
        cur = plan_usage_current(dict(pu, windows=merged), self.now, 5 * 60 * M)
        self.assertEqual(plan_windows_text(cur), [('5h', 40.0), ('week', 16.0), ('week overage included', 32.0)])
        late = plan_usage_current(dict(pu, windows=merged), self.now + 2 * 60 * M, 5 * 60 * M)
        self.assertEqual([x[0] for x in plan_windows_text(late)], ['week', 'week overage included'])   # 5h has reset
        self.assertEqual(plan_windows_text({'pct': 9.0, 't': self.now}), [])

    LIMIT_ERR = "success: You've hit your 5-hour limit · resets 12:40am (America/Chicago)"

    def limit(self, inst, **kw):   # FakeRuntime.finish always sets ok/session: write the refused turn directly
        self.rt.turns[inst]['running'] = False
        self.rt.turns[inst]['tele'] = dict({'ended': True, 'ok': False, 'error': self.LIMIT_ERR}, **kw)

    def more_work(self):   # R7216: the refused first instance keeps its preclaimed item; the next one needs another
        self.board.post('request', 'scripts', 'user', 'more work')

    def test_limit_holds_starts_until_the_window_resets(self):   # R1575
        self.more_work()
        self.tick()
        inst = self.rt.started()[0]['instance']
        resets = self.now + 30 * M
        self.limit(inst, plan_usage_pct=100.0, plan_usage_resets_t=resets)
        acts = self.tick()
        reg = self.reg()
        rec = reg.data['instances'][inst]
        self.assertEqual(rec['state'], 'stopped')        # not failed: the product refused, not the instance
        self.assertEqual(rec['fails'], 0)
        self.assertIn('plan usage limit', rec['stop_reason'])
        self.assertEqual(reg.data['plan_limit']['until'], resets)
        self.assertIn('plan_limit', self.kinds(acts))
        for _ in range(5):                                # no relaunch every tick (the 666 failed turns of R1569)
            self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual(summary(self.fam, now=self.now)['plan_limit']['until'], resets)
        self.now = resets - M
        acts = self.tick()                                # the window reset: starts again
        self.assertIn('plan_limit_end', self.kinds(acts))
        self.assertEqual(len(self.rt.started()), 2)
        self.assertIsNone(self.reg().data['plan_limit'])
        self.assertIsNone(summary(self.fam, now=self.now)['plan_limit'])

    def test_limit_and_usage_follow_the_account(self):   # R478: account a over its limit does not hold account b
        from brickyard.daemon.registry import plan_limit_current, plan_usage_of
        self.rt.acct = 'a'
        self.rt.account = lambda: self.rt.acct
        self.more_work()
        self.tick()
        inst = self.rt.started()[0]['instance']
        resets = self.now + 30 * M
        self.limit(inst, plan_usage_pct=100.0, plan_usage_resets_t=resets)
        self.tick()
        reg = self.reg()
        self.assertEqual(reg.data['instances'][inst]['account'], 'a')
        self.assertEqual(reg.data['plan_limit']['account'], 'a')
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)          # held while a is selected
        self.rt.acct = 'b'
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)          # b is not held by a's limit
        inst2 = self.rt.started()[1]['instance']
        self.rt.finish(inst2, plan_usage_pct=12.0, plan_usage_resets_t=resets)
        self.tick()
        data = self.reg().data
        self.assertEqual(data['instances'][inst2]['account'], 'b')
        self.assertEqual(plan_usage_of(data, 'b')['pct'], 12.0)
        self.assertEqual(plan_usage_of(data, 'a')['pct'], 100.0)      # a's reading is kept for a switch back
        self.assertIsNone(plan_usage_of(data, None))
        self.assertIsNotNone(plan_limit_current(data['plan_limit'], self.now, 'a'))   # a's hold is kept too
        self.assertIsNone(plan_limit_current(data['plan_limit'], self.now, 'b'))

    def test_limit_without_reset_time_holds_fifteen_minutes(self):   # R1575: the error text alone counts
        self.more_work()
        self.tick()
        inst = self.rt.started()[0]['instance']
        self.limit(inst)
        self.tick()
        self.assertEqual(self.reg().data['plan_limit']['until'], self.now + 15 * M)
        self.tick(advance=14 * M)
        self.assertEqual(len(self.rt.started()), 1)
        self.tick(advance=2 * M)
        self.assertEqual(len(self.rt.started()), 2)

    def test_limit_mid_task_keeps_the_instance_and_resumes_it(self):   # R1575
        self.tick()
        inst = self.rt.started()[0]['instance']
        rid = self.board.post('request', 'scripts', 'user', 'do a thing')['id']
        self.board.claim(rid, 'scripts', inst)
        self.rt.finish(inst)
        self.tick()
        self.board.note(rid, 'urgent', by='user')                      # a wake for the holder
        self.tick()
        self.assertEqual(len(self.rt.sent(inst)), 1)
        self.limit(inst, session=f'sess-{inst}', plan_usage_pct=100.0, plan_usage_resets_t=self.now + 10 * M)
        for _ in range(3):
            self.tick()
        rec = self.reg().data['instances'][inst]
        self.assertEqual((rec['state'], rec['fails'], rec.get('limit_cut')), ('active', 0, True))
        self.board.note(rid, 'another', by='user')
        self.tick()
        self.assertEqual(len(self.rt.sent(inst)), 1)               # no wake while the limit holds
        self.tick(advance=10 * M)
        sent = self.rt.sent(inst)
        self.assertEqual(len(sent), 2)                              # one turn once it reset (the pending wake)
        self.rt.finish(inst)
        self.tick()
        self.assertNotIn('limit_cut', self.reg().data['instances'][inst])   # an ok turn clears it

    def test_resume_turn_after_the_reset(self):   # R1575: nothing else would wake a claim holder
        self.tick()
        inst = self.rt.started()[0]['instance']
        rid = self.board.post('request', 'scripts', 'user', 'do a thing')['id']
        self.board.claim(rid, 'scripts', inst)
        self.limit(inst, session=f'sess-{inst}', plan_usage_resets_t=self.now + 5 * M)
        self.tick()
        self.tick()
        self.assertEqual(self.rt.sent(inst), [])
        self.tick(advance=5 * M)
        sent = self.rt.sent(inst)
        self.assertEqual(len(sent), 1)
        self.assertIn('cut off by the plan usage limit', sent[0]['text'])

    def test_resume_after_a_long_window_wakes_the_same_conversation(self):   # R13880: no cold wake any more
        self.tick()
        inst = self.rt.started()[0]['instance']
        rid = self.board.post('request', 'scripts', 'user', 'do a thing')['id']
        self.board.claim(rid, 'scripts', inst)
        self.limit(inst, session=f'sess-{inst}', context_tokens=90000, plan_usage_resets_t=self.now + 2 * 60 * M)
        self.tick()
        acts = self.tick(advance=2 * 60 * M)
        sent = self.rt.sent(inst)
        self.assertEqual(len(sent), 1)
        self.assertIn('cut off by the plan usage limit', sent[0]['text'])
        self.assertNotIn('rotate', self.kinds(acts))
        self.assertEqual(len(self.rt.started()), 1)

    def test_switching_account_moves_a_cut_instance_to_it(self):   # R1686: no wait for the old account's reset
        self.rt.acct = 'a'
        self.rt.account = lambda: self.rt.acct
        self.rt.account_names = lambda: ['a', 'b']
        self.tick()
        inst = self.rt.started()[0]['instance']
        (rid,) = [i['id'] for i in self.board.fold().values() if i.get('instance') == inst]   # R7216: preclaimed
        self.limit(inst, session=f'sess-{inst}', plan_usage_resets_t=self.now + 3 * 60 * M)
        self.tick()
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)                 # a is selected and held: nothing moves
        self.rt.acct = 'b'                                          # the user switches
        acts = self.tick()
        self.assertEqual(self.rt.sent(inst), [])                    # not resumed under a (refused again)
        self.assertIn('rotate', self.kinds(acts))
        self.assertEqual(len(self.rt.started()), 2)
        succ = self.rt.started()[1]
        self.assertEqual(succ['env'].get('AB_ACCOUNT'), 'b')
        reg = self.reg().data['instances']
        self.assertEqual((reg[inst]['state'], reg[inst]['successor']), ('stopped', succ['instance']))
        self.assertEqual(reg[succ['instance']]['account'], 'b')
        ho = handoff.latest_handoff(self.board, 'scripts')
        self.assertEqual([e['id'] for e in ho['released']], [rid])
        self.assertTrue(any('account a' in t for t in ho['threads']))


class RotationTests(Base):
    backlog = ('scripts',)
    def setUp(self):
        super().setUp()
        self.tick()
        self.a = self.rt.started()[0]['instance']
        self.hold(self.a)
        self.rt.finish(self.a, context_pct=4.0, context_tokens=40000)
        self.tick()

    def work_turn(self, ctx, pct=None):
        """A user note on an item it holds wakes the instance (R5216: new work wakes nobody); its turn ends at
        `ctx` context tokens."""
        rid = self.board.post('request', 'scripts', 'user', f'work at {ctx}')['id']
        self.board.claim(rid, 'scripts', self.a)
        self.board.note(rid, f'go on at {ctx}', by='user')
        self.tick()
        self.rt.finish(self.a, context_pct=ctx / 10000 if pct is None else pct, context_tokens=ctx)

    def test_old_rotate_at_pct_is_ignored(self):
        # R4530: a policy file still naming rotate_at_pct loads; a high % alone no longer rotates
        self.write_policy(max_total=3, rotate_at_pct=10)
        self.assertNotIn('rotate_at_pct', load_policy(self.fam))
        self.work_turn(90000, pct=90.0)
        self.assertNotIn('rotate', self.kinds(self.tick()))
        self.work_turn(160000)
        acts = self.tick()
        self.assertIn('rotate', self.kinds(acts))
        self.assertIn('context 160k tokens >= 150k', self.rt.sent(self.a)[-1]['text'])

    def test_successor_only_after_handoff_and_turn_end(self):
        # a turn ends at 160k tokens: the daemon asks for the hand-off turn, no successor yet
        self.work_turn(160000)
        acts = self.tick()
        self.assertIn('rotate', self.kinds(acts))
        rot = self.rt.sent(self.a)
        self.assertEqual([c['text'].split()[2] for c in rot], ['New', 'Your'])     # R11630: wake, rotate
        self.assertIn('handoff', rot[-1]['text'])
        self.assertIn('--board', rot[-1]['text'])
        self.assertEqual(len(self.rt.started()), 1)
        # the instance writes its hand-off but its turn has not ended: still no successor
        self.now += 1
        rec = handoff.write_handoff(self.board, 'scripts', self.a, 'refactor', 'run tests')
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual(self.reg().data['instances'][self.a]['state'], 'rotating')
        # turn ends -> successor starts with the successor brief; predecessor stops
        self.rt.finish(self.a, context_pct=16.1, context_tokens=161000)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        succ = self.rt.started()[1]
        self.assertIn('next instance of the workload `scripts` on the card(s)', succ['brief'])
        self.assertIn('show --latest', succ['brief'])
        self.assertEqual(succ['name'], 'fam/scripts#2')
        reg = self.reg().data['instances']
        self.assertEqual(reg[self.a]['state'], 'stopped')
        self.assertEqual(reg[self.a]['successor'], succ['instance'])
        self.assertEqual(reg[succ['instance']]['predecessor'], self.a)
        self.assertEqual(reg[succ['instance']]['reason'], 'rotate')
        self.assertTrue(rec['id'])
        # no extra start from reconcile in the same or the next tick
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        st = {s['instance']: s['state'] for s in read_statuses(self.fam)}
        self.assertEqual(st[self.a], 'ending')

    def test_successor_reads_its_own_predecessors_handoff(self):   # R4571
        """Two instances cut off at once each write a hand-off; the successor of the first must not read the
        second's (the newest) and take its item away from its own worktree: the daemon names its predecessor."""
        self.now += 1
        mine = handoff.write_handoff(self.board, 'scripts', self.a, 'mine', 'n-a')
        self.now += 1
        handoff.write_handoff(self.board, 'scripts', 'other-inst', 'theirs', 'n-other')   # written after it
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        succ = self.rt.started()[1]
        self.assertEqual(succ['env'].get('AB_PREDECESSOR'), self.a)
        self.assertIn('show --latest', succ['brief'])
        self.assertEqual(handoff.latest_handoff(self.board, 'scripts', writer=succ['env']['AB_PREDECESSOR'])['id'],
                         mine['id'])
        # later turns keep it too (env_for from the registry)
        from brickyard.daemon.core import Tick
        t = Tick(self.fam, self.rt, now=self.now)
        self.assertEqual(t.env_for('scripts', succ['instance'], None).get('AB_PREDECESSOR'), self.a)
        self.assertNotIn('AB_PREDECESSOR', self.rt.started()[0]['env'])     # a fresh start has none

    def test_self_initiated_handoff_rotates(self):
        self.now += 1
        handoff.write_handoff(self.board, 'scripts', self.a, 'x', 'y')
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        self.assertEqual(self.reg().data['instances'][self.a]['state'], 'stopped')

    def test_no_handoff_after_attempts_starts_from_plan(self):
        self.work_turn(155000)
        self.tick()     # attempt 1
        self.rt.finish(self.a, context_pct=15.6, context_tokens=156000)
        self.tick()     # attempt 2
        self.assertEqual(len(self.rt.sent(self.a)), 3)
        self.rt.finish(self.a, context_pct=15.7, context_tokens=157000)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)
        self.assertIn('no hand-off', self.reg().data['instances'][self.a]['stop_reason'])

    def test_autostart_off_waits_for_approval(self):
        self.write_policy(max_total=3, autostart_handoff=False)
        self.now += 1
        handoff.write_handoff(self.board, 'scripts', self.a, 'x', 'y')
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        key = f'rotate:scripts:{self.a}'
        self.assertIn(key, self.reg().data['held'])
        r = subprocess.run([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, 'approve', key],
                           capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=SRC, AB_NOW=str(self.now)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)


class WakeTests(Base):
    backlog = ('scripts',)
    def setUp(self):
        super().setUp()
        self.tick()
        self.a = self.rt.started()[0]['instance']
        self.hold(self.a)
        self.rt.finish(self.a)
        self.tick()

    def test_old_urgent_field_is_ignored(self):
        """R885: an `urgent` field (old logs) changes nothing: neither a notice nor a request carrying it wakes
        anyone (R5216: no request does)."""
        self.board.post('notice', 'scripts', 'user', 'fyi but urgent', urgent=True)
        self.tick()
        self.assertEqual(self.rt.sent(), [])
        rid = self.board.post('request', 'scripts', 'user', 'old style', urgent=True)['id']
        self.assertNotIn('urgent', self.board.fold()[rid])
        self.tick()
        self.assertEqual(self.rt.sent(self.a), [])

    def test_new_work_wakes_nobody_a_reply_does(self):   # R5216: the `work` wake is gone
        self.board.post('notice', 'scripts', 'user', 'fyi only')          # no wake for FYI
        self.board.post('decision', '*', 'user', 'a decision')            # no wake for decisions
        self.board.post('request', 'scripts', 'user', 'fix the bot')      # nor for new work
        self.tick()
        self.tick()
        self.assertEqual(self.rt.sent(), [])
        # a reply to a --wait request this workload posted
        ev = self.board.post('request', 'writer', 'scripts', 'need numbers', instance=self.a, wait=True)
        self.board.claim(ev['id'], 'writer', 'w1')
        self.board.done(ev['id'], 'w1', 'results/n.csv')
        self.tick()
        (first,) = self.rt.sent(self.a)
        self.assertIn('reply:', first['text'])
        self.assertIn('results/n.csv', first['text'])
        self.assertNotIn('fix the bot', first['text'])
        # nothing new: no more wakes
        self.rt.finish(self.a)
        self.tick()
        self.tick()
        self.assertEqual(len(self.rt.sent(self.a)), 1)

    def test_question_to_user_wakes_asker_without_wait(self):
        """R561: a question an instance posts to the user wakes it when answered, even without --wait."""
        q = self.board.post('request', 'user', 'scripts', 'how to install the watchdog?', instance=self.a)
        self.assertFalse(self.board.fold()[q['id']]['wait'])
        self.assertEqual(self.board.fold()[q['id']]['poster'], self.a)
        self.tick()
        n0 = len(self.rt.sent(self.a))
        note = self.board.note(q['id'], 'option B, but keep the log', by='user')   # answered with a note
        self.tick()
        sent = self.rt.sent(self.a)
        self.assertEqual(len(sent), n0 + 1)
        self.assertIn(f'user note {note["seq"]} on your question {q["id"]}', sent[-1]['text'])
        self.rt.finish(self.a)
        self.tick()
        self.board.claim(q['id'], 'user', 'ui')
        self.board.done(q['id'], 'ui', 'use option B')
        self.tick()                                                # the next tick wakes the asker
        sent = self.rt.sent(self.a)
        self.assertEqual(len(sent), n0 + 2)
        self.assertIn(f'reply: {q["id"]}', sent[-1]['text'])
        self.assertIn('use option B', sent[-1]['text'])

    def test_user_note_after_claim_wakes_the_holder(self):
        """R532: a user note on an item an instance already claimed wakes that instance."""
        ev = self.board.post('request', 'scripts', 'user', 'do the thing')
        self.board.claim(ev['id'], 'scripts', self.a)
        self.tick()
        self.rt.finish(self.a)
        self.tick()
        n0 = len(self.rt.sent(self.a))
        self.board.note(ev['id'], 'scripts note from me', by='scripts', instance=self.a)   # its own: no wake
        self.tick()
        self.assertEqual(len(self.rt.sent(self.a)), n0)
        note = self.board.note(ev['id'], 'please also update the docs', by='user')
        self.tick()
        sent = self.rt.sent(self.a)
        self.assertEqual(len(sent), n0 + 1)
        self.assertIn(f'user note {note["seq"]} on {ev["id"]}', sent[-1]['text'])
        self.assertIn('please also update the docs', sent[-1]['text'])

    def test_note_for_a_card_no_live_instance_holds_wakes_nobody(self):
        """R13880: the fallback to any idle instance of the workload is gone: a user note on a card held by an
        instance that is not live does not wake another idle instance; a later note on that one's own card still
        wakes it with only its own line."""
        gone = self.board.post('request', 'scripts', 'user', 'held by a gone one')['id']
        self.board.claim(gone, 'scripts', 'ghost-1')
        own = self.board.post('request', 'scripts', 'user', 'mine')['id']
        self.board.claim(own, 'scripts', self.a)
        self.tick()
        n0 = len(self.rt.sent(self.a))
        self.board.note(gone, 'nobody to read this now', by='user')
        self.tick()
        self.assertEqual(len(self.rt.sent(self.a)), n0)
        self.board.note(own, 'for you', by='user')
        self.tick()
        sent = self.rt.sent(self.a)
        self.assertEqual(len(sent), n0 + 1)
        self.assertIn('for you', sent[-1]['text'])
        self.assertNotIn('nobody to read this now', sent[-1]['text'])

    def test_instance_waiting_on_user_gets_no_new_work(self):
        """R1682: an idle instance that holds a claim and has an unanswered question to the user is not handed a
        second task; the answer still reaches it. R5216: new work never goes to an idle instance by wake."""
        ev = self.board.post('request', 'scripts', 'user', 'do the thing')
        self.board.claim(ev['id'], 'scripts', self.a)
        q = self.board.post('request', 'user', 'scripts', f'A or B for {ev["id"]}?', instance=self.a)
        self.tick()
        n0 = len(self.rt.sent(self.a))
        new = self.board.post('request', 'scripts', 'user', 'another thing')
        self.tick()
        self.tick()
        self.assertEqual(len(self.rt.sent(self.a)), n0)
        self.board.claim(q['id'], 'user', 'ui')
        self.board.done(q['id'], 'ui', 'B')
        self.tick()
        sent = self.rt.sent(self.a)
        self.assertEqual(len(sent), n0 + 1)
        self.assertIn(f'reply: {q["id"]}', sent[-1]['text'])
        self.assertNotIn('another thing', sent[-1]['text'])
        # it resumes its own task; once that is done, no wake hands it the new work
        self.board.done(ev['id'], self.a, 'did it with B')
        self.rt.finish(self.a)
        self.tick()
        self.assertEqual(len(self.rt.sent(self.a)), n0 + 1)
        self.assertEqual(self.board.fold()[new['id']]['state'], 'open')

    def test_unblock_wakes_no_idle_instance(self):
        # R13913: one card per instance: the idle instance holds its own card, so an unblocked card is not pointed
        # at it; `unblock` is a notify proposal (never held) and backlog scale starts a fresh instance for it
        r1 = self.board.post('request', 'writer', 'scripts', 'dep')
        r2 = self.board.post('request', 'scripts', 'user', 'after dep', after=[r1['id']])
        self.board.claim(r1['id'], 'writer', 'w1')
        self.board.done(r1['id'], 'w1', 'ok')
        self.tick()                   # ready now: no wake for new work (R5216)
        self.tick(advance=31 * M)     # unblocked but unclaimed past unblock_after
        self.assertEqual(self.rt.sent(self.a), [])
        self.assertNotIn(f'unblock:{r2["id"]}', self.reg().data['held'])


class PauseTests(Base):
    rows = ('| scripts | long | ai | running | 1 | | |',)

    def test_a_row_that_still_says_job_runs_as_long(self):   # R2108: the job kind is gone
        self.write_spec('| scripts | long | ai | running | 1 | | |', '| oneoff | job | ai | running | 1 | | |')
        self.board.post('request', 'oneoff', 'user', 'compare runs', 'compare A and B')
        self.tick()
        one = [c for c in self.rt.started() if c['workload'] == 'oneoff']
        self.assertEqual(len(one), 1)
        self.assertNotIn('one-off job instance', one[0]['brief'])
        rec = self.reg().data['instances'][one[0]['instance']]
        self.assertEqual((rec['kind'], rec['role']), ('long', 'peer'))
        self.assertNotIn('job', rec)

    def test_pause_idle_instance_stops_it(self):
        x = self.board.post('request', 'scripts', 'user', 'work')['id']   # R7216: it starts only with an item
        self.tick()
        a = self.rt.started()[0]['instance']
        self.rt.finish(a)
        self.tick()                               # holding x over its turn's end, it stays (R5253)
        self.board.done(x, a, result='done')      # then hands it in: idle, holding nothing
        self.write_spec('| scripts | long | ai | paused | 1 | | |')
        self.tick()
        self.assertEqual(self.reg().data['instances'][a]['state'], 'stopped')
        self.assertEqual(self.rt.sent(), [])      # idle, no claims: stopped without a turn
        # an instance holding nothing has done its one task and is stopped for that (R5253), before a pause
        # decision is needed; paused, nothing new starts
        self.assertEqual(len(self.rt.started()), 1)

    def test_cap_pause_with_claims_puts_them_back_without_a_turn(self):
        """R7214 (user answer R7181): no hand-off turn on pause (stop_handoff / daemon-pause are gone): the paused
        instance's card goes back to the queue and it stops; a `stop_handoff` left in the policy is ignored."""
        self.write_spec('| scripts | long | ai | running | 1 | | |', '| writer | long | ai | running | 1 | | |')
        self.board.post('request', 'scripts', 'user', 'work')        # R7216: each starts only with an item,
        r = self.board.post('request', 'writer', 'user', 'long thing')   # claimed for it
        self.tick()
        a, w = [c['instance'] for c in self.rt.started()]
        self.assertEqual(self.board.fold()[r['id']]['instance'], w)
        self.rt.finish(a)
        self.rt.finish(w)
        self.tick()
        self.write_policy(max_total=1, stop_handoff='always')   # over the cap now: the lowest-priority one is paused
        acts = self.tick()
        self.assertIn('stop_requested', self.kinds(acts))
        self.assertEqual(self.rt.sent(w), [])
        self.assertEqual(self.reg().data['instances'][w]['state'], 'stopped')
        self.assertEqual(self.reg().data['instances'][a]['state'], 'active')
        self.assertEqual(self.board.fold()[r['id']]['state'], 'open')   # back in the queue
        self.tick()
        self.assertEqual(len(self.rt.started()), 2)                      # not restarted: still over the cap

    def test_idle_pause_while_spec_says_running_is_left_for_the_user(self):
        """R5253: a daemon instance holding nothing ends after its turn (one task per instance), so the idle
        instance here is one the daemon did not start (a session reporting its own status): idle past idle_after
        with no backlog, the pause is proposed but left for the user while the spec says running."""
        write_status(self.fam, 'scripts', 'manual', 'idle', now=self.now)
        self.tick()
        self.assertEqual(self.rt.started(), [])                          # it counts as the live instance
        write_status(self.fam, 'scripts', 'manual', 'idle', now=self.now + 3 * 3600)
        self.tick(advance=3 * 3600)
        held = self.reg().data['held']
        self.assertIn('pause:scripts', held)
        self.assertIn('spec says running', held['pause:scripts']['reason'])
        self.assertEqual(self.rt.started(), [])


class RestartTests(Base):
    backlog = ('scripts',)
    def test_restart_does_not_double_start(self):
        self.tick()
        self.assertEqual(len(self.rt.started()), 1)
        self.hold(self.rt.started()[0]['instance'])   # else its turn, unknown to rt2, ends it: one task each
        rt2 = FakeRuntime()       # a new daemon process: knows nothing in memory
        rt2.n = 100
        self.tick(rt=rt2)
        self.tick(rt=rt2)
        self.assertEqual(rt2.started(), [])
        self.assertEqual(len(self.reg().active()), 1)

    def test_restart_after_daemon_was_down_longer_than_stale_after(self):
        self.tick()
        self.tick(advance=3 * 3600, rt=FakeRuntime())     # statuses went stale while the daemon was down
        self.assertEqual(len(self.rt.started()), 1)
        self.assertEqual(len(self.reg().active()), 1)

    def test_crash_between_record_and_launch_is_marked_failed(self):
        class Boom(FakeRuntime):
            def start(self, *a, **k):
                raise OSError('exe missing')
        boom = Boom()
        self.tick(rt=boom)
        recs = list(self.reg().data['instances'].values())
        self.assertEqual([r['state'] for r in recs], ['failed'])
        self.assertIn('exe missing', recs[0]['stop_reason'])
        self.tick(rt=boom)       # same proposal: not retried blindly
        self.assertEqual(len(self.reg().data['instances']), 1)

    def test_record_without_launch_is_failed_on_restart(self):
        self.tick()
        reg = self.reg()
        a = next(iter(reg.data['instances']))
        reg.data['instances'][a]['state'] = 'starting'      # as if the daemon died right after recording
        reg.data['instances'][a]['handle'] = {'instance': a}
        reg.save()
        self.tick(rt=FakeRuntime())
        self.assertEqual(self.reg().data['instances'][a]['state'], 'failed')

    def test_registry_persistence_and_action_log(self):
        self.tick()
        a = self.rt.started()[0]['instance']
        self.hold(a)
        self.rt.finish(a, context_pct=33.0, tokens=1234, cost_usd=0.5)
        self.tick()
        reg = Registry(self.fam)
        rec = reg.data['instances'][a]
        for k in ('id', 'workload', 'name', 'state', 'handle', 'started_t', 'turn', 'context_pct', 'cost_usd'):
            self.assertIn(k, rec)
        self.assertEqual((rec['workload'], rec['state'], rec['context_pct'], rec['tokens']),
                         ('scripts', 'active', 33.0, 1234))
        self.assertEqual(rec['handle']['session'], f'sess-{a}')
        self.assertFalse(rec['turn']['running'])
        acts = [e['action'] for e in reg.actions()]
        self.assertEqual(acts[:4], ['approve', 'preclaim', 'start', 'turn_end'])   # R7216: always preclaimed
        st = {s['instance']: s for s in read_statuses(self.fam)}
        self.assertEqual((st[a]['state'], st[a]['context_pct'], st[a]['cost_usd']), ('idle', 33.0, 0.5))


    def test_registry_save_merges_what_another_writer_changed_meanwhile(self):
        """R15612: two processes holding the registry side by side (the daemon's and the owner executor's ticks,
        no lock over a tick) each write only what they changed; on the same key the later save wins."""
        first = Registry(self.fam)
        first.data['instances'] = {'a': {'id': 'a', 'state': 'active', 'turn': {'n': 1}},
                                   'b': {'id': 'b', 'state': 'active'}}
        first.data['held'] = {'merge:x': {'reason': 'r'}, 'start:y': {'reason': 'r'}}
        first.save()
        daemon, executor = Registry(self.fam), Registry(self.fam)
        executor.data['instances']['a']['turn']['n'] = 2
        executor.data['instances']['c'] = {'id': 'c', 'state': 'starting'}
        executor.data['held'].pop('start:y')
        executor.data['executor_tick'] = 5.0
        executor.save()
        daemon.data['last_tick'] = 7.0
        daemon.data['instances']['a']['status'] = {'state': 'idle'}
        daemon.data['instances'].pop('b')
        daemon.data['held']['merge:z'] = {'reason': 'q'}
        daemon.save()
        daemon.data['instances']['a']['status'] = {'state': 'working'}    # a second save of the same object
        daemon.save()
        got = Registry(self.fam).data
        self.assertEqual(sorted(got['instances']), ['a', 'c'])
        self.assertEqual(got['instances']['a']['turn'], {'n': 2})
        self.assertEqual(got['instances']['a']['status'], {'state': 'working'})
        self.assertEqual(sorted(got['held']), ['merge:x', 'merge:z'])
        self.assertEqual((got['last_tick'], got['executor_tick']), (7.0, 5.0))


class ServicePortTests(Base):
    """R14985: the daemon's global tick reaches the board only through the board service (boardport.owner_port;
    tests: AB_BOARD_TRANSPORT=inproc, memberwork.handle answering in this process)."""
    BOARD_FILES = ('board.jsonl', 'snapshot.json', 'board.lock')

    def watch_board_files(self):
        """-> ([board files opened outside a service call (memberwork.handle) and outside reconcile (the plan
        upkeep: its own card)], [those opened inside: the spy sees them at all])."""
        import builtins
        from brickyard import memberwork
        from brickyard.daemon import core
        bdir = os.path.normcase(os.path.join(self.fam, '_board'))
        depth, seen, inside = [0], [], []

        def allowed(fn):
            def run(*a, **kw):
                depth[0] += 1
                try:
                    return fn(*a, **kw)
                finally:
                    depth[0] -= 1
            return run

        def note(path):
            p = os.path.normcase(os.path.abspath(str(path)))
            if p.startswith(bdir) and (os.path.basename(p) in self.BOARD_FILES or any(
                    os.sep + d + os.sep in p + os.sep for d in ('alive', 'archive'))):
                (inside if depth[0] else seen).append(p)
        real_open, real_listdir = builtins.open, os.listdir

        def spy_open(path, *a, **kw):
            if isinstance(path, (str, bytes, os.PathLike)):
                note(path)
            return real_open(path, *a, **kw)

        def spy_listdir(path='.'):
            note(path)
            return real_listdir(path)
        for target, name, fn in ((memberwork, 'handle', allowed(memberwork.handle)),
                                 (core, 'reconcile', allowed(core.reconcile)),
                                 (builtins, 'open', spy_open), (os, 'listdir', spy_listdir)):
            patcher = mock.patch.object(target, name, fn)
            patcher.start()
            self.addCleanup(patcher.stop)
        return seen, inside

    def test_global_tick_opens_no_board_file(self):
        self.board.post('request', 'scripts', 'user', 'ready work')
        waiting = self.hold('fake-x')
        self.board.wait(waiting, 'fake-x', ['merges:1'], 'waits for a merge', deadline_s=86400)
        q = self.board.post('request', 'user', 'scripts', 'a question?')['id']
        self.board.claim(q, 'user', 'ui')
        self.board.done(q, 'ui', 'yes')
        seen, inside = self.watch_board_files()
        acts = self.tick()
        self.tick()
        self.assertEqual(seen, [])
        self.assertTrue(inside)
        self.assertIn('start', self.kinds(acts))
        errors = [e for e in self.reg().actions() if e['action'].endswith('_error')]
        self.assertEqual(errors, [])

    def test_no_service_no_global_step(self):
        from brickyard.boardclient import ServiceError
        from brickyard.daemon import boardport, core
        self.board.post('request', 'scripts', 'user', 'ready work')
        core.SERVICE_DOWN.pop(os.path.abspath(self.fam), None)
        with mock.patch.object(boardport.RemoteBoard, '_inproc', side_effect=ServiceError('no board service')):
            acts = self.tick() + self.tick()
        self.assertEqual(self.kinds(acts), ['board_service_wait'])     # one line per wait, no step ran
        self.assertEqual(self.rt.started(), [])
        self.assertIn('start', self.kinds(self.tick()))                 # the service is back: the tick runs
        self.assertNotIn(os.path.abspath(self.fam), core.SERVICE_DOWN)


class DryRunTests(Base):
    def test_dry_run_prints_and_writes_nothing(self):
        before = sorted(os.listdir(self.fam))
        r = subprocess.run([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, '--runtime', 'fake',
                            'tick', '--dry-run'], capture_output=True, text=True, encoding='utf-8',
                           env=dict(os.environ, PYTHONPATH=SRC, AB_NOW=str(T0)))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('[dry-run] approve start:scripts (by policy)', r.stdout)
        self.assertIn('[dry-run] start `scripts` as fake-1 name=fam/scripts#1 reason=start', r.stdout)
        self.assertIn('$ fake start fake-1 workload=scripts', r.stdout)
        self.assertEqual(sorted(os.listdir(self.fam)), before)
        self.assertFalse(os.path.exists(os.path.join(self.fam, '_runtime')))
        self.assertFalse(os.path.exists(os.path.join(self.fam, '_board', 'decisions.jsonl')))
        self.assertFalse(os.path.exists(os.path.join(self.fam, '_status')))

    def test_dry_run_in_process_has_no_runtime_side_effects(self):
        acts = self.tick(dry_run=True)
        self.assertEqual(self.rt.calls, [])
        self.assertTrue(all(a.get('dry_run') for a in acts))
        self.assertIn('start', self.kinds(acts))

    def test_dry_run_without_a_board_service_starts_none(self):
        """R18800: a dry run whose reconcile finds no board service skips the round and starts no process (it
        started a real board service for a test's temp family, left running after the folder was deleted)."""
        from brickyard import boardsvc
        from brickyard.boardclient import ServiceError
        from brickyard.daemon import core

        def down(*a, **k):
            raise ServiceError('no board service recorded')
        started = []
        with mock.patch.dict(os.environ, {'AB_BOARDSVC': 'on'}), mock.patch.object(core, 'reconcile', down), \
                mock.patch.object(boardsvc, 'ensure', lambda fdir, spawn=None: started.append(fdir) or ('start', 'x')):
            acts = self.tick(dry_run=True)
        self.assertIn('reconcile_skipped', self.kinds(acts))
        self.assertEqual(started, [])

    def test_load_runtime(self):
        self.assertIsInstance(load_runtime('fake'), FakeRuntime)
        rt = load_runtime('adapters/claude_code/runtime_claude.py:ClaudeRuntime', {'dry_run': True, 'exe': 'x.exe'},
                          REPO)
        self.assertEqual(rt.name, 'claude-code')


# ---------------------------------------------------------------- Claude adapter (canned, no process)
STREAM = '\n'.join(json.dumps(o) for o in [
    {'type': 'system', 'subtype': 'init', 'session_id': '11111111-2222-3333-4444-555555555555', 'model': 'claude-opus-5-5',
     'cwd': 'C:/p', 'tools': ['Read'], 'permissionMode': 'acceptEdits'},
    {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed', 'utilization': 0.42,
                                                     'rateLimitType': 'five_hour'}},
    {'type': 'assistant', 'parent_tool_use_id': None, 'session_id': '11111111-2222-3333-4444-555555555555',
     'message': {'model': 'claude-opus-5-5', 'usage': {'input_tokens': 10, 'cache_read_input_tokens': 150000,
                                                        'cache_creation_input_tokens': 40, 'output_tokens': 300}}},
    {'type': 'assistant', 'parent_tool_use_id': 'toolu_x', 'message': {'model': 'claude-haiku-4-5',
                                                                       'usage': {'input_tokens': 900000}}},
    {'type': 'assistant', 'parent_tool_use_id': None,
     'message': {'model': 'claude-opus-5-5', 'usage': {'input_tokens': 50, 'cache_read_input_tokens': 199950,
                                                        'cache_creation_input_tokens': 0, 'output_tokens': 20}}},
    {'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 4, 'result': 'done: R12',
     'session_id': '11111111-2222-3333-4444-555555555555', 'total_cost_usd': 0.8123,
     'usage': {'input_tokens': 60, 'cache_read_input_tokens': 350000, 'cache_creation_input_tokens': 40,
               'output_tokens': 320},
     'modelUsage': {'claude-opus-5-5': {'contextWindow': 1000000, 'costUSD': 0.8123}}},
])


class ClaudeAdapterTests(unittest.TestCase):
    def setUp(self):
        import runtime_claude
        self.rc = runtime_claude
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = runtime_claude.ClaudeRuntime(exe='C:/bin/claude.exe', dry_run=True, log_dir=self.tmp.name)
        self.env = {'AB_BOARD': 'C:/p/.planning/fam/_board', 'AB_WORKLOAD': 'scripts',
                    'AB_INSTANCE': '11111111-2222-3333-4444-555555555555'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_command(self):
        a = self.rt.build_args('11111111-2222-3333-4444-555555555555', self.tmp.name, self.env, True,
                               'fam/scripts#1', {'max_usd': 4.5})
        self.assertEqual(a[:5], ['C:/bin/claude.exe', '-p', '--output-format', 'stream-json', '--verbose'])
        self.assertEqual(a[a.index('--session-id') + 1], '11111111-2222-3333-4444-555555555555')
        self.assertNotIn('--resume', a)
        self.assertEqual(a[a.index('--name') + 1], 'fam/scripts#1')
        self.assertEqual(a[a.index('--permission-mode') + 1], 'acceptEdits')
        self.assertEqual(a[a.index('--permission-prompts') + 1], 'none')
        allowed = a[a.index('--allowedTools') + 1:a.index('--allowedTools') + 4]
        self.assertTrue(allowed[0].startswith('Bash(python ') and allowed[0].endswith('abx.py *)'), allowed)
        self.assertNotIn('Bash(bash ~/.claude/scripts/pln_pointer_arm.sh *)', allowed)   # R1422: no arming
        self.assertEqual(a[a.index('--max-budget-usd') + 1], '4.50')
        for bad in ('--dangerously-skip-permissions', 'bypassPermissions', 'auto'):
            self.assertNotIn(bad, a)

    def test_system_prompt_file_flag(self):   # R4334: the brief's rules, on every process of the instance
        f = os.path.join(self.tmp.name, 'rules.md')
        with open(f, 'w', encoding='utf-8') as fh:
            fh.write('rules')
        self.assertTrue(self.rc.ClaudeRuntime.system_prompt_file)
        for first in (True, False):
            a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_SYSTEM_PROMPT_FILE=f), first)
            self.assertEqual(a[a.index('--append-system-prompt-file') + 1], f)
        a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_SYSTEM_PROMPT_FILE=f + '.gone'), True)
        self.assertNotIn('--append-system-prompt-file', a)

    def test_item_model_flag(self):   # R883: AB_MODEL (the item's model) -> --model; a configured model wins
        a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_MODEL='m-big'), True)
        self.assertEqual(a[a.index('--model') + 1], 'm-big')
        rt = self.rc.ClaudeRuntime(exe='C:/bin/claude.exe', dry_run=True, model='m-fixed')
        a = rt.build_args('x', self.tmp.name, dict(self.env, AB_MODEL='m-big'), False)
        self.assertEqual(a[a.index('--model') + 1], 'm-fixed')
        from brickyard.accounts import CLI_DEFAULT_MODEL   # R14570: the stored default was refused: no --model
        self.assertNotIn('--model', self.rt.build_args('x', self.tmp.name, dict(self.env, AB_MODEL=CLI_DEFAULT_MODEL),
                                                       True))

    def test_item_effort_flag_and_refusal(self):   # R4221: AB_EFFORT -> --effort; a refusal is marked
        a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_EFFORT='high'), True)
        self.assertEqual(a[a.index('--effort') + 1], 'high')
        self.assertNotIn('--effort', self.rt.build_args('x', self.tmp.name, dict(self.env), True))
        self.assertTrue(self.rc._EFFORT_REFUSED.search("Effort level 'xhigh' is not supported for this model"))
        self.assertTrue(self.rc._EFFORT_REFUSED.search('Invalid value for --effort: must be one of low, high'))
        self.assertFalse(self.rc._EFFORT_REFUSED.search('Done: lowered the effort estimate in the plan.'))

    def test_lean_startup_flags(self):   # R239
        a = self.rt.build_args('x', self.tmp.name, self.env, True)
        tools = a[a.index('--tools') + 1].split(',')
        for t in ('Bash', 'Read', 'Edit', 'Write', 'Grep', 'Glob', 'ToolSearch', 'Agent'):
            self.assertIn(t, tools)
        self.assertNotIn('Skill', tools)
        self.assertIn('--disable-slash-commands', a)
        self.assertNotIn('--strict-mcp-config', a)   # no --mcp-config given: keep the user's MCP servers
        self.assertFalse(any(x.startswith('Skill(') for x in a))
        for extra in (['--mcp-config', 'C:/m.json'], ['--mcp-config=C:/m.json']):
            rt = self.rc.ClaudeRuntime(exe='C:/bin/claude.exe', dry_run=True, extra_args=extra)
            a = rt.build_args('x', self.tmp.name, self.env, False)
            self.assertIn('--strict-mcp-config', a)
            self.assertEqual(a[-len(extra):], extra)
        rt = self.rc.ClaudeRuntime(exe='C:/bin/claude.exe', dry_run=True, tools=None, slash_commands=True,
                                   strict_mcp_config=False, extra_args=['--mcp-config', 'C:/m.json'])
        a = rt.build_args('x', self.tmp.name, self.env, True)
        for flag in ('--tools', '--disable-slash-commands', '--strict-mcp-config'):
            self.assertNotIn(flag, a)
        p = self.rc.ClaudeProtocol(exe='C:/bin/claude.exe', dry_run=True, tools=['Bash'])   # resident path
        a = p.argv('x', self.tmp.name, self.env)
        self.assertEqual(a[a.index('--tools') + 1], 'Bash')

    def hooks_of(self, env, first=True, resident=False):
        a = self.rt.build_args('x', self.tmp.name, env, first, resident=resident)
        return json.loads(a[a.index('--settings') + 1])['hooks']

    def test_one_hook_per_event(self):   # R9589: hook_entry.py dispatches; was 3 processes before an Edit, 2 after
        for env in (self.env, dict(self.env, AB_ROTATE_TOKENS='150000')):
            for first in (True, False):
                hooks = self.hooks_of(env, first)
                self.assertEqual(sorted(hooks), ['PostToolUse', 'PreToolUse'])
                for ev in hooks:
                    self.assertEqual(len(hooks[ev]), 1)
                    self.assertEqual(len(hooks[ev][0]['hooks']), 1)
                    h = hooks[ev][0]['hooks'][0]
                    self.assertEqual(h['type'], 'command')
                    self.assertIn('hook_entry.py', h['command'])
                for gone in ('handoff_hook.py', 'plan_write_guard.py', 'action_rules_hook.py', 'modify_guard.py',
                             'knowledge_rules_hook.py'):
                    self.assertNotIn(gone, json.dumps(hooks))

    def test_resident_hooks_go_to_the_supervisor(self):   # R9589: no process per tool call
        from brickyard.resident import PORT_TOKEN
        hooks = self.hooks_of(self.env, resident=True)
        for ev in ('PreToolUse', 'PostToolUse'):
            h = hooks[ev][0]['hooks'][0]
            self.assertEqual((h['type'], h['url']), ('http', f'http://127.0.0.1:{PORT_TOKEN}/hook'))
            self.assertEqual(h['headers'], {'X-AB-Resident': '1'})
        self.assertNotIn('--board', json.dumps(hooks))    # the supervisor knows its board from its own environment

    def test_checkpoint_settings_only_when_the_daemon_sets_a_limit(self):   # R299, R4440
        # with the limit, PostToolUse has no matcher (every tool, Read/Grep too); without it only the action rules' tools
        self.assertIn('matcher', self.hooks_of(self.env)['PostToolUse'][0])
        self.assertIn('matcher', self.hooks_of(dict(self.env, AB_CHECKPOINT_S='600'))['PostToolUse'][0])   # R6530
        for first in (True, False):
            self.assertNotIn('matcher', self.hooks_of(dict(self.env, AB_ROTATE_TOKENS='150000'), first)['PostToolUse'][0])

    def test_plan_write_guard_on_every_instance(self):   # R1168
        for env in (self.env, dict(self.env, AB_ROTATE_TOKENS='150000'), {}):
            for first in (True, False):
                self.assertIn('Write', self.hooks_of(env, first)['PreToolUse'][0]['matcher'].split('|'))

    def test_action_rules_hook_on_every_instance(self):   # R574
        for env in (self.env, dict(self.env, AB_ROTATE_TOKENS='150000')):
            hooks = self.hooks_of(env)
            if not env.get('AB_ROTATE_TOKENS'):
                self.assertEqual(hooks['PostToolUse'][0]['matcher'], 'Read|Edit|Write|MultiEdit|Bash|PowerShell')  # R3406
            # R7212: Bash|PowerShell|Edit|Write|MultiEdit, with the modify guard's tools (the instance has a board)
            self.assertEqual(hooks['PreToolUse'][0]['matcher'],
                             'Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell')

    def test_action_rules_matcher_takes_family_skill_tools(self):   # R4033
        fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(os.path.join(fam, 'skills', 'research'))
        with open(os.path.join(fam, 'skills', 'research', 'RULE.md'), 'w', encoding='utf-8') as f:
            f.write('---\norder: 70\nbrief: you search the web\nstale_if: never\nhead: Before searching\n'
                    'when: first web search\ntrigger:\n  - PreToolUse WebSearch input query\n'
                    '  - PreToolUse WebFetch input url\n---\nread knowledge first\n')
        hooks = self.hooks_of(dict(self.env, AB_BOARD=os.path.join(fam, '_board')))
        self.assertEqual(hooks['PreToolUse'][0]['matcher'],
                         'Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|WebSearch|WebFetch')
        self.assertEqual(hooks['PostToolUse'][0]['matcher'], 'Read|Edit|Write|MultiEdit|Bash|PowerShell')

    def test_modify_guard_on_every_board_instance(self):   # R3580
        a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_FAMILY_DIR='C:/p/.planning/fam'), True)
        s = json.loads(a[a.index('--settings') + 1])
        g = s['hooks']['PreToolUse'][0]
        self.assertTrue(set('Write|Edit|MultiEdit|NotebookEdit'.split('|')) <= set(g['matcher'].split('|')))
        cmd = g['hooks'][0]['command']
        for part in ('hook_entry.py', '--board C:/p/.planning/fam/_board',
                     '--instance 11111111-2222-3333-4444-555555555555', '--family-dir C:/p/.planning/fam'):
            self.assertIn(part, cmd)
        self.assertIs(s['disableAllHooks'], False)     # a project settings file cannot switch the guard off
        hooks = self.hooks_of({})      # no board (a run outside the daemon): no guard
        self.assertNotIn('--board', json.dumps(hooks))
        self.assertNotIn('NotebookEdit', hooks['PreToolUse'][0]['matcher'])

    def test_unauthorized_instance_loses_the_git_rules_that_change_a_repo(self):   # R3580
        from brickyard.board import Board
        root = self.tmp.name.replace('\\', '/')
        fam, repo, wt = root + '/plans/fam', root + '/proj', root + '/proj-wt'
        os.makedirs(repo + '/.git')
        b = Board(fam + '/_board')
        b.ensure()
        inst = 'inst-1'
        ok = b.post('request', 'w', 'user', 'may', '', modify=True)['id']
        no = b.post('request', 'w', 'user', 'may not', '', modify=False)['id']
        env = {'AB_BOARD': b.root, 'AB_INSTANCE': inst, 'AB_WORKLOAD': 'w', 'AB_FAMILY_DIR': fam,
               'AB_PLAN_DIR': fam, 'AB_WORKTREE': wt, 'AB_WORKTREE_REPO': repo, 'AB_WORKTREE_BRANCH': 'w/x'}
        from unittest import mock
        p = mock.patch.dict(os.environ, {'AB_GLOBAL_POLICY': 'off'})
        p.start()
        self.addCleanup(p.stop)

        def rules(flag):
            a = self.rt.build_args(inst, self.tmp.name, env, True)
            i = a.index(flag) + 1
            j = next((k for k in range(i, len(a)) if a[k].startswith('--')), len(a))
            return a[i:j]
        b.claim(ok, 'w', inst)
        before = rules('--allowedTools')
        self.assertIn(f'Bash(git -C {repo} commit *)', before)
        b.claim(no, 'w', inst)
        allow, deny = rules('--allowedTools'), rules('--disallowedTools')
        for t in before:
            changes = t.startswith('Bash(git -C ') and not t.startswith(f'Bash(git -C {fam} ') and \
                t.split(' ')[3].rstrip('*)') not in ('status', 'diff', 'log', 'show', 'branch')
            self.assertEqual(t not in allow, changes, t)
        self.assertIn(f'Bash(git -C {fam} commit *)', allow)        # knowledge is still committed
        self.assertIn(f'Bash(git -C {repo} status*)', allow)
        # R17510: no deny rule per repo or verb (Claude Code copies them into the context); the hook refuses them
        # (test_modify_guard.GitGuard), knowing the worktree from its command line
        self.assertFalse([t for t in deny if '(git ' in t])
        cmd = self.hooks_of(env)['PreToolUse'][0]['hooks'][0]['command']
        self.assertIn(f'--worktree {wt} --worktree-repo {repo}', cmd)
        # R3905: Code blocklist only: git in a repo that is no code repo (an output repo) keeps its rules
        out_repo = root + '/proj-data'
        self.rt.allowed = list(self.rt.allowed) + [f'Bash(git -C {out_repo} commit *)']
        self.assertIn(f'Bash(git -C {out_repo} commit *)', rules('--allowedTools'))

    def test_auto_memory_off_for_every_instance(self):   # R1853
        for env in (self.env, dict(self.env, AB_ROTATE_TOKENS='150000')):
            for first in (True, False):
                a = self.rt.build_args('x', self.tmp.name, env, first)
                self.assertIs(json.loads(a[a.index('--settings') + 1])['autoMemoryEnabled'], False)
        self.assertEqual(self.rt.child_env({})['CLAUDE_CODE_DISABLE_AUTO_MEMORY'], '1')
        text = '\n'.join(self.rt.setup_steps('w', 'C:/p/.planning/fam', 'C:/p'))   # preferences moved into the brief
        for s in ("in the item's language", 'knowledge/'):
            self.assertIn(s, text)
        self.assertNotIn('Co-Authored-By', text)   # R1985: that rule was for one task, not a standing preference

    def test_no_attribution_reminder_and_unused_subagents_off(self):   # R6160
        for env in (self.env, dict(self.env, AB_ROTATE_TOKENS='150000')):
            for first in (True, False):
                a = self.rt.build_args('x', self.tmp.name, env, first)
                s = json.loads(a[a.index('--settings') + 1])
                self.assertEqual(s['attribution'], {'commit': '', 'pr': ''})
                i = a.index('--disallowedTools') + 1
                j = next((k for k in range(i, len(a)) if a[k].startswith('--')), len(a))
                for t in ('Agent(statusline-setup)', 'Agent(Plan)'):
                    self.assertEqual(a[i:j].count(t), 1)
                for t in ('Agent(Explore)', 'Agent(general-purpose)', 'Agent'):
                    self.assertNotIn(t, a[i:j])

    def test_telemetry_reports_context_tokens(self):
        objs = [{'type': 'assistant', 'message': {'model': 'claude-opus-5-5', 'usage': {
                    'input_tokens': 10, 'cache_read_input_tokens': 150000, 'cache_creation_input_tokens': 5}}},
                {'type': 'result', 'subtype': 'success', 'total_cost_usd': 0.1}]
        tele = self.rc.telemetry_from_events(objs)
        self.assertEqual(tele['context_tokens'], 150015)
        self.assertEqual(tele['context_pct'], 15.0)

    def test_resume_command(self):
        a = self.rt.build_args('11111111-2222-3333-4444-555555555555', self.tmp.name, self.env, False)
        self.assertEqual(a[a.index('--resume') + 1], '11111111-2222-3333-4444-555555555555')
        self.assertNotIn('--session-id', a)
        self.assertNotIn('--name', a)
        self.assertNotIn('--max-budget-usd', a)

    def test_add_dir_for_plan_outside_workdir(self):
        env = dict(self.env, AB_FAMILY_DIR=os.path.join(self.tmp.name, 'elsewhere'))
        wd = os.path.join(self.tmp.name, 'wd')
        a = self.rt.build_args('x', wd, env, True)
        self.assertEqual(a[a.index('--add-dir') + 1], os.path.join(self.tmp.name, 'elsewhere').replace(os.sep, '/'))
        a = self.rt.build_args('x', self.tmp.name, dict(self.env, AB_FAMILY_DIR=os.path.join(self.tmp.name, 'in')),
                               True)
        self.assertNotIn('--add-dir', a)

    def test_dry_run_start_and_send_launch_nothing(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            h = self.rt.start('11111111-2222-3333-4444-555555555555', 'scripts', 'brief', self.tmp.name, self.env,
                              'fam/scripts#1')
            h2 = self.rt.send(h, 'wake', self.tmp.name, self.env)
        self.assertIsNone(h['pid'])
        self.assertTrue(h['dry_run'])
        self.assertEqual(h2['turn'], 2)
        out = buf.getvalue()
        self.assertIn('--session-id 11111111-2222-3333-4444-555555555555', out)
        self.assertIn('--resume 11111111-2222-3333-4444-555555555555', out)
        self.assertIn('turn-1.prompt.md', out)
        self.assertIn('turn-2.jsonl', out)
        self.assertEqual(os.listdir(self.tmp.name), [])          # no prompt/log files either
        self.assertFalse(self.rt.alive(h))

    def test_parse_stream_json(self):
        t = self.rc.parse_output(STREAM)
        self.assertTrue(t['ended'])
        self.assertTrue(t['ok'])
        self.assertEqual(t['session'], '11111111-2222-3333-4444-555555555555')
        self.assertAlmostEqual(t['cost_usd'], 0.8123)
        self.assertEqual(t['context_pct'], 20.0)      # last main-chain message: 200k of 1M (subagent ignored)
        self.assertAlmostEqual(t['plan_usage_pct'], 42.0)
        self.assertEqual(t['tokens'], 60 + 350000 + 40 + 320)
        self.assertEqual(t['result'], 'done: R12')

    def test_parse_errors_and_partial_output(self):
        err = json.dumps({'type': 'result', 'subtype': 'error_max_budget_usd', 'is_error': True,
                          'total_cost_usd': 2.0, 'session_id': 's'})
        t = self.rc.parse_output(err)
        self.assertFalse(t['ok'])
        self.assertIn('error_max_budget_usd', t['error'])
        self.assertEqual(t['cost_usd'], 2.0)
        part = '\n'.join(STREAM.splitlines()[:3]) + '\n{"type": "assist'
        t = self.rc.parse_output(part)
        self.assertFalse(t['ended'])
        self.assertEqual(t['context_pct'], 15.0)
        rej = json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected'}})
        self.assertEqual(self.rc.parse_output(rej)['plan_usage_pct'], 100.0)

    def test_parse_plan_usage_after_reset(self):   # board R142: only unifiedWindows carries it; newest wins
        def ev(info):
            return json.dumps({'type': 'rate_limit_event', 'rate_limit_info': info})
        before = ev({'status': 'allowed_warning', 'utilization': 0.96, 'resetsAt': 1000})
        after = ev({'status': 'allowed', 'resetsAt': 2000, 'rateLimitType': 'five_hour',
                    'unifiedWindows': {'five_hour': {'utilization': 0.01, 'resetsAt': 2000, 'status': 'allowed'},
                                       'seven_day': {'utilization': 0.3, 'resetsAt': 9000}}})
        t = self.rc.parse_output(before + '\n' + after)
        self.assertAlmostEqual(t['plan_usage_pct'], 30.0)       # highest window of the newest event
        self.assertEqual(t['plan_usage_resets_t'], 9000.0)
        t = self.rc.parse_output(before)
        self.assertAlmostEqual(t['plan_usage_pct'], 96.0)
        self.assertEqual(t['plan_usage_resets_t'], 1000.0)

    def test_parse_plan_usage_names_every_window(self):   # R661: whole account and model-specific, both
        def ev(info):
            return json.dumps({'type': 'rate_limit_event', 'rate_limit_info': info})
        five = ev({'status': 'allowed_warning', 'utilization': 0.8, 'resetsAt': 1000, 'rateLimitType': 'five_hour',
                   'unifiedWindows': {'five_hour': {'utilization': 0.8, 'resetsAt': 1000}}})
        week = ev({'status': 'allowed', 'resetsAt': 9000, 'rateLimitType': 'seven_day',
                   'unifiedWindows': {'seven_day': {'utilization': 0.16, 'resetsAt': 9000},
                                      'seven_day_overage_included': {'utilization': 0.32, 'resetsAt': 9000}}})
        t = self.rc.parse_output(five + '\n' + week)
        self.assertAlmostEqual(t['plan_usage_pct'], 32.0)       # the single figure: as before
        w = t['plan_usage_windows']                             # windows of both events of the turn
        self.assertEqual(sorted(w), ['five_hour', 'seven_day', 'seven_day_overage_included'])
        self.assertAlmostEqual(w['seven_day']['pct'], 16.0)
        self.assertAlmostEqual(w['seven_day_overage_included']['pct'], 32.0)
        self.assertEqual((w['five_hour']['pct'], w['five_hour']['resets_t']), (80.0, 1000.0))
        rej = ev({'status': 'rejected', 'resetsAt': 1000, 'rateLimitType': 'five_hour'})
        self.assertEqual(self.rc.parse_output(rej)['plan_usage_windows'],
                         {'five_hour': {'pct': 100.0, 'resets_t': 1000.0}})
        self.assertIsNone(self.rc.parse_output(ev({'status': 'allowed', 'utilization': 0.5}))['plan_usage_windows'])

    def test_telemetry_from_files(self):
        out = os.path.join(self.tmp.name, 'turn-1.jsonl')
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write(STREAM)
        h = {'instance': 'i', 'pid': 999999, 'out': out, 'err': out + '.err'}
        self.assertFalse(self.rt.alive(h))        # result line present -> finished, whatever the pid
        self.assertEqual(self.rt.telemetry(h)['cost_usd'], 0.8123)
        with open(out, 'w', encoding='utf-8') as fh:
            fh.write(STREAM.splitlines()[0])
        t = self.rt.telemetry(h)
        self.assertFalse(t['ok'])
        self.assertIn('without a result', t['error'])

    def test_tool_cmds_match_allow_rules(self):
        cmds = self.rt.tool_cmds()
        rule = self.rt.default_allowed()[0]
        self.assertEqual(rule, f'Bash({self.rt.shim()} *)')
        self.assertTrue(cmds['ab'].startswith(self.rt.shim() + ' '))
        steps = self.rt.setup_steps('scripts', 'C:/p/.planning/fam--scripts', 'C:/p')
        text = '\n'.join(steps)   # R1422: no fixed Skill call or pointer arming at start
        self.assertNotIn('pln_pointer_arm', text)
        self.assertNotIn('Call Skill(planning-with-files)', text)
        self.assertNotIn('SKILL.md', text)   # R574: the plan rules come with the edit (action_rules_hook.py)

    def test_daemon_dry_run_with_claude_runtime(self):
        tmp = self.tmp.name
        fam = os.path.join(tmp, 'proj', '.planning', 'fam')
        os.makedirs(fam)
        with open(os.path.join(fam, 'task_plan.md'), 'w', encoding='utf-8') as fh:
            fh.write(spec('| scripts | long | ai | running | 1 | | |'))
        b = Board(os.path.join(fam, '_board'))
        b.ensure()
        b.post('request', 'scripts', 'user', 'one task')   # default policy scales by backlog (R345): no item, no start
        acts = tick(fam, self.rt, now=T0, dry_run=True)
        start = [a for a in acts if a['action'] == 'start'][0]
        self.assertIn('--session-id ' + start['instance'], start['cmd'])
        self.assertIn('AB_INSTANCE=' + start['instance'], start['cmd'])
        self.assertIn("--name 'fam/scripts#1'", start['cmd'])
        self.assertNotIn('Call Skill(planning-with-files)', start['brief'])   # R1422
        self.assertIn('in ONE message', start['brief'])     # R6750: claude_code (parallel_calls) gets it back
        self.assertIn('what your system prompt calls hard to reverse', start['brief'])     # R6192


class PokeTests(unittest.TestCase):
    """R2424: posting an item advances the board poke token; the run loop ticks early on it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')

    def tearDown(self):
        self.tmp.cleanup()

    def test_post_advances_poke_token(self):
        from brickyard.board import read_poke
        b = Board(self.dir)
        b.ensure()
        self.assertEqual(read_poke(self.dir), 0)             # none yet
        ev1 = b.post('request', 'scripts', 'user', 'first')
        self.assertEqual(read_poke(self.dir), ev1['seq'])    # token == last posted seq, monotonic
        ev2 = b.post('request', 'scripts', 'user', 'second')
        self.assertEqual(read_poke(self.dir), ev2['seq'])
        self.assertGreater(ev2['seq'], ev1['seq'])

    def test_wait_next_tick_returns_early_on_poke(self):
        import threading
        import time as _t
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _wait_next_tick
        b = Board(self.dir)
        b.ensure()
        b.post('request', 'scripts', 'user', 'baseline')     # token exists before we start waiting
        done = {}

        def wait():
            # R11189: interval 1h, no time bound -- only the poke can end it (a broken wake hangs the suite)
            _wait_next_tick(interval=3600.0, board_root=self.dir, poke_poll=0.02)
            done['woke'] = True

        th = threading.Thread(target=wait)
        th.start()
        while th.is_alive():          # the thread reads its own baseline: post until it sees one past it
            b.post('request', 'scripts', 'user', 'wake up')  # a new item lands -> poke advances
            _t.sleep(0.05)
        th.join()
        self.assertTrue(done.get('woke'))

    def test_wait_next_tick_with_a_listener_wakes_only_when_rung(self):
        # R14207: with a wake socket the loop reads no token file on a timer (poke_poll 1h here): a board post, a turn
        # end and a thread's notify() each ring it; a ring with nothing changed does not end the wait, its deadline does
        import threading
        from brickyard import wakeup
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _wait_next_tick
        from brickyard.resident import read_turn_poke, write_turn_poke
        b = Board(self.dir)
        b.ensure()
        rt = os.path.join(self.tmp.name, 'rt')
        os.makedirs(rt)
        tp = os.path.join(rt, 'turn_poke')
        lst = wakeup.Listener([self.dir, rt])
        trains = {'n': 0}
        try:
            self.assertEqual(wakeup.read_port(self.dir), lst.port)
            self.assertEqual(wakeup.read_port(rt), lst.port)

            def bump():
                trains['n'] += 1
                wakeup.notify()
            for wake in (lambda: b.post('request', 'scripts', 'user', 'new'), lambda: write_turn_poke(tp), bump):
                base = (read_poke(self.dir), read_turn_poke(tp))
                tok = dict(trains)
                th = threading.Thread(target=lambda: _wait_next_tick(
                    3600.0, self.dir, 3600.0, turn_poke=tp, base=base, token=lambda: trains['n'],
                    token_base=tok['n'], listener=lst))
                th.start()
                wake()
                th.join()        # R11189: no time bound -- only the ring can end it
            self.assertTrue(wakeup.ring(self.dir))
            _wait_next_tick(0.05, self.dir, 3600.0, turn_poke=tp, base=(read_poke(self.dir), read_turn_poke(tp)),
                            listener=lst)
        finally:
            lst.close()
        self.assertIsNone(wakeup.read_port(self.dir))      # its port files go with it
        self.assertIsNone(wakeup.read_port(rt))
        self.assertFalse(wakeup.ring(rt))                   # nobody listening: nothing sent, nothing raised

    def test_ring_reaches_the_console_too_and_idle_rings_only_it(self):
        # R14211: one ring wakes the daemon and the console (console.wake.port beside wake.port); the daemon going
        # idle after a tick rings only the console (ringing itself would tick again at once)
        from brickyard import wakeup
        from brickyard.daemon import cli
        from brickyard.daemon.registry import runtime_dir
        fdir = os.path.join(self.tmp.name, 'fam')
        rt = runtime_dir(fdir)
        os.makedirs(rt)
        daemon, con = wakeup.Listener([rt]), wakeup.Listener([rt], wakeup.CONSOLE_PORT_FILE)
        try:
            self.assertEqual(wakeup.read_port(rt, wakeup.CONSOLE_PORT_FILE), con.port)
            self.assertTrue(wakeup.ring(rt))
            self.assertTrue(daemon.wait(None) and con.wait(None))
            cli._idle(fdir, 60)
            self.assertTrue(con.wait(None))
            self.assertEqual(daemon.drain(), 0)
            # R15719: the owner executor, which starts / stops the instances, rings the console after its own tick
            # (not the daemon, nor itself)
            ex = wakeup.Listener([rt], wakeup.EXECUTOR_PORT_FILE)
            try:
                cli._executor_ticked(fdir)
                self.assertTrue(con.wait(None))
                self.assertEqual(daemon.drain(), 0)
                self.assertEqual(ex.drain(), 0)
            finally:
                ex.close()
        finally:
            daemon.close()
            con.close()

    def test_ring_and_wake_are_recorded_and_judged(self):
        # R16111-1 (R16140): the ringer records its ring, the listener each wake; unanswered() compares the two
        from brickyard import wakeup
        rt = os.path.join(self.tmp.name, 'rt')
        os.makedirs(rt)
        me = os.getpid()
        self.assertFalse(wakeup.ring(rt))
        self.assertIsNone(wakeup.last_rung(rt))                      # no port file: nobody to ring, nothing recorded
        lst = wakeup.Listener([rt])
        try:
            start = wakeup.last_woke(rt)
            self.assertEqual((start['pid'], start['rung']), (me, False))   # awake from the moment it listens
            self.assertTrue(wakeup.ring(rt))
            rung = wakeup.last_rung(rt)['t']
            self.assertGreaterEqual(rung, start['t'])
            self.assertTrue(lst.wait(None))
            woke = wakeup.last_woke(rt)
            self.assertTrue(woke['rung'])
            self.assertGreaterEqual(woke['t'], rung)
            self.assertFalse(lst.wait(0))
            self.assertFalse(wakeup.last_woke(rt)['rung'])           # a timed-out wait is a wake too
        finally:
            lst.close()
        u = wakeup.unanswered
        t = 1000.0
        wakeup._record(rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': False}, now=t)
        self.assertIsNone(u(rt, t + 3000, me, since=t, until=t + 3600))      # asleep 50m, nobody rang: fine
        wakeup._record(rt, wakeup.PORT_FILE, wakeup.RUNG, {}, now=t + 100)
        self.assertIsNone(u(rt, t + 150, me, since=t, until=t + 3600))       # within the grace
        self.assertEqual(u(rt, t + 200, me, since=t, until=t + 3600), {'why': 'rung', 'at': t + 100})
        self.assertIsNone(u(rt, t + 200, me + 1, since=t, until=t + 3600))   # no wake record of that pid: untold
        # rung during its work, asleep since t+150: the grace counts from when it could wake
        self.assertIsNone(u(rt, t + 200, me, since=t + 150, until=t + 3600))
        self.assertEqual(u(rt, t + 250, me, since=t + 150, until=t + 3600), {'why': 'rung', 'at': t + 150})
        wakeup._record(rt, wakeup.PORT_FILE, wakeup.WOKE, {'rung': True}, now=t + 101)
        self.assertIsNone(u(rt, t + 200, me, since=t, until=t + 3600))       # woke after the ring
        self.assertEqual(u(rt, t + 3700, me, since=t, until=t + 3600), {'why': 'due', 'at': t + 3600})

    def test_claim_ending_ops_advance_poke_token(self):
        # R2856: done/release free a slot a queued item waits for -> they poke too; note does not
        from brickyard.board import read_poke
        b = Board(self.dir)
        b.ensure()
        ev = b.post('request', 'scripts', 'user', 'task')
        b.claim(ev['id'], 'scripts', instance='i1')
        after_claim = read_poke(self.dir)
        self.assertEqual(after_claim, ev['seq'])             # claim frees nothing: no poke
        b.note(ev['id'], 'progress', by='scripts', instance='i1')
        self.assertEqual(read_poke(self.dir), after_claim)   # note: no poke
        out = b.done(ev['id'], 'i1', 'ok')
        self.assertGreaterEqual(read_poke(self.dir), out['seq'])

    def test_wait_next_tick_returns_early_on_turn_end(self):
        # R2856: a resident supervisor rewriting the turn-end token wakes the daemon
        import threading
        import time as _t
        from brickyard.daemon.cli import _poked_since, _wait_next_tick
        from brickyard.board import read_poke
        from brickyard.resident import read_turn_poke, write_turn_poke
        os.makedirs(self.dir, exist_ok=True)
        tp = os.path.join(self.tmp.name, 'turn_poke')
        write_turn_poke(tp)                                  # an older turn end, before the wait starts
        # R9389: baselines read here, not in the thread -- under the full xdist suite the thread could
        # start after the second write below and take it as its baseline (never woken, join timed out)
        base = (read_poke(self.dir), read_turn_poke(tp))
        self.assertFalse(_poked_since(self.dir, tp, base))   # the stale token does not count as a wake-up
        done = {}

        def wait():
            # R11189: interval 1h, no time bound -- only the turn-end token can end it
            _wait_next_tick(interval=3600.0, board_root=self.dir, poke_poll=0.02, turn_poke=tp, base=base)
            done['woke'] = True

        th = threading.Thread(target=wait)
        th.start()
        # a turn ends; rewritten until it wakes: on Windows os.replace fails while the poller has the
        # file open and write_turn_poke drops that write (best effort; the daemon's interval covers it)
        while th.is_alive():
            write_turn_poke(tp)
            _t.sleep(0.2)
        th.join()
        self.assertTrue(done.get('woke'))

    def test_poked_since_sees_writes_during_the_tick(self):
        # R2955: tokens read before a tick; a post or a turn end during it -> one follow-up tick at once
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _poked_since
        from brickyard.resident import read_turn_poke, write_turn_poke
        b = Board(self.dir)
        b.ensure()
        tp = os.path.join(self.tmp.name, 'turn_poke')
        pre = (read_poke(self.dir), read_turn_poke(tp))
        self.assertFalse(_poked_since(self.dir, tp, pre))
        b.post('request', 'scripts', 'daemon', 'orphan reply')   # e.g. the tick itself re-queues work
        self.assertTrue(_poked_since(self.dir, tp, pre))
        pre = (read_poke(self.dir), read_turn_poke(tp))
        write_turn_poke(tp)                                      # an instance stopped in the tick
        self.assertTrue(_poked_since(self.dir, tp, pre))

    def test_board_token_is_the_watch_seq_not_a_board_file(self):
        """R14987: the run loop passes boardwatch.reader (the seq the board service answered): no _board file read."""
        from brickyard.daemon.cli import _between_ticks, _poked_since
        from brickyard.resident import read_turn_poke
        tp = os.path.join(self.tmp.name, 'turn_poke')
        seq = [5]
        tok = lambda: seq[0]       # noqa: E731
        pre = (tok(), read_turn_poke(tp))
        self.assertFalse(_poked_since(tok, tp, pre))
        seq[0] = 6                 # the watch thread heard a change during the tick
        self.assertTrue(_poked_since(tok, tp, pre))
        self.assertTrue(_between_ticks(3600.0, tok, 1.0, tp, pre, chained=False, idle=lambda s: None))

    def test_poke_during_follow_up_tick_wakes_before_interval(self):
        # R3138: the follow-up tick (chained) also reads its tokens before running; a post landing
        # during it ticks again after a short pause, not after the full interval
        import time as _t
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _between_ticks
        from brickyard.resident import read_turn_poke
        b = Board(self.dir)
        b.ensure()
        tp = os.path.join(self.tmp.name, 'turn_poke')
        pre = (read_poke(self.dir), read_turn_poke(tp))          # read before the follow-up tick
        b.post('request', 'scripts', 'user', 'posted during the follow-up tick')
        # R11189: interval 1h, so returning at all is "not the interval"; the planned wait is read from idle()
        idle = []
        t0 = _t.monotonic()
        chained = _between_ticks(3600.0, self.dir, 0.02, tp, pre, chained=True, idle=idle.append)
        took = _t.monotonic() - t0
        self.assertTrue(chained)                                 # next tick is due now
        self.assertEqual(idle, [0.04])                           # after the 2*poke_poll pause: no spin
        self.assertGreaterEqual(took, 0.03)
        idle.clear()                                             # after a normal tick: at once (R8969)
        self.assertTrue(_between_ticks(3600.0, self.dir, 1.0, tp, pre, chained=False, idle=idle.append))
        self.assertEqual(idle, [0])

    def test_poke_between_tick_end_and_wait_is_not_lost(self):
        # R3138: the wait uses the pre-tick tokens, so a post right after the check still wakes it
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _between_ticks
        from brickyard.resident import read_turn_poke
        b = Board(self.dir)
        b.ensure()
        tp = os.path.join(self.tmp.name, 'turn_poke')
        pre = (read_poke(self.dir), read_turn_poke(tp))
        idle = []

        def post_after_check(seconds):
            # R12035: `idle` runs after the poked-check and before the wait, so the post lands exactly in
            # that gap (a post from another thread could land before the check -> True: a race)
            idle.append(seconds)
            b.post('request', 'scripts', 'user', 'late post')

        # R11189: interval 1h, no time bound -- only the post can end it
        self.assertFalse(_between_ticks(3600.0, self.dir, 0.02, tp, pre, chained=True, idle=post_after_check))
        self.assertEqual(idle, [3600.0])

    def test_between_ticks_wait_is_cut_to_the_due_moment_and_a_finished_train(self):
        # R3127: no poke during the tick -> the wait ends at due(), or at once when a train ended in the tick
        import time as _t
        from brickyard.board import read_poke
        from brickyard.daemon.cli import _between_ticks
        from brickyard.resident import read_turn_poke
        b = Board(self.dir)
        b.ensure()
        tp = os.path.join(self.tmp.name, 'turn_poke')
        pre = (read_poke(self.dir), read_turn_poke(tp))
        t0 = _t.monotonic()
        idle = []      # R10370-1: told how long it means to sleep, before it sleeps
        # R11189: interval 1h -- returning at all shows the wait was cut; no upper bound on the time taken
        self.assertFalse(_between_ticks(3600.0, self.dir, 0.02, tp, pre, chained=False, due=lambda: 0.1,
                                        idle=idle.append))
        self.assertGreaterEqual(_t.monotonic() - t0, 0.08)
        self.assertEqual(idle, [0.1])
        self.assertFalse(_between_ticks(3600.0, self.dir, 0.02, tp, pre, chained=False,
                                        token=lambda: 1, token_base=0, due=lambda: None))

    def test_wait_next_tick_returns_early_when_a_train_ends(self):
        # R3127: the merge runner's finished-train count is a wake-up token too
        import threading
        import time as _t
        from brickyard.daemon import mergequeue
        from brickyard.daemon.cli import _train_token, _wait_next_tick
        os.makedirs(self.dir, exist_ok=True)
        old, mergequeue.RUNNER = mergequeue.RUNNER, mergequeue.Runner()
        try:
            done = {}

            base = _train_token()                           # read here, not in the thread (R9389)

            def wait():
                # R11189: interval 1h, no time bound -- only the finished train can end it
                _wait_next_tick(interval=3600.0, board_root=self.dir, poke_poll=0.02, token=_train_token,
                                token_base=base)
                done['woke'] = True

            th = threading.Thread(target=wait)
            th.start()
            fam = os.path.join(self.tmp.name, 'fam')
            mergequeue.RUNNER.start(fam, ['i1'], [{'branch': 'b'}], fn=lambda infos: [{'status': 'nothing'}])
            th.join()
            self.assertTrue(done.get('woke'))
            self.assertEqual(_train_token()[0], 1)          # [1]: the push thread's changes (R10653)
            res = mergequeue.RUNNER.poll(fam)                  # the tick it woke finds the result
            self.assertEqual([(i, r['status']) for i, r in res], [('i1', 'nothing')])
            self.assertIn('ended_t', res[0][1])
            # a train that ended during the tick (token read before it): returns (interval 1h, R11189)
            _wait_next_tick(interval=3600.0, board_root=self.dir, poke_poll=0.02, token=_train_token,
                            token_base=(0, base[1]))
        finally:
            mergequeue.RUNNER = old

    def test_due_in_wakes_for_the_merge_round_and_restart_etas(self):
        # R3127: the wait is cut to the next moment the tick waits for; each moment costs one tick at most
        from brickyard.daemon import mergequeue, selfrestart
        from brickyard.daemon.cli import DUE_MARGIN, _due_in
        from brickyard.daemon.registry import Registry
        fam = os.path.join(self.tmp.name, 'fam')
        os.makedirs(fam)
        now = 1000.0

        def due(since=now - 5, **data):
            reg = Registry(fam)
            for k in ('merge_round', 'restart_hold'):
                reg.data.pop(k, None)
            reg.data.update(data)
            reg.save()
            return _due_in(fam, since, now=now)

        self.assertIsNone(due())                                              # nothing waited for
        rnd = {'t': now - 150, 'cadence': 180, 'next': now + 30, 'wait': 'cadence'}
        self.assertAlmostEqual(due(merge_round=rnd), 30 + DUE_MARGIN)
        self.assertIsNone(due(merge_round=dict(rnd, wait=None)))              # round open: nothing to wait for
        self.assertIsNone(due(merge_round=dict(rnd, next=now - 10)))          # seen passed by the last tick
        self.assertAlmostEqual(due(merge_round=dict(rnd, next=now - 2)), DUE_MARGIN)   # passed during it: now
        self.assertAlmostEqual(due(merge_round=dict(rnd, wait='daemon', latest=now + 40)), 40 + DUE_MARGIN)
        self.assertAlmostEqual(due(merge_round=rnd, restart_hold={'console': {'why': 'quiet', 'eta': now + 7}}),
                               7 + DUE_MARGIN)                                # the earliest one
        selfrestart.save_hold(fam, {'why': 'quiet', 'eta': now + 3})
        self.assertAlmostEqual(due(merge_round=rnd), 3 + DUE_MARGIN)
        selfrestart.save_hold(fam, {'why': 'merge', 'eta': None})
        old, mergequeue.RUNNER = mergequeue.RUNNER, mergequeue.SyncRunner()
        try:                                                                  # a train runs: no round can start
            mergequeue.RUNNER.start(os.path.abspath(fam), ['i1'], [{}], fn=lambda infos: [{'status': 'nothing'}])
            self.assertIsNone(due(merge_round=rnd))
        finally:
            mergequeue.RUNNER = old

    def test_wait_next_tick_disabled_is_plain_sleep(self):
        import time as _t
        from brickyard.daemon.cli import _wait_next_tick
        t0 = _t.monotonic()
        _wait_next_tick(interval=0.05, board_root=self.dir, poke_poll=0.0)   # poke off -> just sleeps
        self.assertGreaterEqual(_t.monotonic() - t0, 0.04)


class FailingStart(FakeRuntime):
    """R18795: start raises `error`; start_ready answers `ready` (None: the runtime cannot tell)."""

    def __init__(self, error, ready=None):
        super().__init__()
        self.error, self.ready, self.tries = error, ready, 0

    def start(self, *a, **k):
        self.tries += 1
        raise self.error

    def start_ready(self):
        return self.ready


class ReadyRuntime(FakeRuntime):
    def start_ready(self):
        return True


def win2():
    return FileNotFoundError(2, 'The system cannot find the file specified')


class StartPauseTests(Base):
    """R18795: a launch that finds no executable pauses the workload's starts: one start, one notice, whatever proposal
    id the retries would come under; it lifts once the runtime finds its executable again."""

    def setUp(self):
        super().setUp()
        self.item = self.board.post('request', 'scripts', 'user', 'task')['id']

    def notices(self):
        return [i for i in self.board.fold().values() if i['kind'] == 'notice' and i.get('to') == 'user']

    def new_proposal_ids(self):
        """12-22: the failed start gave its card back and reconcile proposed it again under a new id (#487, #488 ...),
        which `actuated` did not hold back: forget the record, as a new id would."""
        reg = self.reg()
        reg.data['actuated'].clear()
        reg.save()

    def test_missing_exe_starts_once_and_notifies_once(self):
        rt = FailingStart(win2())
        for _ in range(4):
            self.tick(rt=rt)
            self.new_proposal_ids()
        self.assertEqual(rt.tries, 1)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('scripts', self.reg().data['start_paused'])
        self.assertEqual(self.board.fold()[self.item]['state'], 'open')   # the card is back in the queue
        rt_no = FailingStart(win2(), ready=False)     # the runtime says not yet: still paused
        self.tick(rt=rt_no)
        self.assertEqual(rt_no.tries, 0)
        rt2 = ReadyRuntime()                            # it finds its executable again: the next tick starts
        self.tick(rt=rt2)
        self.assertEqual(len(rt2.started()), 1)
        self.assertNotIn('scripts', self.reg().data.get('start_paused') or {})
        acts = read_jsonl(os.path.join(self.fam, '_runtime', 'actions.jsonl'))
        self.assertEqual(len([e for e in acts if e['action'] == 'start_resumed']), 1)

    def test_wrapped_resident_error_pauses(self):
        rt = FailingStart(RuntimeError('resident process for x: could not start the agent: [WinError 2] The system '
                                       'cannot find the file specified'))
        self.tick(rt=rt)
        self.new_proposal_ids()
        self.tick(rt=rt)
        self.assertEqual(rt.tries, 1)
        self.assertIn('scripts', self.reg().data['start_paused'])

    def test_runtime_error_of_no_executable_anywhere_pauses(self):
        """R19791: the adapter's own error when it finds no CLI at all (its real text and type, no OS error in it)."""
        import runtime_claude
        rt = FailingStart(runtime_claude.ClaudeExeNotFound(f'{runtime_claude.EXE_NOT_FOUND} (was C:/old/claude.exe)'))
        for _ in range(3):
            self.tick(rt=rt)
            self.new_proposal_ids()
        self.assertEqual(rt.tries, 1)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('scripts', self.reg().data['start_paused'])
        self.assertEqual(self.board.fold()[self.item]['state'], 'open')

    def test_transient_error_does_not_pause(self):
        rt = FailingStart(RuntimeError('resident process did not report a port within 30s'))
        self.tick(rt=rt)
        self.new_proposal_ids()
        self.tick(rt=rt)
        self.assertEqual(rt.tries, 2)
        self.assertNotIn('scripts', self.reg().data.get('start_paused') or {})

    def test_resumed_but_failing_again_waits_for_the_user(self):
        rt = FailingStart(win2(), ready=True)     # says it is ready, yet the start still fails
        for _ in range(5):
            self.tick(rt=rt)
            self.new_proposal_ids()
        self.assertEqual(rt.tries, 2)       # the first failure, one automatic retry, then only the user's
        self.assertFalse(self.reg().data['start_paused']['scripts']['auto'])
        self.assertEqual(len(self.notices()), 2)


if __name__ == '__main__':
    unittest.main()
