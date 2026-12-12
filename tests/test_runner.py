"""R9179 (R9045-3): a member's runner on another machine (another folder here): claims its cards on the host
console, works them with a (fake) agent in its own clone, pushes only ab/<id>, hands in."""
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

from brickyard import members, memberwork, remote, runner  # noqa: E402
from brickyard.daemon.registry import Registry  # noqa: E402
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


class FakeAgent:
    """Stands in for `claude -p`: does what `act` says in the worktree, then hands the card in as the agent's
    `ab done` does with AB_REMOTE set (remote.done on the card's AB_REMOTE file); hand_in=False: it does not."""

    def __init__(self, act=None, cost=0.0, hand_in=True):
        self.act, self.cost, self.hand_in, self.briefs, self.remotes = act, cost, hand_in, [], []

    def __call__(self, cmd, prompt, cwd, env, timeout):
        self.briefs.append(prompt)
        cid = env['BRICKYARD_CARD']
        with open(env[remote.ENV], encoding='utf-8') as fh:
            rcfg = json.load(fh)
        self.remotes.append((env[remote.ENV], rcfg, env))
        if self.act:
            self.act(cwd, cid)
        if self.hand_in:
            path = os.path.join(os.path.dirname(env[remote.ENV]), f'{cid}-fields.json')
            result(path, f'{cid} done')
            remote.done(rcfg, cid, path)
        return 0, self.cost, ''


class RunnerTest(ServerBase):
    runtime = False

    def setUp(self):
        super().setUp()
        self.tok = members.add(self.fdir, 'alice')
        members.enable(self.fdir)
        from brickyard.daemon.policy import read_policy_raw
        from polfile import write_policy
        # R9181: a hand-in with a branch needs the workload's code repo on the host (memberwork.merge_record)
        write_policy(self.fdir, dict(read_policy_raw(self.fdir),
                                     worktrees={'scripts': {'repo': os.path.join(self.tmp.name, 'host-repo')}}))
        Registry(self.fdir).data  # noqa: B018
        self.tick_daemon()
        root = self.tmp.name
        self.origin = os.path.join(root, 'github.git')         # the "GitHub" repository
        git(root, 'init', '-q', '--bare', '-b', 'master', self.origin)
        seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', self.origin, seed)
        git(seed, 'checkout', '-q', '-b', 'master')
        commit_file(seed, '.brickyard/knowledge/k.md', 'knowledge\n', 'init')
        git(seed, 'push', '-q', 'origin', 'master')
        self.master0 = git(self.origin, 'rev-parse', 'master')
        # R11202: the family's knowledge repository, a second "GitHub" repository
        self.korigin = os.path.join(root, 'knowledge.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', self.korigin)
        self.kseed = os.path.join(root, 'kseed')
        git(root, 'clone', '-q', self.korigin, self.kseed)
        git(self.kseed, 'checkout', '-q', '-b', 'master')
        commit_file(self.kseed, 'knowledge/k1.md', 'one\n', 'k1')
        git(self.kseed, 'push', '-q', 'origin', 'master')
        self.home = os.path.join(root, 'member-machine', 'runner')   # the member's machine: another folder
        self.cfg = runner.load_config(os.path.join(root, 'none.json'), {
            'url': self.c.base, 'family': 'fam', 'token': self.tok, 'repo': self.origin, 'home': self.home,
            'knowledge_repo': self.korigin,
            'name': 'alice-pc', 'poll_s': 1, 'heartbeat_s': 1, 'agent': ['fake-agent']})
        self.out = []

    def tick_daemon(self, t=None):
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time() if t is None else t
        reg.save()

    def runner(self, agent, host=None):
        return runner.Runner(self.cfg, host=host, agent=agent, out=self.out.append)

    def card(self, title='a task for alice'):
        cid = self.board.post('request', 'scripts', 'user', title, 'do the thing')['id']
        code, res = self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[:2]
        self.assertEqual(code, 200, res)
        return cid

    def run_once(self, r):
        started = r.tick()
        r.wait_all()
        return started

    def test_code_card_pushes_its_branch_and_hands_in(self):
        cid = self.card()
        agent = FakeAgent(lambda wt, c: commit_file(wt, 'src/x.py', 'x = 1\n', f'{c}: x'))
        r = self.runner(agent)
        self.assertEqual(self.run_once(r), [cid])
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done', self.out)
        self.assertEqual(it['fields']['conclusion'], f'{cid} done')
        sha = git(self.origin, 'rev-parse', f'refs/heads/ab/{cid}')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertEqual(git(self.origin, 'rev-parse', 'master'), self.master0)     # master untouched
        self.assertFalse(os.path.exists(os.path.join(self.home, 'wt', cid)))         # worktree removed
        self.assertEqual(it['instance'], f'm.alice.alice-pc-{cid}')
        # R10241-4: every segment reaches the host, in order
        self.assertEqual(list(it['timing']), list(memberwork.TIMING))
        self.assertTrue(all(isinstance(v, float) and v >= 0 for v in it['timing'].values()), it['timing'])
        # R9707: the agent got an AB_REMOTE file naming the host, its claim, the clone and its worktree
        path, rcfg, env = agent.remotes[0]
        rcfg = dict(rcfg)
        self.assertIsInstance(rcfg.pop('pull_s'), float)       # R10241-4: the runner's part of the timing
        self.assertLessEqual(rcfg.pop('agent_t'), time.time())
        self.assertEqual(rcfg, {'url': self.c.base, 'family': 'fam', 'token': self.tok, 'instance': f'alice-pc-{cid}',
                                'clone': os.path.join(self.home, 'repo'), 'base': 'origin/master',
                                'knowledge': os.path.join(self.home, 'kwt', cid), 'knowledge_base': 'origin/master',
                                'worktree': os.path.join(self.home, 'wt', cid)})
        self.assertNotIn(self.tok, json.dumps(env))                                  # the token is in the file only
        self.assertFalse(os.path.exists(path))                                       # and the file is gone
        self.assertNotIn('BRICKYARD_RESULT', env)
        # the brief is the daemon's start brief, the card read from the host
        brief = agent.briefs[0]
        self.assertIn('do the thing', brief)
        self.assertIn(f'id: {cid}', brief)
        self.assertIn(f'ab done {cid} --fields-file', brief)
        self.assertIn(os.path.join(self.home, 'wt', cid), brief)
        self.assertIn('Handing in the result', brief)

    def test_both_clones_come_from_the_hosts_git_service_by_default(self):
        """R11547-1: the runner clones both from the host console (gitserve), and the card branch lands in the
        member's namespace there, not among the host's branches. R12045: a config file still naming the old
        GitHub URLs (repo / knowledge_repo) is refused, saying to delete them."""
        old = os.path.join(self.tmp.name, 'old.json')
        with open(old, 'w', encoding='utf-8') as fh:
            json.dump({'url': self.c.base, 'family': 'fam', 'token': self.tok, 'repo': 'https://github.com/o/r',
                       'knowledge_repo': 'https://github.com/o/k'}, fh)
        with self.assertRaisesRegex(runner.RunnerError, 'delete repo and knowledge_repo'):
            runner.load_config(old)
        host = os.path.join(self.tmp.name, 'host-repo')
        git(self.tmp.name, 'init', '-q', '-b', 'master', host)
        master = commit_file(host, 'a.txt', 'a\n', 'init') or git(host, 'rev-parse', 'HEAD')
        krepo = os.path.join(self.fdir, '.brickyard')
        git(self.tmp.name, 'init', '-q', '-b', 'master', krepo)
        commit_file(krepo, 'knowledge/k.md', 'k\n', 'k')
        cfg = runner.load_config(os.path.join(self.tmp.name, 'none.json'), {
            'url': self.c.base, 'family': 'fam', 'token': self.tok, 'home': self.home,
            'name': 'alice-pc', 'poll_s': 1, 'heartbeat_s': 1, 'agent': ['fake-agent']})
        self.assertEqual((cfg['repo'], cfg['knowledge_repo']),
                         (f'{self.c.base}/git/fam/code', f'{self.c.base}/git/fam/knowledge'))
        cid = self.card()
        r = runner.Runner(cfg, agent=FakeAgent(lambda wt, c: commit_file(wt, 'x.py', 'x = 1\n', f'{c}: x')),
                          out=self.out.append)
        self.run_once(r)
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done', self.out)
        self.assertNotIn('knowledge', r.problems)
        self.assertTrue(os.path.isfile(os.path.join(self.home, 'knowledge-repo', 'knowledge', 'k.md')))
        sha = git(host, 'rev-parse', f'refs/namespaces/m-alice/refs/heads/ab/{cid}')
        self.assertEqual(it['delivery'], {'member': 'alice', 'branch': f'ab/{cid}', 'commit': sha})
        self.assertEqual(git(host, 'branch', '--list', 'ab/*'), '')
        self.assertEqual(git(host, 'rev-parse', 'master'), master)
        self.assertNotIn(self.tok, git(os.path.join(self.home, 'repo'), 'config', '--list'))   # header, not config
        # R14214: the cards reply names the sha members clone, so the runner learns of new code without pulling
        self.assertEqual(r.host.call('/api/member/cards')['host']['code'], master)
        self.assertTrue(r.host_announces)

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
        cfg =runner.load_config(os.path.join(self.tmp.name, 'none.json'), dict(self.cfg, knowledge_repo=None))
        cid = self.card()

        def act(wt, c):
            kwt = agent.remotes[-1][1]['knowledge']
            commit_file(kwt, 'knowledge/new.md', 'learned\n', f'{c}: knowledge')
            with open(os.path.join(kwt, 'knowledge', 'left.md'), 'w', encoding='utf-8') as fh:
                fh.write('left\n')                      # not committed: ab done commits it
            git(kwt, 'config', 'user.email', 't@t')
            git(kwt, 'config', 'user.name', 't')
        agent = FakeAgent(act)
        r = runner.Runner(cfg, agent=agent, out=self.out.append)
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        kclone = os.path.join(self.home, 'knowledge-repo')
        self.assertEqual(git(kclone, 'rev-parse', 'HEAD'), kmaster)         # the clone's checkout untouched
        self.assertFalse(os.path.exists(os.path.join(self.home, 'kwt', cid)))
        pushed = git(krepo, 'rev-parse', f'refs/namespaces/m-alice/refs/heads/ab/{cid}')
        self.assertEqual(git(krepo, 'rev-parse', f'card/{cid}'), pushed)
        self.assertEqual(git(krepo, 'rev-parse', 'master'), kmaster)        # not merged by the member
        self.assertEqual(knowtrees.plan(self.fdir, self.items()), [(cid, knowtrees.LAND)])
        self.assertEqual(knowtrees.land(self.fdir, cid)['status'], 'landed')
        self.assertEqual(git(krepo, 'show', 'master:knowledge/new.md'), 'learned')
        self.assertEqual(git(krepo, 'show', 'master:knowledge/left.md'), 'left')
        self.assertEqual(knowtrees.branches(kn.knowledge_repo(self.fdir)), [])

    def test_knowledge_clone_is_pulled_at_each_card_and_read_by_ab(self):
        """R11202: the runner clones the knowledge repository, pulls it when a card starts, and the agent's
        knowledge home (remote_home) is the card's worktree of that clone (R12075)."""
        seen = []

        def act(wt, c):
            with mock.patch.dict(os.environ, {remote.ENV: agent.remotes[-1][0]}):
                remote._CFG_MEMO.clear()
                seen.append((remote.remote_home(), sorted(os.listdir(os.path.join(remote.remote_home(), 'knowledge')))))
        agent = FakeAgent(act)
        r = self.runner(agent)
        with mock.patch.dict(os.environ):              # it points this process's AB_REMOTE at the runner's file
            r.use_clone_knowledge()
        remote._CFG_MEMO.clear()
        self.assertNotIn('knowledge', r.problems)
        commit_file(self.kseed, 'knowledge/k2.md', 'two\n', 'k2')       # the owner's push after the first clone
        git(self.kseed, 'push', '-q', 'origin', 'master')
        cid = self.card()
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        kwt = os.path.join(self.home, 'kwt', cid).replace('\\', '/')
        self.assertEqual(seen, [(kwt, ['k1.md', 'k2.md'])])
        self.assertFalse(os.path.exists(kwt))           # handed in: the card's knowledge worktree is gone

    def test_knowledge_pull_failure_is_shown_and_the_card_goes_on(self):
        r = self.runner(FakeAgent())
        r.knowledge = runner.KnowledgeRepo(os.path.join(self.tmp.name, 'no-such.git'), self.home)
        cid = self.card()
        self.run_once(r)
        self.assertIn('could not update the knowledge clone', r.problems['knowledge'])
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        r.knowledge = None
        r.pull_knowledge()
        self.assertIn('no knowledge clone', r.problems['knowledge'])

    def test_identity_is_shown_not_changed(self):
        """R12041: no user.email or one that is not GitHub's noreply address -> a problem line (status and
        console); a noreply one clears it; the runner never writes git config."""
        r = self.runner(FakeAgent())
        cid = self.card()
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        clone = os.path.join(self.home, 'repo')
        git(clone, 'config', 'user.email', 'me@example.com')
        r.check_identity()
        self.assertIn('me@example.com', r.problems['identity'])
        self.assertIn('noreply', r.problems['identity'])
        with open(os.path.join(self.home, 'status.json'), encoding='utf-8') as fh:
            self.assertIn('identity', json.load(fh)['problems'])
        git(clone, 'config', 'user.email', '123+alice@users.noreply.github.com')
        r.check_identity()
        self.assertNotIn('identity', r.problems)
        with mock.patch.object(r.repo, 'email', return_value=''):
            r.check_identity()
        self.assertIn('no user.email', r.problems['identity'])
        self.assertEqual(git(clone, 'config', 'user.email'), '123+alice@users.noreply.github.com')   # untouched

    def test_question_card_hands_in_the_answer_alone(self):
        cid = self.card('a question')
        self.run_once(self.runner(FakeAgent()))
        it = self.items()[cid]
        self.assertEqual(it['state'], 'done', self.out)
        self.assertIsNone(it.get('delivery'))
        self.assertEqual(git(self.origin, 'branch', '--list', 'ab/*'), '')
        self.assertIn('the answer', it['result'])

    def test_question_that_wrote_knowledge_pushes_a_knowledge_branch(self):
        cid = self.card('a question that teaches something')
        self.run_once(self.runner(FakeAgent(
            lambda wt, c: commit_file(wt, '.brickyard/knowledge/new.md', 'learned\n', f'{c}: knowledge'))))
        it = self.items()[cid]
        self.assertEqual(it['delivery']['branch'], f'ab/{cid}')
        self.assertEqual(git(self.origin, 'show', f'ab/{cid}:.brickyard/knowledge/new.md'), 'learned')

    def test_never_pushes_master(self):
        cid = self.card()
        tried = {}

        def act(wt, c):
            commit_file(wt, 'src/y.py', 'y = 1\n', f'{c}: y')
            p = subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/master'], cwd=wt, capture_output=True,
                               text=True)
            tried['rc'], tried['err'] = p.returncode, p.stderr
        self.run_once(self.runner(FakeAgent(act)))
        self.assertNotEqual(tried['rc'], 0)
        self.assertIn('refusing to push refs/heads/master', tried['err'])     # the clone's pre-push hook
        self.assertEqual(git(self.origin, 'rev-parse', 'master'), self.master0)
        self.assertEqual(self.items()[cid]['state'], 'done')                  # its own ab/<id> push went through

    def test_host_down_is_shown_and_retried(self):
        cid = self.card()
        bad = runner.Host('http://127.0.0.1:9', 'fam', self.tok, timeout=2)   # nothing listens there
        r = self.runner(FakeAgent(), host=bad)
        self.assertEqual(r.tick(), [])
        self.assertIn('cannot reach the host board', r.problems['host'])
        with open(os.path.join(self.home, 'status.json'), encoding='utf-8') as fh:
            self.assertIn('cannot reach', json.load(fh)['problems']['host'])
        r.host = runner.Host(self.c.base, 'fam', self.tok)
        self.assertEqual(self.run_once(r), [cid])
        self.assertNotIn('host', r.problems)
        self.assertTrue(any('answers again' in s for s in self.out))

    def test_console_shows_this_machines_runner(self):
        """R10582: the member's console reads the runner's status.json via GET /api/runner (owner only):
        running or not, the cards in hand, how the last call to the host went."""
        cfgfile = os.path.join(self.tmp.name, 'runner.json')
        old = runner.CONFIG
        runner.CONFIG = cfgfile
        self.addCleanup(setattr, runner, 'CONFIG', old)
        # no config: the default home, kept off this machine's real runner home (its live status.json)
        mock.patch.dict(runner.DEFAULTS, home=os.path.join(self.tmp.name, 'no-runner-home')).start()
        self.addCleanup(mock.patch.stopall)
        code, none, _ = self.c.get('/api/runner')
        self.assertEqual(code, 200, none)
        self.assertEqual((none['configured'], none['status'], none['running']), (False, None, False))
        with open(cfgfile, 'w', encoding='utf-8') as fh:
            json.dump({'home': self.home}, fh)
        r = self.runner(FakeAgent(), host=runner.Host('http://127.0.0.1:9', 'fam', self.tok, timeout=2))
        r.tick()
        code, res, _ = self.c.get('/api/runner')
        self.assertEqual(code, 200, res)
        self.assertTrue(res['running'])
        self.assertFalse(res['status']['contact']['ok'])
        self.assertIn('cannot reach', res['status']['contact']['msg'])
        r.host = runner.Host(self.c.base, 'fam', self.tok)
        r.tick()
        self.assertTrue(self.c.get('/api/runner')[1]['status']['contact']['ok'])
        later = runner.console_status(clock=lambda: time.time() + 3600)    # no poll for an hour: not running
        self.assertFalse(later['running'])
        r.stopped = True
        r.save_status()
        self.assertFalse(runner.console_status()['running'])
        self.assertEqual(self.c.get('/api/runner', headers={'X-Forwarded-For': '203.0.113.9'})[0], 403)

    def test_cooperate_off_and_merge_queue_stopped_are_shown(self):
        cid = self.card()
        members.disable(self.fdir)
        self.tick_daemon(time.time() - 3600)
        r = self.runner(FakeAgent())
        self.assertEqual(r.tick(), [])
        self.assertIn('cooperate off', r.problems['cooperate'])
        self.assertIn('stopped', r.problems['merge'])
        self.assertIn('daemon is not running', r.problems['merge'])
        self.assertEqual(self.items()[cid]['state'], 'open')
        members.enable(self.fdir)
        self.tick_daemon()
        self.assertEqual(self.run_once(r), [cid])
        self.assertEqual(set(r.problems), set())

    def test_agent_that_did_not_hand_in_releases_the_card_and_keeps_its_branch(self):
        cid = self.card()
        r = self.runner(FakeAgent(lambda wt, c: commit_file(wt, 'z.py', 'z\n', f'{c}: z'), hand_in=False))
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'open')
        self.assertIn('without handing it in', r.problems[f'card {cid}'])
        self.assertEqual(git(self.origin, 'branch', '--list', 'ab/*'), '')      # the runner pushes nothing
        wt = os.path.join(self.home, 'wt', cid)
        self.assertTrue(os.path.exists(os.path.join(wt, 'z.py')))                # the next try goes on from it
        agent = FakeAgent()
        self.run_once(self.runner(agent))
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        self.assertEqual(git(self.origin, 'show', f'ab/{cid}:z.py'), 'z')

    def test_spend_cap_from_the_member_config(self):
        a, b = self.card('one'), self.card('two')
        self.cfg['usd_per_day'] = 0.5
        r = self.runner(FakeAgent(cost=0.75))
        self.assertEqual(self.run_once(r), [a])
        self.assertEqual(r.tick(), [])
        self.assertIn('usd_per_day', r.problems['budget'])
        self.assertEqual(self.items()[b]['state'], 'open')
        # R14214: `run`'s tick does not ask the host at all until tomorrow, and status.json says it is alive till then
        calls = []
        real = r.host.call
        r.host.call = lambda *a, **k: calls.append(a) or real(*a, **k)
        self.assertEqual(r.tick(hold=True), [])
        self.assertEqual(calls, [])
        self.assertGreater(r.next_wait, 0)
        self.assertLessEqual(r.next_wait, 86401)
        with open(os.path.join(self.home, 'status.json'), encoding='utf-8') as fh:
            self.assertGreaterEqual(json.load(fh)['every_s'], r.next_wait)

    def test_held_call_claims_a_new_card_within_a_second(self):
        """R10318 (R10241-1): the host holds the cards call and answers when the poke token says a card came."""
        import threading
        # R11189: hold 1h and no time bound -- only the new card can end the call (it is not the hold running out)
        self.cfg['hold_s'] = 3600
        r = self.runner(FakeAgent())
        got = {}

        def go():
            got['started'] = r.tick(hold=True)
        th = threading.Thread(target=go)
        th.start()
        time.sleep(1.0)                      # the call is held: nothing ready yet
        self.assertTrue(th.is_alive())
        cid = self.card()
        th.join()
        self.assertEqual(got['started'], [cid])
        self.assertEqual(r.next_wait, 0)     # held host: ask again at once
        r.wait_all()
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)

    def test_held_call_ends_after_hold_s_with_nothing(self):
        self.cfg['hold_s'] = 1
        r = self.runner(FakeAgent())
        t0 = time.monotonic()
        self.assertEqual(r.tick(hold=True), [])
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)
        self.assertEqual(r.next_wait, 0)

    def test_host_that_does_not_hold_keeps_polling(self):
        real = runner.Host(self.c.base, 'fam', self.tok)

        class OldHost:      # an older host: ignores hold_s, answers at once without it
            timeout = 20

            def call(self, path, body=None, timeout=None):
                res = real.call(path, {k: v for k, v in (body or {}).items() if k != 'hold_s'})
                res.pop('hold_s', None)
                return res
        r = self.runner(FakeAgent(), host=OldHost())
        self.assertEqual(r.tick(hold=True), [])
        self.assertEqual(r.next_wait, self.cfg['poll_s'])

    def test_no_free_slot_does_not_hold(self):
        a, b = self.card('one'), self.card('two')
        r = self.runner(FakeAgent())
        self.cfg['hold_s'] = 3600                          # R11189: returning at all shows it did not hold
        self.assertEqual(r.tick(hold=True), [a])           # one slot: b is left behind
        self.assertEqual(r.next_wait, self.cfg['poll_s'])  # so no spinning re-ask
        r.wait_all()
        self.assertEqual(self.items()[b]['state'], 'open')

    def test_busy_runner_waits_for_a_free_slot_without_asking(self):
        """R14214 (R14137 P7): with every slot taken `run` does not ask the host every poll_s: it waits until a
        card's thread ends (wake); the heartbeats keep status.json fresh meanwhile."""
        import threading
        a = self.card('one')
        go = threading.Event()
        inner = FakeAgent()
        r = self.runner(lambda *args: (go.wait(), inner(*args))[1])
        self.assertEqual(r.tick(), [a])
        calls = []
        real = r.host.call
        r.host.call = lambda path, *x, **k: calls.append(path) or real(path, *x, **k)
        r.wake.clear()
        self.assertEqual(r.tick(hold=True), [])
        self.assertNotIn('/api/member/cards', calls)
        self.assertIsNone(r.next_wait)
        go.set()
        self.assertTrue(r.wake.wait(60))     # the card's thread ended: run asks again now
        r.wait_all()
        self.assertEqual(self.items()[a]['state'], 'done', self.out)

    def test_cooperate_off_is_held_too(self):
        """R14214: a ready card does not end the hold while cooperate is off (it could not be claimed: no spin)."""
        self.card()
        members.disable(self.fdir)
        self.cfg['hold_s'] = 1
        r = self.runner(FakeAgent())
        t0 = time.monotonic()
        self.assertEqual(r.tick(hold=True), [])
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)
        self.assertIn('cooperate off', r.problems['cooperate'])
        self.assertEqual(r.next_wait, 0)

    def test_hold_s_must_be_a_number(self):
        with self.assertRaises(runner.HostError) as e:
            runner.Host(self.c.base, 'fam', self.tok).call('/api/member/cards', {'hold_s': 'x'})
        self.assertEqual(e.exception.http, 400)

    def test_agent_without_result_releases_the_card(self):
        cid = self.card()
        r = self.runner(lambda cmd, prompt, cwd, env, timeout: (1, 0.0, 'boom'))
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'open')
        self.assertIn('without handing it in', r.problems[f'card {cid}'])
        self.assertIn('boom', r.problems[f'card {cid}'])

    def picked_card(self, **pick):
        parent = self.board.post('request', 'scripts', 'user', 'the task', 'x', **pick)['id']
        cid = self.board.post('request', 'scripts', 'scripts', 'a part', 'do the thing', parent=parent)['id']
        code, res = self.c.post('/api/assign', {'id': cid, 'member': 'alice'})[:2]
        self.assertEqual(code, 200, res)
        return cid

    def use_clone_adapter(self, r):
        here = os.path.dirname(HERE)       # this checkout's adapters/ stand for the clone's
        clone = type('R', (), {'path': here, 'adapter': runner.Repo.adapter})()
        r.repo.pick_args = lambda: runner.Repo.pick_args(clone)
        r.repo.own_picks = lambda: runner.Repo.own_picks(clone)
        return r

    def test_card_pick_is_not_used_the_member_defaults_are(self):
        """R12888-1 (R12926): the owner's model / effort on the card (or its parent) stay on the owner's machine;
        the member's agent starts with this machine's accounts-file model and the adapter's default effort."""
        cid = self.picked_card(model='claude-opus-5-5', effort='high')
        from brickyard import memberwork
        row = memberwork.cards(self.fdir, 'alice')['ready'][0]
        self.assertEqual((row['id'], 'model' in row, 'effort' in row), (cid, False, False))   # the host sends none
        cmds = []
        agent = FakeAgent()
        r = self.use_clone_adapter(self.runner(lambda cmd, *a: (cmds.append(cmd), agent(cmd, *a))[1]))
        with mock.patch('brickyard.accounts.model', return_value='claude-sonnet-5-5'):
            self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        self.assertEqual(cmds, [['fake-agent', '--model', 'claude-sonnet-5-5', '--effort', 'medium']])
        self.assertNotIn('Note from the runner', agent.briefs[0])

    def test_no_accounts_model_runs_on_the_cli_model(self):
        cid = self.card()
        cmds = []
        agent = FakeAgent()
        self.run_once(self.use_clone_adapter(self.runner(lambda cmd, *a: (cmds.append(cmd), agent(cmd, *a))[1])))
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        self.assertEqual(cmds, [['fake-agent', '--effort', 'medium']])     # AB_ACCOUNTS off in the tests

    def test_refused_model_falls_back_to_the_cli_default_and_says_so(self):
        cid = self.card()
        cmds, briefs = [], []
        agent = FakeAgent()

        def fake(cmd, prompt, *a):
            cmds.append(cmd)
            if '--model' in cmd:
                return 1, 0.0, "There's an issue with the selected model (claude-opus-5-5)."
            briefs.append(prompt)
            return agent(cmd, prompt, *a)
        with mock.patch('brickyard.accounts.model', return_value='claude-opus-5-5'):
            self.run_once(self.use_clone_adapter(self.runner(fake)))
        self.assertEqual(self.items()[cid]['state'], 'done', self.out)
        self.assertEqual(cmds, [['fake-agent', '--model', 'claude-opus-5-5', '--effort', 'medium'],
                                ['fake-agent', '--effort', 'medium']])
        self.assertIn('model claude-opus-5-5', briefs[0])
        self.assertIn('ab done', briefs[0].split('\n\n')[0])

    def test_failure_that_is_no_refusal_does_not_retry(self):
        cid = self.card()
        cmds = []
        r = self.use_clone_adapter(self.runner(lambda cmd, *a: (cmds.append(cmd), (1, 0.0, 'boom'))[1]))
        self.run_once(r)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(self.items()[cid]['state'], 'open')

    def test_run_agent_reads_brief_on_stdin_and_cost(self):
        code = ('import sys, json; p = sys.stdin.read(); '
                'print(json.dumps({"type": "result", "total_cost_usd": 0.12, "n": len(p)}))')
        rc, cost, tail = runner.run_agent([sys.executable, '-c', code], 'hello', self.tmp.name, dict(os.environ), 30)
        self.assertEqual((rc, cost), (0, 0.12))
        self.assertIn('"n": 5', tail)


class DefaultAgentTest(unittest.TestCase):
    def test_from_the_default_adapter_of_the_clone(self):
        repo = runner.Repo('unused', 'unused')
        repo.path = os.path.dirname(HERE)          # this checkout stands for the runner's clone
        cmd = repo.default_agent()
        self.assertTrue(cmd and all(isinstance(x, str) for x in cmd))
        self.assertIn('-p', cmd)
        repo.path = HERE                           # no adapters/ there
        with self.assertRaises(runner.RunnerError):
            repo.default_agent()


class SelfUpdateTest(unittest.TestCase):
    """R10306-1: the runner runs the clone's brickyard and restarts itself on a new master when no card is in hand."""

    @classmethod
    def setUpClass(cls):       # one origin and clone for the class: git is slow on Windows
        import tempfile
        cls.tmp = tempfile.TemporaryDirectory()
        root = cls.tmp.name
        cls.origin = os.path.join(root, 'github.git')
        git(root, 'init', '-q', '--bare', '-b', 'master', cls.origin)
        cls.seed = os.path.join(root, 'seed')
        git(root, 'clone', '-q', cls.origin, cls.seed)
        git(cls.seed, 'checkout', '-q', '-b', 'master')
        os.makedirs(os.path.join(cls.seed, 'src', 'brickyard'))
        for rel, text in (('src/brickyard/runner.py', '# v1\n'),
                          ('pyproject.toml', '[project]\nname = "brickyard"\ndependencies = []\n')):
            with open(os.path.join(cls.seed, rel), 'w', encoding='utf-8') as fh:
                fh.write(text)
        git(cls.seed, 'add', '-A')
        git(cls.seed, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '-m', 'v1')
        git(cls.seed, 'push', '-q', 'origin', 'master')
        cls.home = os.path.join(root, 'runner')
        cls.cfg = runner.load_config(os.path.join(root, 'none.json'), {
            'url': 'http://127.0.0.1:9', 'family': 'fam', 'token': 'abm_x', 'repo': cls.origin, 'home': cls.home})
        runner.Repo(cls.origin, cls.home).pull()
        cls.src = os.path.join(cls.home, 'repo', 'src')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.out = []
        self.r = runner.Runner(self.cfg, agent=lambda *a: (0, 0.0, ''), out=self.out.append)
        self.exits = []
        self.r.exit_process = self.exits.append
        self.pkg = runner.PKG_ROOT

    def tearDown(self):
        runner.PKG_ROOT = self.pkg

    def push_new_master(self):       # the seed is shared by the class: each push needs new content
        n = int(git(self.seed, 'rev-list', '--count', 'HEAD')) + 1
        commit_file(self.seed, 'src/brickyard/runner.py', f'# v{n}\n', f'v{n}')
        git(self.seed, 'push', '-q', 'origin', 'master')

    def test_code_root_is_the_clone_when_it_is_brickyard(self):
        self.assertEqual(self.r.repo.code_root(), self.src)
        self.assertFalse(self.r.enable_self_update())       # this process runs from another copy: no self-update
        runner.PKG_ROOT = self.src
        self.assertTrue(self.r.enable_self_update())

    def test_restarts_on_a_new_master_only_when_idle(self):
        runner.PKG_ROOT = self.src
        self.assertTrue(self.r.enable_self_update())
        self.assertFalse(self.r.check_update())              # same master: nothing
        self.push_new_master()
        import threading
        hold = threading.Event()
        th = threading.Thread(target=hold.wait, daemon=True)
        th.start()
        self.r.working['R1'] = th                            # a card in hand: no restart
        self.assertFalse(self.r.check_update())
        self.assertEqual(self.exits, [])
        hold.set()
        th.join()                                            # R11189: no deadline
        self.assertTrue(self.r.check_update())
        self.assertEqual(self.exits, [runner.RESTART])
        self.assertFalse(self.r.start({'id': 'R2'}))         # restarting: no new claim

    def test_host_named_code_restarts_without_the_timer(self):
        """R14214 (R14137 P7): the cards reply's host.code replaces the update_s pull: a sha the clone did not
        start on -> pull and restart when idle; the same sha again pulls no more; the timer thread is off."""
        runner.PKG_ROOT = self.src
        self.assertTrue(self.r.enable_self_update())
        pulls = []
        real = self.r.repo.pull
        self.r.repo.pull = lambda: pulls.append(1) or real()
        self.r.host_code(self.r.started_head)                 # what it runs on: nothing
        self.assertEqual((pulls, self.r.host_announces), ([], True))
        th = self.r.start_updater()                           # ends at once: the host announces its code
        th.join(5)
        self.assertFalse(th.is_alive())
        self.r.host_code('f' * 40)                            # a sha the clone never gets (another branch)
        self.r.host_code('f' * 40)
        self.assertEqual((len(pulls), self.exits), (1, []))   # pulled once, no restart
        self.push_new_master()
        self.r.host_code(git(self.seed, 'rev-parse', 'HEAD'))
        self.assertEqual(self.exits, [runner.RESTART])

    def test_api_refused_pulls_and_restarts(self):
        """R10306-3: the host's 409 for another api number -> pull the clone and restart, not only print it."""
        ours = memberwork.API_VERSION

        class Host:
            timeout = 5
            api = ours + 1

            def call(self, path, body=None, timeout=None):
                raise runner.HostError(409, f'client api {ours}, this host speaks api {self.api}: update brickyard')
        self.r.host = Host()
        self.r.tick()                                         # no self-update (not run from the clone): says so
        self.assertIn('update brickyard on this machine', self.r.problems['host'])
        runner.PKG_ROOT = self.src
        self.assertTrue(self.r.enable_self_update())
        self.r.tick()                                         # same master in the clone: waits for one
        self.assertIn('no newer master there yet', self.r.problems['host'])
        self.assertEqual(self.exits, [])
        self.push_new_master()
        self.r.tick()
        self.assertEqual(self.exits, [runner.RESTART])
        Host.api = ours - 1                                   # an older host: pulling cannot help
        self.r.restarting = False
        self.r.tick()
        self.assertIn('older than this runner', self.r.problems['host'])
        self.assertEqual(self.exits, [runner.RESTART])
        self.r.host.call = lambda *a, **k: (_ for _ in ()).throw(runner.HostError(409, 'name taken'))
        self.r.tick()                                         # another 409: printed as before
        self.assertIn('refused this runner (409): name taken', self.r.problems['host'])

    def test_agent_ab_runs_from_the_clone(self):
        seen = {}

        class Host:
            timeout = 5

            def call(self, path, body=None, timeout=None):
                return {'item': {'state': 'done'}} if path == '/api/member/show' else {}

        def agent(cmd, prompt, cwd, env, timeout):
            seen['pp'] = env['PYTHONPATH'].split(os.pathsep)[0]
            return 0, 0.0, ''
        r = runner.Runner(dict(self.cfg, agent=['x']), host=Host(), agent=agent, out=self.out.append)
        orig = runner.start_brief
        runner.start_brief = lambda *a: 'brief'
        try:
            r.work({'id': 'R5'}, 'inst')
        finally:
            runner.start_brief = orig
        self.assertEqual(seen['pp'], self.src)

    def test_supervise_starts_the_child_on_the_clone_and_again_on_restart(self):
        calls = []

        def call(cmd, env, cwd):
            calls.append((cmd, env['PYTHONPATH'].split(os.pathsep)[0], env[runner.CHILD_ENV], cwd))
            return runner.RESTART if len(calls) == 1 else 3
        self.assertEqual(runner.supervise(self.cfg, ['run'], call=call, out=self.out.append), 3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0][-3:], ['-m', 'brickyard.runner', 'run'])
        self.assertEqual({c[1] for c in calls}, {self.src})
        self.assertEqual(calls[0][2:], (str(os.getpid()), self.home))     # R10306-4: the launcher's pid

    def test_deps_installed_only_when_they_change(self):
        clone = os.path.join(self.home, 'repo')
        got = []

        def install(deps):
            got.append(deps)
            return 0
        self.assertTrue(runner.sync_deps(clone, self.home, install, self.out.append))   # first: recorded, none
        self.assertFalse(runner.sync_deps(clone, self.home, install, self.out.append))
        self.assertEqual(got, [])
        with open(os.path.join(clone, 'pyproject.toml'), 'w', encoding='utf-8') as fh:
            fh.write('[project]\nname = "brickyard"\ndependencies = ["requests>=2"]\n')
        self.assertTrue(runner.sync_deps(clone, self.home, install, self.out.append))
        self.assertFalse(runner.sync_deps(clone, self.home, install, self.out.append))
        self.assertEqual(got, [['requests>=2']])
        self.assertIsNone(runner.sync_deps(clone, os.path.join(self.home, 'x'), lambda d: 1, self.out.append))


class MergeStateTest(ServerBase):
    runtime = False

    def test_states(self):
        self.assertEqual(memberwork.merge_state(self.fdir, {})['state'], 'stopped')
        reg = Registry(self.fdir)
        reg.data['last_tick'] = time.time()
        reg.save()
        self.assertEqual(memberwork.merge_state(self.fdir, {})['state'], 'running')
        cid = self.board.post('request', 'scripts', 'daemon', 'master is broken')['id']
        reg.data['base_broken'] = {'repo|master': {'item': cid}}
        reg.save()
        st = memberwork.merge_state(self.fdir, self.board.fold())
        self.assertEqual(st['state'], 'blocked')
        self.assertIn(cid, st['why'])


class RunnerBaseTest(unittest.TestCase):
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
        self.assertIsNone(runner.DEFAULTS['base'])
        repo = runner.Repo(self.new, self.home)
        repo.pull()
        self.assertEqual(repo.base, 'main')
        self.assertEqual(git(repo.path, 'rev-parse', '--abbrev-ref', 'HEAD'), 'main')
        wt = repo.worktree('R1')
        self.assertEqual(git(wt, 'rev-parse', 'HEAD'), git(self.new, 'rev-parse', 'main'))
        self.assertEqual(runner.remote_cfg({'url': 'u', 'family': 'f', 'token': 't', 'base': None}, 'i', repo.path,
                                           base=repo.base)['base'], 'origin/main')
        self.assertEqual(runner.remote_cfg({'url': 'u', 'family': 'f', 'token': 't', 'base': None}, 'i',
                                           repo.path)['base'], 'origin/HEAD')

    def test_old_base_master_is_a_clear_error(self):
        with self.assertRaises(runner.RunnerError) as e:
            runner.Repo(self.new, self.home, 'master').pull()
        self.assertIn('base=master', str(e.exception))
        self.assertIn('default branch is main', str(e.exception))
        self.assertIn('"base" line', str(e.exception))

    def test_a_new_repository_url_moves_the_clone(self):
        runner.Repo(self.old, self.home).pull()
        repo = runner.Repo(self.new, self.home)
        repo.pull()
        self.assertEqual(git(repo.path, 'remote', 'get-url', 'origin'), self.new)
        self.assertEqual((repo.base, git(repo.path, 'rev-parse', '--abbrev-ref', 'HEAD')), ('main', 'main'))
        self.assertEqual(git(repo.path, 'rev-parse', 'HEAD'), git(self.new, 'rev-parse', 'main'))


class MemberApprovalTest(unittest.TestCase):
    """R12959 (R12876-1): the brief on a member's machine names the family's approval classes from the family's
    .brickyard repository (the knowledge clone), not an empty family policy."""

    def test_member_brief_takes_the_familys_approval_classes(self):
        import tempfile
        from brickyard import userprefs
        from brickyard.daemon import briefs
        with tempfile.TemporaryDirectory() as kh:
            with open(os.path.join(kh, 'approval.json'), 'w', encoding='utf-8') as fh:
                json.dump({'require_approval': ['scale', 'direction']}, fh)
            seen = {}

            def fake_start_brief(pol, *a, **k):
                seen['pol'] = pol
                return 'brief'
            prefs = dict(userprefs.load(), ask_user_for=[])
            with mock.patch.object(remote, 'preclaim', lambda rcfg, cid: {}), \
                    mock.patch.object(briefs, 'start_brief', fake_start_brief), \
                    mock.patch.object(userprefs, 'load', lambda *a, **k: prefs):
                runner.start_brief({'id': 'R1', 'to': 'fam'}, {'family': 'fam', 'url': 'http://h'},
                                   {'clone': kh, 'worktree': kh, 'base': 'origin/main', 'knowledge': kh}, kh)
                text = briefs.needs_user_text(seen['pol'])
        self.assertIn('scale', seen['pol']['require_approval'])
        self.assertIn('direction', seen['pol']['require_approval'])
        self.assertIn('family policy', text)
        self.assertIn('changes of direction', text)


if __name__ == '__main__':
    unittest.main()
