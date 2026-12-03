"""The one reader of a markdown file's front matter (knowledge entries, action rule folders).

Its own small module (R1250): the action rules hook runs at every tool call of an instance and reads six
RULE.md files; importing brickyard.plan for this function cost it ~19 ms a call, this costs under 1 ms.
`brickyard.plan.front_matter` is this function.
"""
import json
import re


def front_matter(text):
    """Leading '---' ... '---' block -> dict, or None if the text has none. A double-quoted value is JSON-decoded,
    a single-quoted one unquoted, anything else stripped. Only flat `key: value` lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return None
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
    except StopIteration:
        return None
    out, last = {}, None
    for ln in lines[1:end]:
        item = re.match(r'^\s+-\s+(.*)$', ln)
        if item and last and isinstance(out.get(last), list):   # block list under `key:` (R2154 `watch:`)
            out[last].append(item.group(1).strip())
            continue
        m = re.match(r'^([A-Za-z][\w-]*)\s*:\s*(.*)$', ln)
        if not m:
            continue
        v = m.group(2).strip()
        last = m.group(1).lower()
        if v == '':
            out[last] = []      # becomes a list if `  - x` lines follow, else stays empty (falsy)
            continue
        if v.startswith('"'):
            try:
                v = json.loads(v)
            except ValueError:
                v = v.strip('"')
        elif v.startswith("'") and v.endswith("'") and len(v) >= 2:
            v = v[1:-1].replace("''", "'")
        out[m.group(1).lower()] = v
    return out
