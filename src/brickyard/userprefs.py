"""The user's cross-family habits (R1886/R2006=A): one `[user]` section for the whole machine, read by every
family's daemon and put into every instance brief. A family's own rules stay in its task_plan Direction.

File: $AB_USER_CONFIG, else ~/.config/brickyard/config.toml (the same file identity.py reads; the adapter's
$AB_CONFIG is not used here, so a family's shim config never hides the user's section). Keys, all optional:

  [user]
  language     = "item"        # "item": answer in the language the item is written in; or a fixed one, e.g. "zh"
  explain_in   = "result"      # "result": explanations/summaries go in explain, no new .md unless asked; "file"
  ask_user_for = ["scope", "permissions", "irreversible", "money"]   # (G1) what only the user decides
  style        = ""            # extra notes, default empty: put word for word into every brief (R13678)
(R13678: `style` used to default to a sentence on how to write to the user; that sentence is a working rule, so it
 moved into the principle skills (the explain field's text, start-headless), and `style` is now the user's own
 extra notes, empty unless they add a habit such as "fewer tables". A file still holding the old default counts
 as empty, so the rule is not said twice.)
(R2472: the `principles` key is gone: a judgment a tool can see the moment of is a Just-in-time skill; an old
 `principles = [...]` line in the file is ignored.)

A missing file, section or key falls back to the built-in default, which is the text briefs carried before.
"""
import os

from . import confdir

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
    'style': '',
}
# R13678: the built-in style sentences of the past; a config.toml that still holds one is read as empty style
OLD_STYLE_DEFAULTS = (
    'Write the answer itself to the user, in plain words, not just a pointer; do not ask the user technical '
    'details: decide them yourself and write the reason.',
)


def _norm(s):
    return ' '.join(str(s).split())


def path():
    return os.environ.get('AB_USER_CONFIG') or confdir.config_path('config.toml')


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
    if any(_norm(out['style']) == _norm(d) for d in OLD_STYLE_DEFAULTS):
        out['style'] = ''
    return out


def language_text(prefs):
    lang = prefs['language']
    if lang == 'item':
        return ("write results and questions in the item's language (a Chinese item gets a Chinese answer, even "
                "when the material is English)")
    return f'write results and questions in {LANG_NAMES.get(lang, lang)}, whatever the language of the material'


def explain_text(prefs):
    if prefs['explain_in'] == 'file':
        return 'longer explanations and summaries may go in a file; name it in explain'
    return 'explanations and summaries go in explain, not in a new .md file, unless a file is asked for'


def prefs_text(prefs=None):
    """The preferences sentence of a brief (language, where explanations go, then the user's extra notes, R13678:
    nothing when they wrote none)."""
    prefs = prefs or load()
    style = (prefs.get('style') or '').strip()
    return f"{language_text(prefs)}; {explain_text(prefs)}." + (f' {style}' if style else '')


def ask_user_text(prefs=None, texts=None):
    """(G1) the list after 'only these do': which kinds of item go to the user. Unknown keys are taken as text.
    `texts` (R585): {key: text} replacing the text of some keys (the brief merges in what the family policy says
    about the same thing, so it is not said twice)."""
    prefs = prefs or load()
    parts = [(texts or {}).get(k) or ASK_TEXT.get(k, k) for k in prefs['ask_user_for']]
    if not parts:
        return 'nothing: decide everything yourself and write the reason'
    return ', '.join(parts[:-1]) + (' or ' if len(parts) > 1 else '') + parts[-1]


# R2458/R13679: the console's "User preferences" form (save_values) sets these. Only these [user] keys may change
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


def _key_line(k, v):
    import json
    return f'{k} = {json.dumps(v, ensure_ascii=False)}'   # a JSON string is a valid TOML basic string


def with_values(text, values):
    """R13679: the console's form (no TOML in sight): -> `text` with the [user] keys in `values` (EDITABLE only,
    str) set, every other line kept as it is. An empty value drops the key (back to the default). The result
    still goes through save_text, which refuses it if anything else came out different."""
    import re
    lines = text.split('\n') if text else []
    hdr = re.compile(r'^\s*\[\s*user\s*\]\s*(#.*)?$')
    start = next((i for i, ln in enumerate(lines) if hdr.match(ln)), None)
    if start is None:
        add = [_key_line(k, values[k]) for k in EDITABLE if values.get(k)]
        if not add:
            return text
        if lines and lines[-1] == '':
            lines.pop()
        if lines and lines[-1].strip():
            lines.append('')
        return '\n'.join(lines + ['[user]'] + add) + '\n'
    end = next((i for i in range(start + 1, len(lines)) if re.match(r'^\s*\[', lines[i])), len(lines))
    for k in EDITABLE:
        if k not in values:
            continue
        v = values[k]
        kre = re.compile(r'^\s*' + re.escape(k) + r'\s*=')
        at = next((i for i in range(start + 1, end) if kre.match(lines[i])), None)
        if at is not None:
            if v:
                lines[at] = _key_line(k, v)
            else:
                del lines[at]
                end -= 1
        elif v:
            last = max((i for i in range(start, end) if lines[i].strip()), default=start)
            lines.insert(last + 1, _key_line(k, v))
            end += 1
    return '\n'.join(lines)


def save_values(values, base, p=None):
    """R13679: save the form's [user] language / explain_in / style. ValueError for a key outside EDITABLE or a
    value that is not a string (ask_user_for stays by hand: see EDITABLE). Else as save_text."""
    if not isinstance(values, dict):
        raise ValueError('values must be an object')
    bad = sorted(k for k in values if k not in EDITABLE)
    if bad:
        raise ValueError(f'only [user] {", ".join(EDITABLE)} can be changed here, not {", ".join(bad)}; '
                         f'edit the others by hand in {p or path()}')
    for k, v in values.items():
        if not isinstance(v, str):
            raise ValueError(f'[user] {k} must be a string')
    vals = {k: v.strip() for k, v in values.items()}
    if vals.get('explain_in') and vals['explain_in'] not in ('result', 'file'):
        raise ValueError('[user] explain_in must be "result" or "file"')
    cur = load(p)   # a value the file already gives (or its default) is not written: an untouched form saves nothing
    vals = {k: v for k, v in vals.items() if (v or DEFAULTS[k]) != cur[k]}
    old, _ = text_and_base(p or path())
    return save_text(with_values(old, vals), base, p)


def form(p=None):
    """R13679: what the console's form shows: current values (defaults filled in), the language choices, the
    file's base (handed back on save) and its path (where ask_user_for is changed by hand)."""
    p = p or path()
    _, base = text_and_base(p)
    cur = load(p)
    return {'values': {k: cur[k] for k in EDITABLE}, 'ask_user_for': cur['ask_user_for'],
            'ask_choices': list(ASK_TEXT), 'languages': dict(LANG_NAMES), 'base': base, 'path': p,
            'default_style': DEFAULTS['style']}


def _rest(doc):
    """Everything but the editable [user] keys (an empty [user] counts as none)."""
    out = {k: v for k, v in doc.items() if k != 'user'}
    user = {k: v for k, v in (doc.get('user') or {}).items() if k not in EDITABLE} \
        if isinstance(doc.get('user'), dict) else doc.get('user')
    if user:
        out['user'] = user
    return out


def save_text(new, base, p=None):
    """R2458: replace the file with `new` (save_values' edited text). Refused (ValueError, nothing written) when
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
