"""R9109-2 (the user, R9109 / R9172 / R9197 / R9209, authorized R9214): a result is handed in as one JSON file,
`ab done <id> --fields-file <path>` / `ab wait <id> --on … --fields-file <path>`, and result_schema.json is the
one definition of it: the keys and their order, what is checked, and what the brief says of each field.

`validate` checks a parsed file against the schema and names each problem by its JSON path (`basis[1].from`).
It understands the part of JSON Schema the file uses (type, required, properties, additionalProperties false,
items, minItems / maxItems, minLength / maxLength, pattern); the package has no dependencies, and the common
`jsonschema` library would be the only one. What a schema cannot say (an item id used twice, an `after` naming
no item of the list, two to-dos changing one file, a recheck that expects no number) is checked here too, still by path.

`brief_lines` is the field list of the brief's "Handing in the result" (the start skill `start-fields`, its
value `{result-fields}`), one line per key from the schema's `x-brief`, so the words are the schema's own.

R17288: the words are in result_schema.prompts.md, like this module's own (prompttext.py): a string
`"@@ <section>"` in result_schema.json stands for that section, and schema() puts it in. Read the fields through
schema(), never the file itself.
"""
import json
import os
import re

from . import causegate
from .prompttext import fill, texts

TEXT = texts(__file__)
_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'result_schema.json')
_SCHEMA = None, None         # the words it was made with, the schema
_TYPES = {'object': dict, 'array': list, 'string': str}
WORDS = '@@ '


def schema():
    """The parsed result_schema.json with its words put in (made again when they changed)."""
    global _SCHEMA
    words = TEXT.sections()
    if _SCHEMA[0] is not words:
        with open(_PATH, encoding='utf-8') as fh:
            _SCHEMA = words, with_words(json.load(fh), words)
    return _SCHEMA[1]


def with_words(v, sections):
    """Parsed JSON `v` with the text of section <name> for every string `@@ <name>` in it."""
    if isinstance(v, dict):
        return {k: with_words(x, sections) for k, x in v.items()}
    if isinstance(v, list):
        return [with_words(x, sections) for x in v]
    return fill(sections[v[len(WORDS):]].body, {}) if isinstance(v, str) and v.startswith(WORDS) else v


def keys():
    """The fields' keys in their order (board_text.RESULT_FIELDS is checked against it by a test)."""
    return tuple(schema()['properties'])


def _join(path, key):
    if isinstance(key, int):
        return f'{path}[{key}]'
    return f'{path}.{key}' if path else key


def _check(v, s, path, out):
    t = s.get('type')
    if t and not isinstance(v, _TYPES[t]):
        out.append((path or TEXT('check.the-file'), TEXT('check.type', type=t, given=type(v).__name__)))
        return
    if isinstance(v, dict):
        props = s.get('properties') or {}
        for k in s.get('required') or ():
            if k not in v:
                out.append((_join(path, k), TEXT('check.missing')))
        if s.get('additionalProperties') is False:
            for k in v:
                if k not in props:
                    out.append((_join(path, k), TEXT('check.no-field', fields=', '.join(props))))
        for k, sub in props.items():
            if k in v:
                _check(v[k], sub, _join(path, k), out)
    elif isinstance(v, list):
        if 'minItems' in s and len(v) < s['minItems']:
            out.append((path, TEXT('check.too-few', n=len(v), least=s["minItems"])))
        if 'maxItems' in s and len(v) > s['maxItems']:
            out.append((path, TEXT('check.too-many', n=len(v), most=s["maxItems"])))
        for i, x in enumerate(v):
            _check(x, s.get('items') or {}, _join(path, i), out)
    elif isinstance(v, str):
        n = len(v.strip())
        if 'minLength' in s and n < s['minLength']:
            out.append((path, TEXT('check.empty')))
        if 'maxLength' in s and n > s['maxLength']:
            out.append((path, TEXT('check.too-long', n=n, most=s["maxLength"])))
        if 'pattern' in s and n and not re.search(s['pattern'], v.strip()):
            out.append((path, TEXT('check.pattern', given=v.strip()[:40], pattern=s["pattern"])))


def validate(data):
    """-> [(json path, why)] of everything wrong with `data` (a parsed fields file); [] when it is fine."""
    out = []
    _check(data, schema(), '', out)
    if out or not isinstance(data, dict):
        return out
    seen = set()
    todos = {c['id'] for c in data.get('checklist') or () if c['kind'] == 'todo'}
    for i, c in enumerate(data.get('checklist') or ()):
        if c['id'] in seen:
            out.append((f'checklist[{i}].id', TEXT('checklist.twice', i=c["id"])))
        seen.add(c['id'])
        for j, x in enumerate(c.get('after') or ()):
            if x not in todos:
                out.append((f'checklist[{i}].after[{j}]', TEXT('checklist.after-no-todo', i=x)))
        if c['kind'] != 'todo':
            continue
        if 'cause' not in c:
            out.append((f'checklist[{i}].cause', TEXT('check.missing')))
            continue
        try:                # R12148-3: the five fields of a fix, or not_a_fix alone (causegate's one form)
            causegate.clean(c.get('cause'), names=False)
        except ValueError as e:
            out.append((f'checklist[{i}].cause', str(e)))
    from .board_text import recheck_no_number
    if recheck_no_number(data):
        out.append(('recheck', TEXT('recheck.no-number')))
    return out + _tree(data.get('checklist') or ()) + _one_todo_per_file(data.get('checklist') or ())


# R16513 (plan items R16381-1 / R16355-1, the user's R16472 / R16491 / R16500): a checklist is a tree. The frame on
# top is the user's acceptance and limits, each with the user's words (`decided`) or a question still open (`open`);
# every to-do hangs `under` one acceptance, or is `shared` preparation. Kept flat with a parent id, so each item keeps
# its id from round to round and a limit or an acceptance can be named like a to-do.
SHARED = 'shared'
_SAID_IN = re.compile(r'R\d+')


def _tree(items):
    out = []
    acc = {c['id'] for c in items if c['kind'] == 'acceptance'}
    for i, c in enumerate(items):
        at = f'checklist[{i}]'
        if c['kind'] != 'todo':
            for k in ('under', 'also', 'after', 'cause', 'files'):
                if k in c:
                    out.append((f'{at}.{k}', TEXT('tree.only-todo', i=c["id"], kind=c["kind"])))
            if not c.get('decided') and not c.get('open'):
                out.append((at, TEXT('tree.no-words', i=c["id"])))
            for j, d in enumerate(c.get('decided') or ()):
                if not _SAID_IN.search(d):
                    out.append((f'{at}.decided[{j}]', TEXT('tree.no-card')))
            continue
        for k in ('decided', 'open'):
            if c.get(k):
                out.append((f'{at}.{k}', TEXT('tree.not-on-todo')))
        under = c.get('under')
        if not under:
            out.append((f'{at}.under', TEXT('tree.no-under')))
        elif under == SHARED:
            if not acc:
                out.append((f'{at}.under', TEXT('tree.shared-for-none')))
        elif under not in acc:
            out.append((f'{at}.under', TEXT('tree.under-unknown', under=under)))
        for j, x in enumerate(c.get('also') or ()):
            if x not in acc or x == under or under == SHARED:
                out.append((f'{at}.also[{j}]', TEXT('tree.also-unknown', i=x) if under != SHARED
                            else TEXT('tree.also-on-shared')))
    return out


# R17100-6 (the user, R17100 / R17089 / R13176: what changes the same place is one task, changed and tested once):
# R16888 split one change of two files into two to-dos by function, and the board could only queue their cards. Each
# to-do names the `files` it changes, and two to-dos of one list never share one. The files are for the programs
# (this check, the card's `touches`: causegate.planned_files) and the instances; no text for the user shows them.
# Only the user can want it otherwise: a limit (their words) that names both to-dos, e.g. parts that go live apart.
_REPO = re.compile(r'^([\w.-]{2,}):')


def _one_todo_per_file(items):
    from .board_overlap import norm, same_file
    apart = [set(re.findall(r'R\d+-\d+', ' '.join([c['what'], *(c.get('decided') or ())])))
             for c in items if c['kind'] == 'limit' and c.get('decided')]
    out, seen = [], []              # seen: (to-do id, its repo prefix or None, the path as compared)
    for i, c in enumerate(items):
        if c['kind'] != 'todo':
            continue
        mine = []
        for p in c.get('files') or ():
            m = _REPO.match(p.strip())
            mine.append((c['id'], m and m.group(1).lower(), norm(p)))
        hit = {}
        for _, repo, path in mine:
            for other, r, q in seen:
                if same_file(path, q) and (repo == r or not (repo and r)) and not any({c['id'], other} <= a for a in apart):
                    hit.setdefault(other, []).append(path)
        for other, paths in hit.items():
            out.append((f'checklist[{i}].files',
                        TEXT('files.same', i=c["id"], other=other, paths=", ".join(dict.fromkeys(paths)))))
        seen += mine
    return out


def read(path):
    """-> the parsed fields file at `path`; ValueError with a reason a worker can act on."""
    try:
        with open(path, encoding='utf-8-sig') as fh:
            text = fh.read()
    except OSError as e:
        raise ValueError(TEXT('read.cannot', path=path, why=e.strerror or e)) from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(TEXT('read.not-json', path=path, why=e.msg, line=e.lineno, column=e.colno)) from None


def brief_lines(facts, values, only=None):
    """The brief's line for each field whose `x-show` fact holds in `facts` (`plan`, `checklist`; none: always),
    in the schema's order; `only`: that one field, with its `x-refused` words (what `ab done` prints when it
    refuses it). `{name}` in the words is filled from `values` (`knowledge-pointer`)."""
    out = []
    for k, s in schema()['properties'].items():
        if only and k != only:
            continue
        if not only and s.get('x-show') and not facts.get(s['x-show']):
            continue
        name = f'`"{k}"`' + (f' ({s["x-name"]})' if s.get('x-name') else '')
        t = f'- {name} ({s["x-when"]}): {s["x-brief"]}'
        if only and s.get('x-refused'):
            t += ' ' + s['x-refused']
        out.append(re.sub(r'\{([a-z][a-z-]*)\}', lambda m: str(values.get(m.group(1), m.group(0))), t))
    return '\n'.join(out)
