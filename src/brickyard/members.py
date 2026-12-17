"""Members of a shared board (R8369, step 1 of R8195/R8202): a member is one device (R17998) with a token of its own
(R16738), and the family's coordinator address. Which devices are one person's is not known here and nothing may
depend on it: cards, read marks and switches go by the member's name, and no two devices ever have the same one.

A board stays on its owner's host (R8173/R8187). Others reach the owner's console through a tunnel (Tailscale
Funnel, R8202); such a request must carry `Authorization: Bearer <token>`
of a member of the family it asks about. R16741: the owner too goes by a token, this computer's (owner_token) or
another device's; who may do what: ui/server, the way a request came in: callers.

Files (under `_runtime/`, never in git):
- `_runtime/members.json`: {"members": [{"id", "name" (the member; OWNER; for an executor whom it works for),
  "device" (the name as typed; a member's `name` is made of it: _free_name), "role", "sha256", "created",
  "used"? (last use, R16742), "expires", "revoked"?}]}, one row per token (R16738). Only the token's SHA-256 is kept; the token itself is
  printed once by `add`. A revoked row stays listed (who sent what stays readable). A row from before R16738 has
  no id / device / role / expires: a member's, never expires, id derived from its hash. One from before R17998 may
  share its name with another device's: they stay one member to the board, each on a line of its own in the list.
  Beside "members": {"people": {<member>: {"host_runs": bool, "can_code": bool}}} (R16744), the owner's two switches
  per member, missing = off: settings / set_setting. Revoking the member drops theirs.
- `_runtime/coordinator.json`: this family's coordinator address on this terminal:
  {"public_url": …} on the owner's host = the address members use (what `register` will publish, step 4);
  {"url": …, "token": …} on a member's terminal = the owner's console and this device's token (this console shows
  the board with it; the executor gets its own for it once, R16747: memberhome.own_token). Neither = local (the default: board and daemon on this machine).

CLI: python -m brickyard.members --family-dir <dir> add <name> [--device <d>] [--role member|owner|executor]
     | list | set <name> host_runs|can_code on|off | revoke <name> | revoke --id <id>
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

from . import reqroute
from .lock import FileLock, LockTimeout
from .prompttext import texts

TEXT = texts(__file__)

NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,39}')
TOKEN_PREFIX = 'abm_'
OWNER = '@owner'             # the name of an owner token, the `member` value of its calls (NAME_RE never matches '@')
OWNER_PREFIX = 'abo_'
EXECUTOR_PREFIX = 'abe_'
PREFIXES = {'owner': OWNER_PREFIX, 'member': TOKEN_PREFIX, 'executor': EXECUTOR_PREFIX}     # role -> token prefix
LOCAL_ID = 'local'           # the id of this computer's own owner token (_runtime/owner.token): never in members.json
DEVICE_MAX = 40
# R16738: an owner's or a member's device unused this long stops working; each use moves the date on. An executor's
# token does not expire (a machine that stays off must come back by itself): only revoking ends it.
IDLE_S = 90 * 86400
RENEW_EVERY_S = 3600         # the moved date is written at most once per token per this long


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


_SHARE_TRIES = 20     # R15050: retries of a Windows sharing violation (PermissionError) on read / replace


def _read(path, default):
    """R15050: on Windows, opening the file in the instant _write replaces it (an unlocked reader such as status())
    fails with PermissionError; that is not a missing file (it read as 'no requests'), so retry briefly."""
    for k in range(_SHARE_TRIES):
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else default
        except PermissionError:
            if k == _SHARE_TRIES - 1:
                return default
            time.sleep(0.005 * (k + 1))
        except (OSError, ValueError):
            return default


def _write(path, data):
    """Temp file + replace; on Windows the replace fails while a reader has the target open, so retry briefly
    (as board_base.atomic_write)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    for k in range(_SHARE_TRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if k == _SHARE_TRIES - 1:
                raise
            time.sleep(0.005 * (k + 1))


def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _rows(fdir):
    rows = _read(members_path(fdir), {}).get('members')
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _save_rows(fdir, rows, people=None):
    """Write the token rows (under the file's lock); `people` (R16744) replaces the switches, else they stay."""
    doc = _read(members_path(fdir), {})
    doc['members'] = rows
    if people is not None:
        doc['people'] = people
    _write(members_path(fdir), doc)


def _role(r):
    return r.get('role') or 'member'


def _row_id(r):
    """A row's id; one from before R16738 has none: derived from its hash, so it is the same on every read."""
    return r.get('id') or _hash('id:' + str(r.get('sha256') or ''))[:12]


def _expired(r, now):
    """Unused past its date. A date that is no number counts as past (never as 'does not expire')."""
    e = r.get('expires')
    return e is not None and (isinstance(e, bool) or not isinstance(e, (int, float)) or now >= e)


def listing(fdir, now=None):
    """-> [{id, name, device, role, created, used, expires, expired, revoked}], one per token (no hashes): executors
    and the owner's devices too (people() for the members' names). `used`: last use, to RENEW_EVERY_S; None = none
    noted yet. This computer's own owner token (LOCAL_ID) is not a row."""
    now = time.time() if now is None else now
    return [{'id': _row_id(r), 'name': r.get('name'), 'device': r.get('device') or '', 'role': _role(r),
             'created': r.get('created'), 'used': r.get('used'), 'expires': r.get('expires'),
             'expired': _expired(r, now), 'revoked': r.get('revoked')} for r in _rows(fdir)]


def people(fdir):
    """R16738: -> the current members' names: the devices with a member token that is not revoked. An expired one is
    still a member (its cards and name stay its own) until the owner revokes it."""
    return {r['name'] for r in _rows(fdir) if r.get('name') and _role(r) == 'member' and not r.get('revoked')}


# R16744 (R16102-1, R16155-1): the owner's two switches per member, independent of each other, both off by default.
# host_runs: the cards they post from then on are worked by this machine's daemon (board: `host_run`, written when the
#   card is posted). can_code: their cards may be given Allow changes, and their code may be handed in and merged.
SETTINGS = ('host_runs', 'can_code')


def _settings_doc(fdir):
    doc = _read(members_path(fdir), {}).get('people')
    return {n: v for n, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


def settings(fdir, name):
    """-> {'host_runs': bool, 'can_code': bool} of member `name`; both False for anyone who is no current member."""
    row = _settings_doc(fdir).get(name) or {}
    live = bool(row) and name in people(fdir)
    return {k: live and row.get(k) is True for k in SETTINGS}


def set_setting(fdir, name, key, value):
    """The owner turns one switch of a current member; -> settings(). Only from this computer (the callers: the
    console's owner-only /api/cooperate and this module's CLI)."""
    if key not in SETTINGS:
        raise MemberError(f'setting must be one of {", ".join(SETTINGS)}')
    if not isinstance(value, bool):
        raise MemberError(f'{key} must be true or false')
    path = members_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        if name not in people(fdir):
            raise MemberError(f'no active member {name}', 404)
        doc = _settings_doc(fdir)
        doc[name] = dict(doc.get(name) or {}, **{key: value})
        _save_rows(fdir, _rows(fdir), doc)
    return settings(fdir, name)


def joined(fdir, name):
    """R10192: when `name` first became a member of this board (the earliest `created` of its rows), else None.
    A card finished before then counts as read for them (board_base.has_read)."""
    ts = [r.get('created') for r in _rows(fdir)
          if r.get('name') == name and _role(r) == 'member' and r.get('created')]
    return min(ts) if ts else None


# R14501 (R14469-1, Q7 c): when each member's executor last reached the board service, so the owner's console can say
# whose executor is gone and why that member's cards sit unclaimed. `_runtime/member_seen.json` {"seen": {name: t}};
# boardsvc.answer notes every executor's call, not a member's own console's (it proves nothing about the executor).
# An executor always holds one items call, 25 s at most (boardwatch.HostWatch). R16747: a member may have
# several: "machines" {token id: t} says when each was here (machine_online); "seen" is the last of any of theirs.
SEEN_WRITE_S = 30          # one file write per member's machine per this many seconds and process
EXECUTOR_STALE_S = 180     # no call for this long: the executor counts as offline
_SEEN_MEM = {}             # (fdir, name, machine) -> t this process last wrote
_SEEN_GUARD = threading.Lock()


def seen_path(fdir):
    return os.path.join(_runtime(fdir), 'member_seen.json')


def note_seen(fdir, name, now=None):
    """A call of member `name`'s executor (a board_base.Worker: on its `machine`) reached the board: store the time
    (throttled to SEEN_WRITE_S)."""
    if not name or name == OWNER:
        return
    now = time.time() if now is None else now
    machine = getattr(name, 'machine', None)
    key = (os.path.normcase(os.path.abspath(fdir)), str(name), machine)
    with _SEEN_GUARD:
        if now - _SEEN_MEM.get(key, float('-inf')) < SEEN_WRITE_S:
            return
        _SEEN_MEM[key] = now
    path = seen_path(fdir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with FileLock(path + '.lock'):
            data = _read(path, {})
            seen = data.get('seen') if isinstance(data.get('seen'), dict) else {}
            seen[name] = max(now, seen.get(name) or 0)
            there = data.get('machines') if isinstance(data.get('machines'), dict) else {}
            if machine:
                there[machine] = max(now, there.get(machine) or 0)
            _write(path, {'seen': seen, 'machines': there})
    except OSError:            # a liveness mark never fails the call it rides on
        pass


def machines(fdir, name):
    """R16747: -> the ids of member `name`'s executor tokens that still work."""
    return {_row_id(r) for r in _rows(fdir) if r.get('name') == name and _role(r) == 'executor'
            and not r.get('revoked')}


def machine_online(fdir, name, machine, now=None):
    """R16747: is that executor of member `name`'s there now: its token works, and it called within
    EXECUTOR_STALE_S?"""
    t = (_read(seen_path(fdir), {}).get('machines') or {}).get(machine)
    return isinstance(t, (int, float)) and (time.time() if now is None else now) - t < EXECUTOR_STALE_S \
        and machine in machines(fdir, name)


def executor_state(fdir, now=None):
    """-> {name: {'state': 'online'|'offline'|'never', 'last_seen': t|None}} of every active member."""
    now = time.time() if now is None else now
    seen = _read(seen_path(fdir), {}).get('seen')
    seen = seen if isinstance(seen, dict) else {}
    out = {}
    for name in sorted(people(fdir)):
        t = seen.get(name)
        t = t if isinstance(t, (int, float)) and not isinstance(t, bool) else None
        out[name] = {'state': 'never' if t is None else 'online' if now - t < EXECUTOR_STALE_S else 'offline',
                     'last_seen': t}
    return out


def executor_text(name, st, now=None):
    """-> the owner's one line on why `name`'s cards are not taken, or None while the executor is online."""
    if not st or st.get('state') == 'online':
        return None
    if st.get('state') == 'never':
        return f"{name}'s executor has never reached this board: their cards wait until they start it"
    now = time.time() if now is None else now
    mins = max(0, int((now - st['last_seen']) // 60))
    gone = f'{mins} min' if mins < 120 else f'{mins // 60} h'
    return f"{name}'s executor is offline (no contact for {gone}): their cards wait until it runs again"


def _check_device(device, role):
    device = ' '.join(str(device or '').split())
    if len(device) > DEVICE_MAX or not device.isprintable():
        raise MemberError(f'device name: at most {DEVICE_MAX} printable characters')
    if not device and role != 'member':
        raise MemberError(f'an {role} token needs a device name')
    return device


def add(fdir, name, now=None, device='', role='member', collected=False):
    """A new token; -> it (shown only now). role: 'member' (a device called `name`; `device`: the name as typed);
    'owner' (another device of the owner: name = OWNER); 'executor' (a machine; name = whom it works for, a member or
    OWNER). R17998: refused when a member device has, or ever had, that name (cards go by the name: it would see the
    other's); for the others, while a usable token of the role has that device name. `collected`: the device itself
    is asking (claim), which is its first use."""
    if role not in PREFIXES:
        raise MemberError(f'role must be one of {", ".join(PREFIXES)}')
    if role == 'owner' and name != OWNER:
        raise MemberError(f'an owner token is the owner\'s own: its name is {OWNER}')
    if name != OWNER or role == 'member':
        _check_name(name)
    if role == 'executor' and name != OWNER and name not in people(fdir):
        raise MemberError(f'no active member {name}: an executor works for a member', 404)
    device = _check_device(device, role)
    now = now or time.time()
    token = PREFIXES[role] + secrets.token_urlsafe(32)
    path = members_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        rows = _rows(fdir)
        if role == 'member':
            if name.lower() in _names_used(rows):
                raise MemberError(f'a device is or was called {name}: each device needs a name of its own')
        elif any(r.get('name') == name and _role(r) == role and not r.get('revoked') and not _expired(r, now)
                 and str(r.get('device') or '').lower() == device.lower() for r in rows):
            raise MemberError(f'{name} already has a token for the device {device!r} (revoke it first)')
        rows.append({'id': secrets.token_hex(6), 'name': name, 'device': device, 'role': role, 'sha256': _hash(token),
                     'created': now, 'expires': None if role == 'executor' else now + IDLE_S,
                     **({'used': now} if collected else {})})
        _save_rows(fdir, rows)
    return token


def _names_used(rows):
    return {str(r.get('name') or '').lower() for r in rows if _role(r) == 'member'}


def _numbered(base, used):
    """`base`, or the first of base-2, base-3, … whose lower case is not in `used`."""
    n, name = 1, base
    while name.lower() in used:
        n += 1
        name = f'{base}-{n}'
    return name


def _as_name(device):
    """The member name a device name makes (NAME_RE: it goes into branch and instance names)."""
    return re.sub(r'[^A-Za-z0-9]+$|^[^A-Za-z0-9]+', '', re.sub(r'[^A-Za-z0-9._-]+', '-', device))[:DEVICE_MAX - 4] \
        or 'device'


def _free_name(fdir, c, name, but=None):
    """R17998: the name a request under `name` gets as a member: never one a member device has or had (revoked ones
    too: their cards stay theirs), nor one approved and not collected yet (`c`: cooperate.json; `but`: not itself)."""
    used = _names_used(_rows(fdir)) | {'user', 'daemon'} | {
        _approved_as(r)[0].lower() for r in c['requests']
        if r is not but and r.get('state') == 'approved' and _approved_as(r)[1] == 'member'}
    return _numbered(_as_name(name), used)


MACHINES_MAX = 20            # R16747: usable executor tokens of one member


def add_machine(fdir, name, device, now=None):
    """R16747: a machine token for one more executor of member `name`, asked for with their device's token (the
    owner let that person in; the token gives nobody new access). Two machines of the same name must not end each
    other, nor an answer that got lost block the next try: a name in use gets a number. -> {token, id, device}."""
    base = _check_device(device, 'executor')[:DEVICE_MAX - 4]
    have = [r for r in listing(fdir, now) if r['name'] == name and r['role'] == 'executor' and not r['revoked']]
    if len(have) >= MACHINES_MAX:
        raise MemberError(f'{name} has {len(have)} executors already: the owner has to revoke the ones gone', 409)
    used = {r['device'].lower() for r in have}
    device = next(d for d in [base] + [f'{base}-{n}' for n in range(2, MACHINES_MAX + 2)] if d.lower() not in used)
    token = add(fdir, name, now, device=device, role='executor', collected=True)
    return {'token': token, 'id': identify(fdir, token, now)['id'], 'device': device}


def revoke(fdir, name=None, now=None, id=None):
    """Revoke one token (`id`; with `name` too, only if it is that one's) or a member (`name`: the device and its
    executors); -> True when one was revoked. This computer's own owner token cannot be revoked.
    R16747: with a member's device its executors go too: they work for that member."""
    if id == LOCAL_ID:
        raise MemberError('this computer is the owner\'s own: it cannot be revoked')
    if not id and not name:
        return False
    path = members_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        rows = _rows(fdir)
        hit = False
        for r in rows:
            if (not id or _row_id(r) == id) and (not name or r.get('name') == name) and not r.get('revoked'):
                r['revoked'] = now or time.time()
                hit = True
        if hit:
            # R16744: whoever comes back under a name starts with both switches off
            left = {r.get('name') for r in rows if _role(r) == 'member' and not r.get('revoked')}
            for r in rows:
                if _role(r) == 'executor' and r.get('name') != OWNER and r.get('name') not in left \
                        and not r.get('revoked'):
                    r['revoked'] = now or time.time()
            _save_rows(fdir, rows, {n: v for n, v in _settings_doc(fdir).items() if n in left})
    return hit


def _renew(fdir, rid, now):
    """A use of token `rid`: note when, and move its expiry on if it has one. A failed write never fails the call:
    the next use tries again."""
    path = members_path(fdir)
    try:
        with FileLock(path + '.lock', timeout=1.0):
            rows = _rows(fdir)
            for r in rows:
                if _row_id(r) == rid and not r.get('revoked'):
                    r['used'] = now
                    if r.get('expires') is not None:
                        r['expires'] = max(r['expires'], now + IDLE_S)
                    _save_rows(fdir, rows)
                    return
    except (OSError, LockTimeout):
        pass


def identify(fdir, token, now=None):
    """R16738: the one lookup of a token. -> {person, device, role, id, local}, or None (unknown, revoked, expired,
    or a prefix that is not its role's). `local` is True only for this computer's own owner token. A use moves the
    expiry on (written at most once per RENEW_EVERY_S). Constant-time compare per row."""
    if not isinstance(token, str) or not token.startswith(tuple(PREFIXES.values())):
        return None
    if token.startswith(OWNER_PREFIX):
        have = owner_token(fdir, create=False)
        if have and hmac.compare_digest(have.encode('utf-8'), token.encode('utf-8')):
            return {'person': OWNER, 'device': '', 'role': 'owner', 'id': LOCAL_ID, 'local': True}
    now = time.time() if now is None else now
    h = _hash(token)
    r = None
    for x in _rows(fdir):
        if hmac.compare_digest(str(x.get('sha256') or '').encode('utf-8'), h.encode('ascii')):
            r = x
    if r is None or r.get('revoked') or _expired(r, now) or _role(r) not in PREFIXES \
            or not token.startswith(PREFIXES[_role(r)]):
        return None
    if now - (r.get('used') or r.get('created') or 0) >= RENEW_EVERY_S:
        _renew(fdir, _row_id(r), now)
    return {'person': r.get('name'), 'device': r.get('device') or '', 'role': _role(r), 'id': _row_id(r),
            'local': False}


def check(fdir, token, now=None):
    """-> the member name whose usable member token this is, else None (an owner's device and an executor too)."""
    who = identify(fdir, token, now)
    return who['person'] if who and who['role'] == 'member' else None


# R14782 (R14508-1): the owner's own token, the same kind of identity as a member's (a Bearer token checked here),
# but its scope is the whole board and nothing is cut (memberwork's owner mode). One per family, in the family's
# _runtime/ (the owner's own profile; 0600 where the OS has modes); the owner's executor and `ab` read it from there.
# Taken only at this computer or inside the tailnet (callers.OWNER_ROUTES).
# R16738: it is the device "this computer" (LOCAL_ID): it never expires and cannot be revoked. The owner's other
# devices are members.json rows with role `owner`; is_owner_token is False for those.
def owner_token_path(fdir):
    return os.path.join(fdir, '_runtime', 'owner.token')


def _read_owner(path):
    try:
        with open(path, encoding='utf-8') as f:
            tok = f.read().strip()
    except OSError:
        return None
    return tok if tok.startswith(OWNER_PREFIX) else None


def owner_token(fdir, create=True):
    """-> this family's owner token, made (once) when there is none and `create`; None when missing and not made."""
    if create and os.environ.get('AB_HOSTRUN'):     # R16744: an instance working a member's card (hostrun)
        raise MemberError(TEXT('owner-token.hostrun'), 403)
    path = owner_token_path(fdir)
    tok = _read_owner(path)
    if tok or not create:
        return tok
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        tok = _read_owner(path)
        if tok:
            return tok
        tok = OWNER_PREFIX + secrets.token_urlsafe(32)
        tmp = path + '.tmp'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(tok + '\n')
        os.replace(tmp, path)
    return tok


def is_owner_token(fdir, token):
    """-> True when `token` is this computer's own owner token (never makes one)."""
    who = identify(fdir, token)
    return bool(who and who['local'])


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
# R16742: every device registers this way, the owner's other ones too. A request over the owner's tailnet needs no
# code and no sharing (approving on the computer is the check); the owner picks the role when approving: 'owner' (a
# device of the owner's; never for a request from the public address) or 'member' (R17998: a new member, always).
# An unanswered request is gone after PENDING_TTL_S.
#   _runtime/cooperate.json: {"enabled", "code", "requests": [{"id", "name", "device", "via" (reqroute.way_in; none:
#                              from before R16742, by code), "addr"? (the tailnet address), "sha256" (of the
#                              credential), "created", "state": pending|approved|rejected|claimed, "decided"?,
#                              "role"?, "person"? (both set on approval; the member's name, or OWNER)}]}
PUBLIC_URL = 'https://ftttank.taile0c8dd.ts.net'
CODE_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'   # no 0/O, 1/I/L: read aloud or typed from a chat
CODE_LEN = 8
MAX_PENDING = 20
MAX_OPEN_PENDING = 10   # of those, without a code: requests with a code always have room left
MAX_PER_SOURCE = 3      # waiting requests without a code from one device's address
PENDING_TTL_S = 3 * 86400
KEEP_DECIDED = 100      # rejected / claimed requests kept (newest), so a late claim still gets its answer
CRED_MIN, CRED_MAX = 16, 200
FUNNEL_TTL = 30.0       # seconds a `tailscale funnel status` answer is reused (it is a subprocess)
_funnel_cache = {}


def cooperate_path(fdir):
    return os.path.join(_runtime(fdir), 'cooperate.json')


def _coop(fdir, now=None):
    """The file, without the requests nobody answered within PENDING_TTL_S (the next write drops them for good)."""
    now = time.time() if now is None else now
    c = _read(cooperate_path(fdir), {})
    reqs = c.get('requests')
    c['requests'] = [r for r in reqs if isinstance(r, dict) and not (
        r.get('state') == 'pending' and now - (r.get('created') or 0) >= PENDING_TTL_S)] \
        if isinstance(reqs, list) else []
    c['enabled'] = bool(c.get('enabled'))
    return c


def _new_code():
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def _norm_code(code):
    return re.sub(r'[\s-]', '', str(code or '')).upper()


def _coop_update(fdir, fn, now=None):
    """Run fn(cooperate dict) under the file lock and save it; -> fn's result."""
    path = cooperate_path(fdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with FileLock(path + '.lock'):
        c = _coop(fdir, now)
        res = fn(c)
        done = [r for r in c['requests'] if r.get('state') in ('rejected', 'claimed')]
        if len(done) > KEEP_DECIDED:
            drop = {id(r) for r in sorted(done, key=lambda r: r.get('decided') or 0)[:len(done) - KEEP_DECIDED]}
            c['requests'] = [r for r in c['requests'] if id(r) not in drop]
        _write(path, c)
    global _COOP_WRITES
    with _COOP_CHANGED:      # R14214: a held /api/join/claim in this process looks again now
        _COOP_WRITES += 1
        _COOP_CHANGED.notify_all()
    _ring(fdir)              # R14997 (R14493): the owner's open pages show a decision / a claimed token now
    return res


def _ring(fdir, console_only=False):
    """R14997: wake the console (and the daemon) listening in this family's _runtime: a join file changed."""
    from . import wakeup
    try:
        (wakeup.ring_console if console_only else wakeup.ring)(_runtime(fdir))
    except OSError:
        pass


_COOP_CHANGED = threading.Condition()   # R14214: notified on every cooperate.json write in this process
_COOP_WRITES = 0   # R14876: counts those writes (under _COOP_CHANGED), so one made between a look and its wait is not missed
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
    without it, and the applicant then asks again later instead of at once.
    R14876: the write count is read before each look; a decision written after the look but before the wait (a
    notify nobody was waiting for) shows as a changed count, and it looks again at once instead of waiting."""
    end = clock() + wait
    while True:
        with _COOP_CHANGED:
            seen = _COOP_WRITES
        res = look()
        if not wait:
            return res
        left = end - clock()
        if res.get('state') != 'pending' or left <= 0:
            return dict(res, hold_s=wait)
        with _COOP_CHANGED:
            if _COOP_WRITES == seen:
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


def needs_code(via):
    """R16742: whether a join request that came this way (reqroute.way_in) must carry the Cooperate code."""
    return via not in reqroute.TRUSTED


def apply(fdir, code, name='', credential=None, now=None, device='', via='public', addr=None):
    """A request to register a device, sent without a token. -> {'id', 'credential'?} ('credential' only when the
    server made it, i.e. none was sent: the applicant must keep it to claim). Refused: a wrong code / sharing off
    (over the tailnet no code is needed; one that is sent must be right), no device name, too many pending, a
    credential that is too short or already used. R16742: that the name is in use is not told here (whoever asks
    could probe names); it gets a number when approved. R17998: the device's name is all there is; `name` is what a
    console from before that sends beside it (a person's), used only when it sends no device."""
    code = _norm_code(code)
    if (code or needs_code(via)) and not code_matches(fdir, code):
        raise MemberError('wrong code, or cooperate is off on that board', 403)
    device = _need_device(device or name)
    made = None
    if credential is None:
        credential = made = secrets.token_urlsafe(32)
    if not isinstance(credential, str) or not CRED_MIN <= len(credential) <= CRED_MAX:
        raise MemberError(f'credential: a secret string of {CRED_MIN}..{CRED_MAX} characters')
    h = _hash(credential)

    def fn(c):
        if code and not (c['enabled'] and c.get('code') and hmac.compare_digest(str(c['code']), code)):
            raise MemberError('wrong code, or cooperate is off on that board', 403)
        if any(r.get('sha256') == h for r in c['requests']):
            raise MemberError('that credential was already used: make a new one', 409)
        waiting = [r for r in c['requests'] if r.get('state') == 'pending']
        no_code = [r for r in waiting if r.get('no_code')]
        if len(waiting) >= MAX_PENDING or not code and (
                len(no_code) >= MAX_OPEN_PENDING or sum(r.get('addr') == addr for r in no_code) >= MAX_PER_SOURCE):
            raise MemberError('too many requests are waiting on that board: try again later', 429)
        rid = secrets.token_hex(6)
        row = {'id': rid, 'name': _as_name(device), 'device': device, 'via': via, 'sha256': h,
               'created': now or time.time(), 'state': 'pending'}
        if addr:
            row['addr'] = addr
        if not code:
            row['no_code'] = True
        c['requests'].append(row)
        return rid
    rid = _coop_update(fdir, fn, now)
    return dict({'id': rid}, **({'credential': made} if made else {}))


def _approved_as(r):
    """An approved request's (member name or OWNER, role); one approved before R16742 has neither: a member of its
    own name."""
    return r.get('person') or r.get('name'), r.get('role') or 'member'


def _need_device(device):
    device = _check_device(device, 'member')
    if not device:
        raise MemberError('name this device')
    return device


def may_be_owner(r):
    """R16742 (R16611-9): an owner's token works only inside the tailnet, so a request from outside cannot get one."""
    return not needs_code(r.get('via') or 'public')


def decide(fdir, rid, approve_it, now=None, role=None):
    """The owner answers a request. Approving needs `role`: 'owner' (a device of the owner's) or 'member' (R17998:
    always a new one). A name in use gets a number: a member's as _free_name says, an owner's device among those in
    use on this computer's boards. Rejecting also takes back an approval whose token is not collected yet. -> the
    request's name."""
    def fn(c):
        r = next((r for r in c['requests'] if r.get('id') == rid), None)
        if r is None or r.get('state') not in (('pending',) if approve_it else ('pending', 'approved')):
            raise MemberError(f'no pending request {rid}', 404)
        if approve_it:
            if role not in ('owner', 'member'):
                raise MemberError("say whose device it is: role 'owner' (your own) or 'member'")
            if role == 'owner' and not may_be_owner(r):
                raise MemberError('this request came from the public address: it can only be a member\'s device '
                                  '(your own devices register over your Tailscale network)')
            device = r.get('device') or r['name']
            if role == 'owner':
                used = {m['device'].lower() for m in _owner_devices(fdir, now)
                        if m['role'] == 'owner' and not m['revoked'] and not m['expired']}
                used |= {str(x.get('device') or '').lower() for x in c['requests']
                         if x.get('state') == 'approved' and _approved_as(x)[1] == 'owner'}
                r.update(person=OWNER, role=role, device=_numbered(device[:DEVICE_MAX - 4].rstrip(), used))
            else:
                name = _free_name(fdir, c, device)
                r.update(name=name, person=name, role=role, device=device)
        r['state'] = 'approved' if approve_it else 'rejected'
        r['decided'] = now or time.time()
        return r['name']
    return _coop_update(fdir, fn, now)


def find_credential(fdir, credential):
    """-> True when some request on this family carries this credential (any state)."""
    if not isinstance(credential, str) or not credential:
        return False
    h = _hash(credential)
    return any(hmac.compare_digest(str(r.get('sha256') or ''), h) for r in _coop(fdir)['requests'])


def claim(fdir, credential, now=None, peek=False, via=None):
    """The applicant asks how its request stands. -> {'state': pending|rejected|claimed|unknown, 'name'?} or,
    the first time after approval, {'state': 'approved', 'name', 'role', 'token'}: the device is added now and the
    token is given only in this one answer (only its hash is kept).
    R16742: `peek` answers 'approved' without the token and changes nothing: a phone holds that call, so a
    connection that dies while it sleeps loses no token; it then claims in one short call. `via` (reqroute.way_in):
    an owner's token is not handed out over the public address. Nothing is written unless a token is given: a write
    wakes every held call (_COOP_CHANGED), so a look that wrote woke itself and never waited."""
    if not isinstance(credential, str) or not credential:
        return {'state': 'unknown'}
    h = _hash(credential)

    def stands(c):
        r = next((r for r in c['requests'] if hmac.compare_digest(str(r.get('sha256') or ''), h)), None)
        return r, {'state': r.get('state'), 'name': r.get('name')} if r else {'state': 'unknown'}

    r, res = stands(_coop(fdir, now))
    if res['state'] != 'approved' or peek:
        return res

    def fn(c):
        r, res = stands(c)
        if res['state'] != 'approved':
            return res
        person, role = _approved_as(r)
        if role == 'owner' and via is not None and needs_code(via):
            raise MemberError('approved as the owner\'s own device: open this page over Tailscale to finish', 403)
        if role == 'member':         # taken since (the CLI), or approved before R17998 for a member there was
            person = _free_name(fdir, c, person, but=r)
        token = add(fdir, person, now, device=r.get('device') or '', role=role, collected=True)
        r['state'] = 'claimed'
        r['claimed'] = now or time.time()
        return {'state': 'approved', 'name': r['device'] if role == 'owner' else person, 'role': role, 'token': token}
    return _coop_update(fdir, fn, now)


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


# R10169 (plan R10160, overturns R8514 and R10154's per-family switch), R16743 (R16611-15): the machine's https:443
# entry to the console, in one of three states. One console serves every family on this machine on one port, so the
# entry is machine-wide: `public` (Tailscale Funnel; the tailnet reaches it too) while ANY family has its share switch
# on (cooperate.json `enabled`, read even when that family's daemon is down: the console still serves its members);
# else `lan` (`tailscale serve`: the owner's tailnet only) while "My devices" is on (own_devices.json); else `off`.
# A daemon runs funnel_sync after either switch and once at its start (so a reboot or a hand-made `funnel off` heals);
# it does nothing when the entry is already as it should be, and only ever touches the https:443 handler that proxies
# to the console's port. $AB_FUNNEL_AUTO=off: never (the test suite). The last outcome goes into the console's home
# family: _runtime/funnel_auto.json.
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


def _json_in(rc, out):
    """-> the JSON object a tailscale `--json` call printed (a warning on stderr may follow it), None when none."""
    i = (out or '').find('{')
    if rc != 0 or i < 0:
        return None
    try:
        return json.JSONDecoder().raw_decode(out[i:])[0]
    except ValueError:
        return None


def _https443(data, port):
    """-> ('ours' | 'other' | 'none', funnel on?) for https:443 in `tailscale funnel status --json`: ours = every
    handler on it proxies to the console's port."""
    web = {k: v for k, v in (data.get('Web') or {}).items() if str(k).endswith(':443')}
    if not web:
        tcp = (data.get('TCP') or {}).get('443')      # a raw TCP forward on 443 has no web handler
        return ('other' if isinstance(tcp, dict) and tcp.get('TCPForward') else 'none'), False
    targets = [str(h.get('Proxy') or '') for v in web.values() for h in ((v or {}).get('Handlers') or {}).values()
               if isinstance(h, dict)]
    ours = bool(targets) and all(re.search(rf':{port}(/|$)', t) for t in targets)
    return ('ours' if ours else 'other'), any((data.get('AllowFunnel') or {}).get(k) for k in web)


def _entry(exe, port, run):
    """-> ('public' | 'lan' | 'off' | 'other' (443 serves something else), '') or (None, why) when unreadable."""
    rc, out = run([exe, 'funnel', 'status', '--json'], 8)
    data = _json_in(rc, out)
    if not isinstance(data, dict):
        return None, (out or '').strip()[-300:]
    who, on = _https443(data, port)
    return {'none': 'off', 'other': 'other'}.get(who) or ('public' if on else 'lan'), ''


def own_devices_path(fdir):
    return os.path.join(_runtime(fdir), 'own_devices.json')


def own_devices(fdir):
    """R16743: the "My devices" switch, one for this machine -> {'enabled', 't' (when it was last set; None: never)}.
    The newest of the records of this family and those beside it: set_own_devices writes two of them."""
    from .daemon import console
    recs = [_read(own_devices_path(d), {}) for d in [os.path.abspath(fdir)] + console._sibling_dirs(fdir)]
    rec = max((r for r in recs if isinstance(r, dict)), key=lambda r: r.get('t') or 0, default={})
    return {'enabled': bool(rec.get('enabled')), 't': rec.get('t')}


def set_own_devices(fdir, on, now=None):
    """The console only records the wish; a daemon turns the entry (funnel_sync). Written to this page's family and to
    the console's home family, so either one's daemon hears of it and deleting a family does not lose it. Setting it
    again to what it is asks for another try."""
    for d in {os.path.normcase(d): d for d in (os.path.abspath(fdir), _console_home(fdir)[0])}.values():
        os.makedirs(_runtime(d), exist_ok=True)
        _write(own_devices_path(d), {'enabled': bool(on), 't': now or time.time()})
        _ring(d)


def own_devices_handled(fdir, t):
    """-> True when some daemon's funnel_sync already acted on the switch as it was set at `t`."""
    return (_read(funnel_auto_path(fdir), None) or {}).get('devices_t') == t


def tailnet_ready(exe, run=_run_tailscale):
    """What this machine's Tailscale lacks for an https address in the tailnet (`tailscale status --json`, read-only).
    -> {'address': 'https://<name>'} or {'missing': one sentence, 'url'?}."""
    if not exe:
        return {'missing': '这台电脑没装 Tailscale：先安装并登录', 'url': 'https://tailscale.com/download'}
    rc, out = run([exe, 'status', '--peers=false', '--json'], 8)
    st = _json_in(rc, out)
    if not isinstance(st, dict):
        return {'missing': 'Tailscale 没有回应：先打开它再试'}
    state = st.get('BackendState')
    if state in ('NeedsLogin', 'NoState'):
        return {'missing': '这台电脑的 Tailscale 没登录：先登录'}
    if state == 'NeedsMachineAuth':
        return {'missing': '这台电脑还没被批准加入你的 tailnet：先在 Tailscale 管理页批准它',
                'url': 'https://login.tailscale.com/admin/machines'}
    if state != 'Running':
        return {'missing': 'Tailscale 没有连接：先在它的菜单里点连接'}
    names = [n for n in st.get('CertDomains') or [] if n]
    if not names:
        return {'missing': '你的 tailnet 没开 HTTPS 证书：先在 Tailscale 管理页的 DNS 一页打开 HTTPS Certificates',
                'url': 'https://login.tailscale.com/admin/dns'}
    return {'address': 'https://' + names[0]}


def own_devices_status(fdir, run=_run_tailscale):
    """GET /api/own_devices (owner only): the switch, whether a daemon still has to act on it, the entry's state now,
    the address the owner's devices open, what is missing, the daemons' last outcome."""
    dev, last = own_devices(fdir), _read(funnel_auto_path(fdir), None)
    exe, port = _tailscale_exe(), (_console_home(fdir)[1] or {}).get('port')
    ready = tailnet_ready(exe, run)
    return {'enabled': dev['enabled'], 'pending': bool(dev['t']) and (last or {}).get('devices_t') != dev['t'],
            'state': (_entry(exe, port, run)[0] if exe and port else None) or 'unknown',
            'address': ready.get('address'), 'missing': ready.get('missing'), 'url': ready.get('url'), 'last': last}


def own_devices_op(fdir, op, now=None, run=_run_tailscale):
    """POST /api/own_devices {op: enable | disable}. -> own_devices_status."""
    if op not in ('enable', 'disable'):
        raise MemberError('op must be enable or disable')
    set_own_devices(fdir, op == 'enable', now)
    return own_devices_status(fdir, run)


_ENTRY_CMD = {'public': ['funnel', '--bg', '--yes'], 'lan': ['serve', '--bg', '--yes'],
              'off': ['funnel', '--yes', '--https=443', 'off']}
_ENTRY_ACTION = {'public': 'on', 'lan': 'lan', 'off': 'off'}


def funnel_sync(fdir, run=_run_tailscale, now=None):
    """R10169, R16743: bring the https:443 entry to what the switches ask for (public / lan / off, above). `serve` on a
    public entry takes it back to the tailnet in one step (it drops AllowFunnel, the handler stays). After a change
    the state is read again: it is ok only when it is what was asked. -> {'action': none|on (public)|lan|off|skip, 'ok',
    'message', 'url'?, 'want', 'was', 'devices_t', 't'}; written to funnel_auto.json."""
    if os.environ.get('AB_FUNNEL_AUTO') == 'off':
        return {'action': 'skip', 'ok': True, 'message': 'AB_FUNNEL_AUTO=off'}
    home, rec = _console_home(fdir)
    port, exe = (rec or {}).get('port'), _tailscale_exe()
    os.makedirs(_runtime(home), exist_ok=True)
    with FileLock(os.path.join(_runtime(home), 'funnel.lock'), timeout=FUNNEL_RUN_TIMEOUT * 3):
        # read under the lock: a sync that waited for another one must not act on switches turned since
        dev = own_devices(fdir)
        sharing = [os.path.basename(d) for d in sharing_families(fdir)]
        want = 'public' if sharing else 'lan' if dev['enabled'] else 'off'
        res = {'want': want, 'sharing': sharing, 'devices_t': dev['t'], 't': now or time.time()}
        path = os.path.join(_runtime(home), 'funnel_auto.json')
        entry = 'Funnel' if want == 'public' else '内网入口'
        if not exe or not port:
            why = '这台电脑没装 Tailscale' if not exe else '没找到控制台的端口（控制台没启动过）'
            res.update(action='skip', ok=want == 'off', message='' if want == 'off' else f'{why}，没法打开 {entry}')
        else:
            was, why = _entry(exe, port, run)
            res['was'] = was
            if was is None:
                res.update(action='skip', ok=False, message='读不到 Tailscale 的 443 端口状态：' + why)
            elif was == want or was == 'other' and want == 'off':
                res.update(action='none', ok=True, message='')     # written too: clears an old failure
                prev = _read(path, None)
                if isinstance(prev, dict) and prev.get('ok') and prev.get('want') == want:    # keep what was done last
                    res = dict(prev, action='none', sharing=sharing, devices_t=dev['t'])
            elif was == 'other':
                res.update(action='skip', ok=False, message='Tailscale 的 443 端口已经转发给别的服务，没有改动它；要让'
                           + ('别人' if want == 'public' else '你的设备') + '连上看板，先关掉那个设置，再运行 tailscale '
                           + f"{'funnel' if want == 'public' else 'serve'} --bg {port}")
            else:
                # taking a public entry back never waits for what is missing: only opening one asks first
                lack = tailnet_ready(exe, run) if want == 'lan' and was == 'off' else {}
                if lack.get('missing'):
                    res.update(action='skip', ok=False, message='没能打开内网入口：' + lack['missing'],
                               **({'url': lack['url']} if lack.get('url') else {}))
                else:
                    res.update(_turn_entry(exe, port, want, was, sharing, run))
        _funnel_cache.clear()
        _write(path, res)
    _ring(home, console_only=True)
    return res


def _member_rows(fdir):
    """R17998: the Members list, one entry per device: its listing() row, and while it is not revoked `executor`
    (R14501: online / offline / never), `executors` (the rows of its executors' tokens that work) and `settings`."""
    ex, rows = executor_state(fdir), listing(fdir)
    return [r if r['revoked'] else dict(
        r, executor=ex.get(r['name']), settings=settings(fdir, r['name']),
        executors=[x for x in rows if x['role'] == 'executor' and x['name'] == r['name'] and not x['revoked']])
        for r in rows if r['role'] == 'member' and r['name']]


def _turn_entry(exe, port, want, was, sharing, run):
    """Run the one command that takes the entry from `was` to `want`, then read it again. -> funnel_sync's fields."""
    rc, out = run([exe] + _ENTRY_CMD[want] + ([str(port)] if want != 'off' else []), FUNNEL_RUN_TIMEOUT)
    got, why = _entry(exe, port, run)
    url = re.search(r'https://login\.tailscale\.com/\S+', out or '')
    said = (out or '').strip()[-300:]
    what = {'public': '打开 Funnel', 'lan': '打开内网入口',
            'off': '关闭 Funnel' if was == 'public' else '关闭内网入口'}[want]
    if got == want:
        msg = (f'已自动{what}（有族在共享：' + '、'.join(sharing) + '）' if want == 'public' else
               f'已自动{what}（本机没有族在共享' + ('' if was == 'public' else '，“我的设备”也关着') + '）' if want == 'off' else
               '本机没有族在共享了，已关掉公网入口，只留内网（“我的设备”开着）' if was == 'public' else
               f'已自动{what}（“我的设备”开着）')
    elif want != 'public' and got == 'public':
        msg = ('公网入口没关掉，从公网仍能连到控制台。请在这台电脑上运行 tailscale funnel --https=443 off'
               + (f'。Tailscale 的回答：{said}' if said else ''))
    elif got is None:
        msg = f'自动{what}后读不到 443 端口的状态，没法确认' + ('公网入口已关' if was == 'public' else '是否成功') + f'：{why}'
    elif rc is None:
        msg = (f'自动{what}卡住了：Tailscale 在等你在它的网页上允许' + (' Funnel（HTTPS 证书和 funnel 节点权限）'
               if want == 'public' else '（HTTPS 证书）') + '，打开下面的链接允许后，下次切换或守护进程重启时会再试')
    else:
        msg = f'自动{what}失败：' + (said or f'443 端口现在的状态是 {got}')
    return dict({'action': _ENTRY_ACTION[want], 'ok': got == want, 'message': msg},
                **({'url': url.group(0).rstrip('.,;)')} if url and got != want else {}))


def _beside(fdir):
    from .daemon import console
    return console._sibling_dirs(fdir)


def _owner_devices(fdir, now=None):
    """R16742: the owner's devices: this computer first (LOCAL_ID, not revocable), then the registered ones. R17998:
    those registered on the boards beside this one too (`family`: which), as the token of any of them opens them
    all (ui/server._who)."""
    try:
        made = os.path.getmtime(owner_token_path(fdir))
    except OSError:
        made = None
    here = {'id': LOCAL_ID, 'name': OWNER, 'device': '', 'role': 'owner', 'created': made, 'used': None,
            'expires': None, 'expired': False, 'revoked': None}
    return [here] + [r for r in listing(fdir, now) if r['name'] == OWNER] + [
        dict(r, family=os.path.basename(d)) for d in _beside(fdir) for r in listing(d, now) if r['role'] == 'owner']


def _revoke_here(fdir, name, rid, now):
    """The console's Revoke: a token of this board, or one of the owner's devices registered on a board beside it."""
    if revoke(fdir, name, now, id=rid):
        return True
    return bool(rid and not name) and any(
        revoke(d, OWNER, now, id=rid) for d in _beside(fdir)
        if any(r['id'] == rid and r['role'] == 'owner' for r in listing(d, now)))


def cooperate_status(fdir, now=None):
    """The owner's view: switch, code, address, pending / approved-not-claimed requests, the owner's devices and the
    members (no hashes, no tokens), Funnel state. R16742: a pending row carries `may_be_owner` and `member_name`
    (R17998: what it would be called as a member)."""
    c = _coop(fdir, now)

    def row(r):
        out = {k: r.get(k) for k in ('id', 'name', 'device', 'via', 'addr', 'role', 'created', 'decided')}
        if r.get('state') == 'pending':
            out.update(via=r.get('via') or 'public', member_name=_free_name(fdir, c, r.get('device') or r.get('name')),
                       may_be_owner=may_be_owner(r))
        return out
    return {'owner': {'devices': _owner_devices(fdir)},
            'enabled': c['enabled'], 'code': c.get('code') if c['enabled'] else None, 'public_url': PUBLIC_URL,
            'switching': switch_pending(fdir), 'last_switch': c.get('last_switch'),      # R9104-1
            'pending': [row(r) for r in c['requests'] if r.get('state') == 'pending'],
            'approved': [row(r) for r in c['requests'] if r.get('state') == 'approved'],
            'members': _member_rows(fdir), 'funnel': funnel_status(), 'max_pending': MAX_PENDING,
            'funnel_auto': _read(funnel_auto_path(fdir), None)}                 # R10169: the daemons' last try


def cooperate_brief(fdir):
    """R8635-2: what /api/state carries for the owner's ⚙ red dot: {'enabled', 'pending' (count)}; one small file
    read, no tailscale call (cooperate.json sits in _runtime/, so the state cache sees it change)."""
    c = _coop(fdir)
    return {'enabled': c['enabled'], 'pending': sum(r.get('state') == 'pending' for r in c['requests']),
            'switching': switch_pending(fdir)}          # R9104-1: the page redraws the section while it is set


def cooperate_op(fdir, op, rid=None, name=None, now=None, role=None, key=None, value=None):
    """POST /api/cooperate: enable | disable (R9104-1: a request the daemon carries out) | regen | approve (id, role:
    owner | member) | reject (id) | revoke (id: that one token; name: a member) | set (R16744: name, key = host_runs
    | can_code, value). -> the new status."""
    if op in ('enable', 'disable'):
        request_switch(fdir, op, now)
    elif op == 'regen':
        regen(fdir)
    elif op in ('approve', 'reject'):
        decide(fdir, rid or '', op == 'approve', now, role)
    elif op == 'revoke':
        if not _revoke_here(fdir, name, rid, now):
            raise MemberError(f'no active token {rid}' if rid else f'no active member {name}')
    elif op == 'set':
        set_setting(fdir, name or '', key, value)
    else:
        raise MemberError('op must be enable, disable, regen, approve, reject, revoke or set')
    return cooperate_status(fdir, now)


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
    _ring(fdir, console_only=True)   # R14997 (R14493): the applicant's open pages show `joined` now


def joining_status(fdir):
    """-> what the page shows: {'state': 'none'} or {state, name, url, family, created, error?} (no secrets)."""
    j = _joining(fdir)
    if not j:
        return {'state': 'none'}
    return {k: j.get(k) for k in ('state', 'name', 'url', 'family', 'created', 'error') if j.get(k) is not None}


def join_apply(fdir, code, name='', url=None, now=None, post=None, device=''):
    """Send a join request to the host at `url` (default PUBLIC_URL). -> joining_status. Refused while a request
    is waiting or this family is already joined (forget it first). `device`: this computer's name (R17998: the member
    the host makes of it; `name`: the same, from an older caller). The host may number it: its claim answer says."""
    post = post or _post_json
    url = _check_host_url(url or PUBLIC_URL)
    device = _need_device(device or name)
    name = _as_name(device)         # sent beside it: a host from before R17998 asks for one
    code = _norm_code(code)
    if not code:
        raise MemberError('the code: the 8 characters the board owner gave you')
    j = _joining(fdir)
    if j and j.get('state') in ('pending', 'joined'):
        raise MemberError('a join request is already waiting' if j['state'] == 'pending'
                          else f'already joined {j.get("url")}: leave it first', 409)
    cred = secrets.token_urlsafe(24)
    status, res = post(url + '/api/join/apply', {'code': code, 'name': name, 'device': device, 'credential': cred})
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


def joining_op(fdir, op, code=None, name=None, url=None, now=None, device=None):
    """POST /api/joining (the applicant's console, owner only): apply | check | forget. (R10564-6: no 'open': the
    shared board is an item in this console's family picker; the token never goes into a link.)"""
    if op == 'apply':
        res = {'joining': join_apply(fdir, code, name if isinstance(name, str) else '', url, now,
                                     device=device or '')}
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
    a.add_argument('name', help=f'the new member: one device ({OWNER} = the owner; an executor: whom it works for)')
    a.add_argument('--device', default='', help='the name of the owner\'s device or of the executor\'s machine')
    a.add_argument('--role', default='member', choices=list(PREFIXES))
    sub.add_parser('list')
    r = sub.add_parser('revoke', help='a member (its executors too), or one token by --id')
    r.add_argument('name', nargs='?')
    r.add_argument('--id', help='the one token to revoke (from `list`)')
    st = sub.add_parser('set', help='turn one of a member\'s switches')
    st.add_argument('name')
    st.add_argument('key', choices=SETTINGS)
    st.add_argument('value', choices=['on', 'off'])
    c = sub.add_parser('coordinator', help='show / set this family\'s coordinator address')
    c.add_argument('op', nargs='?', default='show', choices=['show', 'public', 'join', 'local'])
    c.add_argument('args', nargs='*')
    ns = ap.parse_args(argv)
    f = ns.family_dir
    try:
        if ns.cmd == 'add':
            print(add(f, ns.name, device=ns.device, role=ns.role))
            print(f'(token for {ns.name}: give it to them privately; it is not stored and cannot be shown again)',
                  file=sys.stderr)
        elif ns.cmd == 'list':
            for m in listing(f):
                state = 'revoked ' + time.strftime('%Y-%m-%d', time.localtime(m['revoked'])) if m['revoked'] else \
                    'expired' if m['expired'] else 'active'
                print(f"{m['name']}\t{state}\tsince {time.strftime('%Y-%m-%d', time.localtime(m['created'] or 0))}"
                      f"\t{m['role']}\t{m['device'] or '-'}\t{m['id']}")
        elif ns.cmd == 'revoke':
            if not revoke(f, ns.name, id=ns.id):
                raise MemberError(f'no active token {ns.id}' if ns.id else f'no active member {ns.name}')
            print(f'revoked {ns.id or ns.name}')
        elif ns.cmd == 'set':
            print(json.dumps(set_setting(f, ns.name, ns.key, ns.value == 'on')))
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
