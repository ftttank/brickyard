"""Worker accounts (R478): named credentials the user switches between in the console settings drawer.

One file for every family on this machine, next to config.toml and the global policy:
`~/.config/brickyard/accounts.json` ($AB_ACCOUNTS overrides the path; 0/off/none = no accounts)

    {"current": "<name>" | null, "accounts": {"<name>": {"token": "<secret>"}}}

`current` null (or naming an account that is gone) = the worker CLI's own login, as before this file existed.
An adapter that supports accounts (manifest `"accounts": true`) reads `current()` / `token()` every time it
builds a child environment, so a switch applies to the next worker that starts: no daemon restart. R1336: it
applies to new work only. The daemon hands every instance its own account (env AB_ACCOUNT, "default" = the
CLI's own login) on each turn, and an instance that picks up an item an earlier instance worked on (or takes
over in a rotation) gets that one's account, unless it was removed or is over its plan limit. What the
token is and how it is handed to the worker is the adapter's business (its manifest's `account_help` says
how to get one).
The token never leaves this file: views list names only, logs and registries carry the account name.
"""
import json
import os
import re

from .control.common import read_json

NAME_RE = re.compile(r'^[\w.@+-]{1,40}$')
RESERVED = ('default',)   # the settings drawer shows the CLI's own login under this word


class AccountError(Exception):
    """A bad name/token, an unknown account, or accounts switched off."""


def path():
    """The accounts file, or None when $AB_ACCOUNTS turns accounts off."""
    p = os.environ.get('AB_ACCOUNTS')
    if p is not None:
        return None if p.strip().lower() in ('', '0', 'off', 'none') else os.path.abspath(os.path.expanduser(p))
    return os.path.join(os.path.expanduser('~'), '.config', 'brickyard', 'accounts.json')


def load():
    """-> {'current': name | None, 'accounts': {name: {'token': str}}}; a missing or broken file is empty."""
    p = path()
    raw = read_json(p, None) if p else None
    accts = {}
    if isinstance(raw, dict) and isinstance(raw.get('accounts'), dict):
        for name, a in raw['accounts'].items():
            if isinstance(a, dict) and isinstance(a.get('token'), str) and a['token'].strip():
                accts[str(name)] = dict(a, token=a['token'].strip())
    cur = raw.get('current') if isinstance(raw, dict) else None
    mdl = raw.get('model') if isinstance(raw, dict) else None
    out = {'current': cur if cur in accts else None, 'accounts': accts}
    if isinstance(mdl, str) and mdl.strip():
        out['model'] = mdl.strip()
    return out


def model():
    """R687: the worker model chosen in the settings drawer, or None = the CLI's default."""
    return load().get('model')


def set_model(name, allowed=()):
    """Choose the worker model (None / '' = the CLI's default); `allowed` = the adapter manifest's list.
    Applies to the next worker that starts."""
    name = (name or '').strip() or None
    if name is not None and name not in allowed:
        raise AccountError(f'model must be one of: {", ".join(allowed) or "(none offered)"}')
    data = load()
    data.pop('model', None)
    if name:
        data['model'] = name
    _save(data)
    return name


def names():
    return sorted(load()['accounts'])


def current():
    """The selected account's name, or None = the worker CLI's own login."""
    return load()['current']


def token(name):
    a = load()['accounts'].get(name)
    return a['token'] if a else None


def _save(data):
    p = path()
    if not p:
        raise AccountError('accounts are switched off ($AB_ACCOUNTS)')
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    os.replace(tmp, p)
    return p


def use(name):
    """Select `name` (None / '' / 'default' = the CLI's own login). -> the selected name or None."""
    name = (name or '').strip()
    data = load()
    if not name or name in RESERVED:
        name = None
    elif name not in data['accounts']:
        raise AccountError(f'no account {name!r} (have: {", ".join(sorted(data["accounts"])) or "none"})')
    data['current'] = name
    _save(data)
    return name


def add(name, tok):
    """Store (or replace the token of) account `name`. Does not select it."""
    name, tok = (name or '').strip(), (tok or '').strip()
    if not NAME_RE.match(name) or name in RESERVED:
        raise AccountError('account name: 1-40 letters, digits or . _ @ + - (not "default")')
    if not tok or re.search(r'\s', tok):
        raise AccountError('token is required (one line, no spaces)')
    data = load()
    data['accounts'][name] = {'token': tok}
    _save(data)
    return name


def remove(name):
    """Delete account `name`; if it was selected, the CLI's own login is selected again."""
    name = (name or '').strip()
    data = load()
    if name not in data['accounts']:
        raise AccountError(f'no account {name!r}')
    del data['accounts'][name]
    if data['current'] == name:
        data['current'] = None
    _save(data)
    return name
