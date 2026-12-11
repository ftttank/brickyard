"""Control plane tests (P2). Zero tokens: temp dirs, a fixed clock, the real CLI in subprocesses.

Run: python -m unittest discover -s tests -v   (from the repo root)
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), 'src')
sys.path.insert(0, SRC)

from brickyard.board import Board  # noqa: E402
from brickyard.control import common  # noqa: E402
from brickyard.control.reconcile import decide, load_policy, reconcile  # noqa: E402
from brickyard.control.spec import load_spec, parse_spec  # noqa: E402
from brickyard.control.status import read_statuses, write_status  # noqa: E402

T0 = 1_800_000_000.0
H = 3600.0

SPEC = """# Family plan

Some prose.

## Workloads
| Workload | Kind (long|script) | Executor (ai|script|human) | Desired (running|paused|N) | Max | Owns (shared resources) | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 3 | `scripts/`, bot config | shared code |
| bot | script | script | running | 1 | game client | a \\| b |
| writer | long | ai | paused | 1 | | |
| user | long | human | running | 1 | | the human |

## Milestones
| not | this |
|---|---|
| x | y |
"""


def ctl(*args, now=None, cwd=None):
    env = dict(os.environ, PYTHONPATH=SRC, AB_CONFIG=os.path.join(tempfile.gettempdir(), 'ab-no-config.toml'))
    env.pop('AB_PLAN_DIR', None)
    env.pop('AB_INSTANCE', None)
    if now is not None:
        env['AB_NOW'] = str(now)
    r = subprocess.run([sys.executable, '-m', 'brickyard.control'] + list(args), capture_output=True, text=True,
                       encoding='utf-8', env=env, cwd=cwd)
    return r.returncode, (r.stdout + r.stderr).strip()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Family:
    """A temp <root>/.planning/<family>/ with a board on a settable clock."""

    def __init__(self, tmp, name='fam', spec=SPEC):
        self.root = os.path.join(tmp, '.planning')
        self.dir = os.path.join(self.root, name)
        os.makedirs(self.dir)
        if spec is not None:
            with open(os.path.join(self.dir, 'task_plan.md'), 'w', encoding='utf-8') as fh:
                fh.write(spec)
        self.clock = Clock(T0)
        self.board = Board(os.path.join(self.dir, '_board'), clock=self.clock)

    def at(self, t):
        self.clock.t = t
        return self.board

    def status(self, wl, inst, state='running', t=T0, **kw):
        return write_status(self.dir, wl, inst, state, now=t, **kw)

    def run(self, now, **pol):
        return reconcile(self.dir, now=now, policy=load_policy(self.dir, pol))

    def ids(self, now, **pol):
        doc, _, _ = self.run(now, **pol)
        return {p['id']: p for p in doc['proposals']}


class SpecTests(unittest.TestCase):
    def test_parses_table_with_unescaped_pipes_in_header(self):
        s = parse_spec(SPEC)
        self.assertTrue(s['found'])
        self.assertEqual(s['errors'], [])
        names = [w['name'] for w in s['workloads']]
        self.assertEqual(names, ['scripts', 'bot', 'writer', 'user'])
        sc, bot, wr, _ = s['workloads']
        self.assertEqual((sc['kind'], sc['executor'], sc['desired'], sc['max']), ('long', 'ai', 1, 3))
        self.assertEqual(sc['owns'], ['scripts/', 'bot config'])
        self.assertEqual(bot['notes'], 'a | b')
        self.assertEqual((wr['desired'], wr['max'], wr['desired_raw']), (0, 1, 'paused'))
        self.assertEqual([w['priority'] for w in s['workloads']], [0, 1, 2, 3])

    def test_missing_table_or_file_is_empty_spec(self):
        self.assertEqual(parse_spec('# plan\n\nno table here\n'), {'found': False, 'workloads': [], 'errors': []})
        self.assertEqual(parse_spec(''), {'found': False, 'workloads': [], 'errors': []})
        with tempfile.TemporaryDirectory() as d:
            s = load_spec(d)
            self.assertTrue(s['missing_file'])
            self.assertEqual(s['workloads'], [])

    def test_numeric_desired_column_order_and_bad_values(self):
        text = ('### Workloads\n| Notes | Max | Desired | Workload | Executor | Kind |\n|-|-|-|-|-|-|\n'
                '| | 4 | 2 | a | ai | job |\n| | 1 | 3 | b | robot | cron |\n| | x | | c | | |\n| | | | a | | |\n'
                '| x | 1 | 0 | `d` | ai | long |\n')
        s = parse_spec(text)
        by = {w['name']: w for w in s['workloads']}
        self.assertEqual((by['a']['desired'], by['a']['max'], by['a']['kind']), (2, 4, 'long'))   # R2108: no job kind
        self.assertEqual((by['b']['executor'], by['b']['kind'], by['b']['max']), ('ai', 'long', 3))  # max raised to desired
        self.assertEqual((by['c']['desired'], by['c']['max'], by['c']['executor']), (0, 1, 'ai'))
        self.assertIn('d', by)
        errs = ' '.join(s['errors'])
        for frag in ("kind 'job'", 'robot', 'cron', 'max 1 < desired 3', "max 'x'", 'desired is empty', 'duplicate'):
            self.assertIn(frag, errs)

    def test_shared_resource_with_two_owners_is_flagged(self):
        s = parse_spec('## Workloads\n| Workload | Desired | Owns |\n|---|---|---|\n| a | running | repo |\n'
                       '| b | paused | repo, docs |\n')
        self.assertEqual(len(s['errors']), 1)
        self.assertIn("'repo'", s['errors'][0])

    def test_heading_inside_code_fence_is_ignored(self):
        s = parse_spec('```\n## Workloads\n| Workload |\n|---|\n| fenced |\n```\n')
        self.assertFalse(s['found'])


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_read_and_state_since(self):
        self.f.status('scripts', 'i1', 'idle', t=T0, context_pct=12, tokens=500)
        st = self.f.status('scripts', 'i1', 'idle', t=T0 + 60, note='x')
        self.assertEqual(st['state_since'], T0)          # same state: since is kept
        self.assertEqual(st['tokens'], 500)              # telemetry persists until re-reported
        st = self.f.status('scripts', 'i1', 'running', t=T0 + 120)
        self.assertEqual(st['state_since'], T0 + 120)
        self.assertNotIn('note', st)                     # notes are per report
        self.assertEqual(st['started_t'], T0)
        path = os.path.join(self.f.dir, '_status', 'scripts', 'i1.json')
        with open(path, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh)['ts'], common.iso(T0 + 120))
        self.assertEqual([s['instance'] for s in read_statuses(self.f.dir)], ['i1'])
        self.assertFalse([n for n in os.listdir(os.path.dirname(path)) if n.endswith('.tmp')])

    def test_bad_input_rejected(self):
        with self.assertRaises(common.UsageError):
            write_status(self.f.dir, 'w', 'i', 'sleeping')
        with self.assertRaises(common.UsageError):
            write_status(self.f.dir, 'w', 'i', context_pct=140)

    def test_stale_status_does_not_count_as_live(self):
        self.f.status('scripts', 'old', 'running', t=T0)
        self.f.status('bot', 'b1', 'running', t=T0)
        p = self.f.ids(T0 + 10 * 60, stale_after='30m')
        self.assertNotIn('start:scripts', p)
        p = self.f.ids(T0 + 31 * 60, stale_after='30m')
        self.assertIn('start:scripts', p)
        p = self.f.ids(T0 + 31 * 60, stale_after='1h')    # configurable
        self.assertNotIn('start:scripts', p)

    def test_ending_instance_is_not_live(self):
        self.f.status('scripts', 's1', 'ending', t=T0)
        self.assertIn('start:scripts', self.f.ids(T0 + 1))

    def test_cli_status_derives_family_and_workload_from_plan(self):
        plan = os.path.join(self.f.root, 'fam--scripts')
        rc, out = ctl('status', '--plan', plan, '--instance', 'abc', '--state', 'idle', '--context-pct', '55',
                      '--note', 'working on R3', '--json', now=T0)
        self.assertEqual(rc, 0, out)
        st = json.loads(out)
        self.assertEqual((st['workload'], st['instance'], st['state'], st['context_pct'], st['t']),
                         ('scripts', 'abc', 'idle', 55.0, T0))
        self.assertTrue(os.path.isfile(os.path.join(self.f.dir, '_status', 'scripts', 'abc.json')))
        # the family's top plan: workload = family name
        rc, _ = ctl('status', '--plan', self.f.dir, '--instance', 'top', now=T0)
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isfile(os.path.join(self.f.dir, '_status', 'fam', 'top.json')))
        self.assertEqual(ctl('status', '--plan', plan)[0], 2)                       # no instance
        self.assertEqual(ctl('status', '--plan', plan, '--instance', 'x', '--state', 'zzz')[0], 2)


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_for_desired_running_and_for_backlog_of_paused(self):
        p = self.f.ids(T0)
        self.assertIn('start:scripts', p)
        self.assertIn('start:bot', p)                      # script executors are started too
        self.assertNotIn('start:writer', p)                # paused, no backlog
        self.assertNotIn('start:user', p)                  # humans are never started
        self.assertIn('name it `fam/scripts#1`', p['start:scripts']['action'])
        self.f.board.post('request', 'writer', 'scripts', 'write methods')
        p = self.f.ids(T0 + 1)
        self.assertIn('start:writer', p)
        self.assertIn('spec says paused', p['start:writer']['reason'])

    def test_scale_up_when_ready_backlog_exceeds_live_under_max(self):
        self.f.status('scripts', 's1', 'running', t=T0)
        self.f.status('bot', 'b1', t=T0)
        p = self.f.ids(T0 + 1)
        self.assertFalse([k for k in p if k.startswith(('scale', 'start'))])
        r1 = self.f.board.post('request', 'scripts', 'bot', 'a')['id']
        self.f.board.post('request', 'scripts', 'bot', 'blocked', after=[r1])   # not independent: not counted
        self.assertFalse([k for k in self.f.ids(T0 + 2) if k.startswith('scale')])
        self.f.board.post('request', 'scripts', 'bot', 'b')
        p = self.f.ids(T0 + 3)
        self.assertIn('scale:scripts:2', p)
        self.assertEqual(p['scale:scripts:2']['detail'], {'from': 1, 'to': 2, 'ready': 2})
        # at Max: no scale
        self.f.status('scripts', 's2', 'running', t=T0)
        self.f.status('scripts', 's3', 'running', t=T0)
        for k in range(3):
            self.f.board.post('request', 'scripts', 'bot', f'more {k}')
        self.assertFalse([k for k in self.f.ids(T0 + 4) if k.startswith('scale')])

    def test_scale_up_to_numeric_desired(self):
        spec = '## Workloads\n| Workload | Executor | Desired | Max |\n|---|---|---|---|\n| w | ai | 3 | 4 |\n'
        with tempfile.TemporaryDirectory() as d:
            f = Family(d, spec=spec)
            f.status('w', 'a', t=T0)
            p = f.ids(T0 + 1)
            self.assertEqual(list(p), ['scale:w:2'])
            self.assertIn('spec wants 3', p['scale:w:2']['reason'])

    def test_pause_when_idle_long_without_backlog(self):
        self.f.status('bot', 'b1', t=T0)
        self.f.status('scripts', 's1', 'idle', t=T0)
        self.f.status('scripts', 's1', 'idle', t=T0 + 3 * H)     # fresh report, idle since T0
        p = self.f.ids(T0 + 3 * H, idle_after='2h')
        self.assertIn('pause:scripts', p)
        self.assertIn('set Desired to paused', p['pause:scripts']['action'])
        self.assertNotIn('pause:scripts', self.f.ids(T0 + 3 * H, idle_after='4h'))
        # backlog keeps it alive
        self.f.board.post('request', 'scripts', 'bot', 'x')
        self.assertNotIn('pause:scripts', self.f.ids(T0 + 3 * H, idle_after='2h'))

    def test_pause_when_spec_says_paused_and_script_workloads_not_idle_paused(self):
        self.f.status('writer', 'w1', 'running', t=T0)
        self.f.status('bot', 'b1', 'idle', t=T0)
        self.f.status('bot', 'b1', 'idle', t=T0 + 5 * H)
        p = self.f.ids(T0 + 5 * H, idle_after='1h', stale_after='1d')
        self.assertIn('pause:writer', p)
        self.assertIn('spec says paused', p['pause:writer']['reason'])
        self.assertNotIn('pause:bot', p)                   # scripts are free to keep running

    def test_cap_holds_back_starts_and_pauses_lowest_priority(self):
        spec = ('## Workloads\n| Workload | Executor | Desired | Max |\n|---|---|---|---|\n'
                '| a | ai | running | 1 |\n| b | ai | running | 1 |\n| c | ai | running | 1 |\n')
        with tempfile.TemporaryDirectory() as d:
            f = Family(d, spec=spec)
            f.status('a', 'a1', t=T0)
            doc, view, md = f.run(T0 + 1, max_total=2)
            ids = [p['id'] for p in doc['proposals']]
            self.assertEqual(ids, ['start:b'])            # c is held back by the cap
            self.assertIn('held back', md)
            f.status('b', 'b1', t=T0)
            f.status('c', 'c1', t=T0)
            ids = [p['id'] for p in f.run(T0 + 1, max_total=2)[0]['proposals']]
            self.assertEqual(ids, ['pause:c'])            # over cap: lowest priority (last row) first

    def test_unblock_when_deps_done_but_unclaimed(self):
        b = self.f.at(T0)
        r1 = b.post('request', 'bot', 'scripts', 'calibrate')['id']
        r2 = b.post('request', 'scripts', 'bot', 'ablation', after=[r1])['id']
        b.claim(r1, 'bot', 'b1')
        self.f.at(T0 + 60).done(r1, 'b1', 'ok')
        self.assertNotIn(f'unblock:{r2}', self.f.ids(T0 + 120, unblock_after='30m'))
        p = self.f.ids(T0 + 60 + 1800, unblock_after='30m')
        self.assertIn(f'unblock:{r2}', p)
        self.assertIn('a fresh `scripts` instance takes it', p[f'unblock:{r2}']['action'])   # R13913
        self.f.at(T0 + 2000).claim(r2, 'scripts', 's1')
        self.assertNotIn(f'unblock:{r2}', self.f.ids(T0 + 2001, unblock_after='30m'))

    def test_stale_claims_expired_lease_and_gone_holder(self):
        b = self.f.at(T0)
        r1 = b.post('request', 'scripts', 'bot', 'one')['id']
        r2 = b.post('request', 'scripts', 'bot', 'two')['id']
        b.claim(r1, 'scripts', 's1', lease_s=600)
        b.claim(r2, 'scripts', 's2', lease_s=10 * H)
        self.f.status('scripts', 's2', 'running', t=T0)
        p = self.f.ids(T0 + 300)
        self.assertFalse([k for k in p if k.startswith('stale')])
        p = self.f.ids(T0 + 3 * H, stale_after='1h')
        self.assertIn(f'stale:{r1}', p)                    # lease ran out, back in queue
        self.assertIn('lease of `scripts` expired', p[f'stale:{r1}']['summary'])
        self.assertIn(f'stale:{r2}', p)                    # lease valid, but holder's status is stale
        self.assertIn('last reported', p[f'stale:{r2}']['reason'])

    def test_unread_decisions(self):
        self.f.status('scripts', 's1', t=T0)
        b = self.f.at(T0)
        d = b.post('decision', '*', 'scripts', 'use worktrees')['id']
        b.read(d, 'bot')
        self.assertNotIn(f'unread:{d}', self.f.ids(T0 + H, unread_after='1d'))
        p = self.f.ids(T0 + 25 * H, unread_after='1d', stale_after='10d')
        self.assertIn(f'unread:{d}', p)
        self.assertEqual(p[f'unread:{d}']['detail']['missing'], ['writer'])   # not author, not reader, not human
        self.f.at(T0 + 26 * H).read(d, 'writer')
        self.assertNotIn(f'unread:{d}', self.f.ids(T0 + 27 * H, unread_after='1d', stale_after='10d'))

    def _done(self, to, typ, by_wl, inst, t, force=False):
        b = self.f.at(t)
        rid = b.post('request', to, 'x', f'{typ} item', type=typ)['id']
        if force:
            b.done(rid, inst, 'ok', force=True)
        else:
            b.claim(rid, by_wl, inst)
            b.done(rid, inst, 'ok')
        return rid

    def test_no_per_type_count(self):   # R2937: no codify card or proposal; R3026: no per-type count at all
        for k in range(3):
            self._done('scripts', 'map-fix', 'scripts', 's1', T0 + k)
        self._done('scripts', 'codify-review', 'scripts', 's1', T0 + 6)
        doc, view, md = self.f.run(T0 + 10)
        self.assertNotIn('ai_by_type', view)
        self.assertFalse([p for p in doc['proposals'] if p['kind'] == 'codify'])
        self.assertNotIn('per item type', md)
        self.assertNotIn('codify', md)

    def test_no_spec_still_reports_board_proposals(self):
        with tempfile.TemporaryDirectory() as d:
            f = Family(d, spec=None)
            b = f.at(T0)
            r1 = b.post('request', 'a', 'b', 'x')['id']
            b.claim(r1, 'a', 'a1', lease_s=60)
            doc, view, md = f.run(T0 + H)
            self.assertEqual([p['id'] for p in doc['proposals']], [f'stale:{r1}'])
            self.assertIn('no task_plan.md', md)
            self.assertIn('a _(not in spec)_', md)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.f = Family(self.tmp.name)
        self.f.status('bot', 'b1', t=T0)

    def tearDown(self):
        self.tmp.cleanup()

    def _log(self):
        return common.read_jsonl(os.path.join(self.f.dir, '_board', 'decisions.jsonl'))

    def test_approve_reject_append_only_and_applied(self):
        self.f.run(T0)
        decide(self.f.dir, 'start:scripts', 'approve', now=T0 + 1, note='go')
        p = self.f.ids(T0 + 2)
        self.assertEqual((p['start:scripts']['state'], p['start:scripts']['decision_note']), ('approved', 'go'))
        decide(self.f.dir, 'start:scripts', 'reject', by='alice', now=T0 + 3)    # change of mind: latest wins
        p = self.f.ids(T0 + 4)
        self.assertEqual((p['start:scripts']['state'], p['start:scripts']['decided_by']), ('rejected', 'alice'))
        log = self._log()
        self.assertEqual([(e['seq'], e['id'], e['decision']) for e in log],
                         [(1, 'start:scripts', 'approve'), (2, 'start:scripts', 'reject')])
        self.assertEqual(log[0]['proposal']['kind'], 'start')
        # nothing was started: no status, no board write
        self.assertEqual([s['workload'] for s in read_statuses(self.f.dir)], ['bot'])
        self.assertEqual(self.f.board.events(), [])

    def test_unknown_or_cleared_id_is_refused(self):
        self.f.run(T0)
        with self.assertRaises(common.ControlError):
            decide(self.f.dir, 'start:nope', 'approve', now=T0)
        self.f.status('scripts', 's1', t=T0)
        self.f.run(T0 + 1)                                  # start:scripts cleared
        with self.assertRaises(common.ControlError) as cm:
            decide(self.f.dir, 'start:scripts', 'approve', now=T0 + 2)
        self.assertIn('no longer active', str(cm.exception))
        self.assertEqual(self._log(), [])

    def test_recurring_condition_gets_new_id_and_old_approval_does_not_carry(self):
        self.f.run(T0)
        decide(self.f.dir, 'start:scripts', 'approve', now=T0 + 1)
        self.f.status('scripts', 's1', t=T0 + 2)
        self.f.run(T0 + 3)                                  # instance up: proposal cleared
        p = self.f.ids(T0 + 3 + 2 * H, stale_after='1h')   # instance gone again
        self.assertIn('start:scripts#2', p)
        self.assertEqual(p['start:scripts#2']['state'], 'open')
        self.assertEqual(p['start:scripts#2']['first_t'], T0 + 3 + 2 * H)
        doc = common.read_json(os.path.join(self.f.dir, '_board', 'proposals.json'))
        self.assertEqual([c['id'] for c in doc['cleared']], ['start:scripts'])

    def test_first_seen_is_kept_while_condition_holds(self):
        self.f.run(T0)
        p = self.f.ids(T0 + H)
        self.assertEqual(p['start:scripts']['first_t'], T0)

    def test_cli_reconcile_approve_reject(self):
        rc, out = ctl('reconcile', '--family-dir', self.f.dir, now=T0)
        self.assertEqual(rc, 0, out)
        self.assertIn('start:scripts', out)
        rc, out = ctl('approve', 'start:scripts', '--family-dir', self.f.dir, '--note', 'ok', now=T0 + 1)
        self.assertEqual((rc, out), (0, 'approved start:scripts (recorded; nothing was started)'))
        self.assertEqual(ctl('reject', 'start:zzz', '--family-dir', self.f.dir, now=T0 + 1)[0], 4)
        rc, out = ctl('proposals', '--family-dir', self.f.dir, '--all', '--json', now=T0 + 2)
        doc = json.loads(out)
        self.assertEqual({p['id']: p['state'] for p in doc['proposals']}['start:scripts'], 'approved')
        with open(os.path.join(self.f.dir, 'dashboard.md'), encoding='utf-8') as fh:
            self.assertIn('Approved, not yet acted on (1)', fh.read())  # approve refreshes the view
        # default family dir = cwd
        rc, out = ctl('reconcile', '--dry-run', cwd=self.f.dir, now=T0 + 3)
        self.assertEqual(rc, 0, out)
        self.assertIn('0 open proposal(s), 1 approved', out)
        rc, out = ctl('spec', '--json', '--family-dir', self.f.dir)
        self.assertEqual([w['name'] for w in json.loads(out)['workloads']], ['scripts', 'bot', 'writer', 'user'])


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _populate(self, f):
        f.status('scripts', 's1', 'running', t=T0, context_pct=62.4, tokens=120000, cost_usd=1.5)
        f.status('bot', 'b1', 'running', t=T0)
        b = f.at(T0)
        r1 = self.r1 = b.post('request', 'scripts', 'bot', 'fix pathing', type='map-fix')['id']
        b.post('request', 'scripts', 'bot', 'after fix', after=[r1])
        b.claim(r1, 'scripts', 's1')
        b.post('request', 'user', 'scripts', 'approve spend?')
        b.post('decision', '*', 'scripts', 'freeze main')
        b.post('request', 'stray', 'bot', 'to nobody')

    def test_sections_and_content(self):
        f = Family(self.tmp.name)
        self._populate(f)
        _, _, md = f.run(T0 + 600)
        with open(os.path.join(f.dir, 'dashboard.md'), encoding='utf-8') as fh:
            self.assertEqual(fh.read(), md)
        order = [md.index(h) for h in ('## Waiting on you', '## Workloads', '## Monitors', '## Cost & health')]
        self.assertEqual(order, sorted(order))
        self.assertNotIn('## Queue', md)                     # R2668: same split as the console
        self.assertIn('### Addressed to you (1)', md)
        self.assertIn('approve spend?', md)
        self.assertIn('| scripts | long | ai | running / 1 (max 3) | s1 running 62% | 62% |', md)
        self.assertIn('stray _(not in spec)_', md)
        self.assertIn('Cards: ready 1 · not started (--after) 1 · claimed 1 (of them paused 0)', md)
        self.assertIn(f'| {self.r1} to finish | ', md)                        # the --after card, as a Monitors row
        self.assertIn('| not started |', md)
        self.assertIn('| a session to claim it | ', md)                  # the ready card nobody claimed
        self.assertIn('ready, unclaimed · → stray', md)
        self.assertIn('120,000 tokens, $1.50', md)
        self.assertIn('| open work addressed to workloads not in spec | stray |', md)
        self.assertNotIn('`start:user`', md)                 # humans are never started
        self.assertNotIn('`unread:', md)                     # the decision is still fresh

    def test_monitors_take_the_daemons_reason_and_paused_waits(self):
        f = Family(self.tmp.name)
        b = f.at(T0)
        r1 = b.post('request', 'scripts', 'bot', 'parked')['id']
        b.claim(r1, 'scripts', 's1')
        b.wait(r1, 's1', ['restart:daemon'], 'restarted', commit='abc1234')
        b.post('request', 'scripts', 'bot', 'ready one')
        rt = os.path.join(f.dir, '_runtime')
        os.makedirs(rt, exist_ok=True)
        with open(os.path.join(rt, 'instances.json'), 'w', encoding='utf-8') as fh:
            json.dump({'not_started': {'scripts': 'all 2 turn slots busy'}}, fh)
        _, _, md = f.run(T0 + 600)
        self.assertIn('| daemon restart | ', md)
        self.assertIn('| paused | restart daemon: waiting for the commit to merge |', md)
        self.assertIn('not started: all 2 turn slots busy', md)

    def test_background_reconcile_moves_dashboard_and_upkeep_off_the_caller(self):
        """R10660: the daemon's reconcile (background=True) returns the proposals and the live view at once; the
        dashboard and the plan upkeep run on a worker thread that the call does not wait for. proposals.json is
        rewritten only when a proposal changed; an unchanged board does not re-render the dashboard."""
        import importlib
        import threading
        from unittest import mock
        rc = importlib.import_module('brickyard.control.reconcile')
        f = Family(self.tmp.name)
        self._populate(f)
        pol = load_policy(f.dir)
        gate, entered = threading.Event(), threading.Event()
        real = rc._upkeep

        def slow_upkeep(*a):
            entered.set()
            gate.wait()                         # R11189: no deadline, released below or in cleanup
            return real(*a)
        self.addCleanup(gate.set)                   # a failed assert never leaves the worker parked
        with mock.patch.object(rc, 'INLINE', False), mock.patch.object(rc, '_upkeep', slow_upkeep):
            doc, view, md = rc.reconcile(f.dir, now=T0 + 600, policy=pol, background=True)
            self.assertIsNone(md)
            self.assertIn('scripts', {w['name'] for w in view['workloads']})
            self.assertTrue(doc['proposals'])
            self.assertTrue(entered.wait())             # R11189: no deadline; the worker is inside upkeep, the call already returned
            self.assertTrue(os.path.isfile(os.path.join(f.dir, '_board', 'proposals.json')))
            gate.set()
            last = rc.background_wait(f.dir)
            self.assertNotIn('error', last)
            with open(os.path.join(f.dir, 'dashboard.md'), encoding='utf-8') as fh:
                self.assertIn('## Workloads', fh.read())
            dash, props = (os.path.join(f.dir, 'dashboard.md'), os.path.join(f.dir, '_board', 'proposals.json'))
            os.utime(dash, (1, 1))
            os.utime(props, (1, 1))
            rc.reconcile(f.dir, now=T0 + 660, policy=pol, background=True)     # nothing on the board moved
            rc.background_wait(f.dir)
            self.assertEqual(os.stat(dash).st_mtime, 1)
            self.assertEqual(os.stat(props).st_mtime, 1)
            f.at(T0 + 700).post('request', 'scripts', 'bot', 'one more')
            rc.reconcile(f.dir, now=T0 + 720, policy=pol, background=True)     # the board moved: rendered again
            rc.background_wait(f.dir)
            self.assertNotEqual(os.stat(dash).st_mtime, 1)

    def test_determinism(self):
        outs = []
        for name in ('a', 'b'):
            f = Family(os.path.join(self.tmp.name, name))
            self._populate(f)
            f.run(T0 + 100)
            f.run(T0 + 600)
            r = []
            for rel in ('dashboard.md', os.path.join('_board', 'proposals.json')):
                with open(os.path.join(f.dir, rel), 'rb') as fh:
                    r.append(fh.read())
            outs.append(r)
            f.run(T0 + 600)                                  # same inputs again: same bytes
            with open(os.path.join(f.dir, 'dashboard.md'), 'rb') as fh:
                self.assertEqual(fh.read(), r[0])
        self.assertEqual(outs[0], outs[1])

    def test_empty_family(self):
        f = Family(self.tmp.name, spec='# nothing\n')
        doc, _, md = f.run(T0)
        self.assertEqual(doc['proposals'], [])
        self.assertIn('No open proposals.', md)
        self.assertIn('has no `## Workloads` table', md)
        self.assertIn('No workloads yet', md)


if __name__ == '__main__':
    unittest.main()
