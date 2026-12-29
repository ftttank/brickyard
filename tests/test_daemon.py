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
from brickyard.control.status import read_statuses  # noqa: E402
from brickyard.daemon import tick  # noqa: E402
from brickyard.daemon.core import summary  # noqa: E402
from brickyard.daemon.registry import Registry, day_of  # noqa: E402
from brickyard.runtime import FakeRuntime  # noqa: E402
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
            self.assertIn(mine, c['brief'])
            self.assertIn(f'body of task {ids.index(mine)}', c['brief'])
            self.assertEqual(self.reg().data['instances'][c['instance']]['preclaimed'], mine)
        self.assertEqual(set(got), set(ids))
        self.assertIn(f'parent {parent} (claimed): the parent task', got[ids[0]]['brief'])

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

    def _holder(self):
        """One instance that ended its turn still holding its preclaimed item X (a `wait --on children`)."""
        x = self.board.post('request', 'scripts', 'user', 'X')['id']
        self.tick()
        (inst,) = [c['instance'] for c in self.rt.started()]
        self.rt.finish(inst)
        self.tick()
        self.assertEqual(self.reg().data['instances'][inst]['state'], 'active')   # holds X: stays
        return x, inst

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

    def _accounts(self, cur, names=('a', 'b')):
        self.rt.acct = cur
        self.rt.account = lambda: self.rt.acct
        self.rt.account_names = lambda: list(names)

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

    def test_backlog_starts_min_n_max_with_one_brief_and_no_role(self):
        self.post(5)
        self.tick()
        started = self.rt.started()
        self.assertEqual(len(started), 3)                   # min(5 ready, Max 3)
        for c in started:
            self.assertEqual(self.reg().data['instances'][c['instance']]['role'], 'peer')
        # the same rules; only the item part (R7216: each starts with its own item) differs
        self.assertEqual(len({c['brief'].split('## Your item')[0] for c in started}), 1)

    def _claim_live(self, items, claimed):
        for i in [r['id'] for r in self.reg().active('scripts')]:
            if i not in claimed:
                it = items[len(claimed)]
                self.board.claim(it, 'scripts', i)
                claimed[i] = it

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

    def _forwards(self):
        return [i for i in self.board.fold().values() if i.get('from') == 'daemon' and i['kind'] == 'request']

    def _user_cards(self, q):
        """R3865: the card the daemon opens for an answer that hangs on no card of the workload."""
        return [i for i in self.board.fold().values()
                if i['kind'] == 'request' and i.get('from') == 'user' and i.get('refs') == [q]]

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

    AB = [{'key': 'A', 'label': 'go'}, {'key': 'B', 'label': 'stop'}]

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
        self.assertIn('160k tokens', self.rt.sent()[-1]['text'])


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

    def test_spend_of_another_family_counts_against_the_budget(self):
        self.other(alive=False, running=False, spend=1.5)
        self.tick()
        self.assertEqual(self.rt.started(), [])
        self.assertIn('spend_over_budget: $1.50', self.reg().data['held']['start:scripts']['reason'])
        self.assertAlmostEqual(summary(self.fam, now=self.now)['spent_today_all'], 1.5)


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


class WakeTests(Base):
    backlog = ('scripts',)

    def setUp(self):
        super().setUp()
        self.tick()
        self.a = self.rt.started()[0]['instance']
        self.hold(self.a)
        self.rt.finish(self.a)
        self.tick()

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

    def hooks_of(self, env, first=True, resident=False):
        a = self.rt.build_args('x', self.tmp.name, env, first, resident=resident)
        return json.loads(a[a.index('--settings') + 1])['hooks']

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

    def test_merges_granted_only_in_the_cards_knowledge_worktree(self):   # R20869
        from runtime_claude import builtin_rules
        kh, repo = 'C:/p/fam/_runtime/kwt/R1', 'C:/code/proj'
        env = {'AB_PLAN_DIR': 'C:/p/fam', 'AB_FAMILY_DIR': 'C:/p/fam', 'AB_WORKTREE_REPO': repo,
               'AB_WORKTREE_BRANCH': 'w/x', 'AB_KNOWLEDGE_HOME': kh}
        merges = [t for t in builtin_rules(env)[0] if ' merge ' in t]
        self.assertEqual(sorted(merges), sorted([
            f'Bash(git -C {kh} merge card/*)', f'Bash(git -C {kh} merge origin/*)', f'Bash(git -C {kh} merge --abort)',
            f'Bash(git -C {repo} merge --ff-only w/*)']))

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


class PokeTests(unittest.TestCase):
    """R2424: posting an item advances the board poke token; the run loop ticks early on it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, '_board')

    def tearDown(self):
        self.tmp.cleanup()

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


if __name__ == '__main__':
    unittest.main()
