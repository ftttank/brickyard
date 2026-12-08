"""Plain helpers and constants the daemon tick's step modules share (R11632): no Tick state, so core.py and every
step mixin (core_merges.py, ...) import them from here instead of from core (which imports the mixins). core
re-exports them."""
import os
import re

from ..board import picked_option

ACTUATED_KINDS = ('start', 'scale', 'pause', 'unblock', 'stale')
MAX_FAILS = 3
MAX_HEALTH_MISSES = 3          # ticks a resident process may not answer (while its pid lives) before it counts as gone
RESIDENT_KEYS = ('port', 'supervisor_pid', 'child_pid')   # copied from a resident handle into the record
RELEASE_RETRIES = 5            # R5430: tries again at a worktree whose removal Windows stopped (folder in use) ...
RELEASE_RETRY_SECS = 60        # ... this far apart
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
        return ('', 'the user wrote their own answer instead of an option and ticked Allow changes: do what they '
                'wrote (only the part they agreed to), no need to ask again')
    if answered and _unpicked(q, ans):
        return ('discuss', 'the user picked none of the options and wrote their own reply: treat it as a call for '
                'another round of discussion, not a decision -- respond to what they wrote, then ask again with new '
                'options (`ab post --to user ... --option ...`) and wait; change nothing until they pick one')
    if _looks_like_question(ans):
        return ('question', 'this reply reads like a question/pushback, not a decision: answer it (continue the '
                'thread / post a follow-up), do not treat the line as settled')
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


def _slim_preclaim(pre):
    """R4375: the part of a preclaimed item the rules may depend on, small enough to keep in the registry (the
    item's lines up to its body, not the body or its Thread so far)."""
    if not pre:
        return None
    head = []
    for ln in pre.get('lines') or []:
        if ln.startswith('---'):
            break
        head.append(ln)
    return {k: v for k, v in dict(pre, lines=[ln for ln in head if ln.startswith('modify: ')]).items()
            if k in ('id', 'lines', 'hints', 'more', 'full', 'answers')}


ENDED_WITH_HOST = '随宿主进程结束（守护进程不在时）'   # R464: the user's wording; shown as the stop reason
