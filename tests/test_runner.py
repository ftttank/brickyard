"""R9179 (R9045-3): a member's runner on another machine (another folder here): claims its cards on the host
console, works them with a (fake) agent in its own clone, pushes only ab/<id>, hands in."""
import json
import os
import subprocess
import sys
import time
import unittest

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
        self.home = os.path.join(root, 'member-machine', 'runner')   # the member's machine: another folder
        self.cfg = runner.load_config(os.path.join(root, 'none.json'), {
            'url': self.c.base, 'family': 'fam', 'token': self.tok, 'repo': self.origin, 'home': self.home,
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
        r.wait_all(60)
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
        # R9707: the agent got an AB_REMOTE file naming the host, its claim, the clone and its worktree
        path, rcfg, env = agent.remotes[0]
        self.assertEqual(rcfg, {'url': self.c.base, 'family': 'fam', 'token': self.tok, 'instance': f'alice-pc-{cid}',
                                'clone': os.path.join(self.home, 'repo'), 'base': 'origin/master',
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

    def test_agent_without_result_releases_the_card(self):
        cid = self.card()
        r = self.runner(lambda cmd, prompt, cwd, env, timeout: (1, 0.0, 'boom'))
        self.run_once(r)
        self.assertEqual(self.items()[cid]['state'], 'open')
        self.assertIn('without handing it in', r.problems[f'card {cid}'])
        self.assertIn('boom', r.problems[f'card {cid}'])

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


if __name__ == '__main__':
    unittest.main()
