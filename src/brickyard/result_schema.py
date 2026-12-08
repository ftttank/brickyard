"""R9109-2 (the user, R9109 / R9172 / R9197 / R9209, authorized R9214): a result is handed in as one JSON file,
`ab done <id> --fields-file <path>` / `ab wait <id> --on … --fields-file <path>`, and result_schema.json is the
one definition of it: the keys and their order, what is checked, and what the brief says of each field.

`validate` checks a parsed file against the schema and names each problem by its JSON path (`basis[1].from`).
It understands the part of JSON Schema the file uses (type, required, properties, additionalProperties false,
items, minItems / maxItems, minLength / maxLength, pattern); the package has no dependencies, and the common
`jsonschema` library would be the only one. What a schema cannot say (an item id used twice, an `after` naming
no item of the list) is checked here too, still by path.

`brief_lines` is the field list of the brief's "Handing in the result" (the start skill `start-fields`, its
value `{result-fields}`), one line per key from the schema's `x-brief`, so the words are the schema's own.
"""
import json
import os
import re

from . import causegate

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'result_schema.json')
_SCHEMA = None
_TYPES = {'object': dict, 'array': list, 'string': str}


def schema():
    """The parsed result_schema.json (read once)."""
    global _SCHEMA
    if _SCHEMA is None:
        with open(_PATH, encoding='utf-8') as fh:
            _SCHEMA = json.load(fh)
    return _SCHEMA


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
        out.append((path or '(the file)', f'must be a JSON {t}, not {type(v).__name__}'))
        return
    if isinstance(v, dict):
        props = s.get('properties') or {}
        for k in s.get('required') or ():
            if k not in v:
                out.append((_join(path, k), 'is missing'))
        if s.get('additionalProperties') is False:
            for k in v:
                if k not in props:
                    out.append((_join(path, k), 'is no field of the result (fields: ' + ', '.join(props) + ')'))
        for k, sub in props.items():
            if k in v:
                _check(v[k], sub, _join(path, k), out)
    elif isinstance(v, list):
        if 'minItems' in s and len(v) < s['minItems']:
            out.append((path, f'has {len(v)} item(s), at least {s["minItems"]}'))
        if 'maxItems' in s and len(v) > s['maxItems']:
            out.append((path, f'has {len(v)} items, at most {s["maxItems"]}'))
        for i, x in enumerate(v):
            _check(x, s.get('items') or {}, _join(path, i), out)
    elif isinstance(v, str):
        n = len(v.strip())
        if 'minLength' in s and n < s['minLength']:
            out.append((path, 'is empty'))
        if 'maxLength' in s and n > s['maxLength']:
            out.append((path, f'is {n} characters long, at most {s["maxLength"]}'))
        if 'pattern' in s and n and not re.search(s['pattern'], v.strip()):
            out.append((path, f'"{v.strip()[:40]}" does not match {s["pattern"]}'))


def validate(data):
    """-> [(json path, why)] of everything wrong with `data` (a parsed fields file); [] when it is fine."""
    out = []
    _check(data, schema(), '', out)
    if out or not isinstance(data, dict):
        return out
    seen = set()
    ids = {c['id'] for c in data.get('checklist') or ()}
    for i, c in enumerate(data.get('checklist') or ()):
        if c['id'] in seen:
            out.append((f'checklist[{i}].id', f'{c["id"]} is listed twice'))
        seen.add(c['id'])
        for j, x in enumerate(c.get('after') or ()):
            if x not in ids:
                out.append((f'checklist[{i}].after[{j}]', f'{x} is not an item of this checklist'))
        try:                # R12148-3: the five fields of a fix, or not_a_fix alone (causegate's one form)
            causegate.clean(c.get('cause'), names=False)
        except ValueError as e:
            out.append((f'checklist[{i}].cause', str(e)))
    return out


def read(path):
    """-> the parsed fields file at `path`; ValueError with a reason a worker can act on."""
    try:
        with open(path, encoding='utf-8-sig') as fh:
            text = fh.read()
    except OSError as e:
        raise ValueError(f'cannot read {path}: {e.strerror or e}') from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f'{path} is not JSON: {e.msg} at line {e.lineno} column {e.colno}') from None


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
