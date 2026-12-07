"""Fake agent: a scripted instance that drives the real `ab` CLI. Zero tokens.

usage: fake_agent.py --board DIR --as WORKLOAD --instance ID --scenario FILE|-

Scenario JSON: {"steps": [step, ...]}; each step is one of
  {"post": {"to": "scripts", "title": "...", "kind": "request", "after": "R1"}}
  {"claim": "R3" | "first_open", "lease": "1h"}
  {"done": "R3" | "held", "result": "..."}
  {"release": "R3"} {"read": "D4"} {"inbox": true} {"sleep": 0.2}
  {"exit": 9}   # crash: leave without releasing anything
Prints one JSON line per step: {"step": i, "rc": ..., "out": ...}.
"""
import argparse
import json
import os
import subprocess
import sys
import time

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src')


def ab(args, base, env=None):
    e = dict(os.environ, PYTHONPATH=SRC, **(env or {}))
    r = subprocess.run([sys.executable, '-m', 'brickyard'] + base + args,
                       capture_output=True, text=True, encoding='utf-8', env=e)
    return r.returncode, (r.stdout + r.stderr).strip()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--board', required=True)
    p.add_argument('--as', dest='wl', required=True)
    p.add_argument('--instance', required=True)
    p.add_argument('--scenario', required=True)
    a = p.parse_args()
    sc = json.load(sys.stdin if a.scenario == '-' else open(a.scenario, encoding='utf-8'))
    base = ['--board', a.board, '--as', a.wl, '--instance', a.instance]
    held = []
    for i, st in enumerate(sc['steps']):
        rc, out = 0, ''
        if 'post' in st:
            q = st['post']
            args = ['post', '--to', q['to'], '--title', q['title'], '--kind', q.get('kind', 'request')]
            if q.get('after'):
                args += ['--after', q['after']]
            rc, out = ab(args, base)
        elif 'claim' in st:
            target = st['claim']
            if target == 'first_open':
                rc, out = ab(['--json', 'list', '--mine', '--state', 'open'], base)
                opens = [x for x in json.loads(out or '[]') if x['kind'] in ('request', 'incident')] if rc == 0 else []
                target = opens[0]['id'] if opens else None
            if target:
                rc, out = ab(['claim', target, '--lease', st.get('lease', '4h')], base)
                if rc == 0:
                    held.append(target)
            else:
                rc, out = 1, 'nothing open'
        elif 'done' in st:
            target = held.pop(0) if st['done'] == 'held' and held else st['done']
            # R9789: the result goes in as a fields file
            path = os.path.join(os.path.dirname(os.path.abspath(a.board)), f'fields-{a.instance}-{i}.json')
            with open(path, 'w', encoding='utf-8') as fh:
                json.dump({'conclusion': '结论', 'explain': st.get('result', 'ok'),
                           'basis': [{'fact': 'none (a test)', 'from': 'none'}], 'knowledge': 'none'}, fh,
                          ensure_ascii=False)
            rc, out = ab(['done', target, '--fields-file', path], base)
        elif 'release' in st:
            rc, out = ab(['release', st['release']], base)
        elif 'read' in st:
            rc, out = ab(['read', st['read']], base)
        elif 'inbox' in st:
            rc, out = ab(['inbox'], base)
        elif 'sleep' in st:
            time.sleep(st['sleep'])
        elif 'exit' in st:
            print(json.dumps({'step': i, 'rc': st['exit'], 'out': 'crash'}), flush=True)
            os._exit(st['exit'])
        print(json.dumps({'step': i, 'rc': rc, 'out': out}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
