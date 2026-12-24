"""R12171 (R12144-2): a recheck's numbers, counted by the daemon over every family's records.

brickyard changes the daemon and the rules every family runs, so what a change did shows in all families' boards and
action logs, not only in its own (R12144: count:board read only the daemon's own board, count:actions only its own
`_runtime/actions.jsonl`). One counter for all of them:
  - family_dirs: this family and the ones beside it (like registry.sibling_registries; AB_FAMILIES_ROOT, 'off' = this
    one only)
  - board_records / action_records: one family's records from a time on, the cold archives included (board
    archive/YYYY-MM.jsonl, _runtime/actions/YYYY-MM-DD.jsonl), so a window weeks back is whole; a board's records
    are read in its family's board service (served_board_records, R15349), never by the counting process
  - Families.count: one regex over a time window, per family and in total (board_waits.count_since per family; the
    waiting card's echoes are skipped on its own board only: card ids are per board)
  - before_after / before_after_text: the same regex over the same length of time before and after the change, the
    figures a recheck card carries so its worker judges instead of counting (Kayenta-style: same metric, same
    method, counted by the program).
R12144-5 (guardrail metrics) is meant to reuse Families.count."""
import os
import re
from datetime import datetime

from .board_base import _archive_index
from .board_waits import count_since
from .control.common import read_jsonl
from .prompttext import texts

TEXT = texts(__file__)
_FILE_CACHE = {}    # jsonl path -> ((mtime_ns, size), records): parsed once per file version; callers must not mutate
_KEPT = {}          # R15722: (family, dir, source, period) -> {'t': read at, 'recs', 'counts'}: Families(keep_s=…)
_TAIL = {}          # R15792: (dir, source, pattern, since, until, card) -> (base t, count up to it, echo key): own_tail
TAIL_SLACK = 60.0   # R15792: records newer than (newest - this) are counted again each pass: a writer may log a few
#                     seconds late (the daemon, the owner executor and the proposer append to one action log)


def _records(path):
    try:
        st = os.stat(path)
    except OSError:
        return []
    key = (st.st_mtime_ns, st.st_size)
    hit = _FILE_CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    recs = read_jsonl(path)
    _FILE_CACHE[path] = (key, recs)
    return recs


def family_dirs(family_dir):
    """-> [(name, dir)]: `family_dir` first, then every directory beside it (or under AB_FAMILIES_ROOT; 'off' = none)
    that holds a board (`_board/board.jsonl`) or an action log (`_runtime/actions.jsonl`), by name."""
    me = os.path.abspath(family_dir)
    out = [(os.path.basename(os.path.normpath(me)), me)]
    root = os.environ.get('AB_FAMILIES_ROOT')
    if root == 'off':
        return out
    root = os.path.abspath(root) if root else os.path.dirname(me)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    key = os.path.normcase(me)
    for n in names:
        d = os.path.join(root, n)
        if os.path.normcase(os.path.abspath(d)) == key:
            continue
        if (os.path.isfile(os.path.join(d, '_board', 'board.jsonl'))
                or os.path.isfile(os.path.join(d, '_runtime', 'actions.jsonl'))):
            out.append((n, d))
    return out


def board_records(board_dir, since_t=None):
    """One board's events from `since_t` on (None: all): board.jsonl plus the archive months from since_t's month on
    (compact() moves a closed card's events there after some days), each seq once, in seq order."""
    hot = _records(os.path.join(board_dir, 'board.jsonl'))
    arch = os.path.join(board_dir, 'archive')
    first = datetime.fromtimestamp(since_t).strftime('%Y-%m') if since_t else ''
    try:
        months = sorted(n for n in os.listdir(arch) if n.endswith('.jsonl') and n[:7] >= first)
    except OSError:
        months = []
    if not months:
        return hot
    seqs = {e.get('seq') for e in hot}
    old = [e for m in months for evs in _archive_index(os.path.join(arch, m)).values() for e in evs
           if e.get('seq') not in seqs]
    return sorted(old + list(hot), key=lambda e: e.get('seq') or 0) if old else hot


def action_records(family_dir, since_t=None):
    """One family's action log from `since_t` on (None: the hot file only), like Registry.actions: the hot
    actions.jsonl, plus the rolled day files from since_t's day on when the hot file starts after since_t."""
    rt = os.path.join(family_dir, '_runtime')
    hot = _records(os.path.join(rt, 'actions.jsonl'))
    if since_t is None or (hot and (hot[0].get('t') or 0) <= since_t):
        return hot
    first = datetime.fromtimestamp(since_t).strftime('%Y-%m-%d')
    days = os.path.join(rt, 'actions')
    try:
        names = sorted(n for n in os.listdir(days) if n.endswith('.jsonl') and n[:-len('.jsonl')] >= first)
    except OSError:
        names = []
    return [r for n in names for r in _records(os.path.join(days, n))] + list(hot)


def served_board_records(board_dir, since_t=None):
    """R15349: board_records of the board at `board_dir`, read by that family's board service (boardclient: its own
    service record or a sibling's, as boardclient.peer_board finds it; memberwork OWNER_EXTRA board_records). Only
    the service process itself reads the files. No service: boardclient.ServiceError, never the files instead."""
    from . import boardclient
    if boardclient._serves(board_dir):
        return board_records(board_dir, since_t)
    return boardclient.call(board_dir, 'board_records', since_t)


class Families:
    """Every family's records for one pass (a daemon tick, a console request, one recheck card): each family's
    source is read once per day it starts on. `family_dir` None: the own family only (a test's stand-in tick).
    `own_board(since_t)` / `own_actions(since_t)`: how the own family's records are read (the daemon: archive
    included; the console: its snapshot); default served_board_records / action_records of `family_dir`.
    R15349: every other family's board is read through its board service (served_board_records); a family whose
    service is not there counts 0 and is named in errors (count).
    R15722: `keep_s` (with `now`): records read up to keep_s ago by an earlier Families of this process are used again,
    with the counts already made over them (the daemon's run loop: clocks.COUNT_EVERY); None reads them afresh.
    R15792: `own_tail` (the console, with keep_s for the other families): the own family's records are read afresh at
    each count, as the snapshot holds them, but each gate's count over them is carried from the last count of this process
    (_TAIL) and only the records since then are matched -- the console's /api/state used to fetch every other
    family's board and match every record again for each Monitors row on every request (0.9 s of 1.06 s)."""

    def __init__(self, family_dir=None, own_board=None, own_actions=None, keep_s=None, now=None, own_tail=False):
        fams = family_dirs(family_dir) if family_dir else [('own', None)]
        self.own = fams[0][0]
        self.own_dir = os.path.normcase(os.path.abspath(family_dir)) if family_dir else None
        self.fams = fams
        self._own = {'board': own_board or (lambda s: served_board_records(os.path.join(family_dir, '_board'), s)),
                     'actions': own_actions or (lambda s: action_records(family_dir, s))}
        self._read = {}
        self.keep_s, self.now = keep_s, now
        self.own_fresh = own_tail                               # the own family read at each count, never kept
        self.own_tail = own_tail and self.own_dir is not None   # its carried counts are keyed by the family's dir
        if keep_s:
            for k in [k for k, e in _KEPT.items() if now - e['t'] >= keep_s]:
                del _KEPT[k]

    def _entry(self, name, d, source, since_t):
        # a board is read by month (board_records takes the archive months from since_t's on), a log by day
        period = datetime.fromtimestamp(since_t).strftime('%Y-%m' if source == 'board' else '%Y-%m-%d') \
            if since_t else ''
        if name == self.own and (self.own_fresh or not self.keep_s):   # the caller's own reader keeps (or not) its
            #                                          own cache; R15792 own_tail: counted by tail_count, carried
            return {'t': self.now, 'recs': self._own[source](since_t), 'counts': {}}
        k = (name, d, source, period)
        if k in self._read:
            return self._read[k]
        hit = _KEPT.get(k) if self.keep_s else None
        if hit is not None and self.now - hit['t'] < self.keep_s:
            self._read[k] = hit
            return hit
        if name == self.own:
            recs = self._own[source](since_t)
        elif source == 'actions':
            recs = action_records(d, since_t)
        else:
            recs = served_board_records(os.path.join(d, '_board'), since_t)
        e = {'t': self.now, 'recs': recs, 'counts': {}}
        self._read[k] = e
        if self.keep_s:
            _KEPT[k] = e
        return e

    def records(self, name, d, source, since_t):
        return self._entry(name, d, source, since_t)['recs']

    def count(self, source, pattern, since, until=None, card=None):
        """Records of `source` ('board' | 'actions') with since < t <= until (None: no end) matching `pattern`,
        in every family -> {'by': {family: n} (own family first), 'total': n, 'errors': {family: why}}. A family
        whose records cannot be read counts 0 and is named in errors; a bad pattern raises re.error."""
        re.compile(pattern)
        by, errors = {}, {}
        for name, d in self.fams:
            try:
                ent = self._entry(name, d, source, since)
                own = card if name == self.own else None
                ck = (pattern, since, until, own)
                if ck not in ent['counts']:
                    if name == self.own and self.own_tail:
                        ent['counts'][ck] = tail_count((self.own_dir, source) + ck, source, ent['recs'], pattern,
                                                       since, own, until)
                    else:
                        ent['counts'][ck] = count_since(source, ent['recs'], pattern, since, own, until)
                by[name] = ent['counts'][ck]
            except Exception as e:
                by[name], errors[name] = 0, repr(e)[:200]
        return {'by': by, 'total': sum(by.values()), 'errors': errors}


def tail_count(key, source, recs, pattern, since, card=None, until=None):
    """R15792: count_since(source, recs, pattern, since, card, until), carried across passes under `key`: the count up
    to a base time is kept, and only records newer than it are matched. The base moves to TAIL_SLACK before the
    newest record (never past `until`), so a record logged a little late is still counted once. A board count with
    a `card` starts over when the card's own records (board_waits.echo_key: what an echo is judged against) changed.
    A record that later leaves `recs` (a rolled log, the mirror's trimmed events) stays counted."""
    from .board_waits import echo_key
    echo = echo_key(recs, card) if card and source == 'board' else None
    hit = _TAIL.get(key)
    base, n = (hit[0], hit[1]) if hit is not None and hit[2] == echo else ((since or 0), 0)
    newest = max(((r.get('t') or 0) for r in recs), default=0)
    to = newest - TAIL_SLACK if until is None else min(until, newest - TAIL_SLACK)
    if to > base:
        n += count_since(source, recs, pattern, base, card, to)
        base = to
    _TAIL[key] = (base, n, echo)
    return n + (0 if until is not None and until <= base else count_since(source, recs, pattern, base, card, until))


def before_after(fams, source, pattern, change_t, end_t, card=None):
    """A recheck's two figures: the same `pattern` over (change_t, end_t] (after the change was live) and over the
    window of the same length just before it -> {'window_s', 'before': {'since', 'until', 'by', 'total', 'errors'},
    'after': {…}}."""
    span = max(0, (end_t or 0) - (change_t or 0))
    out = {'window_s': span}
    for k, (a, b) in (('before', (change_t - span, change_t)), ('after', (change_t, end_t))):
        out[k] = dict(fams.count(source, pattern, a, b, card), since=a, until=b)
    return out


def _span_text(s):
    s = int(s)
    if s >= 86400:
        return f'{s / 86400:.1f} 天'
    if s >= 3600:
        return f'{s / 3600:.1f} 小时'
    return f'{max(1, s // 60)} 分钟'


def _when(t):
    return datetime.fromtimestamp(t).strftime('%m-%d %H:%M')


def before_after_text(m, source, pattern):
    """The figures of before_after as the lines a recheck card carries (Chinese, as the card)."""
    lines = [TEXT('head', board=source == "board", pattern=pattern, span=_span_text(m["window_s"]))]
    names = list(m['before']['by'])
    names += [n for n in m['after']['by'] if n not in names]
    for k, word in (('before', TEXT('before')), ('after', TEXT('after'))):
        r = m[k]
        parts = [f'{n} {r["by"].get(n, 0)}' for n in names
                 if r['by'].get(n) or m['before']['by'].get(n) or m['after']['by'].get(n) or n == names[0]]
        zero = len(names) - len(parts)
        line = TEXT('row', word=word, since=_when(r["since"]), until=_when(r["until"]), total=r["total"],
                    parts="、".join(parts))
        if zero:
            line += TEXT('row.zero', zero=zero)
        if r['errors']:
            line += TEXT('row.errors', names="、".join(sorted(r["errors"])))
        lines.append(line)
    return '\n'.join(lines)
