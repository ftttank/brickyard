"""Fake resident agent for tests: a vendor-neutral line protocol (`EchoProtocol`) and, run as a script, the
child process that speaks it. Zero tokens; nothing else is started.

Child (stdin one JSON per line, stdout one JSON per line):
    in  {"op": "say", "text": T}                 one user message
    in  {"op": "answer", "id": Q}                the host's answer to an "ask"
    out {"ev": "ready", "pid": P}                once, at start
    out {"ev": "work", "turn": n}                progress
    out {"ev": "ask", "id": Q}                   needs an answer (text contains ASK) before it finishes
    out {"ev": "done", "turn": n, "text": "echo: T", "total": cumulative cost, "ctx": percent}
Text commands: CRASH (exit 3 mid-turn), GATE <path> (wait until the file exists: the test releases the turn,
R11189), HANG (never finishes), ENV (reply with
AB_INSTANCE, cwd and whether PYTHONPATH is set), BG (after `done`, an unsolicited extra turn costing 0.5),
JOBS / JOBS0 (before `done`, {"ev": "jobs", "jobs": 2 / 0}: background jobs left running), REFUSED <t> (after
`done`, a turn of its own the plan limit refused, resetting at epoch t), NOTIFY (then three results that ran no
turn: num_turns 0, no cost, and a "marker" event), PAIDREFUSALS <t> (R13056, R7127's order: refused, a notice
that ran no turn but carries its subagent's cost, refused again, another such notice, then the "marker").
On end of input it exits 0 (after `--exit-delay` seconds, for the graceful-stop tests). `--start-gate <path>`:
a slow start that reads nothing from stdin until the file exists (R11189: the test releases it, no sleep).
"""
import json
import os
import sys
import time

HERE = os.path.abspath(__file__)
COST = 0.25


class EchoProtocol:
    name = 'echo'
    log_name = 'echo'

    def __init__(self, python=None, exit_delay=0.0, crash_at_start=False, start_gate=None):
        self.python = python or sys.executable
        self.exit_delay = exit_delay
        self.crash_at_start = crash_at_start
        self.start_gate = start_gate

    def argv(self, instance_id, workdir, env, name=None, limits=None):
        a = [self.python, HERE, '--instance', instance_id, '--exit-delay', str(self.exit_delay),
             '--hook-url', 'http://127.0.0.1:{AB_RESIDENT_PORT}/hook']     # R9589: the supervisor fills it in
        if self.start_gate:
            a += ['--start-gate', self.start_gate]
        if self.crash_at_start:
            a.append('--crash-at-start')
        return a

    def child_env(self, env):
        return dict(os.environ, **{k: str(v) for k, v in env.items()})

    def encode_user(self, text):
        return json.dumps({'op': 'say', 'text': text})

    def parse(self, line):
        try:
            o = json.loads(line)
        except ValueError:
            return []
        return [o] if isinstance(o, dict) else []

    def turn_ended(self, ev):
        return ev.get('ev') == 'done'

    def background_jobs(self, ev):
        return ev.get('jobs') if ev.get('ev') == 'jobs' else None

    def replies(self, ev):
        if ev.get('ev') == 'ask':
            return [json.dumps({'op': 'answer', 'id': ev['id']})]
        return []

    def hook(self, data):
        """R9589: the agent's hook, served by the supervisor: echoes the input; BOOM raises."""
        if data.get('tool_name') == 'BOOM':
            raise ValueError('boom')
        return {'hookSpecificOutput': {'additionalContext': f"seen {data.get('tool_name')}"}, 'pid': os.getpid()}

    def telemetry(self, events, state):
        t = {'ended': False, 'ok': None, 'session': None, 'cost_usd': None, 'context_pct': None, 'result': None}
        for ev in events:
            if ev.get('ev') == 'done':
                total = ev.get('total', 0.0)
                t.update(ended=True, ok=not ev.get('error'), error=ev.get('error'), result=ev.get('text'),
                         context_pct=ev.get('ctx'), cost_usd=round(total - state.get('total', 0.0), 6),
                         session=ev.get('session'), num_turns=ev.get('num_turns'),
                         plan_usage_pct=ev.get('plan_usage_pct'), plan_usage_resets_t=ev.get('plan_usage_resets_t'))
                state['total'] = total
        return t


def wait_for(path):
    """Until `path` exists (no deadline, R11189); nothing for an empty path."""
    while path and not os.path.exists(path):
        time.sleep(0.05)


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--instance', required=True)
    p.add_argument('--exit-delay', type=float, default=0.0)
    p.add_argument('--crash-at-start', action='store_true')
    p.add_argument('--hook-url', default='')
    p.add_argument('--start-gate', default='')    # a slow start: nothing reads stdin until this file exists
    a = p.parse_args()
    if a.crash_at_start:
        sys.exit(5)
    wait_for(a.start_gate)

    def out(**o):
        sys.stdout.write(json.dumps(o) + '\n')
        sys.stdout.flush()

    out(ev='ready', pid=os.getpid())
    turn, total = 0, 0.0
    pending = None
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            out(ev='bad_input', line=line[:80])
            continue
        if msg.get('op') == 'answer' and pending is not None:
            text = pending
            pending = None
            total += COST
            out(ev='done', turn=turn, text=f'answered: {text}', total=total, ctx=10.0 * turn, session=a.instance)
            continue
        if msg.get('op') != 'say':
            continue
        turn += 1
        text = msg['text']
        out(ev='work', turn=turn)
        if 'CRASH' in text:
            sys.exit(3)
        if 'HANG' in text:
            continue
        if 'GATE' in text:
            wait_for(text.split('GATE', 1)[1].split()[0])
        if 'ASK' in text:
            pending = text
            out(ev='ask', id=f'q{turn}')
            continue
        reply = f'echo: {text}'
        if 'ENV' in text:
            reply = json.dumps({'AB_INSTANCE': os.environ.get('AB_INSTANCE'), 'cwd': os.getcwd(),
                                'PYTHONPATH': os.environ.get('PYTHONPATH'), 'hook_url': a.hook_url})
        if 'JOBS' in text:   # the jobs it leaves running when the turn ends (JOBS0: none left)
            out(ev='jobs', jobs=0 if 'JOBS0' in text else 2)
        total += COST
        out(ev='done', turn=turn, text=reply, total=total, ctx=10.0 * turn, session=a.instance)
        if 'BG' in text:
            total += 0.5
            out(ev='work', turn=turn, background=True)
            out(ev='done', turn=turn, text='background finished', total=total, ctx=10.0 * turn, session=a.instance)
        if 'REFUSED' in text:   # R12554: a turn of its own the plan limit refused (resets at the number after it)
            resets = float(text.split('REFUSED', 1)[1].split()[0])
            out(ev='work', turn=turn, background=True)
            out(ev='done', turn=turn, text='', total=total, ctx=10.0 * turn, session=a.instance, num_turns=1,
                error="You've hit your 5-hour limit", plan_usage_pct=100.0, plan_usage_resets_t=resets)
        if 'NOTIFY' in text:   # R12552: per failed background agent, a result that ran no turn and cost nothing
            for _ in range(3):
                out(ev='done', turn=turn, text='', total=total, ctx=10.0 * turn, session=a.instance, num_turns=0)
            out(ev='marker', text='notified')
        if 'PAIDREFUSALS' in text:   # R13056: notices carrying the cut-off subagent's cost (0.110, 0.124 in R7127)
            resets = float(text.split('PAIDREFUSALS', 1)[1].split()[0])
            for paid in (0.11, 0.124):
                out(ev='work', turn=turn, background=True)
                out(ev='done', turn=turn, text='', total=total, ctx=10.0 * turn, session=a.instance, num_turns=1,
                    error="You've hit your 5-hour limit", plan_usage_pct=100.0, plan_usage_resets_t=resets)
                total += paid
                out(ev='done', turn=turn, text='', total=total, ctx=10.0 * turn, session=a.instance, num_turns=0)
            out(ev='marker', text='notified')
    if a.exit_delay:
        time.sleep(a.exit_delay)
    sys.exit(0)


if __name__ == '__main__':
    main()
