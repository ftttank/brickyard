"""Members of a shared board (R8369, step 1 of R8195/R8202): one token per person, and the family's coordinator address.

A board stays on its owner's host (R8173/R8187). Others reach the owner's console through a tunnel (Tailscale
Funnel, R8202); such a request is "remote" (ui/server.is_remote) and must carry `Authorization: Bearer <token>`
of a member of the family it asks about. The owner on the host itself (loopback, no proxy headers) needs none.

Files (under `_runtime/`, never in git):
- `_runtime/members.json`: {"members": [{"name", "sha256", "created", "revoked"?}]}. Only the token's SHA-256 is
  kept; the token itself is printed once by `add`. A revoked member stays listed (who sent what stays readable).
- `_runtime/coordinator.json`: this family's coordinator address on this terminal:
  {"public_url": …} on the owner's host = the address members use (what `register` will publish, step 4);
  {"url": …, "token": …} on a member's terminal = the owner's console and this person's token (the runner of
  step 2 reads it). Neither = local (the default: board and daemon on this machine).

CLI: python -m brickyard.members --family-dir <dir> add <name> | list | revoke <name>
     | coordinator [show | public <url> | join <url> <token> | local]
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time

from .lock import FileLock

NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,39}')
TOKEN_PREFIX = 'abm_'


class MemberError(Exception):
    def __init__(self, msg, http=400):
        super().__init__(msg)
        self.http = http   # the console's reply code for it


def _runtime(fdir):
    return os.path.join(os.path.abspath(fdir), '_runtime')


def members_path(fdir):
    return os.path.join(_runtime(fdir), 'members.json')


def coordinator_path(fdir):
    return os.path.join(_runtime(fdir), 'coordinator.json')


def _read(path, default):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else default
    except (OSError, ValueError):
        return default


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _rows(fdir):
    rows = _read(members_path(fdir), {}).get('members')
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def listing(fdir):
    """-> [{name, created, revoked}] (no hashes)."""
    return [{'name': r.get('name'), 'created': r.get('created'), 'revoked': r.get('revoked')} for r in _rows(fdir)]


def add(fdir, name, now=None):
    """A new member; -> the token (shown only now). A name already active is refused (revoke it first)."""
    _check_name(name)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    path = members_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        rows = _rows(fdir)
        if any(r.get('name') == name and not r.get('revoked') for r in rows):
            raise MemberError(f'{name} is already a member (revoke first to issue a new token)')
        rows.append({'name': name, 'sha256': _hash(token), 'created': now or time.time()})
        _write(path, {'members': rows})
    return token


def revoke(fdir, name, now=None):
    """Revoke a member's active token; -> True when one was revoked."""
    path = members_path(fdir)
    with FileLock(path + '.lock'):
        rows = _rows(fdir)
        hit = False
        for r in rows:
            if r.get('name') == name and not r.get('revoked'):
                r['revoked'] = now or time.time()
                hit = True
        if hit:
            _write(path, {'members': rows})
    return hit


def check(fdir, token):
    """-> the member name whose active token this is, else None (constant-time compare per row)."""
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    h = _hash(token)
    found = None
    for r in _rows(fdir):
        if hmac.compare_digest(str(r.get('sha256') or ''), h) and not r.get('revoked'):
            found = r.get('name')
    return found


def bearer(header):
    """`Authorization` header value -> the token, or None."""
    parts = (header or '').strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == 'bearer':
        return parts[1].strip() or None
    return None


# ------------------------------------------------------------------ coordinator address
def coordinator(fdir):
    """-> {'mode': 'local'|'remote', 'url', 'token', 'public_url'} for this family on this terminal.
    remote = this terminal is a member of a board served elsewhere (url + token)."""
    c = _read(coordinator_path(fdir), {})
    url, token = c.get('url') or None, c.get('token') or None
    return {'mode': 'remote' if url and token else 'local', 'url': url, 'token': token,
            'public_url': c.get('public_url') or None}


def _check_url(url):
    if not re.fullmatch(r'https?://[^\s/]+(/\S*)?', url or ''):
        raise MemberError(f'not an http(s) URL: {url!r}')
    return url.rstrip('/')


def set_public(fdir, url):
    c = _read(coordinator_path(fdir), {})
    c['public_url'] = _check_url(url)
    _write(coordinator_path(fdir), c)


def join(fdir, url, token):
    if not (token or '').startswith(TOKEN_PREFIX):
        raise MemberError('token must be one printed by `add` on the owner\'s host')
    url = _check_url(url)
    if not url.startswith('https://') and not re.match(r'http://(127\.0\.0\.1|localhost)(:|/|$)', url):
        raise MemberError('a remote coordinator must be https:// (the token travels in every request)')
    c = _read(coordinator_path(fdir), {})
    c.update(url=url, token=token)
    _write(coordinator_path(fdir), c)


def local(fdir):
    c = _read(coordinator_path(fdir), {})
    c.pop('url', None)
    c.pop('token', None)
    _write(coordinator_path(fdir), c)


# ------------------------------------------------------------------ Cooperate (R8635-1, plan R8524)
# The owner turns sharing on in the console; that issues an 8-character code. Someone who has the code applies
# (code + name + a secret credential of their own) through the public address; the owner approves or rejects;
# the applicant then claims its member token with the same credential, once. No registry (R8195's Cloudflare
# step is not needed): the address is this fixed Tailscale Funnel name, and the code names the family.
#   _runtime/cooperate.json: {"enabled", "code", "requests": [{"id", "name", "sha256" (of the credential),
#                              "created", "state": pending|approved|rejected|claimed, "decided"?}]}
PUBLIC_URL = 'https://ftttank.taile0c8dd.ts.net'
CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'   # no 0/O, 1/I/L: read aloud or typed from a chat
CODE_LEN = 8
MAX_PENDING = 20
KEEP_DECIDED = 100      # rejected / claimed requests kept (newest), so a late claim still gets its answer
CRED_MIN, CRED_MAX = 16, 200
FUNNEL_TTL = 30.0       # seconds a `tailscale funnel status` answer is reused (it is a subprocess)
_funnel_cache = {}


def cooperate_path(fdir):
    return os.path.join(_runtime(fdir), 'cooperate.json')


def _coop(fdir):
    c = _read(cooperate_path(fdir), {})
    reqs = c.get('requests')
    c['requests'] = [r for r in reqs if isinstance(r, dict)] if isinstance(reqs, list) else []
    c['enabled'] = bool(c.get('enabled'))
    return c


def _new_code():
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def _norm_code(code):
    return re.sub(r'[\s-]', '', str(code or '')).upper()


def _coop_update(fdir, fn):
    """Run fn(cooperate dict) under the file lock and save it; -> fn's result."""
    path = cooperate_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        c = _coop(fdir)
        res = fn(c)
        done = [r for r in c['requests'] if r.get('state') in ('rejected', 'claimed')]
        if len(done) > KEEP_DECIDED:
            drop = {id(r) for r in sorted(done, key=lambda r: r.get('decided') or 0)[:len(done) - KEEP_DECIDED]}
            c['requests'] = [r for r in c['requests'] if id(r) not in drop]
        _write(path, c)
    return res


def enable(fdir):
    """Sharing on; issues a code when there is none. -> the code."""
    def fn(c):
        c['enabled'] = True
        c['code'] = c.get('code') or _new_code()
        return c['code']
    return _coop_update(fdir, fn)


def disable(fdir):
    """Sharing off: the code is dropped (a new one is issued on the next enable); pending requests stay for the
    owner to decide, and approved ones can still claim. Members keep their tokens (revoke them one by one)."""
    def fn(c):
        c['enabled'] = False
        c.pop('code', None)
    _coop_update(fdir, fn)


def request_switch(fdir, op, now=None):
    """R9104-1: the console only records the wish to turn Cooperate on / off; the daemon carries it out in its merge
    lock (core.cooperate_switch: push / sync the code first) and then calls finish_switch. Asking for the state it
    is already in drops a pending request the other way."""
    if op not in ('enable', 'disable'):
        raise MemberError('op must be enable or disable')

    def fn(c):
        if c['enabled'] == (op == 'enable'):
            c.pop('switch', None)
        else:
            c['switch'] = {'op': op, 't': now or time.time()}
    _coop_update(fdir, fn)


def switch_pending(fdir):
    """-> 'enable' / 'disable' while such a request waits for the daemon, else None."""
    sw = _coop(fdir).get('switch')
    return sw.get('op') if isinstance(sw, dict) and sw.get('op') in ('enable', 'disable') else None


def finish_switch(fdir, op, ok, message, now=None, **extra):
    """R9104-1: the daemon's answer to a switch request: ok -> the switch is turned (enable / disable above);
    either way the outcome is kept in `last_switch` for the console. A request made meanwhile the other way stays."""
    if ok:
        (enable if op == 'enable' else disable)(fdir)

    def fn(c):
        sw = c.get('switch')
        if isinstance(sw, dict) and sw.get('op') == op:
            c.pop('switch')
        c['last_switch'] = dict(extra, op=op, ok=bool(ok), message=str(message or ''), t=now or time.time())
    _coop_update(fdir, fn)


def regen(fdir):
    """A new code for an enabled family (the old one stops working). -> the code."""
    def fn(c):
        if not c['enabled']:
            raise MemberError('cooperate is off: turn it on first')
        c['code'] = _new_code()
        return c['code']
    return _coop_update(fdir, fn)


def code_matches(fdir, code):
    c = _coop(fdir)
    return bool(c['enabled'] and c.get('code') and hmac.compare_digest(str(c['code']), _norm_code(code)))


def _check_name(name):
    if not NAME_RE.fullmatch(name or ''):
        raise MemberError(f'member name {name!r}: letters, digits, . _ - (at most 40)')
    if name.lower() in ('user', 'daemon'):
        raise MemberError(f'{name!r} is reserved')


def apply(fdir, code, name, credential=None, now=None):
    """A request to join, sent without a token. -> {'id', 'credential'?} ('credential' only when the server made
    it, i.e. none was sent: the applicant must keep it to claim). Refused: wrong code / sharing off, a bad or taken
    name, more than MAX_PENDING pending, a credential that is too short or already used."""
    if not code_matches(fdir, code):
        raise MemberError('wrong code, or cooperate is off on that board', 403)
    _check_name(name)
    made = None
    if credential is None:
        credential = made = secrets.token_urlsafe(32)
    if not isinstance(credential, str) or not CRED_MIN <= len(credential) <= CRED_MAX:
        raise MemberError(f'credential: a secret string of {CRED_MIN}..{CRED_MAX} characters')
    h = _hash(credential)

    def fn(c):
        if not (c['enabled'] and c.get('code') and hmac.compare_digest(str(c['code']), _norm_code(code))):
            raise MemberError('wrong code, or cooperate is off on that board', 403)
        live = [r for r in c['requests'] if r.get('state') in ('pending', 'approved')]
        if any(r.get('sha256') == h for r in c['requests']):
            raise MemberError('that credential was already used: make a new one', 409)
        if any(r.get('name', '').lower() == name.lower() for r in live) or \
                any(m['name'].lower() == name.lower() and not m['revoked'] for m in listing(fdir)):
            raise MemberError(f'the name {name} is taken on that board: pick another', 409)
        if sum(r.get('state') == 'pending' for r in live) >= MAX_PENDING:
            raise MemberError('too many requests are waiting on that board: try again later', 429)
        rid = secrets.token_hex(6)
        c['requests'].append({'id': rid, 'name': name, 'sha256': h, 'created': now or time.time(),
                              'state': 'pending'})
        return rid
    rid = _coop_update(fdir, fn)
    return dict({'id': rid}, **({'credential': made} if made else {}))


def decide(fdir, rid, approve_it, now=None):
    """The owner approves or rejects a pending request. -> its name."""
    def fn(c):
        r = next((r for r in c['requests'] if r.get('id') == rid), None)
        if r is None or r.get('state') != 'pending':
            raise MemberError(f'no pending request {rid}', 404)
        if approve_it and any(m['name'] == r['name'] and not m['revoked'] for m in listing(fdir)):
            raise MemberError(f'{r["name"]} is already a member: reject this one or revoke that member first')
        r['state'] = 'approved' if approve_it else 'rejected'
        r['decided'] = now or time.time()
        return r['name']
    return _coop_update(fdir, fn)


def find_credential(fdir, credential):
    """-> True when some request on this family carries this credential (any state)."""
    if not isinstance(credential, str) or not credential:
        return False
    h = _hash(credential)
    return any(hmac.compare_digest(str(r.get('sha256') or ''), h) for r in _coop(fdir)['requests'])


def claim(fdir, credential, now=None):
    """The applicant asks how its request stands. -> {'state': pending|rejected|claimed|unknown, 'name'?} or,
    the first time after approval, {'state': 'approved', 'name', 'token'}: the member is added now and the token
    is given only in this one answer (only its hash is kept)."""
    if not isinstance(credential, str) or not credential:
        return {'state': 'unknown'}
    h = _hash(credential)

    def fn(c):
        r = next((r for r in c['requests'] if hmac.compare_digest(str(r.get('sha256') or ''), h)), None)
        if r is None:
            return {'state': 'unknown'}
        if r.get('state') != 'approved':
            return {'state': r.get('state'), 'name': r.get('name')}
        token = add(fdir, r['name'], now)
        r['state'] = 'claimed'
        r['claimed'] = now or time.time()
        return {'state': 'approved', 'name': r['name'], 'token': token}
    return _coop_update(fdir, fn)


def _tailscale_exe():
    import shutil
    exe = shutil.which('tailscale')
    if exe:
        return exe
    for p in (r'C:\Program Files\Tailscale\tailscale.exe', '/Applications/Tailscale.app/Contents/MacOS/Tailscale'):
        if os.path.isfile(p):
            return p
    return None


def funnel_status(now=None):
    """-> {'state': 'on'|'off'|'unknown', 'detail'}: is Tailscale Funnel serving this host publicly. Read-only
    (`tailscale funnel status --json`); the console never turns it on (R8514). No tailscale / an error = unknown."""
    now = time.monotonic() if now is None else now
    hit = _funnel_cache.get('v')
    if hit and now - hit[0] < FUNNEL_TTL:
        return hit[1]
    exe = _tailscale_exe()
    if not exe:
        out = {'state': 'unknown', 'detail': 'tailscale is not installed on this machine'}
    else:
        import subprocess
        try:
            p = subprocess.run([exe, 'funnel', 'status', '--json'], capture_output=True, text=True, timeout=8,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            data = json.loads(p.stdout or 'null') if p.returncode == 0 else None
            if not isinstance(data, dict):
                out = {'state': 'unknown', 'detail': (p.stderr or p.stdout or '').strip()[:200] or 'no answer'}
            else:
                on = [k for k, v in (data.get('AllowFunnel') or {}).items() if v]
                out = {'state': 'on', 'detail': ', '.join(on)} if on else {'state': 'off', 'detail': ''}
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            out = {'state': 'unknown', 'detail': f'{type(e).__name__}: {e}'[:200]}
    out['command'] = 'tailscale funnel --bg <console port>'
    _funnel_cache['v'] = (now, out)
    return out


def cooperate_status(fdir):
    """The owner's view: switch, code, address, pending / approved-not-claimed requests and members (no hashes,
    no tokens), Funnel state."""
    c = _coop(fdir)

    def row(r):
        return {k: r.get(k) for k in ('id', 'name', 'created', 'decided')}
    return {'enabled': c['enabled'], 'code': c.get('code') if c['enabled'] else None, 'public_url': PUBLIC_URL,
            'switching': switch_pending(fdir), 'last_switch': c.get('last_switch'),      # R9104-1
            'pending': [row(r) for r in c['requests'] if r.get('state') == 'pending'],
            'approved': [row(r) for r in c['requests'] if r.get('state') == 'approved'],
            'members': listing(fdir), 'funnel': funnel_status(), 'max_pending': MAX_PENDING}


def cooperate_brief(fdir):
    """R8635-2: what /api/state carries for the owner's ⚙ red dot: {'enabled', 'pending' (count)}; one small file
    read, no tailscale call (cooperate.json sits in _runtime/, so the state cache sees it change)."""
    c = _coop(fdir)
    return {'enabled': c['enabled'], 'pending': sum(r.get('state') == 'pending' for r in c['requests']),
            'switching': switch_pending(fdir)}          # R9104-1: the page redraws the section while it is set


def cooperate_op(fdir, op, rid=None, name=None, now=None):
    """POST /api/cooperate: enable | disable (R9104-1: a request the daemon carries out) | regen | approve | reject
    (id) | revoke (name). -> the new status."""
    if op in ('enable', 'disable'):
        request_switch(fdir, op, now)
    elif op == 'regen':
        regen(fdir)
    elif op in ('approve', 'reject'):
        decide(fdir, rid or '', op == 'approve', now)
    elif op == 'revoke':
        if not revoke(fdir, name or '', now):
            raise MemberError(f'no active member {name}')
    else:
        raise MemberError('op must be enable, disable, regen, approve, reject or revoke')
    return cooperate_status(fdir)


# ------------------------------------------------------------------ joining another board (R8635-3, plan R8524)
# The applicant's side of Cooperate, run by the applicant's own console (owner-only there: never remote). The
# console makes a credential, sends code + name + credential to the host's public address (/api/join/apply),
# keeps the credential, and asks /api/join/claim now and then until the host decides. On approval the token
# goes into this family's coordinator record (join() above), and the page shows an "Open shared board" link.
#   coordinator.json "joining": {"url", "name", "credential", "family" (on the host), "id", "created",
#                                "state": pending|joined|rejected|unknown|lost, "error"?}
# The credential is the applicant's own secret on its own disk (_runtime, never in git); the host keeps only its
# hash. The token is kept here in plain text (members.join, as `coordinator join` always did): the page needs it.
JOIN_TIMEOUT = 10.0


def _post_json(url, body, timeout=JOIN_TIMEOUT):
    """POST a JSON body to another console -> (http status, reply dict). Network trouble -> (0, {'error'})."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode('utf-8'), method='POST',
                                 headers={'Content-Type': 'application/json', 'X-AB-UI': '1'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (OSError, ValueError) as e:   # URLError, timeout, refused
        return 0, {'error': f'cannot reach {url.split("/api/")[0]}: {getattr(e, "reason", None) or e}'}
    try:
        data = json.loads(raw.decode('utf-8') or '{}')
    except ValueError:
        data = None
    if not isinstance(data, dict):
        data = {'error': f'not an brickyard console (HTTP {status})'}
    return status, data


def _check_host_url(url):
    url = _check_url(url)
    if not url.startswith('https://') and not re.match(r'http://(127\.0\.0\.1|localhost)(:|/|$)', url):
        raise MemberError('the host must be https:// (the token travels in every request)')
    return url


def _joining(fdir):
    j = _read(coordinator_path(fdir), {}).get('joining')
    return j if isinstance(j, dict) else None


def _save_joining(fdir, j):
    c = _read(coordinator_path(fdir), {})
    if j is None:
        c.pop('joining', None)
    else:
        c['joining'] = j
    _write(coordinator_path(fdir), c)


def joining_status(fdir):
    """-> what the page shows: {'state': 'none'} or {state, name, url, family, created, error?} (no secrets)."""
    j = _joining(fdir)
    if not j:
        return {'state': 'none'}
    return {k: j.get(k) for k in ('state', 'name', 'url', 'family', 'created', 'error') if j.get(k) is not None}


def join_apply(fdir, code, name, url=None, now=None, post=None):
    """Send a join request to the host at `url` (default PUBLIC_URL). -> joining_status. Refused while a request
    is waiting or this family is already joined (forget it first)."""
    post = post or _post_json
    url = _check_host_url(url or PUBLIC_URL)
    _check_name(name)
    code = _norm_code(code)
    if not code:
        raise MemberError('the code: the 8 characters the board owner gave you')
    j = _joining(fdir)
    if j and j.get('state') in ('pending', 'joined'):
        raise MemberError('a join request is already waiting' if j['state'] == 'pending'
                          else f'already joined {j.get("url")}: leave it first', 409)
    cred = secrets.token_urlsafe(24)
    status, res = post(url + '/api/join/apply', {'code': code, 'name': name, 'credential': cred})
    if status != 200 or not res.get('id'):
        raise MemberError(res.get('error') or f'HTTP {status}', status if 400 <= status < 500 else 502)
    path = coordinator_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        _save_joining(fdir, {'url': url, 'name': name, 'credential': cred, 'family': res.get('family'),
                             'id': res['id'], 'created': now or time.time(), 'state': 'pending'})
    return joining_status(fdir)


def join_check(fdir, now=None, post=None):
    """Ask the host how the waiting request stands; on approval store the token (join). -> joining_status.
    Under the coordinator lock for the whole exchange: two pages polling at once must not both claim (the second
    would hear 'claimed' and lose the token the first got)."""
    post = post or _post_json
    path = coordinator_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        j = _joining(fdir)
        if not j or j.get('state') != 'pending':
            return joining_status(fdir)
        status, res = post(j['url'] + '/api/join/claim', {'credential': j.get('credential'),
                                                         'family': j.get('family')})
        new = dict(j)
        new.pop('error', None)
        st = res.get('state') if status == 200 else None
        if st == 'approved' and res.get('token'):
            join(fdir, j['url'], res['token'])
            new.update(state='joined', name=res.get('name') or j.get('name'), joined=now or time.time())
        elif st == 'rejected':
            new.update(state='rejected', error='the board owner turned the request down')
        elif st == 'unknown':
            new.update(state='unknown', error='the host no longer knows this request (it was removed there)')
        elif st == 'claimed':
            new.update(state='lost', error='the token was already handed out once and is gone: apply again')
        elif st != 'pending':
            new['error'] = res.get('error') or f'HTTP {status}'   # stays pending: asked again later
        if new != j:
            _save_joining(fdir, new)
    return joining_status(fdir)


def join_link(fdir):
    """-> the address that opens the host's board as this member (its token in the #fragment: app.js keeps it in
    that browser and never sends the fragment to a server)."""
    j, c = _joining(fdir), coordinator(fdir)
    if not j or j.get('state') != 'joined' or not c['token']:
        raise MemberError('not a member of a shared board yet', 409)
    from urllib.parse import quote
    fam = f'/?family={quote(j["family"])}' if j.get('family') else '/'
    return f'{c["url"]}{fam}#token={quote(c["token"])}'


def join_forget(fdir):
    """Drop the join request, or leave the shared board (this terminal goes back to local). The host still lists
    the member until its owner revokes it."""
    path = coordinator_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        j = _joining(fdir)
        _save_joining(fdir, None)
        if j and j.get('state') == 'joined':
            local(fdir)


def joining_op(fdir, op, code=None, name=None, url=None, now=None):
    """POST /api/joining (the applicant's console, owner only): apply | check | open | forget."""
    if op == 'apply':
        return {'joining': join_apply(fdir, code, name if isinstance(name, str) else '', url, now)}
    if op == 'check':
        return {'joining': join_check(fdir, now)}
    if op == 'open':
        return {'link': join_link(fdir)}
    if op == 'forget':
        join_forget(fdir)
        return {'joining': joining_status(fdir)}
    raise MemberError('op must be apply, check, open or forget')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m brickyard.members', description=__doc__.split('\n\n')[0])
    ap.add_argument('--family-dir', default=os.environ.get('AB_PLAN_DIR') or '.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('add', help='new member; prints the token once')
    a.add_argument('name')
    sub.add_parser('list')
    r = sub.add_parser('revoke')
    r.add_argument('name')
    c = sub.add_parser('coordinator', help='show / set this family\'s coordinator address')
    c.add_argument('op', nargs='?', default='show', choices=['show', 'public', 'join', 'local'])
    c.add_argument('args', nargs='*')
    ns = ap.parse_args(argv)
    f = ns.family_dir
    try:
        if ns.cmd == 'add':
            print(add(f, ns.name))
            print(f'(token for {ns.name}: give it to them privately; it is not stored and cannot be shown again)',
                  file=sys.stderr)
        elif ns.cmd == 'list':
            for m in listing(f):
                state = 'revoked ' + time.strftime('%Y-%m-%d', time.localtime(m['revoked'])) if m['revoked'] else 'active'
                print(f"{m['name']}\t{state}\tsince {time.strftime('%Y-%m-%d', time.localtime(m['created'] or 0))}")
        elif ns.cmd == 'revoke':
            if not revoke(f, ns.name):
                raise MemberError(f'no active member {ns.name}')
            print(f'revoked {ns.name}')
        else:
            if ns.op == 'public':
                if len(ns.args) != 1:
                    raise MemberError('coordinator public <url>')
                set_public(f, ns.args[0])
            elif ns.op == 'join':
                if len(ns.args) != 2:
                    raise MemberError('coordinator join <url> <token>')
                join(f, ns.args[0], ns.args[1])
            elif ns.op == 'local':
                local(f)
            c = coordinator(f)
            print(json.dumps(dict(c, token='***' if c['token'] else None), indent=1))
    except MemberError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
