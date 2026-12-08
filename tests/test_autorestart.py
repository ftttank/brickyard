"""Automatic restarts (board R397): each process is stale only for the files it loaded; the daemon restarts the
console / itself without asking once merges settled, leaves a notice, tries each change once; auto_restart
off brings back the ask-first flow.

Run: python -m pytest tests/test_autorestart.py   (from the repo root)
"""
import json
import os
import sys
import tempfile
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))

from test_ui import FakeRuntime, make_family  # noqa: E402

from brickyard.board import Board  # noqa: E402
from brickyard.daemon import autorestart, cli as dcli, console, loaded, selfrestart  # noqa: E402
from brickyard.daemon.core import Tick  # noqa: E402
from brickyard.daemon.policy import load_policy  # noqa: E402


class PkgCase(unittest.TestCase):
    """A fake package tree: daemon/core.py, ui/server.py, board.py, all older than the 'process' (start 1000)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pkg = os.path.join(self.tmp.name, 'brickyard')
        for rel in ('daemon/core.py', 'ui/server.py', 'board.py'):
            f = os.path.join(self.pkg, *rel.split('/'))
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, 'w').close()
            os.utime(f, (900, 900))

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, rel, t=5000):
        os.utime(os.path.join(self.pkg, *rel.split('/')), (t, t))


class LoadedFilesTest(PkgCase):
    def test_loaded_files_and_refresh(self):
        mods = {'a': types.SimpleNamespace(__file__=os.path.join(self.pkg, 'daemon', 'core.py')),
                'b': types.SimpleNamespace(__file__=os.path.join(self.tmp.name, 'elsewhere.py')),
                'c': types.SimpleNamespace(), 'd': types.SimpleNamespace(__file__=None)}
        self.assertEqual(loaded.loaded_files(self.pkg, mods), ['daemon/core.py'])
        rec, writes = {'modules': ['daemon/core.py']}, []
        self.assertFalse(loaded.refresh_modules(rec, writes.append, self.pkg, mods))
        mods['e'] = types.SimpleNamespace(__file__=os.path.join(self.pkg, 'board.py'))   # a lazy import
        self.assertTrue(loaded.refresh_modules(rec, writes.append, self.pkg, mods))
        self.assertEqual(rec['modules'], ['board.py', 'daemon/core.py'])
        self.assertEqual(len(writes), 1)

    def test_adapter_files_count(self):
        """R4408: the daemon imports its runtime from <repo>/adapters/; a change there makes it stale, and a
        commit that touched only that adapter is not 'untouched since start' (its restart:daemon wait stays)."""
        repo = os.path.join(self.tmp.name, 'repo')
        pkg = os.path.join(repo, 'src', 'brickyard')
        ad = os.path.join(repo, 'adapters', 'claude_code', 'runtime_claude.py')
        for f in (os.path.join(pkg, 'board.py'), ad):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, 'w').close()
            os.utime(f, (900, 900))
        mods = {'a': types.SimpleNamespace(__file__=os.path.join(pkg, 'board.py')),
                'r': types.SimpleNamespace(__file__=ad),
                'x': types.SimpleNamespace(__file__=os.path.join(repo, 'tests', 't.py'))}
        files = loaded.loaded_files(pkg, mods)
        self.assertEqual(files, ['../../adapters/claude_code/runtime_claude.py', 'board.py'])
        rec = {'pid': 1, 'ctime': 1000.0, 'modules': files, 'head': 'h0'}
        self.assertEqual(loaded.changed_files(rec, pkg), [])
        os.utime(ad, (5000, 5000))
        self.assertEqual(loaded.changed_files(rec, pkg), [('../../adapters/claude_code/runtime_claude.py', 5000)])
        self.assertEqual(loaded.newest_change(pkg), 5000)

        def run(args):
            if args[2] == 'merge-base':
                return (1, '') if args[-1] == 'h0' else (0, '')
            if args[2] == 'diff':                           # R12137: what changed from the start HEAD to disk
                return 0, 'adapters/claude_code/runtime_claude.py\n'
            if args[2:4] == ['rev-parse', 'HEAD']:
                return 0, 'd' * 40                          # the checked-out HEAD holds the commit
            return 1, ''
        self.assertFalse(loaded.commit_loaded('abc1234', rec, repo=repo, run=run, pkg=pkg))
        rec['modules'] = ['board.py']                       # before R4408: the adapter was not listed
        self.assertTrue(loaded.commit_loaded('abc1234', rec, repo=repo, run=run, pkg=pkg))

    def test_rule_md_files_count(self):
        """R5063/R5067: actionrules reads every RULE.md at import; a merge that only added or changed one (a new
        Playbook) makes a process that imported actionrules stale, and its commit is not 'loaded'."""
        repo = os.path.join(self.tmp.name, 'repo')
        pkg = os.path.join(repo, 'src', 'brickyard')
        init = os.path.join(pkg, 'actionrules', '__init__.py')
        old = os.path.join(pkg, 'actionrules', 'playbooks', 'reflect', 'RULE.md')
        for f in (os.path.join(pkg, 'board.py'), init, old):
            os.makedirs(os.path.dirname(f), exist_ok=True)
            open(f, 'w').close()
            os.utime(f, (900, 900))
        mods = {'a': types.SimpleNamespace(__file__=os.path.join(pkg, 'board.py'))}
        self.assertEqual(loaded.loaded_files(pkg, mods), ['board.py'])      # no actionrules: no RULE.md
        mods['r'] = types.SimpleNamespace(__file__=init)
        files = loaded.loaded_files(pkg, mods)
        self.assertEqual(files, ['actionrules/**/RULE.md', 'actionrules/__init__.py', 'board.py'])
        rec = {'pid': 1, 'ctime': 1000.0, 'modules': files, 'head': 'h0'}
        self.assertEqual(loaded.changed_files(rec, pkg), [])
        new = os.path.join(pkg, 'actionrules', 'playbooks', 'newskill', 'RULE.md')   # added after the start
        os.makedirs(os.path.dirname(new))
        open(new, 'w').close()
        os.utime(new, (5000, 5000))
        self.assertEqual(loaded.changed_files(rec, pkg), [('actionrules/playbooks/newskill/RULE.md', 5000)])
        self.assertEqual(loaded.newest_change(pkg), 5000)
        self.assertEqual(loaded.changed_files({**rec, 'modules': ['board.py']}, pkg), [])

        diff = ['src/brickyard/actionrules/playbooks/newskill/RULE.md\n']

        def run(args):
            if args[2] == 'merge-base':
                return (1, '') if args[-1] == 'h0' else (0, '')
            if args[2] == 'diff':
                return 0, diff[0]
            if args[2:4] == ['rev-parse', 'HEAD']:
                return 0, 'd' * 40
            return 1, ''
        self.assertFalse(loaded.commit_loaded('abc1234', rec, repo=repo, run=run, pkg=pkg))
        self.assertTrue(loaded.commit_loaded('abc1234', {**rec, 'modules': ['board.py']}, repo=repo, run=run,
                                             pkg=pkg))                # a process that never read the rules
        diff[0] = 'docs/notes.md\nsrc/brickyard/actionrules/README.md\n'
        self.assertTrue(loaded.commit_loaded('abc1234', rec, repo=repo, run=run, pkg=pkg))

    def test_records_list_this_process_modules(self):
        fdir = make_family(self.tmp.name, {'max_total': 0})
        self.assertIn('daemon/selfrestart.py', selfrestart.write_record(fdir, ['run'], log='x')['modules'])
        self.assertIn('daemon/console.py', console.write_record(fdir, [], '127.0.0.1', 1)['modules'])
        self.assertNotIn('modules', console.write_record(fdir, [], '127.0.0.1', 1, pid=99999))   # not ours


class OnlyWhatItLoadedTest(PkgCase):
    def setUp(self):
        super().setUp()
        self.daemon = {'pid': 1, 'ctime': 1000.0, 'modules': ['daemon/core.py', 'board.py']}
        self.console = {'pid': 2, 'ctime': 1000.0, 'modules': ['ui/server.py', 'board.py']}

    def stale(self):
        return (bool(selfrestart.changed(self.daemon, self.pkg)), bool(console.changed(self.console, self.pkg)),
                bool(selfrestart.code_newer(self.daemon, self.pkg)), console.code_newer(self.console, self.pkg))

    def test_a_ui_merge_restarts_only_the_console(self):
        self.assertEqual(self.stale(), (False, False, False, False))
        self.touch('ui/server.py')
        self.assertEqual(self.stale(), (False, True, False, True))
        self.assertEqual(console.changed(self.console, self.pkg), [('ui/server.py', 5000)])

    def test_a_daemon_merge_restarts_only_the_daemon_and_shared_code_both(self):
        self.touch('daemon/core.py')
        self.assertEqual(self.stale(), (True, False, True, False))
        self.touch('board.py', 6000)
        self.assertEqual(self.stale(), (True, True, True, True))
        self.assertEqual(selfrestart.changed(self.daemon, self.pkg)[0], ('board.py', 6000))   # newest first

    def test_old_records_fall_back_to_the_tree(self):
        self.touch('ui/server.py')
        self.daemon.pop('modules')
        self.console.pop('modules')
        self.assertEqual(self.stale(), (False, True, False, True))   # daemon: tree minus ui/ (R195); console: all


class GateTest(unittest.TestCase):
    pol = {'restart_quiet': 180.0, 'restart_max_defer': 1800.0}

    def test_waits_for_quiet_and_no_turns(self):
        ch = [('ui/server.py', 9000.0)]
        self.assertIn('changed', autorestart.gate(self.pol, 9100, ch, 0, newest=9050))      # merges still landing
        self.assertIsNone(autorestart.gate(self.pol, 9300, ch, 0, newest=9050))
        self.assertIn('turn', autorestart.gate(self.pol, 9300, ch, 2, newest=9050))         # a turn runs
        self.assertIsNone(autorestart.gate(self.pol, 9000 + 1801, ch, 2, newest=9050))     # waited long enough
        self.assertIn('turn', autorestart.gate(dict(self.pol, restart_max_defer=None), 99999, ch, 1, newest=9050))

    def test_turns_of_a_resident_runtime_do_not_defer(self):     # R281: they outlive the restart
        from brickyard.resident import ResidentRuntime
        from brickyard.runtime import Runtime
        recs = [{'turn': {'running': True}}, {'turn': {'running': True}}, {'turn': {'running': False}}, {}]
        self.assertTrue(ResidentRuntime.turns_survive_restart)
        self.assertEqual(autorestart.blocking_turns(types.SimpleNamespace(turns_survive_restart=True), recs), 0)
        self.assertEqual(autorestart.blocking_turns(Runtime(), recs), 2)
        self.assertEqual(autorestart.blocking_turns(None, recs), 2)

    def test_steady_merges_do_not_hold_it_forever(self):     # R773: each merge pushed the eta 3m further
        ch = [('ui/server.py', 9000.0)]
        h = autorestart.hold(self.pol, 10700, ch, 0, newest=10690)           # a merge 10s ago, 28m in
        self.assertEqual((h['why'], h['eta'], h['latest']), ('quiet', 10800, 10800))   # eta capped
        self.assertIsNone(autorestart.hold(self.pol, 10801, ch, 0, newest=10790))     # past the cap: go
        self.assertEqual(autorestart.hold(dict(self.pol, restart_max_defer=None), 99999, ch, 0,
                                          newest=99990)['why'], 'quiet')      # no cap: waits as before

    def test_hold_says_why_and_when(self):          # R610: the console shows this instead of a silent wait
        ch = [('ui/server.py', 9000.0)]
        self.assertEqual(autorestart.hold(self.pol, 9100, ch, 0, newest=9050),
                         {'why': 'quiet', 'changed_t': 9050, 'quiet': 180.0, 'eta': 9230, 'latest': 10800})
        self.assertEqual(autorestart.hold(self.pol, 9300, ch, 2, newest=9050), {'why': 'turns', 'turns': 2, 'eta': 10800})
        self.assertIsNone(autorestart.hold(self.pol, 9300, ch, 0, newest=9050))

    def test_waits_for_a_running_merge_train(self):     # R826: a restart killed the train mid-suite
        ch = [('daemon/core.py', 9000.0)]
        self.assertEqual(autorestart.hold(self.pol, 9300, ch, 0, newest=9050, merging=9200),
                         {'why': 'merge', 'started_t': 9200, 'eta': None})
        self.assertEqual(autorestart.hold(self.pol, 9100, ch, 0, newest=9050, merging=9080)['why'], 'quiet')
        self.assertEqual(autorestart.hold(self.pol, 9300, ch, 1, newest=9050, merging=9200)['why'], 'turns')
        # past restart_max_defer the turns no longer hold it, the train still does (it is bounded)
        self.assertEqual(autorestart.hold(self.pol, 9000 + 1801, ch, 1, newest=9050, merging=10500)['why'], 'merge')
        self.assertIsNone(autorestart.hold(self.pol, 10500 + autorestart.TRAIN_MAX, ch, 0, newest=9050,
                                           merging=10500))                     # a hung train: go anyway
        self.assertIsNone(autorestart.hold(self.pol, 9300, ch, 0, newest=9050, merging=None))
        self.assertIn('merge train', autorestart.gate(self.pol, 9300, ch, 0, newest=9050, merging=9200))

    def test_restart_why_merge_text(self):
        snap = types.SimpleNamespace(now=9300.0, fdir=os.devnull, _restart=None, reg=types.SimpleNamespace(
            instances={}, data={'restart_hold': {}}))
        snap._restart = {'merging': [], 'daemon': {'why': 'merge', 'started_t': 9180.0, 'eta': None}}
        from brickyard.ui import views
        self.assertEqual(views.restart_why(snap, 'daemon'), 'auto-restart after the merge run finishes (2m so far; no new merge starts meanwhile)')

    def test_restart_why_text(self):
        snap = types.SimpleNamespace(now=9100.0, fdir=os.devnull, _restart=None, reg=types.SimpleNamespace(
            instances={'i1': {'workload': 'w', 'merging': {'branch': 'w/abc', 't': 8980.0}}},
            data={'restart_hold': {'console': {'why': 'quiet', 'changed_t': 9050, 'quiet': 180.0, 'eta': 9230}}}))
        from brickyard.ui import views
        why = views.restart_why(snap, 'console')
        self.assertIn('merging (w/abc, 2m', why)
        self.assertIn(f'auto-restart at {time.strftime("%H:%M", time.localtime(9230))}: code quiet for 3m', why)
        snap._restart['console']['latest'] = 10800
        self.assertIn(f'{time.strftime("%H:%M", time.localtime(10800))} at the latest', views.restart_why(snap, 'console'))
        self.assertNotIn('merging', views.restart_why(snap, 'console', merging=False))
        self.assertEqual(views.restart_why(snap, 'daemon', merging=False), None)

    def test_policy_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            pol = load_policy(make_family(d, {'max_total': 0}))
        self.assertEqual((pol['auto_restart'], pol['restart_quiet'], pol['restart_max_defer'], pol['merge_cadence']),
                         (True, 180.0, 1800.0, 180.0))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(load_policy(make_family(d, {'max_total': 0, 'merge_cadence': 0}))['merge_cadence'], 0.0)

    def test_cadence_drops_the_quiet_wait(self):          # R837: code changes only when a round's train merges
        ch = [('ui/server.py', 9000.0)]
        pol = dict(self.pol, merge_cadence=180.0)
        self.assertIsNone(autorestart.hold(pol, 9100, ch, 0, newest=9090))                # restart right away
        self.assertEqual(autorestart.hold(pol, 9100, ch, 2, newest=9090)['why'], 'turns')  # still not mid-turn
        self.assertEqual(autorestart.hold(pol, 9100, ch, 0, newest=9090, merging=9095)['why'], 'merge')
        self.assertEqual(autorestart.hold(self.pol, 9100, ch, 0, newest=9090)['why'], 'quiet')   # cadence off

    def test_next_round_text(self):
        from brickyard.ui import views
        hm = lambda t: time.strftime('%H:%M', time.localtime(t))      # noqa: E731

        def snap(rnd, merging=()):
            s = types.SimpleNamespace(now=9100.0, fdir=os.devnull, _restart=None, reg=types.SimpleNamespace(
                instances={f'i{n}': {'workload': 'w', 'merging': {'branch': b, 't': 9000.0}}
                           for n, b in enumerate(merging)}, data={'restart_hold': {}, 'merge_round': rnd}))
            return s
        self.assertIsNone(views.next_round(snap(None)))
        self.assertIsNone(views.next_round(snap({'cadence': 0})))
        self.assertEqual(views.next_round(snap({'cadence': 180.0, 't': 9000.0, 'next': 9180.0})),
                         f'next merge round at {hm(9180)} (every 3m), restart after it')
        self.assertEqual(views.next_round(snap({'cadence': 180.0, 'next': 9100.0, 'wait': 'console',
                                                'latest': 9400.0})),
                         f'restarting console first, then the next merge round, by {hm(9400)} at the latest')
        self.assertEqual(views.next_round(snap({'cadence': 180.0, 't': 9000.0}, ['w/a'])),
                         'merge round running, restart right after it merges')
        self.assertIn('queued for the next merge round',
                      views.next_round(snap({'cadence': 180.0, 't': 9000.0}, ['w/a']), queued=True))
        self.assertEqual(views.next_round(snap({'cadence': 180.0})), 'next merge round on the next tick, restart after it')
        # R11462: the brief form follows "no merge running · next " in the Daemon card's summary
        self.assertEqual(views.next_round(snap({'cadence': 180.0, 't': 9000.0, 'next': 9180.0}), brief=True),
                         f'at {hm(9180)} (every 3m)')
        self.assertEqual(views.next_round(snap({'cadence': 180.0, 'next': 9100.0, 'wait': 'daemon',
                                                'latest': 9400.0}), brief=True),
                         f'after the daemon restarts, by {hm(9400)} at the latest')
        self.assertEqual(views.next_round(snap({'cadence': 180.0}), brief=True), 'on the next tick')


class AutoConsoleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def family(self, **pol):
        self.fdir = make_family(self.tmp.name, dict({'max_total': 0}, **pol))
        self.board = Board(os.path.join(self.fdir, '_board'))
        self.rec = console.write_record(self.fdir, [], '127.0.0.1', 1234, 'http://127.0.0.1:1234/')

    def run_tick(self, changed, newest):
        t = Tick(self.fdir, FakeRuntime())
        t.console_restart = lambda fdir: (self.calls.append(fdir) or (True, 'console restarted: test'))
        t.console_changed = lambda rec: changed
        t.console_code_newer = lambda rec: bool(changed)
        t.newest_change = newest
        return [a for a in t.run() if a['action'].startswith('console_restart')]

    def notices(self):
        return [i for i in self.board.fold().values() if i['kind'] == 'notice' and i['from'] == 'daemon']

    def test_restarts_without_asking_once_merges_settled(self):
        self.family(merge_cadence=0)          # the quiet wait applies with the cadence off (R837)
        now = time.time()
        ch = [('ui/server.py', now - 400)]
        self.assertEqual(self.run_tick([], now - 400), [])                       # up to date
        self.assertEqual(self.run_tick(ch, now - 30), [])                         # a merge 30s ago: wait
        self.assertEqual(self.calls, [])
        from brickyard.daemon.registry import Registry
        h = Registry(self.fdir).data['restart_hold']['console']                  # R610: why, for the console
        self.assertEqual((h['why'], h['eta']), ('quiet', now - 30 + 180))
        acts = self.run_tick(ch, now - 400)
        self.assertNotIn('console', Registry(self.fdir).data['restart_hold'])
        self.assertEqual([(a['id'], a['ok']) for a in acts], [('auto', True)])
        self.assertEqual(len(self.calls), 1)
        (n,) = self.notices()
        self.assertEqual(n['to'], 'user')
        self.assertIn('auto-restarted the console', n['title'])
        self.assertIn('ui/server.py', n['body'])
        self.assertEqual(self.run_tick(ch, now - 400), [])                       # same change: once
        self.assertEqual(len(self.calls), 1)
        self.assertFalse([i for i in self.board.fold().values() if i.get('type') == console.TYPE])   # no request

    def test_auto_off_asks_as_before(self):
        self.family(auto_restart=False)
        now = time.time()
        self.assertEqual([a['action'] for a in self.run_tick([('ui/server.py', now - 400)], now - 400)],
                         ['console_restart_proposed'])
        self.assertEqual(self.calls, [])


class SiblingConsoleTest(unittest.TestCase):
    """R60: one console serves its home family and the siblings next to it, but writes console.json only at home."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []
        self.fdir = make_family(self.tmp.name, {'max_total': 0, 'merge_cadence': 0})
        self.home = os.path.join(os.path.dirname(self.fdir), 'home')
        Board(os.path.join(self.home, '_board')).ensure()
        self.rec = console.write_record(self.home, [], '127.0.0.1', 1234, 'http://127.0.0.1:1234/')

    def tearDown(self):
        self.tmp.cleanup()

    def test_find_record_reaches_the_home_family(self):
        rec = console.find_record(self.fdir)
        self.assertEqual(rec['pid'], self.rec['pid'])
        self.assertEqual(os.path.normcase(rec['home']), os.path.normcase(os.path.abspath(self.home)))
        self.assertNotIn('home', console.find_record(self.home))

    def test_restarter_is_home_while_its_daemon_runs(self):
        rec = console.find_record(self.fdir)
        norm = lambda d: os.path.normcase(os.path.abspath(d))   # noqa: E731
        self.assertEqual(norm(console.restarter(self.fdir, rec, lambda d: True)), norm(self.home))
        self.assertFalse(console.restarts_here(self.fdir, rec, lambda d: True))
        alive = lambda d: norm(d) == norm(self.fdir)             # noqa: E731  home daemon stopped
        self.assertTrue(console.restarts_here(self.fdir, rec, alive))
        self.assertIsNone(console.restarter(self.fdir, rec, lambda d: False))

    def run_tick(self, alive):
        now = time.time()
        t = Tick(self.fdir, FakeRuntime())
        t.console_restart = lambda fdir: (self.calls.append(fdir) or (True, 'console restarted: test'))
        t.console_changed = lambda rec: [('ui/server.py', now - 400)]
        t.console_code_newer = lambda rec: True
        t.newest_change = now - 400
        t.daemon_alive = alive
        return [a for a in t.run() if a['action'].startswith('console_restart')]

    def test_sibling_daemon_leaves_it_to_a_running_home_daemon(self):
        self.assertEqual(self.run_tick(lambda d: True), [])
        self.assertEqual(self.calls, [])

    def test_sibling_daemon_restarts_it_when_home_daemon_is_down(self):
        norm = lambda d: os.path.normcase(os.path.abspath(d))   # noqa: E731
        acts = self.run_tick(lambda d: norm(d) == norm(self.fdir))
        self.assertEqual([(a['id'], a['ok']) for a in acts], [('auto', True)])
        self.assertEqual([norm(c) for c in self.calls], [norm(self.home)])   # the home family's record is used

    def test_restart_wait_settles_against_the_sibling_console(self):
        b = Board(os.path.join(self.fdir, '_board'))
        it = b.post('request', 'w', 'user', 'x', 'y')
        b.claim(it['id'], 'w', 'w-1')
        b.wait(it['id'], 'w-1', ['restart:console'], 'live once the console restarts')
        t = Tick(self.fdir, FakeRuntime())
        t.restart_code_newer = {'daemon': lambda rec: None, 'console': lambda rec: False}
        t.restart_waits()
        self.assertEqual(b.fold()[it['id']]['state'], 'done')

    def test_label_names_who_restarts(self):
        from brickyard.ui import views
        snap = types.SimpleNamespace(fdir=self.fdir)
        orig = console.restarter
        try:
            console.restarter = lambda fdir, rec, alive=None: os.path.abspath(self.home)
            self.assertIn("home family's daemon", views._console_who(snap))
            console.restarter = lambda fdir, rec, alive=None: None
            self.assertIn('no daemon running', views._console_who(snap))
        finally:
            console.restarter = orig


class AutoDaemonTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def family(self, **pol):
        self.fdir = make_family(self.tmp.name, dict({'max_total': 0}, **pol))
        self.board = Board(os.path.join(self.fdir, '_board'))
        self.rec = selfrestart.write_record(self.fdir, ['run'], log=os.path.join(self.tmp.name, 'out.txt'))

    def self_restart(self, due):
        logged = []

        def log(e):
            logged.append(e)
            return dict(e, t=time.time())
        took = dcli.self_restart(self.fdir, self.rec, log, auto_due=lambda *a, **k: due)
        return took, logged

    def test_restarts_without_asking(self):
        self.family()
        took, logged = self.self_restart([('daemon/core.py', 5000.0)])
        self.assertTrue(took)                              # R10306-4: the caller exits for its launcher
        self.assertEqual([(e['action'], e['id']) for e in logged], [('daemon_restart', 'auto')])
        items = self.board.fold().values()
        self.assertFalse([i for i in items if i.get('type') == selfrestart.TYPE])            # no request
        (n,) = [i for i in items if i['kind'] == 'notice']
        self.assertIn('auto-restarted the daemon', n['title'])
        self.assertEqual(selfrestart._load_state(self.fdir)['auto_for'], 5000.0)

    def test_a_change_is_restarted_for_once(self):
        self.family(merge_cadence=0)
        now = time.time()
        took, _ = self.self_restart([('daemon/core.py', now - 400)])
        self.assertTrue(took)
        pol = load_policy(self.fdir)                       # auto_due itself: the same change is not tried again
        ch = [('daemon/core.py', now - 400)]
        self.assertIsNone(selfrestart.auto_due(self.fdir, self.rec, pol, now, 0, changed_fn=lambda r: ch,
                                               newest=now - 400))
        ch2 = [('daemon/core.py', now - 300)]
        self.assertIsNone(selfrestart.auto_due(self.fdir, self.rec, pol, now, 0, changed_fn=lambda r: ch2,
                                               newest=now - 30))               # merges still landing
        self.assertEqual(selfrestart.restart_hold(self.fdir)['eta'], now - 30 + 180)   # R610: for the console
        self.assertEqual(selfrestart.auto_due(self.fdir, self.rec, pol, now, 0, changed_fn=lambda r: ch2,
                                              newest=now - 300), ch2)
        self.assertIsNone(selfrestart.restart_hold(self.fdir))

    def test_waits_for_its_merge_train_and_starts_no_new_one(self):     # R826
        self.family()
        now = time.time()
        pol = load_policy(self.fdir)
        ch = [('daemon/core.py', now - 400)]
        self.assertIsNone(selfrestart.auto_due(self.fdir, self.rec, pol, now, 0, changed_fn=lambda r: ch,
                                               newest=now - 400, merging=now - 60))
        h = selfrestart.restart_hold(self.fdir)
        self.assertEqual((h['why'], h['started_t'], h['pid']), ('merge', now - 60, os.getpid()))
        self.assertTrue(selfrestart.draining_merges(self.fdir))
        self.assertFalse(selfrestart.draining_merges(self.fdir, pid=os.getpid() + 1))   # an older daemon's hold
        # the tick starts no new train while draining
        t = Tick(self.fdir, FakeRuntime())
        t.refresh_board()             # R9181: merges() reads the board (members' handed-in card branches)
        t.pol['merge_queue'], t.dry = True, False
        asked = []
        t.merge_candidate = lambda rec: asked.append(rec['id'])
        t.reg.instances['i1'] = {'id': 'i1', 'workload': 'w', 'state': 'stopped', 'started_t': 1.0}
        t.merges()
        self.assertEqual(asked, [])
        # train over: due now, and the hold (with the drain) is gone
        self.assertEqual(selfrestart.auto_due(self.fdir, self.rec, pol, now, 0, changed_fn=lambda r: ch,
                                              newest=now - 400, merging=None), ch)
        self.assertFalse(selfrestart.draining_merges(self.fdir))
        t.merges()
        self.assertEqual(asked, ['i1'])

    def cadence_tick(self, now, stale=None):
        """A tick object whose merge queue lands instance i1's branch at once (SyncRunner), the console stale
        with `stale` ([(file, mtime)]) or up to date."""
        from brickyard.daemon.mergequeue import SyncRunner
        t = Tick(self.fdir, FakeRuntime(), now=now)
        t.refresh_board()             # R9181: merges() reads the board (members' handed-in card branches)
        t.pol['merge_queue'], t.dry = True, False
        t.merge_candidate = lambda rec: {'branch': 'b', 'repo': 'r', 'base': 'master', 'path': 'p'}
        t.merge_fn = lambda infos: (self.trains.append(now), [{'status': 'merged'} for _ in infos])[1]
        t.merge_done = lambda inst, res: self.landed.append((now, inst))
        t.console_changed = lambda rec: stale or []
        t.reg.instances['i1'] = {'id': 'i1', 'workload': 'w', 'state': 'stopped', 'started_t': 1.0}
        self.runner = getattr(self, 'runner', None) or SyncRunner()
        t.merge_runner = self.runner
        return t

    def test_merge_cadence_one_train_per_round_restart_in_between(self):     # R837
        self.family()
        from brickyard.daemon.registry import Registry
        console.write_record(self.fdir, [], '127.0.0.1', 1234)          # a console of this process: running
        self.trains, self.landed, now = [], [], float(int(time.time()))     # (Windows: no timestamps near 0)
        t = self.cadence_tick(now)
        t.merges()
        t.save()
        self.assertEqual(self.trains, [now])                            # first round: at once
        rnd = Registry(self.fdir).data['merge_round']
        self.assertEqual((rnd['t'], rnd['next'], rnd['cadence']), (now, now + 180, 180.0))
        t = self.cadence_tick(now + 60)
        t.merges()                                                      # polls the finished train, no new one
        t.save()
        self.assertEqual((self.trains, self.landed), ([now], [(now + 60, 'i1')]))
        self.assertEqual(Registry(self.fdir).data['merge_round']['wait'], 'cadence')
        # due again, but the merge made the console stale: the restart goes first
        t = self.cadence_tick(now + 200, stale=[('ui/server.py', now + 50)])
        t.merges()
        t.save()
        self.assertEqual(self.trains, [now])
        rnd = Registry(self.fdir).data['merge_round']
        self.assertEqual((rnd['wait'], rnd['due'], rnd['latest']), ('console', now + 200, now + 380))
        # restarted (console_auto_for marks it): the next round starts
        rec = console.read_record(self.fdir)
        reg = Registry(self.fdir)
        reg.data['console_auto_for'] = [rec['pid'], rec.get('started_t'), now + 50]
        reg.save()
        t = self.cadence_tick(now + 260, stale=[('ui/server.py', now + 50)])
        t.merges()
        t.save()
        self.assertEqual(self.trains, [now, now + 260])

    def test_merge_cadence_restart_waited_for_one_cadence_at_most(self):
        self.family()
        console.write_record(self.fdir, [], '127.0.0.1', 1234)
        self.trains, self.landed, now = [], [], float(int(time.time()))
        stale =[('ui/server.py', now - 5)]
        t = self.cadence_tick(now, stale=stale)
        t.merges()
        t.save()
        self.assertEqual(self.trains, [])                               # no round yet: the restart goes first
        t = self.cadence_tick(now + 170, stale=stale)                    # a turn keeps holding the restart ...
        t.merges()
        t.save()
        self.assertEqual(self.trains, [])
        t = self.cadence_tick(now + 181, stale=stale)                    # ... one cadence: the train goes anyway
        t.merges()
        self.assertEqual(self.trains, [now + 181])

    def test_merge_cadence_off_trains_back_to_back(self):
        self.family(merge_cadence=0)
        console.write_record(self.fdir, [], '127.0.0.1', 1234)
        self.trains, self.landed, now = [], [], float(int(time.time()))
        for dt in (0, 10, 20):
            t = self.cadence_tick(now + dt, stale=[('ui/server.py', now - 5)])
            t.merges()
            t.save()
        self.assertEqual(self.trains, [now, now + 10, now + 20])
        from brickyard.daemon.registry import Registry
        self.assertNotIn('merge_round', Registry(self.fdir).data)

    def test_runner_reports_a_running_train_only(self):
        from brickyard.daemon.mergequeue import Runner
        import threading
        r, go = Runner(), threading.Event()
        fdir = os.path.abspath(self.tmp.name)
        self.assertIsNone(r.train_started(fdir))
        r.start(fdir, ['i1'], [{'branch': 'b'}], fn=lambda infos: (go.wait(), [{'status': 'merged'}])[1])
        self.addCleanup(go.set)                                      # a failed assert never leaves the train parked
        self.assertIsNotNone(r.train_started(fdir))
        go.set()
        r.jobs[fdir]['thread'].join()                                # R11189: no deadline
        self.assertIsNone(r.train_started(fdir))                     # done, not yet polled: nothing to lose
        res = r.poll(fdir)
        self.assertEqual([(i, x['status']) for i, x in res], [('i1', 'merged')])
        self.assertTrue(res[0][1]['ended_t'])                        # R3127: when the train ended

    def test_not_due_nothing_happens(self):
        self.family()
        took, logged = self.self_restart(None)
        self.assertEqual((took, logged, self.calls), (False, [], []))

    def test_auto_off_proposes_instead(self):
        self.family(auto_restart=False)
        self.rec['ctime'] = self.rec['started_t'] = 1.0       # started long before its code: stale
        took, logged = self.self_restart([('daemon/autorestart.py', time.time())])
        self.assertFalse(took)
        self.assertEqual(self.calls, [])
        self.assertEqual([e['action'] for e in logged], ['daemon_restart_proposed'])


if __name__ == '__main__':
    unittest.main()
