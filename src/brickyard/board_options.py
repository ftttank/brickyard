"""Question options: parse --option specs, record and read back picked options; split out of board.py (R3063),
which re-exports every name. (Per-row answers went with the permission-denials card, R6087.)"""
import re

from .board_base import BoardError


def parse_option(spec):
    """'A|label|description' -> {key, label, desc} (label and description optional)."""
    key, _, rest = str(spec).partition('|')
    label, _, desc = rest.partition('|')
    key = key.strip()
    if not key:
        raise BoardError(f'option {spec!r}: want KEY|label|description')
    return {'key': key, 'label': label.strip() or key, 'desc': desc.strip()}


# R5556: what makes an option read as "that other option, plus more" when it stands next to the other option's
# key. Taken from the cards on the brickyard board that did it ("A 全部，加上…", "同 A，另外…", "A 再加上…",
# "在 A 的基础上…", "A 之外…", "A + …", "A 和 B 都做"); "和 A 一样，但…" (another way, told by its difference) and
# "就是 R3843 的 A" (a pointer) are not it.
_WHOLE = r'\s*的?(?:全部|全做|都做|也做|基础上|之外|以外)'
_ALSO = r'\s*[,，、:：]?\s*并?\s*(?:另外|再加|加上|外加|并且|以及|同时|还要|[+＋]|plus\b|and also\b|as well as\b)'
_JOIN = r'\s*(?:和|与|及|跟|、|,|，|&|[+＋]|/|and\b)\s*'
_BOTH = r'\s*(?:都|一起|两个|both\b|together\b)'
_BEFORE = (r'(?:加上|外加|再加|叠加|包含|[+＋]|\bplus\s|\bboth\s|\bon top of\s|\bin addition to\s)'
           r'\s*(?:选项|方案|option\s)?\s*')


def bundled_options(options):
    """R5556: the options whose label or description names another option of the same card as something to do
    on top of their own -> [(key, the words found)], [] when none. Only this shape: an option that packs several
    changes without naming another option is not seen (nothing mechanical tells it from one change described at
    length). The user (R7094 A) took out the "all of it / only part of it" readings R6056-R7040 added, and asked
    that no more be added for cards that slip through: each recheck found a few more and added more regexes."""
    out = []
    keys = [o['key'] for o in options or []]
    for o in options or []:
        others = sorted((re.escape(k) for k in keys if k != o['key']), key=len, reverse=True)
        if not others:
            continue
        k = r"(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_'])" % '|'.join(others)
        m = re.search(f'{k}{_WHOLE}|{k}{_ALSO}|{k}{_JOIN}{k}{_BOTH}|{_BEFORE}{k}',
                      f'{o.get("label") or ""} | {o.get("desc") or ""}')
        if m:
            out.append((o['key'], ' '.join(m.group(0).split())))
    return out


def option_answer(item, key, note=''):
    """The result text recorded when the user picks option `key` of `item`: 'KEY: label' (+ newline + note)."""
    opt = next((o for o in item.get('options') or [] if o['key'] == key), None)
    if opt is None:
        raise BoardError(f'{item["id"]} has no option {key!r}')
    text = f'{opt["key"]}: {opt["label"]}'
    note = (note or '').strip()
    return text + ('\n' + note if note else '')


def picked_option(item):
    """The option key a done question was answered with (result starts with 'KEY:' or is 'KEY'), else None."""
    res = (item.get('result') or '').strip()
    for o in item.get('options') or []:
        if res == o['key'] or res.startswith(o['key'] + ':'):
            return o['key']
    return None
