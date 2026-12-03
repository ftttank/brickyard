"""A demo family for looking at the console without real agents, plus `EchoRuntime` (no processes).

    python -m brickyard.ui.demo <dir>            builds <dir>/.planning/demo and prints the command to serve it
    AB_GLOBAL_POLICY=<dir>/.planning/demo-policy.json python -m brickyard.ui --family-dir <dir>/.planning/demo

What it contains: a Workloads spec (four AI workloads, a script workload, the user),
its own policy file `<dir>/.planning/demo-policy.json` pointing the runtime at EchoRuntime (R4805: there is no
per-family policy.json; the demo is served with AB_GLOBAL_POLICY at that file so the user's real
~/.config/brickyard/policy.json is never touched; build_demo sets it for its own process), a board with tasks in every state (claimed with progress
notes, done, a question bounced back to the user, an unrouted one), a question from an agent, a decision,
status files, daemon registry instances with turns and spend (made by real daemon ticks with EchoRuntime),
open reconcile proposals and held daemon actions, and processes: a daemon instance whose last turn left two
processes running (found by walking the process table), a process another instance registered with
`ab proc add`, a script instance's own process, and an orphaned process of a session that went stale.

No process is started. The processes are a recorded table (`_runtime/demo-processes.json`, made-up pids
above any real pid range) that EchoRuntime hands the console through `extra_processes()`.

EchoRuntime is stateless (everything it needs is in the handle), so the daemon and the console can each
load their own copy: every turn ends at once, its final message echoes the text it was sent, it reports
a small cost and a growing context %.
"""
import json
import os
import sys
import time
import uuid

from ..board import Board
from ..control.reconcile import reconcile
from ..control.status import write_status
from ..daemon.core import tick
from ..daemon.registry import Registry
from ..procs import add_proc
from ..runtime import Runtime

SPEC = """# demo: family plan

## Workloads
| Workload | Kind (long|script) | Executor (ai|script|human) | Desired (running|paused|N) | Max | Owns (shared resources) | Notes |
|---|---|---|---|---|---|---|
| scripts | long | ai | running | 1 | `scripts/`, bot config | shared scripts, mirror bot code, 共享脚本 |
| female | long | ai | running | 1 | `chars/female/` | character route, quests, 女号路线 |
| analysis | long | ai | paused | 2 | | one-off analyses, reports, comparisons, 统计 |
| upkeep | long | ai | paused | 1 | `docs/`, CI | repo upkeep, docs, tests |
| mirror | script | script | running | 1 | game client | the bot process |
| user | long | human | running | 1 | | me |
"""

POLICY = {
    'max_total': 3, 'max_concurrent_turns': 3, 'usd_per_day': 2.0,
    'require_approval': ['spend_over_budget', 'over_cap', 'irreversible', 'direction', 'install'],
    'interval': '60s', 'runtime': {'adapter': 'brickyard.ui.demo:EchoRuntime', 'options': {}},
}


class EchoRuntime(Runtime):
    """Turns end immediately; the reply echoes the text. No process, no tokens, no state outside the handle."""
    name = 'echo'

    def __init__(self, cost_per_turn=0.05, context_step=7.0, process_table=None):
        self.cost = float(cost_per_turn)
        self.step = float(context_step)
        self.process_table = process_table   # a recorded process table (JSON rows) for the console to show

    def extra_processes(self):
        if not self.process_table:
            return []
        try:
            with open(self.process_table, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return []

    def new_instance_id(self):
        return 'echo-' + uuid.uuid4().hex[:8]

    def _turn(self, handle, kind, text):
        n = int(handle.get('turns', 0)) + 1
        first = ' '.join((text or '').split())[:160]
        reply = (f'[echo turn {n}, {kind}] I got: “{first}”. (EchoRuntime is a stand-in; a real adapter would '
                 f'run the agent here and this would be its final message.)')
        return dict(handle, turns=n, last_kind=kind, reply=reply, ctx=min(99.0, 12.0 + self.step * n))

    def start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        h = {'instance': instance_id, 'session': f'echo-session-{instance_id}', 'pid': None,
             'cmd': self.describe_start(instance_id, workload, brief, workdir, env, name, limits)}
        return self._turn(h, 'start', brief)

    def send(self, handle, text, workdir, env, limits=None):
        return dict(self._turn(handle, 'send', text), cmd=self.describe_send(handle, text, workdir, env, limits))

    def alive(self, handle):
        return False

    def stop(self, handle):
        return None

    def telemetry(self, handle):
        if not handle.get('turns'):
            return {}
        return {'ended': True, 'ok': True, 'session': handle.get('session'), 'context_pct': handle.get('ctx'),
                'tokens': 1000 * int(handle['turns']), 'cost_usd': self.cost, 'result': handle.get('reply')}

    def describe_start(self, instance_id, workload, brief, workdir, env, name=None, limits=None):
        return f'echo start {instance_id} ({workload})'

    def describe_send(self, handle, text, workdir, env, limits=None):
        return f'echo send {handle.get("instance")}'


def demo_policy_path(fdir):
    """The demo's own policy file, next to the family folder (AB_GLOBAL_POLICY points at it)."""
    return os.path.join(os.path.dirname(os.path.abspath(fdir)), 'demo-policy.json')


def build_demo(root, family='demo'):
    """-> the family dir. Refuses to touch an existing family folder. Points this process's AB_GLOBAL_POLICY at
    the demo's policy file (demo_policy_path)."""
    fdir = os.path.join(os.path.abspath(root), '.planning', family)
    if os.path.exists(fdir):
        raise SystemExit(f'{fdir} exists; pick an empty folder')
    os.makedirs(fdir)
    with open(os.path.join(fdir, 'task_plan.md'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(SPEC)
    ptable = os.path.join(fdir, '_runtime', 'demo-processes.json')
    policy = json.loads(json.dumps(POLICY))
    policy['runtime']['options']['process_table'] = ptable
    os.environ['AB_GLOBAL_POLICY'] = demo_policy_path(fdir)
    with open(demo_policy_path(fdir), 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(policy, fh, indent=2)
    b = Board(os.path.join(fdir, '_board'))
    b.ensure()
    rt = EchoRuntime()
    # tasks from the user (as the console would post them)
    t1 = b.post('request', 'scripts', 'user', 'mirror bot loses its follow target after a teleport; add a retry',
                'Seen twice yesterday evening. Logs are in scripts/logs/mirror-*.txt', instance='ui', wait=True)
    t2 = b.post('request', 'female', 'user', '女号：今天把第三章的支线做完', '顺便记一下卡住的地方', instance='ui', wait=True)
    t3 = b.post('request', 'scripts', 'user', 'rename the config key `followDist` to `follow_distance`',
                instance='ui', wait=True)
    t4 = b.post('request', 'user', 'user', 'what changed in the last week overall?',
                'what changed in the last week overall?', instance='ui', wait=True)
    b.post('decision', '*', 'scripts', 'All bot config keys are snake_case from now on', instance='seed')
    for i in range(3):   # three done items of one type (history on the board)
        x = b.post('request', 'scripts', 'female', f'regenerate route table #{i + 1}', type='route-table', instance='seed')
        b.claim(x['id'], 'scripts', 'seed-old', lease_s=3600)
        b.done(x['id'], 'seed-old', f'routes/table-{i + 1}.json')
    # two daemon ticks with EchoRuntime: starts scripts + female, settles their first turns, wakes them
    tick(fdir, rt)
    tick(fdir, rt)
    reg = Registry(fdir)
    by_wl = {}
    for r in reg.active():
        by_wl.setdefault(r['workload'], r['id'])
    s_inst, f_inst = by_wl.get('scripts'), by_wl.get('female')

    def claim_open(item_id, wl, inst):
        # the daemon pre-claims a fresh peer's oldest ready item at start (R240): claim only what is still open
        if b.fold()[item_id]['state'] == 'open':
            b.claim(item_id, wl, inst)

    if s_inst:
        claim_open(t1['id'], 'scripts', s_inst)
        b.post('report', 'user', 'scripts', f'{t1["id"]}: reproduced; the follow target id changes on teleport',
               'Next: re-resolve the target by name after a map change. ETA one turn.', refs=[t1['id']], instance=s_inst)
        claim_open(t3['id'], 'scripts', s_inst)
        b.done(t3['id'], s_inst, 'renamed in scripts/config.py and bot.toml (commit 3f2a9c1)')
        write_status(fdir, 'scripts', s_inst, 'idle', note=f'on {t1["id"]}: patching mirror.py')
    if f_inst:
        claim_open(t2['id'], 'female', f_inst)
        b.post('request', 'user', 'female', f'{t2["id"]} 支线二选一：先救商人还是先去矿洞？',
               '两条线奖励差不多；先去矿洞能省一次传送，但商人那条有时限（今晚 12 点）。', refs=[t2['id']],
               instance=f_inst, wait=True)
    b.post('request', 'user', 'scripts', 'May I force-push the cleaned history of the bot repo?',
           'irreversible: rewrites shared history (policy says ask)', instance=s_inst or 'seed', wait=True)
    # a script workload instance that reports its own pid (the console checks it is alive)
    st = write_status(fdir, 'mirror', 'mirror-proc', 'running', note='round 14 of the mirror loop')
    st['pid'] = DEMO_PID['mirror']
    with open(os.path.join(fdir, '_status', 'mirror', 'mirror-proc.json'), 'w', encoding='utf-8') as fh:
        json.dump(st, fh)
    # backlog for scripts beyond its one instance -> a scale proposal the daemon holds: the user has raised scripts'
    # Max to 2 but asks for each scale-up (R3732: this was the old max_per_workload 1 under Max 2, now removed)
    with open(os.path.join(fdir, 'task_plan.md'), 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(SPEC.replace('| scripts | long | ai | running | 1 |', '| scripts | long | ai | running | 2 |'))
    policy['require_approval'] = ['scale'] + policy['require_approval']
    with open(demo_policy_path(fdir), 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(policy, fh, indent=2)
    b.post('request', 'scripts', 'female', 'add a dry-run flag to mirror.py', instance=f_inst or 'seed')
    b.post('request', 'scripts', 'female', 'log teleports in the mirror loop', instance=f_inst or 'seed')
    tick(fdir, rt)
    tick(fdir, rt)   # settles the wake turns
    _demo_processes(fdir, ptable, s_inst, f_inst)
    reconcile(fdir)
    _ = t4
    return fdir


# made-up pids, above Linux's pid_max and far above what Windows hands out in practice
DEMO_PID = {'turn': 9100004, 'server': 9100008, 'bundler': 9100012, 'preview': 9100016, 'docs': 9100020,
            'mirror': 9100024, 'outside': 9100000}


def _demo_processes(fdir, ptable, s_inst, f_inst):
    """The recorded process table and the registrations / handles that point into it."""
    now = time.time()
    x = '.exe' if os.name == 'nt' else ''
    rows = [{'pid': DEMO_PID['mirror'], 'ppid': DEMO_PID['outside'], 'exe': 'python' + x, 'ctime': now - 2 * 3600}]
    reg = Registry(fdir)
    if s_inst:
        # the last turn of `scripts` has ended, but the dev server it launched (and that server's bundler) still run
        rec = reg.instances[s_inst]
        rec['handle'] = dict(rec.get('handle') or {}, pid=DEMO_PID['turn'])
        started = (rec.get('turn') or {}).get('started_t') or now
        rows += [{'pid': DEMO_PID['server'], 'ppid': DEMO_PID['turn'], 'exe': 'node' + x, 'ctime': started + 1},
                 {'pid': DEMO_PID['bundler'], 'ppid': DEMO_PID['server'], 'exe': 'esbuild' + x, 'ctime': started + 2}]
        reg.save()
    if f_inst:   # registered by the instance itself: `ab proc add --pid ... --label ... --cmd ...`
        add_proc(fdir, 'female', f_inst, DEMO_PID['preview'], 'route preview server on :8000',
                 cmd='python -m http.server 8000', now=now - 1500, ctime=now - 1500, exe='python' + x)
        rows.append({'pid': DEMO_PID['preview'], 'ppid': DEMO_PID['outside'], 'exe': 'python' + x, 'ctime': now - 1500})
    # an interactive session of `upkeep` registered a docs server, then went quiet (stale status): orphaned
    write_status(fdir, 'upkeep', 'sess-7f3a', 'idle', note='docs pass', now=now - 3 * 3600)
    add_proc(fdir, 'upkeep', 'sess-7f3a', DEMO_PID['docs'], 'docs live-reload server on :4000',
             cmd='python -m http.server 4000 -d site', now=now - 3.5 * 3600, ctime=now - 3.5 * 3600, exe='python' + x)
    rows.append({'pid': DEMO_PID['docs'], 'ppid': DEMO_PID['outside'], 'exe': 'python' + x, 'ctime': now - 3.5 * 3600})
    os.makedirs(os.path.dirname(ptable), exist_ok=True)
    with open(ptable, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(rows, fh, indent=1)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0].startswith('-'):
        print('usage: python -m brickyard.ui.demo <empty or new folder>', file=sys.stderr)
        return 2
    fdir = build_demo(argv[0])
    pp = demo_policy_path(fdir)
    print(f'demo family: {fdir}\nserve it (with the demo policy file, not your own):\n'
          f'  AB_GLOBAL_POLICY="{pp}" python -m brickyard.ui --family-dir "{fdir}"\n'
          f'optional, one daemon tick with the echo runtime:\n'
          f'  AB_GLOBAL_POLICY="{pp}" python -m brickyard.daemon --family-dir "{fdir}" tick')
    return 0


if __name__ == '__main__':
    sys.exit(main())
