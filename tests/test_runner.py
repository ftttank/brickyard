"""A member's machine (R9179, R14531 / R14574): the runner is retired into the daemon's executor (memberhome).

Here: the host side of a member's card worked on another machine (another folder here) -- claim over the API, the
card's ab/<id> worktree of the member's clone (memberhome.Repo), the remote `ab done` pushing only ab/<id> --, the
executor's self-update (memberhome.Home: host.code, api refusal, launcher, dependencies) and the `runner` shell."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), 'src'))
sys.path.insert(0, HERE)

from brickyard import launcher, memberhome, members, memberwork, remote, runner  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
from brickyard.remote import RemoteError  # noqa: E402
from test_ui import ServerBase  # noqa: E402


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit_file(cwd, rel, text, msg):
    p = os.path.join(cwd, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(text)
    git(cwd, 'add', rel)
    git(cwd, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', msg)


def result(path, conclusion='did it', **more):
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(dict({'conclusion': conclusion, 'explain': 'the answer', 'basis': [{'fact': 'a fact', 'from': 'x.py:1'}],
                        'knowledge': 'none'}, **more), fh)


class MemberHostTest(ServerBase):
    """The host's side of a member's card: what an instance on the member's machine does with its AB_REMOTE file."""
    runtime = False

    def setUp(self):
        super().setUp()
        self.device = members.add(self.fdir, 'alice')
        got = members.add_machine(self.fdir, 'alice', 'box')       # R16747: the executor's own token
        self.tok, self.mid = got['token'], got['id']
        members.enable(self.fdir)
        members.set_setting(self.fdir, 'alice', 'can_code', True)      # R16744
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        # R9181: a hand-in with a branch needs the workload's code repo on the host (memberwork.merge_record)
        write_policy(self.fdir, dict(read_policy_raw(self.fdir),
                                     worktrees={'scripts': {'repo': os.path.join(self.tmp.name, 'host-repo')}}))
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time()
        reg.save()
        root = self.tmp.name
        self.origin = os.path.join(root, 'github.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', self.origin)
        seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', self.origin, seed)
        git(seed, 'checkout', '-q', '-b', 'master')
        commit_file(seed, '.brickyard/knowledge/k.md', 'knowledge\n', 'init')
        git(seed, 'push', '-q', 'origin', 'master')
        self.master0 = git(self.origin, 'rev-parse', 'master')
        self.home = os.path.join(root, 'member-machine', 'runner')
        self.hcfg = {'url': self.c.base, 'family': 'fam', 'token': self.tok}

    def card(self, title='a task for alice'):
        cid = self.board.post('request', 'scripts', 'user', title, 'do the thing')['id']
        code, res = self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[:2]
        self.assertEqual(code, 200, res)
        return cid

    def work(self, cid, act=None, repo=None, knowledge=None, hand_in=True):
        """One card the way an instance on the member's machine works it -> its AB_REMOTE settings."""
        inst = f'alice-pc-{cid}'
        remote.call(self.hcfg, '/api/member/claim', {'id': cid, 'instance': inst})
        repo = repo or memberhome.Repo(self.origin, self.home, env=memberhome.git_env(dict(self.hcfg)))
        repo.pull()
        wt = repo.worktree(cid)
        rcfg = dict(self.hcfg, instance=inst, clone=repo.path, worktree=wt, base=f'origin/{repo.base}')
        if knowledge:
            knowledge.pull()
            rcfg['knowledge'], rcfg['knowledge_base'] = knowledge.worktree(cid)
        if act:
            act(wt, cid, rcfg)
        if hand_in:
            path = os.path.join(self.tmp.name, f'{cid}-fields.json')
            result(path, f'{cid} done')
            remote.done(rcfg, cid, path)
        return rcfg

    def test_code_card_pushes_its_branch_and_hands_in(self):
        cid = self.card()
        self.work(cid, lambda wt, c, r: commit_file(wt, 'src/x.py', 'x = 1\n', f'{c}: x'))
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        self.assertEqual(it['fields']['conclusion'], f'{cid} done')
        sha = git(self.origin, 'rev-parse', f'refs/heads/ab/{cid}')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertEqual(git(self.origin, 'rev-parse', 'master'), self.master0)     # master untouched
        self.assertEqual(it['instance'], f'm.alice.{self.mid}-alice-pc-{cid}')

    def test_both_clones_come_from_the_hosts_git_service_by_default(self):
        """R11547-1: both clones come from the host console (gitserve), and the card branch lands in the member's
        namespace there, not among the host's branches; R14214: the cards reply names the sha members clone."""
        host = os.path.join(self.tmp.name, 'host-repo')
        git(self.tmp.name, 'init', '-q', '-b', 'master', host)
        commit_file(host, 'a.txt', 'a\n', 'init')
        master = git(host, 'rev-parse', 'HEAD')
        krepo = os.path.join(self.fdir, '.brickyard')
        git(self.tmp.name, 'init', '-q', '-b', 'master', krepo)
        commit_file(krepo, 'knowledge/k.md', 'k\n', 'k')
        cfg = memberhome.load_config(os.path.join(self.tmp.name, 'none.json'), dict(self.hcfg, home=self.home))
        self.assertEqual((cfg['repo'], cfg['knowledge_repo']),
                         (f'{self.c.base}/git/fam/code', f'{self.c.base}/git/fam/knowledge'))
        h = memberhome.Home(cfg, out=lambda s: None)
        cid = self.card()
        self.work(cid, lambda wt, c, r: commit_file(wt, 'x.py', 'x = 1\n', f'{c}: x'), repo=h.repo,
                  knowledge=h.knowledge)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        self.assertTrue(os.path.isfile(os.path.join(h.knowledge.path, 'knowledge', 'k.md')))
        sha = git(host, 'rev-parse', f'refs/namespaces/m-alice/refs/heads/ab/{cid}')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertEqual(git(host, 'branch', '--list', 'ab/*'), '')
        self.assertEqual(git(host, 'rev-parse', 'master'), master)
        self.assertNotIn(self.tok, git(h.repo.path, 'config', '--list'))      # header, not config
        self.assertEqual(remote.call(self.hcfg, '/api/member/cards')['host']['code'], master)

    def test_knowledge_the_card_writes_goes_to_the_host_and_lands_when_the_card_takes_effect(self):
        """R12075: the agent writes knowledge in the card's own worktree of the knowledge clone (ab/<id>), `ab done`
        commits what is left there and pushes it to the member's namespace on the host, the host makes it
        card/<id>, and the daemon's knowtrees lands it; the member never writes the host's branch."""
        from brickyard import knowledge as kn
        from brickyard.daemon import knowtrees
        krepo = os.path.join(self.fdir, '.brickyard')
        git(self.tmp.name, 'init', '-q', '-b', 'master', krepo)
        commit_file(krepo, 'knowledge/k.md', 'k\n', 'k')
        kmaster = git(krepo, 'rev-parse', 'master')
        cfg = memberhome.load_config(os.path.join(self.tmp.name, 'none.json'), dict(self.hcfg, home=self.home))
        kclone = memberhome.KnowledgeRepo(cfg['knowledge_repo'], self.home, memberhome.git_env(cfg))
        cid = self.card()

        def act(wt, c, rcfg):
            kwt = rcfg['knowledge']
            commit_file(kwt, 'knowledge/new.md', 'learned\n', f'{c}: knowledge')
            with open(os.path.join(kwt, 'knowledge', 'left.md'), 'w', encoding='utf-8') as fh:
                fh.write('left\n')                      # not committed: ab done commits it
            git(kwt, 'config', 'user.email', 't@t')
            git(kwt, 'config', 'user.name', 't')
        self.work(cid, act, knowledge=kclone)
        self.assertEqual(self.items()[cid]['state'], 'done')
        self.assertEqual(git(kclone.path, 'rev-parse', 'HEAD'), kmaster)     # the clone's checkout untouched
        pushed = git(krepo, 'rev-parse', f'refs/namespaces/m-alice/refs/heads/ab/{cid}')
        self.assertEqual(git(krepo, 'rev-parse', f'card/{cid}'), pushed)
        self.assertEqual(git(krepo, 'rev-parse', 'master'), kmaster)        # not merged by the member
        self.assertEqual(knowtrees.plan(self.fdir, self.items()), [(cid, knowtrees.LAND)])
        self.assertEqual(knowtrees.land(self.fdir, cid)['status'], 'landed')
        self.assertEqual(git(krepo, 'show', 'master:knowledge/new.md'), 'learned')
        self.assertEqual(git(krepo, 'show', 'master:knowledge/left.md'), 'left')
        self.assertEqual(knowtrees.branches(kn.knowledge_repo(self.fdir)), [])

    def test_question_card_hands_in_the_answer_alone(self):
        cid = self.card('a question')
        self.work(cid)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done')
        self.assertIsNone(it.get('delivery'))
        self.assertEqual(git(self.origin, 'branch', '--list', 'ab/*'), '')
        self.assertIn('the answer', it['result'])

    def test_never_pushes_master(self):
        cid = self.card()
        tried = {}

        def act(wt, c, r):
            commit_file(wt, 'src/y.py', 'y = 1\n', f'{c}: y')
            p = subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/master'], cwd=wt, capture_output=True,
                               text=True)
            tried['rc'], tried['err'] = p.returncode, p.stderr
        self.work(cid, act)
        self.assertNotEqual(tried['rc'], 0)
        self.assertIn('refusing to push refs/heads/master', tried['err'])     # the clone's pre-push hook
        self.assertEqual(git(self.origin, 'rev-parse', 'master'), self.master0)
        self.assertEqual(self.items()[cid]['state'], 'done')                  # its own ab/<id> push went through

    def test_held_call_answers_when_a_card_comes(self):
        """R10318 (R10241-1): the host holds the cards call and answers when the poke token says a card came."""
        import threading
        got = {}

        def go():
            got['res'] = remote.call(dict(self.hcfg, timeout=60), '/api/member/cards', {'hold_s': 20})
        th = threading.Thread(target=go)
        th.start()
        time.sleep(1.0)                      # the call is held: nothing ready yet
        self.assertTrue(th.is_alive())
        cid = self.card()
        th.join()
        self.assertEqual([r['id'] for r in got['res']['ready']], [cid])
        self.assertEqual(got['res']['hold_s'], 20)

    def test_held_call_ends_after_hold_s_and_cooperate_off_is_held_too(self):
        """R14214: a ready card does not end the hold while cooperate is off (it could not be claimed)."""
        t0 = time.monotonic()
        self.assertEqual(remote.call(self.hcfg, '/api/member/cards', {'hold_s': 1})['ready'], [])
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)
        self.card()
        members.disable(self.fdir)
        t0 = time.monotonic()
        res = remote.call(self.hcfg, '/api/member/cards', {'hold_s': 1})
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)
        self.assertFalse(res['host']['cooperate'])

    def test_hold_s_must_be_a_number(self):
        with self.assertRaisesRegex(RemoteError, '400'):
            remote.call(self.hcfg, '/api/member/cards', {'hold_s': 'x'})

    def test_an_old_config_gets_its_own_token_by_itself(self):
        """R16747: a runner.json from before machine tokens (the device's token typed in, or only the joined family
        folder): the first start swaps it, keeps the rest of the file, and the next start asks for nothing. A
        revoked one is not replaced by itself."""
        device = self.device
        joined = os.path.join(self.tmp.name, 'joined')
        members.join(joined, self.c.base, device)
        members._save_joining(joined, {'state': 'joined', 'family': 'fam', 'name': 'alice', 'url': self.c.base})
        for k, old in enumerate(({'url': self.c.base, 'family': 'fam', 'token': device}, {'family_dir': joined})):
            path = os.path.join(self.tmp.name, f'runner{k}.json')
            old = dict(old, home=os.path.join(self.tmp.name, f'h{k}'), name='pc', usd_per_day=5)
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump(old, fh)

            def start():
                out = []
                h = memberhome.Home(memberhome.load_config(path, {'repo': self.origin, 'knowledge_repo': self.origin}),
                                    out=out.append)
                h.prepare()
                return h, out
            n = len(members.listing(self.fdir))
            h, out = start()
            with open(path, encoding='utf-8') as fh:
                new = json.load(fh)
            self.assertEqual({k: v for k, v in new.items() if k != 'token'},
                             {k: v for k, v in old.items() if k != 'token'})
            who = members.identify(self.fdir, new['token'])
            self.assertEqual((who['person'], who['role'], who['device']), ('alice', 'executor', 'pc'))
            self.assertEqual((h.settings()['token'], h.settings()['machine'], h.member), (new['token'], who['id'], 'alice'))
            self.assertIn(new['token'], json.dumps(h.repo.env))
            self.assertNotIn(new['token'], '\n'.join(out))
            start()
            self.assertEqual(len(members.listing(self.fdir)), n + 1)
            self.assertTrue(members.identify(self.fdir, device))
            members.revoke(self.fdir, id=who['id'])
            with self.assertRaisesRegex(memberhome.MemberError, 'revoked this executor'):
                start()
            self.assertEqual(len(members.listing(self.fdir)), n + 1)

    def test_an_older_host_keeps_the_devices_token(self):
        path = os.path.join(self.tmp.name, 'runner.json')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump({'url': self.c.base, 'family': 'fam', 'token': 'abm_x', 'home': self.home}, fh)
        h = memberhome.Home(memberhome.load_config(path), out=lambda s: None, call=lambda p, b: {
            '/api/member/version': {'api': 3}, '/api/member/cards': {'member': 'alice'}}[p])
        h.own_token()
        self.assertEqual((h.ask_member(), h.settings()['token'], h.machine), ('alice', 'abm_x', None))

    def test_a_config_for_another_machine(self):
        """R16747: `runner machine <name>` with the joined family folder's token: what it prints works as it is."""
        import contextlib
        import io
        joined = os.path.join(self.tmp.name, 'joined')
        members.join(joined, self.c.base, self.device)
        none = ['--config', os.path.join(self.tmp.name, 'none.json'), 'machine', 'server']
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(runner.main(none), 2)
            self.assertEqual(runner.main([*none, '--family-dir', joined]), 2)
        self.assertIn('has not joined a shared board', err.getvalue())
        members._save_joining(joined, {'state': 'joined', 'family': 'fam', 'name': 'alice', 'url': self.c.base})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.main([*none, '--family-dir', joined]), 0)
        path = os.path.join(self.tmp.name, 'server.json')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(out.getvalue())
        cfg = memberhome.load_config(path)
        got = remote.call(cfg, '/api/member/cards')
        self.assertEqual((got['member'], got['machine']), ('alice', members.identify(self.fdir, cfg['token'])['id']))
        self.assertEqual(cfg['name'], 'server')

    def test_card_pick_is_not_sent(self):
        """R12888-1 (R12926): the owner's model / effort on a card stay on the owner's machine."""
        parent = self.board.post('request', 'scripts', 'user', 'the task', 'x', model='claude-opus-5-5',
                                 effort='high')['id']
        cid = self.board.post('request', 'scripts', 'scripts', 'a part', 'do it', parent=parent)['id']
        self.assertEqual(self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[0], 200)
        row = memberwork.cards(self.fdir, 'alice')['ready'][0]
        self.assertEqual((row['id'], 'model' in row, 'effort' in row), (cid, False, False))

    def test_console_shows_this_machines_executor(self):
        """R10582: the member's console reads the executor's status.json via GET /api/runner (owner only)."""
        cfgfile = os.path.join(self.tmp.name, 'runner.json')
        mock.patch.object(memberhome, 'CONFIG', cfgfile).start()
        # no config: the default home, kept off this machine's real home (its live status.json)
        mock.patch.dict(memberhome.DEFAULTS, home=os.path.join(self.tmp.name, 'no-runner-home')).start()
        self.addCleanup(mock.patch.stopall)
        code, none, _ = self.c.get('/api/runner')
        self.assertEqual(code, 200, none)
        self.assertEqual((none['configured'], none['status'], none['running']), (False, None, False))
        with open(cfgfile, 'w', encoding='utf-8') as fh:
            json.dump({'home': self.home}, fh)
        h = memberhome.Home(memberhome.load_config(cfgfile, dict(self.hcfg)), out=lambda s: None)
        os.makedirs(h.fdir)
        h.after_tick(RemoteError('cannot reach the host'), every_s=30)
        code, res, _ = self.c.get('/api/runner')
        self.assertEqual(code, 200, res)
        self.assertTrue(res['running'])
        self.assertFalse(res['status']['contact']['ok'])
        h.after_tick(None, every_s=30)
        self.assertTrue(self.c.get('/api/runner')[1]['status']['contact']['ok'])
        self.assertFalse(memberhome.console_status(clock=lambda: time.time() + 3600)['running'])
        h.stopped = True
        h.save_status()
        self.assertFalse(memberhome.console_status()['running'])
        self.assertEqual(self.c.get('/api/runner', headers={'X-Forwarded-For': '203.0.113.9'})[0], 401)

    def test_console_shows_the_executors_instances_and_their_turns(self):
        """R14736 (R14532-2): the member's own console lists the instances of its executor's family folder
        (home/<family>/_runtime) as the owner's sessions, with their turns and the steps of the one in flight;
        a member token over the host's address gets none of it."""
        from brickyard.runtime import FakeRuntime
        from brickyard.ui.server import App
        cfgfile = os.path.join(self.tmp.name, 'runner.json')
        mock.patch.object(memberhome, 'CONFIG', cfgfile).start()
        mock.patch.dict(memberhome.DEFAULTS, home=os.path.join(self.tmp.name, 'no-runner-home')).start()
        self.addCleanup(mock.patch.stopall)
        code, none, _ = self.c.get('/api/runner/sessions')
        self.assertEqual((code, none['family_dir'], none['sessions']), (200, None, None))
        self.assertEqual(self.c.get('/api/runner/attach?instance=x')[0], 404)
        with open(cfgfile, 'w', encoding='utf-8') as fh:
            json.dump({'home': self.home}, fh)
        h = memberhome.Home(memberhome.load_config(cfgfile, dict(self.hcfg)), out=lambda s: None)
        os.makedirs(h.fdir)
        rt = FakeRuntime()   # the runtime the executor's policy names (Families.factory loads it from the policy)
        self.srv.families.factory = lambda d: App(d, rt)
        inst = 'alice-pc-scripts-1'
        handle = rt.start(inst, 'scripts', 'work R1 for the host', h.fdir, {})
        rt.history[inst][-1]['steps'] = [{'kind': 'text', 'text': 'reading the card'}]
        reg = Registry(h.fdir)
        reg.instances[inst] = {'id': inst, 'workload': 'scripts', 'state': 'active', 'handle': handle,
                               'started_t': time.time(), 'turn': {'n': 1, 'running': True, 'started_t': time.time()},
                               'kcard': 'R1'}
        reg.save()
        h.after_tick(None, every_s=30)
        code, res, _ = self.c.get('/api/runner/sessions')
        self.assertEqual(code, 200, res)
        self.assertEqual(os.path.normcase(res['family_dir']), os.path.normcase(h.fdir))
        rows = [i for w in res['sessions']['workloads'] for i in w['instances']]
        self.assertEqual([(i['id'], i['source'], i['attachable']) for i in rows], [(inst, 'daemon', True)])
        self.assertEqual([i['id'] for i in res['attach']['instances']], [inst])
        code, v, _ = self.c.get(f'/api/runner/attach?instance={inst}')
        self.assertEqual(code, 200, v)
        self.assertEqual([(t['n'], t['sent'], t['running']) for t in v['turns']], [(1, 'work R1 for the host', True)])
        self.assertFalse(v['can_send'])   # read only: the executor sends its turns
        code, st, _ = self.c.get(f'/api/runner/steps?instance={inst}&n=1')
        self.assertEqual((code, st['steps']), (200, [{'kind': 'text', 'text': 'reading the card'}]))
        rt.finish(inst, result='handed in R1')
        self.assertEqual(self.c.get(f'/api/runner/attach?instance={inst}')[1]['turns'][0]['reply'], 'handed in R1')
        # the host's console: a member token over the shared address is refused, the owner's own sessions stay apart
        far = {'X-Forwarded-For': '203.0.113.9', 'Authorization': f'Bearer {self.tok}'}
        for path in ('/api/runner/sessions', f'/api/runner/attach?instance={inst}',
                     f'/api/runner/steps?instance={inst}&n=1'):
            self.assertEqual(self.c.get(path + ('&' if '?' in path else '?') + 'family=fam', headers=far)[0], 403, path)
        self.assertEqual(self.c.get('/api/sessions?family=fam', headers=far)[0], 403)


class SelfUpdateTest(unittest.TestCase):
    """R14574 (R10306-1 / R10306-3 / R14214): the executor runs the clone's brickyard and restarts on new code the
    host names when no instance runs."""

    @classmethod
    def setUpClass(cls):       # one origin for the class: git is slow on Windows
        import tempfile
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.tmp.name
        cls.origin = os.path.join(root, 'github.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', cls.origin)
        cls.seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', cls.origin, cls.seed)
        git(cls.seed, 'checkout', '-q', '-b', 'master')
        os.makedirs(os.path.join(cls.seed, 'src', 'brickyard'))
        for rel, text in (('src/brickyard/memberhome.py', '# v1\n'),
                          ('pyproject.toml', '[project]\nname = "brickyard"\ndependencies = []\n')):
            with open(os.path.join(cls.seed, rel), 'w', encoding='utf-8') as fh:
                fh.write(text)
        git(cls.seed, 'add', '-A')
        git(cls.seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'v1')
        git(cls.seed, 'push', '-q', 'origin', 'master')
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        type(self).n += 1
        self.home = os.path.join(self.tmp.name, f'home{self.n}')
        self.cfg = memberhome.load_config(os.path.join(self.tmp.name, 'none.json'), {
            'url': 'http://127.0.0.1:9', 'family': 'fam', 'token': 'abm_x', 'repo': self.origin,
            'knowledge_repo': self.origin, 'home': self.home, 'poll_s': 0})     # poll_s: retired (R18251), still loads
        self.src = os.path.join(self.home, 'repo', 'src')
        self.out = []
        self.refuse = None        # a RemoteError the fake host raises
        self.calls = []
        mock.patch.object(memberhome, 'PKG_ROOT', self.src).start()
        self.addCleanup(mock.patch.stopall)

    def call(self, path, body):
        self.calls.append(path)
        if self.refuse:
            raise self.refuse
        return {'ready': [], 'held': [], 'member': 'alice', 'host': {}}

    def home_(self, self_update=True):
        h = memberhome.Home(self.cfg, call=self.call, out=self.out.append)
        h.prepare(self_update=self_update)
        return h

    def push_new_master(self):
        n = int(git(self.seed, 'rev-list', '--count', 'HEAD')) + 1
        commit_file(self.seed, 'src/brickyard/memberhome.py', f'# v{n}\n', f'v{n}')
        git(self.seed, 'push', '-q', 'origin', 'master')
        return git(self.seed, 'rev-parse', 'HEAD')

    def test_self_update_only_when_running_from_the_clone(self):
        h = self.home_()
        self.assertEqual(h.repo.code_root(), self.src)
        self.assertEqual(h.started_head, h.repo.head())
        memberhome.PKG_ROOT = os.path.join(self.tmp.name, 'elsewhere')
        self.assertFalse(memberhome.Home(self.cfg, call=self.call).enable_self_update())
        self.assertIsNone(memberhome.Home(self.cfg, call=self.call).started_head)

    def test_host_code_pulls_and_restarts_only_when_idle(self):
        h = self.home_()
        asked = len(self.calls)
        self.assertFalse(h.should_restart(None, h.started_head))     # what it runs on: nothing
        code = self.push_new_master()
        self.assertFalse(h.should_restart())                  # the host has not answered yet: nothing
        with mock.patch.object(memberhome.Home, 'idle', return_value=False):
            self.assertFalse(h.should_restart(None, code))    # an instance runs: no pull, no restart
        self.assertNotEqual(h.repo.head(), code)
        self.assertTrue(h.should_restart(None, code))         # idle: pulled, restarts
        self.assertEqual(h.repo.head(), code)
        self.assertTrue(h.restarting)
        self.assertEqual(len(self.calls), asked)              # R18251: it asks the host nothing of its own

    def test_a_host_naming_no_code_is_pulled_every_update_s(self):
        h = self.home_()
        pulls = []
        h.repo.pull = lambda: pulls.append(1)
        h.should_restart()
        self.assertEqual(len(pulls), 0)
        h.should_restart(None, '')
        h.should_restart(None, '')
        self.assertEqual(len(pulls), 1)

    def test_host_code_from_the_real_cards_route_restarts_and_the_new_head_is_code_head(self):
        """R15249 (R14600's member restart:daemon): the host's real held /api/member/items (boardsvc.answer ->
        held_items, R18251) names its code repo's base as host.code the moment it is not the one sent; the executor pulls it when idle, exits RESTART, and the process
        the launcher starts reads the new HEAD as its code_head (cmd_executor: loaded.current_head of the clone)."""
        import threading
        from brickyard import boardsvc
        from brickyard.daemon import loaded
        from polfile import write_policy
        host = os.path.join(self.tmp.name, f'host{self.n}', 'fam')
        os.makedirs(host)
        write_policy(host, {'worktrees': {'fam': {'repo': self.origin, 'base': 'master'}}})
        members.add(host, 'alice')
        members.enable(host)
        lock = threading.Lock()

        def real(path, body):
            return boardsvc.answer(path, host, 'alice', dict(body, api=memberwork.API_VERSION), lock, family='fam')
        h = memberhome.Home(self.cfg, call=real, out=self.out.append)
        h.prepare(self_update=True)
        ask = {'since': 0, 'code': h.checked_code}
        self.assertEqual(real('/api/member/items', ask)['host']['code'], h.started_head)
        self.assertFalse(h.should_restart(None, h.started_head))     # host on the code it runs: nothing
        pushed = []
        timer = threading.Timer(1.5, lambda: pushed.append(self.push_new_master()))
        timer.start()
        t0 = time.monotonic()
        got = real('/api/member/items', dict(ask, hold_s=25))
        timer.join()
        new = pushed[0]
        self.assertEqual((got['host']['code'], got['items'], got['hold_s']), (new, [], 25))
        self.assertTrue(1.0 < time.monotonic() - t0 < 20.0)   # held, then answered for the new code alone
        with mock.patch.object(memberhome.Home, 'idle', return_value=False):
            self.assertFalse(h.should_restart(None, new))     # a live instance: no pull, no restart
        self.assertTrue(h.should_restart(None, new))          # idle: pulled, restarts
        self.assertEqual(loaded.current_head(self.src), new)  # what the restarted executor sends resolve_restart

    def push_files(self, files, msg):
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(self.seed, rel)), exist_ok=True)
            commit_file(self.seed, rel, text, msg)
        git(self.seed, 'push', '-q', 'origin', 'master')
        return git(self.seed, 'rev-parse', 'HEAD')

    def test_new_prompts_are_taken_with_a_card_in_hand_and_words_alone_restart_nothing(self):
        """R18242 (R18213-1, R18232-1): the host names new code while an instance runs: its prompt pack is in place at
        once, the program files stay until idle; a commit of words alone never restarts."""
        from brickyard import promptpack
        words, rule = 'prompts/brickyard/x.prompts.md', 'prompts/brickyard/actionrules/jit/go/RULE.md'

        def text(body):
            return f'@@ no\nclass: interface\nwatch: [#f]\n\n{body}\n'
        good = ('---\norder: 1\nbrief: go\nstale_if: never\nwatch: none (x)\nclass: interface\nwhen: now\nhead: Go.\n'
                'trigger: PreToolUse Bash command go\n---\ngo\n')
        self.push_files({rule: good, words: text('one')}, 'R1: words')
        h = self.home_()
        start, clone = h.started_head, h.repo.path

        def said():
            return promptpack.read(clone).sections('brickyard/x.prompts.md')['no'].body
        busy = mock.patch.object(memberhome.Home, 'idle', return_value=False)
        code = self.push_files({words: text('two')}, 'R2: words')
        with busy:
            self.assertFalse(h.should_restart(None, code))
            self.assertEqual((said(), h.repo.head()), ('two', start))     # new words, the program untouched
            with mock.patch.object(h.repo, 'fetch', side_effect=AssertionError('looked at twice')):
                self.assertFalse(h.should_restart(None, code))
        self.assertFalse(h.should_restart(None, code))                    # idle: the clone moves, nothing restarts
        self.assertEqual((h.repo.head(), h.started_head, h.restarting), (code, code, False))
        code = self.push_files({words: text('three'), 'src/brickyard/memberhome.py': '# with words\n'}, 'R3: both')
        with busy:
            self.assertFalse(h.should_restart(None, code))
        self.assertEqual(said(), 'three')
        self.assertTrue(h.should_restart(None, code))                     # a program change: restarts when idle
        h.started_head, h.restarting = code, False
        bad = self.push_files({rule: 'no front matter\n', 'src/brickyard/memberhome.py': '# bad words\n'}, 'R4: bad')
        self.assertFalse(h.should_restart(None, bad))                     # refused: neither words nor program move
        self.assertEqual((said(), h.repo.head()), ('three', code))
        self.assertIn('cannot be used', h.problems['prompts'])
        fixed = self.push_files({rule: good}, 'R5: put right')
        self.assertTrue(h.should_restart(None, fixed))
        self.assertNotIn('prompts', h.problems)

    def test_a_sha_the_clone_never_gets_is_pulled_once(self):
        h = self.home_()
        pulls = []
        real = h.repo.pull
        h.repo.pull = lambda: pulls.append(1) or real()
        code = 'f' * 40                                       # another branch's head
        self.assertFalse(h.should_restart(None, code))
        self.assertFalse(h.should_restart(None, code))
        self.assertEqual(len(pulls), 1)

    def test_api_refused_pulls_and_restarts(self):
        """R10306-3: the host's 409 for another api number -> pull the clone and restart, not only print it."""
        ours = memberwork.EXECUTOR_API
        h = self.home_(self_update=False)
        err = RemoteError(f'refused: 409 client api {ours}, this host speaks api {ours + 1}: update brickyard', 3)
        self.assertFalse(h.should_restart(err))               # not run from the clone: says so
        self.assertIn('update brickyard on this machine', h.problems['api'])
        h = self.home_()
        self.assertFalse(h.should_restart(err))               # same code in the clone: waits for newer
        self.assertIn('no newer code there yet', h.problems['api'])
        self.push_new_master()
        self.assertTrue(h.should_restart(err))
        h.restarting = False
        older = RemoteError(f'409 client api {ours}, this host speaks api {ours - 1}', 3)
        self.assertFalse(h.api_refused(older))
        self.assertIn('older than this one', h.problems['api'])

    def test_api_refused_at_start_restarts(self):
        h = memberhome.Home(self.cfg, call=self.call, out=self.out.append)
        h.prepare(self_update=True)                           # the clone exists now
        self.push_new_master()
        self.refuse = RemoteError(f'409 this host speaks api {memberwork.EXECUTOR_API + 1}', 3)
        h = memberhome.Home(self.cfg, call=self.call, out=self.out.append)
        with self.assertRaises(memberhome.Restart):
            h.prepare(self_update=True)

    def test_policy_overrides_name_the_card_worktrees(self):
        h = self.home_()
        _, _, over = h.prepare()
        self.assertEqual(over['worktrees'], {'*': {'repo': os.path.join(self.home, 'repo'),
                                                   'dir': os.path.join(self.home, 'wt'), 'base': 'master'}})

    def test_supervise_starts_the_executor_on_the_clone_and_again_on_restart(self):
        calls = []

        def call(cmd, env, cwd):
            calls.append((cmd, env['PYTHONPATH'].split(os.pathsep)[0], env[launcher.ENV], cwd))
            return launcher.RESTART if len(calls) == 1 else 3
        argv = memberhome.executor_argv('cfg.json')
        self.assertEqual(memberhome.supervise(self.cfg, argv, call=call, out=self.out.append), 3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][-5:], ['-m', 'brickyard.daemon', 'executor', '--member', 'cfg.json'])
        self.assertEqual({c[1] for c in calls}, {self.src})
        self.assertEqual(calls[0][2:], (str(os.getpid()), self.home))     # R10306-4: the launcher's pid

    def test_deps_installed_only_when_they_change(self):
        h = self.home_()
        clone, got = h.repo.path, []

        def install(deps):
            got.append(deps)
            return 0
        self.assertFalse(memberhome.sync_deps(clone, self.home, install, self.out.append))   # prepare recorded
        with open(os.path.join(clone, 'pyproject.toml'), 'w', encoding='utf-8') as fh:
            fh.write('[project]\nname = "brickyard"\ndependencies = ["requests>=2"]\n')
        self.assertTrue(memberhome.sync_deps(clone, self.home, install, self.out.append))
        self.assertFalse(memberhome.sync_deps(clone, self.home, install, self.out.append))
        self.assertEqual(got, [['requests>=2']])
        self.assertIsNone(memberhome.sync_deps(clone, os.path.join(self.home, 'x'), lambda d: 1, self.out.append))
        git(clone, 'checkout', '--', 'pyproject.toml')


class RunnerShellTest(unittest.TestCase):
    """R14574: `python -m brickyard.runner run` starts the executor's launcher on the same runner.json."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'runner.json')
        with open(self.path, 'w', encoding='utf-8') as fh:
            json.dump({'url': 'http://h', 'family': 'fam', 'token': 'abm_x', 'home': self.tmp.name,
                       'heartbeat_s': 60, 'agent': ['x']}, fh)     # the runner's own keys still load

    def test_run_starts_the_executor_launcher(self):
        with mock.patch.object(runner, 'supervise', return_value=0) as sup:
            self.assertEqual(runner.main(['--config', self.path, 'run']), 0)
        cfg, argv = sup.call_args[0]
        self.assertEqual((cfg['home'], cfg['token']), (self.tmp.name, 'abm_x'))
        self.assertEqual(argv, ['executor', '--member', self.path])

    def test_status_reads_the_executors_status(self):
        self.assertEqual(runner.main(['--config', self.path, 'status']), 1)     # no status.json yet


class MergeStateTest(ServerBase):
    runtime = False

    def test_states(self):
        from brickyard.lock import FileLock
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time()     # R16142: a recent tick without run.lock held is not running
        reg.save()
        self.assertEqual(memberwork.merge_state(self.fdir, {})['state'], 'stopped')
        reg.data['last_tick'] = time.time() - 3600   # and one long step (no tick for an hour) holding it is
        reg.save()
        with FileLock(os.path.join(self.fdir, '_runtime', 'run.lock'), timeout=1):
            self.assertEqual(memberwork.merge_state(self.fdir, {})['state'], 'running')
            cid = self.board.post('request', 'scripts', 'daemon', 'master is broken')['id']
            reg.data['base_broken'] = {'repo|master': {'item': cid}}
            reg.save()
            st = memberwork.merge_state(self.fdir, self.board.fold())
            self.assertEqual(st['state'], 'blocked')
            self.assertIn(cid, st['why'])


class CloneBaseTest(unittest.TestCase):
    """R11349: no `base` -> the remote's default branch; an old base=master on a main-only repository is a clear
    error; a config naming another repository moves the clone over (URL and checkout)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.old = self.origin('dev.git', 'master')
        self.new = self.origin('public.git', 'main')
        self.home = os.path.join(self.root, 'runner')

    def tearDown(self):
        self.tmp.cleanup()

    def origin(self, name, branch):
        path = os.path.join(self.root, name)
        git(self.root, 'init', '-q', '--bare', '-b', branch, path)
        seed = os.path.join(self.root, 'seed-' + branch)
        git(self.root, 'clone', '-q', path, seed)
        git(seed, 'checkout', '-q', '-b', branch)
        commit_file(seed, 'a.txt', branch + '\n', branch)
        git(seed, 'push', '-q', 'origin', branch)
        return path

    def test_default_is_the_remote_default_branch(self):
        self.assertIsNone(memberhome.DEFAULTS['base'])
        repo = memberhome.Repo(self.new, self.home)
        repo.pull()
        self.assertEqual(repo.base, 'main')
        self.assertEqual(git(repo.path, 'rev-parse', '--abbrev-ref', 'HEAD'), 'main')
        wt = repo.worktree('R1')
        self.assertEqual(git(wt, 'rev-parse', 'HEAD'), git(self.new, 'rev-parse', 'main'))

    def test_old_base_master_is_a_clear_error(self):
        with self.assertRaises(memberhome.MemberError) as e:
            memberhome.Repo(self.new, self.home, 'master').pull()
        self.assertIn('base=master', str(e.exception))
        self.assertIn('default branch is main', str(e.exception))
        self.assertIn('"base" line', str(e.exception))

    def test_a_new_repository_url_moves_the_clone(self):
        memberhome.Repo(self.old, self.home).pull()
        repo = memberhome.Repo(self.new, self.home)
        repo.pull()
        self.assertEqual(git(repo.path, 'remote', 'get-url', 'origin'), self.new)
        self.assertEqual((repo.base, git(repo.path, 'rev-parse', '--abbrev-ref', 'HEAD')), ('main', 'main'))
        self.assertEqual(git(repo.path, 'rev-parse', 'HEAD'), git(self.new, 'rev-parse', 'main'))


if __name__ == '__main__':
    unittest.main()
