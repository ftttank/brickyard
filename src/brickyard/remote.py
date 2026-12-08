"""R9045-4: `ab` on a member's machine (remote mode; plan R9045, rule in knowledge shared-board-options).

A member's runner (R9045-3) starts each worker with AB_REMOTE = the path of a JSON file on the member's machine:

    {"url": "https://<host>", "family": "<family>", "token": "<member token>", "instance": "<runner instance>",
     "clone": "<the member's clone of the family's Code repo>", "worktree": "<the card's git worktree>"?,
     "knowledge": "<the member's clone of the family's knowledge repo>"?,
     "pull_s": <seconds the runner spent pulling the clone + making the worktree>?,
     "agent_t": <epoch seconds the runner started the agent>?}

`instance` is the runner's name for the claim (memberwork.INST_RE; the board records `m.<member>.<instance>`);
`worktree` only on a code card. The token sits in that file, not in the environment, so it does not reach every
child process's environment block or a process listing.

With AB_REMOTE set, `ab` never opens a local board folder: the board is on the owner's machine (only the queue,
claims and heartbeats are there). `ab show / post / done` go to the host's /api/member/* (memberwork); every
other board command is refused with what to do instead. Knowledge lives in its own repository (R11095-1, not
the code repo): it is read from `<knowledge>/knowledge`, the runner's clone of it (knowledge.home asks
remote_home), so `ab plan knowledge list|find|near`, the brief's knowledge hints (preclaim) and the knowledge
check of `ab done` all work on the member's knowledge clone; `ab plan knowledge near <id>` reads the card over
the API.

`ab done` runs the checks the CLI runs on the owner's machine that need only the card and the clone (conclusion,
records in the answer, retelling, knowledge entry named), then, on a code card, pushes the worktree's HEAD to
`ab/<id>` on the clone's origin (never master: a free private repo has no branch protection, R9061) and hands in
that branch and its sha (the merge queue fetches it, R9045-2). R11547-1: that origin is the host's git service
(brickyard.gitserve), which keeps the branch in the member's own namespace there.
"""
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request

from .winproc import quiet_kw

ENV = 'AB_REMOTE'
TIMEOUT_S = 30
NEEDS = ('url', 'family', 'token', 'instance')
# board commands that work here (the rest act on the owner's board folder or processes)
COMMANDS = ('show', 'post', 'done', 'whoami')


class RemoteError(Exception):
    """A refusal or failure of remote mode; `code` is the exit code (cli: 2 usage, 3 conflict, 4 refused, 5 host
    unreachable)."""

    def __init__(self, msg, code=4):
        super().__init__(msg)
        self.code = code


_CFG_MEMO = {}


def config(required=True):
    """-> the AB_REMOTE file's settings, or None when AB_REMOTE is unset. A broken file raises RemoteError (also
    with required=False: a member's worker must not fall back to reading local folders)."""
    path = os.environ.get(ENV)
    if not path:
        return None
    try:
        mt = os.path.getmtime(path)
    except OSError:
        raise RemoteError(f'{ENV}={path}: no such file (the runner writes it when it starts a worker)', 2)
    hit = _CFG_MEMO.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        with open(path, encoding='utf-8-sig') as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as e:
        raise RemoteError(f'{ENV}={path}: not a JSON object ({e})', 2)
    if not isinstance(cfg, dict):
        raise RemoteError(f'{ENV}={path}: not a JSON object', 2)
    missing = [k for k in NEEDS if not isinstance(cfg.get(k), str) or not cfg[k].strip()]
    if missing and required:
        raise RemoteError(f'{ENV}={path}: missing {", ".join(missing)}', 2)
    cfg = dict(cfg, url=str(cfg.get('url') or '').rstrip('/'))
    _CFG_MEMO[path] = (mt, cfg)
    return cfg


def remote_home():
    """-> the member's clone of the family's knowledge repository (the file's `knowledge`, posix; R11202) when it
    is a folder, else ''. knowledge.home asks this first, so every knowledge reader works on that clone. Knowledge
    no longer comes from the code clone (R11095-1: it is not in the code repository)."""
    try:
        cfg = config(required=False)
    except RemoteError:
        return ''
    h = (cfg or {}).get('knowledge')
    if not isinstance(h, str) or not h or not os.path.isdir(h):
        return ''
    return os.path.normpath(h).replace('\\', '/')


def call(cfg, path, body=None):
    """POST one /api/member/* call to the host -> its JSON reply. The host's refusal becomes RemoteError with its
    message; an unreachable host says so (exit 5)."""
    from .memberwork import API_VERSION
    data = json.dumps(dict(body or {}, api=API_VERSION, family=cfg['family']), ensure_ascii=False).encode('utf-8')
    headers = {'Content-Type': 'application/json', 'X-AB-UI': '1', 'X-AB-Member': '1',   # R9179: a member client
               'Authorization': 'Bearer ' + cfg['token']}
    headers.update(cfg.get('headers') or {})     # tests: the proxy header a tunnel adds
    req = urllib.request.Request(cfg['url'] + path, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=cfg.get('timeout') or TIMEOUT_S) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        with e:
            try:
                msg = json.loads(e.read() or b'{}').get('error') or e.reason
            except ValueError:
                msg = e.reason
        code = {400: 2, 401: 4, 403: 4, 404: 4, 409: 3}.get(e.code, 4)
        raise RemoteError(f'host board ({cfg["url"]}) refused {path}: {e.code} {msg}', code) from None
    except (urllib.error.URLError, OSError) as e:
        why = getattr(e, 'reason', None) or e
        raise RemoteError(f'cannot reach the host board at {cfg["url"]} ({why}): the owner\'s machine may be off '
                          'or its Funnel closed; try again later', 5) from None


def fetch(cfg, item_id):
    """-> /api/member/show of one card: {'id', 'text', 'item'}."""
    return call(cfg, '/api/member/show', {'id': item_id})


def plan_key(cfg):
    """The `plan_dir` the knowledge readers are given on a member's machine: the clone (knowledge.home goes to
    remote_home whatever it is given; the clone keeps paths in messages the member's own)."""
    return (cfg.get('clone') or '.').replace('\\', '/')


def preclaim(cfg, item_id):
    """-> {'id', 'lines', 'hints', 'more'} for a worker's start brief (daemon.briefs.start_brief preclaim=): the
    card as the host prints it, and the knowledge hints matched on the member's machine against its clone."""
    from . import knowhints
    got = fetch(cfg, item_id)
    it = got['item']
    try:
        strong, more = knowhints.related(plan_key(cfg), it, items={it['id']: it})
    except Exception:
        strong, more = [], []
    return {'id': got['id'], 'lines': got['text'].split('\n'), 'hints': strong, 'more': more}


# ---------------------------------------------------------------------------------------------- the commands
def _split_globals(argv):
    """Drop the global options a brief's command line carries (--board/--as/--instance take a value; --json)."""
    out, i, js = [], 0, False
    while i < len(argv):
        x = argv[i]
        if x in ('--board', '--as', '--instance') and not out:
            i += 2
            continue
        if x == '--json' and not out:
            js = True
            i += 1
            continue
        out.append(x)
        i += 1
    return out, js


def _parser():
    import argparse
    from .board import KINDS
    p = argparse.ArgumentParser(prog='ab (member machine)')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('whoami')
    s = sub.add_parser('show')
    s.add_argument('id')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('post')
    s.add_argument('--to', required=True)
    s.add_argument('--kind', default='request', choices=list(KINDS))
    s.add_argument('--title', required=True)
    s.add_argument('--body', default='')
    s.add_argument('--body-file')
    s.add_argument('--after', default='')
    s.add_argument('--ref', action='append', default=[])
    s.add_argument('--option', action='append', default=[])
    s.add_argument('--recommend')
    s.add_argument('--parent')
    s = sub.add_parser('done')
    s.add_argument('id')
    s.add_argument('--fields-file', required=True)
    return p


def main(argv):
    """`ab ...` with AB_REMOTE set -> exit code."""
    import sys
    try:
        cfg = config()
        args, js = _split_globals(argv)
        if not args or args[0] not in COMMANDS:
            what = args[0] if args else '(none)'
            raise RemoteError(f'`ab {what}` is not available on a member\'s machine: the board is on the owner\'s '
                              f'machine; here `ab {"|".join(COMMANDS)}` reach it over its API and `ab plan '
                              'knowledge` reads your clone. To hand on part of the work, `ab post --parent <id>`; '
                              'to wait for something, say so in your `ab done` explain', 2)
        a = _parser().parse_args(args)
        return _run(cfg, a, js or getattr(a, 'json', False))
    except RemoteError as e:
        print(f'ab: {e}', file=sys.stderr)
        return e.code


def _run(cfg, a, js):
    if a.cmd == 'whoami':
        print(json.dumps({'remote': cfg['url'], 'family': cfg['family'], 'instance': cfg['instance'],
                          'clone': cfg.get('clone'), 'knowledge': cfg.get('knowledge'),
                          'worktree': cfg.get('worktree')}, ensure_ascii=False))
        return 0
    if a.cmd == 'show':
        got = fetch(cfg, a.id)
        print(json.dumps(got['item'], ensure_ascii=False) if js else got['text'])
        return 0
    if a.cmd == 'post':
        from .board import parse_option, BoardError
        body = a.body
        if a.body_file:
            with open(a.body_file, encoding='utf-8') as fh:
                body = fh.read()
        try:
            options = [parse_option(o) for o in a.option]
        except BoardError as e:
            raise RemoteError(str(e), 2)
        res = call(cfg, '/api/member/post', {
            'instance': cfg['instance'], 'kind': a.kind, 'to': a.to, 'title': a.title, 'body': body,
            'parent': a.parent, 'refs': list(a.ref), 'after': [x for x in a.after.split(',') if x],
            'options': options, 'recommend': a.recommend})
        print(json.dumps(res, ensure_ascii=False) if js else res['id'])
        return 0
    return done(cfg, a.id, a.fields_file, js)


def _checks(cfg, item_id, path):
    """The `ab done` checks that need only the card and the clone -> the fields (norm_fields) to hand in."""
    from . import result_schema
    from .board_text import (body_repeats_problem, conclusion_problem, knowledge_missing, norm_fields,
                             records_in_answer)
    try:
        data = result_schema.read(path)
    except ValueError as e:
        raise RemoteError(f'not done: --fields-file: {e}', 2)
    bad = result_schema.validate(data)
    if bad:
        raise RemoteError(f'not done: {bad[0][0]} {bad[0][1]} (R9109-2)', 2)
    f = norm_fields(data)
    for k in ('conclusion', 'explain', 'changes', 'recheck', 'knowledge'):
        f[k] = f[k].strip()
    f['recheck'], f['knowledge'] = ' '.join(f['recheck'].split()), ' '.join(f['knowledge'].split())
    why = conclusion_problem(f['conclusion'])
    if why:
        raise RemoteError(f'not done: conclusion {why} (R6927)', 2)
    it = fetch(cfg, item_id)['item']
    labels, names = records_in_answer(f['conclusion'] + '\n' + f['explain'], it)
    if labels:
        raise RemoteError('not done: explain has a line labelled ' + ' / '.join(labels) + ': put that text in its '
                          'own field, without the label (R6802)', 2)
    if names:
        raise RemoteError(f'not done: explain names {len(names)} thing(s) that only someone who has read the code '
                          'can place: ' + ', '.join(names[:8]) + ' (R6802): they go in basis[].from or changes', 2)
    why = body_repeats_problem(f['conclusion'], f['explain'], f['checklist'])
    if why:
        raise RemoteError(f'not done: explain {why} (R8590)', 2)
    if remote_home():       # knowledge_missing reads <family>/knowledge: the clone stands in for the family
        kd = knowledge_missing(os.path.join(plan_key(cfg), '_board'), f['knowledge'])
        if kd:
            raise RemoteError(f'not done: knowledge names no entry under {kd} (your clone); "none" when the item '
                              'taught nothing new (R1025)', 2)
    return f


def _git(wt, *args, env=None):
    r = subprocess.run(['git', '-C', wt, *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=300, env=env, **quiet_kw())
    if r.returncode:
        raise RemoteError(f'git {" ".join(args)} in {wt}: {(r.stderr or r.stdout).strip()[:400]}', 4)
    return r.stdout.strip()


def delivery(cfg, item_id):
    """On a code card (config `worktree`): push the worktree's HEAD to `ab/<id>` on its origin -> (branch, sha);
    (None, None) when there is no worktree or no commit past the origin's master. Uncommitted changes refuse
    (they would be left behind). Never pushes master."""
    wt = cfg.get('worktree')
    if not wt:
        return None, None
    if _git(wt, 'status', '--porcelain', '--untracked-files=no'):
        raise RemoteError(f'not done: {wt} has uncommitted changes: commit them (`R{item_id[1:]}: ...`) first', 4)
    sha = _git(wt, 'rev-parse', 'HEAD')
    base = cfg.get('base') or 'origin/HEAD'     # R11349: the remote's default branch (main or master)
    if not _git(wt, 'rev-list', '--max-count=1', f'{base}..HEAD'):
        return None, None
    branch = f'ab/{item_id}'
    if not re.fullmatch(r'ab/[A-Z]\d+', branch):
        raise RemoteError(f'bad card id {item_id}', 2)
    from .gitserve import auth_env     # R11547-1: origin is the host's git service; the token goes as a header
    _git(wt, 'push', '--force-with-lease', 'origin', f'HEAD:refs/heads/{branch}', env=auth_env(cfg['url'], cfg['token']))
    return branch, sha


def knowledge_delivery(cfg, item_id):
    """R12075: the card's knowledge worktree (config `knowledge` on branch ab/<id>, `knowledge_base` its start; the
    runner made it) -> the sha pushed to ab/<id> of the host's knowledge repository, None when the card wrote no
    knowledge. What the agent left uncommitted there is committed for it (as the host does at done, R11131-1).
    The host takes it into the knowledge repository; the member never writes its branch."""
    kwt, kbase = cfg.get('knowledge'), cfg.get('knowledge_base')
    if not (kwt and kbase and re.fullmatch(r'[A-Z]\d+', item_id)):
        return None
    if _git(kwt, 'status', '--porcelain'):
        _git(kwt, 'add', '-A')
        _git(kwt, 'commit', '-q', '-m', f'{item_id}: knowledge left uncommitted at done, committed by ab done')
    if not _git(kwt, 'rev-list', '--max-count=1', f'{kbase}..HEAD'):
        return None
    from .gitserve import auth_env
    # --force: ab/<id> is this member's own ref in their namespace on the host, rewritten only by this card's runs
    _git(kwt, 'push', '--force', 'origin', f'HEAD:refs/heads/ab/{item_id}', env=auth_env(cfg['url'], cfg['token']))
    return _git(kwt, 'rev-parse', 'HEAD')


def done(cfg, item_id, path, js=False):
    item_id = item_id.strip().upper()
    t0 = time.time()
    f = _checks(cfg, item_id, path)
    t1 = time.time()
    branch, sha = delivery(cfg, item_id)
    ksha = knowledge_delivery(cfg, item_id)
    # R10241-4: the member card's segments (the runner put pull_s and agent_t in the AB_REMOTE file)
    timing = {'checks_s': round(t1 - t0, 1), 'push_s': round(time.time() - t1, 1)}
    if isinstance(cfg.get('pull_s'), (int, float)):
        timing['pull_s'] = cfg['pull_s']
    if isinstance(cfg.get('agent_t'), (int, float)):
        timing['agent_s'] = round(max(0.0, t0 - cfg['agent_t']), 1)
    body = {'id': item_id, 'instance': cfg['instance'], 'fields': f, 'timing': timing}
    if branch:
        body.update(branch=branch, commit=sha)
    if ksha:
        body['knowledge_delivery'] = {'branch': f'ab/{item_id}', 'commit': ksha}
    res = call(cfg, '/api/member/done', body)
    took = {'taken': 'the host merges it into the knowledge repository when the card takes effect',
            'conflict': 'it conflicts with what the host had for this card: the host posted a card to merge it'}
    print(json.dumps(res, ensure_ascii=False) if js else
          f'done {item_id}' + (f' (delivered {branch} at {sha[:10]}: the host\'s merge queue fetches it)'
                               if branch else '')
          + (f' (knowledge {ksha[:10]}: {took.get(res.get("knowledge_delivery"), res.get("knowledge_delivery"))})' if ksha else ''))
    return 0
