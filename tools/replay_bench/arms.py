"""The three ways of working (README "Arms"). One interface for bench.py:

    arm.start()
    arm.hand([(step id, text)], deadline, kill_at=None) -> {step id: landed time}   (missing = not handed in)
    arm.rev()      the commit on master now
    arm.dirs()     the log folders of all its sessions (meter.py)
    arm.stop()     ends every process it started, and only those
    arm.stats      bounces, questions, restarts, kills, max_parallel

The gate is part of hand(): `board` has its merge queue run it, the others get a red gate back (at most MAX_BOUNCES)."""
import json
import os
import re
import subprocess
import sys
import time

import common
import grade
import meter
import session


class Arm:
    def __init__(self, folder, repo, suite, env, workers):
        self.dir, self.repo, self.suite, self.env, self.workers = folder, repo, suite, env or {}, workers
        self.stats = {'bounces': 0, 'questions': 0, 'restarts': 0, 'kills': 0, 'max_parallel': 0, 'gate_red': [],
                      'flaky': 0}
        self.mcp = os.path.join(folder, 'mcp.json')
        common.write_json(self.mcp, {'mcpServers': {}})
        self.kill_t = None
        self._looked = 0.0

    def start(self):
        pass

    def rev(self):
        return common.git(self.repo, 'rev-parse', 'master')

    def limit_check(self):
        """A session refused by the usage limit ends the run at once: waiting for the window is no working time."""
        if time.time() - self._looked < 60:
            return
        self._looked = time.time()
        lim = meter.total(self.dirs())['limit']
        if lim:
            raise common.Void('limit', str(lim.get('type')), lim.get('resets_t'))


# ---------------------------------------------------------------- lead and fresh: plain sessions
class Plain(Arm):
    """What `lead` and `fresh` share: talk to a session, then the gate on master."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sessions = []

    def dirs(self):
        return [s.dir for s in self.sessions]

    def new_session(self):
        s = session.Session(os.path.join(self.dir, 'sessions', f's{len(self.sessions) + 1:02d}'), self.repo, self.mcp)
        self.sessions.append(s)
        s.start()
        common.note_proc(self.dir, s.proc.pid)
        return s

    def poll(self):
        self.limit_check()
        if self.kill_t and time.time() >= self.kill_t:
            self.kill_t = None
            self.stats['kills'] += int(self.sessions[-1].kill())

    def talk(self, text, deadline):
        s = self.sessions[-1]
        r = s.ask(text, deadline, self.poll)
        self.stats['max_parallel'] = max(self.stats['max_parallel'], s.max_jobs)
        self._looked = 0.0
        self.limit_check()
        return r

    def dirty(self):
        """Work that is not on master: uncommitted files in the checkout, or another branch checked out."""
        out = common.git(self.repo, 'status', '--porcelain', '--untracked-files=no')
        head = common.git(self.repo, 'symbolic-ref', '--short', '-q', 'HEAD', check=False)
        return bool(out) or head != 'master'

    def through_gate(self, deadline, before):
        """The bench as the gate: red goes back with the failing names. -> landed time, or None."""
        for n in range(common.MAX_BOUNCES + 1):
            if self.rev() == before or self.dirty():
                why = '验收关口：master 上没有看到你这次的提交，或还有没提交的改动。请提交到本地 master。'
            else:
                g = grade.gate(self.repo, self.rev(), self.suite, self.env, self.dir)
                self.stats['flaky'] += len(g['flaky'])
                if g['ok']:
                    return time.time()
                self.stats['gate_red'].append(g['failed'][:20])
                why = ('验收关口：全套测试没有全过，请修好并提交到 master。失败的测试：\n'
                       + '\n'.join(g['failed'][:20] or [g['tail']]))
            if n == common.MAX_BOUNCES:
                return None
            self.stats['bounces'] += 1
            self.talk(why, deadline)

    def stop(self):
        for s in self.sessions:
            s.close()


class Lead(Plain):
    """One session for the whole run; it may dispatch sub-agents and lands their work on master itself."""
    def start(self):
        self.new_session()

    def intro(self, n):
        t = (f'你是主代理，仓库在当前目录，主分支是 master。你可以自己做，也可以用 Agent 工具派子代理去做'
             f'（同时最多 {self.workers} 个；要并行改代码就给每个子代理一个独立的 worktree）。'
             '由你负责把所有改动合到本地 master 并提交；做完以后简短说明。')
        if n > 1:
            t += (f'\n\n下面是 {n} 个互不相干的任务，请让子代理同时做，最多 {self.workers} 个一起。')
        return t

    def hand(self, batch, deadline, kill_at=None):
        before, t0 = self.rev(), time.time()
        self.kill_t = t0 + kill_at if kill_at else None
        body = '\n\n'.join(f'=== 任务 {i} ===\n{text}' for i, text in batch) if len(batch) > 1 else batch[0][1]
        text = '\n\n'.join([self.intro(len(batch)), body, common.RULES])
        try:
            while True:
                try:
                    self.talk(text, deadline)
                    break
                except EOFError:
                    if not self.stats['kills'] or self.stats['restarts']:
                        raise common.Void('bench', 'the main session ended by itself')
                    old = self.sessions[-1]                 # the simplest restart: the same conversation again
                    old.proc = None
                    self.stats['restarts'] += 1
                    old.start(resume=True)
                    common.note_proc(self.dir, old.proc.pid)
                    text = '刚才会话中断了，请看一下现状，接着把任务做完。'
            t = self.through_gate(deadline, before)
        except TimeoutError:
            t = None
        return {i: t for i, _ in batch} if t else {}


class Fresh(Plain):
    """A new session per step; what one knows of the last is PROGRESS.md in the repository."""
    HOW = ('仓库在当前目录，主分支是 master。先读 PROGRESS.md（没有就新建）：以前的会话把进度和决定记在那里。'
           '做完下面这一步，把后来的人要知道的写进 PROGRESS.md，连同改动一起提交到本地 master。')

    def hand(self, batch, deadline, kill_at=None):
        out = {}
        for i, text in batch:                    # one after another: this arm has one worker
            before = self.rev()
            self.new_session()
            try:
                self.talk('\n\n'.join([self.HOW, text, common.RULES]), deadline)
                t = self.through_gate(deadline, before)
            except EOFError:
                raise common.Void('bench', 'the session ended by itself')
            except TimeoutError:
                t = None
            finally:
                self.sessions[-1].close()
            if t:
                out[i] = t
        return out


# ---------------------------------------------------------------- board: a family of its own
class Board(Arm):
    POLL_S = 5.0

    def __init__(self, *a, pin=None, knowledge=None, **kw):
        super().__init__(*a, **kw)
        self.pin, self.knowledge = pin, knowledge
        self.fam = os.path.join(self.dir, 'plans', 'rb')
        self.card = {}                # step id -> its newest card
        self.last = None              # the newest card: the next chain step quotes it, as the user would

    # ---------- setup ----------
    def trial_env(self):
        d = self.dir
        return common.clean_env({
            'PYTHONPATH': os.path.join(self.pin, 'src'), 'AB_PROMPTS': os.path.join(self.pin, 'prompts'),
            'AB_GLOBAL_POLICY': os.path.join(d, 'policy.json'), 'AB_USER_CONFIG': os.path.join(d, 'user.toml'),
            'AB_WATCHLIST': os.path.join(d, 'watchdog.json'), 'AB_FAMILIES_ROOT': 'off', 'AB_RELEASE': 'off',
            'AB_MEMORY_SNAPSHOT': '0', 'AB_FUNNEL_AUTO': 'off', 'AB_WATCHDOG_TASK': 'off'})

    def policy(self):
        import trial_runtime
        tools = os.path.join(self.pin, 'tools', 'replay_bench')
        opts = dict(trial_runtime.options(self.mcp), ports=common.PORTS)
        return {'max_total': self.workers, 'max_concurrent_turns': None, 'usd_per_day': None, 'auto_restart': False,
                'require_approval': ['irreversible', 'install'],
                'runtime': {'adapter': common.posix(os.path.join(tools, 'trial_runtime.py')) + ':Board',
                            'options': opts},
                'families': {'rb': {'worktrees': {'rb': {
                    'repo': common.posix(self.repo), 'base': 'master', 'dir': common.posix(os.path.join(self.dir, 'wt')),
                    # the gate is the bench's own, not a part of the pinned version under test
                    'test': [sys.executable, common.posix(os.path.join(common.HERE, 'gate_run.py')),
                             common.posix(os.path.join(self.dir, 'suite.json'))]}}}}}

    def user(self, *args):
        p = common.run([sys.executable, os.path.join(common.HERE, 'user_side.py'), self.fam,
                        *args], cwd=self.pin, env=self.trial_env(), timeout=180)
        return json.loads(p.stdout.strip().splitlines()[-1])

    def start(self):
        d = self.dir
        common.write_json(os.path.join(d, 'policy.json'), self.policy())
        common.write_json(os.path.join(d, 'suite.json'), {'suite': self.suite, 'env': self.env,
                                                        'scratch': common.posix(common.root())})
        with open(os.path.join(d, 'user.toml'), 'w', encoding='utf-8') as fh:
            fh.write('[user]\nlanguage = "item"\n')
        os.makedirs(self.fam)
        os.makedirs(os.path.join(d, 'wt'))
        self._own_git(self.fam)
        self.user('init', str(self.workers))
        home = os.path.join(self.fam, '.brickyard')
        os.makedirs(os.path.join(home, 'knowledge'))
        if self.knowledge:
            import shutil
            shutil.copytree(self.knowledge, os.path.join(home, 'knowledge'), dirs_exist_ok=True)
        with open(os.path.join(home, '.gitignore'), 'w') as fh:
            fh.write('*.tmp\n')
        self._own_git(home)
        common.git(home, 'add', '-A')
        common.git(home, 'commit', '-q', '-m', 'start')
        old = os.path.join(self.fam, 'knowledge')
        if os.path.isdir(old) and not os.listdir(old):
            os.rmdir(old)
        log = open(os.path.join(d, 'daemon.log'), 'wb')
        kw = {'creationflags': 0x00000200 | 0x08000000} if os.name == 'nt' else {'start_new_session': True}
        p = subprocess.Popen([sys.executable, '-m', 'brickyard.daemon', '--family-dir', self.fam, 'run'], cwd=self.pin,
                             env=self.trial_env(), stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kw)
        common.note_proc(d, p.pid)
        end = time.time() + 180
        while not self.read('boardsvc.json'):
            if time.time() > end or p.poll() is not None:
                raise common.Void('bench', 'the trial board service did not start (daemon.log)')
            time.sleep(1)
        while True:
            try:
                self.user('state')
                return
            except RuntimeError:
                if time.time() > end:
                    raise
                time.sleep(2)

    @staticmethod
    def _own_git(d):
        common.git(d, 'init', '-q', '-b', 'master')
        common.git(d, 'config', 'user.name', 'bench')
        common.git(d, 'config', 'user.email', 'bench@example.invalid')

    # ---------- reading ----------
    def read(self, name):
        return common.read_json(os.path.join(self.fam, '_runtime', name))

    def instances(self):
        d = (self.read('instances.json') or {}).get('instances') or {}
        out = {r['id']: r for r in (d.values() if isinstance(d, dict) else d)}
        hist = os.path.join(self.fam, '_runtime', 'instances_history.jsonl')
        for r in meter.events(hist):
            out.setdefault(r.get('id'), r)
        return list(out.values())

    def dirs(self):
        base = os.path.join(self.fam, '_runtime', 'claude')
        return [os.path.join(base, n) for n in sorted(os.listdir(base))] if os.path.isdir(base) else []

    def actions(self, name):
        rows = []
        folder = os.path.join(self.fam, '_runtime', 'actions')
        files = [os.path.join(folder, n) for n in os.listdir(folder)] if os.path.isdir(folder) else []
        for f in files + [os.path.join(self.fam, '_runtime', 'actions.jsonl')]:
            rows += [o for o in meter.events(f) if o.get('action') == name]
        return rows

    # ---------- the user's side ----------
    def hand(self, batch, deadline, kill_at=None):
        t0 = time.time()
        kill_t = t0 + kill_at if kill_at else None
        roots = {}
        for i, text in batch:
            f = os.path.join(self.dir, f'card-{i}.txt')
            with open(f, 'w', encoding='utf-8', newline='\n') as fh:
                fh.write(text + '\n\n' + common.RULES)
            prev = self.card.get(i) or (self.last if len(batch) == 1 else None)
            r = self.user('quote', prev, f) if prev else self.user('submit', f)
            roots[i] = self.card[i] = r['id']
        self.last = roots[batch[-1][0]]
        landed = {}
        while len(landed) < len(roots) and time.time() < deadline:
            time.sleep(self.POLL_S)
            self.limit_check()
            live = working(self.instances())
            self.stats['max_parallel'] = max(self.stats['max_parallel'], len(live))
            if kill_t and time.time() >= kill_t and live:
                kill_t = None
                for r in sorted(live, key=lambda r: r['id'])[:(len(live) + 1) // 2]:
                    self.stats['kills'] += int(any([common.end_tree(m) for m in worker_marks(r)]))
            items = {it['id']: it for it in self.user('state')}
            for it in items.values():
                if it['to'] == 'user' and it['kind'] in ('request', 'incident') and it['state'] == 'open':
                    self.user('answer', it['id'], common.NO_ANSWER)
                    self.stats['questions'] += 1
            for i, c in roots.items():
                if i not in landed and self.is_landed(items, c):
                    landed[i] = time.time()
        self.stats['bounces'] = len(self.actions('merge_failed'))
        flaky = os.path.join(self.dir, 'suite.json.flaky')         # written by gate_run.py
        if os.path.exists(flaky):
            with open(flaky, encoding='utf-8') as fh:
                self.stats['flaky'] = sum(len(json.loads(line)) for line in fh)
        return landed

    @staticmethod
    def is_landed(items, card):
        """The card and every card under it is closed, and no branch of theirs waits for the merge queue. A merged card
        that waits only for a restart of the daemon or the console counts as closed: its work is on the trunk, and a
        run restarts nothing (policy auto_restart False), so it would wait until the time limit. So does a card whose
        work another card took along and that waits only for that one (`after:R2`), once that one counts (R20257)."""
        todo, seen = [card], set()
        while todo:
            c = todo.pop()
            if c in seen or c not in items:
                continue
            seen.add(c)
            it = items[c]
            on = (it.get('waiting') or {}).get('pending') or []
            others = [m.group(1) for m in (re.match(r'after:(\w+)', p) for p in on) if m]
            live_wait = (it['state'] == 'claimed' and on and all(p.startswith(('restart:', 'after:')) for p in on)
                         and (others or (it.get('merge') or {}).get('state') == 'merged')
                         and all(o in items for o in others))
            todo += others if live_wait else []
            if it['state'] not in ('done', 'cancelled') and not live_wait:
                return False
            if (it.get('merge') or {}).get('state') in ('pending', 'failed'):
                return False
            todo += [x['id'] for x in items.values() if x.get('parent') == c and x['to'] != 'user']
        return True

    def stop(self):
        end_left(self.dir)


def end_left(folder):
    """End what a run started and still runs, from its records alone, so also after a bench that was cut off: the
    daemon first (it would start new workers), its service and executor, the workers left, plain sessions."""
    marks = list(common.read_json(os.path.join(folder, 'procs.json')) or [])
    rt = os.path.join(folder, 'plans', 'rb', '_runtime')
    for name in ('daemon.json', 'boardsvc.json', 'ownerexec.json'):
        rec = common.read_json(os.path.join(rt, name)) or {}
        marks += [rec.get('launcher'), rec]
    n = sum([common.end_tree(m) for m in marks])
    for r in ((common.read_json(os.path.join(rt, 'instances.json')) or {}).get('instances') or {}).values():
        n += sum([common.end_tree(m) for m in worker_marks(r)])
    return n


def working(recs):
    """The workers in a turn right now: what a kill picks from and `max_parallel` counts."""
    from brickyard.daemon.registry import TERMINAL
    return [r for r in recs if r.get('state') not in TERMINAL and (r.get('turn') or {}).get('running')]


def worker_marks(rec):
    h = rec.get('handle') or {}
    return [{'pid': h.get(f'{w}_pid'), 'ctime': h.get(f'{w}_ctime'), 'exe': h.get(f'{w}_exe')}
            for w in ('supervisor', 'child')]


ARMS = {'board': Board, 'lead': Lead, 'fresh': Fresh}
