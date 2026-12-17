"""R11547-1 (R11553, R11648, R11848): the host serves the family's code repository and its knowledge repository
to members as git remotes, under the console's public address (no port of its own), so a member needs no GitHub
account and is no collaborator of either repository.

    <console>/git/<family>/code        the family's code repository (code_repo)
    <console>/git/<family>/knowledge   its private knowledge repository (knowledge.knowledge_repo)

Who: the token of a member's executor (R16747; `member` is then a board_base.Worker), sent as a request header
(`http.<url>/git.extraHeader`, auth_env; never in the URL). A member's device token only fetches: an executor from
before machine tokens gets the new code with it. The owner has no use for it and is refused.

What a member sees: each member has a git namespace of their own in each repository (namespace(): refs/namespaces/
m-<name>/). It holds a copy of the host's base branch (refreshed on every fetch, refresh()) as its only branch and
HEAD, plus the card branches that member pushed and (R16255, policy `plan_branches`) the branch plan/<P> of each plan
they have an open or claimed card of (refresh_plans: what that card starts from). upload-pack advertises only those refs and, in the stateless
protocol v0 used here (GIT_PROTOCOL is not passed on), accepts only wants reachable from them: the host's other
branches, instance branches, the old development history (refs/dev/*) and other members' branches stay out of reach.

What a member may push: `refs/heads/ab/<id>` of a card their runner holds now (the pre-receive hook, hook_text(), given the
list in AB_GIT_ALLOW), no deletion; it lands in their namespace, never in the host's own branches. Their base copy
cannot be pushed. The merge train takes a delivered card branch from there (core / mergequeue); knowledge a member
pushes is merged by the host, never written to the knowledge repository's branch by the member.

The transfer runs in a `git http-backend` child process (CGI) per request, streamed from the console's request
thread outside the family lock, at most MAX_PROCS at once per console server (503 beyond; the server owns its
slots, R13206: a second server in the same process counts its own): a clone never holds up claims or hand-ins.
"""
import os
import re
import subprocess
import threading

from .board_base import runs_for
from .prompttext import shell_words, texts
from .winproc import quiet_kw

TEXT = texts(__file__)
PREFIX = '/git/'
WHICH = ('code', 'knowledge')
PATH_RE = re.compile(r'/git/([^/]+)/(code|knowledge)(?:\.git)?(/info/refs|/git-upload-pack|/git-receive-pack)')
SERVICES = ('git-upload-pack', 'git-receive-pack')
MAX_PROCS = 4
TIMEOUT_S = 3600            # one transfer at most this long; the child is killed after it
CHUNK = 1 << 16
ZERO = '0' * 40


def hook_text():
    return f"""#!/bin/sh
# brickyard gitserve (R11547-1): a member pushes only refs/heads/ab/<id> of a card their runner holds now
while read old new ref; do
  short=${{ref#refs/namespaces/*/refs/}}
  [ "$short" = "$ref" ] || ref="refs/$short"
  case " $AB_GIT_ALLOW " in
    *" $ref "*) ;;
    *) echo "{shell_words(TEXT('hook.not-held'), 'ref')}" >&2; exit 1;;
  esac
  case "$new" in
    0000000000000000000000000000000000000000) echo "{shell_words(TEXT('hook.delete'), 'ref')}" >&2; exit 1;;
  esac
done
exit 0
"""


class GitServeError(Exception):
    def __init__(self, msg, http=403):
        super().__init__(msg)
        self.http = http


# ------------------------------------------------------------------ the member's side
def remote_url(url, family, which):
    """-> the clone URL of the family's `which` repository (code | knowledge) on the host at `url`."""
    from urllib.parse import quote
    return f'{url.rstrip("/")}/git/{quote(family, safe="")}/{which}'


def auth_env(url, token, env=None):
    """-> an environment for a git process that talks to the host at `url`: the member token and the member marker
    as request headers for that host's /git only (git's own config, GIT_CONFIG_COUNT: nothing in the URL, nothing
    written to the clone's config), and no password prompt."""
    env = dict(os.environ if env is None else env)
    try:
        n = int(env.get('GIT_CONFIG_COUNT') or 0)
    except ValueError:
        n = 0
    key = f'http.{url.rstrip("/")}/git.extraHeader'
    for i, val in enumerate((f'Authorization: Bearer {token}', 'X-AB-Member: 1')):
        env[f'GIT_CONFIG_KEY_{n + i}'], env[f'GIT_CONFIG_VALUE_{n + i}'] = key, val
    env['GIT_CONFIG_COUNT'] = str(n + 2)
    env['GIT_TERMINAL_PROMPT'] = '0'
    return env


# ------------------------------------------------------------------ the host's side
def parse(path):
    """-> (family, code|knowledge, /info/refs|/git-upload-pack|/git-receive-pack) for a /git/ path, else None."""
    from urllib.parse import unquote
    m = PATH_RE.fullmatch(path)
    return (unquote(m.group(1)), m.group(2), m.group(3)) if m else None


def namespace(member):
    """-> the git namespace of a member (NAME_RE names): `m-` + the name, any '.' or '_' written as _2e / _5f, so
    every name is a valid ref component and two names never share one."""
    return 'm-' + re.sub(r'[^A-Za-z0-9-]', lambda m: '_%02x' % ord(m.group(0)), member)


def code_repo(fdir, family):
    """-> (repo, base) of the family's code repository: the one repository of its workloads' `worktrees`; with
    several, the workload named like the family, else the first by name. None without one."""
    from .daemon import worktrees
    from .daemon.policy import load_policy, read_policy_raw
    pol, raw = load_policy(fdir), read_policy_raw(fdir)
    raw = raw if isinstance(raw, dict) else {}
    allw = (pol or {}).get('worktrees') or raw.get('worktrees') or {}
    cfgs = {wl: worktrees.config(pol, raw, wl) for wl in sorted(allw) if isinstance(allw, dict)}
    cfgs = {wl: c for wl, c in cfgs.items() if c}
    if not cfgs:
        return None
    c = cfgs.get(family) or next(iter(cfgs.values()))
    return c['repo'], c['base']


def target(fdir, family, which):
    """-> (repo, base) the request is for; GitServeError(404) when the family has none."""
    from . import knowledge as kn
    if which == 'code':
        got = code_repo(fdir, family)
    else:
        repo = kn.knowledge_repo(fdir)
        got = (repo, kn.repo_branch(repo)) if repo else None
    if not got:
        raise GitServeError(f'the board {family} has no {which} repository', 404)
    return got


def _git(repo, *args, env=None):
    p = subprocess.run(['git', '-C', repo, *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=60, stdin=subprocess.DEVNULL, env=env, **quiet_kw())
    return p.returncode, (p.stdout or p.stderr).strip()


def refresh(repo, base, ns):
    """The member's namespace holds the host's base branch as it is now, and HEAD names it."""
    rc, sha = _git(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{base}^{{commit}}')
    if rc:
        raise GitServeError(f'the host repository has no branch {base}', 503)
    ref = f'refs/namespaces/{ns}/refs/heads/{base}'
    rc, out = _git(repo, 'update-ref', ref, sha)
    if rc == 0:
        rc, out = _git(repo, 'symbolic-ref', f'refs/namespaces/{ns}/HEAD', ref)
    if rc:
        raise GitServeError(f'could not show {base}: {out[-300:]}', 500)


def plan_ids(fdir, items_of, member):
    """R16255: -> the plans (memberwork.plan_finder) of the cards this member has open or claimed, when the family's
    policy `plan_branches` is on; else none, and the board is not read."""
    from .daemon.policy import load_policy
    from .memberwork import plan_finder
    pol = load_policy(fdir)
    if not pol.get('plan_branches'):
        return []
    items = items_of()
    plan = plan_finder(pol, items)
    got = {plan(i) for i, it in items.items() if it.get('state') in ('open', 'claimed')
           and member in (it.get('assignee'), it.get('member'))}
    return sorted(got - {None})


def refresh_plans(repo, ns, pids):
    """R16255: the member's namespace holds the branch plan/<P> of each plan in `pids` as the host has it now
    (their cards start from it), and no other plan's."""
    from . import plans
    top = f'refs/namespaces/{ns}/refs/heads/'
    want = {}
    for pid in pids:
        rc, sha = _git(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{plans.branch(pid)}^{{commit}}')
        if rc == 0:             # not made yet: no card of it was claimed
            want[top + plans.branch(pid)] = sha
    rc, out = _git(repo, 'for-each-ref', '--format=%(refname)', top + plans.PREFIX)
    for ref in out.split() if rc == 0 else ():
        if ref not in want:
            _git(repo, 'update-ref', '-d', ref)
    for ref, sha in want.items():
        rc, out = _git(repo, 'update-ref', ref, sha)
        if rc:
            raise GitServeError(f'could not show {ref[len(top):]}: {out[-300:]}', 500)


def held_refs(items, member):
    """-> the refs this caller may push: refs/heads/ab/<id> of every card it holds now. R16747: the machine's own
    cards, not another machine's of that person; a device token: only what its executor took before it had a token
    of its own (board_base.runs_for)."""
    return sorted(f'refs/heads/ab/{it["id"]}' for it in items.values()
                  if it.get('state') == 'claimed' and it.get('member') == member
                  and runs_for(it.get('instance'), member))


def hooks_dir(fdir):
    """-> the folder of the pre-receive hook the receive-pack child runs (core.hooksPath for that child only)."""
    d = os.path.join(fdir, '_runtime', 'gitserve-hooks')
    path, hook = os.path.join(d, 'pre-receive'), hook_text()
    try:
        with open(path, encoding='utf-8') as fh:
            same = fh.read() == hook
    except OSError:
        same = False
    if not same:
        os.makedirs(d, exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(hook)
        os.chmod(tmp, 0o755)
        os.replace(tmp, path)
    return d.replace('\\', '/')


def cgi_env(repo, ns, member, method, tail, query, headers, push_allow=None, hooks=None):
    """-> the environment of the `git http-backend` child for one request."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'HTTP_'))}
    config = [('http.uploadpack', 'true'), ('http.receivepack', 'true' if push_allow is not None else 'false'),
              ('uploadpack.allowAnySHA1InWant', 'false'), ('uploadpack.allowReachableSHA1InWant', 'false'),
              ('uploadpack.allowTipSHA1InWant', 'false'), ('receive.advertisePushOptions', 'false')]
    if hooks:
        config.append(('core.hooksPath', hooks))
    for i, (k, v) in enumerate(config):
        env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = k, v
    env.update(GIT_CONFIG_COUNT=str(len(config)), GIT_PROJECT_ROOT=repo, GIT_HTTP_EXPORT_ALL='1', GIT_NAMESPACE=ns,
               PATH_INFO=tail, QUERY_STRING=query or '', REQUEST_METHOD=method, REMOTE_USER=member,
               REMOTE_ADDR='127.0.0.1', GATEWAY_INTERFACE='CGI/1.1', SERVER_PROTOCOL='HTTP/1.1',
               AB_GIT_ALLOW=' '.join(push_allow or ()))
    if headers.get('Content-Type'):
        env['CONTENT_TYPE'] = headers['Content-Type']
    if headers.get('Content-Length') and not headers.get('Transfer-Encoding'):
        env['CONTENT_LENGTH'] = headers['Content-Length']
    if headers.get('Content-Encoding'):
        env['HTTP_CONTENT_ENCODING'] = headers['Content-Encoding']
    return env


def service_of(method, tail, query):
    """-> git-upload-pack | git-receive-pack, or GitServeError: only the smart protocol, never the dumb file
    reads (they would hand out any object of the repository)."""
    from urllib.parse import parse_qs
    if tail == '/info/refs':
        svc = (parse_qs(query or '').get('service') or [''])[0]
        if method != 'GET' or svc not in SERVICES:
            raise GitServeError('only git\'s smart HTTP protocol is served here (info/refs?service=...)', 403)
        return svc
    if method != 'POST':
        raise GitServeError(f'{tail} takes POST', 405)
    return tail[1:]


def _body_chunks(rfile, headers):
    """-> the request body as chunks: Content-Length or chunked (git sends a large push chunked)."""
    if (headers.get('Transfer-Encoding') or '').lower() == 'chunked':
        while True:
            line = rfile.readline(1024)
            size = int(line.split(b';', 1)[0].strip() or b'0', 16)
            if size == 0:
                while rfile.readline(1024) not in (b'\r\n', b'\n', b''):
                    pass
                return
            left = size
            while left:
                data = rfile.read(min(left, CHUNK))
                if not data:
                    return
                left -= len(data)
                yield data
            rfile.readline(1024)
        return
    left = int(headers.get('Content-Length') or 0)
    while left > 0:
        data = rfile.read(min(left, CHUNK))
        if not data:
            return
        left -= len(data)
        yield data


def slots():
    """-> the transfer slots of one console server (it keeps them as `git_slots`): MAX_PROCS at once."""
    return threading.BoundedSemaphore(MAX_PROCS)


def serve(h, fdir, family, which, tail, query, member, items_of, cooperate_on, slots):
    """One /git/ request from member `member` on handler `h` (BaseHTTPRequestHandler): checks, then the
    http-backend child streams the reply. `items_of()` -> the folded board (asked for a push, and for a fetch of the code with `plan_branches` on);
    `cooperate_on` = the board shares now (a fetch needs it; a push of a held card does not, like `done`);
    `slots` = the serving console's transfer slots (slots()). GitServeError before anything was sent; after that a
    failure only ends the connection."""
    svc = service_of(h.command, tail, query)
    repo, base = target(fdir, family, which)
    ns = namespace(member)
    allow = hooks = None
    if svc == 'git-receive-pack':
        from . import members, memberwork
        if which == 'code' and not members.settings(fdir, member)['can_code']:     # R16744; knowledge is always taken
            raise GitServeError(memberwork.no_code(), 403)
        allow = held_refs(items_of(), member)
        if not allow:
            raise GitServeError(TEXT('push.no-card', machine=getattr(member, 'machine', None)), 403)
        hooks = hooks_dir(fdir)
    elif not cooperate_on:
        raise GitServeError(TEXT('serve.off'), 403)
    if not slots.acquire(blocking=False):
        raise GitServeError(TEXT('serve.busy', n=MAX_PROCS), 503)
    try:
        if tail == '/info/refs' or svc == 'git-upload-pack':
            refresh(repo, base, ns)
            if which == 'code':
                refresh_plans(repo, ns, plan_ids(fdir, items_of, member))
        _run(h, cgi_env(repo, ns, member, h.command, tail, query, h.headers, allow, hooks))
    finally:
        slots.release()


def _run(h, env):
    p = subprocess.Popen(['git', 'http-backend'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env, **quiet_kw())
    timer = threading.Timer(TIMEOUT_S, p.kill)
    timer.daemon = True
    timer.start()

    def feed():
        try:
            if h.command == 'POST':
                for data in _body_chunks(h.rfile, h.headers):
                    p.stdin.write(data)
        except (OSError, ValueError):
            pass
        finally:
            try:
                p.stdin.close()
            except OSError:
                pass
    w = threading.Thread(target=feed, daemon=True)
    w.start()
    try:
        status, head = 200, []
        while True:
            line = p.stdout.readline()
            if not line or line in (b'\r\n', b'\n'):
                break
            k, _, v = line.decode('latin-1').partition(':')
            k, v = k.strip(), v.strip()
            if k.lower() == 'status':
                status = int(v.split()[0])
            elif k.lower() not in ('content-length', 'transfer-encoding', 'connection'):
                head.append((k, v))
        h.send_response(status)
        for k, v in head:
            h.send_header(k, v)
        h.send_header('Transfer-Encoding', 'chunked')
        h.end_headers()
        while True:
            data = p.stdout.read1(CHUNK) if hasattr(p.stdout, 'read1') else p.stdout.read(CHUNK)
            if not data:
                break
            h.wfile.write(b'%x\r\n%s\r\n' % (len(data), data))
        h.wfile.write(b'0\r\n\r\n')
        h.wfile.flush()
    except OSError:
        h.close_connection = True
        p.kill()
    finally:
        w.join(5)
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            p.kill()
        timer.cancel()
        if w.is_alive():
            h.close_connection = True
