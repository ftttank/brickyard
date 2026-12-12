"""Adapter packaging contract + auto-discovery + `ab adapter` CLI (R2857, from R2839: make a real backend port
usable and let the settings choose which worker to use).

An agent backend is a Runtime adapter: a folder under `<repo>/adapters/<vendor>/` with a Python class that
implements `brickyard.runtime.Runtime`, wired through policy.json `runtime = {adapter, options}` and loaded by
`runtime.load_runtime` (see docs/adapters.md). This module adds the missing
"drop a folder in and it connects" pieces:

- **manifest contract** — each `adapters/<vendor>/adapter.json` declares the adapter so it can be discovered and
  selected without reading its code. Fields:
    name         (optional) display/selector name; defaults to the folder name.
    runtime      (required)  "file.py:Class" relative to THIS folder, or an installed "module:Class".
    options      (optional)  object of default options passed to Class(**options).
    credentials  (optional)  what env vars / secret files the adapter needs (string or list), for the operator.
    install      (optional)  install steps (string or list of commands), for the operator.
    description  (optional)  one line about the adapter.
    accounts     (optional)  true: the adapter starts workers under the account selected in brickyard.accounts
                             (R478); the settings drawer then shows the account picker.
    account_help (optional)  one line on how to get a token for another account (shown in that picker).
    models       (optional)  model names the settings drawer offers in its Model dropdown (R687).
    api_key      (optional)  {env: [names], file: path, label, url}: where the adapter reads its API key. The VS Code
                             extension's backend picker asks for a key it finds in neither place and writes it to
                             `file`.
    login        (optional)  {check: [args], command: [args]}: the agent CLI's own sign-in. `check` exits 0 when
                             signed in; otherwise the VS Code extension's backend picker offers to run `command` in
                             a terminal.
- **auto-discovery** — `discover(repo_root)` scans `adapters/*/adapter.json`, parses + validates each, and
  resolves `runtime` into the "adapters/<vendor>/file.py:Class" (repo-relative) string `load_runtime` wants.
  A broken manifest is returned with a clear `error` string instead of being skipped silently.
- **`ab adapter` CLI** — `list` (discovered adapters + the one policy.json selects), `use <name|folder>
  [--option k=v]` (point policy.json runtime at it, safely preserving the rest of policy.json), `add <folder>
  [--name N]` (copy an external adapter folder into `adapters/` so it becomes discoverable).
"""
import json
import os
import shutil
import sys

from .control.common import read_json

# Repo root = three levels up from src/brickyard/adapters.py (…/brickyard). The adapters/ folder lives here.
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MANIFEST = 'adapter.json'


class AdapterError(Exception):
    """A manifest is malformed, or an `ab adapter` request cannot be carried out."""


def adapters_dir(repo_root=None):
    return os.path.join(repo_root or REPO, 'adapters')


def _resolve_runtime(runtime, folder):
    """A manifest `runtime` -> the spec `load_runtime` wants (base_dir = the brickyard repo root).

    "file.py:Class" relative to the adapter folder -> "adapters/<folder>/file.py:Class" (posix).
    An absolute "…/file.py:Class" or an installed "module:Class" is kept unchanged.
    """
    if not isinstance(runtime, str) or ':' not in runtime.replace(':\\', '').replace(':/', ''):
        raise AdapterError(f'runtime {runtime!r}: use "file.py:Class" (relative to the adapter folder) '
                           'or an installed "module:Class"')
    target, _, cls = runtime.rpartition(':')
    if not cls:
        raise AdapterError(f'runtime {runtime!r}: missing :Class')
    if target.endswith('.py') and not os.path.isabs(target):
        return 'adapters/' + folder + '/' + target.replace('\\', '/') + ':' + cls
    return runtime


def load_manifest(path, folder=None):
    """Parse + validate one adapter.json. Returns a dict (folder, name, manifest_path, manifest, adapter,
    options, credentials, install, description). Raises AdapterError on a bad manifest."""
    folder = folder or os.path.basename(os.path.dirname(path))
    raw = read_json(path, None)
    if raw is None:
        raise AdapterError(f'{path}: missing or not valid JSON')
    if not isinstance(raw, dict):
        raise AdapterError(f'{path}: must be a JSON object')
    name = raw.get('name') or folder
    if not isinstance(name, str) or not name.strip():
        raise AdapterError(f'{path}: "name" must be a non-empty string')
    if 'runtime' not in raw:
        raise AdapterError(f'{path}: missing required "runtime" ("file.py:Class" relative to the folder)')
    adapter = _resolve_runtime(raw['runtime'], folder)
    opts = raw.get('options', {})
    if not isinstance(opts, dict):
        raise AdapterError(f'{path}: "options" must be an object')
    return {
        'folder': folder,
        'name': name.strip(),
        'manifest_path': path,
        'manifest': raw,
        'adapter': adapter,
        'options': {k: v for k, v in opts.items() if not str(k).startswith('_')},
        'credentials': raw.get('credentials'),
        'install': raw.get('install'),
        'description': raw.get('description') or '',
    }


def discover(repo_root=None):
    """Scan `<repo>/adapters/*/adapter.json`. Returns a list sorted by folder; a bad manifest is included with
    its `error` set (and adapter/options left empty) rather than dropped."""
    out = []
    d = adapters_dir(repo_root)
    if not os.path.isdir(d):
        return out
    for folder in sorted(os.listdir(d)):
        sub = os.path.join(d, folder)
        path = os.path.join(sub, MANIFEST)
        if not os.path.isdir(sub) or not os.path.isfile(path):
            continue
        try:
            out.append(dict(load_manifest(path, folder), error=None))
        except AdapterError as e:
            out.append({'folder': folder, 'name': folder, 'manifest_path': path, 'manifest': None,
                        'adapter': None, 'options': {}, 'credentials': None, 'install': None,
                        'description': '', 'error': str(e)})
    return out


def find(name, repo_root=None):
    """The one adapter whose folder or name matches (folder wins on a tie). Raises AdapterError if none/ambiguous."""
    found = discover(repo_root)
    hits = [a for a in found if a['folder'] == name] or [a for a in found if a['name'] == name]
    if not hits:
        avail = ', '.join(a['folder'] for a in found) or '(none)'
        raise AdapterError(f'no adapter {name!r} under {adapters_dir(repo_root)} (available: {avail})')
    if len(hits) > 1:
        raise AdapterError(f'{name!r} is ambiguous: {", ".join(a["folder"] for a in hits)} — use the folder name')
    a = hits[0]
    if a['error']:
        raise AdapterError(f'adapter {name!r} has a bad manifest: {a["error"]}')
    return a


# ---- the policy file's runtime (safe read/modify/write, preserving the rest) -------------------------------------

def set_runtime(family_dir, adapter, options):
    """Point the family's runtime at `adapter` with `options`, keeping every other key: written to the policy
    file's `families.<name>.runtime` (R752; R4805=A: there is no per-family policy.json). Raises AdapterError if
    the policy file is off or not a JSON object. -> the file path."""
    from .daemon import policy as _pol
    try:
        return _pol.set_family_key(family_dir, 'runtime', {'adapter': adapter, 'options': options})
    except _pol.UsageError as e:
        raise AdapterError(str(e)) from None


def current_adapter(family_dir):
    """The adapter string policy.json selects, or None (then the daemon falls back to adapters/default_runtime.json)."""
    from .daemon.policy import read_policy_raw   # R4805: the policy file (top level < families.<name>)
    try:
        raw = read_policy_raw(family_dir)
    except Exception:
        raw = {}
    rt = raw.get('runtime') if isinstance(raw, dict) else None
    return rt.get('adapter') if isinstance(rt, dict) else None


def _manifest_of(adapter, repo_root=None):
    """The manifest dict of the adapter `adapter` (the policy.json runtime string; None = the repo default)."""
    if not adapter:
        from .daemon.policy import default_runtime
        adapter = (default_runtime() or {}).get('adapter')
    try:
        return next((a['manifest'] for a in discover(repo_root) if a['adapter'] == adapter and a['manifest']),
                    {}) if adapter else {}
    except Exception:
        return {}


def supports_accounts(adapter, repo_root=None):
    """R478: True when the adapter says in its manifest (`"accounts": true`) that it runs workers under the
    account selected in brickyard.accounts."""
    return _manifest_of(adapter, repo_root).get('accounts') is True


def account_help(adapter, repo_root=None):
    """R478: the manifest's one line on how to get a token for another account (shown under "Add an account")."""
    h = _manifest_of(adapter, repo_root).get('account_help')
    return h if isinstance(h, str) else ''


def account_models(adapter, repo_root=None):
    """R687: the model names the manifest offers in the settings drawer's Model dropdown (`"models": [...]`)."""
    m = _manifest_of(adapter, repo_root).get('models')
    return [x for x in m if isinstance(x, str)] if isinstance(m, list) else []


def account_efforts(adapter, model=None, repo_root=None):
    """R4221: the effort levels the manifest offers for `model` (None/'' = the default model): its
    `model_efforts[model]` when listed, else `efforts`. [] = the adapter takes no effort (the picker hides)."""
    man = _manifest_of(adapter, repo_root)
    per = man.get('model_efforts')
    m = per.get(model) if isinstance(per, dict) and model else None
    if not isinstance(m, list):
        m = man.get('efforts')
    return [x for x in m if isinstance(x, str)] if isinstance(m, list) else []


def effort_table(adapter, repo_root=None):
    """R4221: {'*': the levels for any model, <model>: its own levels (only where the manifest lists them)}."""
    out = {'*': account_efforts(adapter, None, repo_root)}
    for m in account_models(adapter, repo_root):
        lv = account_efforts(adapter, m, repo_root)
        if lv != out['*']:
            out[m] = lv
    return out


def default_effort(adapter, model=None, repo_root=None):
    """R4221: the effort a task without its own pick runs at (the manifest's `default_effort`, e.g. medium),
    or None when that model does not take it (no --effort at all: the CLI's own default)."""
    d = _manifest_of(adapter, repo_root).get('default_effort')
    return d if isinstance(d, str) and d in account_efforts(adapter, model, repo_root) else None


def current_account(adapter, repo_root=None):
    """R478: the account this adapter's workers start under now (a name), or None: the CLI's own login, or
    an adapter without accounts. For readers that have no loaded runtime (console views, `status`)."""
    if not supports_accounts(adapter, repo_root):
        return None
    from . import accounts
    return accounts.current()


def _parse_option(kv):
    """"key=value" -> (key, value); value is JSON when it parses (int/bool/null/list), else the raw string."""
    if '=' not in kv:
        raise AdapterError(f'--option {kv!r}: use key=value')
    k, _, v = kv.partition('=')
    k = k.strip()
    if not k:
        raise AdapterError(f'--option {kv!r}: empty key')
    try:
        return k, json.loads(v)
    except (ValueError, TypeError):
        return k, v


# ---- `ab adapter` CLI ------------------------------------------------------------------------------------------

def _fmt(x):
    if x is None:
        return ''
    if isinstance(x, (list, tuple)):
        return '; '.join(str(i) for i in x)
    return str(x)


def cli_adapter(a, who):
    """Handle `ab adapter list|use|add`. `a` is the parsed argparse namespace; `who` is identity.resolve(...)."""
    repo = getattr(a, 'repo', None) or REPO
    try:
        if a.adapter_cmd == 'list':
            found = discover(repo)
            fam = os.path.dirname(os.path.abspath(who['board'])) if who.get('board') else None
            cur = current_adapter(fam) if fam else None
            if a.json:
                print(json.dumps({'adapters': found, 'current': cur}, ensure_ascii=False))
                return 0
            if not found:
                print(f'no adapters under {adapters_dir(repo)}')
                return 0
            for ad in found:
                mark = '*' if (cur and ad['adapter'] == cur) else ' '
                if ad['error']:
                    print(f'{mark} {ad["folder"]:<16} !! bad manifest: {ad["error"]}')
                    continue
                desc = f'  {ad["description"]}' if ad['description'] else ''
                print(f'{mark} {ad["folder"]:<16} {ad["adapter"]}{desc}')
                if ad['credentials']:
                    print(f'      credentials: {_fmt(ad["credentials"])}')
                if ad['install']:
                    print(f'      install: {_fmt(ad["install"])}')
            if cur and not any(ad['adapter'] == cur for ad in found):
                print(f'\npolicy.json selects: {cur} (no discovered adapter matches)')
            elif not cur:
                print('\npolicy.json selects: (none) — the daemon falls back to adapters/default_runtime.json')
            return 0

        # use / add need the family dir for policy.json
        if a.adapter_cmd == 'use':
            if not who.get('board'):
                print('ab: adapter use needs the board/family (pass --board or set AB_BOARD)', file=sys.stderr)
                return 2
            fam = os.path.dirname(os.path.abspath(who['board']))
            ad = find(a.name, repo)
            opts = dict(ad['options'])
            for kv in a.option or []:
                k, v = _parse_option(kv)
                opts[k] = v
            path = set_runtime(fam, ad['adapter'], opts)
            print(f'policy.json runtime -> {ad["adapter"]}'
                  + (f' options {json.dumps(opts, ensure_ascii=False)}' if opts else '')
                  + f'\n  ({path}; restart the daemon to load it)')
            return 0

        if a.adapter_cmd == 'add':
            src = os.path.abspath(a.folder)
            man = os.path.join(src, MANIFEST)
            if not os.path.isdir(src) or not os.path.isfile(man):
                raise AdapterError(f'{src} is not an adapter folder (needs an {MANIFEST})')
            parsed = load_manifest(man)
            name = a.name or parsed['folder']
            dest = os.path.join(adapters_dir(repo), name)
            if os.path.abspath(dest) == src:
                raise AdapterError(f'{src} is already under adapters/ (use `ab adapter use {name}`)')
            if os.path.exists(dest) and not a.force:
                raise AdapterError(f'{dest} already exists (use --force to overwrite)')
            if os.path.exists(dest):
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
            print(f'copied adapter into {dest}\n  now select it with: ab adapter use {name}')
            return 0
    except AdapterError as e:
        print(f'ab: {e}', file=sys.stderr)
        return 4
    return 2
