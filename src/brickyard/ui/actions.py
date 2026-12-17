"""Write side of the console. Every action is a write through an existing module:

  submit       board.post (request from `user`, `wait`)
  route        board.cancel the unrouted item + board.post it to the chosen workload (refs the old id)
  answer       board.claim + board.done on a question addressed to the user (the answer is the result;
               a picked option is recorded as 'KEY: label')
  cancel       board.cancel on one of the user's tasks
  read         board.read by `user` on a finished task (it leaves Active)
  quote        a new task to the same workload that refs and quotes a finished one (which stays unread, R4201)
  rewind       a mechanical git revert of a finished task's recorded commits, no agent and no redo
               (brickyard.rewind, R2051/R2054): clean -> a revert branch for the merge queue; conflict -> a
               warning listing the conflicting lines (rewind_read marks it read)
  decide       the daemon's approve/reject path (reconcile proposals via control decide, else held actions)
  reconcile    control reconcile (writes proposals.json + dashboard.md)
  attach       one more turn for a daemon instance: daemon Tick.observe + Tick.send under work.lock (R15612)
  stop         stop one daemon instance (daemon.operator.stop: stopping, the tick ends it as stopped)
  clear        hide a failed daemon instance from Sessions and the alerts (daemon.operator.clear; log kept)
  manual       `ab plan run <family> <topic>` from `user` (plan.post_manual, R4844): the card of a manual skill
               (Reflect, a family's own) to the family's workload; `reflect` is one of them (Reflect asks the
               user before any skill, R783; the Wiki one went in R8245)
  assign       board.assign: name the member whose runner works a live card (R9163)
Errors are BoardError subclasses carrying the CLI exit codes (2 usage, 3 conflict, 4 not found).

R14994 (R14510-2): the board is never opened here. Every board write above goes through the family's board
connection (ui/boardconn.for_family(fdir).board(): one owner call each on the board service), and the cards an action
checks first come from that connection's mirror (_snap). No service: the action fails with the connection's error
(nothing is written). Still written here, not board files: decisions / proposals (decide, reconcile: the daemon's
control files, R14509's global transactions), the rewind record and its git branch, plan files and their commits
(Goal, memory), the daemon registry (stop, clear, attach), members files (Cooperate, server.py).
"""
import argparse
import base64
import contextlib
import io
import os
import re
import threading
import time

from ..board import (CHAIN_WHY, BoardError, Conflict, option_answer, question_owner, reader_of, subtree)
from ..board_text import MANUAL_PREFIX
from ..control.common import ControlError, UsageError, paths
from ..control.reconcile import read_decisions, reconcile as _reconcile
from ..lock import LockTimeout
from ..daemon.registry import runtime_dir
from ..membertext import foreign, posted_by
from ..prompttext import texts
from . import router
from ..thread_context import cut as _cut, link_note
from .views import UI_INSTANCE, USER, Snapshot, full_text, question_options, turn_file

TEXT = texts(__file__)
TITLE_MAX = 90
_print_lock = threading.Lock()

# Images the user attaches to a task in the console. We keep the framework vendor-neutral: the console
# saves each image as a file under _runtime/attachments/ and references its absolute path in the task body,
# so the worker simply opens it with its own Read tool (which renders images). No model/runtime coupling.
# R15289: not board data (no card names it but by path, the service never reads it): a file on this machine,
# beside the daemon's other local files, so the console writes nothing under _board/.
ATTACH_DIR = 'attachments'
IMAGE_EXT = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp'}
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024
_DATA_URL = re.compile(r'data:([\w.+/-]+);base64,(.*)$', re.DOTALL)


def _save_images(fdir, images):
    """Decode base64 data-URL images from the console into _runtime/attachments/, return their absolute paths.
    `images`: list of {name?, data} (data = a `data:image/...;base64,...` URL). Raises UsageError on bad input."""
    if not images:
        return []
    if not isinstance(images, list):
        raise UsageError('images must be a list')
    if len(images) > MAX_IMAGES:
        raise UsageError(f'too many images (max {MAX_IMAGES})')
    out_dir = os.path.join(runtime_dir(fdir), ATTACH_DIR)
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    saved = []
    for i, im in enumerate(images, 1):
        data = im.get('data') if isinstance(im, dict) else im
        if not isinstance(data, str):
            raise UsageError('each image needs a base64 data URL')
        m = _DATA_URL.match(data.strip())
        if not m:
            raise UsageError('image must be a base64 data URL (data:image/...;base64,...)')
        ext = IMAGE_EXT.get(m.group(1).lower())
        if not ext:
            raise UsageError(f'unsupported image type {m.group(1)!r} (png/jpeg/gif/webp)')
        try:
            raw = base64.b64decode(m.group(2), validate=True)
        except ValueError:   # binascii.Error is a ValueError subclass
            raise UsageError('bad base64 image data') from None
        if not raw:
            raise UsageError('empty image')
        if len(raw) > MAX_IMAGE_BYTES:
            raise UsageError(f'image too large (max {MAX_IMAGE_BYTES // (1024 * 1024)}MB)')
        path = os.path.join(out_dir, f'{stamp}-{i}.{ext}')
        with open(path, 'wb') as fh:
            fh.write(raw)
        saved.append(path)
    return saved


def _image_ref(saved):
    """The body block that points a worker at saved image files (R2820). `saved` = absolute paths."""
    return TEXT('image-ref', paths='\n'.join('- ' + p for p in saved))


class Busy(BoardError):
    code = 3


def request_manual(fdir, topic, text=''):
    """R4844: a button of the Manual drawer = `ab plan run <family> <topic>` posted from `user`: one card of a
    manual skill at a time. R3556: the click is the authorization (modify), as Reflect's was. `text` (R5103):
    what the user typed in the skill's `input:` box."""
    from ..plan import post_manual
    if not isinstance(topic, str) or not topic.strip():
        raise UsageError('topic: the manual skill to run')
    code, msg, item = post_manual(fdir, topic.strip(), USER, modify=True,
                                  text=text if isinstance(text, str) else '',
                                  board=_board(fdir), items=_snap(fdir).items)   # R14994
    if code:
        raise UsageError(msg)
    return {'id': item, 'message': msg}


def request_reflect(fdir):
    """R783: Reflect = the manual skill `reflect` (R4844)."""
    return request_manual(fdir, 'reflect')


def _open_in_explorer(path):
    """Open `path` in the OS file explorer (Windows: select the file; macOS: reveal; Linux: open its folder).
    Fire-and-forget: `explorer` returns a non-zero exit code even on success, so we never wait on it."""
    import subprocess
    import sys
    from ..winproc import quiet_kw
    path = os.path.abspath(path)
    try:
        if os.name == 'nt':
            args = ['explorer', path] if os.path.isdir(path) else ['explorer', '/select,', path]
            subprocess.Popen(args, **quiet_kw())
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', path] if os.path.isdir(path) else ['open', '-R', path], **quiet_kw())
        else:
            subprocess.Popen(['xdg-open', path if os.path.isdir(path) else os.path.dirname(path)], **quiet_kw())
    except OSError as e:
        raise ControlError(f'could not open the file explorer: {e}') from None


def reveal(fdir, path, now=None):
    """R2766: open one of the settings files (views.settings_entries) in the OS file explorer. Only a path that
    the settings roster lists may be opened — the client cannot ask the console to reveal an arbitrary path."""
    from .views import Snapshot, settings_entries
    from .memory import paths_listed
    want = os.path.normcase(os.path.abspath(os.path.expanduser(path or '')))
    # R13724: this plan's files are listed in the Memory section, not the roster
    listed = [e['path'] for e in settings_entries(Snapshot(fdir, now))] + paths_listed(fdir)
    allowed = {os.path.normcase(os.path.abspath(p)) for p in listed}
    if want not in allowed:
        raise ControlError('that path is not one of the settings files')
    if not os.path.exists(want):
        raise ControlError(f'{path} does not exist on this machine')
    _open_in_explorer(want)
    return {'path': path}


def set_adapter(fdir, adapter, options=None, now=None):
    """R2861: the settings panel picks which worker (Runtime adapter) the daemon uses. Only a discovered
    adapter (views.settings().adapters, from the R2857 auto-discovery) may be selected; this rewrites ONLY
    policy.json's `runtime` key (reusing adapters.set_runtime), keeping budget/approval/rotation untouched.
    `options` override the manifest defaults. Takes effect after the daemon restarts (reported back)."""
    from .. import adapters as _adapters
    if not (adapter or '').strip():
        raise UsageError('adapter is required')
    try:
        ad = _adapters.find(adapter)
    except _adapters.AdapterError as e:
        raise ControlError(str(e)) from None
    opts = dict(ad['options'])
    if options is not None:
        if not isinstance(options, dict):
            raise UsageError('options must be an object')
        opts.update(options)
    try:
        path = _adapters.set_runtime(fdir, ad['adapter'], opts)
    except _adapters.AdapterError as e:
        raise ControlError(str(e)) from None
    return {'adapter': ad['adapter'], 'folder': ad['folder'], 'name': ad['name'], 'options': opts,
            'policy_path': path.replace('\\', '/'), 'restart': True}


def set_worktrees(fdir, rows, now=None):
    """R730: the settings drawer's Worktrees entry. `rows` = [{workload, repo, base?}]; a row with no repo is
    dropped, no rows = no worktrees. Written to the global policy file's families.<family>.worktrees (the family
    needs no policy.json). Takes effect after the daemon restarts (reported back)."""
    from ..daemon.policy import set_family_worktrees
    if not isinstance(rows, list):
        raise UsageError('rows must be a list of {workload, repo, base}')
    wts = {}
    for r in rows:
        if not isinstance(r, dict) or not str(r.get('repo') or '').strip():
            continue
        wl = str(r.get('workload') or '').strip()
        repo = str(r['repo']).strip().replace('\\', '/')
        if not wl:
            raise UsageError(f'a workload name is needed for {repo}')
        if not os.path.isdir(os.path.join(repo, '.git')) and not os.path.isfile(os.path.join(repo, '.git')):
            raise UsageError(f'{repo} is not a git checkout')
        wts[wl] = {'repo': repo, 'base': str(r.get('base') or '').strip() or 'master'}
    path = set_family_worktrees(fdir, wts)
    return {'worktrees': wts, 'path': path.replace('\\', '/'), 'restart': True}


def set_code_repos(fdir, rows, now=None):
    """R1109: the settings drawer's Repos entry. `rows` = [{name?, repo}]: repos this family's instances read but
    get no worktree in (code map, knowledge anchors `<name>:<path>`, as_of, staleness). Read-only: unlike policy
    `repos`, `ab done` never auto-commits here. No name = the checkout's folder name. Live at once (read per call)."""
    from ..daemon.policy import set_family_code_repos
    if not isinstance(rows, list):
        raise UsageError('rows must be a list of {name, repo}')
    out = {}
    for r in rows:
        if not isinstance(r, dict) or not str(r.get('repo') or '').strip():
            continue
        repo = str(r['repo']).strip().replace('\\', '/').rstrip('/')
        if not os.path.isdir(os.path.join(repo, '.git')) and not os.path.isfile(os.path.join(repo, '.git')):
            raise UsageError(f'{repo} is not a git checkout')
        name = str(r.get('name') or '').strip() or os.path.basename(repo)
        if ':' in name or '/' in name or name.casefold() in ('user', 'env', 'tool', 'file'):
            raise UsageError(f'{name!r} cannot be a repo name (anchors are <name>:<path>)')
        out[name] = repo
    path = set_family_code_repos(fdir, out)
    return {'code_repos': out, 'path': path.replace('\\', '/'), 'restart': False}


def set_policy(fdir, scope, changes, now=None):
    """R1311: the settings drawer's Policy panel. `changes` = {key: value}; {"reset": true} as a value drops the
    key from that layer (inherit again), null sets a nullable key to null. `scope` family (default) = this
    family's layer, global = every family. Only the keys daemon.policy.POLICY_PANEL marks editable: this POST is
    reachable by any local process (a worker instance too), so `require_approval`, `runtime` (allowed tools,
    add_dirs, permission mode) and the path keys are refused on purpose. Nothing is written when a value is
    invalid. -> what changed, whether it needs a daemon restart, and the panel's new rows."""
    from ..daemon.policy import set_policy_keys
    from .views import policy_settings
    res = set_policy_keys(fdir, scope or 'family', changes)
    return dict(res, policy=policy_settings(Snapshot(fdir, now)))   # R2785: same rows (and idle) as GET


def set_goal(fdir, goal, now=None):
    """R1891: the settings drawer's Goal box. Replaces only the `## Goal` body of task_plan.md with `goal`
    (newlines folded to one line; the section's comments and every other section stay) and commits it.
    The plan repo's spechook (R1129) lets a Goal change in only when the message cites a user-decided item, so the
    edit is first recorded as a done item from the user ("Goal edited in the console", result = the new Goal)
    and the commit cites it. That adds no new way past the hook: /api/submit already posts items from the user.
    A refused commit puts the old file back and raises. -> {goal, id, commit}."""
    from ..control.planschema import goal_text, replace_goal
    plan = paths(fdir)['plan']
    try:
        with open(plan, encoding='utf-8', newline='') as fh:
            old = fh.read()
    except OSError:
        raise ControlError(f'no task_plan.md at {plan}') from None
    try:
        new = replace_goal(old, goal)
    except ValueError as e:
        raise UsageError(str(e)) from None
    text = goal_text(new)
    if new == old:
        return {'goal': text, 'id': None, 'commit': None, 'changed': False}
    b = _board(fdir)
    before = goal_text(old)
    ev = b.post('request', USER, USER, 'Goal edited in the console', f'Before: {before}\n\nAfter: {text}',
                instance=UI_INSTANCE)
    b.claim(ev['id'], USER, UI_INSTANCE, lease_s=600)
    b.done(ev['id'], UI_INSTANCE, f'Goal is now: {text}')
    from ..daemon.power import _git
    with open(plan, 'w', encoding='utf-8', newline='') as fh:
        fh.write(new)
    try:
        _git(fdir, 'rev-parse', '--is-inside-work-tree')
    except Exception:
        return {'goal': text, 'id': ev['id'], 'commit': None, 'changed': True}   # not a git repo: file only
    try:
        _git(fdir, 'add', '--', plan)
        _git(fdir, 'commit', '-q', '-m', f'{ev["id"]}: console: user edited Goal', '--', plan)
        sha = _git(fdir, 'rev-parse', 'HEAD').strip()
    except Exception as e:
        with open(plan, 'w', encoding='utf-8', newline='') as fh:
            fh.write(old)
        try:
            _git(fdir, 'reset', '-q', '--', plan)
        except Exception:
            pass
        raise ControlError(f'Goal not saved: {e}') from None
    return {'goal': text, 'id': ev['id'], 'commit': sha, 'changed': True}


def set_userprefs(fdir, values, base, now=None):
    """R2458/R13679: the settings drawer's "User preferences" form: sets [user] language / explain_in / style in
    the user's config.toml (userprefs.path(), shared by every family) via userprefs.save_values, every other line
    kept (ask_user_for and the other keys stay by hand). A saved change is recorded as a done item from the user,
    so an edit made through this POST (reachable by any local process) shows on the board.
    -> {form, changed, keys, id}."""
    from .. import userprefs
    try:
        keys = userprefs.save_values(values, base)
    except LookupError as e:
        raise Conflict(str(e)) from None
    except ValueError as e:
        raise UsageError(str(e)) from None
    if keys is None or not keys:
        return {'form': userprefs.form(), 'changed': False, 'keys': [], 'id': None}
    what = ', '.join(keys)
    b = _board(fdir)
    ev = b.post('request', USER, USER, 'User preferences edited in the console',
                f'{userprefs.path()}: changed {what}. Applies to instances started from now on.',
                instance=UI_INSTANCE)
    b.claim(ev['id'], USER, UI_INSTANCE, lease_s=600)
    b.done(ev['id'], UI_INSTANCE, f'User preferences saved ({what}).')
    return {'form': userprefs.form(), 'changed': True, 'keys': keys, 'id': ev['id']}


def set_memory(fdir, op, kind, name='', text=None, base='', reason='', now=None):
    """R13384 (R13306-2): the drawer's Memory section: add / edit / delete one entry of any memory kind through
    the one shared path (ui.memory.change: the reader's own check, a done item from the user, a commit citing
    it). -> what change() returns, plus `memory`, the section's new listing."""
    from . import memory

    def record(title, body, result):
        b = _board(fdir)
        ev = b.post('request', USER, USER, title, body, instance=UI_INSTANCE)
        b.claim(ev['id'], USER, UI_INSTANCE, lease_s=600)
        b.done(ev['id'], UI_INSTANCE, result)
        return ev['id']
    try:
        res = memory.change(fdir, op, kind, name or '', text, base or '', reason or '', record)
    except LookupError as e:
        raise Conflict(str(e)) from None
    return dict(res, memory=memory.listing(fdir))


def set_account(fdir, op, name=None, token=None, now=None):
    """R478: the settings drawer's account picker. `op`: use (select `name`; empty / "default" = the CLI's own
    login), add (store `name` with `token`, replacing an existing one, and select it), remove. Accounts are
    one file for every family (brickyard.accounts); the adapter reads it when it starts a worker, so nothing
    restarts and running workers finish under the account they started with."""
    from .. import accounts as _accounts
    from .views import Snapshot, account_choices, settings
    cur = cur_adapter = settings(Snapshot(fdir, now))['adapter']
    if not account_choices(cur)['supported']:
        raise ControlError('the selected worker adapter has no switchable accounts')
    try:
        if op == 'use':
            _accounts.use(name)
        elif op == 'add':
            _accounts.use(_accounts.add(name, token))
        elif op == 'remove':
            _accounts.remove(name)
        elif op == 'model':   # R687: the worker model; empty = the CLI's default
            from ..adapters import account_models
            _accounts.set_model(name, account_models(cur_adapter))
        else:
            raise UsageError('op is use | add | remove | model')
    except _accounts.AccountError as e:
        raise UsageError(str(e)) from None
    wake_daemons(fdir)
    return account_choices(cur)


def wake_daemons(fdir):
    """R13901 (R13880-1): make every family's daemon tick now, not at its next interval. The account file is
    shared by all families, so a switch can lift a plan-limit hold (plan_limit is per account) and let a cut
    card get a new instance in any of them. Advances each family's turn-end token (resident.write_turn_poke),
    which a sleeping daemon compares for change; the board poke token is a post seq and is not written here.
    Only families that have a runtime dir (a daemon ran there): a never-run family gets no new folder.
    -> the token paths written."""
    from ..daemon.console import _sibling_dirs
    from ..resident import TURN_POKE_FILE, write_turn_poke
    out = []
    for d in [os.path.abspath(fdir)] + _sibling_dirs(fdir):
        rt = runtime_dir(d)
        if os.path.isdir(rt):
            p = os.path.join(rt, TURN_POKE_FILE)
            write_turn_poke(p)
            out.append(p)
    return out


def _board(fdir):
    """R14994: the board's write handle on the family's board connection (module doc), never the board files."""
    from .boardconn import for_family
    b = for_family(fdir).board()
    if not b.exists():
        raise ControlError(f'no board in family {os.path.abspath(fdir)} (python -m brickyard --board … init)')
    return b


def _snap(fdir, now=None):
    """R14994: the cards an action checks, from the board connection's mirror (asks the service for what changed)."""
    from .boardconn import for_family
    return Snapshot(fdir, now, board=for_family(fdir).mirror())


def assign(fdir, item_id, member, now=None):
    """The owner's POST /api/assign (R9163): name a current member (None/'' = back to the owner's daemon)."""
    from .. import members
    member = (member or '').strip() or None
    if member and member not in members.people(fdir):
        raise ControlError(f'no member {member} on this board')
    cid = str(item_id or '').strip().upper()
    if cid not in _snap(fdir, now).items:
        raise ControlError(f'no card {item_id} on this board')
    ev = _board(fdir).assign(cid, member, 'ui')
    return {'id': cid, 'assignee': member, 'seq': ev['seq']}


def split_title(text):
    """First non-empty line, cut to TITLE_MAX -> (title, body). Body keeps the full text unless the title is all of it."""
    text = (text or '').strip()
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), '')
    title = first if len(first) <= TITLE_MAX else first[:TITLE_MAX - 1] + '…'
    body = '' if title == text else text
    return title, body


def _task_model(snap, model):
    """R883: the model picked under a New task / Quote box -> the name to store on the item (None = the
    default). It must be one the family's adapter offers (its manifest's `models`)."""
    model = (model or '').strip() if isinstance(model, str) else ''
    if not model:
        return None
    from ..adapters import account_models
    rt = (snap.dpol or {}).get('runtime')
    allowed = account_models(rt.get('adapter') if isinstance(rt, dict) else None)
    if model not in allowed:
        raise UsageError(f'unknown model {model!r}; one of {", ".join(allowed) or "(none offered)"}')
    return model


def _task_effort(snap, effort, model):
    """R4221: the effort picked next to the model -> the level to store on the item (None = the default,
    the manifest's `default_effort`). One the adapter does not offer for `model` (a stale pick from another
    model, an adapter without effort) falls back to the default instead of failing the post: the user asked
    for "use the default when the picked one cannot be used"."""
    effort = (effort or '').strip().lower() if isinstance(effort, str) else ''
    if not effort:
        return None
    from ..adapters import account_efforts
    rt = (snap.dpol or {}).get('runtime')
    return effort if effort in account_efforts(rt.get('adapter') if isinstance(rt, dict) else None, model) else None


TRIGGER_KEYS = {'how': str, 'isTrusted': bool, 'repeat': bool, 'detail': int, 'key': str, 'isComposing': bool,
                'keyCode': int, 'ms_since_compositionend': int, 'ms_since_last_input': int,
                'ms_since_page_load': int, 'composer_age_ms': int, 'visibility': str, 'hasFocus': bool,
                'focused': bool, 'text_len': int, 'via_click': bool,
                'member': str}   # R8369: set by the server for a member's request, never by the page


def clean_trigger(raw):
    """R2717: what in the console page sent a post / answer / attach turn, as the page reports it (app.js
    sendTrigger): Enter or click, isTrusted, key repeat, ms since the last IME compositionend / input / page load,
    the composer's age, page visibility. Only the known keys, scalar and short; anything else is dropped (a
    record, never a reason to refuse the action). None when nothing usable came."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k, typ in TRIGGER_KEYS.items():
        v = raw.get(k)
        if v is None or isinstance(v, (dict, list)):
            continue
        try:
            if typ is bool:
                v = bool(v)
            elif typ is int:
                v = int(v)
            else:
                v = str(v)[:40]
        except (TypeError, ValueError):
            continue
        out[k] = v
    return out or None


def trigger_text(tr):
    """One line for `ab show` and the daemon log: 'enter isTrusted=True repeat=False ms_since_compositionend=…'."""
    if not tr:
        return ''
    return ' '.join([str(tr.get('how') or '?')] + [f'{k}={tr[k]}' for k in TRIGGER_KEYS if k != 'how' and k in tr])


def _modify(v):
    """R3556: the page's `modify` -> True / False, or None when it sent none (an older page: not stated).
    R7652: 'discuss' (the switch's middle setting, Discuss only) comes back as 'discuss'."""
    if v is None or v == '':
        return None
    if isinstance(v, bool) or v == DISCUSS:
        return v
    raise UsageError('modify must be true, false or "discuss"')


DISCUSS = 'discuss'


def _allowed(fdir, modify, trigger):
    """R16744 (R16155-1): the page's `modify` as its sender may set it: Allow changes from a member whose code the
    owner does not take is Default. Judged here, on the host: the page not offering it is no protection."""
    from ..members import settings
    modify, member = _modify(modify), (clean_trigger(trigger) or {}).get('member')
    return False if modify is True and member and not settings(fdir, member)['can_code'] else modify


def _split_discuss(modify):
    """R7652: the page's `modify` -> (modify for Board.post, discuss): Discuss only is modify False + discuss."""
    return (False, True) if modify == DISCUSS else (modify, False)


def submit(fdir, text, to=None, now=None, images=None, model=None, trigger=None, modify=None, effort=None):
    """Route and post a task. `to` = a workload the user picked (skips the router). `modify` (R3556): may the
    task change what the family maintains (board.may_modify; None = not stated). `images`: optional list of
    base64 data-URL images; each is saved to _board/attachments/ and its path appended to the body (R2820).
    `model`: the worker model for this task (R883; None = the default)."""
    if not (text or '').strip():
        if not images:
            raise UsageError('empty task')
        text = TEXT('images-only')   # R7440: images alone are a task
    modify = _allowed(fdir, modify, trigger)
    flag, discuss = _split_discuss(modify)
    snap = _snap(fdir, now)
    model = _task_model(snap, model)
    effort = _task_effort(snap, effort, model)   # R4221
    saved = _save_images(fdir, images)   # decode/validate before any board write; raises on bad input
    r = router.route(text, snap.spec, snap.known, fallback=snap.family)
    targets = {w['name']: w for w in router.targets(snap.spec)}
    if to:
        if to not in targets and to not in snap.known:
            raise UsageError(f'unknown workload {to!r}')
        if to in snap.human:
            raise UsageError(f'{to!r} is a person, not a workload')
        r.update(workload=to, how='chosen', reason=f'you picked `{to}`')
    dest = r['workload'] or USER
    title, body = split_title(r['text'] or text)
    if not title:
        raise UsageError('empty task (only a prefix)')
    if saved:
        ref = _image_ref(saved)
        body = (body + '\n\n' + ref) if body.strip() else ref
    tr = clean_trigger(trigger)
    ev = _board(fdir).post('request', dest, USER, title, body, instance=UI_INSTANCE,
                           type=r['type'], wait=True, route={'how': r['how'], 'reason': r['reason']},
                           model=model, effort=effort, trigger=tr, modify=flag, discuss=discuss,
                           assignee=(tr or {}).get('member'))   # R9163: a member's card runs on their runner
    return {'id': ev['id'], 'to': dest, 'modify': modify, 'model': model, 'effort': effort, 'route': {k: r[k] for k in ('how', 'reason', 'candidates', 'type')}}


def route_task(fdir, item_id, to, now=None):
    """Send an unrouted task (a request from `user` to `user`) to a workload: cancel + repost with refs."""
    snap = _snap(fdir, now)
    it = snap.items.get(item_id)
    if not it:
        raise ControlError(f'no item {item_id}')
    if not snap.is_unrouted(it):
        raise UsageError(f'{item_id} is not an unrouted task')
    if to not in {w['name'] for w in router.targets(snap.spec)} and (to not in snap.known or to in snap.human):
        raise UsageError(f'unknown workload {to!r}')
    b = _board(fdir)
    member = (it.get('trigger') or {}).get('member')
    b.cancel(item_id, UI_INSTANCE, reason=f'routed to {to} in the console')   # CAS: fails if already routed
    ev = b.post('request', to, USER, it['title'], it.get('body') or '', refs=[item_id], instance=UI_INSTANCE,
                type=it.get('type'), wait=True, model=it.get('model'), effort=it.get('effort'),
                modify=it.get('modify'), discuss=bool(it.get('discuss')),
                trigger={'member': member} if member else None,     # R16637: and still the member's words
                assignee=member)   # R9163: still the member's card
    return {'id': ev['id'], 'to': to, 'from_item': item_id}


def answer(fdir, item_id, text, now=None, option=None, trigger=None, modify=None):
    """Answer a question addressed to the user: claim it as the user, then `done` with the answer as result.
    `option` = the key of one of the question's options; `text` is then an optional note.
    `modify` (R7096 A): the answer box's Allow changes switch. Ticked, the answer (a pick or typed words) authorizes
    the live unauthorized cards the question was asked for (Board.grant); unticked it only answers. A pick alone
    authorizes nothing any more."""
    if not option and not (text or '').strip():
        raise UsageError('empty answer')
    snap = _snap(fdir, now)
    it = snap.items.get(item_id)
    if not it:
        raise ControlError(f'no item {item_id}')
    if it['to'] not in snap.human or it['kind'] not in ('request', 'incident'):
        raise UsageError(f'{item_id} is not addressed to you')
    who = (clean_trigger(trigger) or {}).get('member')
    if who and it.get('asks') and it['asks'] != who:      # R16744: asked of the owner, or of another member
        raise UsageError(f'{item_id} is not for you to answer')
    if option:
        opts, _ = question_options(it)
        try:
            text = option_answer(dict(it, options=opts), option, text)
        except BoardError as e:
            raise UsageError(str(e)) from None
    b = _board(fdir)
    # R14994: the mirror keeps a claim whose lease ran out as it was sent (boardconn.Mirror); the board's fold opens it
    lapsed = it['state'] == 'claimed' and not it.get('waiting') and (it.get('lease_until') or 0) < snap.now
    if not (it['state'] == 'claimed' and it['instance'] == UI_INSTANCE and not lapsed):
        if it['state'] != 'open' and not lapsed:
            raise Conflict(f'{item_id} is {it["state"]}')
        b.claim(item_id, it['to'], UI_INSTANCE, lease_s=600)
    # R7096 A: the Allow changes switch is the authorization, for a pick and typed words alike; a pick alone is only
    # the answer. R7652: a question asked for a Discuss only card authorizes nothing (the page shows no switch on it)
    allow = _allowed(fdir, modify, trigger) is True and not it.get('discuss')
    if allow and who:      # R16744: a member authorizes their own cards only, never the owner's or another's
        asked_for = [snap.items[r] for r in question_owner(snap.items, it, snap.human, scan=False) if r in snap.items]
        allow = bool(asked_for) and all(r.get('assignee') == who for r in asked_for)
    if allow:
        for r in _askers(snap, it):   # before the answer: the instance the answer wakes must already see it
            b.grant(r, UI_INSTANCE, via=item_id)
    tr = clean_trigger(trigger)
    extra = {'trigger': tr} if tr else {}
    if option:      # R4799: recorded, so a pick is told from typed words without parsing the text
        extra['picked'] = option
    if allow:       # R7096: recorded, so the daemon grants a card that was done at the time once it is reopened
        extra['allow'] = True
    ev = b.done(item_id, UI_INSTANCE, text.strip(), extra=extra or None)
    return {'id': item_id, 'seq': ev['seq'], 'result': text.strip()}


def cancel(fdir, item_id, reason='', now=None):
    snap = _snap(fdir, now)
    it = snap.items.get(item_id)
    if not it:
        raise ControlError(f'no item {item_id}')
    if it.get('from') != USER:
        raise UsageError(f'{item_id} is not your task')
    ev = _board(fdir).cancel(item_id, UI_INSTANCE, reason=reason or 'cancelled in the console')
    return {'id': item_id, 'seq': ev['seq']}


def _finished_task(snap, item_id):
    it = snap.items.get(item_id)
    if not it:
        raise ControlError(f'no item {item_id}')
    if it['kind'] != 'request' or it.get('from') != USER:
        raise UsageError(f'{item_id} is not your task')
    return it


def mark_read(fdir, item_id, now=None, member=None):
    """The user has seen this task's result: it leaves Active. Only finished tasks (done / cancelled).
    R4183: also a notice / report to you (one that names none of your tasks sits in "waiting on you" until read).
    R10192: read for whoever pressed it only: the owner as 'user', a member (`member`, named by the server from
    the token, never by the page) as 'member:<name>' (board_base.reader_of)."""
    snap = _snap(fdir, now)
    reader = reader_of(member)
    it = snap.items.get(item_id)
    if not (it and it['kind'] in ('notice', 'report') and it.get('to') in snap.human):
        it = _finished_task(snap, item_id)
        if it['state'] not in ('done', 'cancelled'):
            raise UsageError(f'{item_id} is {it["state"]}; only finished tasks are marked read')
    if reader in (it.get('readers') or []):
        return {'id': item_id, 'already': True}
    ev = _board(fdir).read(item_id, reader, UI_INSTANCE)
    return {'id': item_id, 'seq': ev['seq']}


def _follow_up(fdir, snap, it, title, body, type=None, model=None, trigger=None, modify=None, effort=None):
    """Post a task that refs `it` to the workload that had it. `it` stays unread (R4201/R4203): it stays in
    Needs you so the user can quote it again for another follow-up, until they press Mark read themselves.
    `modify`: as _modify gives it (True / False / 'discuss' / None)."""
    flag, discuss = _split_discuss(modify)
    to = it['to']
    if to in snap.human:   # a dropped unrouted task: route the follow-up like a new one
        r = router.route(body, snap.spec, snap.known, fallback=snap.family)
        to = r['workload'] or USER
    b = _board(fdir)
    tr = clean_trigger(trigger)
    ev = b.post('request', to, USER, title, body, refs=[it['id']], instance=UI_INSTANCE,
                type=type, wait=True, model=model, effort=effort, trigger=tr, modify=flag,
                discuss=discuss, assignee=(tr or {}).get('member'))   # R9163
    return {'id': ev['id'], 'to': to, 'from_item': it['id'], 'modify': modify, 'effort': effort}


def _askers(snap, q):
    """R3663: the live tasks a worker's question to the user was asked for (its refs, not addressed to a person,
    not yet authorized). An answer sent with Allow changes ticked (answer, R7096 A) authorizes them (Board.grant);
    the daemon continues them with a worktree. A pick without the switch authorizes nothing.
    R3714: a follow-up question may ref the earlier question to the user (R3687 -> R3679 -> R3676) instead of
    the task itself; such a ref is walked through to what that question was asked for, else the pick authorized
    nothing and the user had to answer a third time.
    R3877 (R3868): a question posted with `--parent <card>` (no --ref) is asked for that card too: the parent
    counts like a ref (R3865's pick of A authorized nothing because its question R3855 only had a parent).
    R4031: which cards those are is board.question_owner (shared with the daemon's answer reflow): its refs,
    parent and chain cards; ids only mentioned in the text do not authorize (R2146)."""
    if q.get('from') in snap.human:
        return []
    out = []
    for r, why in question_owner(snap.items, q, snap.human, scan=False).items():
        a = snap.items.get(r)
        if (a and set(why) & set(CHAIN_WHY) and a['to'] not in snap.human
                and a['state'] in ('open', 'claimed') and a.get('modify') is not True and not a.get('discuss')):
            out.append(r)
    return out


def quote(fdir, item_id, text, now=None, images=None, model=None, trigger=None, modify=None, effort=None):
    """A new task to the same workload that builds on a finished one: refs it and quotes its result.
    A task waiting to go live (ab wait: claimed + waiting) counts as finished here (R771): its result is written.
    `modify` (R3556): the Quote box's own switch, never inherited from the quoted task. With it on
    an empty `text` is the section `grant` (R3663: make the change the quoted result proposed; no Authorize button);
    with Plan it is `plan` (R16196-1: go with the recommendation); with Default it is refused (R16208).
    `images`: optional base64 data-URL images, saved to _board/attachments/ and appended to the body (R2855)."""
    modify = _allowed(fdir, modify, trigger)
    if not (text or '').strip():
        if modify is True:
            text = TEXT('grant')
        elif modify == DISCUSS:
            # R16196-1: Plan + empty = "go with what you recommend"; English only (R16215); no extra rule on the
            # answer's language, as `grant` has none (R16234)
            text = TEXT('plan')
        elif images:
            text = TEXT('images-only')   # R7440: images alone are what to do next
        else:
            raise UsageError('write what you want done with it')     # not-prompt: the user reads it (console)
    snap = _snap(fdir, now)
    model = _task_model(snap, model)     # R883: the Quote box's own pick, never inherited from the quoted task
    effort = _task_effort(snap, effort, model)   # R4221: likewise the Quote box's own
    saved = _save_images(fdir, images)   # decode/validate before any board write; raises on bad input
    it = _finished_task(snap, item_id)
    waiting = it['state'] == 'claimed' and it.get('waiting')
    if it['state'] not in ('done', 'cancelled') and not waiting:
        raise UsageError(f'{item_id} is {it["state"]}; quote a finished task')     # not-prompt: the user (console)
    title, _ = split_title(text)
    what = TEXT('quote.not-live', on=', '.join(waiting['on'])) if waiting else ''
    # R4233/R4282: the body keeps only the user's words and the link; the rounds themselves (each one's ask +
    # result in full, ~40k-token budget) are laid out from the board when the card is claimed
    # (thread_context.thread_lines), so they are not copied again into every later card of the thread.
    # R16637: a member's title is not copied into the quoting card's own words; the ref row shows it, marked
    by = foreign(posted_by(it), (clean_trigger(trigger) or {}).get('member'))
    name = TEXT('quote.member-card', by=by) if by else _cut(' '.join(it['title'].split()), 120)
    body = TEXT('quote', text=text.strip(), i=item_id, name=name, what=what, link=link_note())
    if saved:
        body += '\n\n' + _image_ref(saved)
    # R5644: a manual skill's type (manual:reflect, ...) is not carried over: a Quote of a Playbook card is a plain task
    typ = it.get('type')
    if typ and str(typ).startswith(MANUAL_PREFIX):
        typ = None
    return _follow_up(fdir, snap, it, title, body, typ, model, trigger, modify, effort)


def rewind(fdir, item_id, now=None):
    """Undo a finished task's own changes mechanically, no agent (R2051, R2054: undo only, no redo): the commits
    recorded for it and its sub-items (R1987) are reverted without a checkout (brickyard.rewind). Clean -> a
    revert branch the merge queue lands; conflict -> nothing changes, a warning lists the conflicting lines."""
    from .. import rewind as rw
    snap = _snap(fdir, now)
    it = _finished_task(snap, item_id)
    if it['state'] != 'done':
        raise UsageError(f'{item_id} is {it["state"]}; only done tasks can be rewound')
    cur = rw.load(fdir).get(item_id) or {}
    if cur.get('state') in rw.ACTIVE:
        raise UsageError(f'{item_id} 的撤销已在合并队列里（{cur["state"]}）')
    tree = [it] + subtree(snap.items, it)
    try:
        e = rw.start(fdir, item_id, tree, snap.dpol or {}, now=now)
    except ValueError as ex:
        raise UsageError(str(ex)) from None
    if USER not in (it.get('readers') or []):
        _board(fdir).read(item_id, USER, UI_INSTANCE)
    return {'id': item_id, 'state': e['state'], 'message': e.get('message')}


def rewind_read(fdir, key):
    """The user has seen a finished rewind's warning / result: it leaves "waiting on you"."""
    from .. import rewind as rw
    try:
        rw.mark_read(fdir, key)
    except KeyError:
        raise ControlError(f'no rewind of {key}') from None
    return {'id': key}


def _daemon_cap(fdir):
    """The daemon policy's max_total (None: none, or a broken policy.json, as Snapshot.dpol). R15289: read from the
    policy alone, not a board-less Snapshot (that one is the service's: it reads the board folder)."""
    from ..daemon.policy import load_policy as load_daemon_policy
    try:
        return (load_daemon_policy(fdir) or {}).get('max_total')
    except Exception:
        return None


def decide(fdir, item_id, decision, note=None):
    """approve / reject through the daemon's path: a reconcile proposal (control decide), else a held daemon
    action (recorded in decisions.jsonl, used once at the next tick)."""
    if decision not in ('approve', 'reject'):
        raise UsageError('decision is approve or reject')
    from ..control.reconcile import decide as control_decide, load_policy
    from ..daemon.cli import cmd_decide
    try:   # a reconcile proposal; the refresh uses the daemon's cap, as a tick does
        pol = load_policy(fdir, {'max_total': _daemon_cap(fdir)})
        control_decide(fdir, item_id, decision, by=USER, note=note or None, policy=pol)
        return {'id': item_id, 'decision': decision, 'message': f'{item_id}: {decision}d (reconcile proposal)'}
    except ControlError:
        pass   # not a proposal: a held daemon action, through the daemon's own path
    ns = argparse.Namespace(cmd=decision, id=item_id, by=USER, note=note or None)
    out, err = io.StringIO(), io.StringIO()
    with _print_lock, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cmd_decide(ns, os.path.abspath(fdir))
    if rc == 4:
        raise ControlError(err.getvalue().strip().replace('daemon: ', '') or f'no proposal or held action {item_id}')
    if rc:
        raise UsageError(err.getvalue().strip() or f'exit code {rc}')
    return {'id': item_id, 'decision': decision, 'message': out.getvalue().strip()}


def reconcile(fdir):
    """Re-run reconcile (with the daemon policy's cap, as a tick does) and record the proposals."""
    from ..control.reconcile import load_policy
    cpol = load_policy(fdir, {'max_total': _daemon_cap(fdir)})
    doc, _, _ = _reconcile(fdir, policy=cpol, write=True)
    return {'open': sum(1 for p in doc['proposals'] if p['state'] == 'open')}


def attach(fdir, runtime, inst, text, now=None, lock_timeout=10.0, trigger=None):
    """One more turn for a daemon instance (`runtime.send`), recorded exactly like a daemon wake: under the
    working half's lock (registry.work_lock, R15612), finished turns are settled first (telemetry, spend), then
    the turn is sent with kind `attach`."""
    if runtime is None:
        raise UsageError('no runtime configured: start the console with --runtime (or set runtime.adapter in policy.json)')
    if not (text or '').strip():
        raise UsageError('empty message')
    from ..daemon.core import Tick
    from ..daemon.registry import work_lock
    try:
        # R15612: the working half's lock (it sends turns: the owner executor's tick, or the daemon's while no
        # executor runs, hold the same one)
        lock = work_lock(fdir, lock_timeout)
        lock.__enter__()
    except LockTimeout:
        raise Busy('the daemon is in the middle of a tick; try again in a moment') from None
    try:
        t = Tick(fdir, runtime, now=now)
        t.decisions = read_decisions(t.family_dir)
        t.refresh_board()
        if inst not in t.reg.instances:
            raise ControlError(f'no instance {inst} in the daemon registry')
        t.observe()                                   # a turn that ended is recorded first (cost, context %)
        rec = t.reg.instances[inst]
        if rec['state'] != 'active':
            raise Conflict(f'{inst} is {rec["state"]}; only active instances can be attached to')
        if rec['turn'].get('running'):
            raise Conflict(f'{inst} is in the middle of a turn; wait for it to end')
        prev = rec['turn'].get('n') or 1
        tele = {}
        try:
            tele = runtime.telemetry(rec['handle']) or {}
        except Exception:
            pass
        if tele.get('result') and not os.path.exists(turn_file(fdir, inst, prev, reply=True)):
            save_reply(fdir, inst, prev, tele['result'])
        ok = t.send(rec, 'attach', text.strip())
        tr = clean_trigger(trigger)
        if tr:   # R2717: what in the page sent this attach turn (daemon log, next to its `send` line)
            t.log('attach_trigger', workload=rec['workload'], instance=inst, turn=rec['turn'].get('n'), ok=ok,
                  trigger=tr, text=trigger_text(tr))
        t.write_statuses()
        t.save()
        if not ok:
            raise UsageError(rec.get('last_error') or 'send failed')
        return {'instance': inst, 'turn': rec['turn']['n'], 'handle_cmd': (rec.get('handle') or {}).get('cmd')}
    finally:
        lock.__exit__(None, None, None)


def save_reply(fdir, inst, n, text):
    """Keep a turn's final message next to its brief so the attach pane reads back after a reload."""
    path = turn_file(fdir, inst, n, reply=True)
    if os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(text)


POWER_REF = 'R2267'   # the item the pause / resume commits name (R2286 OK'd plan A)


def pause_family(fdir, now=None):
    """R2267: pause the whole family — set every workload's Desired to paused and commit (citing R2267).
    reconcile's pause proposals then stop the running instances; the daemon keeps ticking cheaply."""
    from ..daemon import power
    return power.pause(fdir, ref=POWER_REF)


def terminate_family(fdir, now=None):
    """R2267: write the shutdown marker, then stop the daemon process. The watchdog will not revive it (and
    posts no restart notice) until Start removes the marker; the console is left running. Board R36: also
    removes the family's watchdog scheduled task (Start re-registers it)."""
    from ..daemon import power
    return power.terminate(fdir, watchdog_task=True)


def daemon_run_argv(fdir):
    """The canonical `brickyard.daemon ... run` argv for a family, matching daemon/cli `start` (cmd_watchdog).
    No `--runtime`: the daemon resolves runtime.adapter from the policy file for that family. Lets the console
    start a never-ticked family (no daemon.json) from zero (R2701)."""
    import sys
    return [sys.executable, '-m', 'brickyard.daemon', '--family-dir', os.path.abspath(fdir), 'run']


def start_family(fdir, now=None, resume=True):
    """R2267: remove the shutdown marker, set any paused workload's Desired back to running (citing R2267), and
    start the daemon (watchdog.ensure). A never-ticked family (no daemon.json) is started from zero with the
    canonical run argv (R2701); its runtime comes from the policy file for that family. Board R10: Start also
    registers the family's watchdog scheduled task when missing, so the daemon comes back after a reboot/crash
    without a separate install step. `resume` False leaves paused workloads paused (power.start)."""
    from ..daemon import power
    return power.start(fdir, ref=POWER_REF, first_argv=daemon_run_argv(fdir), watchdog_task=True,
                       resume=resume)


def stop_instance(fdir, inst, now=None):
    from ..daemon import operator
    return operator.stop(fdir, inst, by=USER, why='Stop in the console', now=now)


def clear_instance(fdir, inst, now=None):
    from ..daemon import operator
    return operator.clear(fdir, inst, by=USER, now=now)


def cleanup_worktree(fdir, inst, now=None):
    """R10291: Cleanup on a Leftover worktrees row: remove that instance's kept worktree and branch."""
    from ..daemon import operator
    return operator.cleanup_worktree(fdir, inst, by=USER, now=now)
