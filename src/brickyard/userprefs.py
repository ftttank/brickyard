"""The user's cross-family habits (R1886/R2006=A): one `[user]` section for the whole machine, read by every
family's daemon and put into every instance brief. A family's own rules stay in its task_plan Direction.

File: $AB_USER_CONFIG, else ~/.config/brickyard/config.toml (the same file identity.py reads; the adapter's
$AB_CONFIG is not used here, so a family's shim config never hides the user's section). Keys, all optional:

  [user]
  language     = "item"        # "item": answer in the language the item is written in; or a fixed one, e.g. "zh"
  explain_in   = "result"      # "result": explanations/summaries go in --result, no new .md unless asked; "file"
  ask_user_for = ["scope", "permissions", "irreversible", "money"]   # (G1) what only the user decides
  style        = "..."         # (G7) how to write to the user, one or two sentences
(R2472: the `principles` key is gone: a judgment a tool can see the moment of is a Just-in-time skill; an old
 `principles = [...]` line in the file is ignored.)

A missing file, section or key falls back to the built-in default, which is the text briefs carried before.
"""
import os

try:
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

LANG_NAMES = {'zh': 'Chinese', 'en': 'English', 'ja': 'Japanese', 'ko': 'Korean', 'de': 'German', 'fr': 'French',
              'es': 'Spanish'}
ASK_TEXT = {
    'scope': 'it changes the goal or scope',
    'permissions': 'widens permissions or touches hooks / home config',
    'irreversible': 'is irreversible (deleting data or history, publishing, sending)',
    'money': 'spends money',
}
DEFAULTS = {
    'language': 'item',
    'explain_in': 'result',
    'ask_user_for': ['scope', 'permissions', 'irreversible', 'money'],
    'style': ('Write the answer itself to the user, in plain words, not just a pointer; do not ask the user '
              'technical details: decide them yourself and write the reason.'),
}


def path():
    return os.environ.get('AB_USER_CONFIG') or os.path.join(os.path.expanduser('~'), '.config', 'brickyard',
                                                            'config.toml')


def load(p=None):
    """-> the [user] section merged over DEFAULTS. A broken file counts as missing (a brief must still go out)."""
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()}
    p = p or path()
    if not (tomllib and os.path.isfile(p)):
        return out
    try:
        with open(p, 'rb') as fh:
            sec = tomllib.load(fh).get('user') or {}
    except (OSError, ValueError):
        return out
    for k in DEFAULTS:
        v = sec.get(k)
        if k == 'ask_user_for':
            if isinstance(v, list):
                out[k] = [str(x) for x in v]
        elif isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


def language_text(prefs):
    lang = prefs['language']
    if lang == 'item':
        return ("write results and questions in the item's language (a Chinese item gets a Chinese answer, even "
                "when the material is English)")
    return f'write results and questions in {LANG_NAMES.get(lang, lang)}, whatever the language of the material'


def explain_text(prefs):
    if prefs['explain_in'] == 'file':
        return 'longer explanations and summaries may go in a file; name it in --result'
    return 'explanations and summaries go in --result, not in a new .md file, unless a file is asked for'


def prefs_text(prefs=None):
    """The preferences sentence of a brief (language, where explanations go, G7 style)."""
    prefs = prefs or load()
    return f"{language_text(prefs)}; {explain_text(prefs)}. {prefs['style']}"


def ask_user_text(prefs=None, texts=None):
    """(G1) the list after 'only these do': which kinds of item go to the user. Unknown keys are taken as text.
    `texts` (R585): {key: text} replacing the text of some keys (the brief merges in what the family policy says
    about the same thing, so it is not said twice)."""
    prefs = prefs or load()
    parts = [(texts or {}).get(k) or ASK_TEXT.get(k, k) for k in prefs['ask_user_for']]
    if not parts:
        return 'nothing: decide everything yourself and write the reason'
    return ', '.join(parts[:-1]) + (' or ' if len(parts) > 1 else '') + parts[-1]


# R2458: the console's "User preferences" box edits this file as text. Only these [user] keys may change
# there: `ask_user_for` (what instances must ask you) is a guard, and the other keys of the file
# (instance_cmd / plan_cmd run commands, family_roots) are not preferences, while POST /api/userprefs is
# reachable by any local process (as set_policy refuses require_approval); change those by hand in the file.
EDITABLE = ('language', 'explain_in', 'style')


def text_and_base(p=None):
    """-> (file text, base): base = sha256 of the text ('' for a missing file), handed back on save so a save
    over a file changed meanwhile (by hand, in an editor) is refused instead of overwriting it."""
    import hashlib
    p = p or path()
    try:
        with open(p, encoding='utf-8', newline='') as fh:
            text = fh.read()
    except OSError:
        return '', ''
    return text, hashlib.sha256(text.encode('utf-8')).hexdigest()


def _rest(doc):
    """Everything but the editable [user] keys (an empty [user] counts as none)."""
    out = {k: v for k, v in doc.items() if k != 'user'}
    user = {k: v for k, v in (doc.get('user') or {}).items() if k not in EDITABLE} \
        if isinstance(doc.get('user'), dict) else doc.get('user')
    if user:
        out['user'] = user
    return out


def save_text(new, base, p=None):
    """R2458: replace the file with `new` (the console's text box). Refused (ValueError, nothing written) when
    `new` is not valid TOML, an editable key has the wrong type, or anything outside EDITABLE changed.
    LookupError when the file changed since `base` was read. -> sorted names of the [user] keys that changed
    (possibly [] when only comments changed), None when `new` equals the file (nothing written)."""
    import tempfile
    if tomllib is None:     # pragma: no cover
        raise ValueError('this Python has no tomllib, so the file cannot be checked; edit it by hand')
    p = p or path()
    old, cur = text_and_base(p)
    if (base or '') != cur:
        raise LookupError(f'{p} changed since the box was loaded; reload the settings and edit again')
    try:
        doc = tomllib.loads(new)
    except ValueError as e:
        raise ValueError(f'not valid TOML: {e}') from None
    try:
        before = tomllib.loads(old) if old else {}
    except ValueError:
        before = None
    if before is None or _rest(doc) != _rest(before):
        what = 'the file is not valid TOML now, so' if before is None else 'only'
        raise ValueError(f'{what} [user] {", ".join(EDITABLE)} can be changed here; ask_user_for and the '
                         f'other keys (instance_cmd, plan_cmd, family_roots, ...) are edited by hand in {p}')
    sec = doc.get('user') or {}
    for k in ('language', 'explain_in', 'style'):
        if k in sec and not isinstance(sec[k], str):
            raise ValueError(f'[user] {k} must be a string')
    prev = (before or {}).get('user') or {}
    changed = sorted(k for k in EDITABLE if sec.get(k) != prev.get(k))
    if new == old:
        return None
    d = os.path.dirname(os.path.abspath(p))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.config-', suffix='.toml', dir=d)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as fh:
            fh.write(new)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return changed
