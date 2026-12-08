"""Board constants, errors and file helpers (split out of board.py, R3063; board.py re-exports every name)."""
import json
import os
import re
import time


KINDS = {'request': 'R', 'decision': 'D', 'changed': 'C', 'report': 'P', 'notice': 'N', 'incident': 'I'}
CLAIMABLE = {'request', 'incident'}
# R3939 / R3954: kind `change` (an FYI "I changed X", nobody works it) was mistaken for "go change it", and a
# worker that meant the work posted the FYI. It was renamed `changed`. Old events keep the old word: fold reads
# it as the new one (log never rewritten); a new post with the old word is refused with RENAMED's hint, so the
# mix-up cannot come back silently. (The item field `intent` is gone, R4035: the card's `modify` replaced it;
# old events that carry it are left as they are and not read.)
OLD_KINDS = {'change': 'changed'}
RENAMED = ('`change` was renamed (R3954): work for someone = `--kind request`; '
           'an FYI that you already changed something = `--kind changed`')
DEFAULT_LEASE_S = 4 * 3600
BROADCAST = '*'
AUTO = 'auto'                       # instance id of events the board writes by itself (settle)
WAIT_RE = re.compile(r'^(restart:[\w.-]+|child:[A-Z]\d+|after:[A-Z]\d+|merges:[1-9]\d*|count:(board|actions):[1-9]\d*'
                     r'|proc:[1-9]\d*|children|user)$')
# R11199 (R11172): `proc:<pid>` = "this process has exited": met when the daemon sees the pid gone (kept_procs,
# Board.resolve_proc); such a wait always resumes (the card's work is not finished, it goes back to open).
# R2323: a `count:<source>:<n>` gate counts records newer than the wait whose text matches the wait's
# --count-pattern (a regex, passed apart so its ':' and ',' need no escaping). Only a bounded regex count over
# two fixed sources; it never runs a command a card names (that needs the user's consent, see brickyard-acceptance).
COUNT_PATTERN_MAX = 300             # chars; keeps a pathological pattern short
COUNT_TEXT_MAX = 4000               # chars of each record searched, so a backtracking pattern stays bounded
COUNT_BOARD_FIELDS = ('title', 'body', 'result', 'text', 'reason')
# R2388: a wait left with only these pending is a delivered card: the board closes it (done) and the gate runs
# on as a recheck the daemon watches (console: Monitors); met or expired, a new card goes to a fresh worker.
RECHECK_GATES = ('merges:', 'count:')
# R2735: only a result with a real recheck line ("复查: …" / "recheck: …", see actionrules/recheck) gets a recheck
# card; `merges:1` is also the plain "lands on merge" wait, and a line saying 不设/none opts out explicitly.
RECHECK_LINE_RE = re.compile(r'^[\s\-*•>#]*(复查|recheck)\s*\**\s*[:：]\s*\**\s*(.*)$', re.I)
RECHECK_NONE_RE = re.compile(r'^(不设|不需要|无需|无$|无[\s,，。;；(（]|没有|none\b|no\b|n/?a\b|-*$)', re.I)
# Results from before R903 end with a '怎么验证:' line (the R300 rule, removed); planupkeep strips it from logs.
VERIFY_RE = re.compile(r'^\W*(怎么验证|如何验证|how to verify)\s*[:：]\s*\S', re.I)
HUMAN = ('user', 'human')
# R10192 (R10179/R10184): each person has their own "read" on a card. The owner reads as 'user'; a member of a
# shared board (brickyard.members) as 'member:<name>', a name only the console server fills in (from the token).
MEMBER_READER = 'member:'


def reader_of(member=None):
    """The `readers` entry Mark read writes for who is looking: 'user' (the owner) or 'member:<name>'."""
    return MEMBER_READER + member if member else 'user'


def is_person_reader(r):
    """A reader that is a person (owner or member), not a workload that took a notice."""
    return r in HUMAN or str(r).startswith(MEMBER_READER)


def has_read(it, reader='user', joined=None):
    """R10192: has `reader` read card `it`? Its own mark in `readers`; for a member (`joined` = when they joined
    the board) also a card that was finished, and had nothing new on it (fresh_t), before they joined: a new
    member does not get every old result as unread."""
    if reader in (it.get('readers') or []):
        return True
    if joined and it.get('state') in ('done', 'cancelled'):
        last = max(it.get('closed_t') or 0, it.get('fresh_t') or 0)
        return bool(last) and last <= joined
    return False


ITEM_ID_RE = re.compile(r'\b[RDCPNI]\d+\b')   # same as ui.views._ID
LIVE = ('open', 'claimed')


def may_modify(it):
    """R3556: may the worker of this item change what its family maintains (the project's own way of working:
    code, runbooks, the family's skills)? The item's `modify` field: True = the user allowed it (the
    console's switch, an option picked on its question (R3663), or inherited from the authorized item it was split from),
    False = not allowed (answer, use the project, write its data; propose the change and let the user
    authorize it), None = an item from before the field or one nobody stated it for: allowed, as before.
    Only the console writes True on its own (Board.post from a person, Board.grant); a worker's post inherits."""
    return (it or {}).get('modify') is not False


def _inherit_modify(items, instance, parent):
    """R3556: the `modify` a card posted by a worker or the daemon gets -> True / False / None (none stated).
    The items the posting instance holds decide (any of them not allowed -> False): a card it opens or splits
    off has what it has, whatever `--parent` names. A poster that holds nothing (the daemon's own cards, an
    instance whose item is parked) takes the parent's."""
    held = [it.get('modify') for it in items.values()
            if instance and it.get('state') == 'claimed' and it.get('instance') == instance]
    held = [m for m in held if m is not None]
    if held:
        return all(held)
    return (items.get(parent) or {}).get('modify') if parent else None


def is_discuss(it):
    """R7652 (the user, R7629 / R7648): the card is Discuss only (the console's middle setting): its worker talks
    it through with the user and changes nothing the family maintains (`modify` is False with it), asks for no
    permission, and nothing on the board grants it one in place (Board.grant, ui.actions.answer, the daemon's
    reopen): the user ticks Allow changes on a new card (Quote) to have it done."""
    return bool((it or {}).get('discuss'))


def _inherit_discuss(items, instance, parent):
    """R7652: is a card posted by this instance Discuss only? Any item it holds is; it holds none: the parent is."""
    held = [it for it in items.values()
            if instance and it.get('state') == 'claimed' and it.get('instance') == instance]
    if held:
        return any(is_discuss(it) for it in held)
    return is_discuss(items.get(parent)) if parent else False


class BoardError(Exception):
    code = 4


class Conflict(BoardError):
    code = 3


def _clock():
    v = os.environ.get('AB_NOW')
    return float(v) if v else time.time()



def _dur_text(s):
    """Seconds -> a short human duration ('24h', '30m', '90m', '45s'); used in deadline notes."""
    s = int(s)
    for n, u in ((86400, 'd'), (3600, 'h'), (60, 'm')):
        if s >= n and s % n == 0:
            return f'{s // n}{u}'
    return f'{s}s'


def _positive(s):
    try:
        v = float(s)
    except (TypeError, ValueError):
        v = 0
    if not v > 0:
        raise BoardError(f'need a positive duration (e.g. 5m, 40m, 2h), got {s!r}')
    return v


def _get(items, item_id):
    it = items.get(item_id)
    if it is None:
        raise BoardError(f'no item {item_id}')
    return it


# Board ops that advance the poke token (R2424 post; R2856 the claim-ending / re-queueing ones). Not
# note/eta/read/claim: they free nothing, and waking the daemon on them would only add idle ticks.
POKE_OPS = frozenset({'post', 'done', 'wait', 'release', 'cancel', 'resolve', 'grant', 'reopen', 'assign'})


def poke_path(root):
    """R2424: the daemon-wake token file in a board root (holds the last posted seq)."""
    return os.path.join(os.path.abspath(root), 'poke')


def read_poke(root):
    """The current poke token (last posted seq), 0 if none/unreadable. Cheap; read without a lock."""
    try:
        with open(poke_path(root), encoding='utf-8') as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def atomic_write(path, text, tries=20):
    """Write via temp file + replace. On Windows, replace fails while another
    process has the target open for reading, so retry briefly."""
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)
    for k in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if k == tries - 1:
                try:
                    os.remove(tmp)
                finally:
                    raise
            time.sleep(0.005 * (k + 1))


def _read_jsonl(path):
    out = []
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return out


_ARCHIVE_CACHE = {}
OLD_DIR = '_old'   # R333: retired liveness marks (alive/_old/), skipped by every reader
_SNAP_CACHE = {}   # snapshot.json path -> ((mtime_ns, size, ino), parsed), see Board.snapshot (R178)


def _archive_index(path):
    """R133: {item id: [events]} of one archive month file, parsed once per file version (mtime, size) for the
    whole process: the console asks for the events of every folded task card it draws, and re-reading the
    month file for each one made a fully compacted board slower than an uncompacted one. Callers must not
    mutate the lists."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    hit = _ARCHIVE_CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    idx = {}
    for e in _read_jsonl(path):
        idx.setdefault(e.get('id'), []).append(e)
    _ARCHIVE_CACHE[path] = (key, idx)
    return idx


def _safe(name):
    return ''.join(c if c.isalnum() or c in '-_.' else '_' for c in name)


def addressed_to(item, workload):
    """Items for this workload. Its own broadcasts are excluded; a request it addressed to itself is not."""
    if item['to'] == workload:
        return item.get('from') != workload or item.get('kind') in CLAIMABLE
    return item['to'] == BROADCAST and item.get('from') != workload
