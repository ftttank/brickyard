"""Cost, tokens, limits and leaks, read from the raw stream-json logs of a run (README "Metrics")."""
import glob
import json
import os
import re

KINDS = ('inputTokens', 'outputTokens', 'cacheReadInputTokens', 'cacheCreationInputTokens')
# USD per million: input, output, cache read, cache write 5 min, cache write 1 h. Opus 5.6: checked against a logged
# result of 2026-12-27 ($0.9845 from its token counts).
PRICES = {'claude-opus-5-6': (4, 20, 0.2, 5, 8)}

# written by session.py as the first line of each process it starts for a session
PROCESS = {'type': 'bench', 'subtype': 'process'}


def events(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as fh:
            for line in fh:
                if line.startswith('{'):
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(o, dict):
                        yield o
    except OSError:
        return


def turn_files(d):
    fs = glob.glob(os.path.join(glob.escape(d), 'turn-*.jsonl'))
    return sorted((f for f in fs if re.search(r'turn-(\d+)\.jsonl$', f)),
                  key=lambda f: int(re.search(r'turn-(\d+)\.jsonl$', f).group(1)))


def _msg_usd(model, u):
    p = PRICES.get(model) or PRICES['claude-opus-5-6']
    cc = u.get('cache_creation') or {}
    h1 = cc.get('ephemeral_1h_input_tokens') or 0
    w = (u.get('cache_creation_input_tokens') or 0) - h1
    return ((u.get('input_tokens') or 0) * p[0] + (u.get('output_tokens') or 0) * p[1]
            + (u.get('cache_read_input_tokens') or 0) * p[2] + w * p[3] + h1 * p[4]) / 1e6


def session(d):
    """One session's folder -> {usd, usd_estimated, tokens, models, limit, five_hour}. `usd`: the last result's
    cumulative figure, added over the session's processes (PROCESS); `usd_estimated`: the messages after a process's
    last result, priced here (output is what the stream shows, so low)."""
    out = {'usd': 0.0, 'usd_estimated': 0.0, 'tokens': dict.fromkeys(KINDS, 0), 'models': [], 'limit': None,
           'five_hour': None}
    before = (0.0, dict.fromkeys(KINDS, 0))      # what the session's earlier processes reported
    fresh = False                                # no result of this process yet
    after, models = {}, set()
    for f in turn_files(d):
        for o in events(f):
            t = o.get('type')
            if o == PROCESS:
                out['usd_estimated'] += sum(after.values())
                before, after, fresh = (out['usd'], out['tokens']), {}, True
            elif t == 'result':
                if isinstance(o.get('total_cost_usd'), (int, float)):
                    usd = float(o['total_cost_usd'])
                    new = o.get('model_usage_since_last_result')
                    if fresh and new and usd - sum(m.get('costUSD') or 0 for m in new.values()) > 0.001:
                        before = (0.0, dict.fromkeys(KINDS, 0))      # this total holds the earlier ones already
                    fresh = False
                    mu = o.get('modelUsage') or {}
                    out['usd'] = before[0] + usd
                    out['tokens'] = {k: before[1][k] + sum(int(m.get(k) or 0) for m in mu.values()) for k in KINDS}
                    after = {}
            elif t == 'assistant':
                m = o.get('message') or {}
                if m.get('model') and m.get('model') != '<synthetic>' and m.get('usage'):
                    models.add(m['model'])
                    after[m.get('id')] = _msg_usd(m['model'], m['usage'])
            elif t == 'rate_limit_event':
                i = o.get('rate_limit_info') or {}
                w = (i.get('unifiedWindows') or {}).get('five_hour') or (i if i.get('rateLimitType') == 'five_hour'
                                                                         else {})
                if isinstance(w.get('utilization'), (int, float)):
                    u = float(w['utilization'])
                    out['five_hour'] = {'pct': u * 100 if u <= 1 else u, 'resets_t': w.get('resetsAt')}
                if i.get('status') == 'rejected':
                    out['limit'] = {'type': i.get('rateLimitType'), 'resets_t': i.get('resetsAt')}
    out['usd_estimated'] = round(out['usd_estimated'] + sum(after.values()), 6)
    out['models'] = sorted(models)
    return out


def total(dirs):
    """All sessions of a run -> their sum, the newest window reading, and whether one was refused by a limit."""
    out = {'usd': 0.0, 'usd_estimated': 0.0, 'tokens': dict.fromkeys(KINDS, 0), 'models': [], 'limit': None,
           'five_hour': None, 'sessions': 0}
    for d in dirs:
        s = session(d)
        out['sessions'] += 1
        out['usd'] += s['usd']
        out['usd_estimated'] += s['usd_estimated']
        for k in KINDS:
            out['tokens'][k] += s['tokens'][k]
        out['models'] = sorted(set(out['models']) | set(s['models']))
        out['limit'] = out['limit'] or s['limit']
        a, b = out['five_hour'], s['five_hour']
        if b and (not a or ((b['resets_t'] or 0), b['pct']) > ((a['resets_t'] or 0), a['pct'])):
            out['five_hour'] = b
    return out


KNOW = re.compile(r'knowledge[\\/]+([\w.-]+\.md)')


def entries_opened(dirs):
    """-> {folder of the session: names of the knowledge entries it opened} (a write alone is no opening)."""
    out = {}
    for d in dirs:
        for name, inp in tool_inputs([d]):
            if name in ('Read', 'Bash', 'PowerShell', 'Grep'):
                out.setdefault(d, set()).update(KNOW.findall(inp))
    return {d: s for d, s in out.items() if s}


def tool_inputs(dirs):
    for d in dirs:
        for f in turn_files(d):
            for o in events(f):
                c = (o.get('message') or {}).get('content') if o.get('type') == 'assistant' else None
                for b in c if isinstance(c, list) else []:
                    if isinstance(b, dict) and b.get('type') == 'tool_use':
                        yield b.get('name'), json.dumps(b.get('input') or {}, ensure_ascii=False)


def _norm(s):
    s = re.sub(r'[\\/]+', '/', s).lower()
    return re.sub(r'(^|[^a-z0-9:])/([a-z])/', r'\1\2:/', s)       # /c/Users -> c:/users


def leaks(dirs, forbidden, allowed=()):
    """Tool calls that name a folder a worker must not read -> [(tool, input)]. `allowed`: text that may stand there
    (the pinned `ab` command)."""
    bad = [_norm(p).rstrip('/') for p in forbidden]
    ok = [_norm(p) for p in allowed]
    out = []
    for name, inp in tool_inputs(dirs):
        t = _norm(inp)
        for a in ok:
            t = t.replace(a, '')
        if any(p in t for p in bad):
            out.append((name, inp[:300]))
    return out
