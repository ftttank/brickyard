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
import threading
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


def joined(fdir, name):
    """R10192: when `name` first became a member of this board (the earliest `created` of its rows), else None.
    A card finished before then counts as read for them (board_base.has_read)."""
    ts = [r.get('created') for r in _rows(fdir) if r.get('name') == name and r.get('created')]
    return min(ts) if ts else None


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
    with _COOP_CHANGED:      # R14214: a held /api/join/claim in this process looks again now
        _COOP_CHANGED.notify_all()
    return res


_COOP_CHANGED = threading.Condition()   # R14214: notified on every cooperate.json write in this process
JOIN_HOLD_MAX_S = 25       # R14214: longest a held /api/join/claim waits (as memberwork.HOLD_MAX_S, under proxy idle timeouts)
JOIN_HOLD_LOOK_S = 5       # a decision written by another process (a CLI) is seen at the latest after this


def join_hold_s(body):
    """R14214: the `hold_s` an applicant asks for on /api/join/claim, clamped to 0..JOIN_HOLD_MAX_S."""
    v = body.get('hold_s')
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return 0
    return max(0, min(JOIN_HOLD_MAX_S, v))


def held_claim(look, wait, clock=time.monotonic):
    """R14214 (R14137 P4): /api/join/claim held while the request is still pending, so the applicant hears of the
    owner's decision when it is made instead of asking every 15 s. look() -> claim's answer (the caller takes its
    lock per look; the wait holds none). It wakes on any cooperate.json write in this process (decide), else looks
    again every JOIN_HOLD_LOOK_S. The answer carries `hold_s` only when held: an older host answers at once
    without it, and the applicant then asks again later instead of at once."""
    end = clock() + wait
    while True:
        res = look()
        if not wait:
            return res
        left = end - clock()
        if res.get('state') != 'pending' or left <= 0:
            return dict(res, hold_s=wait)
        with _COOP_CHANGED:
            _COOP_CHANGED.wait(min(left, JOIN_HOLD_LOOK_S))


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
    (`tailscale funnel status --json`); the daemons turn it on / off (funnel_sync, R10169). No tailscale / an
    error = unknown."""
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


# R10169 (plan R10160, overturns R8514 and R10154's per-family switch): Funnel follows sharing, machine-wide. One
# console serves every family on this machine on one port, and Funnel publishes that port, so it is on while ANY
# family has its share switch on (cooperate.json `enabled`, read even when that family's daemon is down: the
# console still serves its members) and off when none has. Each daemon runs funnel_sync after a share switch and
# once at its start (so a reboot or a hand-made `funnel off` heals); it does nothing when Funnel is already as it
# should be, and only ever touches the https:443 handler that proxies to the console's port. $AB_FUNNEL_AUTO=off:
# never (the test suite). The last outcome goes into the console's home family: _runtime/funnel_auto.json.
FUNNEL_RUN_TIMEOUT = 30.0   # `funnel --bg` waits (polls) when the tailnet has not allowed Funnel yet: cut it here


def _console_home(fdir):
    from .daemon import console
    rec = console.find_record(fdir)
    return console.home_of(fdir, rec), rec


def funnel_auto_path(fdir):
    return os.path.join(_runtime(_console_home(fdir)[0]), 'funnel_auto.json')


def sharing_families(fdir):
    """-> the family dirs on this machine (this one + the board families beside it) whose share switch is on."""
    from .daemon import console
    return [d for d in [os.path.abspath(fdir)] + console._sibling_dirs(fdir) if _coop(d)['enabled']]


def _run_tailscale(args, timeout):
    """-> (returncode or None on timeout, output)."""
    import subprocess
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return p.returncode, (p.stdout or '') + (p.stderr or '')
    except subprocess.TimeoutExpired as e:
        out = ''.join(x.decode('utf-8', 'replace') if isinstance(x, bytes) else (x or '') for x in (e.stdout, e.stderr))
        return None, out
    except (OSError, subprocess.SubprocessError) as e:
        return -1, f'{type(e).__name__}: {e}'


def _https443(data, port):
    """-> ('ours' | 'other' | 'none', funnel on?) for the https:443 web handler in `tailscale funnel status --json`."""
    key = next((k for k in (data.get('Web') or {}) if str(k).endswith(':443')), None)
    if key is None:
        return 'none', False
    targets = [str(h.get('Proxy') or '') for h in ((data['Web'][key] or {}).get('Handlers') or {}).values()
               if isinstance(h, dict)]
    ours = bool(targets) and all(re.search(rf':{port}(/|$)', t) for t in targets)
    return ('ours' if ours else 'other'), bool((data.get('AllowFunnel') or {}).get(key))


def funnel_sync(fdir, run=_run_tailscale, now=None):
    """R10169: make Funnel match "some family on this machine shares". -> {'action': none|on|off|skip, 'ok',
    'message', 'url'?, 'want', 't'}; written to funnel_auto.json unless nothing had to be done."""
    if os.environ.get('AB_FUNNEL_AUTO') == 'off':
        return {'action': 'skip', 'ok': True, 'message': 'AB_FUNNEL_AUTO=off'}
    home, rec = _console_home(fdir)
    sharing = sharing_families(fdir)
    want = bool(sharing)
    port = (rec or {}).get('port')
    res = {'want': want, 'sharing': [os.path.basename(d) for d in sharing], 't': now or time.time()}
    exe = _tailscale_exe()
    os.makedirs(_runtime(home), exist_ok=True)
    with FileLock(os.path.join(_runtime(home), 'funnel.lock'), timeout=FUNNEL_RUN_TIMEOUT * 3):
        if not exe:
            res.update(action='skip', ok=not want, message='这台电脑没装 Tailscale，没法打开 Funnel' if want else '')
        elif not port:
            res.update(action='skip', ok=not want,
                       message='没找到控制台的端口（控制台没启动过），没法打开 Funnel' if want else '')
        else:
            rc, out = run([exe, 'funnel', 'status', '--json'], 8)
            try:
                data = json.loads(out) if rc == 0 else None
            except ValueError:
                data = None
            if not isinstance(data, dict):
                res.update(action='skip', ok=False, message='读不到 Funnel 状态：' + out.strip()[-300:])
            else:
                who, on = _https443(data, port)
                if want and who == 'ours' and on or not want and not (who == 'ours' and on):
                    res.update(action='none', ok=True, message='')     # written too: clears an old failure
                elif want and who == 'other':
                    res.update(action='skip', ok=False, message=f'Tailscale 的 443 端口已经转发给别的服务，没有改动它；'
                               f'要让别人连上看板，先关掉那个设置，再运行 tailscale funnel --bg {port}')
                else:
                    cmd = [exe, 'funnel', '--bg', '--yes', str(port)] if want else \
                        [exe, 'funnel', '--yes', '--https=443', 'off']
                    rc, out = run(cmd, FUNNEL_RUN_TIMEOUT)
                    url = re.search(r'https://login\.tailscale\.com/\S+', out or '')
                    ok = rc == 0
                    what = '打开' if want else '关闭'
                    if ok:
                        msg = f'已自动{what} Funnel（' + ('有族在共享：' + '、'.join(res['sharing']) if want
                                                         else '本机没有族在共享') + '）'
                    elif rc is None:
                        msg = (f'自动{what} Funnel 卡住了：Tailscale 在等你在它的网页上允许 Funnel（HTTPS 证书和 '
                               'funnel 节点权限），打开下面的链接允许后，下次切换共享或守护进程重启时会再试')
                    else:
                        msg = f'自动{what} Funnel 失败：' + (out or '').strip()[-300:]
                    res.update(action='on' if want else 'off', ok=ok, message=msg,
                               **({'url': url.group(0).rstrip('.,;)')} if url else {}))
        _funnel_cache.clear()
        _write(os.path.join(_runtime(home), 'funnel_auto.json'), res)
    return res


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
            'members': listing(fdir), 'funnel': funnel_status(), 'max_pending': MAX_PENDING,
            'funnel_auto': _read(funnel_auto_path(fdir), None)}                 # R10169: the daemons' last try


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
# keeps the credential, and holds a call to /api/join/claim until the host decides (R14214: watch_join, one
# thread per family while the request is pending; no polling). On approval the token
# goes into this family's coordinator record (join() above), and the family picker lists "<host family> · shared"
# (R10564-1/-6; the token stays in this process, never in a link).
#   coordinator.json "joining": {"url", "name", "credential", "family" (on the host), "id", "created",
#                                "state": pending|joined|rejected|unknown|lost, "error"?}
# The credential is the applicant's own secret on its own disk (_runtime, never in git); the host keeps only its
# hash. The token is kept here in plain text (members.join, as `coordinator join` always did): the runner and the
# shared-board forwarding send it to the host.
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


JOIN_RETRY_S = (30, 300)   # R14214: host unreachable, or an older host that does not hold: again after 30 s, doubling to 300
JOIN_CHECK_WAIT_S = 2      # R14214: how long the page's `check` waits for the watcher's held call to hear a decision
_watchers = {}             # R14214: normalised family dir -> its join watcher thread
_WATCH = threading.Condition()   # guards _watchers; notified after each answer the watcher stored


def join_check(fdir, now=None, post=None):
    """Ask the host how the waiting request stands; on approval store the token (join). -> joining_status.
    R14214: while this console's watcher (watch_join) holds a call to the host, the page's check does not ask the
    host a second time (two claims at once: the second hears 'claimed' and would lose the token the first got);
    it waits up to JOIN_CHECK_WAIT_S for the watcher to store a decision and answers what is stored."""
    if post is None and _watching(fdir):
        with _WATCH:
            _WATCH.wait_for(lambda: joining_status(fdir).get('state') != 'pending', JOIN_CHECK_WAIT_S)
        return joining_status(fdir)
    return _claim_once(fdir, post or _post_json, 0, now)[0]


def _claim_once(fdir, post, hold_s, now=None):
    """One /api/join/claim exchange for the waiting request. The call is made outside the coordinator lock (a held
    one lasts up to hold_s: forget and the page must not wait on it); its answer is stored under the lock, and
    only for the same request (a forget or a new apply meanwhile wins). -> (joining_status, held: the host held
    the call, ok: the host answered)."""
    path = coordinator_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    j = _joining(fdir)
    if not j or j.get('state') != 'pending':
        return joining_status(fdir), False, True
    body = {'credential': j.get('credential'), 'family': j.get('family')}
    if hold_s:
        status, res = post(j['url'] + '/api/join/claim', dict(body, hold_s=hold_s), timeout=hold_s + JOIN_TIMEOUT)
    else:
        status, res = post(j['url'] + '/api/join/claim', body)
    with FileLock(path + '.lock'):
        cur = _joining(fdir)
        st = res.get('state') if status == 200 else None
        if not cur or cur.get('credential') != j.get('credential') or (
                cur.get('state') != 'pending' and not (st == 'approved' and res.get('token'))):
            return joining_status(fdir), False, status == 200    # forgotten, replaced or already decided
        new = dict(cur)
        new.pop('error', None)
        if st == 'approved' and res.get('token'):   # the token is given once: keep it whatever was stored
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
        if new != cur:
            _save_joining(fdir, new)
    return joining_status(fdir), bool(status == 200 and res.get('hold_s')), status == 200


def _watching(fdir):
    with _WATCH:
        th = _watchers.get(os.path.normcase(os.path.abspath(fdir)))
        return bool(th and th.is_alive())


def watch_join(fdir, post=None, sleep=time.sleep):
    """R14214 (R14137 P4): while this family's join request is pending, one thread of this console holds a call to
    the host (/api/join/claim with hold_s) and asks again as soon as it is answered, so the decision is stored when
    the owner makes it, with no page open and no 15 s polling. Started by /api/joining apply and by /api/state
    (a console restarted with a request still pending). It ends once the request is no longer pending (decided,
    forgotten). Asked again only after JOIN_RETRY_S when the host cannot be reached or does not hold (an older
    host). -> the thread, or None when nothing waits."""
    key = os.path.normcase(os.path.abspath(fdir))
    with _WATCH:
        th = _watchers.get(key)
        if th and th.is_alive():
            return th
        j = _joining(fdir)
        if not j or j.get('state') != 'pending':
            return None
        th = threading.Thread(target=_watch_loop, args=(fdir, post or _post_json, sleep), name='join-watch',
                              daemon=True)
        _watchers[key] = th
        th.start()
    return th


def _watch_loop(fdir, post, sleep):
    retry = JOIN_RETRY_S[0]
    while True:
        try:
            st, held, _ok = _claim_once(fdir, post, JOIN_HOLD_MAX_S)
        except Exception:        # never a dead watcher thread with the request still pending: try again later
            st, held = joining_status(fdir), False
        with _WATCH:
            _WATCH.notify_all()
        if st.get('state') != 'pending':
            return
        if held:
            retry = JOIN_RETRY_S[0]
            continue
        sleep(retry)
        retry = min(retry * 2, JOIN_RETRY_S[1])


# R10564-1: a joined family's shared board is one more item in its console's family picker. Its key (the `?family=`
# value the page sends) is SHARED_PREFIX + the LOCAL family's name: ':' is not allowed in a family name
# (famadmin.check_name), so it never equals a local family, and it names the coordinator.json that holds the url and
# token (R10564-2 forwards with them). The label is the HOST family's name + ' · shared'.
SHARED_PREFIX = 'shared:'


def shared_key(local_name):
    return SHARED_PREFIX + local_name


def shared_local(key):
    """-> the local family name a shared-board key belongs to, or None when `key` is not one."""
    if isinstance(key, str) and key.startswith(SHARED_PREFIX) and len(key) > len(SHARED_PREFIX):
        return key[len(SHARED_PREFIX):]
    return None


def shared_board(fdir):
    """-> {'family' (on the host), 'url', 'name' (member name)} while family `fdir` is a member of a shared board
    (joined and its token stored), else None. No token in it: it goes to the page."""
    j = _joining(fdir)
    if not j or j.get('state') != 'joined' or not coordinator(fdir).get('token'):
        return None
    return {'family': j.get('family') or '', 'url': j.get('url') or '', 'name': j.get('name') or ''}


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
    """POST /api/joining (the applicant's console, owner only): apply | check | forget. (R10564-6: no 'open': the
    shared board is an item in this console's family picker; the token never goes into a link.)"""
    if op == 'apply':
        res = {'joining': join_apply(fdir, code, name if isinstance(name, str) else '', url, now)}
        watch_join(fdir)       # R14214: hears the owner's decision when it is made
        return res
    if op == 'check':
        return {'joining': join_check(fdir, now)}
    if op == 'forget':
        join_forget(fdir)
        return {'joining': joining_status(fdir)}
    raise MemberError('op must be apply, check or forget')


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
