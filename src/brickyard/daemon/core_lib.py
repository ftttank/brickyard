"""Plain helpers and constants the daemon tick's step modules share (R11632): no Tick state, so core.py and every
step mixin (core_merges.py, ...) import them from here instead of from core (which imports the mixins). core
re-exports them."""
import os
import re
import time
from contextlib import contextmanager

from ..board import picked_option
from ..prompttext import texts

TEXT = texts(__file__)
PART_SHOW = 0.5   # R16336: a part of a step at least this long is named in the slow-tick line
PART_LOG = 1.0    # R16336: a step at least this long logs its parts (`<step>_parts`), slow tick or not


class Parts:
    """R16336: seconds per named part of one tick step, measured instead of guessed (R15722 and R15933 each
    guessed where gate_waits spent its 1-5 s and the figure did not move). Parts may nest (a gate's count runs
    inside fire_rechecks): each is the time spent inside it, so nested ones are not to be added up.
    `board` (R16669): the step's board port; service() is what its calls cost since."""

    def __init__(self, board=None):
        self.secs = {}
        self.t0 = time.monotonic()
        self.board = board
        self.spent0 = self._spent()

    def _spent(self):
        got = getattr(self.board, 'spent', None)
        return dict(got) if isinstance(got, dict) else {}

    def service(self):
        return {k: round(v - self.spent0.get(k, 0), 2) for k, v in self._spent().items() if v != self.spent0.get(k, 0)}

    @contextmanager
    def part(self, name):
        t = time.monotonic()
        try:
            yield
        finally:
            self.secs[name] = self.secs.get(name, 0.0) + time.monotonic() - t

    def wrap(self, name, fn):
        """-> fn, timed as part `name` on every call."""
        def timed(*a, **k):
            with self.part(name):
                return fn(*a, **k)
        return timed

    def total(self):
        return time.monotonic() - self.t0

    def text(self, least=0.05):
        """'settle 2.1s, count:board 1.0s' -- the parts of at least `least` seconds, biggest first."""
        top = sorted(((k, v) for k, v in self.secs.items() if v >= least), key=lambda kv: -kv[1])
        return ', '.join(f'{k} {v:.1f}s' for k, v in top)


def note_parts(tick, step, parts):
    """R16336: hand a step's Parts on: its parts of PART_SHOW s or more to the slow-tick line (tick.part_text, read
    by `run` through core.LAST_PHASES), and, when the whole step took PART_LOG s or more, a `<step>_parts` log
    record with every part (also in ticks shorter than the slow-tick threshold, where most of these seconds are).
    R16669: `svc` in it = what the step's board service calls cost (boardport.RemoteBoard.spent)."""
    total = parts.total()
    shown = parts.text(PART_SHOW)
    keep = getattr(tick, 'part_text', None)
    if shown and isinstance(keep, dict):
        keep[step] = shown
    if total >= PART_LOG:
        svc = parts.service()
        tick.log(f'{step}_parts', reason=f'{total:.1f}s: ' + (parts.text() or '-'),
                 parts={k: round(v, 2) for k, v in parts.secs.items()}, **({'svc': svc} if svc else {}))

ACTUATED_KINDS = ('start', 'scale', 'pause', 'stale')   # R13913: `unblock` is notify (backlog scale takes it)
MAX_FAILS = 3
MAX_AUTO_BACK = 2              # R20016: a card goes back by itself from this many dead instances; then the user decides
MAX_HEALTH_MISSES = 3          # ticks a resident process may not answer (while its pid lives) before it counts as gone
RESIDENT_KEYS = ('port', 'supervisor_pid', 'child_pid')   # copied from a resident handle into the record
RELEASE_RETRIES = 5            # R5430: tries again at a worktree whose removal Windows stopped (folder in use) ...
RELEASE_RETRY_SECS = 60        # ... this far apart
RELEASE_RETRY_LONG_SECS = 600  # R18386-2: past those, and while its kept processes run, this far apart (never given up)


def release_due(rec):
    """R18386-2: -> when core.release_retries next tries this ended instance's kept worktree (a record it tracks
    in `release_retry`), None when it does not (released, handed on, merging, being removed by treedrop (half-way its
    folder looks like a shell), a cancelled task's branch the user decides, or a keep that is not a folder in use:
    `final`). In use: RELEASE_RETRIES tries RELEASE_RETRY_SECS apart, then RELEASE_RETRY_LONG_SECS apart until it goes; while the instance's kept processes run (`held`)
    RELEASE_RETRY_LONG_SECS too (kept_procs makes it due at once when the last one ends)."""
    r = rec.get('release_retry')
    if (not rec.get('worktree') or rec.get('worktree_released') is not False or rec.get('worktree_to')
            or rec.get('merging') or rec.get('releasing') or rec.get('state') not in ('stopped', 'failed')
            or (rec.get('cancelled') or {}).get('hold') or not isinstance(r, dict) or r.get('final')):
        return None
    long = r.get('held') or r.get('n', 0) >= RELEASE_RETRIES
    return (r.get('t') or 0) + (RELEASE_RETRY_LONG_SECS if long else RELEASE_RETRY_SECS)
PLAN_LIMIT_FALLBACK = 15 * 60  # R1575: hold this long when the limit came without a reset time
MODEL_BLOCK_S = 6 * 3600       # R1336: an account refused a model: its items start without that model this long
DEFAULT_ACCOUNT = 'default'    # R1336: AB_ACCOUNT for the CLI's own login (accounts.RESERVED: never an account name)
WAIT_MISSING_AFTER = 1800   # R579: a restart wait's commit still not on HEAD after this long is shown in red
DENIALS_V = 2  # R423: bump to re-baseline (skip turns that ended before) and drop counts nobody was asked about

_ID = re.compile(r'\b[RDCPNI]\d+\b')   # same as ui.views._ID
_LIMIT_TEXT = re.compile(r'hit your [^.]{0,40}limit', re.I)   # "You've hit your 5-hour limit · resets 12:40am"


def _span(s):
    s = max(0, int(s))
    if s < 3600:
        return f'{s // 60}m'
    return f'{s // 3600}h{(s % 3600) // 60:02d}m' if s < 86400 else f'{s // 86400}d{(s % 86400) // 3600}h'


def hit_plan_limit(tele):
    """R1575: the product refused the turn for the plan usage limit (rate_limit_event status=rejected -> 100%,
    or the CLI's 'hit your ... limit' text) -- not a fault of the instance."""
    if tele.get('ok', True):
        return False
    return (tele.get('plan_usage_pct') or 0) >= 100 or bool(_LIMIT_TEXT.search(tele.get('error') or ''))


def _mentions(it):
    """Item ids `it` names: refs, after, parent, ids in its title/body (same as ui.views.Snapshot.mentions)."""
    ids = set(it.get('refs') or []) | set(it.get('after') or [])
    if it.get('parent'):
        ids.add(it['parent'])
    ids |= set(_ID.findall((it.get('title') or '') + '\n' + (it.get('body') or '')))
    ids.discard(it['id'])
    return ids


def _user_pending(p):
    """A pending-wait entry (board.pending_waits) that is the `user` wait: 'user', or 'user:<id> (…)' (R886)."""
    head = str(p).split(' ', 1)[0]
    return head == 'user' or head.startswith('user:')


_ASK_WORD = re.compile(r'为什么|为何|怎么|怎样|如何|是不是|是否|能不能|能否|要不要|可不可以|可否|有没有|难道|吗|呢')


def _looks_like_question(text):
    """R2994 (gap 2 of R2981): the board closes a question to the user the same way whether the user picked
    an option or answered with a counter-question / pushback -- `done: by user` either way. The enduring leak
    is an instance that then reads the reply, judges the discussion settled, and closes the line without
    responding to the question inside it. A cheap signal lets the daemon flag that case where the reply is
    delivered (wakes / orphan_replies), turning a judgment reminder into an instruction at the point it bites.
    English '?' / Chinese '？' or a Chinese interrogative particle/word; a rare false positive only adds a
    harmless 'check whether this is a counter-question' line, so it errs toward detection."""
    t = (text or '').strip()
    if not t:
        return False
    return '?' in t or '？' in t or bool(_ASK_WORD.search(t))


def _unpicked(q, ans):
    """R2904: a question with options that the user answered in their own words instead of picking one. The
    console no longer lets a note go with a picked option, so free text here means "none of these / I am not
    sure yet": the user wants another round of discussion, not a decision. No guessing from '?' needed."""
    a = (ans or '').strip()
    if not a or not q.get('options') or a.startswith('rows:'):
        return False
    return picked_option(dict(q, result=a)) is None


def _reply_hint(q, ans, answered=True, items=None):
    """(kind, line) added where a user's reply is handed to an instance: '' (a decision), discuss (free text on a
    question with options, R2904) or a question/pushback read from '?'/interrogatives (R2994). `answered`: False
    for a cancel, whose reason is not an answer to the options. `items`: the board (kept for callers)."""
    if answered and _unpicked(q, ans) and q.get('allow'):   # R7096 A: typed words with Allow changes ticked
        return ('', TEXT('reply.own-answer-allowed'))
    if answered and _unpicked(q, ans):
        return ('discuss', TEXT('reply.discuss'))
    if _looks_like_question(ans):
        return ('question', TEXT('reply.question'))
    return ('', '')


class Busy(Exception):
    """Another daemon is in the middle of a tick for this family."""


def plan_dir_for(family_dir, workload):
    fam = os.path.abspath(family_dir)
    name = os.path.basename(fam.rstrip('\\/'))
    d = fam if workload == name else os.path.join(os.path.dirname(fam), f'{name}--{workload}')
    return d if os.path.isdir(d) else None


def project_root(family_dir):
    fam = os.path.abspath(family_dir)
    parent = os.path.dirname(fam)
    return os.path.dirname(parent) if os.path.basename(parent) == '.planning' else parent


def _posix(p):
    return p.replace('\\', '/') if p else p


def ended_with_host():
    """R464: the user's wording; shown as the stop reason."""
    return TEXT('ended-with-host')
