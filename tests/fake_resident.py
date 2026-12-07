"""Fake resident agent for tests: a vendor-neutral line protocol (`EchoProtocol`) and, run as a script, the
child process that speaks it. Zero tokens; nothing else is started.

Child (stdin one JSON per line, stdout one JSON per line):
    in  {"op": "say", "text": T}                 one user message
    in  {"op": "answer", "id": Q}                the host's answer to an "ask"
    out {"ev": "ready", "pid": P}                once, at start
    out {"ev": "work", "turn": n}                progress
    out {"ev": "ask", "id": Q}                   needs an answer (text contains ASK) before it finishes
    out {"ev": "done", "turn": n, "text": "echo: T", "total": cumulative cost, "ctx": percent}
Text commands: CRASH (exit 3 mid-turn), SLOW <s> (sleep), HANG (never finishes), ENV (reply with
AB_INSTANCE, cwd and whether PYTHONPATH is set), BG (after `done`, an unsolicited extra turn costing 0.5),
JOBS / JOBS0 (before `done`, {"ev": "jobs", "jobs": 2 / 0}: background jobs left running).
On end of input it exits 0 (after `--exit-delay` seconds, for the graceful-stop tests).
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

    def __init__(self, python=None, exit_delay=0.0, crash_at_start=False, start_delay=0.0):
        self.python = python or sys.executable
        self.exit_delay = exit_delay
        self.crash_at_start = crash_at_start
        self.start_delay = start_delay

    def argv(self, instance_id, workdir, env, name=None, limits=None):
        a = [self.python, HERE, '--instance', instance_id, '--exit-delay', str(self.exit_delay),
             '--hook-url', 'http://127.0.0.1:{AB_RESIDENT_PORT}/hook']     # R9589: the supervisor fills it in
        if self.start_delay:
            a += ['--start-delay', str(self.start_delay)]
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
                         session=ev.get('session'))
                state['total'] = total
        return t


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--instance', required=True)
    p.add_argument('--exit-delay', type=float, default=0.0)
    p.add_argument('--crash-at-start', action='store_true')
    p.add_argument('--hook-url', default='')
    p.add_argument('--start-delay', type=float, default=0.0)   # a slow start: nothing reads stdin meanwhile
    a = p.parse_args()
    if a.crash_at_start:
        sys.exit(5)
    if a.start_delay:
        time.sleep(a.start_delay)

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
        if 'SLOW' in text:
            time.sleep(float(text.split('SLOW', 1)[1].split()[0]))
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
    if a.exit_delay:
        time.sleep(a.exit_delay)
    sys.exit(0)


if __name__ == '__main__':
    main()
